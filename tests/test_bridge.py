"""`teyla bridge`: the loopback server that runs teyla commands for the sandboxed Mac app.
Everything runs on an ephemeral 127.0.0.1 port in tmp dirs, with a fake CLI instead of the real one and a
stubbed osascript and launchctl."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import pathlib
import re
import stat
import sys
import threading
import time

import pytest

from teyla import bridge, cli
from teyla import routine_install as ri

FAKE = '''
import os, sys, time
a = sys.argv[1:]
if a[:1] == ["sleep"]:
    time.sleep(60)
elif a[:1] == ["spawn"]:
    import subprocess
    subprocess.Popen([sys.executable, "-c", "import time; 'bridge-test-grandchild'; open(os.environ['MARK'], 'w').write('x'); time.sleep(60)".replace("os.environ", "__import__('os').environ")])
    time.sleep(60)
elif a[:1] == ["count"]:
    with open(os.environ["COUNTER"], "a") as f:
        f.write("x")
    print("ran")
else:
    data = sys.stdin.read() if not sys.stdin.isatty() else ""
    print(" ".join(a) + "|" + data)
    print("err", file=sys.stderr)
    sys.exit(3)
'''


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    f = tmp_path / "fake_teyla.py"
    f.write_text(FAKE)
    monkeypatch.setenv("TEYLA_BRIDGE_CMD", f"{sys.executable} {f}")
    monkeypatch.setenv("COUNTER", str(tmp_path / "counter"))
    monkeypatch.setenv("MARK", str(tmp_path / "mark"))
    return f


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(bridge, "_dialog", lambda message, timeout, cancel: cancel.wait(timeout) and None)
    srv = bridge.make_server(0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, headers=None, token=None, host=None, raw=None):
    p = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", p, timeout=30)
    h = {"Host": host or f"127.0.0.1:{p}"}
    if body is not None or raw is not None:
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    for k, v in h.items():
        c.putheader(k, v)
    if method == "POST":
        c.putheader("Content-Length", str(len(data)))
    c.endheaders(data if method == "POST" else None)
    r = c.getresponse()
    out = json.loads(r.read() or b"{}")
    c.close()
    return r.status, out


@pytest.fixture
def token(server):
    t, _ = bridge.add_client("Teyla for Mac", "test")
    return t


def run(srv, tok, argv, **kw):
    return call(srv, "POST", "/v1/run", {"argv": argv, **kw}, token=tok)


def b64d(s):
    return base64.b64decode(s).decode()


# --- transport ----------------------------------------------------------------------------------

def test_ping_needs_no_token(server):
    code, out = call(server, "GET", "/v1/ping")
    assert code == 200 and out["bridge"] == "teyla" and out["protocol"] == 1


def test_it_binds_loopback_only(server):
    assert server.server_address[0] == "127.0.0.1"


def test_default_port_and_override(monkeypatch):
    monkeypatch.delenv("TEYLA_BRIDGE_PORT", raising=False)
    assert bridge.port() == 47321
    monkeypatch.setenv("TEYLA_BRIDGE_PORT", "5555")
    assert bridge.port() == 5555


def test_an_origin_header_is_refused_even_on_ping(server):
    for path, method in (("/v1/ping", "GET"), ("/v1/pair", "POST")):
        code, _ = call(server, method, path, {} if method == "POST" else None, headers={"Origin": "https://evil.example"})
        assert code == 403


def test_a_wrong_host_is_refused(server, token):
    assert call(server, "GET", "/v1/ping", host="evil.example")[0] == 403
    assert call(server, "GET", "/v1/ping", host="127.0.0.1:1")[0] == 403
    assert call(server, "POST", "/v1/run", {"argv": ["version"]}, token=token, host="rebind.example:%d" % server.server_address[1])[0] == 403
    p = server.server_address[1]
    assert call(server, "GET", "/v1/ping", host=f"localhost:{p}")[0] == 200


def test_no_cors_headers(server):
    p = server.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", p)
    c.request("GET", "/v1/ping")
    r = c.getresponse()
    r.read()
    assert not [h for h, _ in r.getheaders() if h.lower().startswith("access-control")]


def test_missing_or_unknown_token_is_401(server, token):
    assert call(server, "POST", "/v1/run", {"argv": ["version"]})[0] == 401
    assert call(server, "POST", "/v1/run", {"argv": ["version"]}, token="nope")[0] == 401
    assert call(server, "POST", "/v1/read", {"path": "config.toml"})[0] == 401
    assert call(server, "POST", "/v1/list", {"dir": "growth/items"}, token="nope")[0] == 401


def test_body_must_be_json_and_small(server, token):
    p = server.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", p)
    c.request("POST", "/v1/run", body=b"{}", headers={"Authorization": f"Bearer {token}", "Content-Type": "text/plain"})
    assert c.getresponse().status == 415
    assert call(server, "POST", "/v1/run", token=token, raw=b"not json")[0] == 400
    c = http.client.HTTPConnection("127.0.0.1", p)
    c.putrequest("POST", "/v1/run")
    c.putheader("Authorization", f"Bearer {token}")
    c.putheader("Content-Type", "application/json")
    c.putheader("Content-Length", str(bridge.MAX_BODY + 1))
    c.endheaders()
    assert c.getresponse().status == 413


# --- the allow-list -----------------------------------------------------------------------------

def test_unknown_command_is_refused(server, token):
    code, out = run(server, token, ["rm", "-rf", "x"])
    assert code == 403 and out["error"] == "not allowed" and out["argv0"] == "rm"
    assert run(server, token, ["growth", "nuke"])[0] == 403
    assert run(server, token, ["config", "set", "env.X=1"])[0] == 403
    assert run(server, token, [])[0] == 403
    assert run(server, token, ["state", 5])[0] == 403


def test_unknown_flag_before_the_separator_is_refused_and_after_it_is_text():
    assert bridge.check_argv(["state", "--json"]) is None
    assert bridge.check_argv(["state", "--evil"]) is not None
    assert bridge.check_argv(["state", "--json=1", "-x"]) is not None
    assert bridge.check_argv(["say", "ref", "--json", "--", "--evil -rf"]) is None
    assert bridge.check_argv(["say", "ref", "--evil", "--", "text"]) is not None
    assert bridge.check_argv(["growth", "reject", "id", "--reason=because"]) is None
    assert bridge.check_argv(["growth", "reject", "id", "--body=x"]) is not None
    assert bridge.check_argv(["note", "-", "--product", "p", "--json"]) is None
    assert bridge.check_argv(["state", "-"]) is not None
    assert bridge.check_argv(["state", "x" * (bridge.MAX_ARG_LEN + 1)]) is not None


def test_a_run_with_stdin(server, token, fake_cli):
    code, out = run(server, token, ["note", "-", "--json"], stdin_b64=base64.b64encode(b"hello").decode(), timeout=30)
    assert code == 200 and out["exit"] == 3 and out["timed_out"] is False
    assert b64d(out["stdout_b64"]).splitlines()[0] == "note - --json|hello"
    assert b64d(out["stderr_b64"]).strip() == "err"


def test_a_run_without_stdin_sees_none(server, token, fake_cli):
    _, out = run(server, token, ["note", "-"], timeout=30)
    assert b64d(out["stdout_b64"]).splitlines()[0] == "note -|"


def test_timeout_kills_the_process_group(fake_cli, tmp_path):
    t0 = time.monotonic()
    out = bridge.run_command(["spawn"], None, 1)          # `spawn` starts a grandchild, then sleeps
    assert out["timed_out"] is True and out["exit"] != 0 and time.monotonic() - t0 < 20
    for _ in range(50):
        if (tmp_path / "mark").exists():
            break
        time.sleep(0.1)
    pid_alive = subprocess_pgrep("bridge-test-grandchild")
    assert not pid_alive, "the grandchild outlived the timeout"


def subprocess_pgrep(needle):
    import subprocess
    r = subprocess.run(["pgrep", "-f", needle], capture_output=True, text=True)
    return [p for p in r.stdout.split() if p != str(os.getpid())]


def test_bad_timeout_and_stdin_are_400(server, token):
    assert run(server, token, ["version"], timeout=0)[0] == 400
    assert run(server, token, ["version"], timeout=601)[0] == 400
    assert run(server, token, ["version"], timeout=True)[0] == 400
    assert run(server, token, ["version"], stdin_b64="!!")[0] == 400


def test_request_id_dedupe_runs_once(server, token, fake_cli, tmp_path, monkeypatch):
    # `count` is not on the list: allow it for this test only.
    monkeypatch.setitem(bridge.ALLOW, ("count",), frozenset())
    rid = "11111111-1111-1111-1111-111111111111"
    first = run(server, token, ["count"], request_id=rid, timeout=30)
    second = run(server, token, ["count"], request_id=rid, timeout=30)
    assert first == second and first[0] == 200
    assert (tmp_path / "counter").read_text() == "x"
    run(server, token, ["count"], request_id="22222222-2222-2222-2222-222222222222", timeout=30)
    assert (tmp_path / "counter").read_text() == "xx"


def test_dedupe_is_per_client(server, token, fake_cli, tmp_path, monkeypatch):
    monkeypatch.setitem(bridge.ALLOW, ("count",), frozenset())
    other, _ = bridge.add_client("Other", "x")
    run(server, token, ["count"], request_id="same", timeout=30)
    run(server, other, ["count"], request_id="same", timeout=30)
    assert (tmp_path / "counter").read_text() == "xx"


# --- read and list --------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path):
    h = pathlib.Path(os.environ["TEYLA_HOME"])
    (h / "growth" / "items").mkdir(parents=True)
    (h / "gtm").mkdir()
    (h / "config.toml").write_text("a = 1\n")
    (h / "growth" / "ledger.jsonl").write_text('{"x":1}\n')
    (h / "growth" / "items" / "a.json").write_text("{}")
    (h / "growth" / "items" / "b.md").write_text("# b")
    (h / "growth" / "items" / "c.txt").write_text("no")
    (h / "secret.txt").write_text("secret")
    return h


def read(srv, tok, path):
    return call(srv, "POST", "/v1/read", {"path": path}, token=tok)


def test_read_listed_files(server, token, home):
    code, out = read(server, token, "config.toml")
    assert code == 200 and b64d(out["content_b64"]) == "a = 1\n" and out["path"] == "config.toml" and out["mtime"] > 0
    assert read(server, token, "growth/items/a.json")[0] == 200
    assert read(server, token, "gtm/goals.toml")[0] == 404
    assert read(server, token, "growth/items/gone.json")[0] == 404


def test_read_refuses_everything_else(server, token, home, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (home / "growth" / "items" / "link.json").symlink_to(outside)
    (home / "growth" / "targets.toml").symlink_to(home / "secret.txt")
    for bad in ("../secret.txt", "growth/../secret.txt", "growth/items/../../secret.txt", "/etc/passwd",
                str(home / "config.toml"), "secret.txt", "growth/items/c.txt", "growth/items/sub/a.json",
                "growth/items", "growth/items/", "growth/ledger.jsonl/", "./config.toml", "growth//ledger.jsonl",
                "growth\\ledger.jsonl", "", 5, None):
        assert read(server, token, bad)[0] == 403, bad
    assert read(server, token, "growth/items/link.json")[0] == 403           # symlink out of TEYLA_HOME
    # a link that stays inside TEYLA_HOME is the same file the listed name stands for
    assert read(server, token, "growth/targets.toml")[0] == 200


def test_list_growth_items(server, token, home, tmp_path):
    (home / "growth" / "items" / "link.json").symlink_to(tmp_path)
    code, out = call(server, "POST", "/v1/list", {"dir": "growth/items"}, token=token)
    assert code == 200
    assert [e["name"] for e in out["entries"]] == ["a.json", "b.md"]
    assert out["entries"][0]["size"] == 2 and out["entries"][0]["mtime"] > 0
    assert call(server, "POST", "/v1/list", {"dir": "growth/items/"}, token=token)[0] == 200
    for bad in ("growth", "..", "/", "growth/items/..", "gtm"):
        assert call(server, "POST", "/v1/list", {"dir": bad}, token=token)[0] == 403


def test_list_of_a_missing_dir_is_empty(server, token):
    assert call(server, "POST", "/v1/list", {"dir": "growth/items"}, token=token) == (200, {"entries": []})


# --- pairing --------------------------------------------------------------------------------------

def pair_in_thread(srv):
    box = {}
    t = threading.Thread(target=lambda: box.update(r=call(srv, "POST", "/v1/pair", {"client": "Teyla for Mac", "device": "My Mac"})), daemon=True)
    t.start()
    return t, box


def wait_pending():
    for _ in range(100):
        if (p := bridge.pending()):
            return p
        time.sleep(0.05)
    raise AssertionError("no pending request")


def test_approve_by_code_returns_a_working_token(server, monkeypatch, capsys):
    t, box = pair_in_thread(server)
    code = wait_pending()["code"]
    assert re.fullmatch(r"\d{6}", code)
    assert cli.main(["bridge", "pending"]) == 0 and code in capsys.readouterr().out
    assert cli.main(["bridge", "approve", "000000" if code != "000000" else "111111"]) == 1
    assert cli.main(["bridge", "approve", code]) == 0
    t.join(10)
    status, out = box["r"]
    assert status == 200 and re.fullmatch(r"[A-Za-z0-9_-]{43}", out["token"]) and out["client_id"]
    assert call(server, "POST", "/v1/list", {"dir": "growth/items"}, token=out["token"])[0] == 200
    assert bridge.pending() is None


def test_the_dialog_can_allow(server, monkeypatch):
    seen = []
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: seen.append(m) or "allow")
    status, out = call(server, "POST", "/v1/pair", {"client": "Teyla for Mac", "device": "d"})
    assert status == 200 and out["token"]
    assert seen[0].startswith("Teyla for Mac wants to run teyla commands on this Mac. Code ")


def test_deny_is_403(server):
    t, box = pair_in_thread(server)
    code = wait_pending()["code"]
    assert cli.main(["bridge", "deny", code]) == 0
    t.join(10)
    assert box["r"] == (403, {"error": "denied"})
    assert bridge.read_clients() == []


def test_the_dialog_can_deny(server, monkeypatch):
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: "deny")
    assert call(server, "POST", "/v1/pair", {})[0] == 403


def test_a_second_pending_request_is_429(server):
    t, box = pair_in_thread(server)
    code = wait_pending()["code"]
    assert call(server, "POST", "/v1/pair", {})[0] == 429
    cli.main(["bridge", "deny", code])
    t.join(10)


def test_pairing_times_out_with_408(server, monkeypatch):
    monkeypatch.setattr(bridge, "PAIR_TIMEOUT_S", 0.3)
    assert call(server, "POST", "/v1/pair", {}) == (408, {"error": "timeout"})
    assert bridge.pending() is None


def test_osascript_failure_still_allows_the_shell_path(server, monkeypatch):
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: None)
    t, box = pair_in_thread(server)
    cli.main(["bridge", "approve", wait_pending()["code"]])
    t.join(10)
    assert box["r"][0] == 200


def test_the_dialog_runs_osascript_with_the_message(monkeypatch):
    calls = []

    class P:
        stdout = None
        stderr = None
        returncode = 0

        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def poll(self):
            return 0
    monkeypatch.setattr(bridge.subprocess, "Popen", P)
    assert bridge._dialog("Code 123456.", 120, threading.Event()) is None
    assert calls[0][0] == "osascript" and "Code 123456." in calls[0][2] and "giving up after 120" in calls[0][2]


def test_approve_with_nothing_pending(capsys):
    assert cli.main(["bridge", "approve", "123456"]) == 1
    assert "no pairing request" in capsys.readouterr().err


def test_tokens_file_holds_only_hashes_and_is_private(server):
    tok, cid = bridge.add_client("Teyla for Mac", "d")
    path = bridge.tokens_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    text = path.read_text()
    assert tok not in text and hashlib.sha256(tok.encode()).hexdigest() in text and cid in text


def test_revoke(server):
    a, ida = bridge.add_client("A", "")
    b, idb = bridge.add_client("B", "")
    assert cli.main(["bridge", "revoke", ida]) == 0
    assert bridge.authorized(f"Bearer {a}") is None and bridge.authorized(f"Bearer {b}") == idb
    assert cli.main(["bridge", "revoke", "--all"]) == 0
    assert bridge.read_clients() == []
    assert cli.main(["bridge", "revoke"]) == 2


# --- install and status -----------------------------------------------------------------------

def test_install_writes_a_keepalive_agent_and_uninstall_removes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(ri, "PLIST_PATH", tmp_path / "LaunchAgents" / "x.plist")
    import plistlib
    loaded = []
    lines = bridge.install(load=lambda p, label: loaded.append((p, label)) or "loaded")
    plist = tmp_path / "LaunchAgents" / f"{bridge.LABEL}.plist"
    got = plistlib.loads(plist.read_bytes())
    assert got["Label"] == "com.zaitsew.teyla.bridge" and got["KeepAlive"] is True and got["RunAtLoad"] is True
    assert got["ProgramArguments"][1:] == ["bridge", "serve"]
    assert got["StandardOutPath"] == str(bridge.log_path())
    assert any("wrote" in l for l in lines)
    if sys.platform == "darwin":
        assert loaded == [(plist, bridge.LABEL)]
    unloaded = []
    bridge.uninstall(unload=lambda p, label: unloaded.append(label) or "unloaded")
    assert not plist.exists()


def test_status_reports_listening_and_clients(server, monkeypatch, capsys):
    monkeypatch.setenv("TEYLA_BRIDGE_PORT", str(server.server_address[1]))
    bridge.add_client("A", "")
    assert cli.main(["bridge", "status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["listening"] is True and st["clients"] == 1 and st["port"] == server.server_address[1]
    server.shutdown()
    monkeypatch.setenv("TEYLA_BRIDGE_PORT", "1")
    assert bridge.status()["listening"] is False


# --- the log ----------------------------------------------------------------------------------------

def test_pair_outcomes_are_logged(server, monkeypatch, capsys):
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: "allow")
    call(server, "POST", "/v1/pair", {"client": "Teyla for Mac", "device": "My Mac"})
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: "deny")
    call(server, "POST", "/v1/pair", {})
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: None)
    monkeypatch.setattr(bridge, "PAIR_TIMEOUT_S", 0.3)
    call(server, "POST", "/v1/pair", {})
    err = capsys.readouterr().err
    assert re.search(r"pair request \d{6} from Teyla for Mac \(My Mac\)", err)
    for word in ("allowed", "denied", "timed out"):
        assert re.search(rf"pair \d{{6}} {word}\n", err)


def test_a_second_request_logs_the_429(server, capsys):
    t, box = pair_in_thread(server)
    code = wait_pending()["code"]
    call(server, "POST", "/v1/pair", {})
    cli.main(["bridge", "deny", code])
    t.join(10)
    assert "pair refused: another request is pending" in capsys.readouterr().err


def test_a_client_that_leaves_frees_the_pending_request(server, capsys):
    import socket
    p = server.server_address[1]
    body = json.dumps({"client": "Teyla for Mac", "device": "d"}).encode()
    s = socket.create_connection(("127.0.0.1", p))
    s.sendall(f"POST /v1/pair HTTP/1.1\r\nHost: 127.0.0.1:{p}\r\nContent-Type: application/json\r\n"
              f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    wait_pending()
    s.close()
    for _ in range(60):
        if bridge.pending() is None:
            break
        time.sleep(0.1)
    assert bridge.pending() is None
    t, box = pair_in_thread(server)
    code = wait_pending()["code"]
    assert cli.main(["bridge", "approve", code]) == 0
    t.join(10)
    assert box["r"][0] == 200
    assert re.search(r"pair \d{6} cancelled \(client left\)\n", capsys.readouterr().err)


def test_a_cancelled_request_is_logged(server, monkeypatch, capsys):
    def boom(_s):
        raise KeyboardInterrupt
    monkeypatch.setattr(bridge.time, "sleep", lambda s: boom(s) if s == 0.1 else None)
    with pytest.raises(KeyboardInterrupt):
        bridge.Pairing().request("c", "d")
    assert re.search(r"pair \d{6} cancelled", capsys.readouterr().err)


def _fake_popen(monkeypatch, rc, err="", out=""):
    import io

    class P:
        returncode = rc
        stdout = io.StringIO(out)
        stderr = io.StringIO(err)

        def __init__(self, cmd, **kw):
            pass

        def poll(self):
            return rc
    monkeypatch.setattr(bridge.subprocess, "Popen", P)


def test_dialog_failure_logs_exit_and_stderr(monkeypatch, capsys):
    _fake_popen(monkeypatch, 1, "execution error: no window server\n" + "x" * 500)
    assert bridge._dialog("m", 5, threading.Event()) is None
    err = capsys.readouterr().err
    assert "dialog shown" in err
    line = next(l for l in err.splitlines() if "dialog failed" in l)
    assert "(exit 1): execution error: no window server x" in line
    assert len(line.split("): ", 1)[1]) <= 200


def test_dialog_success_logs_no_failure(monkeypatch, capsys):
    _fake_popen(monkeypatch, 0, out="button returned:Allow, gave up:false")
    assert bridge._dialog("m", 5, threading.Event()) == "allow"
    err = capsys.readouterr().err
    assert "dialog shown" in err and "dialog failed" not in err


def test_missing_osascript_is_logged(monkeypatch, capsys):
    def nope(*a, **k):
        raise FileNotFoundError("osascript")
    monkeypatch.setattr(bridge.subprocess, "Popen", nope)
    assert bridge._dialog("m", 5, threading.Event()) is None
    assert "dialog failed (exit n/a)" in capsys.readouterr().err


def test_refusals_are_logged_without_secrets(server, token, home, capsys):
    call(server, "GET", "/v1/ping", headers={"Origin": "http://evil.example"})
    call(server, "GET", "/v1/ping", host="evil.example")
    call(server, "POST", "/v1/run", {"argv": ["version"]})
    call(server, "POST", "/v1/run", {"argv": ["version"]}, token="not-the-token-SECRET")
    call(server, "POST", "/v1/run", {"argv": ["rm", "-rf", "/very/secret/arg"], "stdin_b64": "c3RkaW4tU0VDUkVU"}, token=token)
    call(server, "POST", "/v1/read", {"path": "../etc/passwd"}, token=token)
    call(server, "POST", "/v1/read", {"path": "gtm/goals.toml"}, token=token)
    call(server, "POST", "/v1/nope", {}, token=token)
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
    c.putrequest("POST", "/v1/run")
    c.putheader("Authorization", f"Bearer {token}")
    c.putheader("Content-Type", "application/json")
    c.putheader("Content-Length", str(bridge.MAX_BODY + 1))
    c.endheaders()
    c.getresponse().read()
    call(server, "POST", "/v1/run", raw=b"{", token=token)
    err = capsys.readouterr().err
    for needle in ("refused 403 GET /v1/ping: origin not allowed", "refused 403 GET /v1/ping: host not allowed",
                   "refused 401 POST /v1/run: missing token", "refused 401 POST /v1/run: unknown token",
                   "refused 403 POST /v1/run: command not allowed (argv0 'rm')", "refused 403 POST /v1/read: path not allowed",
                   "refused 404 POST /v1/read: not found", "refused 404 POST /v1/nope: not found",
                   "refused 413 POST /v1/run: body too large", "refused 400 POST /v1/run: body is not JSON"):
        assert needle in err, needle
    assert token not in err and bridge._sha(token) not in err
    for secret in ("SECRET", "very/secret", "-rf", "c3RkaW4"):
        assert secret not in err


def test_a_rejected_flag_is_not_logged(server, token, capsys):
    call(server, "POST", "/v1/run", {"argv": ["state", "--secret-TOKEN\n2026-11-29T08:12:50 pair 123456 allowed"]}, token=token)
    err = capsys.readouterr().err
    assert "secret-TOKEN" not in err and "pair 123456 allowed" not in err and "refused 403 POST /v1/run" in err
    assert bridge.last_pairing() is None


def test_a_token_never_reaches_the_log(server, monkeypatch, capsys):
    monkeypatch.setattr(bridge, "_dialog", lambda m, t, c: "allow")
    _, out = call(server, "POST", "/v1/pair", {"client": "Teyla for Mac", "device": "d"})
    call(server, "POST", "/v1/list", {"dir": "growth/items"}, token=out["token"])
    err = capsys.readouterr().err
    assert out["token"] not in err and bridge._sha(out["token"]) not in err


def test_network_strings_cannot_forge_log_lines():
    assert bridge._safe("a\nb\r\x1b[31mc\u2028d\x00") == "a b [31mc d"
    assert "\n" not in bridge._safe("x\ny") and len(bridge._safe("y" * 500)) == 80


def test_a_pair_request_logs_one_line_for_hostile_names(capsys):
    box = bridge.Pairing()
    import teyla.bridge as b
    b._log("noop")
    capsys.readouterr()
    b._log(f"pair request 1 from {b._safe(chr(10) + '2026-01-01T00:00:00 pair 1 allowed')} (d)")
    assert capsys.readouterr().err.count("\n") == 1


def test_status_shows_the_last_pairing(server, monkeypatch, capsys, home):
    monkeypatch.setenv("TEYLA_BRIDGE_PORT", str(server.server_address[1]))
    assert "last_pairing" not in bridge.status()
    bridge.log_path().write_text("2026-11-29T08:00:01 pair 111111 allowed\n2026-11-29T08:12:44 pair request 222222 from X (Y)\n"
                                 "2026-11-29T08:12:50 pair 222222 timed out\n2026-11-29T08:13:00 run c version\n")
    assert cli.main(["bridge", "status"]) == 0
    assert "last pairing: timed out at 08:12" in capsys.readouterr().out
    assert cli.main(["bridge", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["last_pairing"] == {"outcome": "timed out", "at": "2026-11-29T08:12:50", "time": "08:12"}


# --- the Swift app's argv ---------------------------------------------------------------------

SWIFT = pathlib.Path(__file__).resolve().parents[1] / "apps" / "mac" / "Teyla"
FIRST = {k[0] for k in bridge.ALLOW}
SKIP_FILES = {"Attention.swift", "CommandBar.swift"}           # string lists that only look like argv


def _string_end(src: str, i: int) -> int:
    """Index just past the string literal that starts at src[i] == '"', interpolations included."""
    i += 1
    while src[i] != '"':
        if src[i] == "\\":
            if src[i + 1] == "(":
                depth, i = 1, i + 2
                while depth:
                    if src[i] == '"':
                        i = _string_end(src, i)
                        continue
                    depth += {"(": 1, ")": -1}.get(src[i], 0)
                    i += 1
                continue
            i += 2
            continue
        i += 1
    return i + 1


def _literal(text: str) -> str:
    return re.sub(r"\\\(.*\)", "x", text[1:-1])


def _elements(body: str) -> list[str]:
    out, depth, start, i = [], 0, 0, 0
    while i < len(body):
        c = body[i]
        if c == '"':
            i = _string_end(body, i)
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            out.append(body[start:i].strip())
            start = i + 1
        i += 1
    if body[start:].strip():
        out.append(body[start:].strip())
    return out


def _argv_of(element_list: list[str]) -> list[str]:
    argv = []
    for e in element_list:
        if e.startswith('"') and _string_end(e, 0) == len(e):
            argv.append(_literal(e))
        elif (m := re.search(r'"', e)):
            argv.append(_literal(e[m.start():_string_end(e, m.start())]))
        else:
            argv.append("x")
    return argv


def swift_argvs() -> list[tuple[str, list[str]]]:
    found = []
    for f in sorted(SWIFT.rglob("*.swift")):
        if f.name in SKIP_FILES:
            continue
        src = f.read_text()
        i = 0
        while i < len(src):
            c = src[i]
            if c == '"':
                i = _string_end(src, i)
                continue
            if c == "/" and src[i:i + 2] == "//":
                i = src.find("\n", i) if "\n" in src[i:] else len(src)
                continue
            if c == "[":
                before = src[:i].rstrip()
                subscript = before[-1:].isalnum() or before[-1:] in "_)]?!"
                word = re.search(r"([A-Za-z]+)$", before)
                if not subscript or (word and word.group(1) in ("return", "in", "case", "else")):
                    depth, j = 1, i + 1
                    while depth:
                        if src[j] == '"':
                            j = _string_end(src, j)
                            continue
                        depth += {"[": 1, "]": -1}.get(src[j], 0)
                        j += 1
                    els = _elements(src[i + 1:j - 1])
                    if els and els[0].startswith('"') and _literal(els[0]) in FIRST:
                        found.append((f"{f.name}: {src[i:j][:90]}", _argv_of(els)))
            i += 1
    return found


def test_the_parser_finds_the_apps_argv():
    found = swift_argvs()
    assert len(found) >= 30, len(found)
    flat = {tuple(a[:2]) for _, a in found}
    for want in (("state", "--json"), ("growth", "activity"), ("asks", "snooze"), ("gtm", "goal"), ("startup", "yc"),
                 ("product", "core"), ("storage", "sweep"), ("note", "link"), ("relay", "pair"), ("growth", "publish")):
        assert want in flat, want


def test_every_argv_the_swift_app_builds_passes_the_allow_list():
    bad = [(where, argv, why) for where, argv in swift_argvs() if (why := bridge.check_argv(argv))]
    assert not bad, bad


# --- review fixes: `--` and the token lock -------------------------------------------------------

def test_dash_dash_cannot_smuggle_a_verb():
    for bad in (["config", "--", "set", "safe.enabled=false"], ["config", "set", "x=1"], ["config", "--json", "--"],
                ["version", "--"], ["version", "--json"], ["growth", "--", "publish"], ["growth", "--json", "publish"],
                ["asks", "--json", "done"], ["asks", "--", "done", "x"], ["gtm", "--", "goal", "add"],
                ["gtm", "goal", "--json", "add"], ["gtm", "goal"], ["product", "--", "set", "p", "a=b"],
                ["state", "--", "x"], ["relay", "--", "on"], ["storage", "--", "sweep"],
                ["startup", "--", "answer"], ["startup", "yc", "x", "--", "answer"], ["startup", "set", "x"],
                ["note", "--", "x"], ["growth", "publish", "--", "x"], ["apply", "x", "--yes", "--", "y"]):
        assert bridge.check_argv(bad) is not None, bad
    for good in (["config"], ["config", "--json"], ["version"], ["answer", "id", "--json", "--", "text"],
                 ["say", "ref", "--json", "--", "-x"], ["dispatch", "p", "--harness", "claude", "--json", "--", "t"],
                 ["startup", "yc", "--", "answer", "id", "box", "text"], ["startup", "yc", "p", "--json"],
                 ["gtm", "goal", "add", "--title=t", "--json"], ["gtm", "goal", "set", "g", "--weekly=a=1"]):
        assert bridge.check_argv(good) is None, good


def test_ask_allowed_with_json_and_question_only():
    assert bridge.check_argv(["ask", "--json", "--", "what is next?"]) is None
    assert bridge.check_argv(["ask", "--json", "--", "--allow-network"]) is None  # free text after `--`
    for bad in (["ask", "--allow-network", "--json", "--", "q"], ["ask", "--allow-network", "--", "q"],
                ["ask", "--json", "--model", "x", "--", "q"], ["ask", "--bogus", "--", "q"]):
        assert bridge.check_argv(bad) is not None, bad


def _bridge_env(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(pathlib.Path(bridge.__file__).resolve().parents[1])
    return env


def test_a_revoke_in_another_process_is_not_undone_by_a_pairing(tmp_path):
    import subprocess
    old, _ = bridge.add_client("Old", "")
    env = _bridge_env(tmp_path)
    new_tok = {}
    with bridge._tokens_locked():
        # a pairing finishes and a separate `teyla bridge revoke --all` runs, both while the lock is held
        pairing = threading.Thread(target=lambda: new_tok.setdefault("t", bridge.add_client("New", "")[0]), daemon=True)
        pairing.start()
        proc = subprocess.Popen([sys.executable, "-m", "teyla", "bridge", "revoke", "--all"], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        assert proc.poll() is None, "the CLI revoke did not wait for the lock"
        assert pairing.is_alive(), "the pairing did not wait for the lock"
    pairing.join(20)
    assert proc.wait(30) == 0
    assert bridge.authorized(f"Bearer {old}") is None          # revoked access is not restored, in either order
    rows = bridge.read_clients()
    assert len(rows) <= 1
    assert stat.S_IMODE(bridge.tokens_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(bridge.lock_path().stat().st_mode) == 0o600


def test_read_console_cache(server, token, home):
    assert read(server, token, "console-cache.json")[0] == 404
    (home / "console-cache.json").write_text('{"a":1}')
    code, out = read(server, token, "console-cache.json")
    assert code == 200 and b64d(out["content_b64"]) == '{"a":1}'
    assert read(server, token, "console-cache.json.bak")[0] == 403
