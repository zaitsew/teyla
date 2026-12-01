"""`teyla guard` — the machine guard running by itself.

    teyla guard tick [--quiet] [--dry]     one pass: record, alert, reap idle JVM build daemons
    teyla guard status                     the last recorded rows, the alert, the guard's state

`tick` is what the optional `com.zaitsew.teyla.load` launchd agent runs every minute
(`teyla config set guard.agent=true && teyla routine install`). It is cheap (one `sysctl`, one `ps`; no
`simctl` but to stop a crash-looping simulator, no `lsof`) and it never raises: any failure goes to stderr and the exit status is 0.

1. Record. `load.snapshot()` + `load.assess()` with the trend of the last minutes (`load.current_trend()`)
   -> one line in `~/.teyla/load.tsv`, with the swap-out and page-out counters and rates. The level written is
   what the admission hook's hold reads back: a CRITICAL or WORSENING row keeps new simulators and builds
   waiting for `guard.hold_min` minutes.

2. Alert (`guard.alert`, default true). While the verdict is CRITICAL, `~/.teyla/load.alert` holds one
   line for the next session to read ("machine CRITICAL since 20:21 — swap 11.7 GB = 45% of RAM; ...
   Do not start builds or boot simulators; run teyla load.") and the three apps holding the most memory (physical footprint, not RSS).
   The "since" time survives consecutive CRITICAL ticks (`~/.teyla/state/guard-alert.json`). The file goes
   away after three consecutive ticks that are not CRITICAL, so a verdict that flaps does not flap the
   file. Entering CRITICAL posts one macOS notification, at most one per 30 minutes; not in safe mode, not
   off macOS, never blocking longer than 5 s. The session-start hook shows the file while it is under
   5 minutes old: a stale alert from a dead agent must not cry wolf.

3. Reap (`guard.gradle_idle_min`, default 30; 0 = off). A Gradle daemon is idle when no Gradle client
   (`gradlew`, `GradleWrapperMain`, `gradle`) runs and its CPU is ~0; a Kotlin compile daemon, when no
   Gradle client and no `kotlinc` runs and its CPU is ~0. The first time a daemon is seen idle is kept in
   `~/.teyla/state/guard/<pid>` (with its start time, so a recycled pid starts over). Idle for the limit:
   it is stopped with the sequence `storage procs --kill` uses (re-check pid, start time and command,
   SIGTERM, a grace period, SIGKILL only if it is still the same process) and the line
   `guard stopped <kind> daemon pid <pid> <GB> idle <min>m` goes to `~/.teyla/storage.log`. Only the
   current user's Gradle/Kotlin daemons are ever touched. A daemon an IDE keeps for itself is reaped too
   once idle; the IDE starts a new one on its next build. `--dry` reports and changes nothing at all.

4. Bypass. Booted simulators (a `launchd_sim` process each) that no admitted `sim` decision in
   `guard-decisions.tsv` covers in the 5 minutes before their boot were started without the admission
   hook (a script that runs `simctl boot` inside itself). The tick logs one `bypassed` decision row per UDID
   per boot and prints "N simulators booted without the guard (UDID...)"; `teyla load` shows the same line.
   The row is a record, not a refusal: the simulator keeps running.

5. Disk (`guard.disk_sweep`, default true). Under `[storage] sweep_urgent_free_gb` (20) free, the tick runs
   `storage sweep --temp` itself, at most once per `DISK_SWEEP_EVERY_S` (15 min): the hourly sweep agent
   alone let a disk go from 16 GB to 1 GB free in one morning (2026-10-11). Under that threshold the sweep
   already uses its urgent ages (temp build output idle 2 h). At most once per `DISK_FULL_SWEEP_EVERY_S`
   (6 h) the tick runs the full sweep instead: caches, Docker and DerivedData, whole caches under
   `sweep_critical_free_gb`. The temp sweep alone removed 0 B for a day while the disk sat between 3.6 and
   20 GB free; the full one then gave back 12 GB (2026-10-27). What it removed goes to the sweep log.
   Under `sweep_critical_free_gb` (10) the full sweep is due again after `DISK_CRITICAL_SWEEP_EVERY_S`
   (30 min), not 6 h: at 0.8 GB free only the temp sweep ran for 2 h (2026-12-01). A sweep line says
   "removed X claimed, freed Y" when the two differ by more than 1 GB (APFS clones share blocks).

5b. Runaway tools (`guard.hung_tools`, default true; one more `ps` per tick). A process in `HUNG_TOOLS`
   (now `xctrace record --time-limit N`) that runs more than N + 10 min is hung: the tick stops it and its
   DTServiceHub child (SIGTERM, 10 s, SIGKILL, with the pid/start-time re-check of `storage procs --kill`),
   logs one line with pid, elapsed time, limit and the trace path, posts a notification, runs the temp
   sweep (which removes the `instruments*.ktrace` files, 44 GB in the incident of 2026-12-01) and adds the
   line to the alert file while it is written. `--dry` only says what it would stop.

   Second half: a DTServiceHub with no xctrace or Instruments process left (case-insensitive), run for 10
   minutes, holding an open `instruments*.ktrace` in the temp roots (`lsof -p`), and either 1 GB of them open
   or the disk under `sweep_urgent_free_gb`, is an orphan: the same stop, log line (pid, elapsed time, open
   files and bytes), notification, alert note and temp sweep. A hub with no open ktrace (Xcode debugging) is
   never touched; the sweep skips open files, so an orphan hub's files stayed otherwise.

5c. Name the writer. Under `sweep_critical_free_gb` free, or after a fall of 5 GB since the previous tick's
   row, the tick logs the 5 largest files changed in the last 60 minutes in $TMPDIR and /tmp (a bounded,
   time-limited walk) and puts the largest in the alert file.

6. Crash loops. A booted simulator whose SpringBoard crashed twice since its boot came up without its
   main display; each crash puts a "SpringBoard quit unexpectedly" dialog on the Mac (12 in six minutes
   on 2026-10-30). The tick shuts it down (`storage_sims.stop_crash_loops`). It reads the report files and
   device folders only; `simctl` runs for a broken device alone.

7. Idle apps (`guard.apps_quit` = "off" | "dry" | "on", default off: no subprocess at all). While memory is
   tight (kernel pressure warn or worse, the compressor at `compressor_crit_pct` of RAM, or the swap-out rate at
   `swapout_mb_s`; disk and CPU load do not count) the tick asks one app of `guard.apps_quit_list` to quit, the
   largest that has not been in front for `apps_quit_idle_h` hours, at most one per `apps_quit_every_min`
   minutes. It is the Cmd-Q request, never a signal; the next tick journals `quit` or `still-running` in
   `~/.teyla/app-quit.tsv`. A failure here becomes one line and the tick goes on. `--dry` quits and writes
   nothing. See `storage_apps.py` and `teyla storage apps`.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import pathlib
import re
import sys
import time
from typing import Callable

from . import config, load, storage, storage_apps, storage_procs, storage_sims

ALERT_NAME = "load.alert"
ALERT_STATE = "guard-alert.json"
OK_TICKS_TO_CLEAR = 3
NOTIFY_EVERY_S = 1800
NOTIFY_TIMEOUT_S = 5
CPU_IDLE_PCT = 1.0
START_TOLERANCE_S = 5
GUARD_STATE = "guard"       # ~/.teyla/state/guard/<pid>
MAX_REASONS = 4
NOTIFY_TITLE = "Teyla: machine overloaded"


# --- the machine, behind objects tests replace ----------------------------------------------------

@dataclasses.dataclass
class Env:
    run: Callable = storage_procs.run_command           # ps, sysctl (the snapshot)
    notify_run: Callable = storage_procs.run_command    # osascript
    quit_app: Callable = storage_apps.quit_bundle       # NSRunningApplication.terminate, by bundle id
    ctx: storage_procs.Ctx = dataclasses.field(default_factory=storage_procs.Ctx)   # the signalling of daemons
    tmp_roots: Callable = lambda: _default_tmp_roots()   # where runaway files are looked for
    walk_budget_s: float = 5.0
    now: Callable[[], float] = time.time
    platform: str = sys.platform


def alert_path() -> pathlib.Path:
    from .corrections import teyla_home
    return teyla_home() / ALERT_NAME


def _alert_state_path() -> pathlib.Path:
    return storage.state_dir() / ALERT_STATE


# --- the alert ----------------------------------------------------------------------------------------

_THRESHOLD = re.compile(r"\s*\((?:critical|warn) ≥ [^)]*\)$")


def alert_text(snap: load.Snapshot, verdict: load.Verdict, since: float, notes: list[str] | None = None) -> str:
    """The alert file: the one line a session reads, what the disk guard found (`notes`), then the top apps."""
    reasons = [_THRESHOLD.sub("", r) for r in verdict.reasons[:MAX_REASONS]]
    when = dt.datetime.fromtimestamp(since).strftime("%H:%M")
    first = (f"machine CRITICAL since {when} — " + "; ".join(reasons)
             + ". Do not start builds or boot simulators; run teyla load.")
    lines = [first] + [f"  {n}" for n in notes or []] + [f"  {name} {load.gb(rss)}" for name, rss in snap.procs.top[:3]]
    return "\n".join(lines) + "\n"


def _write_atomic(path: pathlib.Path, text: str) -> None:
    config.private_dir(path.parent)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _read_state() -> dict:
    try:
        d = json.loads(_alert_state_path().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _num_or_none(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def notification_text(verdict: load.Verdict, since: float, snap: load.Snapshot | None = None) -> str:
    """Why, then the app holding the most memory: the one thing the owner can close himself."""
    reasons = [_THRESHOLD.sub("", r) for r in verdict.reasons[:2]]
    top = snap.procs.top[:1] if snap is not None else []
    tail = f". Most memory: {top[0][0]} {load.gb(top[0][1])}" if top else ""
    head = f"CRITICAL since {dt.datetime.fromtimestamp(since):%H:%M}: " + "; ".join(reasons)
    room = 160 - len(tail)
    return (head if len(head) <= room else head[:room - 1] + "…") + tail


def _notify(env: Env, text: str, title: str = NOTIFY_TITLE) -> None:
    env.notify_run(["osascript", "-e",
                    f'display notification "{_applescript(text)}" with title "{_applescript(title)}"'], NOTIFY_TIMEOUT_S)


def _alert_on(conf: dict) -> bool:
    v = (conf or {}).get("alert", config.DEFAULTS["guard"]["alert"])
    return v if isinstance(v, bool) else True


def update_alert(snap: load.Snapshot, verdict: load.Verdict, conf: dict, env: Env, notes: list[str] | None = None) -> list[str]:
    """Write, keep or remove the alert file, and post the notification on entering CRITICAL.
    Returns what it did, one line each."""
    path, did = alert_path(), []
    if not _alert_on(conf):
        if path.exists():
            path.unlink(missing_ok=True)
            did.append(f"removed {path} (guard.alert is off)")
        # Forget the incident too: alerts switched back on later start a new one, with its own
        # "since" and its own notification.
        _alert_state_path().unlink(missing_ok=True)
        return did
    now = env.now()
    st = _read_state()
    since, ok, notified = _num_or_none(st.get("since")), int(st.get("ok") or 0), _num_or_none(st.get("notified"))
    if verdict.level == load.CRITICAL:
        entering = since is None
        if entering:
            since = now
        ok = 0
        _write_atomic(path, alert_text(snap, verdict, since, notes))
        did.append(f"alert {'written' if entering else 'kept'}: {path}")
        if entering and (notified is None or now - notified >= NOTIFY_EVERY_S):
            if env.platform == "darwin" and not config.safe_mode():
                _notify(env, notification_text(verdict, since, snap))
                notified = now
                did.append("notification posted")
    elif since is not None or path.exists():
        ok += 1
        if ok >= OK_TICKS_TO_CLEAR:
            path.unlink(missing_ok=True)
            since, ok = None, 0
            did.append(f"alert removed after {OK_TICKS_TO_CLEAR} ticks below CRITICAL")
    new = {"since": since, "ok": ok, "notified": notified}
    if new != {k: st.get(k) for k in new}:
        _write_atomic(_alert_state_path(), json.dumps(new) + "\n")
    return did


# --- idle JVM build daemons ------------------------------------------------------------------------------

def idle_limit_min(conf: dict) -> float:
    return load._num(conf, "gradle_idle_min")


def _state_file(pid: int) -> pathlib.Path:
    return storage.state_dir(GUARD_STATE) / str(pid)


def _first_idle(pid: int, start: float, now: float, record: bool) -> float:
    """When this daemon was first seen idle. The file holds `<epoch> <start epoch>`; a file whose start
    time is not this process's (a recycled pid) is ignored."""
    f = _state_file(pid)
    try:
        first, was = (float(x) for x in f.read_text().split())
        if abs(was - start) <= START_TOLERANCE_S and first <= now:
            return first
    except (OSError, ValueError):
        pass
    if record:
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"{int(now)} {int(start)}\n")
        except OSError:
            pass
    return now


def _forget(pid: int) -> None:
    try:
        _state_file(pid).unlink()
    except OSError:
        pass


def _forget_others(keep: set[int]) -> None:
    try:
        for f in storage.state_dir(GUARD_STATE).iterdir():
            if not (f.name.isdigit() and int(f.name) in keep):
                f.unlink(missing_ok=True)
    except OSError:
        pass


def idle_daemons(snap: load.Snapshot, conf: dict, now: float, record: bool = True) -> list[dict]:
    """[{pid, kind, rss_bytes, idle_min, start}] for the daemons idle at least `guard.gradle_idle_min`.
    Updates the first-idle files (`record`): a busy daemon, and one that is gone, is forgotten."""
    p = snap.procs
    limit = idle_limit_min(conf)
    clients = any(d.kind == "gradle" for d in p.drivers)
    out, seen = [], set()
    for d in p.daemons:
        seen.add(d.pid)
        busy = clients or d.etime_s is None or d.cpu is None or d.cpu >= CPU_IDLE_PCT or (d.kind == "kotlin" and p.kotlinc > 0)
        if busy:
            if record:
                _forget(d.pid)
            continue
        start = now - d.etime_s
        idle_min = max(0, int((now - _first_idle(d.pid, start, now, record)) // 60))
        if limit > 0 and idle_min >= limit:
            out.append({"pid": d.pid, "kind": d.kind, "rss_bytes": d.rss_bytes, "idle_min": idle_min, "start": start})
    if record:
        _forget_others(seen)
    return out


def _lstart_epoch(lstart: str) -> float | None:
    try:
        return time.mktime(time.strptime(" ".join(lstart.split()), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def _is_daemon(row: dict, kind: str, start: float) -> bool:
    """The pid still runs the tracked process: a JVM daemon of this kind, started when the idle clock says."""
    parsed = load.parse_row(f"{row['pid']} {row['ppid']} {row['rss_kb']} 0.0 00:01 {row['command']}")
    began = _lstart_epoch(row["lstart"])
    return (parsed is not None and load._daemon_kind(parsed) == kind
            and began is not None and abs(began - start) <= START_TOLERANCE_S + 2)


def _still_idle(rows: list[dict], env: Env, lines: list[str]) -> list[dict]:
    """Look again right before the signal: a build may have started on the daemon since the
    snapshot the idle clock came from. Any doubt (ps fails) means nobody is stopped."""
    fresh = load.snapshot(env.run, vm=False)
    if fresh is None:
        lines.append("skipped the daemons: the process table could not be read again")
        return []
    p = fresh.procs
    if any(d.kind == "gradle" for d in p.drivers):
        for r in rows:                    # the build used them: their idle clocks start over
            _forget(r["_guard"]["pid"])
        lines.append("skipped the daemons: a Gradle build started")
        return []
    now = {d.pid: d for d in p.daemons}
    keep = []
    for r in rows:
        g, d = r["_guard"], now.get(r["_guard"]["pid"])
        if d is None or d.cpu is None or d.cpu >= CPU_IDLE_PCT or (g["kind"] == "kotlin" and p.kotlinc > 0):
            _forget(g["pid"])
            lines.append(f"skipped {g['kind']} daemon pid {g['pid']}: busy again")
            continue
        keep.append(r)
    return keep


def reap(idle: list[dict], env: Env, dry: bool = False) -> list[str]:
    """Stop the idle daemons (or, with `dry`, say which)."""
    lines, rows = [], []
    for d in idle:
        label = f"{d['kind']} daemon pid {d['pid']} ({load.gb(d['rss_bytes'])}), idle {d['idle_min']}m"
        if dry:
            lines.append(f"would stop {label}")
            continue
        row = storage_procs.lookup(env.ctx, d["pid"])
        if row is None or row["uid"] != env.ctx.uid or not _is_daemon(row, d["kind"], d["start"]):
            _forget(d["pid"])
            lines.append(f"skipped {label}: no longer the same JVM daemon of this user")
            continue
        row["_guard"] = d
        rows.append(row)
    if not rows:
        return lines
    rows = _still_idle(rows, env, lines)
    if not rows:
        return lines
    killed, problems = storage_procs.terminate(env.ctx, rows)
    for r, how in killed:
        d = r["_guard"]
        lines.append(f"stopped {d['kind']} daemon pid {d['pid']} ({load.gb(d['rss_bytes'])}), idle {d['idle_min']}m ({how})")
        storage._log(f"guard stopped {d['kind']} daemon pid {d['pid']} {d['rss_bytes'] / load.GIB:.1f}GB idle {d['idle_min']}m")
        _forget(d["pid"])
    return lines + problems


# --- disk ---------------------------------------------------------------------------------------------------

DISK_SWEEP_EVERY_S = 15 * 60
DISK_FULL_SWEEP_EVERY_S = 6 * 3600
DISK_CRITICAL_SWEEP_EVERY_S = 30 * 60   # the full sweep's cadence under sweep_critical_free_gb
DROP_NAME_GB = 5                         # a fall this big between two ticks names the writer
WRITER_WINDOW_S = 3600
WRITER_TOP = 5
WRITER_MAX_DEPTH = 4


def _disk_sweep_stamp(full: bool = False) -> pathlib.Path:
    from .corrections import teyla_home
    return teyla_home() / "state" / ("guard-disk-full-sweep.last" if full else "guard-disk-sweep.last")


def _due(stamp: pathlib.Path, now: float, every: float) -> bool:
    try:
        # The time is the tick's clock, kept in the file: an mtime would be the wall clock.
        return not 0 <= now - float(stamp.read_text().strip()) < every
    except (OSError, ValueError):
        return True


def disk_sweep(snap: load.Snapshot, conf: dict, now: float, dry: bool = False) -> list[str]:
    """Run a sweep now when the disk is under the urgent threshold: the full one if the last was
    DISK_FULL_SWEEP_EVERY_S ago, else the temp one if the last was DISK_SWEEP_EVERY_S ago. Returns what
    was done, for the agent's log."""
    from . import storage_sweep
    if conf.get("disk_sweep") is False or snap.disk_free_bytes is None:
        return []
    urgent = storage_sweep.settings()["urgent_free_gb"]
    if snap.disk_free_bytes >= urgent * load.GIB:
        return []
    stamp, full_stamp = _disk_sweep_stamp(), _disk_sweep_stamp(full=True)
    critical = snap.disk_free_bytes < storage_sweep.settings()["critical_free_gb"] * load.GIB
    full = _due(full_stamp, now, DISK_CRITICAL_SWEEP_EVERY_S if critical else DISK_FULL_SWEEP_EVERY_S)
    if not full and not _due(stamp, now, DISK_SWEEP_EVERY_S):
        return []
    kind = "full" if full else "temp"
    head = f"disk {load.gb(snap.disk_free_bytes)} free (under {urgent:g} GB): "
    if dry:
        return [head + f"would run the {kind} sweep"]
    config.private_dir(stamp.parent)
    stamp.write_text(f"{now}\n")
    res = storage_sweep.run(temp_only=not full)
    storage_sweep.write_log(res["lines"])
    if res.get("busy"):
        return [head + "a sweep is already running"]   # a full one is tried again in 15 minutes
    if full:
        full_stamp.write_text(f"{now}\n")
    removed = (f"{load.gb(res['total'])} claimed, freed {load.gb(res['freed'])}"
               if storage_sweep.inflated(res["total"], res.get("freed", res["total"])) else load.gb(res["total"]))
    return [head + f"{kind} sweep removed {removed}, {load.gb(res['free_after'])} free now"]


# --- runaway tools and the disk writer ------------------------------------------------------------------------

_UNIT_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def _xctrace_limit(command: str) -> float | None:
    """`--time-limit 9s` / `--time-limit=2m` / `500ms` in seconds. A bare number has no unit the guard can
    trust: None (never judged hung)."""
    m = re.search(r"--time-limit[ =](\d+(?:\.\d+)?)(ms|s|m|h)\b", command)
    return float(m.group(1)) * _UNIT_S[m.group(2)] if m else None


@dataclasses.dataclass(frozen=True)
class HungTool:
    name: str
    match: re.Pattern            # the command line of the tool
    limit_s: Callable            # command -> the tool's own time limit in seconds, or None
    grace_s: float               # hung once elapsed > limit + grace
    children: tuple = ()         # program names stopped with it when they are its children
    output: re.Pattern | None = None   # group 1 = the file or folder it writes


# A tool that has a time limit of its own and can outlive it. Add a row to watch another one.
HUNG_TOOLS = (
    HungTool("xctrace", re.compile(r"(^|/)xctrace\s+record\b"), _xctrace_limit, 600, ("DTServiceHub",),
             re.compile(r"--output[ =](\"[^\"]*\"|\S+)")),
)


def hung_tools(procs: list, tools: tuple = HUNG_TOOLS) -> list[dict]:
    """[{tool, pid, elapsed_s, limit_s, output, children: [pid]}] for the rows (`load.Row`) past limit + grace."""
    out = []
    for r in procs:
        for t in tools:
            if not t.match.search(r.command) or r.etime_s is None:
                continue
            limit = t.limit_s(r.command)
            if limit is None or r.etime_s <= limit + t.grace_s:
                continue
            m = t.output.search(r.command) if t.output else None
            kids = [(c.pid, c.etime_s, n) for c in procs if c.ppid == r.pid for n in t.children
                    if c.command.split(" ", 1)[0].endswith(n)]
            out.append({"tool": t.name, "pid": r.pid, "elapsed_s": r.etime_s, "limit_s": limit,
                        "output": m.group(1).strip('"') if m else "?", "children": [k[0] for k in kids],
                        "kids": kids, "match": t.match})
    return out


def _span(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m{int(seconds % 60):02d}s"


def _default_tmp_roots() -> list:
    from . import storage_sweep
    return storage_sweep.default_tmp_roots()


def _same_process(row: dict, now: float, etime_s: int | None, match: re.Pattern, child: str | None) -> bool:
    """The pid still runs the process the scan saw: its command matches (the tool's pattern, or the child's
    program name) and it started when the scan's elapsed time says."""
    began = _lstart_epoch(row["lstart"])
    if etime_s is None or began is None or abs(began - (now - etime_s)) > START_TOLERANCE_S + 2:
        return False
    if child is not None:
        return row["command"].split(" ", 1)[0].endswith(child)
    return bool(match.search(row["command"]))


# An Instruments helper that outlived every process that could be driving it (step 5b, second half).
HUB_NAME = "DTServiceHub"
HUB_MATCH = re.compile(r"(^|/)DTServiceHub(\s|$)")
HUB_OWNER = re.compile(r"(^|/)(xctrace|instruments)(\s|$)", re.I)   # xctrace, the instruments CLI, Instruments.app
HUB_MIN_S = 600
HUB_MIN_BYTES = load.GIB
KTRACE = "instruments*.ktrace"


def open_ktraces(env: Env, pid: int) -> list[tuple[str, int]] | None:
    """[(path, bytes)] of the `instruments*.ktrace` files under the temp roots that `pid` holds open
    (`lsof -Fn -p`). None when lsof cannot answer: unknown, and nothing is stopped on it."""
    import fnmatch
    rc, out = env.run(["lsof", "-Fn", "-p", str(pid)], 60)
    if rc not in (0, 1):
        return None
    roots = [pathlib.Path(os.path.realpath(r)) for r in env.tmp_roots()]
    found, seen = [], set()
    for line in out.splitlines():
        if not line.startswith("n/"):
            continue
        path = os.path.realpath(line[1:])
        if path in seen or not fnmatch.fnmatch(os.path.basename(path), KTRACE):
            continue
        if not any(pathlib.Path(path).is_relative_to(r) for r in roots):
            continue
        seen.add(path)
        try:
            found.append((path, os.stat(path).st_size))
        except OSError:
            continue
    return found


def orphan_hubs(procs: list, env: Env, free_bytes: int | None, urgent_bytes: float) -> list[dict]:
    """[{pid, elapsed_s, files, bytes}] for each DTServiceHub that (a) has no xctrace or Instruments
    process left, (b) holds an open instruments ktrace in the temp roots, (c) has run 10 minutes and
    (d) has 1 GB of them open or the disk is under the urgent line. (b) keeps out Xcode's own debugging hubs."""
    if any(HUB_OWNER.search(r.command) for r in procs):
        return []
    out = []
    for r in procs:
        if r.prog != HUB_NAME or r.etime_s is None or r.etime_s < HUB_MIN_S:
            continue
        files = open_ktraces(env, r.pid)
        if not files:
            continue
        total = sum(n for _, n in files)
        if total >= HUB_MIN_BYTES or (free_bytes is not None and free_bytes < urgent_bytes):
            out.append({"pid": r.pid, "elapsed_s": r.etime_s, "files": len(files), "bytes": total})
    return out


def step_in(conf: dict, env: Env, now: float, dry: bool = False, snap: load.Snapshot | None = None) -> tuple[list[str], list[str]]:
    """Step 5b. Returns (log lines, alert notes). Never raises: a failure is one line."""
    if conf.get("hung_tools") is False or env.platform != "darwin":
        return [], []
    try:
        rc, out = env.run(["ps", "-Ao", load.PS_FORMAT], 15)
        procs = load.parse_ps(out) if rc == 0 else []
        found = hung_tools(procs)
        from . import storage_sweep
        urgent = storage_sweep.settings()["urgent_free_gb"] * load.GIB
        hubs = orphan_hubs(procs, env, snap.disk_free_bytes if snap else None, urgent)
        if not found and not hubs:
            return [], []
        lines, notes = [], []
        stopped = False
        for h in hubs:
            label = (f"orphan {HUB_NAME} pid {h['pid']}: running {_span(h['elapsed_s'])}, no xctrace or Instruments alive, "
                     f"{h['files']} open ktrace file(s), {load.gb(h['bytes'])}")
            if dry:
                lines.append(f"would stop {label}")
                continue
            row = storage_procs.lookup(env.ctx, h["pid"])
            if row is None:
                continue
            if row["uid"] != env.ctx.uid or not _same_process(row, now, h["elapsed_s"], HUB_MATCH, None):
                lines.append(f"skipped pid {h['pid']}: no longer the {HUB_NAME} process seen orphaned (pid reused?)")
                continue
            killed, problems = storage_procs.terminate(env.ctx, [row])
            how = ", ".join(f"pid {r['pid']} {how}" for r, how in killed) or "nothing stopped"
            lines.append(f"stopped {label} ({how})")
            lines += problems
            stopped = stopped or bool(killed)
            storage._log(f"guard stopped orphan {HUB_NAME} pid {h['pid']} after {_span(h['elapsed_s'])}, "
                         f"{h['files']} ktrace file(s) {load.gb(h['bytes'])}")
            notes.append(f"stopped orphan {HUB_NAME} pid {h['pid']} writing {h['files']} ktrace file(s), {load.gb(h['bytes'])}")
            if not config.safe_mode():
                try:
                    _notify(env, f"Stopped orphan {HUB_NAME} pid {h['pid']}: {load.gb(h['bytes'])} of ktrace files open",
                            "Teyla: runaway process stopped")
                except Exception:  # noqa: BLE001
                    pass
        for h in found:
            label = (f"hung {h['tool']} pid {h['pid']}: running {_span(h['elapsed_s'])}, limit {_span(h['limit_s'])}, "
                     f"output {h['output']}")
            if dry:
                lines.append(f"would stop {label}")
                continue
            rows = []
            for pid, etime, ident in [(h["pid"], h["elapsed_s"], None), *h["kids"]]:
                row = storage_procs.lookup(env.ctx, pid)
                if row is None:
                    continue
                if not _same_process(row, now, etime, h["match"], ident) or row["uid"] != env.ctx.uid:
                    lines.append(f"skipped pid {pid}: no longer the {ident or h['tool']} process seen hung (pid reused?)")
                    continue
                rows.append(row)
            stopped = True
            killed, problems = storage_procs.terminate(env.ctx, rows)
            how = ", ".join(f"pid {r['pid']} {how}" for r, how in killed) or "nothing stopped"
            lines.append(f"stopped {label} ({how})")
            lines += problems
            storage._log(f"guard stopped {h['tool']} pid {h['pid']} after {_span(h['elapsed_s'])}, output {h['output']}")
            notes.append(f"stopped hung {h['tool']} pid {h['pid']} after {_span(h['elapsed_s'])} (limit {_span(h['limit_s'])}), output {h['output']}")
            if not config.safe_mode():
                try:
                    _notify(env, f"Stopped hung {h['tool']} pid {h['pid']}: {_span(h['elapsed_s'])} past a "
                                 f"{_span(h['limit_s'])} limit", "Teyla: runaway process stopped")
                except Exception:  # noqa: BLE001
                    pass
        if not dry and (stopped or found):
            res = storage_sweep.run(temp_only=True)
            storage_sweep.write_log(res["lines"])
            if not res.get("busy"):
                lines.append(f"temp sweep after the stop removed {load.gb(res['total'])}, {load.gb(res['free_after'])} free now")
        return lines, notes
    except Exception as e:  # noqa: BLE001
        return [f"hung tools: {type(e).__name__}: {e}"], []


def recent_big_files(roots: list, now: float, budget_s: float = 5.0, window_s: float = WRITER_WINDOW_S,
                     top: int = WRITER_TOP, clock: Callable = time.monotonic) -> list[tuple[int, str]]:
    """The `top` largest files changed within `window_s` under the roots: [(bytes, path)]. The walk stops
    at `budget_s`, goes `WRITER_MAX_DEPTH` deep and skips what it cannot read."""
    stop = clock() + budget_s
    found: list[tuple[int, str]] = []
    seen = set()
    for root in roots:
        real = os.path.realpath(root)
        if real in seen:
            continue
        seen.add(real)
        base = real.count(os.sep)
        for dirpath, dirnames, filenames in os.walk(real, onerror=lambda e: None):
            if clock() > stop:
                return sorted(found, reverse=True)[:top]
            if dirpath.count(os.sep) - base >= WRITER_MAX_DEPTH:
                dirnames[:] = []
            for n in filenames:
                if clock() > stop:
                    return sorted(found, reverse=True)[:top]
                p = os.path.join(dirpath, n)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if now - st.st_mtime <= window_s and st.st_size > 0:
                    found.append((st.st_size, p))
    found.sort(reverse=True)
    return found[:top]


def name_writer(snap: load.Snapshot, conf: dict, env: Env, prev_free: int | None, now: float, dry: bool = False) -> tuple[list[str], list[str]]:
    """Step 5c. Returns (log lines, alert notes)."""
    if snap.disk_free_bytes is None or conf.get("disk_sweep") is False:
        return [], []
    try:
        from . import storage_sweep
        crit = storage_sweep.settings()["critical_free_gb"] * load.GIB
        fell = prev_free is not None and prev_free - snap.disk_free_bytes >= DROP_NAME_GB * load.GIB
        if snap.disk_free_bytes >= crit and not fell:
            return [], []
        files = recent_big_files(env.tmp_roots(), now, env.walk_budget_s)
        if not files:
            return [f"disk {load.gb(snap.disk_free_bytes)} free: no file changed in the last hour in the temp folders"], []
        why = f"fell {load.gb(prev_free - snap.disk_free_bytes)} since the last tick" if fell else "under the critical line"
        line = f"disk {load.gb(snap.disk_free_bytes)} free ({why}); largest files changed in the last hour: " + \
            "; ".join(f"{storage.human(n)} {p.removeprefix('/private')}" for n, p in files)
        if not dry:
            storage._log("guard " + line)
        top = files[0]
        return [line], [f"largest recent write: {storage.human(top[0])} {top[1].removeprefix('/private')}"]
    except Exception as e:  # noqa: BLE001
        return [f"disk writer: {type(e).__name__}: {e}"], []


# --- idle apps ----------------------------------------------------------------------------------------------

def idle_apps(snap: load.Snapshot, trend, conf: dict, env: Env, dry: bool = False) -> list[str]:
    """Step 7. Does nothing, and runs nothing, while `guard.apps_quit` is off. Never raises: a failure is one line."""
    if storage_apps.mode(conf) == "off":
        return []
    try:
        ctx = storage_apps.Ctx(run=env.run, quit_app=env.quit_app, now=env.now, platform=env.platform)
        notify = None if config.safe_mode() else (lambda text: _notify(env, text, storage_apps.NOTIFY_TITLE))
        return storage_apps.tick(conf, snap, trend, ctx, notify, dry=dry)
    except Exception as e:  # noqa: BLE001 — the rest of the tick must go on
        return [f"apps: {type(e).__name__}: {e}"]


# --- one tick ---------------------------------------------------------------------------------------------

def tick(conf: dict | None = None, env: Env | None = None, dry: bool = False) -> dict:
    """One pass. Returns {"verdict": Verdict | None, "lines": [what was done], "snapshot": Snapshot | None}.
    Raises only what the runners raise; `cmd_tick` swallows everything."""
    conf = conf if conf is not None else load.guard_conf()
    env = env or Env()
    res: dict = {"verdict": None, "lines": [], "snapshot": None, "trend": None, "bypassed": []}
    if not load.enabled(conf):
        return res
    now = env.now()
    snap = load.snapshot(env.run, now=dt.datetime.fromtimestamp(now).astimezone())
    if snap is None:
        res["lines"].append("could not read the process table (ps failed); nothing changed")
        return res
    trend = load.current_trend(snap, conf)
    verdict = load.assess(snap, conf, trend)
    res.update(verdict=verdict, snapshot=snap, trend=trend)
    prev = load.read_records()[-1:] if not dry else []
    prev_free = prev[0]["disk_free_bytes"] if prev else None
    hung_lines, hung_notes = step_in(conf, env, now, dry=dry, snap=snap)
    writer_lines, writer_notes = name_writer(snap, conf, env, prev_free, now, dry=dry)
    res["lines"] += hung_lines + writer_lines
    if dry:
        res["lines"].append("dry run: nothing is recorded, written or stopped")
    else:
        load.record(snap, verdict)
        load.record_threads(snap, verdict, env.run)
        res["lines"] += update_alert(snap, verdict, conf, env, hung_notes + writer_notes)
    found, new = load.report_bypassed(snap, verdict.level, log=not dry)
    res["bypassed"] = found
    if new:
        res["lines"].append(load.bypass_line(new))
    if idle_limit_min(conf) > 0:
        res["lines"] += reap(idle_daemons(snap, conf, now, record=not dry), env, dry=dry)
    res["lines"] += disk_sweep(snap, conf, now, dry=dry)
    res["lines"] += storage_sims.stop_crash_loops(snap.procs.sim_udids, dry=dry)
    res["lines"] += idle_apps(snap, trend, conf, env, dry=dry)
    return res


def cmd_tick(args, env: Env | None = None) -> int:
    try:
        res = tick(env=env, dry=args.dry)
    except Exception as e:  # noqa: BLE001 — the guard must never fail the agent that runs it
        print(f"teyla guard: {type(e).__name__}: {e}", file=sys.stderr)
        return 0
    stamp = time.strftime("%F %T")
    if not args.quiet and res["verdict"] is not None:
        print(res["verdict"].line())
    for line in res["lines"]:
        print(f"{stamp} {line}")
    return 0


# --- status ------------------------------------------------------------------------------------------------

def _row_line(r: dict) -> str:
    pct = load._pct(r["swap_used_bytes"], r["ram_bytes"]) if r["swap_used_bytes"] is not None else None
    swap = ("swap ?" if r["swap_used_bytes"] is None else f"swap {load.gb(r['swap_used_bytes'])}"
            + (f" ({pct:.0f}% of RAM)" if pct is not None else ""))
    load1 = "?" if r["load1"] is None else f"{r['load1']:.1f}"
    return (f"{r['time']}  {r['level']:9} {swap}  load {load1}  sims {r['sims']}  builds {r['builds']}"
            f"  daemons {load.gb(r['daemon_rss_bytes'])}")


def status_lines(n: int = 5, now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    rows = load.read_records()[-n:]
    out = [f"last {len(rows)} row(s) of {load.record_path()}:"] if rows else [f"no rows yet in {load.record_path()}"]
    out += [f"  {_row_line(r)}" for r in rows]
    path = alert_path()
    try:
        first = path.read_text().splitlines()[0]
        out.append(f"alert: {path} ({int(now - path.stat().st_mtime)}s old): {first}")
    except (OSError, IndexError):
        out.append(f"alert: none ({path} does not exist)")
    st = _read_state()
    since = _num_or_none(st.get("since"))
    out.append("state: " + (f"CRITICAL since {dt.datetime.fromtimestamp(since):%H:%M}, {int(st.get('ok') or 0)}/{OK_TICKS_TO_CLEAR} ticks below CRITICAL"
                            if since is not None else "not in an alert"))
    conf = load.guard_conf()
    out.append(f"config: enabled={load.enabled(conf)} agent={config.truthy(conf.get('agent'))} alert={_alert_on(conf)}"
               f" gradle_idle_min={load._num(conf, 'gradle_idle_min'):g}")
    return out


def cmd_status(args) -> int:
    for line in status_lines():
        print(line)
    return 0


def cmd_guard(args) -> int:
    return cmd_tick(args) if args.action == "tick" else cmd_status(args)


def register(sp):
    q = sp.add_parser("guard", help="the machine guard running by itself: `tick` (the load agent's pass) and `status`",
                      description=__doc__.split("\n\n")[0])
    q.set_defaults(fn=cmd_guard)
    q.add_argument("action", choices=["tick", "status"])
    q.add_argument("--quiet", action="store_true", help="tick: print only what was done (the agent's mode)")
    q.add_argument("--dry", action="store_true", help="tick: report what would be done; record, write and stop nothing")
    return q
