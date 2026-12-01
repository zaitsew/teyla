"""`teyla load` — snapshot, verdict, admission, recorder, wait.

`ps` and `sysctl` are faked (`fake_run`); nothing here reads the real process table, sleeps or
touches the real ~/.teyla (TEYLA_HOME points into a tmp dir for every test, see conftest).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import ctypes
import os
import sys
import time

import pytest

from teyla import config, doctor, load

GIB = 1024 ** 3
UDID_A = "739ACE86-D869-4278-A1BA-612044100EBA"
UDID_B = "B3C0CC25-8299-478F-84E6-1CA573D22842"
CLAUDE_APP = "/Users/me/Library/Application Support/Claude/claude-code/2.1.293/8433d0d9cd0d/claude.app/Contents/MacOS/claude"
CHROME = "/Applications/Google Chrome.app/Contents"
RENDERER = (f"{CHROME}/Frameworks/Google Chrome Framework.framework/Versions/155.0.8059.40/Helpers/"
            "Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer) --type=renderer --lang=en-US")
XCODE_BIN = "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin"
SIM_RT = "/Library/Developer/CoreSimulator/Volumes/iOS_24A5423a/Library/Developer/CoreSimulator/Profiles/Runtimes/iOS 27.0.simruntime/Contents/Resources/RuntimeRoot"
def ram_pct(p: float) -> int:
    return math.ceil(24 * GIB * p / 100)


GOOD_SYSCTL = "25769803776\n10\n{ 1.50 2.00 3.00 }\ntotal = 1024.00M  used = 512.00M  free = 512.00M  (encrypted)\n1\n1073741824\n"


def ps_line(pid, command, ppid=0, rss_kb=1000, cpu="0.0", etime="05:00"):
    return f"{pid:>6} {ppid:>6} {rss_kb:>8} {cpu:>5} {etime:>11} {command}"


VM_STAT_TEXT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                    10039.
Pageins:                                  199953082.
Pageouts:                                     960379.
Swapins:                                     6448991.
Swapouts:                                    9180071.
"""


class Machine:
    """A fake `ps` + `sysctl` + `vm_stat`."""

    def __init__(self, sysctl=GOOD_SYSCTL):
        self.lines: list[str] = []
        self.sysctl = sysctl
        self.ps_fails = False
        self.calls: list[list[str]] = []
        self.vm_stat = VM_STAT_TEXT

    def add(self, pid, command, **kw):
        self.lines.append(ps_line(pid, command, **kw))
        return pid

    def run(self, cmd, timeout=60):
        self.calls.append(cmd)
        if cmd[0] == "ps":
            return (1, "") if self.ps_fails else (0, "\n".join(self.lines))
        if cmd[0] == "sysctl":
            return 0, self.sysctl
        if cmd[0] == "vm_stat":
            return (0, self.vm_stat) if self.vm_stat is not None else (127, "")
        return 127, ""


def sysctl_text(ram=24 * GIB, ncpu=10, load=(1.0, 1.0, 1.0), swap_used_mb=0, pressure=1, comp=0):
    l1, l5, l15 = load
    return (f"{ram}\n{ncpu}\n{{ {l1} {l5} {l15} }}\ntotal = 8192.00M  used = {swap_used_mb:.2f}M  free = 1.00M  (encrypted)\n"
            f"{pressure}\n{comp}\n")


def snap_of(machine: Machine) -> load.Snapshot:
    s = load.snapshot(machine.run, now=dt.datetime(2026, 10, 9, 20, 25, tzinfo=dt.timezone(dt.timedelta(hours=2))))
    assert s is not None
    return s


def classify(*lines) -> load.Procs:
    return load.classify(load.parse_ps("\n".join(lines)))


# --- sysctl -----------------------------------------------------------------------------------

def test_sysctl_parses_the_six_values_in_order():
    s = load.parse_sysctl("25769803776\n10\n{ 579.67 508.27 442.81 }\n"
                          "total = 13312.00M  used = 11734.19M  free = 1577.81M  (encrypted)\n4\n12884901888\n")
    assert s["ram_bytes"] == 24 * GIB and s["ncpu"] == 10
    assert s["load"] == (579.67, 508.27, 442.81)
    assert s["swap"] == (13312 * 1024 ** 2, int(11734.19 * 1024 ** 2))
    assert s["pressure"] == 4 and s["compressor_bytes"] == 12 * GIB


@pytest.mark.parametrize("text", ["", "garbage", "\n\n", "a\nb\nc\nd\ne\nf\n", "{ x y z }\ntotal = ?\nq\nr\ns\nt\n", "-5\n0\n{}\nused\n-1\nx\n"])
def test_sysctl_garbage_gives_none_and_never_raises(text):
    s = load.parse_sysctl(text)
    assert s["ram_bytes"] is None and s["ncpu"] is None and s["load"] is None
    assert s["swap"] == (None, None) and s["pressure"] is None and s["compressor_bytes"] is None


def test_sysctl_one_bad_field_does_not_spoil_the_others():
    s = load.parse_sysctl("25769803776\nten\n{ 1 2 3 }\nnonsense\n2\n100\n")
    assert s["ram_bytes"] == 24 * GIB and s["ncpu"] is None
    assert s["load"] == (1.0, 2.0, 3.0) and s["swap"] == (None, None) and s["pressure"] == 2 and s["compressor_bytes"] == 100


def test_sysctl_with_a_missing_key_keeps_what_its_shape_gives_away():
    # a macOS without the compressor key prints five lines (the error goes to stderr)
    s = load.parse_sysctl("25769803776\n10\n{ 1 2 3 }\ntotal = 1.00G  used = 0.50G  free = 0.50G\n1\n")
    assert s["ram_bytes"] == 24 * GIB and s["ncpu"] == 10 and s["load"] == (1.0, 2.0, 3.0)
    assert s["swap"] == (GIB, GIB // 2)
    assert s["pressure"] is None and s["compressor_bytes"] is None


# --- ps classification ------------------------------------------------------------------------

def test_booted_simulators_are_counted_with_their_udids():
    p = classify(
        ps_line(10, f"launchd_sim /Users/me/Library/Developer/CoreSimulator/Devices/{UDID_A}/data/var/run/launchd_bootstrap.plist"),
        ps_line(11, f"{SIM_RT}/sbin/launchd_sim /Users/me/Library/Developer/CoreSimulator/Devices/{UDID_B}/data/var/run/launchd_bootstrap.plist"),
        ps_line(12, "launchd_sim /somewhere/else"),
        ps_line(13, f"{SIM_RT}/usr/libexec/backboardd", ppid=10),   # inside a simulator: not a simulator
    )
    assert p.sims == 3
    assert p.sim_udids == [UDID_A, UDID_B]


def test_simulator_guest_processes_group_under_their_runtime_in_top():
    p = classify(ps_line(1, f"{SIM_RT}/usr/libexec/backboardd", rss_kb=2000),
                 ps_line(2, f"{SIM_RT}/System/Library/PrivateFrameworks/AssistantServices.framework/assistantd", rss_kb=3000))
    assert p.top == [["iOS 27.0 simulator", 5000 * 1024]]


def test_build_drivers_are_counted_and_compilers_kept_apart():
    p = classify(
        ps_line(1, f"/usr/bin/xcodebuild -scheme App build", rss_kb=100, etime="02:00"),
        ps_line(2, f"{XCODE_BIN}/swift-build --scratch-path .build", rss_kb=100),
        ps_line(3, f"{XCODE_BIN}/swift-frontend -frontend -c a.swift", ppid=2, rss_kb=500),
        ps_line(4, f"{XCODE_BIN}/swift-frontend -frontend -c b.swift", ppid=2, rss_kb=500),
        ps_line(5, "/usr/bin/clang -c x.c", rss_kb=50),
        ps_line(6, "/usr/bin/ld -o out", rss_kb=50),
        ps_line(7, "/Applications/Xcode.app/Contents/SharedFrameworks/SwiftBuild.framework/Versions/A/PlugIns/SWBBuildService.bundle/Contents/MacOS/SWBBuildService", rss_kb=200),
        ps_line(8, "/System/Library/PrivateFrameworks/XCBuild.framework/XCBBuildService", rss_kb=200),
        ps_line(9, "(swift-frontend)"),                     # a zombie
        ps_line(10, "/bin/zsh -c xcodebuild test"),         # a shell that merely mentions it
        ps_line(11, "/Users/me/.cargo/bin/cargo build --release"),
        ps_line(12, "/Users/me/.cargo/bin/cargo fmt"),
        ps_line(13, "/usr/bin/swift-test"),
    )
    assert sorted(d.kind for d in p.drivers) == ["cargo", "swift", "swift", "xcodebuild"]
    assert p.builds == 4
    assert p.compilers == 6 and p.compiler_rss_bytes == (500 + 500 + 50 + 50 + 200 + 200) * 1024
    xb = next(d for d in p.drivers if d.kind == "xcodebuild")
    assert xb.etime_s == 120


def test_gradle_wrapper_and_the_jvm_it_starts_are_one_build_and_the_daemon_is_not_a_build():
    p = classify(
        ps_line(1, "/bin/sh ./gradlew assembleDebug"),
        ps_line(2, "/Users/me/.local/jdk/bin/java -classpath /p/gradle/wrapper/gradle-wrapper.jar org.gradle.wrapper.GradleWrapperMain assembleDebug", ppid=1),
        ps_line(3, "/Users/me/.local/jdk/bin/java --add-opens=java.base/java.lang=ALL-UNNAMED -Xmx2g -cp /g/lib/gradle-launcher.jar "
                   "-Dfile.encoding=UTF-8 org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.10", rss_kb=1_000_000, etime="1-02:00:00"),
    )
    assert p.builds == 1 and p.drivers[0].kind == "gradle"
    assert [(d.kind, d.rss_bytes, d.etime_s) for d in p.daemons] == [("gradle", 1_000_000 * 1024, 93600)]


def test_kotlin_daemon_is_a_daemon_not_a_build():
    p = classify(ps_line(1, "/jdk/bin/java -cp /Users/me/.gradle/caches/modules-2/files-2.1/org.jetbrains.kotlin/"
                            "kotlin-compiler-embeddable/2.0.21/abc/kotlin-compiler-embeddable-2.0.21.jar:/x.jar "
                            "org.jetbrains.kotlin.daemon.KotlinCompileDaemon --daemon-runFilesPath=/tmp", rss_kb=800))
    assert [d.kind for d in p.daemons] == ["kotlin"] and p.builds == 0
    q = classify(ps_line(2, "/jdk/bin/java -jar app.jar"))
    assert q.daemons == []


def test_daemons_carry_their_cpu_and_kotlinc_clients_are_counted():
    p = classify(
        ps_line(3, "/jdk/bin/java -cp /g/lib/gradle-launcher.jar org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.10", cpu="37.5"),
        ps_line(4, "/jdk/bin/java -cp /k/kotlin-compiler-embeddable.jar org.jetbrains.kotlin.daemon.KotlinCompileDaemon", cpu="0.0"),
        ps_line(5, "/opt/kotlinc/bin/kotlinc Main.kt"),
        ps_line(6, "/jdk/bin/java -cp /k/kotlin-compiler.jar org.jetbrains.kotlin.cli.jvm.K2JVMCompiler Main.kt"),
    )
    assert [(d.kind, d.cpu) for d in p.daemons] == [("gradle", 37.5), ("kotlin", 0.0)]
    assert p.kotlinc == 2
    assert classify(ps_line(1, "/bin/sh -c ls")).kotlinc == 0


def test_claude_sessions_count_once_and_the_apps_own_processes_not_at_all():
    p = classify(
        ps_line(1, "/Applications/Claude.app/Contents/MacOS/Claude"),
        ps_line(2, "/Applications/Claude.app/Contents/Frameworks/Claude Helper (Renderer).app/Contents/MacOS/Claude Helper (Renderer) --type=renderer"),
        ps_line(3, "/Applications/Claude.app/Contents/Frameworks/Claude Helper.app/Contents/MacOS/Claude Helper --type=gpu-process"),
        ps_line(4, f"/Applications/Claude.app/Contents/Helpers/disclaimer --pgroup -- {CLAUDE_APP} --output-format stream-json --verbose"),
        ps_line(5, f"{CLAUDE_APP} --output-format stream-json --verbose --input-format stream-json --effort high", ppid=4),
        ps_line(6, f"{CLAUDE_APP} --output-format stream-json --verbose --input-format stream-json", ppid=1),
        ps_line(7, "claude --dangerously-skip-permissions"),                       # a terminal session
        ps_line(8, "claude -p summarise the repo"),                              # a headless lane
        ps_line(9, "/Users/me/.local/bin/claude --print --model sonnet"),         # another one
        ps_line(10, "/Users/me/.local/share/claude/versions/2.1.100 --verbose"),   # the native installer's binary
    )
    assert p.claude == 6 and p.lanes == 2


def test_codex_lanes_are_codex_exec_and_the_node_wrapper_is_counted_with_its_child():
    p = classify(
        ps_line(1, "node /Users/me/.local/bin/codex exec -m gpt-6.1-sol --sandbox workspace-write do the thing"),
        ps_line(2, "/Users/me/.local/lib/vendor/codex/codex exec -m gpt-6.1-sol do the thing", ppid=1),
        ps_line(3, "node /Users/me/.local/bin/codex -m gpt-6.1-sol"),               # an interactive session
        ps_line(4, "/Users/me/.local/lib/vendor/codex/codex", ppid=3),
        ps_line(5, "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex exec-server --remote https://x"),
        ps_line(6, "/Applications/ChatGPT.app/Contents/Frameworks/Codex Framework.framework/Versions/1/Helpers/Codex (Service).app/Contents/MacOS/Codex (Service) --type=gpu-process"),
        ps_line(7, "/Applications/Codex.app/Contents/Frameworks/Codex Helper (Renderer).app/Contents/MacOS/Codex Helper (Renderer) --type=renderer"),
    )
    assert p.codex == 3        # exec lane, interactive session, exec-server
    assert p.lanes == 1        # only the `codex exec`


def test_grok_prompt_runs_are_lanes_and_the_grok_bot_app_is_not_grok():
    p = classify(
        ps_line(1, "/Users/me/.grok/bin/grok"),
        ps_line(2, "/Users/me/.grok/bin/grok -p review this --max-turns 60"),
        ps_line(3, "grok --prompt hello"),
        ps_line(4, "/Applications/Grok Bot.app/Contents/MacOS/Grok Bot"),
        ps_line(5, "/Applications/Grok Bot.app/Contents/Frameworks/Grok Bot Helper.app/Contents/MacOS/Grok Bot Helper --type=gpu-process"),
    )
    assert p.grok == 3 and p.lanes == 2


def test_chrome_renderers_and_all_of_chrome():
    p = classify(
        ps_line(1, f"{CHROME}/MacOS/Google Chrome", rss_kb=300),
        ps_line(2, RENDERER, rss_kb=400),
        ps_line(3, RENDERER, rss_kb=500),
        ps_line(4, f"{CHROME}/Frameworks/Google Chrome Framework.framework/Versions/1/Helpers/Google Chrome Helper.app/Contents/MacOS/Google Chrome Helper --type=utility", rss_kb=100),
        ps_line(5, "/Applications/Safari.app/Contents/MacOS/Safari", rss_kb=900),
    )
    assert p.chrome_renderers == 2 and p.chrome_renderer_rss_bytes == 900 * 1024
    assert p.chrome_rss_bytes == 1300 * 1024


def test_chrome_renderer_with_a_renamed_helper():
    helpers = f"{CHROME}/Frameworks/Google Chrome Framework.framework/Versions/1/Helpers"
    p = classify(
        ps_line(1, f"{helpers}/Google Chrome Helper (Aperitif Renderer).app/Contents/MacOS/Google Chrome Helper (Aperitif Renderer) --type=renderer", rss_kb=400),
        ps_line(2, f"{helpers}/Google Chrome Helper (Aperitif).app/Contents/MacOS/Google Chrome Helper (Aperitif) --type=gpu-process", rss_kb=200),
    )
    assert p.chrome_renderers == 1 and p.chrome_renderer_rss_bytes == 400 * 1024
    assert p.chrome_rss_bytes == 600 * 1024


def test_vms_and_top_apps_fold_helpers_into_the_app():
    p = classify(
        ps_line(1, "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine", rss_kb=3000),
        ps_line(2, "/opt/homebrew/bin/qemu-system-aarch64 -machine virt -m 4096", rss_kb=2000),
        ps_line(3, f"{CHROME}/MacOS/Google Chrome", rss_kb=300),
        ps_line(4, RENDERER, rss_kb=400),
        *[ps_line(10 + i, f"/usr/bin/tool{i} --x", rss_kb=10 + i) for i in range(12)],
    )
    assert [(v.name, v.rss_bytes) for v in p.vms] == [("com.apple.Virtualization.VirtualMachine", 3000 * 1024), ("qemu-system-aarch64", 2000 * 1024)]
    assert p.vm_rss_bytes == 5000 * 1024
    assert p.top[0] == ["com.apple.Virtualization.VirtualMachine", 3000 * 1024]
    assert ["Google Chrome", 700 * 1024] in p.top
    assert len(p.top) == load.TOP_N


def test_malformed_ps_lines_are_dropped():
    rows = load.parse_ps("garbage\n\n  1 2 x 0.0 01:00 cmd\n" + ps_line(5, "/bin/ls") + "\n  7 1 100\n")
    assert [r.pid for r in rows] == [5]


# --- snapshot ----------------------------------------------------------------------------------

def test_snapshot_makes_one_sysctl_one_ps_and_one_vm_stat_call():
    m = Machine()
    m.add(1, f"launchd_sim /x/Devices/{UDID_A}/data")
    s = snap_of(m)
    assert [c[0] for c in m.calls].count("ps") == 1 and [c[0] for c in m.calls].count("sysctl") == 1
    assert [c[0] for c in m.calls].count("vm_stat") == 1 and len(m.calls) == 3
    assert s.swapout_bytes == 9180071 * 16384 and s.pageout_bytes == 960379 * 16384
    assert len(m.calls) == 3 and len(snap_of(m).procs.top) >= 0
    assert s.time == "2026-10-09T20:25:00+02:00"
    assert s.ram_bytes == 24 * GIB and s.ncpu == 10 and s.load1 == 1.5 and s.procs.sims == 1
    assert s.swap_total_bytes == 1024 * 1024 ** 2 and s.swap_used_bytes == 512 * 1024 ** 2
    assert s.pressure == 1 and s.compressor_bytes == GIB


def test_snapshot_is_none_when_ps_fails_and_survives_a_dead_sysctl():
    m = Machine()
    m.ps_fails = True
    assert load.snapshot(m.run) is None
    m2 = Machine(sysctl="")
    m2.add(1, "/bin/ls")
    s = load.snapshot(m2.run)
    assert s is not None and s.ram_bytes is None and s.load1 is None and s.procs.builds == 0


def test_snapshot_json_is_serialisable_with_the_derived_counts():
    m = Machine()
    m.add(1, "/usr/bin/xcodebuild build")
    d = snap_of(m).to_json()
    json.dumps(d)
    assert d["procs"]["builds"] == 1 and d["procs"]["daemon_rss_bytes"] == 0 and d["ram_bytes"] == 24 * GIB


# --- verdict -----------------------------------------------------------------------------------

def snap(**kw) -> load.Snapshot:
    base = dict(time="2026-10-09T20:25:00+02:00", ram_bytes=24 * GIB, ncpu=10, load1=1.0, load5=1.0, load15=1.0,
                swap_total_bytes=8 * GIB, swap_used_bytes=0, pressure=1, compressor_bytes=0)
    procs = kw.pop("procs", load.Procs())
    return load.Snapshot(**{**base, **kw}, procs=procs)


def procs(sims=0, builds=0, lanes=0, udids=()):
    return load.Procs(sims=sims, sim_udids=list(udids), drivers=[load.Driver(i, "xcodebuild", 0, 60) for i in range(builds)], lanes=lanes)


def test_quiet_machine_is_ok():
    v = load.assess(snap(), {})
    assert v.level == "OK" and v.reasons == [] and v.exit_code == 0


@pytest.mark.parametrize("kw,level", [
    (dict(pressure=4), "CRITICAL"), (dict(pressure=2), "BUSY"), (dict(pressure=1), "OK"),
    (dict(swap_used_bytes=ram_pct(40), pressure=2), "CRITICAL"), (dict(swap_used_bytes=ram_pct(39.9), pressure=2), "BUSY"),
    (dict(swap_used_bytes=ram_pct(40)), "OK"),         # swap used alone says nothing: the machine has recovered
    (dict(swap_used_bytes=ram_pct(70)), "OK"),
    (dict(load1=100.0), "CRITICAL"), (dict(load1=99.9), "BUSY"), (dict(load1=40.0), "BUSY"), (dict(load1=39.9), "OK"),
    (dict(compressor_bytes=ram_pct(45)), "CRITICAL"), (dict(compressor_bytes=ram_pct(44.9)), "BUSY"),
    (dict(compressor_bytes=ram_pct(30)), "BUSY"), (dict(compressor_bytes=ram_pct(29.9)), "OK"),
])
def test_thresholds_trip_on_both_sides(kw, level):
    assert load.assess(snap(**kw), {}).level == level


def test_sims_and_builds_make_the_machine_busy_above_the_cap_not_at_it():
    assert load.assess(snap(procs=procs(sims=2, builds=2)), {}).level == "OK"
    assert load.assess(snap(procs=procs(sims=3)), {}).level == "BUSY"
    assert load.assess(snap(procs=procs(builds=3)), {}).level == "BUSY"
    assert load.assess(snap(procs=procs(sims=3)), {"max_sims": 3}).level == "OK"
    assert load.assess(snap(procs=procs(sims=30, builds=30)), {"max_sims": 0, "max_builds": 0}).level == "OK"


def test_unknown_fields_trip_nothing():
    blank = load.Snapshot(time="t")
    assert load.assess(blank, {}).level == "OK"


def test_reasons_carry_the_number_and_the_threshold_critical_first():
    v = load.assess(snap(swap_used_bytes=int(11.7 * GIB), load1=579.67, pressure=2, procs=procs(sims=4)), {})
    assert v.level == "CRITICAL"
    assert v.reasons[0] == "swap 11.7 GB = 49% of RAM and growing (critical ≥ 40% under memory pressure)"   # no trend: assumed growing
    assert v.reasons[1] == "load 580 on 10 cores (critical ≥ 100)"
    assert any("pressure is warn" in r for r in v.reasons) and any("4 simulators booted (max 2)" in r for r in v.reasons)
    assert v.n_critical == 2
    assert v.line().startswith("load: CRITICAL — swap 11.7 GB")


def test_thresholds_follow_the_config():
    s = snap(swap_used_bytes=int(3.0 * GIB), pressure=2)          # 12.5%
    assert load.assess(s, {}).level == "BUSY"                          # the pressure alone
    assert load.assess(s, {"swap_crit_pct": 12}).level == "CRITICAL"
    assert load.assess(s, {"swap_crit_pct": "banana"}).level == "BUSY"      # a mistyped value falls back


# --- admission ---------------------------------------------------------------------------------

def test_a_quiet_machine_admits_everything():
    for kind in load.KINDS:
        assert load.admit(kind, snap(), {}) == (True, "")


def test_critical_refuses_every_kind_with_the_numbers():
    s = snap(swap_used_bytes=int(11.7 * GIB), pressure=2)
    for kind in load.KINDS:
        ok, msg = load.admit(kind, s, {})
        assert not ok and "CRITICAL" in msg and "swap 11.7 GB" in msg
        assert f"teyla load --wait --kind {kind}" in msg
        assert len(msg.splitlines()) <= 6


def test_build_is_refused_at_the_cap():
    assert load.admit("build", snap(procs=procs(builds=1)), {})[0]
    ok, msg = load.admit("build", snap(procs=procs(builds=2)), {})
    assert not ok and "2 builds already run (max 2)" in msg
    assert load.admit("build", snap(procs=procs(builds=2)), {"max_builds": 3})[0]
    assert load.admit("build", snap(procs=procs(builds=9)), {"max_builds": 0})[0]


def test_sim_is_refused_at_the_cap_and_the_message_names_the_booted_ones():
    assert load.admit("sim", snap(procs=procs(sims=1)), {})[0]
    ok, msg = load.admit("sim", snap(procs=procs(sims=2, udids=[UDID_A, UDID_B])), {})
    assert not ok and "2 simulators are already booted (max 2)" in msg
    assert UDID_A in msg and UDID_B in msg and "Reuse an already-booted simulator" in msg
    ok, msg = load.admit("sim", snap(procs=procs(sims=2)), {})
    assert not ok and "xcrun simctl list devices booted" in msg
    assert load.admit("build", snap(procs=procs(sims=5)), {})[0]      # sims do not block builds


def test_the_sim_refusal_does_not_suggest_a_crash_looping_device(monkeypatch):
    from teyla import storage_sims
    monkeypatch.setattr(storage_sims, "crash_looping", lambda udid, *a, **k: 3 if udid == UDID_A else 0)
    ok, msg = load.admit("sim", snap(procs=procs(sims=2, udids=[UDID_A, UDID_B])), {})
    reuse = msg.splitlines()[1]
    assert not ok and UDID_B in reuse and UDID_A not in reuse
    assert f"Not {UDID_A}" in msg and "teyla storage sims --reap" in msg
    monkeypatch.setattr(storage_sims, "crash_looping", lambda udid, *a, **k: 2)
    ok, msg = load.admit("sim", snap(procs=procs(sims=2, udids=[UDID_A, UDID_B])), {})
    assert "(`xcrun simctl list devices booted`)" in msg.splitlines()[1]


def test_a_device_that_cannot_be_judged_is_still_suggested(monkeypatch):
    from teyla import storage_sims

    def boom(udid, *a, **k):
        raise OSError("no access")
    monkeypatch.setattr(storage_sims, "crash_looping", boom)
    ok, msg = load.admit("sim", snap(procs=procs(sims=2, udids=[UDID_A, UDID_B])), {})
    assert UDID_A in msg.splitlines()[1] and "Not " not in msg


def test_lane_cap_is_off_by_default_and_counts_headless_lanes():
    assert load.admit("lane", snap(procs=procs(lanes=50)), {})[0]
    ok, msg = load.admit("lane", snap(procs=procs(lanes=3)), {"max_lanes": 3})
    assert not ok and "3 headless agent lanes already run (max 3)" in msg
    assert load.admit("lane", snap(procs=procs(lanes=2)), {"max_lanes": 3})[0]


# --- config ------------------------------------------------------------------------------------

def test_guard_defaults():
    g = config.DEFAULTS["guard"]
    assert g == {"enabled": True, "max_sims": 2, "max_builds": 2, "max_lanes": 0, "swap_crit_pct": 40,
                 "swapout_mb_s": 20, "swap_grow_gb_30m": 4, "trend_window_min": 15, "hold_min": 3,
                 "compressor_warn_pct": 30, "compressor_crit_pct": 45, "load_warn_per_core": 4.0, "load_crit_per_core": 10.0,
                 "wait_timeout_s": 900, "settle_s": 180, "agent": False, "gradle_idle_min": 30, "alert": True,
                 "disk_warn_gb": 25, "disk_crit_gb": 8, "disk_trend_min": 15, "disk_sweep": True, "hung_tools": True,
                 "apps_quit": "off", "apps_quit_list": [], "apps_quit_idle_h": 4, "apps_quit_every_min": 5}
    assert load.guard_conf({"guard": {"max_sims": 5}})["max_sims"] == 5
    assert load.guard_conf({})["max_sims"] == 2


def test_config_set_coerces_guard_keys(tmp_path):
    p = tmp_path / "config.toml"
    assert config.set_value("guard.max_sims", "3", p).startswith("set")
    assert config.set_value("guard.load_warn_per_core", "5", p).startswith("set")
    assert config.set_value("guard.enabled", "false", p).startswith("set")
    cfg = config.load(p)["guard"]
    assert cfg["max_sims"] == 3 and type(cfg["max_sims"]) is int
    assert cfg["load_warn_per_core"] == 5.0 and type(cfg["load_warn_per_core"]) is float
    assert cfg["enabled"] is False
    assert config.set_value("guard.max_sims", "many", p).startswith("invalid")
    assert load.guard_conf(config.load(p))["max_sims"] == 3


# --- recorder ----------------------------------------------------------------------------------

def loaded_snap(sec=0, **kw) -> load.Snapshot:
    when = dt.datetime(2026, 10, 9, 20, 0, sec, tzinfo=dt.timezone(dt.timedelta(hours=2)))
    p = load.Procs(sims=2, drivers=[load.Driver(1, "gradle", 0, 5)], compilers=3, compiler_rss_bytes=GIB,
                   daemons=[load.Daemon(2, "gradle", 2 * GIB, 60)], claude=36, codex=17, grok=1, lanes=2,
                   chrome_renderers=9, chrome_renderer_rss_bytes=GIB, chrome_rss_bytes=11 * GIB,
                   vms=[load.Vm(3, "qemu-system-aarch64", 3 * GIB)],
                   top=[["Google Chrome", 11 * GIB], ["a:b,c", 4 * GIB], ["java", 2 * GIB], ["node", GIB]])
    return load.Snapshot(time=when.replace(second=sec).isoformat(timespec="seconds"), ram_bytes=24 * GIB, ncpu=10,
                         load1=579.67, load5=1, load15=1, swap_total_bytes=13 * GIB, swap_used_bytes=int(11.7 * GIB),
                         pressure=4, compressor_bytes=12 * GIB, procs=p, **kw)


def test_record_writes_a_header_then_one_line_and_reads_back(tmp_path):
    path = tmp_path / "sub" / "load.tsv"
    s = loaded_snap()
    v = load.assess(s, {})
    assert load.record(s, v, path) == path
    load.record(s, v, path)
    lines = path.read_text().splitlines()
    assert lines[0] == "#" + "\t".join(load.COLUMNS) and len(lines) == 3
    assert len(lines[1].split("\t")) == len(load.COLUMNS)
    assert lines[1].split("\t")[load.COLUMNS.index("top3")] == "Google Chrome:11.0,a_b_c:4.0,java:2.0"
    recs = load.read_records(path=path)
    assert len(recs) == 2
    r = recs[0]
    assert r["level"] == "CRITICAL" and r["pressure"] == 4 and r["load1"] == 579.67
    assert r["swap_used_bytes"] == int(11.7 * GIB) and r["ram_bytes"] == 24 * GIB and r["compressor_bytes"] == 12 * GIB
    assert (r["sims"], r["builds"], r["claude"], r["codex"], r["grok"], r["lanes"]) == (2, 1, 36, 17, 1, 2)
    assert r["compiler_rss_bytes"] == GIB and r["daemon_rss_bytes"] == 2 * GIB
    assert r["chrome_rss_bytes"] == 11 * GIB and r["vm_rss_bytes"] == 3 * GIB
    assert r["top3"] == [("Google Chrome", 11.0), ("a_b_c", 4.0), ("java", 2.0)]
    assert r["time"] == "2026-10-09T20:00:00+02:00"


def test_record_defaults_to_the_teyla_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TEYLA_HOME", str(tmp_path / "th"))
    s = loaded_snap()
    load.record(s, load.assess(s, {}))
    assert (tmp_path / "th" / "load.tsv").exists()
    assert len(load.read_records()) == 1


def test_unknown_fields_are_empty_cells_and_read_back_as_none(tmp_path):
    path = tmp_path / "load.tsv"
    s = load.Snapshot(time="2026-10-09T20:00:00+02:00")
    load.record(s, load.assess(s, {}), path)
    r = load.read_records(path=path)[0]
    assert r["pressure"] is None and r["load1"] is None and r["ram_bytes"] is None and r["top3"] == [] and r["level"] == "OK"


def test_the_file_is_trimmed_to_its_newest_half_with_the_header_kept(tmp_path):
    path = tmp_path / "load.tsv"
    for i in range(40):
        s = loaded_snap(sec=i)
        load.record(s, load.assess(s, {}), path, max_bytes=2000)
    lines = path.read_text().splitlines()
    assert lines[0].startswith("#")
    assert path.stat().st_size < 2000 + 400
    recs = load.read_records(path=path)
    assert recs and recs[-1]["time"].endswith("20:00:39+02:00")        # newest kept
    assert recs[0]["time"] != "2026-10-09T20:00:00+02:00"              # oldest gone
    secs = [int(r["time"][17:19]) for r in recs]
    assert secs == sorted(secs) and secs == list(range(secs[0], 40))   # contiguous tail
    assert not list(tmp_path.glob("*.tmp"))


def test_read_records_tolerates_junk_and_filters_by_time(tmp_path):
    path = tmp_path / "load.tsv"
    for sec in (0, 10, 20):
        s = loaded_snap(sec=sec)
        load.record(s, load.assess(s, {}), path)
    with open(path, "a") as f:
        f.write("not a record\n\x00\x01\ttoo\tfew\n" + "\t".join(["bad-time"] + ["x"] * (len(load.COLUMNS) - 1)) + "\n")
    assert len(load.read_records(path=path)) == 3
    t = lambda sec: dt.datetime(2026, 10, 9, 20, 0, sec, tzinfo=dt.timezone(dt.timedelta(hours=2)))
    assert [r["time"][17:19] for r in load.read_records(since=t(5), until=t(15), path=path)] == ["10"]
    assert len(load.read_records(since=t(10).timestamp(), path=path)) == 2
    assert load.read_records(path=tmp_path / "missing.tsv") == []


# --- wait --------------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class Sink:
    def __init__(self):
        self.text = ""

    def write(self, s):
        self.text += s

    def flush(self):
        pass


def test_wait_times_out_with_the_last_refusal_and_one_progress_line_a_minute():
    clock, out, err = Clock(), Sink(), Sink()
    busy = snap(procs=procs(builds=2))
    code = load.wait("build", {}, 300, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: busy, out=out, err=err)
    assert code == 3
    assert "2 builds already run (max 2)" in out.text
    assert 4 <= len(err.text.splitlines()) <= 6                  # ~one a minute over 300 s
    assert clock.t == 300


def test_wait_returns_zero_as_soon_as_the_slot_opens():
    clock, out, err = Clock(), Sink(), Sink()
    states = [snap(procs=procs(builds=3))] * 3 + [snap(procs=procs(builds=1))]
    it = iter(states)
    assert load.wait("build", {}, 900, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: next(it), out=out, err=err) == 0
    assert clock.slept == [15, 15, 15] and out.text == ""
    assert len(err.text.splitlines()) == 1


def test_wait_fails_open_when_the_snapshot_fails_and_uses_the_config_timeout():
    clock, out, err = Clock(), Sink(), Sink()
    assert load.wait("sim", {}, 10, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: None, out=out, err=err) == 0
    busy = snap(procs=procs(sims=2))
    code = load.wait("sim", {"wait_timeout_s": 40}, None, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: busy, out=out, err=err)
    assert code == 3 and sum(clock.slept) == 40


def test_wait_with_a_zero_timeout_checks_once():
    clock, out, err = Clock(), Sink(), Sink()
    busy = snap(procs=procs(sims=2))
    assert load.wait("sim", {}, 0, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: busy, out=out, err=err) == 3
    assert clock.slept == []


# --- the command -------------------------------------------------------------------------------

def args(**kw):
    base = dict(json=False, record=False, quiet=False, admit=None, wait=False, kind="build", timeout=None,
                replay=False, days=7, day=None, cwd=None, threads=False)
    return argparse.Namespace(**{**base, **kw})


def crowded() -> Machine:
    m = Machine(sysctl_text(swap_used_mb=12000, pressure=2))          # 11.7 GB of 24 GB: 49%
    for i in range(3):
        m.add(100 + i, f"launchd_sim /x/Devices/{UDID_A}/data")
    return m


def test_text_report_leads_with_the_verdict_and_exits_by_level(capsys):
    m = crowded()
    assert load.cmd_load(args(), run=m.run) == 2
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("load: CRITICAL — swap 11.7 GB = 49% of RAM")
    assert any(ln.startswith("sims: 3 booted") for ln in lines) and any(ln.startswith("agents:") for ln in lines)
    calm = Machine(sysctl_text())
    calm.add(1, "/bin/ls")
    assert load.cmd_load(args(), run=calm.run) == 0
    busy = Machine(sysctl_text(pressure=2))
    busy.add(1, "/bin/ls")
    assert load.cmd_load(args(), run=busy.run) == 1


def test_json_and_quiet_never_exit_nonzero_for_the_load(capsys, tmp_path):
    m = crowded()
    assert load.cmd_load(args(json=True), run=m.run) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["verdict"]["level"] == "CRITICAL" and d["snapshot"]["procs"]["sims"] == 3
    assert load.cmd_load(args(quiet=True, record=True), run=m.run) == 0
    assert capsys.readouterr().out == ""
    from teyla.corrections import teyla_home
    assert len(load.read_records(path=teyla_home() / "load.tsv")) == 1


def test_admit_prints_nothing_when_allowed_and_refuses_with_exit_2(capsys):
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    assert load.cmd_load(args(admit="build"), run=quiet.run) == 0
    assert capsys.readouterr().out == ""
    assert load.cmd_load(args(admit="sim"), run=crowded().run) == 2
    out = capsys.readouterr().out
    assert "sim refused" in out and UDID_A in out


def test_admit_fails_open_when_ps_fails_or_the_guard_is_off(capsys, tmp_path, monkeypatch):
    m = crowded()
    m.ps_fails = True
    assert load.cmd_load(args(admit="build"), run=m.run) == 0
    assert capsys.readouterr().out == ""

    def boom(cmd, timeout=60):
        raise RuntimeError("bug in the runner")
    assert load.cmd_load(args(admit="build"), run=boom) == 0

    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "off.toml")
    assert config.set_value("guard.enabled", "false", tmp_path / "off.toml").startswith("set")
    assert load.cmd_load(args(admit="sim"), run=crowded().run) == 0
    assert load.cmd_load(args(wait=True, kind="sim", timeout=0), run=crowded().run) == 0
    assert capsys.readouterr().out == ""


def test_the_report_with_a_dead_ps_says_so_and_exits_zero(capsys):
    m = Machine()
    m.ps_fails = True
    assert load.cmd_load(args(), run=m.run) == 0
    assert "could not read the process table" in capsys.readouterr().err


def test_wait_through_the_command_times_out_with_exit_3(capsys, monkeypatch):
    monkeypatch.setattr(load, "safe_snapshot", lambda run=None: snap(procs=procs(builds=5)))
    monkeypatch.setattr(load.time, "sleep", lambda s: None)
    t = iter(range(0, 10_000, 100))
    monkeypatch.setattr(load.time, "monotonic", lambda: next(t))
    assert load.cmd_load(args(wait=True, kind="build", timeout=250)) == 3
    assert "5 builds already run" in capsys.readouterr().out


def test_register_wires_the_flags():
    import teyla.cli as cli
    p = argparse.ArgumentParser()
    sp = p.add_subparsers()
    load.register(sp)
    a = p.parse_args(["load", "--admit", "sim"])
    assert a.fn is load.cmd_load and a.admit == "sim"
    a = p.parse_args(["load", "--wait", "--kind", "lane", "--timeout", "5"])
    assert a.wait and a.kind == "lane" and a.timeout == 5.0
    with pytest.raises(SystemExit):
        p.parse_args(["load", "--admit", "nope"])
    assert "teyla load" in cli.__doc__


# --- doctor ------------------------------------------------------------------------------------

def test_doctor_row_warns_at_critical_and_is_info_otherwise(monkeypatch):
    monkeypatch.setattr(load, "safe_snapshot", lambda run=None: snap(swap_used_bytes=int(11.7 * GIB), pressure=2))
    row = doctor._load_check(config.load())
    assert row["level"] == "WARN" and row["name"] == "machine:load" and row["fix"] == "teyla load"
    assert "swap 11.7 GB" in row["detail"]
    monkeypatch.setattr(load, "safe_snapshot", lambda run=None: snap(procs=procs(builds=3)))
    row = doctor._load_check(config.load())
    assert row["level"] == "INFO" and row["detail"].startswith("BUSY — 3 builds running")
    monkeypatch.setattr(load, "safe_snapshot", lambda run=None: snap())
    assert doctor._load_check(config.load())["detail"] == "OK"
    monkeypatch.setattr(load, "safe_snapshot", lambda run=None: None)
    assert doctor._load_check(config.load())["level"] == "INFO"



def test_codex_lane_with_global_options_before_exec():
    p = classify(
        ps_line(1, "/opt/vendor/codex/codex -m gpt-6.1-sol -c model_reasoning_effort=medium exec task"),
        ps_line(2, "/opt/vendor/codex/codex fix the exec path in the build"),
    )
    assert p.codex == 2
    assert p.lanes == 1        # only the first positional argument names the subcommand


def test_record_takes_a_lock_beside_the_file(tmp_path):
    snap = load.Snapshot(time="2026-10-09T20:00:00+02:00")
    path = load.record(snap, load.assess(snap, load.guard_conf({})), path=tmp_path / "load.tsv")
    assert (tmp_path / "load.tsv.lock").exists()
    assert len(load.read_records(path=path)) == 1


def test_only_the_daemon_main_class_makes_a_build_daemon():
    p = classify(ps_line(1, "/jdk/bin/java -cp /k/kotlin-compiler-embeddable-2.0.jar com.example.Server"),
                 ps_line(2, "/jdk/bin/java -cp /k/kotlin-daemon-client.jar:/g/GradleDaemonTools.jar com.example.Tool"))
    assert p.daemons == []


def test_the_daemon_class_must_be_javas_main_class_not_a_program_argument():
    p = classify(ps_line(1, "/jdk/bin/java -cp app.jar com.example.Server org.jetbrains.kotlin.daemon.KotlinCompileDaemon"),
                 ps_line(2, "/jdk/bin/java -jar tool.jar org.gradle.launcher.daemon.bootstrap.GradleDaemon"),
                 ps_line(3, "/jdk/bin/java --add-opens java.base/java.lang=ALL-UNNAMED -Xmx2g -cp /g/a.jar "
                            "org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.10"))
    assert [(d.pid, d.kind) for d in p.daemons] == [(3, "gradle")]


# --- the decision log --------------------------------------------------------------------------

def decisions():
    return load.read_decisions()


def test_decide_carries_the_verdict_and_a_one_line_reason():
    d = load.decide("build", snap(procs=procs(builds=2)), {})
    assert not d.allowed and d.level == "OK"          # at the cap is not above it
    assert d.reason == "2 builds already run (max 2)" and d.message.startswith("teyla guard: build refused")
    d = load.decide("sim", snap(swap_used_bytes=12 * GIB, pressure=4), {})
    assert not d.allowed and d.level == "CRITICAL" and d.reason.startswith("the machine is CRITICAL: ")
    ok = load.decide("lane", snap(), {})
    assert ok.allowed and ok.message == "" and ok.reason == "" and ok.level == "OK"
    assert load.admit("build", snap(procs=procs(builds=2)), {}) == (False, load.decide("build", snap(procs=procs(builds=2)), {}).message)


def test_admit_logs_each_decision_with_cwd_and_harness(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("TEYLA_HARNESS", "codex")
    monkeypatch.chdir(tmp_path)
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    assert load.cmd_load(args(admit="build"), run=quiet.run) == 0
    assert load.cmd_load(args(admit="sim"), run=crowded().run) == 2
    capsys.readouterr()
    ok, refused = decisions()
    assert (ok["kind"], ok["verdict"], ok["decision"], ok["reason"]) == ("build", "OK", "admitted", "")
    assert (refused["kind"], refused["verdict"], refused["decision"]) == ("sim", "CRITICAL", "refused")
    assert "swap" in refused["reason"] and refused["cwd"] == os.getcwd() and refused["harness"] == "codex"
    header = load.decisions_path().read_text().splitlines()[0]
    assert header == "#" + "\t".join(["time", "kind", "verdict", "decision", "reason", "cwd", "harness"])


def test_a_dead_ps_is_logged_as_unknown_and_a_disabled_guard_logs_nothing(tmp_path):
    m = crowded()
    m.ps_fails = True
    assert load.cmd_load(args(admit="build"), run=m.run) == 0
    (row,) = decisions()
    assert (row["verdict"], row["decision"]) == ("unknown", "admitted") and "snapshot failed" in row["reason"]
    off = tmp_path / "off.toml"
    config.CONFIG_PATH = off
    assert config.set_value("guard.enabled", "false", off).startswith("set")
    assert load.cmd_load(args(admit="sim"), run=crowded().run) == 0
    assert len(decisions()) == 1


def test_wait_logs_once_when_it_ends_not_once_per_poll():
    clock, out, err = Clock(), Sink(), Sink()
    states = [snap(procs=procs(builds=3))] * 3 + [snap(procs=procs(builds=1))]
    it = iter(states)
    assert load.wait("build", {}, 900, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: next(it), out=out, err=err) == 0
    (row,) = decisions()
    assert (row["kind"], row["decision"], row["reason"]) == ("build", "admitted", "wait: after 45s wait")
    clock2 = Clock()
    busy = snap(procs=procs(sims=2))
    assert load.wait("sim", {"settle_s": 0}, 60, poll_s=15, clock=clock2.now, sleeper=clock2.sleep, snap_fn=lambda: busy, out=out, err=err) == 3
    last = decisions()[-1]
    assert (last["kind"], last["decision"]) == ("sim", "refused")
    assert last["reason"] == "wait: timeout after 60s: 2 simulators are already booted (max 2)"
    assert len(decisions()) == 2


def test_an_immediate_wait_logs_an_empty_reason_and_a_failed_snapshot_is_let_through():
    clock, out, err = Clock(), Sink(), Sink()
    assert load.wait("build", {}, 10, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: snap(), out=out, err=err) == 0
    assert load.wait("build", {}, 10, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: None, out=out, err=err) == 0
    first, second = decisions()
    assert first["reason"] == "wait" and second["verdict"] == "unknown"


def test_the_log_keeps_one_line_per_decision_and_its_newest_half(tmp_path, monkeypatch):
    path = tmp_path / "d.tsv"
    load.log_decision("build", "BUSY", False, "a\tb\nc", path=path)
    (row,) = load.read_decisions(path=path)
    assert row["reason"] == "a b c"
    monkeypatch.setattr(load, "DECISIONS_MAX_BYTES", 600)
    for i in range(30):
        load.log_decision("sim", "OK", True, f"n{i}", path=path)
    rows = load.read_decisions(path=path)
    assert rows[-1]["reason"] == "n29" and len(rows) < 30
    assert path.read_text().startswith("#time")


def test_logging_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    load.log_decision("build", "OK", True, "", path=blocker / "sub" / "d.tsv")      # the parent is a file


def test_harness_name_reads_the_environment():
    assert load.harness_name({"TEYLA_HARNESS": "grok", "CLAUDECODE": "1"}) == "grok"
    assert load.harness_name({"CLAUDECODE": "1"}) == "claude"
    assert load.harness_name({"CODEX_THREAD_ID": "x"}) == "codex"
    assert load.harness_name({"GROK_SESSION": "x"}) == "grok"
    assert load.harness_name({"PATH": "/bin"}) == ""


def test_decision_summary_counts_the_last_hour(tmp_path):
    path = tmp_path / "d.tsv"
    now = dt.datetime(2026, 10, 19, 12, 0, tzinfo=dt.timezone.utc)
    old = now - dt.timedelta(hours=2)
    for t, kind, ok in ((old, "sim", False), (now - dt.timedelta(minutes=50), "build", True),
                        (now - dt.timedelta(minutes=10), "sim", False), (now - dt.timedelta(minutes=5), "sim", False),
                        (now - dt.timedelta(minutes=1), "build", False)):
        load.log_decision(kind, "BUSY", ok, "r", path=path, now=t)
    assert load.decision_summary(now.timestamp(), path=path) == "guard, last hour: 1 admitted, 3 refused (build 1, sim 2)"
    assert load.decision_summary(now.timestamp() + 7200, path=path) == ""


def test_the_text_report_ends_with_the_last_hours_decisions(capsys):
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    load.log_decision("sim", "BUSY", False, "x")
    load.cmd_load(args(), run=quiet.run)
    assert capsys.readouterr().out.splitlines()[-1] == "guard, last hour: 0 admitted, 1 refused (sim 1)"


# --- replay ------------------------------------------------------------------------------------

def rec_row(tsv_time, **kw):
    base = dict(time=tsv_time, ts=dt.datetime.fromisoformat(tsv_time).timestamp(), level="OK", pressure=1, load1=1.0, swap_used_bytes=0, ram_bytes=24 * GIB,
                compressor_bytes=0, sims=0, builds=0, compiler_rss_bytes=0, daemon_rss_bytes=0, claude=1, codex=0,
                grok=0, lanes=0, chrome_rss_bytes=0, vm_rss_bytes=0, top3=[], disk_free_bytes=50 * GIB, swapout_bytes=None,
                pageout_bytes=None, swapout_mb_s=None, pageout_mb_s=None)
    return {**base, **kw}


def test_replay_counts_levels_and_admissions_per_day():
    rows = [rec_row("2026-10-17T10:00:00+02:00"),
            rec_row("2026-10-17T10:01:00+02:00", sims=2),                       # at the cap, not above it: OK, but no third sim
            rec_row("2026-10-18T10:00:00+02:00", pressure=2),                   # BUSY
            rec_row("2026-10-18T10:01:00+02:00", pressure=4, builds=1)]         # CRITICAL
    days = load.replay(rows, {}, ncpu=10)
    assert [d["day"] for d in days] == ["2026-10-17", "2026-10-18"]
    d17, d18 = days
    assert d17["levels"] == {"OK": 2, "BUSY": 0, "WORSENING": 0, "CRITICAL": 0}
    assert d17["sim"]["OK"] == 1 and d17["build"]["OK"] == 2
    assert d18["levels"] == {"OK": 0, "BUSY": 1, "WORSENING": 0, "CRITICAL": 1}
    assert d18["sim"]["BUSY"] == 1 and d18["build"]["BUSY"] == 1 and d18["sim"]["CRITICAL"] == 0
    assert d18["episodes"] == 1 and d18["new_min"] == 0                          # CRITICAL alone: not new


def test_replay_reads_the_thresholds_from_the_config():
    rows = [rec_row("2026-10-18T10:00:00+02:00", compressor_bytes=8 * GIB)]      # 33% of RAM
    assert load.replay(rows, {}, ncpu=10)[0]["levels"]["BUSY"] == 1
    assert load.replay(rows, {"compressor_warn_pct": 40}, ncpu=10)[0]["levels"]["OK"] == 1


def test_replay_turns_a_record_back_into_a_snapshot():
    s = load.snapshot_from_record(rec_row("2026-10-18T10:00:00+02:00", builds=2, sims=1, lanes=3, pressure=2,
                                          swapout_bytes=5), ncpu=8)
    assert (s.procs.builds, s.procs.sims, s.procs.lanes, s.pressure, s.ncpu, s.swapout_bytes) == (2, 1, 3, 2, 8, 5)


def spike_rows(minutes=range(0, 41), spike_at=20, base="2026-10-18T22:{:02d}:00+02:00", grow_gb_per_min=0.5):
    """Calm, then swap climbs by `grow_gb_per_min` for five minutes from `spike_at`, memory pressure 2 for nine, then holds."""
    out, swap = [], 4 * GIB
    for m in minutes:
        if spike_at <= m < spike_at + 5:
            swap += int(grow_gb_per_min * GIB)
        out.append(rec_row(base.format(m), swap_used_bytes=swap, pressure=2 if spike_at <= m < spike_at + 9 else 1))
    return out


def test_replay_marks_a_swap_spike_worsening_and_holds_new_work_after_it():
    detail = []
    days = load.replay(spike_rows(), {}, ncpu=10, detail=detail)
    by_min = {r["time"][14:16]: r for r in detail}
    assert by_min["10"]["level"] == "OK" and by_min["10"]["sim"] and not by_min["10"]["held"]
    worse = [m for m, r in by_min.items() if r["level"] == "WORSENING"]
    assert worse and all(20 <= int(m) <= 28 for m in worse)
    assert not by_min[worse[0]]["sim"] and not by_min[worse[0]]["build"]
    last_bad = max(int(m) for m in worse)
    assert by_min[f"{last_bad + 1:02d}"]["held"] and not by_min[f"{last_bad + 1:02d}"]["sim"]       # the hold
    assert by_min[f"{last_bad + 6:02d}"]["sim"] and not by_min[f"{last_bad + 6:02d}"]["held"]         # five minutes later
    (d,) = days
    assert d["levels"]["WORSENING"] == len(worse) and d["episodes"] == 1 and d["new_min"] > 5 and d["timeouts"] == 0


def test_replay_hold_can_be_switched_off_and_a_calm_swap_never_trips():
    detail = []
    load.replay(spike_rows(), {"hold_min": 0}, ncpu=10, detail=detail)
    assert not any(r["held"] for r in detail)
    steady = [rec_row(f"2026-10-18T22:{m:02d}:00+02:00", swap_used_bytes=14 * GIB) for m in range(30)]
    (d,) = load.replay(steady, {}, ncpu=10)
    assert d["levels"] == {"OK": 30, "BUSY": 0, "WORSENING": 0, "CRITICAL": 0}                      # 58% of RAM in swap, not moving


def test_render_replay_has_a_row_per_day_and_a_total():
    days = load.replay([rec_row("2026-10-17T10:00:00+02:00"), rec_row("2026-10-18T10:00:00+02:00", pressure=2)], {}, ncpu=10)
    lines = load.render_replay(days).splitlines()
    assert lines[0].split()[:6] == ["day", "rows", "OK", "BUSY", "WORS", "CRIT"]
    assert lines[1].startswith("2026-10-17") and lines[3].startswith("total")
    assert lines[3].split()[1:6] == ["2", "1", "1", "0", "0"]
    assert any(ln.startswith("day") and "episodes" in ln for ln in lines)
    assert "no recorded rows" in load.render_replay([])


def test_render_detail_prints_the_changes_of_state_only():
    detail = []
    load.replay(spike_rows(), {}, ncpu=10, detail=detail)
    text = load.render_detail(detail, "2026-10-18")
    lines = text.splitlines()
    assert 3 <= len(lines) < len(detail) and "WORSENING" in text and "REFUSED" in text and "held" in text
    assert load.render_detail(detail, "2026-01-01") == "no rows"


def test_replay_command_reads_load_tsv_for_the_last_n_days(capsys):
    now = dt.datetime.now().astimezone()
    for days_ago, pressure in ((10, 4), (1, 2)):
        when = now - dt.timedelta(days=days_ago)
        snap_ = load.Snapshot(time=when.isoformat(timespec="seconds"), ram_bytes=24 * GIB, ncpu=10, load1=1.0, pressure=pressure,
                              swap_used_bytes=0, compressor_bytes=0, disk_free_bytes=50 * GIB)
        load.record(snap_, load.assess(snap_, {}))
    assert load.cmd_load(args(replay=True, days=3)) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1].startswith("(an episode") and [ln for ln in lines if ln.startswith("total")][0].split()[:5] == ["total", "1", "0", "1", "0"]
    day = (now - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    assert load.cmd_load(args(replay=True, day=day)) == 0
    assert "BUSY" in capsys.readouterr().out
    assert load.cmd_load(args(replay=True, day="yesterday")) == 1


def test_register_wires_replay():
    p = argparse.ArgumentParser()
    load.register(p.add_subparsers())
    a = p.parse_args(["load", "--replay", "--days", "3"])
    assert a.replay and a.days == 3.0 and p.parse_args(["load", "--replay"]).days == 7


# --- vm_stat, the trend, WORSENING -----------------------------------------------------------------

T0 = dt.datetime(2026, 10, 18, 22, 0, tzinfo=dt.timezone(dt.timedelta(hours=2)))


def at(minutes: float) -> dt.datetime:
    return T0 + dt.timedelta(minutes=minutes)


def hist_row(minutes, swap_gb=4.0, disk_gb=50.0, swapout=None, level="BUSY"):
    return {"ts": at(minutes).timestamp(), "swap_used_bytes": int(swap_gb * GIB), "disk_free_bytes": int(disk_gb * GIB),
            "swapout_bytes": swapout, "level": level}


def now_snap(minutes=15, swap_gb=4.0, disk_gb=50.0, swapout=None, **kw) -> load.Snapshot:
    return snap(time=at(minutes).isoformat(timespec="seconds"), swap_used_bytes=int(swap_gb * GIB),
                disk_free_bytes=int(disk_gb * GIB), swapout_bytes=swapout, **kw)


def test_vm_stat_gives_the_counters_in_bytes_and_garbage_gives_none():
    assert load.parse_vm_stat(VM_STAT_TEXT) == (9180071 * 16384, 960379 * 16384)
    assert load.parse_vm_stat("Swapouts: 100.\nPageouts: 3.") == (100 * 16384, 3 * 16384)      # no header: 16 KB pages
    assert load.parse_vm_stat("") == (None, None) and load.parse_vm_stat("nonsense") == (None, None)


def test_a_dead_vm_stat_only_leaves_its_fields_none():
    m = Machine()
    m.vm_stat = None
    m.add(1, "/bin/ls")
    s = snap_of(m)
    assert s.swapout_bytes is None and s.pageout_bytes is None and s.ram_bytes == 24 * GIB
    assert load.snapshot(m.run, vm=False).swapout_bytes is None and [c[0] for c in m.calls].count("vm_stat") == 1


def test_a_short_history_says_nothing_but_the_swap_out_rate_needs_only_thirty_seconds():
    t = load.compute_trend([hist_row(14, swapout=0)], now_snap(swap_gb=9, swapout=40 * 1024 ** 2 * 60), {})
    assert t.swap_gb_30m is None and t.disk_free_ahead_gb is None
    assert t.swapout_mb_s == pytest.approx(40.0)                                      # 40 MB/s over 60 s
    assert load.compute_trend([], now_snap(), {}).swapout_mb_s is None
    assert load.compute_trend([hist_row(14.9, swapout=0)], now_snap(swapout=10), {}).swapout_mb_s is None    # under 30 s apart
    assert load.compute_trend([hist_row(14, swapout=10 ** 9)], now_snap(swapout=5), {}).swapout_mb_s is None  # a reboot


def test_slopes_are_fitted_over_the_window_and_projected_ahead():
    rows = [hist_row(m, swap_gb=4 + 0.2 * m, disk_gb=50 - 0.5 * m) for m in range(0, 15)]
    t = load.compute_trend(rows, now_snap(15, swap_gb=7.0, disk_gb=42.5), {})
    assert t.swap_gb_30m == pytest.approx(6.0, abs=0.05) and t.disk_free_ahead_gb == pytest.approx(42.5 - 7.5, abs=0.1)  # disk: 15 min ahead
    assert t.swap_recent_gb == pytest.approx(1.0, abs=0.05) and t.disk_recent_gb == pytest.approx(2.5, abs=0.05)
    assert t.points == 16
    old = [hist_row(m - 40, swap_gb=1.0) for m in range(0, 10)]
    assert load.compute_trend(old, now_snap(), {}).points == 1                         # older than the window: ignored


def test_swap_growth_alone_is_not_worsening_but_growth_with_pressure_or_swap_out_is():
    rows = [hist_row(m, swap_gb=4 + 0.2 * m, swapout=0) for m in range(0, 15)]       # +6.5 GB per 30 min, swap-out 0
    s = now_snap(15, swap_gb=7.0, swapout=0, pressure=1)
    t = load.compute_trend(rows, s, {})
    assert t.swap_gb_30m > 4 and t.swapout_mb_s == pytest.approx(0.0)
    assert load.assess(s, {}, t).level != "WORSENING"
    s2 = now_snap(15, swap_gb=7.0, swapout=0, pressure=2)
    assert load.assess(s2, {}, load.compute_trend(rows, s2, {})).level == "WORSENING"
    s3 = now_snap(15, swap_gb=7.0, swapout=8 * 1024 ** 2 * 180, pressure=1)           # 8 MB/s over the last 3 min
    t3 = load.compute_trend(rows, s3, {})
    assert t3.swapout_mb_s == pytest.approx(8.0, abs=0.5)
    v3 = load.assess(s3, {}, t3)
    assert v3.level == "WORSENING" and any(r.startswith("swap growing") for r in v3.reasons)


def test_worsening_trips_on_each_signal_alone_and_not_on_a_flat_history():
    flat = [hist_row(m) for m in range(0, 15)]
    assert load.assess(now_snap(), {}, load.compute_trend(flat, now_snap(), {})).level == "OK"
    grow = [hist_row(m, swap_gb=4 + 0.2 * m) for m in range(0, 15)]
    s = now_snap(15, swap_gb=7.0, pressure=2)
    v = load.assess(s, {}, load.compute_trend(grow, s, {}))
    assert v.level == "WORSENING" and v.exit_code == 1 and v.worsening == v.reasons[:1]
    assert v.reasons[0].startswith("swap growing 6.0 GB per 30 min (+1.0 GB in the last 5 min")
    stopped = [hist_row(m, swap_gb=min(4 + 0.5 * m, 7.0)) for m in range(0, 15)]       # it climbed, then flattened
    s2 = now_snap(15, swap_gb=7.0)
    t2 = load.compute_trend(stopped, s2, {})
    assert t2.swap_gb_30m > 4 and t2.swap_recent_gb == pytest.approx(0.0)
    assert load.assess(s2, {}, t2).level == "OK"                                        # a spike that has stopped does not hold the state
    fall = [hist_row(m, disk_gb=40 - 1.5 * m) for m in range(0, 15)]
    s3 = now_snap(15, disk_gb=17.5)
    v3 = load.assess(s3, {}, load.compute_trend(fall, s3, {}))
    assert v3.level == "WORSENING" and "disk 17.5 GB free and falling" in v3.reasons[0] and "under the 8 GB critical line" in v3.reasons[0]
    assert "on this trend full in 15 min" in v3.reasons[0]                              # the slope runs past zero: full, not "-27.5 GB"
    assert load._disk_ahead(6.04) == "6.0 GB free" and load._disk_ahead(-3.8) == "full" and load._disk_ahead(0.0) == "full"
    lines = load.trend_lines(load.compute_trend(fall, s3, {}), {})
    assert any("disk forecast: full in 15 min at the current rate" in ln for ln in lines)   # a forecast, not a reading
    text = load.render(s3, v3, load.compute_trend(fall, s3, {}), {})
    assert "disk: 17.5 GB free now" in text
    s4 = now_snap(15, swap_gb=7.0, swap_total_bytes=9 * GIB)
    mem = load.render(s4, load.assess(s4, {}), None, {}).split("memory: ")[1].splitlines()[0]
    assert "swap 7.0 GB (" in mem and "% of RAM)" in mem and "of 9.0 GB" not in mem      # one swap format: used, then % of RAM
    out = load.compute_trend([hist_row(14, swapout=0)], now_snap(swapout=30 * 1024 ** 2 * 60), {})
    assert load.assess(now_snap(), {}, out).reasons == ["swap-out 30 MB/s over the last 3 min (worsening ≥ 20 MB/s)"]
    assert load.assess(now_snap(), {"swapout_mb_s": 0}, out).level == "OK"             # 0 = off
    assert load.assess(now_snap(), {"swapout_mb_s": 50}, out).level == "OK"


def test_old_swap_under_pressure_is_critical_only_while_swap_still_grows():
    """2026-11-09: swap flat at 9.8 GB (41% of 24 GB) for three hours; each build pushed pressure to warn and
    the flat swap made it CRITICAL, then the hold refused builds on an idle machine."""
    flat = [hist_row(m, swap_gb=9.8) for m in range(0, 15)]
    s = now_snap(15, swap_gb=9.8, pressure=2)
    v = load.assess(s, {}, load.compute_trend(flat, s, {}))
    assert v.level == "BUSY" and v.reasons == ["memory pressure is warn (level 2)"]
    grow = [hist_row(m, swap_gb=9.0 + 0.1 * m) for m in range(0, 15)]                    # 0.5 GB in the last 5 min
    s2 = now_snap(15, swap_gb=10.5, pressure=2)
    v2 = load.assess(s2, {}, load.compute_trend(grow, s2, {}))
    assert v2.level == "CRITICAL" and v2.reasons[0] == "swap 10.5 GB = 44% of RAM and growing (critical ≥ 40% under memory pressure)"
    writing = load.compute_trend([hist_row(14, swap_gb=9.8, swapout=0)], now_snap(swap_gb=9.8, pressure=2, swapout=6 * 1024 ** 2 * 60), {})
    assert writing.swap_recent_gb is None and load.assess(now_snap(swap_gb=9.8, pressure=2), {}, writing).level == "CRITICAL"   # swap-out 6 MB/s
    assert load.assess(now_snap(swap_gb=9.8, pressure=2), {}, load.compute_trend([], now_snap(), {})).level == "CRITICAL"       # no history: assume it grows
    assert load.assess(s, {}, None).level == "CRITICAL"                                                                          # no trend at all, as before
    assert load.assess(now_snap(15, swap_gb=9.8, pressure=1), {}, load.compute_trend(flat, s, {})).level == "OK"


def test_critical_wins_over_worsening_and_keeps_both_reasons():
    out = load.compute_trend([hist_row(14, swapout=0)], now_snap(swapout=30 * 1024 ** 2 * 60, pressure=4), {})
    v = load.assess(now_snap(pressure=4), {}, out)
    assert v.level == "CRITICAL" and v.n_critical == 1 and len(v.reasons) == 2 and v.worsening == v.reasons[1:]


def worse_trend(held_ago_min=None, level="WORSENING"):
    rows = [hist_row(m, swap_gb=4 + 0.2 * m, level="BUSY") for m in range(0, 15)]
    if held_ago_min is not None:
        rows.append({**hist_row(15 - held_ago_min), "level": level})
    return rows


def test_a_worsening_machine_refuses_new_sims_and_builds_whatever_the_count_but_not_lanes():
    s = now_snap(15, swap_gb=7.0, pressure=2, procs=procs(sims=0, builds=0))
    t = load.compute_trend(worse_trend(), s, {})
    for kind in ("sim", "build"):
        d = load.decide(kind, s, {}, t)
        assert not d.allowed and d.level == "WORSENING" and d.reason.startswith("the machine is getting worse: swap growing")
        assert "Work already running is not affected." in d.message and f"--kind {kind}" in d.message
    assert load.decide("lane", s, {}, t).allowed
    assert load.decide("sim", s, {}, None).allowed                                       # no trend, as before


def test_the_hold_keeps_refusing_for_three_minutes_after_the_last_bad_sample():
    calm = now_snap(15, swap_gb=4.0)
    rows = [hist_row(m, swap_gb=4.0, level="BUSY") for m in range(0, 15)]
    assert load.decide("sim", calm, {}, load.compute_trend(rows + [{**hist_row(13), "level": "CRITICAL"}], calm, {})).allowed is False
    t = load.compute_trend(rows + [{**hist_row(13), "level": "CRITICAL"}], calm, {})
    d = load.decide("build", calm, {}, t)
    assert d.level == "OK" and d.reason.startswith("held after CRITICAL 2 min ago") and "(1 min left)" in d.message
    assert load.decide("lane", calm, {}, t).allowed
    assert load.decide("sim", calm, {}, load.compute_trend(rows + [{**hist_row(11), "level": "WORSENING"}], calm, {})).allowed  # 4 min ago
    assert load.decide("sim", calm, {"hold_min": 0}, t).allowed                          # no hold configured
    assert load.decide("sim", calm, {"hold_min": 30}, load.compute_trend(rows + [{**hist_row(4), "level": "WORSENING"}], calm, {"hold_min": 30})).allowed is False


def test_a_hook_that_saw_the_spike_between_two_ticks_leaves_a_mark_in_the_hold():
    calm = now_snap(15, swap_gb=4.0)
    rows = [hist_row(m, swap_gb=4.0, level="BUSY") for m in range(0, 15)]
    seen = [{"ts": at(13).timestamp(), "verdict": "CRITICAL"}, {"ts": at(14).timestamp(), "verdict": "BUSY"}]
    t = load.compute_trend(rows, calm, {}, seen)
    assert t.held_level == "CRITICAL" and t.held_ago_s == pytest.approx(120)
    assert not load.decide("sim", calm, {}, t).allowed
    assert load.compute_trend(rows, calm, {}, seen[1:]).held_level is None


def test_the_caps_still_apply_when_nothing_is_wrong_and_stay_two():
    assert config.DEFAULTS["guard"]["max_sims"] == 2 and config.DEFAULTS["guard"]["max_builds"] == 2
    s = now_snap(procs=procs(sims=2))
    t = load.compute_trend([hist_row(m, level="OK") for m in range(0, 15)], s, {})
    assert not load.decide("sim", s, {}, t).allowed and load.decide("build", s, {}, t).allowed


def test_current_trend_reads_the_recorder_file_and_the_decision_log(tmp_path):
    rec_path, dec_path = tmp_path / "load.tsv", tmp_path / "d.tsv"
    for m in range(0, 15):
        s = now_snap(m, swap_gb=4 + 0.2 * m, swapout=m * 1024 ** 2 * 60, pressure=2)
        load.record(s, load.assess(s, {}), path=rec_path)
    load.log_decision("sim", "CRITICAL", False, "x", path=dec_path, now=at(14))
    s = now_snap(15, swap_gb=7.0, swapout=15 * 1024 ** 2 * 60, pressure=2)
    t = load.current_trend(s, {}, records=rec_path, decisions=dec_path)
    assert t.swap_gb_30m == pytest.approx(6.0, abs=0.1) and t.swapout_mb_s == pytest.approx(1.0, abs=0.1)
    assert t.held_level == "CRITICAL" and load.assess(s, {}, t).level == "WORSENING"
    assert load.current_trend(s, {}, records=tmp_path / "none.tsv", decisions=tmp_path / "none2.tsv").points == 1


def test_current_trend_never_raises(monkeypatch):
    monkeypatch.setattr(load, "read_tail_records", lambda *a, **k: 1 / 0)
    assert load.current_trend(now_snap(), {}) is None


def test_the_recorder_writes_counters_and_rates_and_old_rows_still_read(tmp_path):
    path = tmp_path / "load.tsv"
    a, b = now_snap(0, swapout=10 * 1024 ** 2), now_snap(1, swapout=70 * 1024 ** 2)
    a.pageout_bytes, b.pageout_bytes = 0, 6 * 1024 ** 2
    load.record(a, load.assess(a, {}), path=path)
    load.record(b, load.assess(b, {}), path=path)
    first, second = load.read_records(path=path)
    assert first["swapout_bytes"] == 10 * 1024 ** 2 and first["swapout_mb_s"] is None
    assert second["swapout_mb_s"] == pytest.approx(1.0) and second["pageout_mb_s"] == pytest.approx(0.1)
    line = "\t".join(load.record_fields(a, load.assess(a, {}))[:load._MIN_COLUMNS + 1])      # up to disk_free_bytes
    assert load.parse_record(line)["swapout_bytes"] is None and load.parse_record(line)["disk_free_bytes"] is not None
    assert load.parse_record("\t".join(["x"] * 5)) is None


def test_a_rate_across_a_long_gap_or_a_reboot_is_not_recorded():
    a = {"ts": at(0).timestamp(), "swapout_bytes": 100, "pageout_bytes": 100}
    assert load.rates(a, now_snap(30, swapout=10 ** 9)) == (None, None)
    assert load.rates(a, now_snap(1, swapout=50))[0] is None


def test_wait_blocks_through_the_hold_and_goes_on_when_it_has_passed():
    clock, out, err = Clock(), Sink(), Sink()
    calm = now_snap(15)
    held = load.compute_trend([hist_row(m, level="BUSY") for m in range(0, 15)] + [{**hist_row(13), "level": "CRITICAL"}], calm, {})
    free = load.compute_trend([hist_row(m, level="BUSY") for m in range(0, 15)], calm, {})
    seq = iter([held, held, free])
    code = load.wait("sim", {}, 900, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: calm, out=out, err=err,
                     trend_fn=lambda s: next(seq))
    assert code == 0 and clock.slept == [15, 15] and "held after CRITICAL" in err.text
    clock2 = Clock()
    assert load.wait("sim", {}, 60, poll_s=15, clock=clock2.now, sleeper=clock2.sleep, snap_fn=lambda: calm, out=out, err=err,
                     trend_fn=lambda s: held) == 3 and "held after CRITICAL" in out.text         # the hold outlasts the timeout


def test_a_wait_poll_that_sees_critical_leaves_a_mark_so_the_next_poll_is_held():
    clock, out, err = Clock(), Sink(), Sink()
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    states = iter([snap(time=now, swap_used_bytes=12 * GIB, pressure=4)] + [snap(time=now)] * 10)
    code = load.wait("sim", {}, 60, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: next(states), out=out, err=err)
    assert code == 3 and "held after CRITICAL" in out.text                       # the spike cleared, the hold did not
    rows = decisions()
    assert rows[0]["verdict"] == "CRITICAL" and rows[0]["decision"] == "refused" and rows[0]["reason"].startswith("wait: the machine is CRITICAL")
    assert [r["verdict"] for r in rows].count("CRITICAL") == 1                   # one mark, not one per poll


def test_an_admitted_row_ends_a_refusal_episode():
    rows = [rec_row(f"2026-10-18T10:{m:02d}:00+02:00", pressure=4 if m in (0, 12) else 1) for m in range(0, 21)]
    d = load.replay(rows, {}, ncpu=10)[0]
    assert d["episodes"] == 2 and d["longest_min"] <= 11.5                       # two waits, not one 22-minute wait


def test_the_text_report_shows_the_trend_and_the_hold_and_json_carries_them(capsys, tmp_path):
    quiet = Machine(sysctl_text(swap_used_mb=4300))
    quiet.add(1, "/bin/ls")
    now = dt.datetime.now().astimezone()
    for m in range(15, 0, -1):
        s = snap(time=(now - dt.timedelta(minutes=m)).isoformat(timespec="seconds"), swap_used_bytes=int((4 + 0.01 * (15 - m)) * GIB),
                 disk_free_bytes=40 * GIB)
        load.record(s, load.Verdict("CRITICAL" if m == 2 else "BUSY"))
    assert load.cmd_load(args(), run=quiet.run) in (0, 1)
    out = capsys.readouterr().out
    assert "trend (15 min, " in out and "swap +" in out and "hold: CRITICAL 2 min ago" in out
    assert load.cmd_load(args(json=True), run=quiet.run) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["trend"]["held_level"] == "CRITICAL" and d["trend"]["points"] >= 10


def test_admit_through_the_command_refuses_during_the_hold_and_logs_the_verdict_it_saw(capsys):
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    now = dt.datetime.now().astimezone()
    for m in range(8, 0, -1):
        s = snap(time=(now - dt.timedelta(minutes=m)).isoformat(timespec="seconds"), disk_free_bytes=40 * GIB)
        load.record(s, load.Verdict("WORSENING" if m == 2 else "BUSY"))
    assert load.cmd_load(args(admit="sim"), run=quiet.run) == 2
    assert "held after WORSENING 2 min ago" in capsys.readouterr().out
    assert load.cmd_load(args(admit="lane"), run=quiet.run) == 0
    row = [r for r in decisions() if r["kind"] == "sim"][0]
    assert row["decision"] == "refused" and row["reason"].startswith("held after WORSENING")


# --- footprint instead of RSS ---------------------------------------------------------------------

def _two_sims_and_a_vm() -> Machine:
    m = Machine()
    for i in range(3):
        m.add(100 + i, f"{SIM_RT}/usr/libexec/backboardd", rss_kb=2 * 1024 * 1024 // 3)      # 3 x ~0.67 GB RSS, shared pages
    m.add(200, "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
               "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine",
          rss_kb=800 * 1024)
    return m


def test_snapshot_uses_the_footprint_where_the_provider_knows_it_and_rss_elsewhere():
    m = _two_sims_and_a_vm()
    seen = []

    def provider(pids):
        seen.append(list(pids))
        return {200: int(5.05 * GIB), 100: 100 * 1024 ** 2}          # 101 and 102: unreadable, so RSS

    s = load.snapshot(m.run, footprints=provider)
    assert seen == [[100, 101, 102, 200]]
    assert s.procs.vms[0].rss_bytes == int(5.05 * GIB)               # the VM is no longer 0.8 GB
    assert load.gb(s.procs.vm_rss_bytes) == "5.0 GB"
    sims = dict((n, b) for n, b in s.procs.top)["iOS 27.0 simulator"]
    assert sims == 100 * 1024 ** 2 + 2 * (2 * 1024 * 1024 // 3) * 1024


def test_the_top_list_and_the_alert_blame_the_footprint_not_the_rss():
    m = Machine()
    m.add(1, "/Applications/Big.app/Contents/MacOS/Big", rss_kb=9 * 1024 * 1024)        # 9 GB RSS, mostly shared
    m.add(2, "/Applications/Real.app/Contents/MacOS/Real", rss_kb=1 * 1024 * 1024)
    s = load.snapshot(m.run, footprints=lambda pids: {1: GIB, 2: 6 * GIB})
    assert [n for n, _ in s.procs.top] == ["Real", "Big"]
    assert s.procs.top[0][1] == 6 * GIB


@pytest.mark.parametrize("answer", [{}, None, "nope", {1: 0}, {1: -5}, {1: "big"}])
def test_an_empty_or_nonsense_provider_answer_keeps_every_rss(answer):
    m = Machine()
    m.add(1, "/Applications/Big.app/Contents/MacOS/Big", rss_kb=2048)
    s = load.snapshot(m.run, footprints=lambda pids: answer)
    assert s.procs.top == [["Big", 2048 * 1024]]


def test_a_provider_that_raises_keeps_every_rss():
    m = Machine()
    m.add(1, "/Applications/Big.app/Contents/MacOS/Big", rss_kb=2048)

    def boom(pids):
        raise OSError("no libproc")

    assert load.snapshot(m.run, footprints=boom).procs.top == [["Big", 2048 * 1024]]


def test_the_default_provider_is_the_injectable_one(monkeypatch):
    monkeypatch.setattr(load, "default_footprints", lambda pids: {7: 3 * GIB})
    m = Machine()
    m.add(7, "/Applications/Big.app/Contents/MacOS/Big", rss_kb=2048)
    assert load.snapshot(m.run).procs.top == [["Big", 3 * GIB]]


def test_native_footprints_without_the_call_answers_nothing(monkeypatch):
    monkeypatch.setattr(load, "_proc_pid_rusage", False)
    assert load.native_footprints([os.getpid(), 1]) == {}


def test_the_rusage_struct_matches_the_sdk_header():
    # <sys/resource.h>: uint8_t ri_uuid[16], then 18 uint64_t; ri_phys_footprint is the eighth counter
    assert ctypes.sizeof(load.RusageInfoV2) == 160
    assert load.RusageInfoV2.ri_phys_footprint.offset == 72


@pytest.mark.skipif(sys.platform != "darwin", reason="proc_pid_rusage is a macOS call")
def test_native_footprints_reads_this_process_without_root():
    fp = load.native_footprints([os.getpid(), 2 ** 30])           # the second pid does not exist
    assert 2 ** 30 not in fp
    assert 1 * 1024 ** 2 < fp[os.getpid()] < 64 * GIB             # a Python process: tens of MB, never zero or garbage


# --- one heavy admission at a time -----------------------------------------------------------------

def _at(seconds: int, **kw) -> load.Snapshot:
    base = dt.datetime(2026, 10, 27, 19, 41, 0, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=seconds)
    return snap(time=base.isoformat(timespec="seconds"), **kw)


def test_a_lease_younger_than_settle_s_refuses_a_new_sim_or_build():
    lease = load.Lease("sim", load.snap_ts(_at(0)))
    d = load.decide("build", _at(40), {}, lease=lease)
    assert not d.allowed and "a simulator was let in 40 s ago; waiting for it to settle" in d.reason
    assert "teyla load --wait --kind build" in d.message and "Work already running is not affected" in d.message
    assert not load.decide("sim", _at(179), {}, lease=lease).allowed
    assert load.decide("sim", _at(180), {}, lease=lease).allowed             # settled
    assert load.decide("build", _at(40), {"settle_s": 0}, lease=lease).allowed    # switched off
    assert load.decide("lane", _at(40), {}, lease=lease).allowed                  # lanes are unaffected
    assert load.decide("build", _at(40), {}).allowed                              # no lease, no refusal


def test_a_lease_from_the_future_or_of_an_unknown_kind_is_ignored():
    assert load.decide("sim", _at(0), {}, lease=load.Lease("sim", load.snap_ts(_at(600)))).allowed   # a broken clock
    assert load.decide("sim", _at(10), {}, lease=load.Lease("lane", load.snap_ts(_at(0)))).allowed


def test_a_slower_decider_with_an_older_reading_is_held_by_a_newer_lease(tmp_path):
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    assert load.decide_leased("sim", _at(20), {}, lease_file=lf, lock_file=kf, cwd="/work/tree-a").allowed
    late = load.decide_leased("build", _at(5), {}, lease_file=lf, lock_file=kf, cwd="/work/tree-b")   # read before, locked after
    assert not late.allowed and "a simulator was let in 0 s ago" in late.reason


def test_two_admissions_in_a_row_second_refused_then_admitted_after_settle_s(tmp_path):
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    first = load.decide_leased("sim", _at(0), {}, lease_file=lf, lock_file=kf, cwd="/work/tree-a")
    second = load.decide_leased("build", _at(7), {}, lease_file=lf, lock_file=kf, cwd="/work/tree-b")  # the herd: 7 s later
    assert first.allowed and not second.allowed
    assert "a simulator was let in 7 s ago" in second.reason
    assert kf.exists()                                                                   # the lock path was used
    assert load.read_lease(lf).kind == "sim"                                             # a refusal takes no lease
    third = load.decide_leased("build", _at(181), {}, lease_file=lf, lock_file=kf, cwd="/work/tree-b")
    assert third.allowed and load.read_lease(lf).kind == "build"


def test_the_same_worktree_is_not_held_by_its_own_lease():
    lease = load.Lease("build", load.snap_ts(_at(0)), "/work/tree-a")
    assert load.decide("sim", _at(30), {}, lease=lease, cwd="/work/tree-a").allowed          # its build, then its tests
    assert not load.decide("sim", _at(30), {}, lease=lease, cwd="/work/tree-b").allowed      # another worktree waits
    assert not load.decide("sim", _at(30), {}, lease=load.Lease("build", load.snap_ts(_at(0)), ""), cwd="").allowed


def test_worktree_of_finds_the_checkout_or_linked_worktree_root(tmp_path, monkeypatch):
    main, linked = tmp_path / "main", tmp_path / "linked"
    (main / ".git").mkdir(parents=True)
    (main / "App" / "Sources").mkdir(parents=True)
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /elsewhere\n")                     # a linked worktree has a .git file
    (linked / "sub").mkdir()
    real = lambda p: os.path.realpath(p)
    assert load.worktree_of(str(main / "App" / "Sources")) == real(main)
    assert load.worktree_of(str(linked / "sub")) == real(linked)
    assert load.worktree_of(str(tmp_path / "none" / "x")) == real(tmp_path / "none" / "x")   # no checkout: the dir
    assert load.worktree_of("") == "" and load.worktree_of("relative/dir") == ""
    monkeypatch.setenv("HOME", str(main))
    assert load.worktree_of("~/App") == real(main)


def test_a_command_in_a_subdirectory_of_the_lease_worktree_is_not_held(tmp_path):
    wt = tmp_path / "tree-a"
    (wt / ".git").mkdir(parents=True)
    (wt / "ios").mkdir()
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    assert load.decide_leased("build", _at(0), {}, lease_file=lf, lock_file=kf, cwd=str(wt)).allowed
    assert load.decide_leased("sim", _at(30), {}, lease_file=lf, lock_file=kf, cwd=str(wt / "ios")).allowed
    assert not load.decide_leased("sim", _at(40), {}, lease_file=lf, lock_file=kf, cwd="").allowed          # unknown
    assert not load.decide_leased("sim", _at(40), {}, lease_file=lf, lock_file=kf, cwd=str(tmp_path / "tree-b")).allowed


def test_admit_with_cwd_takes_the_lease_for_that_worktree(tmp_path, capsys):
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        (d / ".git").mkdir(parents=True)
    assert load.cmd_load(args(admit="build", cwd=str(a)), run=quiet.run) == 0
    assert load.read_lease().cwd == os.path.realpath(a)
    assert load.cmd_load(args(admit="sim", cwd=str(a)), run=quiet.run) == 0      # its own build, then its tests
    assert load.cmd_load(args(admit="sim", cwd=str(b)), run=quiet.run) == 2      # another worktree waits


def test_lanes_and_settle_s_zero_take_no_lease(tmp_path):
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    assert load.decide_leased("lane", _at(0), {}, lease_file=lf, lock_file=kf).allowed
    assert load.decide_leased("sim", _at(0), {"settle_s": 0}, lease_file=lf, lock_file=kf).allowed
    assert not lf.exists()


def test_a_refused_decision_for_another_reason_takes_no_lease(tmp_path):
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    assert not load.decide_leased("build", _at(0, procs=procs(builds=2)), {}, lease_file=lf, lock_file=kf).allowed
    assert not lf.exists()


def test_the_lease_records_kind_epoch_and_cwd_and_a_bad_file_reads_as_none(tmp_path, monkeypatch):
    lf, kf = tmp_path / "lease.json", tmp_path / "lock"
    monkeypatch.chdir(tmp_path)
    load.decide_leased("sim", _at(5), {}, lease_file=lf, lock_file=kf)
    raw = json.loads(lf.read_text())
    assert raw == {"kind": "sim", "ts": load.snap_ts(_at(5)), "cwd": os.getcwd()}
    for junk in ("", "[]", "{", '{"kind": "lane", "ts": 1}', '{"kind": "sim", "ts": "x"}', '{"kind": "sim", "ts": true}'):
        lf.write_text(junk)
        assert load.read_lease(lf) is None
    assert load.read_lease(tmp_path / "missing.json") is None


def test_the_lock_serialises_two_deciders_and_fails_open_when_it_is_held_too_long(tmp_path):
    import fcntl
    kf = tmp_path / "lock"
    held = os.open(kf, os.O_RDWR | os.O_CREAT)
    fcntl.flock(held, fcntl.LOCK_EX)
    t0 = time.monotonic()
    with load.guard_lock(kf, timeout_s=0.2):                   # held by us (another open file description): waits, then goes on
        waited = time.monotonic() - t0
    assert 0.15 <= waited < 2
    fcntl.flock(held, fcntl.LOCK_UN)
    os.close(held)
    # two deciders (each opens its own lock descriptor, as two processes would) at the same moment: exactly one is admitted
    import threading
    lf = tmp_path / "lease.json"
    gate, got = threading.Event(), []

    def worker(kind):
        gate.wait(5)
        got.append(load.decide_leased(kind, _at(0), {}, lease_file=lf, lock_file=kf, cwd=f"/work/{kind}").allowed)

    ts = [threading.Thread(target=worker, args=(k,)) for k in ("sim", "build")]
    for t in ts:
        t.start()
    gate.set()
    for t in ts:
        t.join(10)
    assert sorted(got) == [False, True]


def test_an_unwritable_lease_directory_lets_the_work_through(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    d = load.decide_leased("sim", _at(0), {}, lease_file=blocker / "lease.json", lock_file=blocker / "lock")
    assert d.allowed


def test_wait_takes_the_lease_when_it_lets_a_sim_in_and_the_next_wait_has_to_wait(tmp_path, monkeypatch):
    clock, out, err = Clock(), Sink(), Sink()
    quiet = _at(0)
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    monkeypatch.chdir(tmp_path / "a")
    assert load.wait("sim", {}, 900, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: quiet, out=out, err=err) == 0
    assert load.read_lease().kind == "sim"
    monkeypatch.chdir(tmp_path / "b")                              # another worktree
    later = iter(_at(s) for s in range(7, 1000, 15))
    code = load.wait("build", {}, 900, poll_s=15, clock=clock.now, sleeper=clock.sleep, snap_fn=lambda: next(later), out=out, err=err)
    assert code == 0 and sum(clock.slept) >= 165                  # it waited out the 180 s, not just the first poll
    assert "let in 7 s ago" in err.text and load.read_lease().kind == "build"


def test_admit_through_the_command_takes_a_lease_and_refuses_the_next_heavy_start(capsys, tmp_path, monkeypatch):
    quiet = Machine(sysctl_text())
    quiet.add(1, "/bin/ls")
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    monkeypatch.chdir(tmp_path / "a")
    assert load.cmd_load(args(admit="sim"), run=quiet.run) == 0
    monkeypatch.chdir(tmp_path / "b")                              # another worktree
    assert load.cmd_load(args(admit="build"), run=quiet.run) == 2
    out = capsys.readouterr().out
    assert "a simulator was let in" in out and "waiting for it to settle" in out
    assert load.cmd_load(args(admit="lane"), run=quiet.run) == 0
    rows = load.read_decisions()
    assert [(r["kind"], r["decision"]) for r in rows] == [("sim", "admitted"), ("build", "refused"), ("lane", "admitted")]
    assert "settle" in rows[1]["reason"]


# --- simulators booted without the guard ------------------------------------------------------------

NOW = dt.datetime(2026, 10, 27, 19, 50, 0, tzinfo=dt.timezone.utc)


def _boots(*pairs, at=NOW) -> load.Snapshot:
    """A snapshot at `at` (default NOW) with simulators booted `age` seconds ago."""
    return snap(time=at.isoformat(timespec="seconds"),
                procs=load.Procs(sims=len(pairs), sim_udids=[u for u, _ in pairs], sim_boots=[[u, a] for u, a in pairs]))


def _row(minutes_before_now: float, kind="sim", decision="admitted", reason="", verdict="OK") -> dict:
    ts = NOW.timestamp() - minutes_before_now * 60
    return {"time": dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds"), "ts": ts, "kind": kind,
            "verdict": verdict, "decision": decision, "reason": reason, "cwd": "", "harness": ""}


def test_classify_reads_the_boot_time_of_each_simulator_from_its_etime():
    m = Machine()
    m.add(10, f"launchd_sim /x/Devices/{UDID_A}/data", etime="01:05")
    m.add(11, f"launchd_sim /somewhere/else", etime="00:30")
    assert snap_of(m).procs.sim_boots == [[UDID_A, 65], ["pid 11", 30]]


def test_a_simulator_with_an_admitted_sim_decision_before_its_boot_is_not_bypassed():
    s = _boots((UDID_A, 4 * 60))                                  # booted at 19:46
    assert load.find_bypassed(s, [_row(7)]) == []                  # admitted at 19:43: inside the 5 minutes before
    assert load.find_bypassed(s, [_row(4.1 + 0.05)]) == []         # a few seconds after the boot (etime rounding)


def test_a_simulator_with_no_admitted_decision_in_the_five_minutes_before_is_bypassed():
    s = _boots((UDID_A, 4 * 60))
    out = load.find_bypassed(s, [_row(30), _row(12)])            # admitted at 19:20 and 19:38: too early for a 19:46 boot
    assert [b["udid"] for b in out] == [UDID_A]
    assert out[0]["boot_ts"] == NOW.timestamp() - 240
    # refused, bypassed and build decisions never cover a boot
    assert [b["udid"] for b in load.find_bypassed(s, [_row(30), _row(5, decision="refused"), _row(5, kind="build"),
                                                      _row(5, decision="bypassed")])] == [UDID_A]


def test_one_admission_covers_one_boot():
    s = _boots((UDID_A, 4 * 60), (UDID_B, 3 * 60))                 # booted at 19:46 and 19:47
    assert [b["udid"] for b in load.find_bypassed(s, [_row(30), _row(5)])] == [UDID_B]   # one sim was let in, at 19:45
    assert load.find_bypassed(s, [_row(30), _row(5), _row(4.5)]) == []


def test_a_bypassed_row_does_not_hide_the_simulator_it_names():
    s = _boots((UDID_A, 4 * 60))
    rows = [_row(30), _row(3, decision="bypassed", reason=f"UDID {UDID_A} booted")]
    assert [b["udid"] for b in load.find_bypassed(s, rows)] == [UDID_A]
    assert [b["udid"] for b in load.find_bypassed(s, rows[1:])] == [UDID_A]   # an empty log but for the tick's own row


def test_a_simulator_older_than_the_log_cannot_be_judged_and_an_empty_log_judges_all():
    old = _boots((UDID_A, 3 * 3600))                                # booted before the log's oldest row
    assert load.find_bypassed(old, [_row(60)]) == []
    assert [b["udid"] for b in load.find_bypassed(old, [])] == [UDID_A]
    assert load.find_bypassed(_boots(), []) == []


def test_report_bypassed_logs_one_row_per_udid_per_boot(tmp_path):
    path = tmp_path / "decisions.tsv"
    load.log_decision("sim", "OK", True, "", path=path, now=NOW - dt.timedelta(minutes=40))     # the log reaches back
    s = _boots((UDID_A, 4 * 60), (UDID_B, 2 * 60))
    found, new = load.report_bypassed(s, "BUSY", path=path)
    assert [b["udid"] for b in found] == [UDID_A, UDID_B] and len(new) == 2
    rows = load.read_decisions(path=path)
    byp = [r for r in rows if r["decision"] == "bypassed"]
    assert len(byp) == 2 and all(r["kind"] == "sim" and r["verdict"] == "BUSY" for r in byp)
    assert UDID_A in byp[0]["reason"] and "booted 2026-" in byp[0]["reason"] and "without an admitted sim decision" in byp[0]["reason"]
    found, new = load.report_bypassed(s, "BUSY", path=path)                                    # the next tick
    assert len(found) == 2 and new == [] and len(load.read_decisions(path=path)) == 3
    # the same UDID booted again later is a new boot, and is logged again
    again = _boots((UDID_A, 30), at=NOW + dt.timedelta(minutes=10))
    _, new = load.report_bypassed(again, "OK", path=path)
    assert [b["udid"] for b in new] == [UDID_A]


def test_report_bypassed_without_log_writes_nothing_and_never_raises(tmp_path):
    path = tmp_path / "decisions.tsv"
    found, new = load.report_bypassed(_boots((UDID_A, 60)), log=False, path=path)
    assert len(found) == 1 and len(new) == 1 and not path.exists()
    bad = _boots((UDID_A, 60))
    bad.procs.sim_boots = [["x"]]                                  # a malformed entry
    assert load.report_bypassed(bad, path=path) == ([], [])


def test_decision_summary_counts_bypassed_rows_apart(tmp_path):
    path = tmp_path / "d.tsv"
    now = NOW.timestamp()
    for kind, allowed, dec in (("sim", True, None), ("build", False, None), ("sim", False, "bypassed")):
        load.log_decision(kind, "OK", allowed, "r", path=path, now=NOW - dt.timedelta(minutes=5), decision=dec)
    assert load.decision_summary(now=now, path=path) == "guard, last hour: 1 admitted, 1 refused (build 1), 1 bypassed"


def test_a_bypassed_row_made_under_critical_does_not_start_a_hold():
    s = snap(time=NOW.isoformat(timespec="seconds"))
    t = load.compute_trend([], s, {}, [_row(2, decision="bypassed", verdict="CRITICAL")])
    assert t.hold_left_s() is None
    t = load.compute_trend([], s, {}, [_row(2, decision="refused", verdict="CRITICAL")])
    assert t.hold_left_s() is not None


def test_replay_and_the_summary_survive_bypassed_rows_and_ignore_the_live_lease():
    load.log_decision("sim", "OK", False, "UDID X booted", decision="bypassed")
    load.write_lease(load.Lease("sim", dt.datetime.fromisoformat("2026-10-17T10:00:00+02:00").timestamp()))
    assert "1 bypassed" in load.decision_summary()
    rows = [rec_row("2026-10-17T10:00:00+02:00"), rec_row("2026-10-17T10:00:10+02:00")]
    (day,) = load.replay(rows, {}, ncpu=10)
    assert day["sim"]["OK"] == 2 and day["build"]["OK"] == 2           # a replay never reads a lease
    assert load.render_replay([day])


def test_the_text_report_and_json_name_the_bypassed_simulators(capsys):
    m = Machine(sysctl_text())
    m.add(10, f"launchd_sim /x/Devices/{UDID_A}/data", etime="03:00")
    load.log_decision("sim", "OK", True, "", now=dt.datetime.now().astimezone() - dt.timedelta(hours=1))    # the log reaches back
    assert load.cmd_load(args(), run=m.run) == 0
    out = capsys.readouterr().out
    assert f"sims: 1 simulator booted without the guard ({UDID_A})" in out
    assert load.cmd_load(args(json=True), run=m.run) == 0
    assert json.loads(capsys.readouterr().out)["bypassed"][0]["udid"] == UDID_A
    load.log_decision("sim", "OK", True, "", now=dt.datetime.now().astimezone() - dt.timedelta(minutes=3, seconds=30))   # 30 s before the boot
    assert load.cmd_load(args(), run=m.run) == 0
    assert "without the guard" not in capsys.readouterr().out


def test_guard_cwd_defaults_to_here_and_resolves(tmp_path, monkeypatch):
    # `teyla load --wait --kind build` in a worktree, then `teyla ux shots` (which passes the repo path) in the
    # same worktree are one job: both sides must record the same real path, or the settle refuses the second.
    monkeypatch.chdir(tmp_path)
    here = os.path.realpath(str(tmp_path))
    assert load._guard_cwd(None) == here
    assert load._guard_cwd(".") == here
    assert load._guard_cwd(str(tmp_path)) == here
    assert load._guard_cwd("") == ""          # the hook's unknown stays unknown, never "here"
    assert load._guard_cwd("~") == os.path.realpath(os.path.expanduser("~"))


def test_an_active_hold_is_the_verdict_line_and_exits_1(capsys, monkeypatch):
    # The machine reads OK, but a WORSENING sample 1 min ago holds new builds for 2 more minutes: the first line
    # used to say "load: OK" (exit 0) above "hold: WORSENING ... wait 2 more min".
    held = load.Trend(held_level="WORSENING", held_ago_s=60, hold_s=180, points=5, span_s=300)
    monkeypatch.setattr(load, "current_trend", lambda snap, conf: held)
    calm = Machine(sysctl_text())
    calm.add(1, "/bin/ls")
    assert load.cmd_load(args(), run=calm.run) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "load: HOLD — builds and simulators wait 2 min (after WORSENING 1 min ago)"
    assert any(ln.startswith("hold: WORSENING 1 min ago") for ln in out)
    # --json keeps the machine's own level (scripts that read it keep working), exit 0, and adds the hold.
    assert load.cmd_load(args(json=True), run=calm.run) == 0
    v = json.loads(capsys.readouterr().out)["verdict"]
    assert v["level"] == "OK" and v["hold"] == {"level": "WORSENING", "left_min": 2}
    # No hold: the line and the exit code are what they were.
    monkeypatch.setattr(load, "current_trend", lambda snap, conf: load.Trend())
    assert load.cmd_load(args(), run=calm.run) == 0
    assert capsys.readouterr().out.splitlines()[0] == "load: OK"


def test_a_verdict_that_is_already_bad_is_not_relabelled_by_the_hold():
    held = load.Trend(held_level="CRITICAL", held_ago_s=0, hold_s=180)
    bad = load.Verdict(load.CRITICAL, ["swap 11.7 GB"], 1)
    assert load.with_hold(bad, held) is bad
    busy = load.with_hold(load.Verdict(load.BUSY, ["load 5.0 per core"], 0), held)
    assert busy.level == "HOLD" and busy.reasons[1:] == ["load 5.0 per core"] and busy.exit_code == 1



# --- runnable threads by category -----------------------------------------------------------------

# `ps -axM`: a process's first thread line starts at column 0 (USER PID TT %CPU STAT ...), the others start with
# blank padding and read PID %CPU STAT ...
PS_M = """USER               PID   TT   %CPU STAT PRI     STIME     UTIME COMMAND
root                 1   ??    0.0 S    31T   0:00.45   0:00.00 /sbin/launchd
                     1         0.0 R    37T   0:00.15   0:00.03
me                 200   ??    5.0 R    31T   0:01.00   0:00.10 /Library/Developer/CoreSimulator/Volumes/x/iOS 27.0.simruntime/Contents/Resources/RuntimeRoot/bin/launchd_sim
                   200         0.0 R    31T   0:00.00   0:00.00
                   200         0.0 R    31T   0:00.00   0:00.00
                   200         0.0 S    31T   0:00.00   0:00.00
me                 300 s000    9.0 R    31T   0:01.00   0:00.10 /usr/bin/clang -c a.c
                   300         0.0 R+   31T   0:00.00   0:00.00
me                 400 s001    0.0 S    31T   0:01.00   0:00.10 /usr/bin/python3 x.py
                   400         0.0 U    31T   0:00.00   0:00.00
me                 500   ??    1.0 R    31T   0:01.00   0:00.10 /opt/homebrew/bin/node server.js
"""
PS_CMD = """    1 /sbin/launchd
  200 /Library/Developer/CoreSimulator/Volumes/x/iOS 27.0.simruntime/Contents/Resources/RuntimeRoot/bin/launchd_sim
  300 /usr/bin/clang -c a.c
  400 /usr/bin/python3 x.py
  500 /opt/homebrew/bin/node server.js
"""


def test_runnable_threads_counts_only_r_states_per_category():
    t = load.runnable_threads(PS_M, PS_CMD)
    assert t["total"] == 7
    assert t["counts"] == {"sim": 3, "compile": 2, "java": 0, "tests": 0, "node": 1, "python": 0, "other": 1}
    assert t["top3"] == "launchd_sim:3,clang:2,launchd:1"       # ties break by name


def test_runnable_threads_returns_none_without_usable_text():
    assert load.runnable_threads("", PS_CMD) is None
    assert load.runnable_threads(PS_M, "") is None
    assert load.runnable_threads("USER PID\n", PS_CMD) is None


@pytest.mark.parametrize("command,cat", [
    ("/x/CoreSimulator/Devices/ABC/launchd_sim", "sim"),
    ("/x/iOS 27.0.simruntime/bin/xcodebuild", "sim"),                 # sim wins over compile
    ("/Xcode/usr/bin/swift-frontend -c", "compile"),
    ("/usr/bin/ld -o a", "compile"),
    ("/usr/bin/xcodebuild -scheme X", "compile"),
    ("/Xcode/usr/bin/SWBBuildService", "compile"),
    ("/jdk/bin/java -jar gradle-launcher.jar", "java"),
    ("/x/swiftpm-testing-helper --test-bundle-path a.xctest", "tests"),
    ("/usr/bin/python3 -m pytest tests", "tests"),                    # tests wins over python
    ("/opt/homebrew/bin/node codex.js", "node"),
    ("/Users/me/.bun/bin/bun run dev", "node"),
    ("/usr/bin/python3 script.py", "python"),
    ("/usr/bin/ls", "other"),
    ("", "other"),
])
def test_thread_category_precedence(command, cat):
    assert load.thread_category(command) == cat


def _ps_runner(fail=False):
    def run(cmd, timeout=60):
        if fail:
            return 1, ""
        return (0, PS_M) if cmd == ["ps", "-axM"] else (0, PS_CMD)
    return run


def test_sample_threads_runs_two_ps_calls_and_never_raises():
    calls = []

    def run(cmd, timeout=60):
        calls.append(cmd)
        return _ps_runner()(cmd, timeout)

    assert load.sample_threads(run)["total"] == 7
    assert calls == [["ps", "-axM"], ["ps", "-axo", "pid=,command="]]
    assert load.sample_threads(_ps_runner(fail=True)) is None
    assert load.sample_threads(lambda cmd, timeout=60: (0, PS_M) if cmd == ["ps", "-axM"] else (1, "")) is None

    def boom(cmd, timeout=60):
        raise TimeoutError("ps")

    assert load.sample_threads(boom) is None


def _snap_at(minute=0):
    return load.Snapshot(time=f"2026-11-20T10:{minute:02d}:00+01:00", ram_bytes=24 * GIB, ncpu=10, load1=312.5)


def _with_level(level):
    import dataclasses
    return dataclasses.replace(load.assess(_snap_at(), {}), level=level)


@pytest.mark.parametrize("level,writes", [("OK", False), ("BUSY", False), ("WORSENING", True), ("CRITICAL", True)])
def test_record_threads_writes_only_on_bad_levels(tmp_path, level, writes):
    path = tmp_path / "load-threads.tsv"
    out = load.record_threads(_snap_at(), _with_level(level), _ps_runner(), path)
    assert (out == path) is writes and path.exists() is writes
    if writes:
        header, row = path.read_text().splitlines()
        assert header.startswith("#time\tlevel\tload1\trunnable_total\tsim\tcompile")
        cells = row.split("\t")
        assert cells[:6] == ["2026-11-20T10:00:00+01:00", level, "312.50", "7", "3", "2"]
        assert cells[-1] == "launchd_sim:3,clang:2,launchd:1"


def test_record_threads_skips_when_ps_fails_and_defaults_to_teyla_home(tmp_path):
    assert load.record_threads(_snap_at(), _with_level("CRITICAL"), _ps_runner(fail=True), tmp_path / "t.tsv") is None
    assert not (tmp_path / "t.tsv").exists()
    out = load.record_threads(_snap_at(), _with_level("CRITICAL"), _ps_runner())
    from teyla.corrections import teyla_home
    assert out == teyla_home() / "load-threads.tsv" and out.exists()


def test_cmd_load_record_runs_the_thread_sample_only_for_a_bad_sample():
    from teyla.corrections import teyla_home
    calm = Machine(sysctl_text())
    calm.add(1, "/bin/ls")
    assert load.cmd_load(args(quiet=True, record=True), run=calm.run) == 0
    assert not (teyla_home() / "load-threads.tsv").exists()
    assert [c for c in calm.calls if c[:2] == ["ps", "-axM"]] == []          # no extra ps on an OK sample
    assert load.cmd_load(args(quiet=True, record=True), run=crowded().run) == 0   # CRITICAL
    assert len(load.read_records(path=teyla_home() / "load.tsv")) == 2        # load.tsv keeps one row per record


THREAD_ROWS = """#time\tlevel\tload1\trunnable_total\tsim\tcompile\tjava\ttests\tnode\tpython\tother\ttop3
{t}\tCRITICAL\t300.00\t300\t200\t10\t50\t20\t10\t5\t5\tlaunchd_sim:150,java:40,clang:10
{t}\tCRITICAL\t400.00\t400\t100\t20\t150\t60\t30\t20\t20\tjava:120,launchd_sim:90,node:30
{t}\tCRITICAL\t350.00\t100\t60\t10\t10\t10\t5\t3\t2\tlaunchd_sim:50,java:10
{t}\tWORSENING\t90.00\t50\t5\t30\t5\t5\t3\t1\t1\tclang:20,swift-frontend:10
junk line
{old}\tCRITICAL\t999.00\t999\t999\t0\t0\t0\t0\t0\t0\told:999
"""


def test_threads_summary_per_level(capsys):
    from teyla.corrections import teyla_home
    now = dt.datetime.now().astimezone()
    teyla_home().mkdir(parents=True, exist_ok=True)
    (teyla_home() / "load-threads.tsv").write_text(THREAD_ROWS.format(
        t=now.isoformat(timespec="seconds"), old=(now - dt.timedelta(days=30)).isoformat(timespec="seconds")))
    assert load.cmd_load(args(threads=True)) == 0
    out = capsys.readouterr().out
    assert "(4 samples)" in out                                               # the 30-day-old row and the junk are out
    crit = out.split("CRITICAL:")[1].split("WORSENING:")[0]
    assert "3 samples, median runnable threads 300" in crit
    cats = [ln.split()[0] for ln in crit.splitlines() if "median share" in ln]
    assert cats[0] == "sim"                                                   # shares 67%, 25%, 60%: median 60%
    assert "java (3)" in crit and "launchd_sim (3)" in crit
    worse = out.split("WORSENING:")[1]
    assert "1 samples, median runnable threads 50" in worse
    assert [ln.split()[0] for ln in worse.splitlines() if "median share" in ln][0] == "compile"
    assert load.cmd_load(args(threads=True, days=60)) == 0
    assert "(5 samples)" in capsys.readouterr().out


def test_threads_summary_empty_or_missing_file(capsys):
    from teyla.corrections import teyla_home
    assert load.cmd_load(args(threads=True)) == 0
    one = capsys.readouterr().out.strip().splitlines()
    assert len(one) == 1 and "no runnable-thread rows recorded yet" in one[0]
    assert "teyla load --record" in one[0] and "CRITICAL" in one[0] and "WORSENING" in one[0]
    teyla_home().mkdir(parents=True, exist_ok=True)
    (teyla_home() / "load-threads.tsv").write_text("")
    assert load.cmd_load(args(threads=True)) == 0
    assert "no runnable-thread rows recorded yet" in capsys.readouterr().out


def test_register_wires_threads():
    p = argparse.ArgumentParser()
    load.register(p.add_subparsers())
    ns = p.parse_args(["load", "--threads", "--days", "3"])
    assert ns.threads is True and ns.days == 3
