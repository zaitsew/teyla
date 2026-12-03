"""`teyla bridge`: lets the sandboxed Teyla for Mac (TestFlight build) run `teyla` commands.

The store build cannot start the CLI as a child (a child inherits the sandbox). A launchd agent the owner
installs runs the CLI for it, over HTTP on 127.0.0.1 (protocol v1, one JSON request and one JSON answer).

What keeps it safe:
- It binds 127.0.0.1 only. A request with an `Origin` header (a web page) or a `Host` other than
  127.0.0.1:<port> / localhost:<port> (DNS rebinding) is refused with 403. No CORS header is ever sent.
- Every call but `ping` and `pair` carries a bearer token. Tokens are made when the owner presses Allow in a
  macOS dialog (or runs `teyla bridge approve <code>`); only their SHA-256 is stored, in a 0600 file.
- `run` accepts only argv the Mac app is known to send (ALLOW below: commands and flags), executed with
  shell=False. `read` and `list` reach a short list of files under ~/.teyla and nothing else.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import select
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape as _xml

from . import __version__
from . import routine_install as ri
from .control import state as ctl

LABEL = "com.zaitsew.teyla.bridge"
PROTOCOL = 1
DEFAULT_PORT = 47321
MAX_BODY = 4 * 1024 * 1024
MAX_PARALLEL = 4
DEDUPE_S = 600
PAIR_TIMEOUT_S = 120
MAX_ARGS = 64
MAX_ARG_LEN = 100_000
MAX_READ = 32 * 1024 * 1024
DEFAULT_RUN_TIMEOUT = 60
PATH_PREFIX = ["~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]

# --- the allow-list ----------------------------------------------------------------------------
# Longest matching command prefix -> the flags that command may carry before a `--`. Collected from the
# argv the Swift app builds (apps/mac/Teyla/Core/*.swift, App/*Model.swift); tests/test_bridge.py parses those
# sources and fails when one is missing here. A flag is matched by its name: `--title=x` is `--title`.
# Everything after `--`, and every argument that does not start with `-`, is free text and opaque.
ALLOW: dict[tuple[str, ...], frozenset[str]] = {
    ("state",): frozenset({"--json"}),
    ("answer",): frozenset({"--json"}),
    ("say",): frozenset({"--json"}),
    # Ask Teyla panel: `ask --json -- QUESTION`, history JSON on stdin. `--allow-network` stays a terminal decision.
    ("ask",): frozenset({"--json"}),
    ("dispatch",): frozenset({"--json", "--harness"}),
    ("start",): frozenset({"--json"}),
    ("apply",): frozenset({"--yes", "--dry"}),
    ("attention",): frozenset({"--json"}),
    ("console",): frozenset({"--json", "--refresh"}),
    ("gtm", "today"): frozenset({"--json"}),
    ("gtm", "goal"): frozenset({"--json", "--title", "--weekly", "--deadline", "--done-when", "--per-day"}),
    ("growth", "activity"): frozenset({"--json", "--weeks"}),
    ("growth", "log"): frozenset({"--kind", "--product", "--count"}),
    ("growth", "approve"): frozenset(),
    ("growth", "reject"): frozenset({"--reason"}),
    ("growth", "edit"): frozenset({"--body", "--hook"}),
    ("growth", "tag"): frozenset({"--goal"}),
    ("growth", "publish"): frozenset({"--json"}),
    ("growth", "engage"): frozenset({"--json", "--no-scan", "--url"}),
    ("product", "show"): frozenset({"--json", "--quick"}),
    ("product", "set"): frozenset(),
    ("product", "core"): frozenset({"--clear"}),
    ("startup",): frozenset({"--json"}),
    ("asks", "undo"): frozenset(),
    ("asks", "accept-close"): frozenset(),
    ("asks", "snooze"): frozenset(),
    ("asks", "done"): frozenset(),
    ("notes",): frozenset({"--json"}),
    ("note",): frozenset({"--json", "--product", "--suggest", "--cwd"}),
    ("relay", "on"): frozenset(),
    ("relay", "off"): frozenset(),
    ("relay", "pair"): frozenset({"--json"}),
    ("storage", "sweep"): frozenset({"--dry"}),
    ("portfolio",): frozenset({"--json", "--refresh"}),
    ("schedules", "forget"): frozenset(),
    ("config",): frozenset({"--json"}),
    ("version",): frozenset(),
}
# Only these may carry a `--` (free text after it). Every other command refuses `--`: argparse would read
# `config -- set k=v` as `config set k=v`. `startup` takes one, and only as `startup yc -- answer ...`.
DASH_DASH = {("answer",), ("say",), ("dispatch",), ("ask",)}
GOAL_VERBS = {"add", "set"}


def check_argv(argv) -> str | None:
    """None when the app may run this argv; otherwise the reason. Verbs sit at fixed positions: a flag or `--`
    before or instead of one matches no rule and is refused."""
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS:
        return "argv must be a list of 1 to 64 strings"
    if not all(isinstance(a, str) and len(a) <= MAX_ARG_LEN and "\0" not in a for a in argv):
        return "argv must be a list of strings"
    if argv[0] == "config":
        return None if argv in (["config"], ["config", "--json"]) else "config is read-only"
    if argv[0] == "version":
        return None if argv == ["version"] else "arguments not allowed here"
    rule = None
    for n in (2, 1):
        if tuple(argv[:n]) in ALLOW:
            rule = tuple(argv[:n])
            break
    if rule is None:
        return "command not allowed"
    flags = ALLOW[rule]
    rest = argv[len(rule):]
    if rule == ("gtm", "goal") and (not rest or rest[0] not in GOAL_VERBS):
        return "gtm goal needs add or set"
    if rule == ("startup",) and rest and not rest[0].startswith("-") and rest[0] != "yc":
        return "startup takes only yc"
    if rule == ("startup",) and rest[:1] == ["--"]:
        return "-- is not allowed here"
    for i, a in enumerate(rest):
        if a == "--":
            if rule in DASH_DASH or (rule == ("startup",) and rest[:3] == ["yc", "--", "answer"] and i == 1):
                break
            return "-- is not allowed here"
        if a == "-":
            if rule != ("note",):
                return "'-' is not allowed here"
            continue
        if a.startswith("-") and a.split("=", 1)[0] not in flags:
            return f"flag not allowed: {a.split('=', 1)[0]}"
    return None


# --- paths and state -------------------------------------------------------------------------------

def state_dir() -> pathlib.Path:
    return ctl.home() / "bridge"


def tokens_path() -> pathlib.Path:
    return state_dir() / "tokens.json"


def log_path() -> pathlib.Path:
    return state_dir() / "bridge.log"


def pending_path() -> pathlib.Path:
    return state_dir() / "pending.json"


def decision_path() -> pathlib.Path:
    return state_dir() / "pending.decision"


def plist_path() -> pathlib.Path:
    return ri.PLIST_PATH.parent / f"{LABEL}.plist"


def port() -> int:
    raw = os.environ.get("TEYLA_BRIDGE_PORT", "")
    return int(raw) if raw.isdigit() else DEFAULT_PORT


def _ensure_dir() -> pathlib.Path:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _write_private(path: pathlib.Path, text: str) -> None:
    _ensure_dir()
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def lock_path() -> pathlib.Path:
    return state_dir() / "tokens.lock"


@contextlib.contextmanager
def _tokens_locked():
    """An exclusive flock on tokens.lock, shared by the server and the CLI processes: every read-modify-write
    of tokens.json happens inside it, so a revoke cannot be undone by a write that read the file before it."""
    _ensure_dir()
    fd = os.open(lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                  # closing drops the lock


def read_clients() -> list[dict]:
    try:
        got = json.loads(tokens_path().read_text())
    except (OSError, ValueError):
        return []
    rows = got.get("clients") if isinstance(got, dict) else None
    return [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("sha256"), str)]


def _write_clients(rows: list[dict]) -> None:
    _write_private(tokens_path(), json.dumps({"clients": rows}, indent=1) + "\n")


def add_client(client: str, device: str) -> tuple[str, str]:
    """A new token (shown once) and its client id; only the hash is kept."""
    token = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    cid = uuid.uuid4().hex[:12]
    with _tokens_locked():
        rows = read_clients()
        rows.append({"client_id": cid, "sha256": _sha(token), "created": int(time.time()),
                     "client": client, "device": device})
        _write_clients(rows)
    return token, cid


def authorized(header: str | None) -> str | None:
    """The client id for `Authorization: Bearer <token>`, or None."""
    if not header or not header.startswith("Bearer "):
        return None
    digest = _sha(header[7:].strip())
    found = None
    for row in read_clients():          # no early exit: the loop time does not tell which hash matched
        if hmac.compare_digest(row["sha256"], digest):
            found = row.get("client_id") or ""
    return found


def revoke(target: str | None, everyone: bool) -> int:
    with _tokens_locked():
        rows = read_clients()
        keep = [] if everyone else [r for r in rows if r.get("client_id") != target]
        _write_clients(keep)
    return len(rows) - len(keep)


def _clean(text, n: int = 64) -> str:
    return re.sub(r"[^A-Za-z0-9 ._-]", "", str(text or ""))[:n]


def _safe(text, n: int = 80) -> str:
    """Text from the network, made safe for one log line: no control or line-break characters, at most n long."""
    out = "".join(" " if ch.isspace() else ch for ch in str(text if text is not None else "")
                  if ch.isspace() or unicodedata.category(ch)[0] not in "CZ" or ch == " ")
    return re.sub(r" +", " ", out).strip()[:n]


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}", file=sys.stderr, flush=True)


# --- pairing --------------------------------------------------------------------------------------

class Pairing:
    """At most one pending request. The owner decides in a dialog or with `teyla bridge approve|deny <code>`."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: dict | None = None

    def request(self, client: str, device: str, gone=None) -> tuple[int, dict]:
        """`gone()` says the client closed its connection; the request is then cancelled and freed."""
        with self.lock:
            if self.pending is not None:
                _log("pair refused: another request is pending")
                return 429, {"error": "a pairing request is already waiting"}
            code = f"{secrets.randbelow(10 ** 6):06d}"
            cancel = threading.Event()
            box: dict = {"decision": None}
            self.pending = {"code": code, "box": box}
        _log(f"pair request {code} from {_safe(client)} ({_safe(device)})")
        _ensure_dir()
        try:
            decision_path().unlink()
        except OSError:
            pass
        _write_private(pending_path(), json.dumps({"code": code, "client": client, "device": device,
                                                   "created": int(time.time()), "expires": int(time.time()) + PAIR_TIMEOUT_S}))
        message = f"Teyla for Mac wants to run teyla commands on this Mac. Code {code}."

        def ask():
            if (got := _dialog(message, PAIR_TIMEOUT_S, cancel)) in ("allow", "deny"):
                box["decision"] = got
        threading.Thread(target=ask, daemon=True).start()
        deadline = time.monotonic() + PAIR_TIMEOUT_S
        next_check = time.monotonic() + 0.5
        left = False
        try:
            while box["decision"] is None and time.monotonic() < deadline:
                if gone is not None and time.monotonic() >= next_check:
                    next_check = time.monotonic() + 0.5
                    if gone():
                        left = True
                        break
                try:
                    got = json.loads(decision_path().read_text())
                    if got.get("code") == code and got.get("decision") in ("allow", "deny"):
                        box["decision"] = got["decision"]
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.1)
        except BaseException:
            _log(f"pair {code} cancelled")
            raise
        finally:
            cancel.set()
            with self.lock:
                self.pending = None
            for p in (pending_path(), decision_path()):
                try:
                    p.unlink()
                except OSError:
                    pass
        if left:
            _log(f"pair {code} cancelled (client left)")
            return 499, {"error": "client left"}
        if box["decision"] == "allow":
            token, cid = add_client(client, device)
            _log(f"pair {code} allowed")
            _log(f"paired {cid} ({_safe(client)}, {_safe(device)})")
            return 200, {"token": token, "client_id": cid}
        if box["decision"] == "deny":
            _log(f"pair {code} denied")
            return 403, {"error": "denied"}
        _log(f"pair {code} timed out")
        return 408, {"error": "timeout"}


def _dialog(message: str, timeout: int, cancel: threading.Event) -> str | None:
    """The macOS Allow / Deny dialog: 'allow', 'deny', or None (no GUI, timed out, or cancelled)."""
    script = (f'display dialog "{message}" with title "Teyla" buttons {{"Deny", "Allow"}} '
              f'default button "Deny" with icon caution giving up after {timeout}')
    try:
        p = subprocess.Popen(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        _log(f"dialog failed (exit n/a): {_safe(e, 200)}")
        return None
    _log("dialog shown")
    end = time.monotonic() + timeout + 5
    while p.poll() is None:
        if cancel.is_set() or time.monotonic() > end:
            p.kill()
            p.wait()
            return None
        time.sleep(0.2)
    out = p.stdout.read() if p.stdout else ""
    if p.returncode:
        err = p.stderr.read() if getattr(p, "stderr", None) else ""
        _log(f"dialog failed (exit {p.returncode}): {_safe(err, 200)}")
        return None
    if "gave up:true" in out:
        return None
    if "button returned:Allow" in out:
        return "allow"
    return "deny" if "button returned:Deny" in out else None


def decide(code: str, decision: str) -> str:
    """The shell path: `teyla bridge approve|deny <code>`. Returns a message; raises ValueError."""
    try:
        got = json.loads(pending_path().read_text())
    except (OSError, ValueError):
        raise ValueError("no pairing request is waiting") from None
    if int(got.get("expires") or 0) < time.time():
        raise ValueError("the pairing request has expired")
    if not hmac.compare_digest(str(got.get("code")), str(code)):
        raise ValueError("that code does not match the waiting request")
    _write_private(decision_path(), json.dumps({"code": code, "decision": decision}))
    return f"{'approved' if decision == 'allow' else 'denied'} the pairing request from {got.get('device') or 'a client'}"


# --- running commands ---------------------------------------------------------------------------

def teyla_argv() -> list[str]:
    """The CLI this bridge belongs to. TEYLA_BRIDGE_CMD (a shell-quoted command) replaces it, for tests."""
    override = os.environ.get("TEYLA_BRIDGE_CMD")
    return shlex.split(override) if override else [sys.executable, "-m", "teyla"]


def child_env() -> dict[str, str]:
    env = dict(os.environ)
    extra = [os.path.expanduser(p) for p in PATH_PREFIX]
    rest = [p for p in env.get("PATH", "").split(":") if p and p not in extra]
    env["PATH"] = ":".join(extra + rest)
    return env


def run_command(argv: list[str], stdin: bytes | None, timeout: int) -> dict:
    cmd = teyla_argv() + argv
    try:
        p = subprocess.Popen(cmd, shell=False, cwd=str(pathlib.Path.home()), env=child_env(),
                             stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        return {"exit": 127, "stdout_b64": "", "stderr_b64": _b64(str(e).encode()), "timed_out": False}
    timed_out = False
    try:
        out, err = p.communicate(input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        out, err = p.communicate()
    return {"exit": p.returncode, "stdout_b64": _b64(out or b""), "stderr_b64": _b64(err or b""), "timed_out": timed_out}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Runs:
    """At most MAX_PARALLEL commands at once; one result per (client, request_id) for DEDUPE_S."""

    def __init__(self) -> None:
        self.slots = threading.BoundedSemaphore(MAX_PARALLEL)
        self.lock = threading.Lock()
        self.seen: dict[tuple[str, str], dict] = {}

    def run(self, client: str, request_id: str | None, argv, stdin, timeout) -> dict:
        entry = None
        if request_id:
            key = (client, request_id)
            with self.lock:
                now = time.monotonic()
                for k in [k for k, v in self.seen.items() if now - v["t"] > DEDUPE_S]:
                    del self.seen[k]
                entry = self.seen.get(key)
                if entry is None:
                    self.seen[key] = {"t": now, "done": threading.Event(), "result": None}
                    first = True
                else:
                    first = False
            if not first:
                entry["done"].wait()
                return entry["result"]
            entry = self.seen[key]
        try:
            with self.slots:
                result = run_command(argv, stdin, timeout)
        except BaseException:
            if entry is not None:
                result = {"exit": 1, "stdout_b64": "", "stderr_b64": "", "timed_out": False}
            else:
                raise
        if entry is not None:
            entry["result"] = result
            entry["done"].set()
        return result


# --- reading files ----------------------------------------------------------------------------------

READ_FILES = frozenset({"config.toml", "console-cache.json", "growth/ledger.jsonl", "growth/targets.toml", "gtm/goals.toml"})
ITEMS_DIR = "growth/items"
ITEM_SUFFIXES = (".json", ".toml", ".md")


def _item_name_ok(name: str) -> bool:
    return bool(name) and not name.startswith(".") and name.endswith(ITEM_SUFFIXES) and "/" not in name


def resolve_readable(rel) -> pathlib.Path | None:
    """The real path of an allowed file under TEYLA_HOME, or None when the request must be refused."""
    if not isinstance(rel, str) or not rel or "\0" in rel or rel.startswith("/") or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    listed = rel in READ_FILES or (len(parts) == 3 and "/".join(parts[:2]) == ITEMS_DIR and _item_name_ok(parts[2]))
    if not listed:
        return None
    home = ctl.home().resolve()
    target = (ctl.home() / rel).resolve()
    if home not in target.parents:
        return None
    return target


# --- the HTTP layer ----------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "teyla-bridge"

    def log_message(self, fmt, *args):  # noqa: D401 - quiet; _log writes what matters
        pass

    # -- plumbing
    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")     # a refused request may leave its body unread
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, code: int, obj: dict, reason: str) -> None:
        """Send a refusal and log it: status, method, path (no query) and reason. Never a token or a body."""
        _log(f"refused {code} {_safe(self.command, 10)} {_safe(self.path.split('?')[0], 80)}: {reason}")
        self._send(code, obj)

    def _guard(self) -> bool:
        """Origin and Host checks, before anything else. False when the request was refused."""
        if self.headers.get("Origin") is not None:
            self._refuse(403, {"error": "origin not allowed"}, "origin not allowed")
            return False
        p = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{p}", f"localhost:{p}"):
            self._refuse(403, {"error": "host not allowed"}, "host not allowed")
            return False
        return True

    def _body(self) -> dict | None:
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            self._refuse(415, {"error": "content type must be application/json"}, "bad content type")
            return None
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self._refuse(411, {"error": "content-length required"}, "content-length required")
            return None
        if n < 0 or n > MAX_BODY:
            self._refuse(413, {"error": "body too large"}, "body too large")
            self.close_connection = True
            return None
        try:
            got = json.loads(self.rfile.read(n) or b"null")
        except ValueError:
            self._refuse(400, {"error": "body is not JSON"}, "body is not JSON")
            return None
        if not isinstance(got, dict):
            self._refuse(400, {"error": "body must be a JSON object"}, "body is not a JSON object")
            return None
        return got

    # -- routes
    def do_GET(self):
        if not self._guard():
            return
        if self.path == "/v1/ping":
            self._send(200, {"bridge": "teyla", "protocol": PROTOCOL, "version": __version__})
        else:
            self._refuse(404, {"error": "not found"}, "not found")

    def do_POST(self):
        if not self._guard():
            return
        route = {"/v1/pair": self._pair, "/v1/run": self._run, "/v1/read": self._read, "/v1/list": self._list}.get(self.path)
        if route is None:
            self._refuse(404, {"error": "not found"}, "not found")
            return
        client = None
        if self.path != "/v1/pair":
            client = authorized(self.headers.get("Authorization"))
            if client is None:
                self._refuse(401, {"error": "unauthorized"},
                             "missing token" if not self.headers.get("Authorization") else "unknown token")
                return
        body = self._body()
        if body is not None:
            route(body, client)

    def _pair(self, body, client):
        code, obj = self.server.pairing.request(_clean(body.get("client")) or "Teyla for Mac", _clean(body.get("device")),
                                                gone=self._client_left)
        try:
            self._send(code, obj)
        except OSError:
            pass            # the client is gone; there is no one to answer

    def _client_left(self) -> bool:
        """True when the client closed its end of the connection (a read would return EOF)."""
        try:
            if not select.select([self.connection], [], [], 0)[0]:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _run(self, body, client):
        argv = body.get("argv")
        if (why := check_argv(argv)) is not None:
            argv0 = argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else None
            self._refuse(403, {"error": "not allowed", "argv0": argv0, "reason": why},
                         f"command not allowed (argv0 {_safe(argv0, 40)!r}): "
                         f"{'flag not allowed' if why.startswith('flag not allowed') else why}")   # why may echo a client flag
            return
        timeout = body.get("timeout", DEFAULT_RUN_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 600:
            self._refuse(400, {"error": "timeout must be an integer from 1 to 600"}, "timeout must be an integer from 1 to 600")
            return
        stdin = None
        if body.get("stdin_b64") is not None:
            try:
                stdin = base64.b64decode(body["stdin_b64"], validate=True)
            except (ValueError, TypeError):
                self._refuse(400, {"error": "stdin_b64 is not base64"}, "stdin_b64 is not base64")
                return
        rid = body.get("request_id")
        if rid is not None and not (isinstance(rid, str) and 0 < len(rid) <= 100):
            self._refuse(400, {"error": "request_id must be a string of at most 100 characters"}, "request_id must be a string of at most 100 characters")
            return
        _log(f"run {client} {argv[0]}")
        self._send(200, self.server.runs.run(client, rid, argv, stdin, timeout))

    def _read(self, body, client):
        target = resolve_readable(body.get("path"))
        if target is None:
            self._refuse(403, {"error": "path not allowed"}, "path not allowed")
            return
        try:
            st = target.stat()
            if not target.is_file():
                self._refuse(403, {"error": "path not allowed"}, "path not allowed")
                return
            if st.st_size > MAX_READ:
                self._refuse(413, {"error": "file too large"}, "file too large")
                return
            data = target.read_bytes()
        except OSError:
            self._refuse(404, {"error": "not found"}, "not found")
            return
        self._send(200, {"path": body["path"], "content_b64": _b64(data), "mtime": st.st_mtime})

    def _list(self, body, client):
        d = body.get("dir")
        if not isinstance(d, str) or d.rstrip("/") != ITEMS_DIR:
            self._refuse(403, {"error": "dir not allowed"}, "path not allowed")
            return
        home = ctl.home().resolve()
        base = (ctl.home() / ITEMS_DIR).resolve()
        entries = []
        if base == home / ITEMS_DIR and base.is_dir():
            for p in sorted(base.iterdir()):
                if not _item_name_ok(p.name):
                    continue
                real = p.resolve()
                if home not in real.parents or not real.is_file():
                    continue
                st = real.stat()
                entries.append({"name": p.name, "mtime": st.st_mtime, "size": st.st_size})
        self._send(200, {"entries": entries})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr):
        super().__init__(addr, Handler)
        self.pairing = Pairing()
        self.runs = Runs()


def make_server(p: int | None = None) -> Server:
    """The listener, bound to 127.0.0.1 and nothing else."""
    _ensure_dir()
    return Server(("127.0.0.1", port() if p is None else p))


def serve() -> int:
    srv = make_server()
    _log(f"teyla bridge {__version__} listening on 127.0.0.1:{srv.server_address[1]}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


# --- install, status, CLI ---------------------------------------------------------------------------

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{teyla_bin}</string>
        <string>bridge</string>
        <string>serve</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
{env_plist}    </dict>
    <key>StandardOutPath</key>
    <string>{log}</string>
    <key>StandardErrorPath</key>
    <string>{log}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
</dict>
</plist>
"""


def install(*, load=None) -> list[str]:
    load = ri._load if load is None else load
    teyla_bin = ri._teyla_bin()
    env = ri.launchd_env(teyla_bin)
    if os.environ.get("TEYLA_HOME"):
        env["TEYLA_HOME"] = os.environ["TEYLA_HOME"]
    if os.environ.get("TEYLA_BRIDGE_PORT"):
        env["TEYLA_BRIDGE_PORT"] = os.environ["TEYLA_BRIDGE_PORT"]
    _ensure_dir()
    plist = plist_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    ri._write(plist, PLIST.format(label=LABEL, teyla_bin=_xml(teyla_bin), log=_xml(str(log_path())),
                                  env_plist=ri._env_plist(env)))
    lines = [f"wrote {plist}"]
    if sys.platform == "darwin":
        lines.append(load(plist, LABEL))
    else:
        lines.append(f"not macOS: run `teyla bridge serve` yourself")
    lines.append("In Teyla for Mac, press Connect, then Allow in the dialog.")
    return lines


def uninstall(*, unload=None) -> list[str]:
    unload = ri._unload if unload is None else unload
    plist = plist_path()
    lines = []
    if plist.exists() and sys.platform == "darwin":
        lines.append(unload(plist, LABEL))
    if plist.exists():
        plist.unlink()
        lines.append(f"removed {plist}")
    lines.append("paired clients are kept; `teyla bridge revoke --all` removes them")
    return lines


def _listening(p: int) -> bool:
    import http.client
    try:
        c = http.client.HTTPConnection("127.0.0.1", p, timeout=2)
        c.request("GET", "/v1/ping")
        ok = c.getresponse().status == 200
        c.close()
        return ok
    except OSError:
        return False


_PAIR_END = re.compile(r"^(\d{4}-\d\d-\d\dT(\d\d:\d\d):\d\d) pair \d+ (allowed|denied|timed out|cancelled)$")


def last_pairing() -> dict | None:
    """The last pairing outcome in the log (only its tail is read), or None."""
    try:
        with open(log_path(), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if (m := _PAIR_END.match(line.strip())):
            return {"outcome": m.group(3), "at": m.group(1), "time": m.group(2)}
    return None


def status() -> dict:
    p = port()
    st = {"listening": _listening(p), "port": p, "clients": len(read_clients()), "agent": plist_path().exists()}
    if (lp := last_pairing()):
        st["last_pairing"] = lp
    return st


def pending() -> dict | None:
    try:
        got = json.loads(pending_path().read_text())
    except (OSError, ValueError):
        return None
    return got if int(got.get("expires") or 0) >= time.time() else None


def cmd_bridge(args) -> int:
    act = args.action
    if act == "serve":
        return serve()
    if act == "install":
        print("\n".join(install()))
        return 0
    if act == "uninstall":
        print("\n".join(uninstall()))
        return 0
    if act == "status":
        st = status()
        if args.json:
            print(json.dumps(st))
        else:
            print(f"bridge listening {'yes' if st['listening'] else 'no'}, port {st['port']}, paired clients {st['clients']}, "
                  f"agent {'installed' if st['agent'] else 'not installed'}")
            if "last_pairing" in st:
                print(f"last pairing: {st['last_pairing']['outcome']} at {st['last_pairing']['time']}")
        return 0
    if act == "pending":
        got = pending()
        if args.json:
            print(json.dumps(got or {}))
        elif got:
            print(f"code {got['code']} from {got.get('client')} ({got.get('device') or 'unknown device'}); "
                  f"`teyla bridge approve {got['code']}` or `teyla bridge deny {got['code']}`")
        else:
            print("no pairing request is waiting")
        return 0
    if act in ("approve", "deny"):
        if not args.target:
            print(f"teyla bridge {act}: the 6-digit code is required", file=sys.stderr)
            return 2
        try:
            print(decide(args.target, "allow" if act == "approve" else "deny"))
        except ValueError as e:
            print(f"teyla bridge {act}: {e}", file=sys.stderr)
            return 1
        return 0
    # revoke
    if not args.all and not args.target:
        print("teyla bridge revoke: give a client id or --all", file=sys.stderr)
        return 2
    n = revoke(args.target, args.all)
    print(f"revoked {n} client{'s' if n != 1 else ''}")
    return 0 if n or args.all else 1


def register(sp):
    q = sp.add_parser("bridge", help="let the sandboxed Teyla for Mac run teyla commands: serve, install, pairing")
    q.set_defaults(fn=cmd_bridge)
    q.add_argument("action", choices=["serve", "install", "uninstall", "status", "pending", "approve", "deny", "revoke"])
    q.add_argument("target", nargs="?", help="approve, deny: the 6-digit code; revoke: a client id")
    q.add_argument("--json", action="store_true", help="status, pending: print JSON")
    q.add_argument("--all", action="store_true", help="revoke: every paired client")
    return q
