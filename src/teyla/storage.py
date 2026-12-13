"""`teyla storage` — what agent-driven development is holding on this machine, and the part
of it that is safe to give back.

    teyla storage [--json] [--no-sizes]          the report: disk, worktrees, build output, caches, RAM
    teyla storage clean [--apply] [--auto]       remove the SAFE rows; a dry run unless --apply
    teyla storage sims [--reap] [--dry] [--json] booted simulators: in use or idle; --reap shuts the idle ones down
    teyla storage sweep [--temp] [--dry] [--json] temp build output, old DerivedData, caches, logs (storage_sweep.py)
    teyla storage procs [--kill] [--dry] [--json] dev processes whose worktree or temp folder is gone (storage_procs.py)
    teyla storage apps [--quit] [--dry] [--report] [--days N] [--json]   quit listed apps idle for hours when memory is tight (storage_apps.py)

Parallel agent work leaves a lot behind: dozens of agent worktrees under
`<repo>/.claude/worktrees` and `~/.worktrees` (gigabytes, most of them clean and already on the
remote), and several iOS simulators booted at once. Nothing there is work — it is what a parallel
agent leaves behind when its PR merges.

What counts as SAFE is the rule in the owner's CLAUDE.md, applied mechanically:

- **a worktree** is SAFE when it is clean (`git status --porcelain` empty), its HEAD is on a
  remote branch (`git branch -r --contains HEAD`), nothing has touched it for `idle_days`
  (`agent_idle_days` for a subagent's `.claude/worktrees/agent-*`, which nothing resumes),
  no process has its working directory inside it, it is not locked, its own reflog points
  at no commit that exists nowhere else, no other worktree lives inside it, and it holds no
  git-ignored file that is not build output (`git worktree remove` deletes ignored files
  even without `--force`: a `.env`, local notes). Output includes the Info.plist an XcodeGen
  spec generates (`info: path:`) and a `bin/` holding only Connect IQ compiler output. A pre-0.12 `.teyla/corrections.jsonl` is
  imported into the repo's correction store (~/.teyla/corrections/) first. Every fact is checked again right before removal; the
  tree goes with `git worktree remove` — never `rm` — and without `--force`. The branch is kept.
- **a build directory** (`build`, `.build`, `.next`, `dist`, `target`, `DerivedData`, …) is
  SAFE when git ignores it, tracks nothing inside it, it is not part of a nested clone, no
  LaunchAgent names it, and its repo has been idle for `build_idle_days`. It is output the
  next build writes again.
- **a DerivedData folder** (`~/Library/Developer/Xcode/DerivedData/<Scheme>-<hash>`) is SAFE when
  its `info.plist` names a `WorkspacePath` that is absolute and no longer exists, and nothing in
  the folder has changed for a day, and no `xcodebuild`, Xcode build service or Xcode is running
  (a build writes deep inside, where no mtime the scan reads moves). Agents build iOS apps in
  throwaway worktrees; the worktree goes, its 0.4–0.9 GB of DerivedData stays. A folder without
  an `info.plist` (`ModuleCache.noindex`, `SDKStatCaches.noindex`, …) is a cache every project
  shares: never listed, never removed. A path on a volume that is not mounted is not "gone".

When `lsof` cannot answer, nothing counts as unused and nothing is removed.

Everything else is REVIEW or KEEP, with the command that would clear it: dependency trees
(`node_modules`, `.venv`) break a routine that runs from them until reinstalled; package
caches are cleared by their own tool; session transcripts are what `teyla monitor` reads;
simulators and Docker are managed by their own apps. Teyla never deletes those.

`clean --auto` is what the daily routine runs: it applies only when
`teyla config set storage.auto_clean=true`, and says nothing otherwise. Every removal is
appended to `~/.teyla/storage.log`.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import plistlib
import shutil
import subprocess
import sys
import threading
import time
from xml.parsers.expat import ExpatError

from . import config

LOG_PATH = config.TEYLA_DIR / "storage.log"

# Output the next build writes again. Only ever removed when git ignores the directory.
REGENERABLE = {"build", ".build", ".next", "dist", "target", "DerivedData", ".turbo", ".parcel-cache",
               ".svelte-kit", ".expo", "coverage", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
# Regenerable too, but a launchd routine may run out of them: reported, never removed.
DEPENDENCIES = {"node_modules", ".venv", "venv", "Pods"}
# Never descended into while looking for the two sets above.
_NO_DESCEND = {".git", ".claude", ".worktrees"} | REGENERABLE | DEPENDENCIES
MAX_DEPTH = 4
# Git-ignored entries a worktree may hold that are output, not work. `git worktree remove`
# deletes ignored files without --force, so anything else ignored keeps the tree.
HARMLESS_IGNORED = REGENERABLE | DEPENDENCIES | {"__pycache__", ".swiftpm", ".DS_Store", ".temp", ".cache", ".gradle", ".kotlin", "xcuserdata",
                                                 "next-env.d.ts", ".eslintcache"}
HARMLESS_SUFFIXES = (".xcodeproj", ".tsbuildinfo", ".pyc", ".xcworkspace")
# Session-local permission grants, not work.
HARMLESS_PATHS = {".claude/settings.local.json"}
# Caches that write their own `.gitignore` of `*`: git lists what is inside them file by
# file (`api/.mypy_cache/.gitignore`, `api/.mypy_cache/3.12/`), never the directory itself.
SELF_IGNORING = {".pytest_cache", ".mypy_cache", ".ruff_cache"}
# What the Connect IQ compiler (`monkeyc`) writes into a Garmin project's ignored `bin/`.
CIQ_OUTPUT_SUFFIXES = (".prg", ".prg.debug.xml", ".iq", ".mir", ".mbc", ".mcgen", "-settings.json")
# XcodeGen specs: the plist an `info: path:` names is written again on every `xcodegen generate`.
XCODEGEN_SPECS = ("project.yml", "project.yaml")
# Ignored, but work: moved into the main checkout's copy before the tree goes.
RESCUE = ".teyla/corrections.jsonl"
# A DerivedData folder touched more recently than this may still be written to: a build or the
# indexer writes deep under Build/ and Index.noindex/, which moves no mtime the scan reads, and a
# workspace renamed mid-build looks gone. No build of a workspace that is gone runs for a day.
DERIVED_MIN_IDLE = 86400
# Build/dependency rows smaller than this are counted, not listed, in the text report.
SHOW_MIN = 50 * 1024 ** 2

# Free space below either threshold is a doctor WARN.
LOW_FREE_FRACTION = 0.15
LOW_FREE_BYTES = 25 * 1024 ** 3
# Orphan processes holding more RSS than this are a doctor INFO row.
ORPHAN_INFO_BYTES = 1024 ** 3


# --- small helpers --------------------------------------------------------------

def _git(cwd, *args, timeout=60) -> tuple[int, str]:
    try:
        # --no-optional-locks: a plain `git status` rewrites the index, and the index mtime is
        # how idleness is measured — the scan would otherwise make every tree look fresh.
        r = subprocess.run(["git", "--no-optional-locks", "-C", str(cwd), *args],
                           capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, r.stdout


def du(path) -> int:
    """Bytes on disk under `path` (`du -sk`: follows no symlinks, counts hard links once)."""
    try:
        r = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, timeout=600)
        return int(r.stdout.split()[0]) * 1024 if r.stdout else 0
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return 0


def du_within(path, seconds: float | None) -> int | None:
    """Like `du`, but None when the walk did not finish in `seconds` (None = the usual limit)."""
    try:
        r = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True,
                           timeout=600 if seconds is None else max(0.1, min(600, seconds)))
        return int(r.stdout.split()[0]) * 1024 if r.stdout else 0
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def human(n: int | None) -> str:
    if n is None:
        return "-"
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024 or unit == "T":
            return f"{n:.0f}{unit}" if unit in ("B", "K") else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n}"


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on")


def settings(cfg: dict | None = None) -> dict:
    s = (cfg or config.load()).get("storage") or {}
    def _int(k, d):
        try:
            return int(s.get(k, d))
        except (TypeError, ValueError):
            return d
    return {"auto_clean": _truthy(s.get("auto_clean", False)),
            "idle_days": _int("idle_days", 3), "agent_idle_days": _int("agent_idle_days", 1),
            "build_idle_days": _int("build_idle_days", 14)}


def _conf(cfg: dict | None, key: str):
    return ((cfg if cfg is not None else config.load()).get("storage") or {}).get(key)


def conf_int(cfg: dict | None, key: str, default: int) -> int:
    """`[storage] <key>` as an int; anything that is not a number falls back to the default."""
    try:
        return int(_conf(cfg, key))
    except (TypeError, ValueError):
        return default


def conf_str(cfg: dict | None, key: str, default: str = "") -> str:
    v = _conf(cfg, key)
    return default if v is None else str(v).strip()


def conf_list(cfg: dict | None, key: str) -> list[str]:
    v = _conf(cfg, key)
    if isinstance(v, str):
        v = v.split(",")
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, (list, tuple)) else []


def state_dir(*parts: str) -> pathlib.Path:
    """`~/.teyla/state/<parts>` (`TEYLA_HOME` overrides `~/.teyla`), resolved at call time."""
    base = pathlib.Path(os.environ.get("TEYLA_HOME") or (pathlib.Path.home() / ".teyla")).expanduser()
    return base.joinpath("state", *parts)


def process_commands() -> list[str] | None:
    """The full command line of every process (`ps -Ao command=`). None when ps could not answer:
    "unknown", and nothing that depends on "no process names this" is removed on it."""
    try:
        r = subprocess.run(["ps", "-Ao", "command="], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return r.stdout.splitlines()


def is_agent_worktree(path: str) -> bool:
    """`<repo>/.claude/worktrees/agent-<hex>`: a subagent's isolated checkout. Nothing resumes
    it once its parent has the result, so it is finished sooner than a session's worktree."""
    p = pathlib.PurePath(path)
    return p.name.startswith("agent-") and p.parent.name == "worktrees" and p.parent.parent.name == ".claude"


def process_cwds() -> list[str] | None:
    """The working directory of every process this user can see. A directory some process
    sits in is in use, whatever git says about it. None when lsof could not answer: that
    is "unknown", never "nothing is in use", and nothing is removed on it."""
    try:
        r = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    cwds = {os.path.realpath(line[1:]) for line in r.stdout.splitlines() if line.startswith("n/")}
    return sorted(cwds) or None  # this process has a cwd; an empty answer is a failed one


def _in_use(path: str, cwds: list[str] | None) -> bool:
    if cwds is None:
        return True
    real = os.path.realpath(path)
    return any(c == real or c.startswith(real + os.sep) for c in cwds)


def _mtime(p) -> float:
    try:
        return os.stat(p).st_mtime
    except OSError:
        return 0.0


def newest_mtime(root, limit: float | None = None) -> float:
    """The newest mtime of `root` and anything under it (symlinks not followed). Stops early once
    an entry newer than `limit` is seen: the caller only needs to know the tree is recent."""
    newest = _mtime(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            try:
                m = os.lstat(os.path.join(dirpath, name)).st_mtime
            except OSError:
                continue
            if m > newest:
                newest = m
                if limit is not None and newest > limit:
                    return newest
    return newest


def _idle_days(*paths, now: float | None = None) -> float:
    latest = max((_mtime(p) for p in paths), default=0.0)
    return ((now or time.time()) - latest) / 86400 if latest else 1e9


def repos(root: pathlib.Path, extra: list[pathlib.Path] = ()) -> list[pathlib.Path]:
    """Main checkouts directly under the code root (one level, as the layout says), plus
    `extra` roots that are git repos themselves (the ops root)."""
    found = sorted(p for p in root.iterdir() if p.is_dir() and (p / ".git").is_dir()) if root.is_dir() else []
    return found + [p for p in extra if (p / ".git").is_dir() and p not in found]


# --- worktrees --------------------------------------------------------------------

def _harmless(entry: str) -> bool:
    e = entry.rstrip("/")
    if e in HARMLESS_PATHS:
        return True
    # The entry's own name only: `--ignored=matching` lists an ignored directory as `build/`,
    # so a listed `build/signing.p12` means build/ itself is tracked and that file is not output.
    name = e.rsplit("/", 1)[-1]
    return name in HARMLESS_IGNORED or name.endswith(HARMLESS_SUFFIXES)


def _in_self_ignoring_cache(path: str, entry: str, seen: dict[str, bool]) -> bool:
    """`entry` lies inside a cache the tool itself ignores: its `.gitignore` says only `*`
    and git tracks nothing in it. A directory merely named `.pytest_cache` that holds
    tracked fixtures and an ignored `.env` is not one."""
    parts = entry.rstrip("/").split("/")
    for i, part in enumerate(parts[:-1]):
        if part not in SELF_IGNORING:
            continue
        rel = "/".join(parts[:i + 1])
        if rel not in seen:
            try:
                # rstrip only: git drops trailing spaces, but a leading one is part of the pattern.
                rules = [ln.rstrip() for ln in pathlib.Path(path, rel, ".gitignore").read_text().splitlines()]
            except (OSError, UnicodeDecodeError):
                rules = []
            rc, tracked = _git(path, "ls-files", "--", rel)
            seen[rel] = [r for r in rules if r and not r.startswith("#")] == ["*"] and rc == 0 and not tracked.strip()
        return seen[rel]
    return False


def _connect_iq_output(path: str, entry: str) -> bool:
    """`entry` is an ignored `bin/` directory holding only Connect IQ compiler output, with at
    least one file only the compiler writes (a settings JSON alone could be written by hand;
    a type-check leaves `.mir`/`.mbc` and no `.prg`). A `bin/` of scripts or anything else is work."""
    if not entry.endswith("/") or entry.rstrip("/").rsplit("/", 1)[-1] != "bin":
        return False
    built = False
    for root, dirs, files in os.walk(pathlib.Path(path, entry)):
        if any(os.path.islink(os.path.join(root, d)) for d in dirs):
            return False
        for f in files:
            if f == ".DS_Store":
                continue
            if os.path.islink(os.path.join(root, f)) or not f.endswith(CIQ_OUTPUT_SUFFIXES):
                return False
            built = built or not f.endswith("-settings.json")
    return built


def _spec_info_paths(text: str) -> list[str]:
    """The `path:` that is a direct child of each block-style `info:` key of an XcodeGen spec.
    A `path:` nested deeper (under `properties:`) is plist content, not the generated file."""
    found, info_indent, child_indent = [], None, None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if info_indent is not None:
            if indent <= info_indent:
                info_indent = None
            else:
                if child_indent is None:
                    child_indent = indent
                if indent == child_indent and stripped.startswith("path:"):
                    value = stripped[5:].split(" #", 1)[0].strip().strip("'\"")
                    if value:
                        found.append(value)
                continue
        if stripped == "info:":
            info_indent, child_indent = indent, None
    return found


def _xcodegen_plists(path: str) -> set[str]:
    """Worktree-relative paths of the plists the tracked XcodeGen specs generate."""
    rc, out = _git(path, "ls-files", "-z", "--", *(f":(glob)**/{n}" for n in XCODEGEN_SPECS))
    if rc != 0:
        return set()
    root = pathlib.Path(path).resolve()
    plists = set()
    for spec in filter(None, out.split("\0")):
        try:
            text = pathlib.Path(path, spec).read_text()
        except (OSError, UnicodeDecodeError):
            continue
        for rel in _spec_info_paths(text):
            target = (root / pathlib.PurePosixPath(spec).parent / rel).resolve()
            if target.suffix == ".plist" and target.is_relative_to(root):
                plists.add(target.relative_to(root).as_posix())
    return plists


def ignored_work(path: str) -> tuple[list[str], list[str]]:
    """(ignored entries that are work, files to rescue). `git status` does not show ignored
    files, and `git worktree remove` deletes them without --force: a `.env` holding a key,
    `.teyla/corrections.jsonl`, local notes."""
    rc, out = _git(path, "status", "--porcelain", "--ignored=matching", "--untracked-files=all")
    if rc != 0:
        return ["(git status failed)"], []
    work, rescue, caches, generated = [], [], {}, None
    for line in out.splitlines():
        if not line.startswith("!! "):
            continue
        entry = line[3:].strip().strip('"')
        if _harmless(entry) or _in_self_ignoring_cache(path, entry, caches) or _connect_iq_output(path, entry):
            continue
        if entry.endswith(".plist"):
            if generated is None:
                generated = _xcodegen_plists(path)
            if entry in generated:
                continue
        if entry.rstrip("/") == ".teyla":
            files = [str(p.relative_to(path)) for p in pathlib.Path(path, ".teyla").rglob("*") if p.is_file()]
            if files and all(f == RESCUE for f in files):
                rescue.append(RESCUE)
                continue
        if entry == RESCUE:
            rescue.append(RESCUE)
            continue
        work.append(entry)
    return work, rescue


def _patch_ids(path: str, args: list[str], stdin: str | None = None) -> set[str] | None:
    try:
        # Bytes, not text: a diff carries any file's bytes (a Latin-1 fixture, a binary patch), and
        # decoding one as UTF-8 crashed the daily's `storage clean` on 2026-11-09. patch-id hashes
        # the bytes, so they must reach it unchanged; only its hex output is decoded.
        show = subprocess.run(["git", "--no-optional-locks", "-C", path, *args],
                              input=stdin.encode() if stdin is not None else None,
                              capture_output=True, timeout=300)
        # --verbatim: --stable ignores whitespace, and indentation is meaning in Python or YAML.
        pid = subprocess.run(["git", "-C", path, "patch-id", "--verbatim"], input=show.stdout,
                             capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if show.returncode != 0 or pid.returncode != 0:
        return None
    out = pid.stdout.decode("ascii", errors="replace")
    return {line.split()[0] for line in out.splitlines() if line.strip()}


# Every worktree of one repository shares its remote branches: `git log -p --remotes` over a
# month of history is the expensive half of reflog_only_commits (200 s of a 240 s doctor run on
# a machine with 38 worktrees), and it is the same answer for each of them. Keyed by the common
# git dir and by every remote-tracking ref's tip, so a ref deleted or force-pushed between the
# scan and the re-check right before removal is a miss, never a stale answer. A result computed
# from an earlier `since` covers a later one.
_REMOTE_PATCH_IDS: dict[tuple[str, str], tuple[int, set[str]]] = {}
_REMOTE_LOCKS: dict[tuple[str, str], threading.Lock] = {}   # one computation per repo when its worktrees run together
_REMOTE_LOCKS_GUARD = threading.Lock()


def _remote_patch_ids(path: str, plain: list[str], since: int) -> set[str] | None:
    rc, common = _git(path, "rev-parse", "--git-common-dir")
    rc2, tips = _git(path, "for-each-ref", "--format=%(refname) %(objectname)", "refs/remotes")
    key = ((os.path.realpath(os.path.join(path, common.strip())), tips)
           if rc == 0 and rc2 == 0 and common.strip() else None)
    with _REMOTE_LOCKS_GUARD:
        lock = _REMOTE_LOCKS.setdefault(key, threading.Lock()) if key else threading.Lock()
    with lock:
        hit = _REMOTE_PATCH_IDS.get(key) if key else None
        if hit and hit[0] <= since:
            return hit[1]
        ids = _patch_ids(path, ["log", "-p", *plain, "--no-merges", "--remotes", f"--since={since}"])
        if ids is not None and key:
            _REMOTE_PATCH_IDS[key] = (since, ids)
        return ids


def _automatic_merge(path: str, sha: str) -> bool:
    """True when the merge commit's tree is exactly what git merges on its own."""
    rc, parents = _git(path, "rev-list", "--parents", "-n", "1", sha)
    ps = parents.split()[1:]
    if rc != 0 or len(ps) != 2:
        return False
    rc, tree = _git(path, "rev-parse", f"{sha}^{{tree}}")
    rc2, merged = _git(path, "merge-tree", "--write-tree", ps[0], ps[1])
    return rc == 0 and rc2 == 0 and merged.split()[:1] == tree.split()[:1]


def reflog_only_commits(path: str) -> bool:
    """True when this worktree's own HEAD reflog points at work no branch, tag or remote
    holds — a detached HEAD that committed and moved on. Removing the tree deletes that
    reflog, the last reference to the commit. A commit whose change (patch-id) a remote
    branch already carries is a superseded copy — reset and re-committed, rebased,
    cherry-picked — not work; a merge is work unless its tree is git's own automatic merge."""
    rc, out = _git(path, "reflog", "--format=%H", "HEAD")  # all of it: git's own expiry bounds it
    shas = sorted(set(out.split())) if rc == 0 else []
    if not shas:
        return False
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", path, "rev-list", "--stdin",
                            "--not", "--remotes", "--branches", "--tags"],
                           input="\n".join(shas) + "\n", capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return True
    if r.returncode != 0:
        return True
    orphans = r.stdout.split()
    if not orphans:
        return False
    if len(orphans) > 100:
        return True
    rc, merges = _git(path, "rev-list", "--no-walk", "--merges", *orphans)
    merges = set(merges.split()) if rc == 0 else set(orphans)
    for m in merges:
        if not _automatic_merge(path, m):
            return True  # a conflict resolution or an edit in a merge is work
    orphans = [o for o in orphans if o not in merges]
    if not orphans:
        return False
    rc, dates = _git(path, "show", "-s", "--format=%ct", *orphans)
    try:
        since = min(int(d) for d in dates.split()) - 30 * 86400
    except ValueError:
        return True
    plain = ["--no-color", "--no-textconv", "--no-ext-diff", "--binary", "--format=commit %H"]
    mine = _patch_ids(path, ["show", *plain, *orphans])
    theirs = _remote_patch_ids(path, plain, since)
    if mine is None or theirs is None:
        return True
    return bool(mine - theirs)


def assess(path: str, cwds: list[str] | None, limit: int, others: list[str] = (), locked: bool = False,
           now: float | None = None, deep: bool = True) -> dict:
    """Everything that decides whether a worktree may go. `why` empty = SAFE.

    `deep=False` skips the reflog comparison — the one check that reads history — for a count
    that is only reported (doctor). Anything that removes a tree calls it with deep=True."""
    rc, gitdir = _git(path, "rev-parse", "--absolute-git-dir")
    gitdir = gitdir.strip() if rc == 0 else ""
    idle = _idle_days(path, *(os.path.join(gitdir, p) for p in ("index", "HEAD", os.path.join("logs", "HEAD")) if gitdir),
                      now=now)
    _, st = _git(path, "status", "--porcelain", "--untracked-files=all")
    dirty = len([l for l in st.splitlines() if l.strip()])
    _, on_remote = _git(path, "branch", "-r", "--contains", "HEAD")
    pushed = bool(on_remote.strip())
    work, rescue = ignored_work(path)
    busy = [n for n in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                        "BISECT_LOG", "sequencer") if gitdir and os.path.exists(os.path.join(gitdir, n))]
    real = os.path.realpath(path) + os.sep
    nested = [o for o in others if os.path.realpath(o).startswith(real)]
    why = []
    if not gitdir:
        why.append("git cannot read it")
    if locked:
        why.append("locked")
    if busy:
        why.append(f"a git operation is in progress ({busy[0]})")
    if dirty:
        why.append(f"{dirty} uncommitted change(s)")
    if not pushed:
        why.append("HEAD is on no remote branch")
    reflog_at = len(why)   # where the reflog reason goes: the order of the reasons is stable
    if nested:
        why.append(f"{len(nested)} other worktree(s) inside it")
    if work:
        why.append("ignored files that are not build output: " + ", ".join(work[:4]) + (" …" if len(work) > 4 else ""))
    if cwds is None:
        why.append("could not check for processes (lsof failed)")
    elif _in_use(path, cwds):
        why.append("a process is working in it")
    recent = idle < limit
    if recent:
        why.append(f"touched {idle:.1f}d ago (< {limit}d)")
    # The reflog comparison reads history and is the slowest check by far (78 of 109 s on 81
    # worktrees). It can only change a verdict that is still SAFE, or SAFE-once-idle: a tree
    # that is already kept for another reason keeps that reason, and is not read twice.
    if deep and (not why or (recent and len(why) == 1)) and reflog_only_commits(path):
        why.insert(reflog_at, "its reflog holds commits nothing else contains")
    return {"idle_days": round(idle, 1), "dirty": dirty, "pushed": pushed, "rescue": rescue, "why": why,
            "only_recent": recent and len(why) == 1}


def _parse_worktrees(text: str) -> list[dict]:
    out, cur = [], {}
    for line in text.splitlines() + [""]:
        if not line:
            if cur:
                out.append(cur)
            cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v or True
    return out


def worktrees(repo: pathlib.Path, cwds: list[str] | None, idle_days: int, sizes: bool = True,
              now: float | None = None, agent_idle_days: int | None = None, deep: bool = True) -> list[dict]:
    """Every linked worktree of `repo` (the main checkout is not one), with a verdict."""
    rc, out = _git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return []
    listed = _parse_worktrees(out)
    paths = [w["worktree"] for w in listed if w.get("worktree")]
    rows, checks = [], {}
    for w in listed[1:]:
        path = w.get("worktree")
        if not path:
            continue
        row = {"kind": "worktree", "repo": repo.name, "main": str(repo), "path": path,
               "branch": str(w.get("branch", "")).removeprefix("refs/heads/") or "(detached)"}
        rows.append(row)
        if w.get("prunable") or not os.path.isdir(path):
            # An unmounted volume or a path launchd may not read looks the same: report only.
            row.update(verdict="REVIEW", reason="directory missing; if it is really gone: git -C "
                       f"{repo} worktree prune", action="none", bytes=0, only_recent=False)
            continue
        limit = agent_idle_days if agent_idle_days is not None and is_agent_worktree(path) else idle_days
        checks[path] = (lambda path=path, limit=limit, w=w: assess(
            path, cwds, limit, others=[p for p in paths if p != path], locked=bool(w.get("locked")), now=now, deep=deep))
        row["limit"] = limit
    # A repo may hold dozens of worktrees, and each verdict is a handful of git calls: judge them together.
    from . import bounded
    done = bounded.run(checks, None, workers=WORKTREE_WORKERS)
    for row in rows:
        if row["path"] not in done:
            continue
        out = done[row["path"]]
        if out.error:
            raise out.error
        a, w = out.value, next(w for w in listed[1:] if w.get("worktree") == row["path"])
        row.update({k: a[k] for k in ("idle_days", "dirty", "pushed", "rescue", "only_recent")},
                   locked=bool(w.get("locked")),
                   verdict="KEEP" if a["why"] else "SAFE",
                   reason="; ".join(a["why"]) or (f"clean, on the remote, idle {a['idle_days']:.0f}d"
                                                  + (f"; {RESCUE} is kept in the correction store" if a["rescue"] else "")),
                   action="git worktree remove", bytes=du(row["path"]) if sizes else None)
    return rows


# --- build output -----------------------------------------------------------------

def _find_dirs(repo: pathlib.Path) -> list[pathlib.Path]:
    found = []
    base_depth = len(repo.parts)
    for dirpath, dirnames, _ in os.walk(repo):
        depth = len(pathlib.Path(dirpath).parts) - base_depth
        keep = []
        for d in dirnames:
            if os.path.exists(os.path.join(dirpath, d, ".git")):
                continue  # a nested clone or worktree: its files are not this repo's to judge
            if d in REGENERABLE or d in DEPENDENCIES:
                if not os.path.islink(os.path.join(dirpath, d)):  # a link points at someone else's data
                    found.append(pathlib.Path(dirpath, d))
            elif d not in _NO_DESCEND and depth + 1 < MAX_DEPTH and not os.path.islink(os.path.join(dirpath, d)):
                keep.append(d)
        dirnames[:] = keep
    return found


def repo_idle_days(repo: pathlib.Path, now: float | None = None) -> float:
    """Days since anything happened in the checkout: the index, HEAD, a fetch, a commit."""
    g = repo / ".git"
    rc, ct = _git(repo, "log", "-1", "--format=%ct")
    commit = float(ct.strip()) if rc == 0 and ct.strip().isdigit() else 0.0
    by_files = _idle_days(g / "index", g / "HEAD", g / "FETCH_HEAD", g / "logs" / "HEAD", now=now)
    by_commit = ((now or time.time()) - commit) / 86400 if commit else 1e9
    return min(by_files, by_commit)


SHIPPED_SUFFIXES = (".xcarchive", ".dSYM", ".ipa", ".dmg", ".pkg", ".aab", ".apk")


def _shipped(d: pathlib.Path) -> str:
    """The first archive, symbol bundle or installer under `d` (three levels), or ''."""
    base = len(d.parts)
    for dirpath, dirnames, filenames in os.walk(d):
        for n in dirnames + filenames:
            if n.endswith(SHIPPED_SUFFIXES):
                return n
        if len(pathlib.Path(dirpath).parts) - base >= 3:
            dirnames[:] = []
    return ""


def _names(text: str, path: str) -> bool:
    """`path` appears in `text` as a whole path: followed by /, <, a quote, whitespace or the end
    (a plist's WorkingDirectory has no trailing slash)."""
    import re
    return re.search(re.escape(path) + r"(?=[/<\"'\s]|$)", text) is not None


def launch_references() -> str:
    """The text of every LaunchAgent plist and Teyla wrapper: a build dir named in one is
    something a routine runs, whatever the repo's git activity says."""
    texts = []
    for pat in (pathlib.Path.home() / "Library" / "LaunchAgents").glob("*.plist"), config.TEYLA_DIR.glob("*.sh"):
        for p in pat:
            try:
                texts.append(p.read_text(errors="replace"))
            except OSError:
                pass
    return "\n".join(texts)


def artifacts(repo: pathlib.Path, cwds: list[str] | None, build_idle_days: int, sizes: bool = True,
              now: float | None = None, launched: str = "") -> list[dict]:
    rows = []
    idle = repo_idle_days(repo, now=now)
    # A session in <repo>/.claude/worktrees/x is working in its own tree, not in this checkout.
    own = os.path.realpath(repo / ".claude" / "worktrees") + os.sep
    in_use = _in_use(str(repo), None if cwds is None else [c for c in cwds if not c.startswith(own)])
    for d in _find_dirs(repo):
        rel = str(d.relative_to(repo))
        rc, _ = _git(repo, "check-ignore", "-q", rel)
        if rc != 0:
            continue  # tracked, or not ignored: source, not output
        row = {"kind": "build" if d.name in REGENERABLE else "deps", "repo": repo.name, "main": str(repo),
               "path": str(d), "idle_days": round(idle, 1)}
        why = []
        if d.name in DEPENDENCIES:
            why.append("dependencies — a routine may run from them; reinstall to recreate")
        elif cwds is None:
            why.append("could not check for processes (lsof failed)")
        elif in_use:
            why.append("a process is working in the repo")
        elif str(d) in launched or _names(launched, str(repo)) or _names(launched, os.path.realpath(repo)):
            why.append("a LaunchAgent or Teyla wrapper names this repo")
        elif _shipped(d):
            why.append(f"holds a shipped build ({_shipped(d)}): a rebuild is not the same file")
        elif idle < build_idle_days:
            why.append(f"repo active {idle:.1f}d ago (< {build_idle_days}d)")
        verdict = "SAFE" if not why else ("REVIEW" if d.name in DEPENDENCIES or "shipped" in why[0] else "KEEP")
        row.update(verdict=verdict, reason="; ".join(why) or f"ignored build output, repo idle {idle:.0f}d",
                   action="rm (git-ignored)", bytes=du(d) if sizes else None)
        rows.append(row)
    return rows


# --- orphaned DerivedData ---------------------------------------------------------------

def derived_data_root() -> pathlib.Path:
    return pathlib.Path.home() / "Library" / "Developer" / "Xcode" / "DerivedData"


def _gone(path: str) -> bool:
    """`path` does not exist. An error that is not "no such file" (permissions) and a path on a
    volume that is not mounted are "unknown", never "gone"."""
    parts = pathlib.PurePath(path).parts
    if parts[:2] == (os.sep, "Volumes") and len(parts) > 2 and not os.path.isdir(os.path.join(*parts[:3])):
        return False
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


# The processes that write into DerivedData: a command-line build, Xcode's build services, the app.
XCODE_WRITERS = {"xcodebuild", "XCBBuildService", "SWBBuildService", "Xcode"}


def xcode_writing() -> bool | None:
    """Whether any process that writes into DerivedData is running. A build writes deep under
    Build/ and Index.noindex/, where no mtime the scan reads moves, and a workspace renamed
    mid-build looks gone; so no DerivedData folder goes while one runs. None when ps could not
    answer: "unknown", and nothing is removed on it."""
    try:
        r = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return any(line.strip().rsplit("/", 1)[-1] in XCODE_WRITERS for line in r.stdout.splitlines())


def _derived_orphan(d: pathlib.Path, now: float | None = None) -> tuple[str, str]:
    """(workspace, "") when `d` is a DerivedData folder whose workspace is gone and which nothing
    has touched for DERIVED_MIN_IDLE; ("", why not) otherwise. The scan and the removal both ask."""
    if d.is_symlink() or not d.is_dir():
        return "", "not a plain directory"
    info = d / "info.plist"
    if info.is_symlink() or not info.is_file():
        return "", "no info.plist: a cache every project shares"
    try:
        with info.open("rb") as f:
            info_d = plistlib.load(f)
    except (OSError, ValueError, ExpatError):  # ValueError: plistlib.InvalidFileException
        return "", "info.plist unreadable"
    ws = info_d.get("WorkspacePath") if isinstance(info_d, dict) else None
    if not isinstance(ws, str) or not os.path.isabs(ws):
        return "", "no absolute WorkspacePath"
    if not _gone(ws):
        return "", "its workspace exists"
    try:
        # A build writes under Build/ and Index.noindex/, which moves their mtimes, not the folder's.
        newest = max(_mtime(p) for p in [d, *d.iterdir()])
    except OSError:
        return "", "unreadable"
    age = (now or time.time()) - newest
    if age < DERIVED_MIN_IDLE:
        return "", f"touched {age / 3600:.1f} h ago (< {DERIVED_MIN_IDLE // 3600} h)"
    writing = xcode_writing()
    if writing is not False:
        return "", "an Xcode build is running" if writing else "could not check for Xcode builds (ps failed)"
    return ws, ""


def derived_data(root: pathlib.Path, sizes: bool = True, now: float | None = None,
                 budget: float | None = None, skipped: list | None = None) -> list[dict]:
    """The SAFE rows under `root`: folders whose workspace is gone. Anything else there stays
    in the one `caches()` row for the whole directory. `budget` is the seconds all the `du` walks
    together may take; a folder not measured in time keeps its row with no size, and its name goes
    into `skipped`."""
    if not root.is_dir():
        return []
    deadline = None if budget is None else time.monotonic() + budget
    home = str(pathlib.Path.home())
    rows = []
    for d in sorted(root.iterdir()):
        ws, _ = _derived_orphan(d, now)
        if ws:
            size = None
            if sizes:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    if skipped is not None:
                        skipped.append(d.name)
                else:
                    size = du_within(d, left)
                    if size is None and skipped is not None:
                        skipped.append(d.name)
            rows.append({"kind": "derived", "name": d.name, "path": str(d), "root": str(root), "workspace": ws,
                         "verdict": "SAFE", "reason": f"its workspace is gone: {ws.replace(home, '~', 1)}",
                         "action": "rm", "bytes": size})
    return rows


# --- caches and stores Teyla only reports -------------------------------------------

def _caches() -> list[tuple[str, str, str, str]]:
    """(name, path, verdict, the command or reason). REVIEW = a tool's own cache, cleared by
    that tool; KEEP = not Teyla's to clear."""
    h = str(pathlib.Path.home())
    L = f"{h}/Library"
    return [
        ("Xcode DerivedData", f"{L}/Developer/Xcode/DerivedData", "REVIEW", "rm -rf ~/Library/Developer/Xcode/DerivedData/*   (Xcode rebuilds it; quit Xcode first)"),
        ("iOS simulators", f"{L}/Developer/CoreSimulator/Devices", "REVIEW", "xcrun simctl delete unavailable   (then erase what you no longer use: xcrun simctl delete <udid>)"),
        ("iOS device support", f"{L}/Developer/Xcode/iOS DeviceSupport", "REVIEW", "delete the folders for iOS versions no device of yours runs"),
        ("npm cache", f"{h}/.npm", "REVIEW", "npm cache clean --force"),
        ("pnpm store", f"{L}/pnpm", "REVIEW", "pnpm store prune"),
        ("bun cache", f"{h}/.bun/install/cache", "REVIEW", "bun pm cache rm"),
        ("uv cache", f"{h}/.cache/uv", "REVIEW", "uv cache prune"),
        ("pip cache", f"{L}/Caches/pip", "REVIEW", "pip cache purge"),
        ("Gradle caches", f"{h}/.gradle/caches", "REVIEW", "rm -rf ~/.gradle/caches   (the next Android build downloads again)"),
        ("Homebrew", f"{L}/Caches/Homebrew", "REVIEW", "brew cleanup -s"),
        ("Codex runtimes", f"{h}/.cache/codex-runtimes", "REVIEW", "Codex re-downloads what it needs"),
        ("Hugging Face models", f"{h}/.cache/huggingface", "REVIEW", "huggingface-cli delete-cache   (models you downloaded; pick)"),
        ("Docker", f"{L}/Containers/com.docker.docker", "REVIEW", "docker system prune   (Docker Desktop → Troubleshoot to shrink the disk image)"),
        ("Claude Code transcripts", f"{h}/.claude/projects", "KEEP", "what `teyla monitor` reads"),
        ("Codex sessions", f"{h}/.codex/sessions", "KEEP", "what `teyla monitor` reads"),
        ("Grok sessions", f"{h}/.grok/sessions", "KEEP", "what `teyla monitor` reads"),
        ("Claude desktop VM", f"{L}/Application Support/Claude/vm_bundles", "KEEP", "managed by the Claude app"),
    ]


def caches(sizes: bool = True, cfg: dict | None = None) -> list[dict]:
    """The cache rows. A path that is a symlink into a configured external volume (`[storage] volumes`)
    is measured at its target and reported as `external_bytes`: `bytes` stays None, so nothing that
    adds `bytes` up counts it as internal usage. A dangling link has no row: `volumes` reports it."""
    from . import volumes
    rows = []
    for name, path, verdict, how in _caches():
        if os.path.exists(path):
            row = {"kind": "cache", "name": name, "path": path, "verdict": verdict, "reason": how,
                   "bytes": du(path) if sizes else None}
            vol = volumes.external(path, cfg)
            if vol:
                row.update(volume=vol, bytes=None, external_bytes=du(os.path.realpath(path)) if sizes else None)
            rows.append(row)
    return rows


# --- RAM ------------------------------------------------------------------------------

def booted_simulators() -> list[str]:
    if not shutil.which("xcrun"):
        return []
    try:
        r = subprocess.run(["xcrun", "simctl", "list", "devices", "booted", "-j"], capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    return [d.get("name", "?") for devs in (data.get("devices") or {}).values() for d in devs if d.get("state") == "Booted"]


def memory_by_app(top: int = 8) -> list[tuple[str, int, int]]:
    """(process name, RSS bytes, process count), largest first."""
    try:
        r = subprocess.run(["ps", "-axo", "rss=,comm="], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    agg: dict[str, list[int]] = {}
    for line in r.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        name = parts[1].rsplit("/", 1)[-1]
        a = agg.setdefault(name, [0, 0])
        a[0] += int(parts[0]) * 1024; a[1] += 1
    return sorted(((k, v[0], v[1]) for k, v in agg.items()), key=lambda t: -t[1])[:top]


# --- the report ----------------------------------------------------------------------

def disk(path: pathlib.Path | None = None) -> dict:
    u = shutil.disk_usage(str(path or pathlib.Path.home()))
    return {"total": u.total, "used": u.used, "free": u.free, "free_fraction": u.free / u.total if u.total else 0}


SCAN_WORKERS = 6
WORKTREE_WORKERS = 4   # per repo
# Seconds a probe of the report may take (a repo, `ps`, `simctl`); the size walk gets far more.
REPORT_TIMEOUT = 20
SIZES_TIMEOUT = 300


def scan(root: pathlib.Path | None = None, sizes: bool = True, cfg: dict | None = None,
         cwds: list[str] | None = None, now: float | None = None, deep: bool = True,
         derived_root: pathlib.Path | None = None, repo_timeout: float | None = None) -> dict:
    """The report's data. Repos are scanned side by side. With `repo_timeout`, a repo that has not
    answered by then adds no rows (so nothing in it can be removed) and is named in `unanswered`."""
    from . import bounded
    s = settings(cfg)
    extra = [] if root else [config.ops_root(cfg)]
    root = root or config.code_root(cfg)
    cwds = process_cwds() if cwds is None else cwds
    launched = launch_references()
    wt, art, unanswered = [], [], []

    def scan_repo(repo):
        return (worktrees(repo, cwds, s["idle_days"], sizes=sizes, now=now, agent_idle_days=s["agent_idle_days"], deep=deep),
                artifacts(repo, cwds, s["build_idle_days"], sizes=sizes, now=now, launched=launched))
    found = repos(root, extra)
    done = bounded.run({str(r): (lambda r=r: scan_repo(r)) for r in found}, repo_timeout, workers=SCAN_WORKERS)
    for repo in found:
        out = done[str(repo)]
        if out.error:
            raise out.error
        if out.timed_out:
            unanswered.append(bounded.unanswered(f"repo {repo.name}", repo_timeout))
            continue
        wt += out.value[0]
        art += out.value[1]
    from . import volumes
    # The orphan folders are measured one after another: they share one budget, the probe limit.
    unsized: list[str] = []
    rep = {"root": str(root), "settings": s, "disk": disk(), "worktrees": wt, "artifacts": art,
           "derived": derived_data(derived_root or derived_data_root(), sizes=sizes, now=now,
                                   budget=repo_timeout, skipped=unsized),
           "volumes": volumes.volume_rows(cfg)}
    if unsized:
        unanswered.append(f"DerivedData sizes skipped after {repo_timeout:g} s ({len(unsized)} folder(s) not measured: "
                          f"{', '.join(unsized[:3])}{', ...' if len(unsized) > 3 else ''})")
    if unanswered:
        rep["unanswered"] = unanswered
    return rep


def _rows(rep: dict) -> list[dict]:
    return rep["worktrees"] + rep["artifacts"] + rep.get("derived", [])


def reclaimable(rep: dict) -> int:
    return sum(r.get("bytes") or 0 for r in _rows(rep) if r["verdict"] == "SAFE")


def render(rep: dict, cache_rows: list[dict], sims: list[str], mem: list[tuple[str, int, int]],
           sim_status: dict | None = None, sweep: list[dict] | None = None, orphans: list[dict] | None = None) -> str:
    d, s = rep["disk"], rep["settings"]
    home = str(pathlib.Path.home())
    short = lambda p: p.replace(home, "~", 1)
    L = [f"disk    {human(d['free'])} free of {human(d['total'])} ({d['free_fraction']:.0%})"]
    if rep.get("volumes"):
        from . import volumes
        L = L[:1] + [l for l in volumes.render(rep["volumes"]) if l.startswith("disk")]
    safe = [r for r in _rows(rep) if r["verdict"] == "SAFE"]
    L.append(f"safe    {human(reclaimable(rep))} in {len(safe)} item(s) — `teyla storage clean --apply` removes them"
             + ("" if s["auto_clean"] else "; `teyla config set storage.auto_clean=true` makes the daily routine do it"))
    if rep.get("volumes"):
        from . import volumes
        L += [l for l in volumes.render(rep["volumes"]) if not l.startswith("disk")]
    from . import volumes as _vol
    L += _vol.retired_lines()
    L.append("")
    L.append(f"worktrees ({len(rep['worktrees'])}; SAFE = clean, on the remote, not in use, idle ≥ "
             f"{s['agent_idle_days']}d for agent-*, ≥ {s['idle_days']}d otherwise)")
    recent = [r for r in rep["worktrees"] if r["verdict"] == "KEEP" and r.get("only_recent")]
    for r in sorted((r for r in rep["worktrees"] if r not in recent), key=lambda r: (r["verdict"] != "SAFE", -(r.get("bytes") or 0))):
        L.append(f"  {r['verdict']:6} {human(r.get('bytes')):>6}  {short(r['path'])}  — {r['reason']}")
    if recent:
        size = sum(r.get("bytes") or 0 for r in recent) if rep["worktrees"] and recent[0].get("bytes") is not None else None
        L.append(f"  KEEP   {human(size):>6}  {len(recent)} more, clean and pushed but touched recently — SAFE once idle")
    L.append("")
    L.append(f"build output (git-ignored; SAFE = repo idle ≥ {s['build_idle_days']}d) and dependencies (REVIEW; ≥ {human(SHOW_MIN)} shown)")
    arts = [r for r in rep["artifacts"] if r["verdict"] == "SAFE" or r.get("bytes") is None or r["bytes"] >= SHOW_MIN]
    for r in sorted(arts, key=lambda r: (r["verdict"] != "SAFE", -(r.get("bytes") or 0))):
        L.append(f"  {r['verdict']:6} {human(r.get('bytes')):>6}  {short(r['path'])}  — {r['reason']}")
    if len(arts) < len(rep["artifacts"]):
        L.append(f"  {len(rep['artifacts']) - len(arts)} smaller not shown (--json lists them)")
    if rep.get("derived"):
        L.append("")
        L.append(f"orphaned Xcode DerivedData (SAFE = its workspace is gone, untouched ≥ {DERIVED_MIN_IDLE // 3600} h)")
        for r in sorted(rep["derived"], key=lambda r: -(r.get("bytes") or 0)):
            L.append(f"  {r['verdict']:6} {human(r.get('bytes')):>6}  {short(r['path'])}  — {r['reason']}")
    if cache_rows:
        L.append("")
        L.append("caches and stores (Teyla never deletes these; the command clears them)")
        for r in sorted(cache_rows, key=lambda r: -(r.get("bytes") or 0)):
            if r.get("volume"):   # the data is on the drive: its size is shown there, never as internal
                L.append(f"  {r['verdict']:6} {'ext':>6}  {r['name']:24} on {r['volume']}"
                         + (f" ({human(r['external_bytes'])})" if r.get("external_bytes") is not None else ""))
                continue
            L.append(f"  {r['verdict']:6} {human(r.get('bytes')):>6}  {r['name']:24} {r['reason']}")
    if sweep:
        L.append("")
        L.append("sweepable (`teyla storage sweep` removes these; `--dry` first)")
        for c in sorted(sweep, key=lambda c: -c["bytes"]):
            L.append(f"  {human(c['bytes']):>6}  {c['name']}" + (f" ({c['items']})" if c["items"] > 1 else ""))
    if sim_status and sim_status["booted"]:
        from . import storage_sims
        L.append("")
        L.append(f"booted simulators ({len(sim_status['booted'])}; `teyla storage sims --reap` shuts down the idle ones)")
        for line in storage_sims.render_status(sim_status):
            L.append(f"  {line}")
    if orphans:
        from . import storage_procs
        L.append("")
        L.append(f"orphan processes ({len(orphans)}, {human(storage_procs.total_rss(orphans))} RSS; their worktree or temp folder is gone; "
                 "`teyla storage procs --kill` ends them)")
    L.append("")
    L.append("memory")
    if sims and not (sim_status and sim_status["booted"]):
        L.append(f"  {len(sims)} simulator(s) booted: {', '.join(sims)}")
        if len(sims) > 1:
            L.append("  → each runs a full iOS userland; xcrun simctl shutdown all   (or shut down the ones no session is using)")
    for name, rss, n in mem:
        L.append(f"  {human(rss):>6}  {n:3}× {name}")
    return "\n".join(L)


# --- clean ----------------------------------------------------------------------------

def _log(line: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a") as f:
            f.write(f"{_dt.datetime.now().isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass


def rescue(worktree: str, main: str) -> None:
    """Keep the worktree's `.teyla/corrections.jsonl` records the store lacks. Since 0.12 the
    store is ~/.teyla/corrections/ (teyla/corrections.py), keyed by the main checkout, and
    every record goes in through its scrubber — with `corrections.store = "repo"` too, where
    the store is the main checkout's own file: a raw copy would carry a pre-0.12 prompt's
    secrets into it."""
    from . import corrections
    src = pathlib.Path(worktree, RESCUE)
    if not src.is_file():
        return
    # Bytes, split on \n only: splitlines() also breaks on U+2028, which JSON allows inside a string.
    corrections.import_lines(main, src.read_bytes().split(b"\n"))


def _remove_worktree(r: dict) -> tuple[int, str]:
    # The scan may be minutes old (du ran in between): decide again, on fresh facts.
    cwds = process_cwds()
    rc, out = _git(r["main"], "worktree", "list", "--porcelain")
    listed = _parse_worktrees(out) if rc == 0 else []
    me = next((w for w in listed if w.get("worktree") == r["path"]), None)
    if me is None:
        return 1, "no longer a registered worktree"
    a = assess(r["path"], cwds, r["limit"], others=[w["worktree"] for w in listed if w.get("worktree") != r["path"]],
               locked=bool(me.get("locked")))
    if a["why"]:
        return 1, "changed since the scan: " + "; ".join(a["why"])
    try:
        rescue(r["path"], r["main"])
    except OSError as e:
        return 1, f"could not keep {RESCUE}: {e}"
    # No --force: git refuses a tree with changes the checks above missed.
    return _git(r["main"], "worktree", "remove", r["path"], timeout=600)


def _remove_build(r: dict) -> tuple[int, str]:
    rel = os.path.relpath(r["path"], r["main"])
    if os.path.islink(r["path"]):
        return 1, "is a symlink"
    if _git(r["main"], "check-ignore", "-q", rel)[0] != 0:
        return 1, "no longer git-ignored"
    rc, top = _git(r["path"], "rev-parse", "--show-toplevel")
    if rc != 0 or os.path.realpath(top.strip()) != os.path.realpath(r["main"]):
        return 1, "belongs to another repository"
    rc, tracked = _git(r["main"], "ls-files", "--", rel)
    if rc != 0 or tracked.strip():
        return 1, "git tracks files inside it"
    for dirpath, dirnames, filenames in os.walk(r["path"]):
        if ".git" in dirnames or ".git" in filenames:
            return 1, f"holds a git repository ({os.path.relpath(dirpath, r['path'])})"
    try:
        shutil.rmtree(r["path"])
        return 0, ""
    except OSError as e:
        return 1, str(e)


def _remove_derived(r: dict) -> tuple[int, str]:
    path = pathlib.Path(r["path"])
    # Only a folder directly under the DerivedData dir: never the dir itself, never a path outside it.
    if os.path.normpath(r["root"]) != os.path.normpath(str(path.parent)) or path.name in ("", ".", ".."):
        return 1, "not directly under the DerivedData directory"
    ws, why = _derived_orphan(path)
    if not ws:
        return 1, "changed since the scan: " + why
    try:
        shutil.rmtree(path)  # unlinks a symlink inside it, never follows one
        return 0, ""
    except OSError as e:
        return 1, str(e)


def clean(rep: dict, apply: bool = False) -> list[str]:
    out = []
    for r in _rows(rep):
        if r["verdict"] != "SAFE":
            continue
        if r.get("bytes") is None:
            r["bytes"] = du(r["path"])  # sized here, not in the scan: only what goes is measured
        size = human(r.get("bytes"))
        if not apply:
            out.append(f"would remove {size:>6}  {r['path']}")
            continue
        rc, msg = {"worktree": _remove_worktree, "derived": _remove_derived}.get(r["kind"], _remove_build)(r)
        if rc == 0:
            out.append(f"removed {size:>6}  {r['path']}")
            _log(f"removed {r.get('bytes') or 0} {r['kind']} {r['path']}")
        else:
            out.append(f"kept             {r['path']}: {msg.strip()[:200]}")
    return out


# --- doctor ---------------------------------------------------------------------------

def doctor_checks(cfg: dict | None = None) -> list[dict]:
    """Cheap: free space, and how many worktrees are finished — no sizes."""
    out = []
    d = disk()
    if d["free_fraction"] < LOW_FREE_FRACTION or d["free"] < LOW_FREE_BYTES:
        out.append({"level": "WARN", "name": "storage:disk", "detail": f"{human(d['free'])} free ({d['free_fraction']:.0%})",
                    "fix": "teyla storage   (what is safe to remove, and the command for the rest)", "free": d["free"]})
    else:
        out.append({"level": "OK", "name": "storage:disk", "detail": f"{human(d['free'])} free ({d['free_fraction']:.0%})", "fix": None,
                    "free": d["free"]})
    from . import volumes
    out += volumes.problems(cfg, with_advice=True)
    from . import storage_offload
    out += storage_offload.problems()
    volumes.write_hook_file(cfg)
    s = settings(cfg)
    rep = scan(sizes=False, cfg=cfg, deep=False)
    n = sum(1 for r in rep["worktrees"] if r["verdict"] == "SAFE")
    if n >= 5 and not s["auto_clean"]:
        out.append({"level": "WARN", "name": "storage:worktrees",
                    "detail": f"{n} worktree(s) are finished (clean, on the remote, idle ≥ {s['agent_idle_days']}d agent / {s['idle_days']}d session)",
                    "fix": "teyla storage clean --apply   (or: teyla config set storage.auto_clean=true)"})
    elif n:
        out.append({"level": "INFO", "name": "storage:worktrees", "detail": f"{n} finished worktree(s)"
                    + ("; the daily routine removes them" if s["auto_clean"] else ""), "fix": "teyla storage clean --apply"})
    try:
        from . import storage_procs
        orphans = storage_procs.find(cfg)["orphans"]
        held = storage_procs.total_rss(orphans)
    except Exception:   # an INFO row must never break doctor
        orphans, held = [], 0
    if held > ORPHAN_INFO_BYTES:
        out.append({"level": "INFO", "name": "storage:orphans",
                    "detail": f"{len(orphans)} orphan process(es) hold {human(held)} RSS (their worktree or temp folder is gone)",
                    "fix": "teyla storage procs --kill"})
    return out


# --- CLI ------------------------------------------------------------------------------

def cmd_storage(args):
    cfg = config.load()
    if args.action == "procs":
        from . import storage_procs
        return storage_procs.cmd_procs(args, cfg)
    if args.action == "apps":
        from . import storage_apps
        return storage_apps.cmd_apps(args, cfg)
    if args.action == "sims":
        from . import storage_sims
        return storage_sims.cmd_sims(args, cfg)
    if args.action == "sweep":
        from . import storage_sweep
        return storage_sweep.cmd_sweep(args, cfg)
    if args.action == "offload":
        from . import storage_offload
        return storage_offload.cmd_offload(args, cfg)
    if args.action == "fallback":
        from . import storage_fallback
        return storage_fallback.cmd_fallback(args, cfg)
    if args.action == "clean":
        if args.auto and not settings(cfg)["auto_clean"]:
            return 0
        applying = args.apply or args.auto
        # A dry run is bounded; a removal waits for every repo, since a repo that is not read is not cleaned.
        rep = scan(sizes=False, cfg=cfg, repo_timeout=None if applying else REPORT_TIMEOUT)
        lines = clean(rep, apply=applying)
        if not (args.quiet and not lines):
            for line in lines or ["nothing is safe to remove"]:
                print(line)
            if not applying and lines:
                print(f"dry run: {human(reclaimable(rep))} — `teyla storage clean --apply` removes these")
            for line in rep.get("unanswered", []):
                print(line)
        return 0
    sizes = not args.no_sizes
    from . import bounded, storage_procs, storage_sims, storage_sweep, volumes
    limit = SIZES_TIMEOUT if sizes else REPORT_TIMEOUT

    def sim_report():
        booted = booted_simulators()
        return booted, (storage_sims.status(record=False) if booted else {"booted": [], "error": None})
    # The probes do not depend on each other: run them side by side, each with its own limit. The scan
    # bounds each repo itself, so it has no limit of its own and always returns a report.
    parts = bounded.run({
        "worktrees and build output": lambda: scan(sizes=sizes, cfg=cfg, repo_timeout=limit),
        "caches": lambda: caches(sizes=sizes, cfg=cfg),
        "simulators": sim_report,
        "memory": memory_by_app,
        "sweepable": lambda: storage_sweep.sweepable(cfg) if sizes else None,
        "orphan processes": lambda: storage_procs.find(cfg)["orphans"],
    }, limit, limits={"worktrees and build output": None})
    unanswered = []
    for name, out in parts.items():
        if out.error:
            raise out.error
        if out.timed_out:
            unanswered.append(bounded.unanswered(name, limit))
    got = lambda name, default: default if parts[name].timed_out else parts[name].value
    rep = parts["worktrees and build output"].value
    unanswered = rep.pop("unanswered", []) + unanswered
    volumes.write_hook_file(cfg)
    cache_rows = got("caches", [])
    sims, sim_status = got("simulators", ([], {"booted": [], "error": None}))
    mem = got("memory", [])
    sweep = got("sweepable", None)
    orphans = got("orphan processes", [])
    if args.json:
        rep["caches"] = cache_rows; rep["simulators_booted"] = sims
        rep["simulators"] = sim_status["booted"]; rep["sweepable"] = sweep or []
        rep["orphan_processes"] = orphans
        rep["memory"] = [{"name": n, "rss": b, "count": c} for n, b, c in mem]
        rep["reclaimable"] = reclaimable(rep)
        if unanswered:
            rep["unanswered"] = unanswered
        print(json.dumps(rep, indent=2))
    else:
        print(render(rep, cache_rows, sims, mem, sim_status, sweep, orphans))
        for line in unanswered:
            print(line)
    return 0


def register(sp):
    q = sp.add_parser("storage", help="what agent work holds on disk and in RAM, and removing the part that is safe to")
    q.set_defaults(fn=cmd_storage)
    q.add_argument("action", nargs="?", choices=["report", "clean", "sims", "sweep", "procs", "apps", "offload", "fallback"], default="report")
    q.add_argument("--json", action="store_true")
    q.add_argument("--no-sizes", action="store_true", help="report: skip `du` (fast; verdicts only)")
    q.add_argument("--apply", action="store_true", help="clean: remove the SAFE rows (default: dry run)")
    q.add_argument("--auto", action="store_true", help="clean: apply only if storage.auto_clean is true; silent otherwise (the daily routine)")
    q.add_argument("--quiet", action="store_true", help="clean: print nothing when nothing was removed; sims/sweep/procs: print only what was done")
    q.add_argument("--reap", action="store_true", help="sims: shut down idle simulators and delete old ones matching storage.sim_prune_pattern")
    q.add_argument("--dry", action="store_true", help="sims --reap / sweep / procs --kill / apps --quit: say what would be done, do nothing")
    q.add_argument("--kill", action="store_true", help="procs: end the orphan processes (SIGTERM, then SIGKILL after 10 s); default: list them")
    q.add_argument("--to", help="offload: the mount point of the external drive (dry run unless --apply)")
    q.add_argument("--only", help="offload: one candidate only (its name, e.g. gradle-caches)")
    q.add_argument("--with-app-data", action="store_true", help="offload: also move simulators and virtual devices, which can hold data that exists nowhere else")
    q.add_argument("--restore", action="store_true", help="fallback: switch links back to the drive that returned and delete their internal fallback folders (dry run unless --apply)")
    q.add_argument("--purge", action="store_true", help="fallback: list the internal fallback folders left after a drive came back (simulators and AVDs are kept until now); --purge --apply deletes them")
    q.add_argument("--keep", action="store_true", help="offload --apply: keep each original until --finalize")
    q.add_argument("--undo", metavar="PATH", help="offload: copy a moved path back to the internal disk and remove its link")
    q.add_argument("--delete-drive-copy", action="store_true", help="offload --undo: also delete the copy on the drive")
    q.add_argument("--recover", action="store_true", help="offload: finish or roll back an offload a crash left half done")
    q.add_argument("--finalize", action="store_true", help="offload: delete the originals --keep kept")
    q.add_argument("--temp", action="store_true", help="sweep: only the temp build output (the hourly agent)")
    q.add_argument("--quit", action="store_true", help="apps: quit every eligible listed app now, whatever the memory (default: list the apps)")
    q.add_argument("--report", action="store_true", help="apps: per app, from the journal, how many quits and how much memory freed")
    q.add_argument("--days", type=int, default=7, help="apps --report: how many days back (default 7)")
    return q
