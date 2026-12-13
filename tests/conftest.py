"""Suite-wide safety net. Every test starts outside safe mode and away from the real
~/.teyla/config.toml (and the update records beside it): config.load() is called from deep
inside products, routines, models and doctor, and a work laptop with `[safe] enabled = true`
(or TEYLA_SAFE=1 in the shell) would otherwise change what they do.

TEYLA_HOME points into a tmp dir for every test, so code that resolves ~/.teyla at call time
(the correction store, the control plane) cannot write to the real one even when a test
forgets to isolate HOME. On 2026-09-29 two hook tests that predate the store wrote five
records into the real ~/.teyla/corrections/ before this existed. Tests that exercise
HOME-based resolution unset it themselves."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

from teyla import config, growth_engage, growth_publish, load, net, providers, routine_install, startup, update
from teyla.control import triggers
from teyla.adapters import claude_code, codex, cursor, grok, hermes


# --- the real heavy links must never move -------------------------------------------------------------------------
# On 2026-12-13 a gate run pointed this Mac's six real heavy links (simulators, DerivedData, Android SDK, AVDs, Gradle
# caches and wrapper) into a pytest temp dir: a test ran the `teyla load --admit` path against the real home folder.
# The links are read here, at import, before any patching, and compared when the session ends.
REAL_HOME = pathlib.Path.home()
REAL_LINK_PATHS = ("Library/Developer/CoreSimulator/Devices", "Library/Developer/Xcode/DerivedData", "Library/Android/sdk",
                   ".android/avd", ".gradle/caches", ".gradle/wrapper")


def _read_real_links() -> dict:
    out = {}
    for rel in REAL_LINK_PATHS:
        p = REAL_HOME / rel
        try:
            out[str(p)] = os.readlink(p) if os.path.islink(p) else ("dir" if os.path.isdir(p) else None)
        except OSError:
            out[str(p)] = None
    return out


_REAL_LINKS_AT_START = _read_real_links()


def pytest_sessionfinish(session, exitstatus):
    now = _read_real_links()
    if now != _REAL_LINKS_AT_START:
        changed = {k: (_REAL_LINKS_AT_START[k], now[k]) for k in now if now[k] != _REAL_LINKS_AT_START[k]}
        print(f"\nFATAL: a test changed this Mac's real heavy links: {changed}", file=sys.stderr)
        session.exitstatus = 1


@pytest.fixture(autouse=True)
def _never_the_real_home_for_volumes(request, tmp_path_factory, monkeypatch):
    """`volumes.home()` is an empty tmp folder whenever HOME is still the real one (a test that sets HOME gets its
    own), so no test sees or moves the real heavy links. The guard's automatic switch and restore are no-ops, except
    in the module that tests them, which runs them against a tmp home."""
    from teyla import storage_fallback, volumes
    empty = tmp_path_factory.mktemp("volumes-empty-home")
    monkeypatch.setattr(volumes, "home", lambda: empty if pathlib.Path.home() == REAL_HOME else pathlib.Path.home())
    if request.module.__name__.rpartition(".")[2] != "test_storage_fallback":
        monkeypatch.setattr(storage_fallback, "auto_switch", lambda cfg=None: ([], ""))
        monkeypatch.setattr(storage_fallback, "auto_restore", lambda cfg=None: None)


@pytest.fixture(autouse=True)
def _testflight_cache_in_tmp(tmp_path_factory, monkeypatch):
    # `teyla testflight` writes ~/.teyla/testflight.json from `config.TEYLA_DIR`, which TEYLA_HOME does not move:
    # without this, every testflight test overwrote this Mac's cache with fixture rows.
    from teyla import testflight
    path = tmp_path_factory.mktemp("testflight-cache") / "testflight.json"
    monkeypatch.setattr(testflight, "cache_path", lambda: path)


@pytest.fixture(autouse=True)
def _teyla_home_in_tmp(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("TEYLA_HOME", str(tmp_path_factory.mktemp("teyla-home")))
    # corrections.grok_headless reads Grok's session store; never this Mac's ~/.grok.
    monkeypatch.setenv("GROK_HOME", str(tmp_path_factory.mktemp("grok-home")))
    monkeypatch.delenv("GROK_SESSION_ID", raising=False)
    # `teyla playbook brief` reads the owner's card library; a test sees an empty one unless it sets TEYLA_PLAYBOOK_ROOT.
    monkeypatch.setenv("TEYLA_PLAYBOOK_ROOT", str(tmp_path_factory.mktemp("playbook-root")))
    # The suite runs from inside agent sessions; `startup.in_agent_session` must read as a person's shell unless a test
    # sets one of these itself (a growth log from an agent is only "claimed").
    for var in startup.AGENT_ENV:
        monkeypatch.delenv(var, raising=False)
    # The capture hook skips headless runs by these (corrections.headless); a suite started
    # from `claude -p` or `hermes -z` would otherwise see every hook test record nothing.
    for var in ("CLAUDE_CODE_ENTRYPOINT", "HERMES_YOLO_MODE", "HERMES_ACCEPT_HOOKS", "HERMES_INTERACTIVE",
                "HERMES_SINGLE_QUERY_SESSION"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _no_real_claude_agents(monkeypatch):
    """`teyla answer` asks `claude agents --json` whether a session is running. The suite never asks this Mac's
    Claude: no session is running unless a test says so."""
    from teyla import answer
    monkeypatch.setattr(answer, "claude_agents", lambda: [])


@pytest.fixture(autouse=True)
def _guard_tests_ignore_the_real_drive_links(request, tmp_path, monkeypatch):
    """The guard's volume check reads ~/Library/... links. With the external drive detached those dangle and
    every admission test in these modules failed. They get an empty home; tests that need links set HOME."""
    if request.module.__name__.rpartition(".")[2] in ("test_load", "test_guard_queue"):
        empty = tmp_path / "guard-empty-home"
        empty.mkdir()
        monkeypatch.setenv("HOME", str(empty))


@pytest.fixture(autouse=True)
def _no_real_footprints(monkeypatch):
    """`load.snapshot` reads each pid's footprint from the kernel; the suite's fake `ps` rows carry pids that
    belong to real processes here. Tests that exercise the provider pass their own or call native_footprints."""
    monkeypatch.setattr(load, "default_footprints", lambda pids: {})


@pytest.fixture(autouse=True)
def _no_real_config(tmp_path, monkeypatch):
    monkeypatch.delenv("TEYLA_SAFE", raising=False)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "conftest-config.toml")
    # update.py records what `teyla update` installed; a test must never write the real one.
    monkeypatch.setattr(update, "CHECK_PATH", tmp_path / "conftest-update-check.json")
    monkeypatch.setattr(update, "INSTALLED_PATH", tmp_path / "conftest-installed.json")
    # ...nor read the provenance of whatever `teyla` this interpreter has installed.
    monkeypatch.setattr(update, "_dist_commit", lambda: None)
    # ...nor read the owner's admin keys and call the providers' cost APIs (`teyla spend`).
    monkeypatch.setattr(providers, "keychain", lambda service: None)
    net.allow_for_this_command(False)
    yield
    net.allow_for_this_command(False)


@pytest.fixture(autouse=True)
def _no_real_transcripts(tmp_path_factory, monkeypatch):
    """Every adapter reads an empty, missing root unless the test hands it one. `doctor.checks()`
    loads the last week's sessions of every harness; before this it parsed this Mac's real
    ~/.claude/projects, ~/.codex and ~/.grok — the doctor tests took 184 s under load and
    depended on whatever transcripts the machine happened to hold."""
    none = tmp_path_factory.mktemp("no-transcripts")
    for mod in (claude_code, codex, cursor, grok, hermes):
        monkeypatch.setattr(mod, "DEFAULT_ROOT", str(none / mod.__name__.rsplit(".", 1)[-1]))
    monkeypatch.setattr(codex, "DEFAULT_ARCHIVE_ROOT", str(none / "codex-archive"))


@pytest.fixture(autouse=True)
def _no_real_crash_reports(monkeypatch):
    """`teyla crash`, doctor's `machine:crash` and the digest read /Library/Logs/DiagnosticReports; a test
    must not depend on whether this Mac has panicked this week. Tests that want reports pass roots."""
    from teyla import crash
    monkeypatch.setattr(crash, "DEFAULT_ROOTS", [])


@pytest.fixture(autouse=True)
def _no_real_policy_file(tmp_path_factory, monkeypatch):
    """The story miner reads the owner's ~/.agents/POLICY.md by default; a test hands it a file or nothing."""
    from teyla import growth_stories
    monkeypatch.setattr(growth_stories, "DEFAULT_POLICY", str(tmp_path_factory.mktemp("no-policy") / "POLICY.md"))


_LAUNCHCTL_WRITES = {"bootstrap", "bootout", "load", "unload", "enable", "disable", "kickstart", "kill", "remove", "submit"}


@pytest.fixture(autouse=True)
def _no_real_launchd(tmp_path_factory, monkeypatch):
    """No test reaches this Mac's launchd or ~/Library/LaunchAgents, whatever its own fixture forgets.

    On 2026-10-10 a runs_root test isolated only routine_install.WRAPPER_PATH. Its install() wrote the
    real daily.sh (naming the fake /opt/tools/bin/teyla) and the real daily and weekly plists, and,
    since its config had the optional agents off, booted out and deleted the real sims, sweep and
    load agents. The machine ran a day without its guard and sweep, filled its disk and hung.

    Every Path constant of routine_install and control.triggers under the real home is moved into
    a tmp home; `_real_launch_agents` names a directory nothing is written to, so `_load` and
    `_unload` refuse any plist a test did not stub them for; and a launchctl verb that changes
    launchd fails the test. A test that runs a fake launchctl first on PATH sets
    TEYLA_LAUNCHD_ANY_HOME=1, as before."""
    home = tmp_path_factory.mktemp("launchd-home")
    real = pathlib.Path.home()
    for mod in (routine_install, triggers):
        for name, value in list(vars(mod).items()):
            if isinstance(value, pathlib.Path) and value.is_relative_to(real):
                monkeypatch.setattr(mod, name, home / value.relative_to(real))
    monkeypatch.setattr(routine_install, "_real_launch_agents", lambda: home / "no-real-launchd")
    real_run = subprocess.run

    def run(cmd, *a, **k):
        argv = cmd if isinstance(cmd, (list, tuple)) else str(cmd).split()
        if (argv and os.path.basename(str(argv[0])) == "launchctl" and len(argv) > 1
                and str(argv[1]) in _LAUNCHCTL_WRITES and os.environ.get("TEYLA_LAUNCHD_ANY_HOME") != "1"):
            raise AssertionError(f"a test reached the real launchctl: {' '.join(map(str, argv))}")
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", run)


@pytest.fixture(autouse=True)
def _no_real_git_clone(monkeypatch):
    """No test clones from a remote. `plugin_install` clones github.com when it applies offer O6; the web test of
    that offer forgot to stub it and passed only while the clone beat its 10 s client timeout. `pytest.fail` is
    not an `Exception`, so the code under test cannot turn the refusal into a "plugin not installed" line. In a
    thread it is only a warning, so the teardown fails the test as well."""
    real_run = subprocess.run
    refused: list[str] = []

    def run(cmd, *a, **k):
        argv = [str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else str(cmd).split()
        if (argv and os.path.basename(argv[0]) == "git" and "clone" in argv
                and any(x.startswith(("https://", "http://", "ssh://", "git://", "git@")) for x in argv)):
            refused.append(f"a test reached a real git clone: {' '.join(argv)}: stub the call that clones")
            pytest.fail(refused[-1])
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "run", run)
    yield
    assert not refused, refused[0]


_PROCESS_TOOLS = {"osascript", "killall", "pkill"}


def _refused_call(what):
    def refuse(*a, **k):
        raise AssertionError(f"a test reached a real {what}: inject a fake (or mark the test "
                             "@pytest.mark.real_process_calls if it deliberately exercises one)")
    return refuse


def _real_kill_guard(real_kill, spawned=()):
    """`spawned` holds the pids of the processes this test started: signalling its own child (a subprocess
    timeout kills it, then waits) is allowed; a pid it did not start is not."""
    def kill(pid, sig):
        if sig == 0 or pid in spawned:  # a liveness probe signals nothing; a child of the test is the test's own
            return real_kill(pid, sig)
        raise AssertionError(f"a test sent signal {sig} to pid {pid} with the real os.kill: inject a fake `kill` "
                             "(mark the test @pytest.mark.real_process_calls only if it signals its own child)")
    return kill


@pytest.fixture(autouse=True)
def _no_real_kill_quit_or_notify(request, monkeypatch):
    """A test never signals a process, quits an app or runs osascript, killall, pkill or a launchctl write.

    `storage_procs.Ctx.kill` and `guard.Env.quit_app` take their real defaults at class-definition time, so a test
    that builds either without naming the field (tests/test_guard.py built an Env with no `quit_app`) would act
    on this Mac's real processes the day a code path reached it. The real os.kill, the AppKit quit, and the
    subprocess spawn of those tools now raise AssertionError. A test that deliberately exercises a fake of its own
    needs nothing; one that must reach the real thing (its own child process, a fake tool first on PATH) carries
    `@pytest.mark.real_process_calls`."""
    if request.node.get_closest_marker("real_process_calls"):
        return
    from teyla import guard, storage_apps, storage_procs
    real_kill, real_quit = os.kill, storage_apps.quit_bundle
    quit_refused = _refused_call("app quit (storage_apps.quit_bundle)")
    spawned: set[int] = set()
    kill_guard = _real_kill_guard(real_kill, spawned)
    monkeypatch.setattr(os, "kill", kill_guard)
    monkeypatch.setattr(storage_apps, "quit_bundle", quit_refused)
    # The dataclass __init__ of Ctx and Env holds the real callables as default arguments: replace those too.
    for cls in (storage_procs.Ctx, guard.Env):
        defaults = cls.__init__.__defaults__ or ()
        monkeypatch.setattr(cls.__init__, "__defaults__", tuple(
            kill_guard if d is real_kill else quit_refused if d is real_quit else d for d in defaults))
    real_popen = subprocess.Popen

    class Popen(real_popen):
        def __init__(self, cmd, *a, **k):
            argv = cmd if isinstance(cmd, (list, tuple)) else str(cmd).split()
            tool = os.path.basename(str(argv[0])) if argv else ""
            if tool in _PROCESS_TOOLS or (tool == "launchctl" and os.environ.get("TEYLA_LAUNCHD_ANY_HOME") != "1"
                                          and len(argv) > 1 and str(argv[1]) in _LAUNCHCTL_WRITES):
                raise AssertionError(f"a test reached the real {tool}: {' '.join(map(str, argv))}")
            super().__init__(cmd, *a, **k)
            spawned.add(self.pid)
    monkeypatch.setattr(subprocess, "Popen", Popen)


@pytest.fixture(autouse=True)
def _no_real_disk(monkeypatch):
    """`load.snapshot` reads the free space of the real home volume. A verdict in a test must not
    depend on how full this Mac is, and `guard tick` must never sweep it. Tests pass disk_free_bytes."""
    from teyla import load
    monkeypatch.setattr(load, "disk_free", lambda: None)


@pytest.fixture(autouse=True)
def _no_real_asks_sources(tmp_path_factory, monkeypatch):
    """`teyla asks` reads the Claude desktop app's session metadata and the reminders file. A test
    that forgets to hand it a root must see an empty machine, not this Mac's open questions."""
    from teyla import asks, remind
    none = tmp_path_factory.mktemp("no-asks")
    monkeypatch.setenv("TEYLA_CLAUDE_SESSIONS", str(none / "claude-code-sessions"))
    # ...and the scheduled tasks that decide whether an ask from a job is still wanted.
    monkeypatch.setattr(asks, "_schedule_home", lambda: none / "home")
    monkeypatch.setattr(remind, "REMINDERS_PATH", none / "reminders.toml")


@pytest.fixture(autouse=True)
def _no_real_claude_for_state_brief(monkeypatch):
    """`teyla state` starts a detached refresh that runs `claude -p` and another that runs `gh`; no test may
    start either."""
    from teyla import backlog, portfolio, state
    monkeypatch.setattr(backlog, "spawn_refresh", lambda *a, **k: None)
    monkeypatch.setattr(portfolio, "spawn_refresh", lambda *a, **k: None)
    from teyla import console
    monkeypatch.setattr(console, "spawn_refresh", lambda *a, **k: False)
    monkeypatch.setattr(backlog, "default_runner", lambda argv: (127, "", "a test reached the real gh"))

    def _refuse(*a, **k):
        raise AssertionError("a test reached the real claude; monkeypatch state._run_claude")
    monkeypatch.setattr(state, "_spawn_brief_refresh", lambda *a, **k: None)
    monkeypatch.setattr(state, "_run_claude", _refuse)


@pytest.fixture
def fake_code_root(monkeypatch):
    """Every directory directly under /Users/someone/repos is an unregistered git checkout under
    code_root, so the placeholder paths the asks and state tests use keep their repo name as the
    product without a real tree on disk."""
    from teyla import registry
    root = pathlib.Path("/Users/someone/repos")
    monkeypatch.setattr(config, "code_root", lambda cfg=None: root)
    monkeypatch.setattr(registry, "_is_checkout", lambda d: d.parent == root)
    return root


# --- `teyla start`: a whole fake machine ------------------------------------------------------

class FakeHome:
    """A temporary HOME with generic Claude Code / Codex session stores and builders for synthetic
    transcripts. Nothing here names a real product, person or path."""

    def __init__(self, home: pathlib.Path):
        self.home = home
        self.projects = home / ".claude" / "projects"

    @property
    def settings(self) -> pathlib.Path:
        return self.home / ".claude" / "settings.json"

    @staticmethod
    def ts(age_days: float, step: int = 0) -> str:
        import datetime as dt
        t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=age_days) + dt.timedelta(seconds=step)
        return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    @staticmethod
    def usage(cread=0, out=0, inp=0, cwrite=0) -> dict:
        return {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": cread,
                "cache_creation_input_tokens": cwrite}

    def _write(self, path: pathlib.Path, records: list[dict]) -> None:
        import json
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def _assistant(self, ts: str, mid: str, model: str, usage: dict, tools=()) -> dict:
        content = [{"type": "text", "text": "ok"}]
        content += [{"type": "tool_use", "id": f"toolu_{mid}_{n}", "name": t, "input": {}} for n, t in enumerate(tools)]
        return {"type": "assistant", "timestamp": ts, "cwd": "/work/demo", "message": {
            "id": mid, "role": "assistant", "model": model, "usage": usage, "content": content}}

    def session(self, sid: str, messages: list[tuple[str, dict]], project: str = "-work-demo", age_days: float = 2.0) -> pathlib.Path:
        """A Claude Code transcript: one assistant message per (model, usage) pair."""
        recs = [self._assistant(self.ts(age_days, i), f"{sid}-m{i}", model, usage)
                for i, (model, usage) in enumerate(messages)]
        p = self.projects / project / f"{sid}.jsonl"
        self._write(p, recs)
        return p

    def subagent(self, sid: str, agent: str, model: str, usage: dict, explicit: str | None = None,
                 kind: str = "general-purpose", tools=(), project: str = "-work-demo", age_days: float = 2.0) -> None:
        """One subagent call of session `sid`. `explicit`: the model the Agent call named (None: it named none)."""
        import json
        d = self.projects / project / sid / "subagents"
        self._write(d / f"agent-{agent}.jsonl", [self._assistant(self.ts(age_days, 1), f"{agent}-m0", model, usage, tools)])
        meta = {"agentType": kind, "description": "d", "toolUseId": f"toolu_{agent}"}
        if explicit:
            meta["model"] = explicit
        (d / f"agent-{agent}.meta.json").write_text(json.dumps(meta))

    def codex_session(self, sid: str, model: str, input_tokens: int, output_tokens: int, age_days: float = 2.0) -> None:
        import json
        import datetime as dt
        day = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=age_days))
        p = self.home / ".codex" / "sessions" / day.strftime("%Y/%m/%d") / f"rollout-{day.strftime('%Y-%m-%dT%H-%M-%S')}-{sid}.jsonl"
        self._write(p, [
            {"type": "session_meta", "timestamp": self.ts(age_days), "payload": {"id": sid, "cwd": "/work/demo"}},
            {"type": "turn_context", "timestamp": self.ts(age_days, 1), "payload": {"model": model}},
            {"type": "event_msg", "timestamp": self.ts(age_days, 2), "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}}}}])

    def tree(self) -> dict:
        """Every file under HOME and TEYLA_HOME with its bytes: what a read-only command must leave alone."""
        import os
        out = {}
        for root in (self.home, pathlib.Path(os.environ["TEYLA_HOME"])):
            for dirpath, _dirs, files in os.walk(root):
                for name in files:
                    if name == "start-report.json":     # what `teyla start` leaves for the first screen: not a change to a tool
                        continue
                    p = pathlib.Path(dirpath, name)
                    out[str(p)] = p.read_bytes()
        return out


@pytest.fixture
def fake_home(tmp_path_factory, monkeypatch):
    """A fake HOME for `teyla start` tests: session stores, harness and policy paths all moved into it, and
    the launchd listing emptied. The real ~/.claude, ~/.codex and ~/Library are never read or written."""
    from teyla import harness, policy, uninstall
    home = tmp_path_factory.mktemp("start-home")
    (home / ".claude" / "projects").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(claude_code, "DEFAULT_ROOT", str(home / ".claude" / "projects"))
    monkeypatch.setattr(codex, "DEFAULT_ROOT", str(home / ".codex" / "sessions"))
    monkeypatch.setattr(codex, "DEFAULT_ARCHIVE_ROOT", str(home / ".codex" / "archived_sessions"))
    monkeypatch.setattr(harness, "HOME", home)
    monkeypatch.setattr(harness, "HOOKS_DIR", home / ".teyla" / "hooks")
    monkeypatch.setattr(policy, "HOME", home)
    monkeypatch.setattr(policy, "POLICY", home / ".agents" / "POLICY.md")
    monkeypatch.setattr(policy, "TARGETS", {
        "claude-code": home / ".claude" / "CLAUDE.md", "codex": home / ".codex" / "AGENTS.md",
        "grok": home / ".grok" / "AGENTS.md", "hermes": home / ".hermes" / "SOUL.md",
        "cursor": home / ".cursor" / "skills" / "teyla-policy" / "SKILL.md"})
    monkeypatch.setattr(policy, "CLAUDE_GLOBAL", home / ".claude" / "CLAUDE.md")
    monkeypatch.setattr(policy, "ACK_PATH", home / ".teyla" / "ack.json")
    monkeypatch.setattr(uninstall, "_launchctl_list", lambda: "")
    return FakeHome(home)


@pytest.fixture(autouse=True)
def _no_real_keychain_or_network_for_growth(monkeypatch):
    """`teyla growth connect` and `publish` keep tokens in the Keychain and call LinkedIn, Meta and Google; `engage`
    starts grok and reads feeds. A test never reaches any of them: the Keychain is a dict, and the network functions
    fail loudly unless a test hands its own."""
    vault: dict[str, str] = {}
    monkeypatch.setattr(growth_publish, "_kc_get", lambda svc: vault.get(svc))
    monkeypatch.setattr(growth_publish, "_kc_exists", lambda svc: svc in vault)
    monkeypatch.setattr(growth_publish, "_kc_set", lambda svc, value: vault.__setitem__(svc, value))
    monkeypatch.setattr(growth_publish, "_kc_delete", lambda svc: vault.pop(svc, None) is not None)

    def no_http(*a, **k):
        raise AssertionError("a test reached growth_publish.http: hand the function a fake `h`")

    def no_grok(*a, **k):
        raise AssertionError("a test reached growth_engage.run_grok: pass grok=")

    def no_feed(*a, **k):
        raise AssertionError("a test reached growth_engage.fetch_feed: pass fetch=")
    monkeypatch.setattr(growth_publish, "http", no_http)
    monkeypatch.setattr(growth_engage, "run_grok", no_grok)
    monkeypatch.setattr(growth_engage, "fetch_feed", no_feed)
    yield vault


# --- The document tests ---------------------------------------------------------------------------------------------
# `./check.sh docs` is `pytest -m docs`: what the pre-push hook runs when a push changes documents and nothing else.
# It runs the modules below, the ones that read a tracked document of this repository: a top-level Markdown file or
# a file under docs/. The list enforces itself. A test in any other module that opens such a file fails and names
# this list, so a new reader cannot stay outside the document gate. A read made by a child process is not seen.
DOCS_MODULES = frozenset({
    "test_agents_md.py", "test_commands_doc.py", "test_copy_lane.py", "test_docs_check.py", "test_growth.py", "test_growth_media.py",
    "test_growth_story_video.py", "test_growth_video.py", "test_hosts.py", "test_mac_first_run.py",
    "test_plugin_directory.py", "test_privacy_calls.py", "test_productize.py", "test_prose.py", "test_readme.py",
    "test_release_script.py", "test_review_capture.py", "test_self_maintenance.py", "test_shield.py", "test_site.py", "test_ux_atlas.py",
    "test_ux_shots.py",
})
_REPO = str(pathlib.Path(__file__).resolve().parents[1])
_TESTS = os.path.join(_REPO, "tests") + os.sep


def tracked_document(path) -> str | None:
    """The repo-relative name when `path` is a top-level Markdown file or a file under docs/ of this repository."""
    try:
        full = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    if not full.startswith(_REPO + os.sep):
        return None
    rel = full[len(_REPO) + 1:]
    if rel.startswith("docs" + os.sep) or (os.sep not in rel and rel.endswith(".md")):
        return rel
    return None


def _reading_test_module() -> str | None:
    """The innermost tests/test_*.py on the stack: the module whose test (or import) is opening the file."""
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename
        if name.startswith(_TESTS) and os.path.basename(name).startswith("test_"):
            return os.path.basename(name)
        frame = frame.f_back
    return None


def _document_gate(event, args):
    if event != "open" or not args or not isinstance(args[0], (str, bytes, os.PathLike)):
        return
    rel = tracked_document(args[0])
    if rel is None:
        return
    module = _reading_test_module()
    if module is not None and module not in DOCS_MODULES:
        raise AssertionError(
            f"tests/{module} reads {rel}, a tracked document. Add {module} to DOCS_MODULES in tests/conftest.py, "
            "so `./check.sh docs` runs it when a push changes documents alone.")


sys.addaudithook(_document_gate)


def pytest_collection_modifyitems(items):
    for item in items:
        if os.path.basename(str(item.fspath)) in DOCS_MODULES:
            item.add_marker(pytest.mark.docs)
