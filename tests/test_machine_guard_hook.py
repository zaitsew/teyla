"""The machine guard's PreToolUse hook (`plugin/hooks/machine-guard.sh`), run for real through `sh`
with the hook JSON on stdin and a fake `teyla` first on PATH (it records its arguments and exits
with a chosen code). HOME and TEYLA_HOME point into tmp_path, so nothing reads the real ~/.teyla.

Heavy work is a build, a simulator boot or a headless agent lane; everything else must cost the
machine nothing: no `teyla`, and not even an `awk`."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT / "plugin" / "hooks" / "machine-guard.sh"
REFUSAL = "teyla guard: build refused — swap is 91% of RAM (threshold 75%)\nWait for a slot: teyla load --wait --kind build"

FAKE_TEYLA = """#!/bin/sh
echo "$@" >> "$FAKE_CALLS"
echo "${TEYLA_HARNESS:-}" >> "$FAKE_CALLS.harness"
case "$FAKE_MODE" in
  refuse) echo "teyla guard: $3 refused — swap is 91% of RAM (threshold 75%)"; echo "Wait for a slot: teyla load --wait --kind $3"; exit 2 ;;
  refuse-sim) if [ "$3" = sim ]; then echo "teyla guard: sim refused — two simulators are booted"; exit 2; fi; exit 0 ;;
  argparse) echo "usage: teyla load [-h]" >&2; exit 2 ;;
  crash) echo "Traceback (most recent call last):" >&2; exit 1 ;;
  segv) kill -SEGV $$ ;;
  *) exit 0 ;;
esac
"""


class Box:
    """A tmp HOME, a fake-bin directory with a recording `teyla`, and the plugin script's real path."""

    def __init__(self, tmp_path: pathlib.Path):
        self.home = tmp_path / "home"
        (self.home / ".teyla").mkdir(parents=True)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.calls = tmp_path / "calls"
        self.calls.write_text("")
        self.tmp = tmp_path
        self.install_teyla()

    def install_teyla(self) -> None:
        t = self.bin / "teyla"
        t.write_text(FAKE_TEYLA)
        t.chmod(0o755)

    def config(self, text: str) -> None:
        (self.home / ".teyla" / "config.toml").write_text(text)

    def spy(self, tool: str) -> pathlib.Path:
        """A `tool` on PATH that only leaves a mark (and prints nothing)."""
        mark = self.tmp / f"{tool}.mark"
        p = self.bin / tool
        p.write_text(f'#!/bin/sh\ntouch "{mark}"\n')
        p.chmod(0o755)
        return mark

    def run(self, command, mode: str = "refuse", args=(), script: pathlib.Path = HOOK, payload=None, **env):
        if payload is None:
            payload = json.dumps({"session_id": "s", "transcript_path": "/srv/app/.claude/projects/-srv-app-repos-app/s.jsonl",
                                  "cwd": str(self.tmp), "hook_event_name": "PreToolUse",
                                  "tool_name": "Bash", "tool_input": {"command": command, "description": "d"}})
        e = {k: v for k, v in os.environ.items() if k not in ("TEYLA_HOME", "TEYLA_GUARD", "CLAUDE_PLUGIN_ROOT", "PYTHONPATH")}
        e.update(HOME=str(self.home), TEYLA_HOME=str(self.home / ".teyla"), FAKE_CALLS=str(self.calls),
                 FAKE_MODE=mode, PATH=f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", **env)
        return subprocess.run(["sh", str(script), *args], input=payload, capture_output=True, text=True, timeout=20, env=e)

    def called(self) -> list[str]:
        """The `teyla` calls without their `--cwd DIR` (the dir has tests of its own)."""
        return [re.sub(r" --cwd.*$", "", l) for l in self.calls.read_text().splitlines() if l]

    def cwds(self) -> list[str]:
        """The `--cwd` each call passed ("" when the hook could not tell)."""
        return [l.split(" --cwd", 1)[1].strip() for l in self.calls.read_text().splitlines() if " --cwd" in l]


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


# --- the ordinary path costs nothing ------------------------------------------------------------

ORDINARY = [
    "ls -la", "git status", "git commit -m 'fix the xcodebuild flag'", 'git commit -m "bump gradle"',
    "grep -rn xcodebuild docs/", "cat gradle.properties", "echo swift build", "cargo --version", "cargo fmt",
    "cargo clippy", "swift package resolve", "swift --version", "python3 -m pytest -q", "npm test",
    "xcrun simctl list devices", "xcrun --sdk iphoneos --show-sdk-path", "claude --version", "claude plugin list",
    "codex --version", "codex login status", "grok --help", "teyla load --json", "teyla load --admit build",
    "rm -rf build/", "open -a Simulator", "sed -n 1,5p Package.swift", "ls ~/.codex/sessions",
]


@pytest.mark.parametrize("command", ORDINARY)
def test_an_ordinary_command_never_reaches_teyla(box, command):
    r = box.run(command)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == [], command


def test_an_ordinary_command_starts_no_awk_and_no_teyla(box):
    awk, py = box.spy("awk"), box.spy("python3")
    for command in ("ls", "git log --oneline", "cat Package.resolved"):
        assert box.run(command).returncode == 0
    assert not awk.exists() and not py.exists() and box.called() == []


def test_a_payload_that_never_mentions_a_command_is_allowed(box):
    for payload in ("", "{}", "not json", '{"tool_name": "Bash", "tool_input": {}}',
                    '{"tool_name": "Bash", "tool_input": {"command": 7}} xcodebuild'):
        r = box.run("", payload=payload)
        assert r.returncode == 0, payload
    assert box.called() == []


# --- what is heavy ------------------------------------------------------------------------------

HEAVY = [
    ("xcodebuild -scheme A test", "build"),
    ("cd /x && xcodebuild -scheme A test", "build"),
    ("cd /x; xcodebuild build | xcbeautify", "build"),
    ("(cd app && xcodebuild test)", "build"),
    ("FOO=1 BAR=2 xcodebuild test", "build"),
    ("env FOO=1 xcodebuild test", "build"),
    ("time xcodebuild test", "build"),
    ("xcrun xcodebuild test", "build"),
    ("/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild test", "build"),
    ("sudo -u nobody xcodebuild test", "build"),
    ("nohup xcodebuild test > log 2>&1 &", "build"),
    ("if true; then xcodebuild test; fi", "build"),
    ("echo x\nxcodebuild test", "build"),
    ("swift build", "build"),
    ("swift test --parallel", "build"),
    ("xcrun swift build -c release", "build"),
    ("./gradlew assembleDebug", "build"),
    ("gradlew :app:test", "build"),
    ("gradle build", "build"),
    ("cd android && ./gradlew --no-daemon -q testDebugUnitTest", "build"),
    ("cargo build --release", "build"),
    ("cargo test", "build"),
    ("cargo +nightly build", "build"),
    ("bazel build //app:all", "build"),
    ("bazel test //...", "build"),
    ("xcrun simctl boot ABC", "sim"),
    ("xcrun simctl create Test com.apple.CoreSimulator.SimDeviceType.iPhone-17", "sim"),
    ("xcrun simctl clone ABC Copy", "sim"),
    ("simctl boot ABC", "sim"),
    ("xcrun simctl --set /tmp/devs boot ABC", "sim --simset=/tmp/devs"),
    ("xcrun simctl bootstatus ABC -b", "sim"),
    ("xcrun simctl boot ABC && xcrun simctl launch ABC com.example.App", "sim"),
    ("codex exec 'review this diff'", "lane"),
    ("codex -m gpt-6.1-sol exec -", "lane"),
    ("~/ops/bin/codex-review --commit abc123", "lane"),
    ("codex-lane -m gpt-6-luna", "lane"),
    ("claude-review", "lane"),
    ("sh ~/ops/bin/codex-review", "lane"),
    ("claude -p 'summarise'", "lane"),
    ("claude --print --model sonnet hi", "lane"),
    ("cat prompt.md | claude -p", "lane"),
    ("grok -p 'research x'", "lane"),
    ("grok --prompt 'research x'", "lane"),
]


@pytest.mark.parametrize("command,kind", HEAVY)
def test_a_heavy_command_is_put_to_teyla_with_its_kind(box, command, kind):
    r = box.run(command, mode="allow")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == [f"load --admit {kind}"], command


READ_ONLY = [
    "xcodebuild -list", "xcodebuild -list -project A.xcodeproj", "xcodebuild -showsdks", "xcodebuild -version",
    "xcodebuild -showBuildSettings -scheme A", "xcodebuild -showdestinations -scheme A", "xcodebuild -help",
    "xcodebuild -scheme A -showBuildSettings | grep SDKROOT",
    "xcrun simctl list", "xcrun simctl list devices booted", "xcrun simctl io booted screenshot a.png",
    "xcrun simctl launch booted com.example.App", "xcrun simctl install booted A.app",
    "xcrun simctl spawn booted log stream", "xcrun simctl shutdown all", "xcrun simctl terminate booted com.example.App",
    "xcrun simctl erase ABC", "xcrun simctl delete ABC", "xcrun simctl bootstatus ABC",
    "./gradlew --stop", "./gradlew --version", "gradle -v", "./gradlew --status", "./gradlew",
    "cargo check", "cargo run", "bazel version", "bazel info",
]


@pytest.mark.parametrize("command", READ_ONLY)
def test_read_only_and_resource_freeing_commands_are_not_gated(box, command):
    r = box.run(command)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == [], command


def test_a_heavy_word_inside_a_quoted_string_or_an_argument_is_not_a_command(box):
    for command in ('echo "xcodebuild test"', "echo xcodebuild", 'git commit -m "xcodebuild test"', "man xcodebuild",
                    "grep 'simctl boot' notes.md", "which xcodebuild", "ls build/xcodebuild", "cat ./gradlew",
                    "git log --grep='cargo build'", "tail -f xcodebuild.log", "open codex-review.md"):
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command
    assert box.called() == []


# Text that is data, not commands. The 2026-10-30 refusals were a `git commit -F -` heredoc whose message
# said `simctl boot` (refused as sim), then one that said `xcodebuild` (refused as build).
TEXT_ONLY = [
    "git commit -q -F - <<'EOF'\nsims: shut down a crash-looping device\n\nIt ran `xcrun simctl boot` twice; don't boot again.\nxcrun simctl boot ABC\nsimctl create X Y\nEOF",
    "git commit -q -F - <<'EOF'\nbuild: the hook said:\nxcodebuild -scheme A test\ncd /x && xcodebuild test\nEOF",
    "git commit -F - <<EOF\nxcodebuild test\nEOF\n",
    "git commit -F- <<-'EOF'\n\txcodebuild test\n\tEOF",
    'git commit -m "$(cat <<\'EOF\'\nfix: the \\"guard\\" ran\nxcodebuild test\nxcrun simctl boot ABC\nEOF\n)"',
    'gh pr create --title t --body "- xcodebuild test\nxcrun simctl boot ABC\n"',
    "gh pr create --title t --body-file - <<'EOF'\n## What\nxcrun simctl boot ABC\nEOF",
    'gh pr create --body "$(cat <<\'EOF\'\n## Summary\nxcrun simctl boot ABC; xcodebuild test\nEOF\n)"',
    "cat > notes.md <<'EOF'\nclaude -p 'x'\ncodex exec y\nEOF\ncat notes.md",
    "cat <<'A' <<'B'\nxcodebuild test\nA\nswift build\nB",
    "git commit -F - <<'EOF'\nxcodebuild test\nEOF\ngit log --oneline",
]


@pytest.mark.parametrize("command", TEXT_ONLY)
def test_text_in_a_heredoc_or_a_quoted_message_is_not_a_command(box, command):
    r = box.run(command)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == [], command


def test_the_two_commit_messages_refused_on_2026_10_30_pass_even_when_refusals_are_on(box):
    for word in ("xcrun simctl boot ABC", "xcodebuild -scheme A test"):
        r = box.run(f"git commit -q -F - <<'EOF'\nsims: a note\n\n{word}\nEOF", mode="refuse")
        assert (r.returncode, r.stderr) == (0, ""), word
    assert box.called() == []


COMMAND_AFTER_TEXT = [
    ("cat <<EOF > f\nxcodebuild test\nEOF\nxcodebuild test", ["load --admit build"]),
    ("git commit -F - <<'EOF'\nmsg\nEOF\nxcrun simctl boot ABC", ["load --admit sim"]),
    ("xcrun simctl boot ABC && git commit -F - <<'EOF'\nxcodebuild test\nEOF", ["load --admit sim"]),
    ("cat <<EOF | claude -p\nxcodebuild test\nEOF", ["load --admit lane"]),
    ("cat <<< foo\nxcodebuild test", ["load --admit build"]),
    ("cat <<<true\nxcodebuild test\ntrue", ["load --admit build"]),
    # a body that a shell reads, or an unquoted body that substitutes, is script
    ("bash <<'EOF'\nxcodebuild test\nEOF", ["load --admit build"]),
    ("sh -s <<EOF\nxcrun simctl boot ABC\nEOF", ["load --admit sim"]),
    ("cat <<'EOF' | bash\nxcodebuild test\nEOF", ["load --admit build"]),
    ("cat <<EOF\n$(xcodebuild test)\nEOF", ["load --admit build"]),
    ("cat <<EOF\n`xcodebuild test`\nEOF", ["load --admit build"]),
    ('echo "a << b"\nxcodebuild test', ["load --admit build"]),
    ("cat <<EOF\nxcodebuild test", ["load --admit build"]),          # never terminated: nothing is dropped
    ("cat <<EOF\nxcodebuild test\nEOF2\nswift build", ["load --admit build"]),
    ('git commit -m "it\'s fine"\nxcodebuild test', ["load --admit build"]),
]


@pytest.mark.parametrize("command,calls", COMMAND_AFTER_TEXT)
def test_a_command_next_to_a_heredoc_still_counts(box, command, calls):
    r = box.run(command, mode="allow")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == calls, command


def test_every_kind_in_a_compound_command_is_checked(box):
    r = box.run("xcodebuild test && xcrun simctl boot ABC", mode="refuse-sim")
    assert r.returncode == 2 and "teyla guard: sim refused" in r.stderr
    assert box.called() == ["load --admit build", "load --admit sim"]


def test_a_repeated_kind_is_asked_once(box):
    box.run("xcodebuild test; cargo build; swift build", mode="allow")
    assert box.called() == ["load --admit build"]


# --- the refusal --------------------------------------------------------------------------------

def test_a_refusal_is_exit_2_with_the_whole_text_on_stderr_and_nothing_on_stdout(box):
    r = box.run("cd /x && xcodebuild -scheme A test")
    assert r.returncode == 2 and r.stdout == ""
    assert r.stderr == REFUSAL + "\n"


def test_grok_mode_also_prints_the_full_reason_as_a_deny_decision(box):
    r = box.run("xcodebuild test", args=("--grok",))
    assert r.returncode == 2 and r.stderr == REFUSAL + "\n"
    d = json.loads(r.stdout)
    assert d["decision"] == "deny" and d["reason"] == REFUSAL + "\n"


def test_grok_mode_names_itself_to_the_decision_log_and_the_others_do_not(box):
    harness = pathlib.Path(str(box.calls) + ".harness")
    box.run("xcodebuild test", mode="allow", args=("--grok",))
    assert harness.read_text().strip() == "grok"
    harness.unlink()
    box.run("xcodebuild test", mode="allow")
    assert harness.read_text().strip() == ""


def test_grok_mode_allowing_prints_nothing(box):
    r = box.run("xcodebuild test", mode="allow", args=("--grok",))
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


# --- it fails open ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["crash", "segv", "argparse"])
def test_a_broken_teyla_never_blocks(box, mode):
    # `argparse`: an older teyla without --admit exits 2 too, with a usage line and no refusal
    r = box.run("xcodebuild test", mode=mode)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), mode
    assert box.called() == ["load --admit build"]


def test_a_missing_teyla_never_blocks(box, tmp_path):
    (box.bin / "teyla").unlink()
    # a copy of the script away from the repo; the only answer is the CLI, and there is none
    lone = tmp_path / "plugin" / "hooks"
    lone.mkdir(parents=True)
    shutil.copy(HOOK, lone / "machine-guard.sh")
    r = box.run("xcodebuild test", script=lone / "machine-guard.sh")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_teyla_in_dot_local_bin_is_found_when_it_is_not_on_path(box):
    (box.home / ".local" / "bin").mkdir(parents=True)
    shutil.move(box.bin / "teyla", box.home / ".local" / "bin" / "teyla")
    r = box.run("xcodebuild test")
    assert r.returncode == 2 and r.stderr == REFUSAL + "\n"


# --- the ways out -------------------------------------------------------------------------------

def test_a_command_that_already_waits_for_a_slot_is_allowed(box):
    for command in ("teyla load --wait --kind build && xcodebuild -scheme A test",
                    "teyla load --wait --kind sim --timeout 600 && xcrun simctl boot ABC",
                    "cd /x && teyla load --wait --kind build; ./gradlew assembleDebug"):
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command
    assert box.called() == []


def test_teyla_load_without_wait_does_not_excuse_a_build(box):
    assert box.run("teyla load --json && xcodebuild test").returncode == 2


def test_teyla_guard_zero_switches_it_off(box):
    r = box.run("xcodebuild test", TEYLA_GUARD="0")
    assert (r.returncode, r.stderr) == (0, "") and box.called() == []
    assert box.run("xcodebuild test", TEYLA_GUARD="1").returncode == 2


@pytest.mark.parametrize("text", ["[guard]\nenabled = false\n", "[guard]\nenabled=false # off\n", '[guard]\nenabled = "false"\n',
                                  "[guard]\nenabled = 0\n", "[other]\nx = 1\n\n[guard]\nmax_sims = 2\nenabled = false\n",
                                  "[guard]\nenabled = true\nenabled = false\n", "[guard]\r\nenabled = false\r\n"])
def test_config_enabled_false_switches_it_off(box, text):
    box.config(text)
    r = box.run("xcodebuild test")
    assert (r.returncode, r.stderr) == (0, ""), text
    assert box.called() == []


@pytest.mark.parametrize("text", ["[guard]\nenabled = true\n", "[guard]\nmax_sims = 3\n", "[other]\nenabled = false\n",
                                  "# [guard]\n# enabled = false\n", "[hooks]\nenabled = false\n[guard]\nenabled = true\n",
                                  "[guard]\nenabled = false\nenabled = true\n"])
def test_config_that_does_not_say_off_leaves_the_guard_on(box, text):
    box.config(text)
    assert box.run("xcodebuild test").returncode == 2, text


# --- the shape of the JSON ----------------------------------------------------------------------

def test_escaped_quotes_newlines_and_unicode_in_the_command_are_read(box):
    raw = '{"tool_name":"Bash","tool_input":{"command":"bash -c \\"cd \\\\\\"/x y\\\\\\" && xcodebuild -scheme A test\\"","description":"d"}}'
    assert box.run("", payload=raw).returncode == 2
    raw = '{"tool_input":{"command":"echo done\\n\\txcrun simctl boot ABC\\n","description":"x"}}'
    assert box.run("", payload=raw).returncode == 2 and box.called()[-1] == "load --admit sim"
    raw = '{"tool_input":{"command":"echo caf\\u00e9 \\u0026\\u0026 cargo build"}}'
    assert box.run("", payload=raw).returncode == 2


def test_bash_c_with_either_kind_of_quote_is_a_heavy_command(box):
    for command in ("bash -c 'xcodebuild test'", 'sh -c "cargo build"', "zsh -lc 'cd x && swift test'", "bash -ec \"./gradlew build\""):
        assert box.run(command).returncode == 2, command


def test_a_description_that_mentions_a_tool_does_not_make_a_command_heavy(box):
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls", "description": "Check that xcodebuild and cargo build work"}})
    r = box.run("", payload=payload)
    assert (r.returncode, r.stderr) == (0, "") and box.called() == []


def test_a_pretty_printed_payload_and_codex_and_grok_field_names_work(box):
    pretty = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t",
                         "tool_input": {"command": "xcodebuild test"}}, indent=2)
    assert box.run("", payload=pretty).returncode == 2
    grok = json.dumps({"hookEventName": "pre_tool_use", "toolName": "run_terminal_command",
                       "toolInput": {"command": "xcrun simctl boot ABC"}})
    assert box.run("", payload=grok, args=("--grok",)).returncode == 2
    assert box.called()[-1] == "load --admit sim"


def test_a_very_long_command_is_still_read(box):
    command = "echo " + "x" * 12000 + " && xcodebuild test"
    assert box.run(command).returncode == 2


# --- it is wired --------------------------------------------------------------------------------

def test_the_plugin_registers_it_on_bash_next_to_the_kill_switch_hook():
    hooks = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    commands = [(g.get("matcher"), h["command"], h["timeout"]) for g in hooks for h in g["hooks"]]
    assert (None, 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/pre-tool-use.sh"', 10) in commands  # unchanged
    assert ("Bash", 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/machine-guard.sh"', 15) in commands
    assert (ROOT / "plugin" / "hooks" / "machine-guard.sh").stat().st_mode & 0o111


# --- review round 1 (Codex, PR #147): quotes, per-kind waits, option values, tabs ---------------------

def test_separators_inside_quotes_do_not_split_a_command(box):
    for command in ("git commit -m 'fix parser; xcodebuild test'", 'git commit -m "fix: a && xcodebuild test"',
                    "echo 'a | cargo build'", "grep 'simctl boot' notes.md", 'echo "xcodebuild"',
                    'git commit -m "wire xcodebuild; then swift build | tee"', "echo \"it's; xcodebuild test\"",
                    "git commit -m 'x\ny; ./gradlew build'", "echo 'a' \"b;c\" && ls"):
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command
    assert box.called() == []


def test_a_separator_after_a_closed_quote_still_splits(box):
    for command in ("echo 'a' && xcodebuild test", 'echo "a;b" && xcodebuild test', "echo 'x'; cargo build",
                    "echo \"a\\\" b\" | swift build", "git commit -m 'm' && ./gradlew assembleDebug"):
        assert box.run(command).returncode == 2, command


def test_the_script_of_a_shell_dash_c_is_classified_by_the_same_rules(box):
    heavy = ['bash -c "cd x && xcodebuild test"', "sh -c 'a; cargo build'", "bash -lc 'cd x && swift test'",
             "bash -c \"bash -c 'xcodebuild test'\"", 'sh -c "echo hi; xcrun simctl boot ABC"',
             "env FOO=1 bash -c 'xcodebuild test'", "bash -c xcodebuild test", "zsh -c \"cd \\\"/x y\\\" && xcodebuild test\""]
    for command in heavy:
        assert box.run(command).returncode == 2, command
    for command in ("bash -c \"echo 'xcodebuild'\"", "sh -c 'echo xcodebuild; ls'", "bash -c 'git commit -m \"xcodebuild\"'",
                    "bash -c \"grep 'simctl boot' f\"", "bash script.sh", "sh -c 'ls'"):
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command


def test_a_wait_covers_only_the_kind_it_names(box):
    cases = [
        ("teyla load --wait --kind build && xcrun simctl boot ABC", ["sim"]),
        ("teyla load --wait --kind sim && xcodebuild test", ["build"]),
        ("teyla load --wait --kind=sim && xcrun simctl boot ABC && cargo build", ["build"]),
        ("teyla load --wait && xcrun simctl boot ABC", ["sim"]),  # --kind defaults to build in the CLI
        ("teyla load --wait --kind lane && claude -p hi && xcodebuild test", ["build"]),
        ("xcodebuild test && teyla load --wait --kind build", ["build"]),  # a wait after the work covers nothing
        ("teyla load --wait --kind build && xcrun simctl boot ABC && codex exec x", ["sim", "lane"]),
    ]
    for command, kinds in cases:
        box.calls.write_text("")
        box.run(command, mode="allow")
        assert box.called() == [f"load --admit {k}" for k in kinds], command


def test_a_wait_for_the_default_kind_covers_a_build(box):
    for command in ("teyla load --wait && xcodebuild test", "teyla load --wait --kind build --timeout 60 && cargo test",
                    "bash -c 'teyla load --wait --kind sim && xcrun simctl boot ABC'"):
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command
    assert box.called() == []


def test_option_values_are_not_mistaken_for_the_subcommand(box):
    heavy = ["bazel --output_base /tmp/bazel build //app:all", "bazel --output_base=/x test //...", "bazelisk --host_jvm_args=-Xmx2g build //x",
             "cargo --config build.jobs=2 test", "cargo +nightly -Z unstable-options test", "cargo test -- --nocapture",
             "swift -Xswiftc -v build", "swift --package-path /tmp/p test", "cargo -q build --release"]
    for command in heavy:
        assert box.run(command).returncode == 2, command
    for command in ["bazel run //x -- build", "cargo run -- test", "bazel --output_base /tmp/build info", "cargo fmt -- --check",
                    "swift package --package-path /tmp/test resolve", "bazel query //x", "swift --version"]:
        r = box.run(command)
        assert (r.returncode, r.stderr) == (0, ""), command


def test_a_tab_between_words_does_not_get_past_the_screen(box):
    for command in ("cargo\tbuild", "swift\ttest", "xcodebuild\t-scheme\tA\ttest", "claude\t-p\thi", "grok\t-p x",
                    "codex\texec x", "xcrun\tsimctl\tboot\tABC", "./gradlew\tassembleDebug", "bazel\tbuild //x"):
        raw = json.dumps({"tool_input": {"command": command}})
        assert "\\t" in raw  # a JSON \t escape, not a space
        assert box.run("", payload=raw).returncode == 2, command


def test_the_screen_ignores_the_transcript_path_and_cwd_that_precede_the_command(box):
    awk = box.spy("awk")
    payload = json.dumps({"session_id": "s", "transcript_path": "/srv/app/.claude/projects/-srv-app-repos-swift-gradle-cargo/s.jsonl",
                          "cwd": "/srv/app/repos/codex-grok-bazel", "tool_name": "Bash", "tool_input": {"command": "ls -la"}})
    assert box.run("", payload=payload).returncode == 0
    assert not awk.exists()
    # ... while a command that names a tool (a .swift file counts) goes on to the exact classifier
    assert box.run("cat Sources/App.swift").returncode == 0 and awk.exists()


# --- where the work runs: the command's cd target, for the settle lease ---------------------------------

@pytest.mark.parametrize("command,want", [
    ("xcodebuild test", "{tmp}"),                                        # no cd: the session cwd
    ("cd /w/tree-b && xcodebuild test", "/w/tree-b"),
    ("cd ../tree-b && xcodebuild test", "{tmp}/../tree-b"),              # relative to the session cwd
    ("cd /w/a && cd sub && swift build", "/w/a/sub"),
    ("cd ~/w/a; xcrun simctl boot X", "~/w/a"),                          # teyla expands ~
    ("cd $WT && xcodebuild test", ""),                                   # unknown: no lease exemption
    ("cd - && xcodebuild test", ""),
    ('cd "/w/my tree" && xcodebuild test', "/w/my tree"),
    ("cd -- /w/tree-b && xcodebuild test", "/w/tree-b"),
    ("sh -c 'cd /w/tree-a' && xcodebuild test", "{tmp}"),             # a child shell's cd stays there
])
def test_the_hook_passes_the_dir_the_command_runs_in(box, command, want):
    box.run(command, mode="allow")
    assert box.cwds() == [want.format(tmp=box.tmp)], command


def test_without_a_cwd_key_the_hook_uses_its_own_directory(box):
    payload = json.dumps({"tool_input": {"command": "xcodebuild test"}})
    box.run("", mode="allow", payload=payload)
    # The hook passes the shell's logical `$PWD`; os.getcwd() is the physical path. They differ under a
    # symlink (macOS $TMPDIR is /var/..., really /private/var/..., where scripts/release.sh runs the check).
    assert [os.path.realpath(c) for c in box.cwds()] == [os.path.realpath(os.getcwd())]


def test_the_same_kind_in_two_worktrees_is_asked_for_each(box):
    box.run("cd /w/tree-a && xcodebuild test; cd /w/tree-b && xcodebuild test", mode="allow")
    assert box.called() == ["load --admit build", "load --admit build"]
    assert box.cwds() == ["/w/tree-a", "/w/tree-b"]


# --- heavy work behind a wrapper: eval, xargs, find -exec, ssh, an interpreter's -c ---------------

WRAPPED_HEAVY = [
    ("eval xcodebuild -scheme A test", "build"),
    ('eval "xcodebuild -scheme A test"', "build"),
    ("eval 'cd /x && xcodebuild test'", "build"),
    ('sh -c "eval xcodebuild test"', "build"),
    ("bash -c 'eval \"xcrun simctl boot A\"'", "sim"),
    ("eval 'codex exec do-it'", "lane"),
    ("ls *.xcodeproj | xargs xcodebuild -scheme A test", "build"),
    ("ls | xargs -n 1 xcodebuild test -project", "build"),
    ("ls | xargs -I{} xcodebuild -project {} test", "build"),
    ("ls | xargs -I % xcodebuild -project % test", "build"),
    ("printf 'A\\nB\\n' | xargs -P 2 -n1 xcrun simctl boot", "sim"),
    ("find . -name '*.xcodeproj' -exec xcodebuild -scheme A test {} \\;", "build"),
    ("find . -name '*.xcodeproj' -execdir xcodebuild test {} +", "build"),
    ("find . -name gradlew -exec {} assembleDebug \\;", None),     # `{}` as the program is unknowable: allowed
    ("find . -name x -exec sh -c 'xcodebuild test' \\;", "build"),
    ("find . -type d -exec ls {} \\; -exec xcodebuild test \\;", "build"),
    ("python3 -c \"import subprocess; subprocess.run(['xcodebuild', '-scheme', 'A', 'test'])\"", "build"),
    ("python3 -c 'import os; os.system(\"xcodebuild -scheme A test\")'", "build"),
    ("python3 -c \"import os; os.system('true; xcodebuild test')\"", "build"),
    ("python3 -c \"import subprocess; subprocess.run('ls && xcodebuild test', shell=True)\"", "build"),
    ('eval "echo ready;" "xcodebuild test"', "build"),
    ("eval 'echo ready;' 'xcrun simctl boot A'", "sim"),
    ("python3 -I -c \"import subprocess as s; s.check_call(['xcrun', 'simctl', 'boot', 'X'])\"", "sim"),
    ("python3 -c \"import subprocess; subprocess.run(['ls']); subprocess.run(['gradle', 'build'])\"", "build"),
    ("node -e \"require('child_process').execSync('xcodebuild test')\"", "build"),
    ("sh -c \"python3 -c \\\"import subprocess; subprocess.run(['swift', 'build'])\\\"\"", "build"),
]


@pytest.mark.parametrize("command,kind", WRAPPED_HEAVY)
def test_heavy_work_behind_a_wrapper_gets_the_same_decision_as_the_plain_form(box, command, kind):
    r = box.run(command, mode="allow")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == ([f"load --admit {kind}"] if kind else []), command


@pytest.mark.parametrize("command", [
    "eval xcodebuild test", "ls | xargs xcodebuild test", "find . -name '*.xcodeproj' -exec xcodebuild test {} \\;",
    "python3 -c \"import subprocess; subprocess.run(['xcodebuild', 'test'])\"",
])
def test_a_refusal_reaches_the_model_for_the_wrapped_forms_too(box, command):
    r = box.run(command)
    assert r.returncode == 2 and r.stderr.startswith("teyla guard: build refused"), command


def test_a_command_run_on_another_host_over_ssh_is_not_this_machines_load(box):
    for command in ("ssh build-host xcodebuild -scheme A test", "ssh -t user@build-host 'cd /x && xcodebuild test'",
                    "ssh build-host xcrun simctl boot X", "mosh build-host gradle build", "scp A.zip build-host:/x"):
        r = box.run(command)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == []


def test_work_on_this_machine_after_an_ssh_in_the_same_line_is_still_admitted(box):
    box.run("ssh build-host uptime && xcodebuild -scheme A test", mode="allow")
    assert box.called() == ["load --admit build"]


@pytest.mark.parametrize("command", [
    "git commit -m \"fix xcodebuild flag\"", "grep -rn xcodebuild .", "echo xcodebuild", "echo xcodebuild test",
    "eval echo xcodebuild", "eval 'git commit -m \"xcodebuild test\"'", "eval \"grep xcodebuild log\"",
    "grep -l xcodebuild * | xargs wc -l", "ls | xargs grep xcodebuild", "ls | xargs echo xcodebuild test",
    "find . -name xcodebuild", "find . -name '*.swift' -exec grep xcodebuild {} \\;", "find . -type f -exec wc -l {} +",
    "python3 -c \"print('xcodebuild test')\"", "python3 -c \"import subprocess; print('xcodebuild test')\"",
    "python3 -c \"import subprocess; subprocess.run(['echo', 'xcodebuild', 'test'])\"",
    "python3 -c \"import subprocess; subprocess.run(['git', 'commit', '-m', 'fix xcodebuild'])\"",
    "python3 -c \"import subprocess; subprocess.run(['xcodebuild', '-list'])\"",
    "node -e \"console.log('xcodebuild test')\"", "python3 -m xcodebuild_helper",
])
def test_a_heavy_word_that_is_only_text_is_not_classified_as_heavy(box, command):
    r = box.run(command)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), command
    assert box.called() == [], command


def test_a_brace_pair_or_a_parameter_in_a_word_is_not_a_group(box):
    box.run("ls | xargs -I{} xcodebuild -project {} test && echo ${HOME}", mode="allow")
    assert box.called() == ["load --admit build"]
    box.calls.write_text("")
    box.run("{ xcodebuild test; }", mode="allow")
    assert box.called() == ["load --admit build"]


def test_a_simctl_set_path_goes_to_the_admission(box):
    r = box.run("xcrun simctl --set /wt/build/sims create X com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro", mode="allow")
    assert r.returncode == 0
    assert box.called() == ["load --admit sim --simset=/wt/build/sims"]
    box.calls.write_text("")
    box.run("xcrun simctl create X Y", mode="allow")
    assert box.called() == ["load --admit sim"]
