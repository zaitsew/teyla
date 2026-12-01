"""Free disk in the machine guard (2026-10-11).

The disk went from 16 GB to 1 GB free in one morning of agent work and the Mac hung without a panic
report: APFS swap shares the container, so a full disk leaves memory pressure nowhere to go. The guard
looked at RAM, swap, load and the compressor, never at the disk. Now a low disk is BUSY, a very low
one CRITICAL (heavy work refused, the alert written), and the minute tick runs the temp sweep itself."""
from __future__ import annotations

import os

import pytest

from teyla import guard, load, storage, storage_sweep

from test_guard import Clock, Machine, conf

GIB = load.GIB


def snap(free_gb: float | None) -> load.Snapshot:
    return load.Snapshot(time="2026-10-11T09:00:00+02:00", ram_bytes=24 * GIB, ncpu=10, load1=1.0, load5=1.0,
                         load15=1.0, swap_used_bytes=0, pressure=1, compressor_bytes=GIB,
                         disk_free_bytes=None if free_gb is None else int(free_gb * GIB))


@pytest.mark.parametrize("free_gb,level", [(None, load.OK), (100, load.OK), (24, load.BUSY), (9.5, load.BUSY), (7.5, load.CRITICAL)])
def test_free_disk_sets_the_verdict(free_gb, level):
    v = load.assess(snap(free_gb), conf())
    assert v.level == level
    if level != load.OK:
        assert "free on disk" in v.reasons[0]


def test_thresholds_come_from_config():
    assert load.assess(snap(24), conf(disk_warn_gb=20)).level == load.OK
    assert load.assess(snap(14), conf(disk_crit_gb=15)).level == load.CRITICAL


def test_a_critical_disk_refuses_heavy_work_and_says_how_to_free_it():
    ok, msg = load.admit("build", snap(1.0), conf())
    assert not ok
    assert "free on disk" in msg and "teyla storage sweep`" in msg
    assert load.admit("build", snap(50), conf())[0]


def test_the_report_and_the_recorder_carry_the_disk(tmp_path):
    s = snap(12.3)
    v = load.assess(s, conf())
    assert "disk: 12.3 GB free" in load.render(s, v)
    path = tmp_path / "load.tsv"
    load.record(s, v, path=path)
    assert load.read_records(path=path)[0]["disk_free_bytes"] == s.disk_free_bytes


def test_a_row_recorded_before_the_disk_column_still_reads(tmp_path):
    s = snap(50)
    old = "\t".join(load.record_fields(s, load.assess(s, conf()))[:load._MIN_COLUMNS])
    path = tmp_path / "load.tsv"
    path.write_text("#" + "\t".join(load.COLUMNS[:load._MIN_COLUMNS]) + "\n" + old + "\n")
    rows = load.read_records(path=path)
    assert len(rows) == 1 and rows[0]["disk_free_bytes"] is None


# --- the tick sweeps --------------------------------------------------------------------------------------

@pytest.fixture
def sweeps(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "LOG_PATH", tmp_path / "storage.log")
    runs = []

    def fake_run(temp_only=False, **k):
        runs.append(temp_only)
        return {"busy": False, "total": 3 * GIB, "free_after": 21 * GIB, "lines": ["done: removed 3.0G"]}
    monkeypatch.setattr(storage_sweep, "run", fake_run)
    monkeypatch.setattr(storage_sweep, "write_log", lambda lines: None)
    return runs


def tick_at(monkeypatch, clock, free_gb, dry=False, **kw):
    monkeypatch.setattr(load, "disk_free", lambda: int(free_gb * GIB))
    return guard.tick(conf(**kw), Machine(clock).env("darwin"), dry=dry)


def test_under_the_urgent_threshold_the_tick_sweeps_in_full_every_6_hours_and_temp_every_15_minutes(sweeps, monkeypatch):
    clock = Clock()
    res = tick_at(monkeypatch, clock, 15)
    assert sweeps == [False] and any("full sweep removed 3.0 GB" in l for l in res["lines"])
    clock.advance(5)
    tick_at(monkeypatch, clock, 15)
    assert sweeps == [False], "a second sweep within 15 minutes"
    clock.advance(11)
    res = tick_at(monkeypatch, clock, 15)
    assert sweeps == [False, True] and any("temp sweep removed" in l for l in res["lines"])
    clock.advance(60)
    tick_at(monkeypatch, clock, 15)
    assert sweeps == [False, True, True], "not critical: an hour later the full sweep is still not due"
    clock.advance(5 * 60)
    tick_at(monkeypatch, clock, 15)
    assert sweeps == [False, True, True, False], "the full sweep is due again after 6 hours"


def test_under_the_critical_threshold_the_full_sweep_is_due_every_30_minutes(sweeps, monkeypatch):
    clock = Clock()
    res = tick_at(monkeypatch, clock, 7)
    assert sweeps == [False] and res["verdict"].level == load.CRITICAL
    clock.advance(16)
    tick_at(monkeypatch, clock, 7)
    assert sweeps == [False, True], "only the temp sweep 16 minutes later"
    clock.advance(15)
    tick_at(monkeypatch, clock, 7)
    assert sweeps == [False, True, False], "31 minutes after the last full sweep: full again, not 6 hours"


def test_a_sweep_line_names_claimed_and_freed_when_they_differ(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "LOG_PATH", tmp_path / "storage.log")
    monkeypatch.setattr(storage_sweep, "run", lambda temp_only=False, **k: {
        "busy": False, "total": 46 * GIB, "freed": 3 * GIB, "free_after": 10 * GIB, "lines": []})
    monkeypatch.setattr(storage_sweep, "write_log", lambda lines: None)
    res = tick_at(monkeypatch, Clock(), 7)
    assert any("removed 46.0 GB claimed, freed 3.0 GB" in l for l in res["lines"])


def test_a_full_sweep_that_finds_another_sweep_running_is_tried_again_in_15_minutes(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "LOG_PATH", tmp_path / "storage.log")
    runs = []

    def busy_once(temp_only=False, **k):
        runs.append(temp_only)
        return {"busy": len(runs) == 1, "total": 0, "free_after": 8 * GIB, "lines": []}
    monkeypatch.setattr(storage_sweep, "run", busy_once)
    monkeypatch.setattr(storage_sweep, "write_log", lambda lines: None)
    clock = Clock()
    res = tick_at(monkeypatch, clock, 8)
    assert any("already running" in l for l in res["lines"])
    clock.advance(16)
    tick_at(monkeypatch, clock, 8)
    assert runs == [False, False]


def test_no_sweep_with_room_left_when_off_or_dry(sweeps, monkeypatch):
    clock = Clock()
    tick_at(monkeypatch, clock, 40)
    tick_at(monkeypatch, clock, 8, disk_sweep=False)
    res = tick_at(monkeypatch, clock, 8, dry=True)
    assert sweeps == [] and any("would run the full sweep" in l for l in res["lines"])


# --- a hung xctrace (2026-12-01) ----------------------------------------------------------------------------

XCTRACE = ('/usr/bin/xctrace record --template App Launch --time-limit 9s '
           '--output /vol/run7.trace --launch -- com.example.app')


def hung_machine(elapsed_s=3 * 3600, command=XCTRACE):
    clock = Clock()
    m = Machine(clock)
    xc = m.add(300, command, started_s_ago=elapsed_s, ppid=1)
    hub = m.add(301, "/Applications/Xcode.app/Contents/SharedFrameworks/DTServiceHub", started_s_ago=elapsed_s, ppid=xc)
    m.add(302, "/usr/bin/other-tool", started_s_ago=elapsed_s, ppid=xc)
    return m, xc, hub


def run_tick(m, monkeypatch, free_gb=40, dry=False, roots=(), **kw):
    monkeypatch.setattr(load, "disk_free", lambda: int(free_gb * GIB))
    env = m.env("darwin")
    env.tmp_roots = lambda: list(roots)
    return guard.tick(conf(**kw), env, dry=dry)


def test_an_xctrace_past_its_limit_and_grace_is_stopped_with_its_helper_then_swept(sweeps, monkeypatch):
    m, xc, hub = hung_machine()
    res = run_tick(m, monkeypatch)
    assert {p for p, _ in m.signals} == {xc, hub}, "the unrelated child is left alone"
    line = [l for l in res["lines"] if "hung xctrace" in l][0]
    assert f"pid {xc}" in line and "3h00m" in line and "limit 0m09s" in line and "/vol/run7.trace" in line
    assert sweeps == [True], "the temp sweep (with the traces category) runs after the stop"
    assert len(m.notes) == 1


def test_sigterm_that_does_not_stop_it_is_followed_by_sigkill(sweeps, monkeypatch):
    m, xc, hub = hung_machine()
    m.kill = lambda pid, sig: m.signals.append((pid, sig)) or (m.procs.pop(pid, None) if sig == 9 else None)
    run_tick(m, monkeypatch)
    assert (xc, 15) in m.signals and (xc, 9) in m.signals and (hub, 9) in m.signals


@pytest.mark.parametrize("elapsed,command", [
    (9 * 60, XCTRACE),                                        # 9 s limit + 10 min grace not passed
    (3 * 3600, XCTRACE.replace("--time-limit 9s", "")),       # no limit to judge by
    (3 * 3600, XCTRACE.replace("9s", "9")),                   # a bare number: unit unknown
    (3 * 3600, "/usr/bin/xctrace list devices"),              # not a recording
])
def test_an_xctrace_not_past_limit_plus_grace_is_left_alone(sweeps, monkeypatch, elapsed, command):
    m, *_ = hung_machine(elapsed, command)
    res = run_tick(m, monkeypatch)
    assert m.signals == [] and not any("hung" in l for l in res["lines"]) and sweeps == []


@pytest.mark.parametrize("limit,secs", [("9s", 9), ("2m", 120), ("500ms", 0.5), ("1h", 3600), ("=9s", 9)])
def test_the_limit_reads_s_m_ms_and_h(limit, secs):
    sep = "" if limit.startswith("=") else " "
    assert guard._xctrace_limit(f"xctrace record --time-limit{sep}{limit} --launch x") == secs


def test_dry_and_the_switch_stop_nothing(sweeps, monkeypatch):
    m, *_ = hung_machine()
    res = run_tick(m, monkeypatch, dry=True)
    assert any("would stop hung xctrace" in l for l in res["lines"]) and m.signals == [] and sweeps == []
    run_tick(m, monkeypatch, hung_tools=False)
    assert m.signals == []


def test_another_tool_is_a_row_in_the_table():
    import re
    tool = guard.HungTool("sleeper", re.compile(r"\bsleeper\b"), lambda c: 5.0, 60)
    rows = load.parse_ps("10 1 100 0.0 02:00 /bin/sleeper now\n11 1 100 0.0 00:30 /bin/sleeper now")
    assert [h["pid"] for h in guard.hung_tools(rows, (tool,))] == [10]


def test_a_stopped_tool_goes_into_the_alert_while_it_is_written(sweeps, monkeypatch):
    m, xc, _ = hung_machine()
    run_tick(m, monkeypatch, free_gb=3)
    text = guard.alert_path().read_text()
    assert f"stopped hung xctrace pid {xc}" in text


# --- naming the writer ----------------------------------------------------------------------------------------

def big(root, name, size, age_s=60, now=None):
    f = root / name
    f.write_bytes(b"0" * size)
    t = (Clock()() if now is None else now) - age_s
    os.utime(f, (t, t))
    return f


def test_under_the_critical_line_the_five_largest_recent_files_are_logged_and_the_top_one_alerted(sweeps, monkeypatch, tmp_path):
    root = tmp_path / "scratch"
    root.mkdir()
    for i in range(6):
        big(root, f"instruments{i}.ktrace", 1000 * (i + 1))
    big(root, "old.bin", 99999, age_s=3 * 3600)
    res = run_tick(Machine(Clock()), monkeypatch, free_gb=3, roots=[root])
    line = [l for l in res["lines"] if "largest files" in l][0]
    assert line.count(".ktrace") == 5 and "old.bin" not in line and "instruments5.ktrace" in line
    assert "instruments0.ktrace" not in line
    assert "largest recent write" in guard.alert_path().read_text()
    assert "instruments5.ktrace" in guard.alert_path().read_text()


def test_a_fall_of_5_gb_names_the_writer_and_a_steady_disk_does_not(sweeps, monkeypatch, tmp_path):
    root = tmp_path / "scratch"
    root.mkdir()
    big(root, "grow.bin", 5000)
    m = Machine(Clock())
    res = run_tick(m, monkeypatch, free_gb=40, roots=[root])
    assert not any("largest files" in l for l in res["lines"])
    m.clock.advance(1)
    res = run_tick(m, monkeypatch, free_gb=40, roots=[root])
    assert not any("largest files" in l for l in res["lines"])
    m.clock.advance(1)
    res = run_tick(m, monkeypatch, free_gb=33, roots=[root])
    assert any("largest files" in l and "fell 7.0 GB" in l and "grow.bin" in l for l in res["lines"])


def test_the_walk_is_bounded_in_time_and_skips_what_it_cannot_read(tmp_path):
    root = tmp_path / "scratch"
    (root / "a").mkdir(parents=True)
    big(root / "a", "x.bin", 10)
    ticks = iter(range(0, 1000, 10))
    now = Clock()()
    assert guard.recent_big_files([root], now, budget_s=5, clock=lambda: next(ticks)) == []
    assert guard.recent_big_files([tmp_path / "missing", root], now)[0][0] == 10


# --- review fixes ---------------------------------------------------------------------------------------------

def test_a_reused_pid_between_the_scan_and_the_signal_is_not_killed(sweeps, monkeypatch):
    m, xc, hub = hung_machine()
    # After the scan, both pids belong to new, unrelated processes started a moment ago.
    m.lookup_patch[xc] = {"command": "/usr/bin/vim notes.txt", "start": m.clock.t - 30}
    m.lookup_patch[hub] = {"start": m.clock.t - 30}          # same name, other start time
    res = run_tick(m, monkeypatch)
    assert m.signals == []
    assert sum("no longer the" in l for l in res["lines"]) == 2


def test_a_reused_pid_with_a_matching_start_but_another_command_is_not_killed(sweeps, monkeypatch):
    m, xc, hub = hung_machine()
    m.lookup_patch[xc] = {"command": "/usr/bin/vim notes.txt"}
    run_tick(m, monkeypatch)
    assert (xc, 15) not in m.signals and (hub, 15) in m.signals


def test_dry_naming_the_writer_writes_no_log(sweeps, monkeypatch, tmp_path):
    root = tmp_path / "scratch"
    root.mkdir()
    big(root, "x.bin", 5000)
    res = run_tick(Machine(Clock()), monkeypatch, free_gb=3, roots=[root], dry=True)
    assert any("largest files" in l for l in res["lines"])
    assert "largest files" not in (tmp_path / "storage.log").read_text() if (tmp_path / "storage.log").exists() else True


def test_the_walk_deadline_is_checked_per_file(tmp_path):
    root = tmp_path / "scratch"
    root.mkdir()
    for i in range(50):
        big(root, f"f{i}.bin", 10 + i)
    calls = []

    def clock():
        calls.append(1)
        return len(calls)          # one unit per check
    found = guard.recent_big_files([root], Clock()(), budget_s=10, clock=clock)
    assert len(calls) <= 14 and len(found) <= 5


# --- an orphan DTServiceHub (follow-up to 2026-12-01) --------------------------------------------------------

HUB = "/Applications/Xcode.app/Contents/SharedFrameworks/DTServiceHub"


def hub_run(m, lsof_out):
    """The machine's `ps` and the fake lsof: `lsof_out` maps a pid to the file names it holds open."""
    def run(cmd, timeout=60):
        if cmd[0] == "lsof":
            pid = int(cmd[-1])
            return (0, "".join(f"p{pid}\nn{n}\n" for n in lsof_out[pid])) if pid in lsof_out else (1, "")
        return m.run(cmd, timeout)
    return run


def hub_tick(m, monkeypatch, tmp_path, held, free_gb=40, dry=False, size=2 * GIB // 1000):
    """One tick; `held` is {pid: [ktrace names]} created under tmp_path/T with `size` bytes each."""
    root = tmp_path / "T"
    root.mkdir(exist_ok=True)
    files = {}
    for pid, names in held.items():
        files[pid] = []
        for n in names:
            f = root / n
            with f.open("wb") as fh:
                fh.truncate(size)   # sparse: the size is apparent, no disk is used
            files[pid].append(str(f))
    monkeypatch.setattr(load, "disk_free", lambda: int(free_gb * GIB))
    env = m.env("darwin")
    env.run = hub_run(m, files)
    env.tmp_roots = lambda: [root]
    return guard.tick(conf(), env, dry=dry)


def hub_machine(started_s_ago=3600, with_xctrace=False, command_for_xc=XCTRACE):
    m = Machine(Clock())
    hub = m.add(400, HUB, started_s_ago=started_s_ago, ppid=1)
    if with_xctrace:
        m.add(300, command_for_xc, started_s_ago=60, ppid=1)
    return m, hub


def test_an_orphan_hub_holding_a_big_ktrace_is_stopped_and_swept(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    res = hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace", "instrumentsCd.ktrace"]}, size=GIB)
    assert {p for p, _ in m.signals} == {hub}
    line = [l for l in res["lines"] if "orphan DTServiceHub" in l][0]
    assert f"pid {hub}" in line and "1h00m" in line and "2 open ktrace" in line and "2.0 GB" in line
    assert sweeps == [True] and len(m.notes) == 1


@pytest.mark.parametrize("command", [XCTRACE, "/usr/bin/xctrace record --launch x",
                                     "/Applications/Xcode.app/Contents/Applications/Instruments.app/Contents/MacOS/Instruments",
                                     "/usr/bin/instruments -t Time"])
def test_a_hub_with_xctrace_or_instruments_alive_is_left_alone(sweeps, monkeypatch, tmp_path, command):
    m, hub = hub_machine(with_xctrace=True, command_for_xc=command)
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB * 2, free_gb=3)
    assert m.signals == [] and sweeps in ([], [False]) and (hub, 15) not in m.signals


def test_a_hub_with_no_open_ktrace_is_xcode_debugging_and_left_alone(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    hub_tick(m, monkeypatch, tmp_path, {hub: ["notes.log"]}, size=GIB * 2, free_gb=3)
    hub_tick(m, monkeypatch, tmp_path, {}, free_gb=3)
    assert m.signals == []


def test_a_ktrace_outside_the_temp_roots_does_not_count(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    elsewhere = tmp_path / "elsewhere" / "instrumentsZz.ktrace"
    elsewhere.parent.mkdir()
    elsewhere.write_bytes(b"0" * 10)
    monkeypatch.setattr(load, "disk_free", lambda: 3 * GIB)
    env = m.env("darwin")
    env.run = hub_run(m, {hub: [str(elsewhere)]})
    env.tmp_roots = lambda: [tmp_path / "T"]
    guard.tick(conf(), env)
    assert m.signals == []


@pytest.mark.parametrize("age_s,size,free_gb", [
    (5 * 60, GIB, 40),          # young
    (3600, 1000, 40),           # small, plenty of room
])
def test_a_young_or_small_hub_above_the_disk_line_is_left_alone(sweeps, monkeypatch, tmp_path, age_s, size, free_gb):
    m, hub = hub_machine(started_s_ago=age_s)
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=size, free_gb=free_gb)
    assert m.signals == []


def test_a_small_hub_is_stopped_when_the_disk_is_under_the_urgent_line(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=1000, free_gb=15)
    assert {p for p, _ in m.signals} == {hub}


def test_a_young_hub_is_left_alone_even_on_a_full_disk(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine(started_s_ago=5 * 60)
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB, free_gb=1)
    assert m.signals == []


def test_a_reused_hub_pid_is_not_killed(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    m.lookup_patch[hub] = {"command": "/usr/bin/vim notes.txt", "start": m.clock.t - 20}
    res = hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB)
    assert m.signals == [] and any("pid reused" in l for l in res["lines"])


def test_a_hub_that_ignores_sigterm_gets_sigkill(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    m.kill = lambda pid, sig: m.signals.append((pid, sig)) or (m.procs.pop(pid, None) if sig == 9 else None)
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB)
    assert (hub, 15) in m.signals and (hub, 9) in m.signals


def test_dry_and_the_switch_leave_an_orphan_hub_alone(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    res = hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB, dry=True)
    assert any("would stop orphan DTServiceHub" in l for l in res["lines"]) and m.signals == [] and sweeps == []
    monkeypatch.setattr(load, "disk_free", lambda: 3 * GIB)
    env = m.env("darwin")
    env.tmp_roots = lambda: [tmp_path / "T"]
    guard.tick(conf(hung_tools=False), env)
    assert m.signals == []


def test_an_orphan_hub_goes_into_the_alert_while_it_is_written(sweeps, monkeypatch, tmp_path):
    m, hub = hub_machine()
    hub_tick(m, monkeypatch, tmp_path, {hub: ["instrumentsAb.ktrace"]}, size=GIB, free_gb=3)
    assert f"stopped orphan DTServiceHub pid {hub}" in guard.alert_path().read_text()
