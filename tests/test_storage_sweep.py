"""`teyla storage sweep` — each category on a tmp tree, in dry and apply mode.

Every category takes a `Ctx`, so the tests hand it fakes for what the machine would answer: the
process list, `du`, the tools on PATH and what they print (docker, uv, pgrep), the simulator
list, the free space and the clock. HOME is tmp_path, so nothing here touches the real one.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import time

import pytest

from teyla import storage, storage_sims, storage_sweep as sw

NOW = time.time()
H = 3600
DAY = 86400
GIB = 1024 ** 3


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(storage, "LOG_PATH", tmp_path / "storage.log")


def age(path, seconds: float):
    """Set mtime of `path` (and everything inside it) `seconds` before NOW."""
    t = NOW - seconds
    paths = [path]
    if os.path.isdir(path):
        for dirpath, dirnames, filenames in os.walk(path):
            paths += [os.path.join(dirpath, n) for n in dirnames + filenames]
    for p in reversed(paths):   # children first: touching a child moves its parent's mtime
        os.utime(p, (t, t), follow_symlinks=False)


def fake_du(path) -> int:
    p = pathlib.Path(path)
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


class Runner:
    """Records and answers every external command; `answers` maps a command prefix to (rc, output)."""

    def __init__(self, answers=None, tools=()):
        self.answers = answers or {}
        self.tools = set(tools)
        self.calls = []

    def run(self, cmd, timeout=600):
        self.calls.append(list(cmd))
        best = None
        for prefix, ans in self.answers.items():
            if list(cmd[:len(prefix)]) == list(prefix) and (best is None or len(prefix) > len(best)):
                best = prefix
        return self.answers[best] if best else (1, "")

    def have(self, name):
        return name in self.tools

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


def make_ctx(tmp_path, dry=False, free=100 * GIB, procs=(), runner=None, tmp_roots=None, **cfg) -> sw.Ctx:
    runner = runner or Runner()
    return sw.Ctx(cfg=sw.settings({"storage": cfg}), now=NOW, home=tmp_path / "home", dry=dry, free=free,
                  tmp_roots=tmp_roots if tmp_roots is not None else [tmp_path / "tmp"],
                  procs=None if procs is None else list(procs), run=runner.run, have=runner.have, du=fake_du)


def derived_dir(root: pathlib.Path, name="dd", seconds=2 * DAY, size=1024) -> pathlib.Path:
    """An Xcode DerivedData-shaped folder, with a notes file Xcode did not write."""
    d = root / name
    (d / "Build" / "Products").mkdir(parents=True)
    (d / "Build" / "Products" / "app.o").write_bytes(b"0" * size)
    (d / "Logs").mkdir()
    (d / "Logs" / "build.log").write_text("log")
    (d / "info.plist").write_text("<plist/>")
    (d / "notes.md").write_text("keep me")
    age(d, seconds)
    return d


# --- settings ---------------------------------------------------------------------------------

def test_settings_defaults_and_garbage():
    s = sw.settings({})
    assert (s["temp_hours"], s["release_days"], s["sim_days"], s["derived_days"], s["grok_days"], s["log_days"],
            s["docker_days"], s["log_max_mb"], s["urgent_free_gb"]) == (24, 3, 7, 14, 14, 14, 7, 50, 20)
    assert (s["critical_free_gb"], s["app_cache_days"]) == (10, 7)
    assert s["docker_repos"] == [] and s["sim_pattern"] == ""
    s = sw.settings({"storage": {"sweep_temp_hours": "6", "sweep_grok_days": "soon", "docker_superseded_repos": "a/, b/c"}})
    assert s["temp_hours"] == 6 and s["grok_days"] == 14 and s["docker_repos"] == ["a/", "b/c"]


# --- temp builds --------------------------------------------------------------------------------

def test_idle_temp_derived_data_goes_but_only_what_xcode_wrote(tmp_path):
    root = tmp_path / "tmp"
    d = derived_dir(root / "session-1")
    res = sw.temp_builds(make_ctx(tmp_path, dry=True))
    assert d.joinpath("Build").exists() and res.bytes > 0 and res.lines[0].startswith("would remove")
    res = sw.temp_builds(make_ctx(tmp_path))
    assert not (d / "Build").exists() and not (d / "Logs").exists() and not (d / "info.plist").exists()
    assert (d / "notes.md").read_text() == "keep me" and d.exists(), "the notes keep their folder"
    assert res.bytes >= 1024 and "removed" in res.lines[0]


def test_a_folder_that_held_only_xcode_output_is_removed_with_it(tmp_path):
    root = tmp_path / "tmp"
    d = derived_dir(root, name="only")
    (d / "notes.md").unlink()
    age(d, 2 * DAY)   # the unlink touched the folder
    sw.temp_builds(make_ctx(tmp_path))
    assert not d.exists()


def test_recent_or_in_use_or_checkout_temp_builds_stay(tmp_path):
    root = tmp_path / "tmp"
    recent = derived_dir(root, "recent", seconds=2 * H)
    used = derived_dir(root, "used")
    checkout = derived_dir(root / "clone", "dd")
    (root / "clone" / ".git").mkdir()
    nested = derived_dir(root, "nested")
    (nested / "Build" / "SourcePackages" / "checkouts" / "pkg" / ".git").mkdir(parents=True)
    age(nested, 2 * DAY)
    res = sw.temp_builds(make_ctx(tmp_path, procs=[f"xcodebuild -derivedDataPath {used}"]))
    assert res.items == 0
    for d in (recent, used, checkout, nested):
        assert (d / "Build").exists(), d.name


def test_unknown_process_list_removes_no_temp_build(tmp_path):
    d = derived_dir(tmp_path / "tmp")
    sw.temp_builds(make_ctx(tmp_path, procs=None))
    assert (d / "Build").exists()


def test_a_process_may_name_a_folder_with_or_without_the_private_prefix(tmp_path):
    ctx = make_ctx(tmp_path, procs=["xcodebuild -derivedDataPath /tmp/x/dd"])
    assert ctx.named("/private/tmp/x/dd") and ctx.named("/tmp/x/dd") and not ctx.named("/private/tmp/y/dd")
    assert make_ctx(tmp_path, procs=None).named("/anything"), "unknown process list: assume in use"


def test_under_the_urgent_threshold_two_hours_idle_is_enough(tmp_path):
    d = derived_dir(tmp_path / "tmp", seconds=3 * H)
    assert sw.temp_builds(make_ctx(tmp_path, free=50 * GIB)).items == 0 and (d / "Build").exists()
    res = sw.temp_builds(make_ctx(tmp_path, free=5 * GIB))
    assert res.items == 1 and not (d / "Build").exists() and "under 20 GB free" in res.lines[0]


def test_xcresult_bundles_go_only_when_they_hold_nothing_else(tmp_path):
    root = tmp_path / "tmp"
    good = root / "a.xcresult"
    (good / "Data").mkdir(parents=True)
    (good / "Info.plist").write_text("x")
    extra = root / "b.xcresult"
    (extra / "Data").mkdir(parents=True)
    (extra / "Info.plist").write_text("x")
    (extra / "mine.txt").write_text("not xcode's")
    for p in (good, extra):
        age(p, 2 * DAY)
    sw.temp_builds(make_ctx(tmp_path))
    assert not good.exists() and extra.exists()


def test_big_builds_get_their_own_line_and_small_ones_share_one(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "SMALL_BUILD", 2000)
    root = tmp_path / "tmp"
    big = derived_dir(root, "big", size=5000)
    s1, s2 = derived_dir(root, "s1", size=100), derived_dir(root, "s2", size=100)
    res = sw.temp_builds(make_ctx(tmp_path, dry=True))
    assert len(res.lines) == 2 and any("2 small temp build folders" in line for line in res.lines)
    assert any(str(big.name) in line for line in res.lines)
    sw.temp_builds(make_ctx(tmp_path))
    assert not any((d / "Build").exists() for d in (big, s1, s2))


def test_someone_elses_build_directory_is_not_touched(tmp_path):
    d = derived_dir(tmp_path / "tmp")
    ctx = make_ctx(tmp_path)
    ctx.uid = os.getuid() + 1
    assert sw.temp_builds(ctx).items == 0 and (d / "Build").exists()


# --- temp dirs --------------------------------------------------------------------------------------

def swift_tmp(root: pathlib.Path, name="tmp.AbCd1234Ef", seconds=2 * DAY, size=2048) -> pathlib.Path:
    """What `mktemp -d` and SwiftPM leave: TemporaryDirectory.* folders with build output."""
    d = root / name
    (d / "TemporaryDirectory.x1y2z3").mkdir(parents=True)
    (d / "TemporaryDirectory.x1y2z3" / "out.o").write_bytes(b"0" * size)
    age(d, seconds)
    return d


def verify_dir(root: pathlib.Path, name="app-verify-9f3a", seconds=2 * DAY, size=2048) -> pathlib.Path:
    """DerivedData-shaped, as `xcodebuild -derivedDataPath` leaves it, with a sibling log."""
    d = root / name
    for sub in ("Build", "CompilationCache.noindex", "Index.noindex"):
        (d / sub).mkdir(parents=True)
    (d / "Build" / "app.o").write_bytes(b"0" * size)
    root.joinpath(name + ".log").write_text("build log")
    age(d, seconds)
    age(root / (name + ".log"), seconds)
    return d


def lsof_tools(open_for=None):
    """A Runner whose lsof reports `open_for` (a path) as having an open file, nothing else."""
    class R(Runner):
        def run(self, cmd, timeout=600):
            self.calls.append(list(cmd))
            if cmd[:2] == ["lsof", "-t"]:
                return (0, "4242\n") if open_for and str(cmd[3]) == str(open_for) else (1, "")
            return 1, ""
    return R(tools={"lsof"})


def test_idle_tmp_and_verify_dirs_go_with_their_log_and_dry_lists_them(tmp_path):
    root = tmp_path / "tmp"
    a = swift_tmp(root)
    b = verify_dir(root)
    c = verify_dir(root, "tool-verify")
    other = root / "keep-me"
    other.mkdir()
    (other / "f").write_text("x")
    age(other, 2 * DAY)
    res = sw.temp_dirs(make_ctx(tmp_path, dry=True, runner=lsof_tools()))
    assert a.exists() and b.exists() and res.items == 3 and res.bytes > 0
    assert sum(line.startswith("would remove temp dir") or "small temp dirs" in line for line in res.lines) >= 1
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools()))
    assert not a.exists() and not b.exists() and not c.exists()
    assert not (root / "app-verify-9f3a.log").exists() and not (root / "tool-verify.log").exists()
    assert other.exists() and res.items == 3 and "removed" in res.lines[0]


def test_dry_run_on_the_full_sweep_counts_a_verify_dir_once(tmp_path):
    root = tmp_path / "tmp"
    d = verify_dir(root, size=4096)
    rep = sw.run(temp_only=True, ctx=make_ctx(tmp_path, dry=True, runner=lsof_tools()))
    assert d.exists()
    by = {c["name"]: c for c in rep["categories"]}
    assert by["temp dirs"]["items"] == 1 and by["temp builds"]["items"] == 0
    assert rep["total"] == by["temp dirs"]["bytes"]


def test_recent_tmp_dirs_stay(tmp_path):
    root = tmp_path / "tmp"
    fresh = swift_tmp(root, seconds=1 * H)
    old_but_slow = swift_tmp(root, "tmp.ZzZz9999Zz", seconds=3 * H)   # 3 h idle, 24 h needed at 50 GB free
    res = sw.temp_dirs(make_ctx(tmp_path, free=50 * GIB, runner=lsof_tools()))
    assert res.items == 0 and fresh.exists() and old_but_slow.exists()
    res = sw.temp_dirs(make_ctx(tmp_path, free=5 * GIB, runner=lsof_tools()))   # urgent: 2 h is enough
    assert res.items == 1 and fresh.exists() and not old_but_slow.exists()


def test_tmp_dirs_with_open_files_or_a_named_process_stay(tmp_path):
    root = tmp_path / "tmp"
    opened = swift_tmp(root, "tmp.OpenFile001")
    named = swift_tmp(root, "tmp.Named000001")
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools(open_for=opened),
                                procs=[f"swift-build --scratch-path {named}"]))
    assert res.items == 0 and opened.exists() and named.exists()
    # No lsof on PATH: unknown means in use.
    assert sw.temp_dirs(make_ctx(tmp_path, runner=Runner())).items == 0 and opened.exists()
    # Unknown process list: the same.
    assert sw.temp_dirs(make_ctx(tmp_path, procs=None, runner=lsof_tools())).items == 0 and named.exists()


def test_a_mount_point_is_skipped_and_not_counted(tmp_path):
    root = tmp_path / "tmp"
    dmg = swift_tmp(root, "tmp.MountedDmg1")
    holder = swift_tmp(root, "tmp.HoldsMount1")
    (holder / "TemporaryDirectory.x1y2z3" / "vol").mkdir()
    age(holder, 2 * DAY)
    plain = swift_tmp(root, "tmp.PlainOne001")

    def dev(path):
        p = str(path)
        return 99 if p == str(dmg) or p.endswith("/vol") else 1

    ctx = make_ctx(tmp_path, runner=lsof_tools())
    ctx.dev = dev
    res = sw.temp_dirs(ctx)
    assert dmg.exists() and holder.exists() and not plain.exists()
    assert res.items == 1, "the mounts are not counted"
    ctx = make_ctx(tmp_path, dry=True, runner=lsof_tools())
    ctx.dev = dev
    res = sw.temp_dirs(ctx)
    assert any("mount point" in line for line in res.lines) and res.items == 0


def test_a_mounted_volume_is_not_entered_by_the_temp_build_walk(tmp_path):
    root = tmp_path / "tmp"
    mounted = derived_dir(root / "com.docker.install", "DockerDesktop-4.1")
    ctx = make_ctx(tmp_path)
    ctx.dev = lambda path: 99 if "DockerDesktop" in str(path) else 1
    res = sw.temp_builds(ctx)
    assert res.items == 0 and res.bytes == 0 and (mounted / "Build").exists()


def test_an_idle_upload_scripts_mkdtemp_goes_and_a_lookalike_stays(tmp_path):
    root = tmp_path / "tmp"
    left = verify_dir(root, "testflight-8kmkm7_w")
    smoke = verify_dir(root, "testflight-smoke-58q98p6h")
    mine = verify_dir(root, "testflight-notes")
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools()))
    assert not left.exists() and not smoke.exists() and mine.exists() and res.items == 2


def test_tmp_dirs_with_key_files_or_a_checkout_stay(tmp_path):
    root = tmp_path / "tmp"
    keys = swift_tmp(root, "tmp.HasKeyFile01")
    (keys / "TemporaryDirectory.x1y2z3" / "signing.PEM").write_text("secret")
    age(keys, 2 * DAY)
    repo = swift_tmp(root, "tmp.HasGitRepo1")
    (repo / ".git").mkdir()
    age(repo, 2 * DAY)
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools()))
    assert res.items == 0 and keys.exists() and repo.exists()
    res = sw.temp_dirs(make_ctx(tmp_path, dry=True, runner=lsof_tools()))
    assert any("key files" in line for line in res.lines)


def test_xcode_shaped_build_dirs_without_products_are_found_in_a_tmp_tree(tmp_path):
    root = tmp_path / "tmp"
    d = root / "tmp.Shape0000001"
    for sub in ("Build", "CompilationCache.noindex", "Index.noindex"):
        (d / sub).mkdir(parents=True)
    (d / "Build" / "x.o").write_bytes(b"0" * 100)
    (d / "notes.md").write_text("mine")
    age(d, 2 * DAY)
    res = sw.temp_builds(make_ctx(tmp_path))
    assert res.items == 1 and not (d / "Build").exists() and (d / "notes.md").exists()


def test_temp_builds_leave_key_files_alone_and_an_open_log_is_kept(tmp_path):
    root = tmp_path / "tmp"
    d = root / "tmp.Signing00001"
    for sub in ("Build", "Index.noindex"):
        (d / sub).mkdir(parents=True)
    (d / "Build" / "signing.p12").write_text("secret")
    age(d, 2 * DAY)
    assert sw.temp_builds(make_ctx(tmp_path)).items == 0 and (d / "Build" / "signing.p12").exists()
    v = verify_dir(root, "svc-verify")
    log = root / "svc-verify.log"
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools(open_for=log)))
    assert not v.exists() and log.exists() and res.items == 1, "the log a process holds open stays"


def test_other_users_tmp_dirs_and_symlinks_stay(tmp_path):
    root = tmp_path / "tmp"
    real = swift_tmp(root / "elsewhere", "tmp.RealTarget01")
    (root / "tmp.LinkToIt0001").symlink_to(real)
    foreign = swift_tmp(root, "tmp.NotMine00001")
    ctx = make_ctx(tmp_path, runner=lsof_tools())
    ctx.uid = os.getuid() + 1
    assert sw.temp_dirs(ctx).items == 0 and foreign.exists()
    sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools()))
    assert real.exists() and not foreign.exists()


# --- SwiftPM clones and pytest runs in temp ------------------------------------------------------

def spm_packages(d: pathlib.Path, seconds=2 * DAY) -> pathlib.Path:
    """SwiftPM's SourcePackages next to a DerivedData Build: a clone that ships test certificates."""
    pkg = d / "SourcePackages" / "checkouts" / "swift-nio-ssl"
    (pkg / ".git").mkdir(parents=True)
    (pkg / "Tests").mkdir()
    (pkg / "Tests" / "server.pem").write_text("test certificate")
    (d / "SourcePackages" / "repositories" / "swift-nio-ssl-1a2b" / "objects").mkdir(parents=True)
    age(d, seconds)
    return pkg


class GitRunner(Runner):
    """`git status` answers (rc, out); `git ls-files` says the package tracks the file when `tracked`."""

    def __init__(self, out="", rc=0, tracked=True):
        super().__init__(tools={"lsof"})
        self.status, self.tracked = (rc, out), tracked

    def run(self, cmd, timeout=600):
        self.calls.append(list(cmd))
        if cmd[0] == "git" and "ls-files" in cmd:
            return (0, cmd[-1] + "\n") if self.tracked else (1, "error: pathspec did not match")
        if cmd[0] == "git" and "log" in cmd:
            return 0, "checkout: moving from main to v1\nclone: from /mirror\n"
        if cmd[0] == "git" and ("config" in cmd or "rev-parse" in cmd):
            return 0, "/" if "config" in cmd else "1a2b3c"
        if cmd[0] == "git":
            return self.status
        return 1, ""


def git_says(out="", rc=0, tracked=True):
    return GitRunner(out, rc, tracked)


def test_a_key_file_the_package_does_not_track_keeps_a_temp_build(tmp_path):
    """Untracked, ignored or inside a submodule: `git ls-files --error-unmatch` fails for each."""
    d = derived_dir(tmp_path / "tmp", "dd")
    spm_packages(d)
    runner = git_says(tracked=False)
    assert sw.temp_builds(make_ctx(tmp_path, runner=runner)).items == 0 and (d / "SourcePackages").exists()
    assert runner.ran("git", "-C", str(d / "SourcePackages" / "checkouts" / "swift-nio-ssl"), "ls-files")


def test_a_temp_build_with_clean_swift_packages_goes(tmp_path):
    d = derived_dir(tmp_path / "tmp" / "session-1" / "scratchpad", "dd")
    spm_packages(d)
    res = sw.temp_builds(make_ctx(tmp_path, runner=git_says()))
    assert res.items == 1 and not (d / "Build").exists() and not (d / "SourcePackages").exists()


def test_a_temp_build_whose_package_checkout_changed_or_git_cannot_tell_stays(tmp_path):
    d = derived_dir(tmp_path / "tmp", "dd")
    spm_packages(d)
    for runner in (git_says(" M Sources/x.swift"), git_says("!! signing.p12"), git_says(rc=128)):
        assert sw.temp_builds(make_ctx(tmp_path, runner=runner)).items == 0 and (d / "SourcePackages").exists()
    runner = git_says(" M Sources/x.swift")
    sw.temp_builds(make_ctx(tmp_path, runner=runner))
    status = [c for c in runner.ran("git") if "status" in c]
    assert status and all("--ignored=matching" in c for c in status), "an ignored file must show"
    (d / "SourcePackages" / "checkouts" / "not-a-clone").mkdir()
    age(d, 2 * DAY)
    assert sw.temp_builds(make_ctx(tmp_path, runner=git_says())).items == 0, "no .git: nothing vouches for it"


def test_a_key_file_outside_swiftpm_clones_still_keeps_a_temp_build(tmp_path):
    d = derived_dir(tmp_path / "tmp", "dd")
    spm_packages(d)
    (d / "SourcePackages" / "signing.p12").write_text("secret")
    age(d, 2 * DAY)
    assert sw.temp_builds(make_ctx(tmp_path, runner=git_says())).items == 0
    assert (d / "SourcePackages" / "signing.p12").exists()


def test_a_verify_dir_with_clean_swift_packages_goes_and_an_edited_one_stays(tmp_path):
    root = tmp_path / "tmp"
    clean = verify_dir(root, "app-verify")
    spm_packages(clean)
    edited = verify_dir(root, "tool-verify")
    spm_packages(edited)

    class R(GitRunner):
        def run(self, cmd, timeout=600):
            if cmd[0] == "git" and "status" in cmd and "tool-verify" in cmd[2]:
                self.calls.append(list(cmd))
                return 0, "?? local.swift"
            return super().run(cmd, timeout)

    res = sw.temp_dirs(make_ctx(tmp_path, dry=True, runner=R()))
    assert any("tool-verify" in line and "Swift package" in line for line in res.lines)
    res = sw.temp_dirs(make_ctx(tmp_path, runner=R()))
    assert not clean.exists() and edited.exists() and res.items == 1


def test_a_dry_sweep_does_not_restart_the_idle_clock_of_a_build_with_packages(tmp_path):
    """Real git: `git status` on a checkout whose files moved rewrites its index unless told not to."""
    d = verify_dir(tmp_path / "tmp", "app-verify")
    pkg = d / "SourcePackages" / "checkouts" / "pkg"
    pkg.parent.mkdir(parents=True)
    assert sw.run_command(["git", "clone", "-q", str(code_repo(tmp_path / "up", "pkg")), str(pkg)])[0] == 0
    age(d, 2 * DAY)
    before = {p: p.lstat().st_mtime for p in [d, *d.rglob("*")]}

    class R(Runner):
        def run(self, cmd, timeout=600):
            self.calls.append(list(cmd))
            return sw.run_command(cmd, timeout) if cmd[0] == "git" else (1, "")

    runner = R(tools={"lsof"})
    assert sw.temp_dirs(make_ctx(tmp_path, dry=True, runner=runner)).items == 1
    assert any("status" in c for c in runner.ran("git")), "the packages were not checked"
    assert {p: p.lstat().st_mtime for p in [d, *d.rglob("*")]} == before
    assert sw.temp_dirs(make_ctx(tmp_path, runner=runner)).items == 1 and not d.exists()


def pytest_run(base: pathlib.Path, n: int, seconds=2 * DAY) -> pathlib.Path:
    d = base / f"pytest-{n}"
    (d / "test_x0").mkdir(parents=True)
    (d / "test_x0" / "out.txt").write_bytes(b"0" * 300)
    age(d, seconds)
    return d


def test_old_pytest_runs_go_but_the_newest_three_and_current_stay(tmp_path):
    base = tmp_path / "tmp" / "pytest-of-someone"
    runs = {n: pytest_run(base, n) for n in (7, 44, 132, 364, 365, 366)}
    (base / "pytest-current").symlink_to(runs[7])
    (runs[44] / "test_x0" / ".git").mkdir()   # a test's throwaway repo does not keep a run
    age(runs[44], 2 * DAY)
    keyed = pytest_run(base, 50)
    (keyed / "test_x0" / "fake.p8").write_text("not a real key")
    age(keyed, 2 * DAY)
    res = sw.temp_dirs(make_ctx(tmp_path, runner=lsof_tools()))
    assert not runs[44].exists() and not runs[132].exists() and res.items == 2
    assert all(runs[n].exists() for n in (7, 364, 365, 366)) and keyed.exists()


def test_a_recent_pytest_run_stays(tmp_path):
    base = tmp_path / "tmp" / "pytest-of-someone"
    old = pytest_run(base, 1, seconds=2 * H)
    for n in (2, 3, 4):
        pytest_run(base, n)
    assert sw.temp_dirs(make_ctx(tmp_path, free=50 * GIB, runner=lsof_tools())).items == 0 and old.exists()


# --- release leftovers --------------------------------------------------------------------------

def test_export_leftovers_go_when_they_hold_only_what_xcodebuild_writes(tmp_path):
    root = tmp_path / "tmp"
    good = root / "XcodeDistPipeline.~~~abc123"
    for sub in ("Packages", "Root", "Symbols", "entitlements~~~Z9y8x7"):
        (good / sub).mkdir(parents=True)
    (good / "Root" / "app").write_bytes(b"0" * 500)
    foreign = root / "XcodeDistPipeline.~~~def456"
    (foreign / "Root").mkdir(parents=True)
    (foreign / "mine.txt").write_text("x")
    other = root / "XcodeDistPipeline.keep"
    other.mkdir()
    for p in (good, foreign, other):
        age(p, 5 * DAY)
    res = sw.release_leftovers(make_ctx(tmp_path, dry=True))
    assert good.exists() and res.bytes == 500 and "1 export leftovers" in res.lines[0]
    sw.release_leftovers(make_ctx(tmp_path))
    assert not good.exists() and foreign.exists() and other.exists()


def test_fresh_export_leftover_stays(tmp_path):
    d = tmp_path / "tmp" / "XcodeDistPipeline.~~~abc123"
    (d / "Root").mkdir(parents=True)
    age(d, 1 * H)
    assert sw.release_leftovers(make_ctx(tmp_path)).items == 0 and d.exists()


# --- simulators ----------------------------------------------------------------------------------

def test_sweep_simulators_use_the_prune_pattern_and_their_own_age(tmp_path, monkeypatch):
    udid = "0000000A-0000-4000-8000-000000000000"
    dev = tmp_path / "home" / "Library" / "Developer" / "CoreSimulator" / "Devices" / udid
    (dev / "data" / "Library" / "Preferences").mkdir(parents=True)
    (dev / "device.plist").write_text("x")
    (dev / "data" / "blob").write_bytes(b"0" * 700)
    age(dev, 10 * DAY)
    calls = []

    def simctl(*args, timeout=60):
        calls.append(args)
        if args[0] == "list":
            return 0, json.dumps({"devices": {"r": [{"udid": udid, "name": "Task one", "state": "Shutdown"}]}})
        return 0, ""

    monkeypatch.setattr(storage_sims, "simctl", simctl)
    assert sw.simulators(make_ctx(tmp_path)).skipped, "empty pattern: nothing is deleted"
    res = sw.simulators(make_ctx(tmp_path, dry=True, sim_prune_pattern="Task "))
    assert res.bytes >= 700 and "would delete simulator Task one" in res.lines[0]
    assert not [c for c in calls if c[0] == "delete"]
    res = sw.simulators(make_ctx(tmp_path, sim_prune_pattern="Task ", sweep_sim_days=30))
    assert res.items == 0, "10 days old is under sweep_sim_days = 30"
    res = sw.simulators(make_ctx(tmp_path, sim_prune_pattern="Task "))
    assert res.items == 1 and ("delete", udid) in [tuple(c[:2]) for c in calls]


# --- DerivedData ---------------------------------------------------------------------------------

def test_old_derived_data_goes_and_shared_caches_stay(tmp_path):
    root = tmp_path / "home" / "Library" / "Developer" / "Xcode" / "DerivedData"
    old = derived_dir(root, "Old-abc", seconds=20 * DAY)
    new = derived_dir(root, "New-abc", seconds=2 * DAY)
    used = derived_dir(root, "Used-abc", seconds=20 * DAY)
    shared = root / "ModuleCache.noindex"
    shared.mkdir()
    (shared / "m").write_text("x")
    age(shared, 90 * DAY)
    link = root / "Link-abc"
    link.symlink_to(old)
    ctx = make_ctx(tmp_path, dry=True, procs=[f"xcodebuild -derivedDataPath {used}"])
    res = sw.derived_data(ctx)
    assert old.exists() and res.items == 1 and "Old-abc" in res.lines[0]
    sw.derived_data(make_ctx(tmp_path, procs=[f"xcodebuild -derivedDataPath {used}"]))
    assert not old.exists()
    assert new.exists() and used.exists() and shared.exists()


def test_derived_data_written_inside_recently_or_with_an_edited_package_stays(tmp_path):
    root = tmp_path / "home" / "Library" / "Developer" / "Xcode" / "DerivedData"
    recent = derived_dir(root, "Recent-abc", seconds=20 * DAY)
    log = recent / "Logs" / "build.log"
    os.utime(log, (NOW - DAY, NOW - DAY))       # info.plist is old, a file inside is not
    edited = derived_dir(root, "Edited-abc", seconds=20 * DAY)
    pkg = edited / "SourcePackages" / "checkouts" / "lib"
    (pkg / ".git").mkdir(parents=True)
    age(edited, 20 * DAY)
    clean = derived_dir(root, "Clean-abc", seconds=20 * DAY)
    (clean / "SourcePackages" / "checkouts" / "lib" / ".git").mkdir(parents=True)
    age(clean, 20 * DAY)
    r = Runner({("git", "-C", str(pkg)): (0, " M Sources/lib.swift\n"), ("git", "-C"): (0, "")})
    res = sw.derived_data(make_ctx(tmp_path, runner=r))
    assert all("--untracked-files=all" in c for c in r.ran("git")), "untracked files count whatever the config says"
    assert recent.exists() and edited.exists() and not clean.exists()
    assert any("uncommitted changes" in x for x in res.lines)


# --- codex runtimes --------------------------------------------------------------------------------

def code_repo(tmp_path, name="app") -> pathlib.Path:
    """A real repo under code_root that ignores build/, .build/ and DerivedData/."""
    repo = tmp_path / "code" / name
    repo.mkdir(parents=True)
    (repo / ".gitignore").write_text("build/\n.build/\nDerivedData/\n")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "x")
    return repo


def git(repo, *args):
    rc, out = sw.run_command(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                              "-c", "commit.gpgsign=false", *args])
    assert rc == 0, out


def spm_build(repo: pathlib.Path, seconds=3 * DAY) -> pathlib.Path:
    d = repo / ".build"
    (d / "debug").mkdir(parents=True)
    (d / "debug" / "tool").write_bytes(b"0" * 1024)
    (d / "workspace-state.json").write_text('{"object": {"artifacts": [], "dependencies": []}, "version": 7}')
    age(d, seconds)
    return d


def builds_ctx(tmp_path, free=15 * GIB, runner=None, **kw) -> sw.Ctx:
    ctx = make_ctx(tmp_path, free=free, runner=runner or git_says(), **kw)
    ctx.raw_cfg = {"code_root": str(tmp_path / "code"), "ops_root": str(tmp_path / "ops")}
    return ctx


def test_old_build_output_in_an_active_repo_and_its_worktree_goes_when_the_disk_is_low(tmp_path):
    repo = code_repo(tmp_path)
    tree = tmp_path / "trees" / "fix"
    git(repo, "worktree", "add", "-q", "-b", "fix", str(tree))
    dd = derived_dir(repo / "build", "DerivedData-release", seconds=3 * DAY)
    spm, in_tree = spm_build(repo), spm_build(tree)
    assert sw.repo_builds(builds_ctx(tmp_path, free=100 * GIB)).items == 0, "room on the disk: nothing goes"
    assert sw.repo_builds(builds_ctx(tmp_path, dry=True)).items == 3 and spm.exists()
    res = sw.repo_builds(builds_ctx(tmp_path))
    assert res.items == 3 and res.bytes >= 3 * 1024
    assert not spm.exists() and not in_tree.exists() and not (dd / "Build").exists()
    assert (dd / "notes.md").exists(), "only what Xcode wrote goes"


def test_repo_build_output_that_is_recent_used_or_not_only_output_stays(tmp_path, monkeypatch):
    repo = code_repo(tmp_path)
    d = spm_build(repo, seconds=DAY)
    assert sw.repo_builds(builds_ctx(tmp_path)).items == 0, "changed a day ago"
    age(d, 3 * DAY)
    assert sw.repo_builds(builds_ctx(tmp_path, procs=[f"{d}/debug/tool --serve"])).items == 0, "running"
    assert sw.repo_builds(builds_ctx(tmp_path, procs=None)).items == 0, "ps failed"
    assert sw.repo_builds(builds_ctx(tmp_path, runner=Runner(tools=()))).items == 0, "no lsof: assume open"

    def kept(why):
        res = sw.repo_builds(builds_ctx(tmp_path, dry=True))
        assert res.items == 0 and any(why in line for line in res.lines), res.lines
        assert sw.repo_builds(builds_ctx(tmp_path)).items == 0 and (d / "debug" / "tool").exists()

    with monkeypatch.context() as m:
        m.setattr(storage, "launch_references", lambda: f"<string>{repo}/scripts/nightly.sh</string>")
        kept("LaunchAgent")
    link = tmp_path / "home" / ".local" / "bin" / "tool"
    link.parent.mkdir(parents=True)
    link.symlink_to(d / "debug" / "tool")
    kept("bin folder")
    link.unlink()
    for name, why in (("App.ipa", "archive or installer"), ("signing.p12", "key files")):
        (d / name).write_text("x")
        age(d, 3 * DAY)
        kept(why)
        (d / name).unlink()
    (d / "vendor" / ".git").mkdir(parents=True)
    age(d, 3 * DAY)
    kept("git checkout")
    (d / "vendor" / ".git").rmdir()
    git(repo, "add", "-f", ".build/workspace-state.json")
    age(d, 3 * DAY)
    kept("git ")
    git(repo, "rm", "-q", "--cached", ".build/workspace-state.json")
    assert sw.repo_builds(builds_ctx(tmp_path)).items == 1, "the same folder goes once nothing holds it"


def test_a_repo_build_git_does_not_ignore_or_that_is_no_build_stays(tmp_path):
    repo = code_repo(tmp_path)
    (repo / ".gitignore").write_text("")
    d = spm_build(repo)
    res = sw.repo_builds(builds_ctx(tmp_path, dry=True))
    assert res.items == 0 and any("does not ignore" in line for line in res.lines)
    (repo / ".gitignore").write_text(".build/\nbuild/\n")
    (d / "workspace-state.json").unlink()
    (repo / "build").mkdir()
    (repo / "build" / "site.html").write_text("x")
    age(d, 3 * DAY)
    age(repo / "build", 3 * DAY)
    assert sw.repo_builds(builds_ctx(tmp_path)).items == 0 and d.exists() and (repo / "build" / "site.html").exists()


def test_a_dot_build_folder_swiftpm_did_not_write_stays(tmp_path):
    repo = code_repo(tmp_path)
    d = spm_build(repo)
    for text in (None, "[]", '{"version": 1}', '{"version": 1, "object": {"rows": []}}', "not json"):
        (d / "workspace-state.json").unlink(missing_ok=True)
        (d / "debug.yaml").write_text("mine")
        if text:
            (d / "workspace-state.json").write_text(text)
        age(d, 3 * DAY)
        assert sw.repo_builds(builds_ctx(tmp_path)).items == 0 and (d / "debug.yaml").exists()


def test_debug_symbols_stay_and_the_rest_of_the_build_goes_once(tmp_path):
    repo = code_repo(tmp_path)
    dd = derived_dir(repo / "build", "DerivedData-release", seconds=3 * DAY)
    sym = dd / "Build" / "Products" / "Release" / "App.app.dSYM" / "Contents"
    sym.mkdir(parents=True)
    (sym / "Info.plist").write_text("symbols")
    age(dd, 3 * DAY)
    assert sw.repo_builds(builds_ctx(tmp_path)).items == 1
    assert (sym / "Info.plist").read_text() == "symbols"
    assert not (dd / "Build" / "Products" / "app.o").exists() and not (dd / "Logs").exists()
    age(dd, 3 * DAY)
    assert sw.repo_builds(builds_ctx(tmp_path, dry=True)).items == 0, "nothing but symbols is left"


def test_a_volume_mounted_on_a_build_component_or_in_a_report_is_not_emptied(tmp_path):
    repo = code_repo(tmp_path)
    dd = derived_dir(repo / "build", "DerivedData", seconds=3 * DAY)
    shots = tmp_path / "home" / ".maestro" / "tests" / "2026-01-01_101112" / "screenshots"
    shots.mkdir(parents=True)
    (shots / "a.png").write_text("x")
    age(shots.parent, 30 * DAY)
    mounted = {str(dd / "Build"), str(shots)}
    ctx = builds_ctx(tmp_path)
    ctx.dev = lambda p: 2 if any(str(p) == m or str(p).startswith(m + os.sep) for m in mounted) else 1
    assert sw.repo_builds(ctx).items == 0 and (dd / "Build" / "Products" / "app.o").exists()
    assert sw.test_reports(ctx).items == 0 and (shots / "a.png").exists()


def test_a_build_a_job_names_relative_to_the_repo_or_that_starts_while_measured_stays(tmp_path, monkeypatch):
    repo = code_repo(tmp_path)
    dd = derived_dir(repo / "build", "DerivedData", seconds=3 * DAY)
    with monkeypatch.context() as m:
        m.setattr(storage, "launch_references",
                  lambda: f"<string>{repo}</string><string>build/DerivedData/Build/Products/helper</string>")
        assert sw.repo_builds(builds_ctx(tmp_path)).items == 0
    ctx = builds_ctx(tmp_path)

    def du(path):
        os.utime(dd / "Build" / "Products" / "app.o", (NOW, NOW))
        return 1
    ctx.du = du
    assert sw.repo_builds(ctx).items == 0 and (dd / "Build" / "Products" / "app.o").exists()


def test_a_package_clone_with_a_stash_or_its_own_commit_keeps_the_build(tmp_path):
    """Real git: `git status` is clean in both cases."""
    repo = code_repo(tmp_path)
    origin = code_repo(tmp_path / "up", "pkg")
    d = spm_build(repo)
    pkg = d / "checkouts" / "pkg"
    pkg.parent.mkdir()
    assert sw.run_command(["git", "clone", "-q", str(origin), str(pkg)])[0] == 0

    class R(Runner):
        def run(self, cmd, timeout=600):
            return sw.run_command(cmd, timeout) if cmd[0] == "git" else (1, "")

    def items(**kw):
        age(d, 3 * DAY)
        return sw.repo_builds(builds_ctx(tmp_path, runner=R(tools={"lsof"}), **kw)).items

    assert items(dry=True) == 1
    (pkg / ".gitignore").write_text("patched")
    git(pkg, "stash", "-q")
    assert items() == 0
    git(pkg, "stash", "pop", "-q")
    git(pkg, "commit", "-q", "-am", "local fix")
    assert items() == 0 and pkg.exists()
    git(pkg, "tag", "mine")
    assert items() == 0 and pkg.exists(), "a local tag does not make the commit public"
    git(pkg, "reset", "-q", "--hard", "HEAD~1")
    git(pkg, "reflog", "delete", "HEAD@{1}")
    assert items() == 0 and pkg.exists(), "the mirror does not hold what the tag names"
    git(pkg, "reflog", "expire", "--expire=now", "--all")
    assert items() == 0 and pkg.exists(), "no history left: nothing says where the commit came from"


def test_a_volume_mounted_while_sizes_are_measured_is_not_emptied(tmp_path):
    repo = code_repo(tmp_path)
    dd = derived_dir(repo / "build", "DerivedData", seconds=3 * DAY)
    shots = tmp_path / "home" / ".maestro" / "tests" / "2026-01-01_101112" / "screenshots"
    shots.mkdir(parents=True)
    (shots / "a.png").write_text("x")
    age(shots.parent, 30 * DAY)
    for run, inside in ((sw.repo_builds, dd / "Build"), (sw.test_reports, shots)):
        ctx, mounted = builds_ctx(tmp_path), []
        ctx.du = lambda path: mounted.append(str(inside)) or 1
        ctx.dev = lambda p: 2 if any(str(p) == m or str(p).startswith(m + os.sep) for m in mounted) else 1
        assert run(ctx).items == 0 and mounted and any(inside.iterdir())


def test_swiftpm_clones_in_a_repo_build_go_clean_and_stay_edited(tmp_path):
    repo = code_repo(tmp_path)
    d = spm_build(repo)
    pkg = d / "checkouts" / "swift-nio-ssl"
    (pkg / ".git").mkdir(parents=True)
    (pkg / "server.pem").write_text("test certificate")
    age(d, 3 * DAY)
    assert sw.repo_builds(builds_ctx(tmp_path, runner=git_says(" M a.swift"))).items == 0 and d.exists()
    assert sw.repo_builds(builds_ctx(tmp_path, runner=git_says())).items == 1 and not d.exists()


def test_headless_chrome_profiles_go_after_a_day_as_one_line(tmp_path):
    root = tmp_path / "home" / "Library" / "Caches" / "Google" / "Chrome-headless"
    for name, seconds in (("scoped_dirA1", 2 * DAY), ("scoped_dirB2", 2 * DAY), ("scoped_dirC3", H), ("Default", 9 * DAY)):
        (root / name).mkdir(parents=True)
        (root / name / "Cookies").write_bytes(b"0" * 10)
        age(root / name, seconds)
    assert sw.headless_profiles(make_ctx(tmp_path, procs=[f"chrome --user-data-dir={root}/scoped_dirA1"])).items == 1
    res = sw.headless_profiles(make_ctx(tmp_path))
    assert res.items == 1 and len(res.lines) == 1
    assert sorted(x.name for x in root.iterdir()) == ["Default", "scoped_dirC3"]


def test_old_maestro_reports_go_sooner_when_the_disk_is_low(tmp_path):
    root = tmp_path / "home" / ".maestro" / "tests"
    for name, seconds in (("2026-01-01_101112", 20 * DAY), ("2026-01-10_101112", 5 * DAY), ("mine", 90 * DAY)):
        (root / name).mkdir(parents=True)
        (root / name / "maestro.log").write_text("x")
        age(root / name, seconds)
    assert sw.test_reports(make_ctx(tmp_path)).items == 1
    assert sw.test_reports(make_ctx(tmp_path, free=15 * GIB)).items == 1
    assert [x.name for x in root.iterdir()] == ["mine"]


def test_codex_runtime_install_leftovers(tmp_path):
    root = tmp_path / "home" / ".cache" / "codex-runtimes"
    old, new, named, other = (root / n for n in ("codex-runtime-install-a", "codex-runtime-install-b",
                                                  "codex-runtime-install-c", "codex-runtime-1"))
    for d in (old, new, named, other):
        d.mkdir(parents=True)
        (d / "f").write_bytes(b"0" * 100)
    for d in (old, named, other):
        age(d, 5 * DAY)
    age(new, 1 * H)
    res = sw.codex_runtimes(make_ctx(tmp_path, dry=True, procs=[f"codex {named}/bin"]))
    assert res.items == 1 and res.bytes == 100 and old.exists()
    sw.codex_runtimes(make_ctx(tmp_path, procs=[f"codex {named}/bin"]))
    assert not old.exists() and new.exists() and named.exists() and other.exists()


# --- package caches ---------------------------------------------------------------------------------

def test_package_caches_run_each_tool_only_when_present_and_only_when_not_dry(tmp_path):
    runner = Runner({("uv",): (0, ""), ("npm",): (3, "")}, tools={"uv", "npm"})
    res = sw.package_caches(make_ctx(tmp_path, dry=True, runner=runner))
    assert runner.calls == [] and res.lines == ["would run: uv cache prune", "would run: npm cache verify"]
    cache = tmp_path / "home" / ".cache" / "uv"
    cache.mkdir(parents=True)
    (cache / "blob").write_bytes(b"0" * 900)
    shrink = Runner({("uv",): (0, ""), ("npm",): (3, "")}, tools={"uv", "npm"})
    orig = shrink.run

    def run_and_free(cmd, timeout=600):
        if cmd[0] == "uv":
            (cache / "blob").write_bytes(b"0" * 100)
        return orig(cmd, timeout)

    shrink.run = run_and_free
    res = sw.package_caches(make_ctx(tmp_path, runner=shrink))
    assert [c[0] for c in shrink.calls] == ["uv", "npm"], "pnpm is not installed: skipped"
    assert res.bytes == 800 and "uv cache prune: ok" in res.lines[0] and "npm cache verify: failed (exit 3)" in res.lines[1]


def test_under_the_critical_threshold_the_caches_go_whole(tmp_path):
    tools = {"uv", "pnpm", "npm", "deno"}
    runner = Runner({(t,): (0, "") for t in tools}, tools=tools)
    sw.package_caches(make_ctx(tmp_path, free=15 * GIB, runner=runner))
    assert ["npm", "cache", "verify"] in runner.calls and not runner.ran("deno"), "urgent is not critical"
    runner = Runner({(t,): (0, "") for t in tools}, tools=tools)
    res = sw.package_caches(make_ctx(tmp_path, free=5 * GIB, runner=runner))
    assert ["npm", "cache", "clean", "--force"] in runner.calls and ["deno", "clean"] in runner.calls
    assert not runner.ran("npm", "cache", "verify") and len(res.lines) == 4


# --- app caches --------------------------------------------------------------------------------------

def app_cache(tmp_path, rel, seconds=30 * DAY) -> pathlib.Path:
    d = tmp_path / "home" / "Library" / "Caches" / rel
    d.mkdir(parents=True)
    (d / "blob").write_bytes(b"0" * 500)
    age(d, seconds)
    return d


def write_link(tmp_path, name, *browsers) -> pathlib.Path:
    core = tmp_path / "projects" / name / "playwright-core"
    core.mkdir(parents=True)
    (core / "browsers.json").write_text(json.dumps({"browsers": [{"name": n, "revision": r} for n, r in browsers]}))
    links = tmp_path / "home" / "Library" / "Caches" / "ms-playwright" / ".links"
    links.mkdir(parents=True, exist_ok=True)
    (links / name).write_text(str(core))
    return core


def test_older_playwright_revisions_go_and_the_newest_of_each_browser_stays(tmp_path):
    old = app_cache(tmp_path, "ms-playwright/chromium-1208")
    newest = app_cache(tmp_path, "ms-playwright/chromium-1243")
    shell_old = app_cache(tmp_path, "ms-playwright/chromium_headless_shell-1217")
    shell_new = app_cache(tmp_path, "ms-playwright/chromium_headless_shell-1243", seconds=DAY)
    fresh = app_cache(tmp_path, "ms-playwright/chromium-1234", seconds=DAY)
    used = app_cache(tmp_path, "ms-playwright/firefox-1400")
    app_cache(tmp_path, "ms-playwright/firefox-1500")
    only = app_cache(tmp_path, "ms-playwright/ffmpeg-1011")
    write_link(tmp_path, "project", ("chromium", "1243"))
    links = tmp_path / "home" / "Library" / "Caches" / "ms-playwright" / ".links"
    dry = sw.app_caches(make_ctx(tmp_path, dry=True, procs=[f"{used}/firefox"]))
    assert old.exists() and dry.items == 2 and dry.bytes == 1000
    res = sw.app_caches(make_ctx(tmp_path, procs=[f"{used}/firefox"]))
    assert not old.exists() and not shell_old.exists() and res.items == 2
    assert all(p.exists() for p in (newest, shell_new, fresh, used, only, links)), "newest, recent, in use or alone"
    assert "removed Playwright chromium-1208" in res.lines[0]


def test_a_playwright_revision_an_installed_project_pins_stays(tmp_path):
    pinned = app_cache(tmp_path, "ms-playwright/chromium_headless_shell-1208")
    free = app_cache(tmp_path, "ms-playwright/chromium-1208")
    app_cache(tmp_path, "ms-playwright/chromium-1243")
    app_cache(tmp_path, "ms-playwright/chromium_headless_shell-1243")
    write_link(tmp_path, "pinned", ("chromium-headless-shell", "1208"))
    gone = tmp_path / "home" / "Library" / "Caches" / "ms-playwright" / ".links" / "removed-project"
    gone.write_text(str(tmp_path / "nowhere"))
    res = sw.app_caches(make_ctx(tmp_path))
    assert pinned.exists() and not free.exists() and res.items == 1


def test_an_unreadable_playwright_link_keeps_every_revision(tmp_path):
    old = app_cache(tmp_path, "ms-playwright/chromium-1208")
    app_cache(tmp_path, "ms-playwright/chromium-1243")
    core = write_link(tmp_path, "broken")
    (core / "browsers.json").write_text("{not json")
    assert sw.app_caches(make_ctx(tmp_path)).items == 0 and old.exists()


def test_idle_update_downloads_go_and_a_recent_one_stays(tmp_path):
    ship = app_cache(tmp_path, "com.example.app.ShipIt/update.7DPY08O")
    state = tmp_path / "home" / "Library" / "Caches" / "com.example.app.ShipIt" / "ShipItState.plist"
    state.write_text("<plist/>")
    electron = app_cache(tmp_path, "@example-updater")
    recent = app_cache(tmp_path, "other-updater", seconds=DAY)
    res = sw.app_caches(make_ctx(tmp_path))
    assert not ship.exists() and not electron.exists() and recent.exists() and state.exists()
    assert res.items == 2


def test_unknown_process_list_removes_no_app_cache(tmp_path):
    old = app_cache(tmp_path, "ms-playwright/chromium-1208")
    app_cache(tmp_path, "ms-playwright/chromium-1243")
    assert sw.app_caches(make_ctx(tmp_path, procs=None)).items == 0 and old.exists()


def user_dir(tmp_path) -> pathlib.Path:
    """macOS's per-user folder: T is $TMPDIR, C the caches, X the code-sign clones."""
    u = tmp_path / "var" / "folders" / "ab" / "xyz"
    (u / "T").mkdir(parents=True)
    return u


def test_chrome_code_sign_clones_go_only_while_chrome_is_closed(tmp_path):
    u = user_dir(tmp_path)
    clone = u / "X" / "com.google.Chrome.code_sign_clone" / "code_sign_clone.Ab12Cd"
    (clone / "Google Chrome.app").mkdir(parents=True)
    (clone / "Google Chrome.app" / "bin").write_bytes(b"0" * 700)
    age(clone, 2 * H)
    roots = [u / "T"]
    chrome = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --type=renderer"]
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, procs=chrome)).items == 0 and clone.exists()
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, procs=None)).items == 0 and clone.exists()
    res = sw.app_caches(make_ctx(tmp_path, tmp_roots=roots))
    assert res.items == 1 and not clone.exists() and clone.parent.exists()
    assert "Chrome code-sign clone" in res.lines[0]


def test_the_clang_module_cache_goes_only_when_urgent_and_no_compiler_runs(tmp_path):
    u = user_dir(tmp_path)
    mc = u / "C" / "clang" / "ModuleCache"
    mc.mkdir(parents=True)
    (mc / "Foundation.pcm").write_bytes(b"0" * 900)
    age(mc, 3 * H)
    roots = [u / "T"]
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=50 * GIB)).items == 0 and mc.exists()
    busy = ["/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift-frontend -frontend -c"]
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=5 * GIB, procs=busy)).items == 0 and mc.exists()
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=5 * GIB)).items == 1 and not mc.exists()


def test_an_idle_docker_desktop_update_download_goes(tmp_path):
    u = user_dir(tmp_path)
    d = u / "T" / "DockerDesktopUpdates"
    d.mkdir()
    (d / "Docker.dmg").write_bytes(b"0" * 400)
    age(d, 8 * DAY)
    res = sw.app_caches(make_ctx(tmp_path, tmp_roots=[u / "T"]))
    assert res.items == 1 and not d.exists()



def test_an_abandoned_docker_installer_download_goes(tmp_path):
    d = tmp_path / "home" / "Library" / "Application Support" / "com.docker.install" / "in_progress"
    d.mkdir(parents=True)
    (d / "Docker.app.tar").write_bytes(b"0" * 64)
    age(d, 3 * DAY)
    assert sw.app_caches(make_ctx(tmp_path)).items == 0
    assert sw.app_caches(make_ctx(tmp_path, free=15 * GIB)).items == 1 and not d.exists()


def test_under_urgent_free_an_update_download_idle_one_day_goes(tmp_path):
    u = user_dir(tmp_path)
    d = u / "T" / "DockerDesktopUpdates"
    d.mkdir()
    (d / "Docker.dmg").write_bytes(b"0" * 400)
    age(d, 3 * DAY)
    roots = [u / "T"]
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=50 * GIB)).items == 0 and d.exists()
    age(d, 20 * H)
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=15 * GIB)).items == 0 and d.exists()
    age(d, 3 * DAY)
    assert sw.app_caches(make_ctx(tmp_path, tmp_roots=roots, free=15 * GIB)).items == 1 and not d.exists()

# --- docker ------------------------------------------------------------------------------------------

def image_line(iid, created, tagged, size, *tags):
    return (0, f"sha256:{iid}|{created}|{tagged}|{size}|{' '.join(tags)}")


def docker_runner(images, used=(), prune_out="Total reclaimed space: 1.5GB"):
    answers = {("docker", "info"): (0, ""), ("docker", "ps", "-aq"): (0, "c1\n" if used else ""),
               ("docker", "inspect"): (0, "\n".join(f"sha256:{u}" for u in used)),
               ("docker", "images", "-q"): (0, "\n".join(f"sha256:{i[0]}" for i in images)),
               ("docker", "image", "prune"): (0, prune_out), ("docker", "builder", "prune"): (0, "Total reclaimed space: 500MB"),
               ("docker", "rmi"): (0, "")}
    for iid, created, tagged, size, *tags in images:
        answers[("docker", "image", "inspect", "--format", "{{.Id}}|{{.Created}}|{{.Metadata.LastTagTime}}|{{.Size}}|"
                 "{{join .RepoTags \" \"}}", f"sha256:{iid}")] = image_line(iid, created, tagged, size, *tags)
    return Runner(answers, tools={"docker"})


def iso(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S.123456789Z", time.gmtime(NOW - seconds_ago))


def go_time(seconds_ago):
    return time.strftime("%Y-%m-%d %H:%M:%S.56 +0000 UTC", time.gmtime(NOW - seconds_ago))


REPO = "registry.example.com/vendor/db"


def test_docker_not_installed_or_not_running_is_skipped_never_started(tmp_path):
    assert "not installed" in sw.docker(make_ctx(tmp_path)).skipped
    r = Runner({("docker", "info"): (1, "")}, tools={"docker"})
    res = sw.docker(make_ctx(tmp_path, runner=r))
    assert "not running" in res.skipped and r.calls == [["docker", "info"]]


def test_docker_dry_runs_nothing_destructive(tmp_path):
    r = docker_runner([])
    res = sw.docker(make_ctx(tmp_path, dry=True, runner=r))
    assert res.lines[0].startswith("would run: docker image prune")
    assert not r.ran("docker", "image", "prune") and not r.ran("docker", "builder", "prune")


def test_docker_prunes_and_reports_what_it_reclaimed(tmp_path):
    r = docker_runner([])
    res = sw.docker(make_ctx(tmp_path, runner=r))
    assert ["docker", "builder", "prune", "-f", "--filter", "until=168h"] in r.calls
    assert ["docker", "image", "prune", "-f", "--filter", "until=168h"] in r.calls, "a fresh dangling image stays"
    assert res.bytes == 1_500_000_000 + 500_000_000


def test_under_the_critical_threshold_docker_prunes_every_unused_image(tmp_path):
    r = docker_runner([])
    sw.docker(make_ctx(tmp_path, free=5 * GIB, runner=r))
    assert ["docker", "image", "prune", "-f", "-a", "--filter", "until=168h"] in r.calls
    assert "(unused)" in sw.docker(make_ctx(tmp_path, dry=True, free=5 * GIB, runner=docker_runner([]))).lines[0]


def test_superseded_images_go_only_for_configured_repositories(tmp_path):
    images = [("new", iso(1 * DAY), go_time(1 * DAY), 300, f"{REPO}:v3"),
              ("old", iso(60 * DAY), go_time(30 * DAY), 200, f"{REPO}:v2"),
              ("busy", iso(90 * DAY), go_time(40 * DAY), 150, f"{REPO}:v1"),
              ("recent", iso(10 * DAY), go_time(2 * DAY), 120, f"{REPO}:v2b"),
              ("unreadable", iso(70 * DAY), "garbage", 110, f"{REPO}:v0"),
              ("other-new", iso(1 * DAY), go_time(1 * DAY), 90, "docker.io/library/app:2"),
              ("other-old", iso(99 * DAY), go_time(60 * DAY), 80, "docker.io/library/app:1")]
    r = docker_runner(images, used=["busy"])
    unset = sw.docker(make_ctx(tmp_path, runner=r))
    assert not r.ran("docker", "rmi"), "no repository is configured: no tag is removed"
    r = docker_runner(images, used=["busy"])
    res = sw.docker(make_ctx(tmp_path, dry=True, runner=r, docker_superseded_repos=["registry.example.com/vendor/"]))
    assert res.items == 1 and res.bytes == 200 and "superseded docker image " + f"{REPO}:v2" in res.lines[-1]
    assert not r.ran("docker", "rmi")
    r = docker_runner(images, used=["busy"])
    res = sw.docker(make_ctx(tmp_path, runner=r, docker_superseded_repos=["registry.example.com/vendor"]))
    assert r.ran("docker", "rmi") == [["docker", "rmi", f"{REPO}:v2"]]
    assert res.items == 1 and unset.items == 0


def test_two_tags_of_the_newest_image_and_a_same_second_pair_are_not_superseded(tmp_path):
    t = iso(40 * DAY)
    images = [("a", t, go_time(30 * DAY), 10, f"{REPO}:latest", f"{REPO}:v2"),
              ("b", t, go_time(30 * DAY), 10, f"{REPO}:v2-rc")]
    r = docker_runner(images)
    sw.docker(make_ctx(tmp_path, runner=r, docker_superseded_repos=["registry.example.com/"]))
    assert not r.ran("docker", "rmi")


def test_if_containers_cannot_be_inspected_no_image_is_removed(tmp_path):
    images = [("new", iso(1 * DAY), go_time(1 * DAY), 300, f"{REPO}:v3"), ("old", iso(60 * DAY), go_time(30 * DAY), 200, f"{REPO}:v2")]
    r = docker_runner(images, used=["old"])
    r.answers[("docker", "inspect")] = (1, "")
    sw.docker(make_ctx(tmp_path, runner=r, docker_superseded_repos=["registry.example.com/"]))
    assert not r.ran("docker", "rmi")


# --- grok sessions -----------------------------------------------------------------------------------

def grok_tree(tmp_path):
    root = tmp_path / "home" / ".grok" / "sessions"
    old = root / "proj" / "sess-old"
    resumed = root / "proj" / "sess-resumed"
    fresh = root / "proj" / "sess-fresh"
    for d in (old, resumed, fresh):
        d.mkdir(parents=True)
        (d / "log.jsonl").write_bytes(b"0" * 4000)
        (d / "sub").mkdir()
        (d / "sub" / "more").write_text("m")
    age(old, 30 * DAY)
    age(resumed, 30 * DAY)
    os.utime(resumed / "sub" / "more", (NOW - 1 * H, NOW - 1 * H))   # written to an hour ago
    age(fresh, 1 * H)
    return root, old, resumed, fresh


def test_grok_sessions_are_archived_then_removed_and_the_archive_lists_them(tmp_path):
    import tarfile
    root, old, resumed, fresh = grok_tree(tmp_path)
    runner = Runner({("pgrep",): (1, "")})
    res = sw.grok_sessions(make_ctx(tmp_path, dry=True, runner=runner))
    assert old.exists() and res.items == 1 and "would archive 1 grok session dirs" in res.lines[0]
    assert not (tmp_path / "home" / ".grok" / "sessions-archive").exists()
    res = sw.grok_sessions(make_ctx(tmp_path, runner=runner))
    assert not old.exists() and resumed.exists() and fresh.exists()
    archives = list((tmp_path / "home" / ".grok" / "sessions-archive").glob("*.tar.gz"))
    assert len(archives) == 1 and (archives[0].stat().st_mode & 0o777) == 0o600
    with tarfile.open(archives[0]) as tf:
        names = {m.name for m in tf}
    assert {"proj/sess-old", "proj/sess-old/log.jsonl", "proj/sess-old/sub/more"} <= names
    assert not any("resumed" in n or "fresh" in n for n in names)
    assert "archived 1 grok session dirs" in res.lines[0] and res.bytes > 0


def test_nothing_is_removed_when_the_archive_does_not_verify(tmp_path, monkeypatch):
    root, old, *_ = grok_tree(tmp_path)
    monkeypatch.setattr(sw, "archive_sessions", lambda *a, **k: False)
    res = sw.grok_sessions(make_ctx(tmp_path, runner=Runner({("pgrep",): (1, "")})))
    assert old.exists() and "archive failed" in res.lines[0] and res.bytes == 0


def test_archive_sessions_fails_when_a_listed_file_is_missing_from_the_archive(tmp_path, monkeypatch):
    root, old, *_ = grok_tree(tmp_path)
    real_open = sw.tarfile.open

    class Dropping:
        """Reads the archive back as if one member never made it in."""
        def __init__(self, tf): self.tf = tf
        def __enter__(self): self.tf.__enter__(); return self
        def __exit__(self, *a): return self.tf.__exit__(*a)
        def __iter__(self): return (m for m in self.tf if not m.name.endswith("more"))

    def opener(*a, **k):
        tf = real_open(*a, **k)
        return Dropping(tf) if k.get("mode") == "r:gz" or (len(a) > 1 and a[1] == "r:gz") else tf

    monkeypatch.setattr(sw.tarfile, "open", opener)
    assert sw.archive_sessions(root, ["proj/sess-old"], tmp_path / "out" / "a.tar.gz") is False
    monkeypatch.setattr(sw.tarfile, "open", real_open)
    assert sw.archive_sessions(root, ["proj/sess-old"], tmp_path / "out" / "b.tar.gz") is True


def test_a_session_written_to_after_the_archive_began_is_put_back(tmp_path):
    root, old, *_ = grok_tree(tmp_path)
    mark = NOW - 10 * DAY   # the archive "began" 10 days ago: everything in old/ is older than that, except...
    os.utime(old / "log.jsonl", (NOW - 5 * DAY, NOW - 5 * DAY))
    removed, kept = sw.remove_archived(root, ["proj/sess-old"], mark, "t")
    assert (removed, kept) == (0, 1) and (old / "log.jsonl").exists(), "written after the mark: left in place"
    removed, kept = sw.remove_archived(root, ["proj/sess-old"], NOW, "t")
    assert (removed, kept) == (1, 0) and not old.exists()
    assert not list(root.glob(".teyla-sweep-*")), "the aside folder is gone"


def test_grok_running_means_no_archive_and_no_grok_dir_means_nothing(tmp_path):
    res = sw.grok_sessions(make_ctx(tmp_path))
    assert res.items == 0 and not res.skipped
    root, old, *_ = grok_tree(tmp_path)
    res = sw.grok_sessions(make_ctx(tmp_path, runner=Runner({("pgrep",): (0, "123\n")})))
    assert res.skipped == "grok is running" and old.exists()


# --- logs ------------------------------------------------------------------------------------------------

def test_old_claude_cli_logs_go_and_empty_folders_with_them(tmp_path):
    root = tmp_path / "home" / "Library" / "Caches" / "claude-cli-nodejs"
    old, new = root / "proj" / "old.log", root / "proj2" / "new.log"
    for f in (old, new):
        f.parent.mkdir(parents=True)
        f.write_bytes(b"0" * 300)
    age(old, 30 * DAY)
    age(new, 1 * DAY)
    res = sw.claude_logs(make_ctx(tmp_path, dry=True))
    assert old.exists() and res.bytes == 300 and res.items == 1
    sw.claude_logs(make_ctx(tmp_path))
    assert not old.exists() and not old.parent.exists() and new.exists() and root.exists()


def test_big_logs_are_cut_to_their_last_20000_lines_in_place(tmp_path):
    logs = tmp_path / "home" / "Library" / "Logs"
    logs.mkdir(parents=True)
    big, small, other = logs / "a-routine.log", logs / "small.log", logs / "notes.txt"
    big.write_text("".join(f"line {i:06d}\n" for i in range(150_000)))   # ~1.6 MB
    small.write_text("tiny\n")
    other.write_text("".join(f"x{i}\n" for i in range(300_000)))
    inode = big.stat().st_ino
    before = big.stat().st_size
    res = sw.routine_logs(make_ctx(tmp_path, dry=True, sweep_log_max_mb=1))
    assert big.stat().st_size == before and res.items == 1 and "would trim a-routine.log" in res.lines[0]
    res = sw.routine_logs(make_ctx(tmp_path, sweep_log_max_mb=1))
    lines = big.read_text().splitlines()
    assert len(lines) == 20000 and lines[0] == "line 130000" and lines[-1] == "line 149999"
    assert big.stat().st_ino == inode, "trimmed in place: the writer's descriptor stays valid"
    assert small.read_text() == "tiny\n" and len(other.read_text().splitlines()) == 300_000
    assert res.bytes == before - big.stat().st_size


# --- the run -------------------------------------------------------------------------------------------------

def test_temp_mode_runs_only_the_temp_categories_and_is_silent_when_idle(tmp_path):
    runner = Runner(tools={"uv"})
    ctx = make_ctx(tmp_path, runner=runner)
    rep = sw.run(temp_only=True, ctx=ctx)
    assert [c["name"] for c in rep["categories"]] == ["temp dirs", "temp builds", "instruments traces", "release leftovers"]
    assert rep["lines"] == [] and runner.calls == []


def test_a_full_dry_run_touches_nothing_and_reports_every_category(tmp_path):
    d = derived_dir(tmp_path / "tmp")
    rep = sw.run(ctx=make_ctx(tmp_path, dry=True))
    assert [c["name"] for c in rep["categories"]] == [n for n, _, _ in sw.CATEGORIES]
    assert (d / "Build").exists() and rep["dry"] and rep["total"] > 0
    assert rep["lines"][0].startswith("start:") and any(line.startswith("done (dry)") for line in rep["lines"])
    assert any(line.startswith("simulators: skipped") for line in rep["lines"])
    assert sw.sweepable(ctx=make_ctx(tmp_path, dry=True)) == [{"name": "temp builds", "bytes": rep["total"], "items": 1}]


def test_a_failing_category_does_not_stop_the_others(tmp_path, monkeypatch):
    def boom(ctx):
        raise RuntimeError("nope")

    monkeypatch.setattr(sw, "CATEGORIES", (("a", boom, True), ("b", lambda c: sw.Result("b", bytes=5), True)))
    rep = sw.run(ctx=make_ctx(tmp_path, dry=True))
    assert rep["total"] == 5 and any("a: skipped — failed: RuntimeError" in line for line in rep["lines"])


def test_one_sweep_at_a_time_and_a_dead_owners_lock_is_taken_over(tmp_path, monkeypatch):
    lock = storage.state_dir("sweep.lock")
    lock.mkdir(parents=True)
    (lock / "pid").write_text(str(os.getpid()))
    rep = sw.run(ctx=make_ctx(tmp_path))
    assert rep["busy"] and "another sweep is running" in rep["lines"][0] and rep["categories"] == []
    assert sw.run(temp_only=True, ctx=make_ctx(tmp_path))["lines"] == [], "the hourly run stays quiet"
    (lock / "pid").write_text("2147483646")
    rep = sw.run(ctx=make_ctx(tmp_path))
    assert not rep["busy"] and not lock.exists(), "taken over, then released"


def test_a_lock_without_a_pid_yet_is_a_sweep_starting_unless_it_is_stale(tmp_path):
    lock = storage.state_dir("sweep.lock")
    lock.mkdir(parents=True)
    rep = sw.run(ctx=make_ctx(tmp_path))
    assert rep["busy"] and lock.exists(), "a second sweep must not remove a lock just made"
    (lock / "pid").write_text("")   # the owner created the file but has not written its pid yet
    assert sw.run(ctx=make_ctx(tmp_path))["busy"] and lock.exists()
    (lock / "pid").unlink()
    old = time.time() - 2 * sw.LOCK_GRACE_S
    os.utime(lock, (old, old))
    rep = sw.run(ctx=make_ctx(tmp_path))
    assert not rep["busy"] and not lock.exists()


def test_trim_log_leaves_a_file_that_grew_after_the_snapshot(tmp_path, monkeypatch):
    log = tmp_path / "r.log"
    log.write_bytes(b"".join(b"line %d\n" % i for i in range(50)))
    real_tail = sw._tail

    def tail_then_append(path, keep_lines=sw.KEEP_LOG_LINES):
        t = real_tail(path, keep_lines)
        with path.open("ab") as f:
            f.write(b"written during the trim\n")
        return t

    monkeypatch.setattr(sw, "_tail", tail_then_append)
    assert sw.trim_log(log, keep_lines=5) == 0
    assert log.read_bytes().endswith(b"written during the trim\n") and b"line 0\n" in log.read_bytes()


def test_cmd_sweep_logs_a_real_run_but_not_a_dry_one(tmp_path, capsys):
    args = argparse.Namespace(action="sweep", dry=True, temp=False, json=False, quiet=False)
    ctxs = [make_ctx(tmp_path, dry=True), make_ctx(tmp_path)]
    import teyla.storage_sweep as mod
    orig = mod.make_ctx
    try:
        mod.make_ctx = lambda cfg=None, dry=False, now=None: ctxs.pop(0)
        assert sw.cmd_sweep(args, {}) == 0
        assert "done (dry)" in capsys.readouterr().out and not sw.log_path().exists()
        args.dry = False
        sw.cmd_sweep(args, {})
        assert "done: removed" in capsys.readouterr().out
        text = sw.log_path().read_text()
        assert sw.log_path() == tmp_path / "home" / "Library" / "Logs" / "teyla-sweep.log" and "start:" in text
        mod.make_ctx = lambda cfg=None, dry=False, now=None: make_ctx(tmp_path)
        args.quiet = True
        sw.cmd_sweep(args, {})
        assert capsys.readouterr().out == ""
        args.quiet, args.json = False, True
        sw.cmd_sweep(args, {})
        assert json.loads(capsys.readouterr().out)["dry"] is False
    finally:
        mod.make_ctx = orig


def test_the_storage_report_lists_sweepable_bytes_and_booted_simulators(tmp_path):
    rep = {"disk": {"free": 10 * GIB, "total": 100 * GIB, "free_fraction": 0.1}, "settings": storage.settings({}),
           "worktrees": [], "artifacts": [], "derived": []}
    sim_status = {"booted": [{"udid": "0000000A-0000-4000-8000-000000000000", "name": "Phone", "in_use": False, "idle_min": 42}],
                  "error": None}
    text = storage.render(rep, [], ["Phone"], [], sim_status, [{"name": "temp builds", "bytes": 3 * GIB, "items": 2}])
    assert "sweepable" in text and "3.0G  temp builds (2)" in text
    assert "booted simulators (1" in text and "idle 42m" in text
    assert "simulator(s) booted" not in text, "the plain RAM line is replaced by the section"
    plain = storage.render(rep, [], ["Phone"], [])
    assert "sweepable" not in plain and "1 simulator(s) booted" in plain


# --- instruments traces (2026-12-01) ------------------------------------------------------------

def ktrace(root, name="instrumentsAb12Cd.ktrace", seconds=60, size=700):
    root.mkdir(parents=True, exist_ok=True)
    f = root / name
    f.write_bytes(b"0" * size)
    age(f, seconds)
    return f


def test_a_ktrace_nothing_holds_open_goes_even_when_fresh(tmp_path):
    root = tmp_path / "tmp"
    f = ktrace(root, seconds=10)
    other = ktrace(root, "notes.ktrace", seconds=10)
    res = sw.instruments_traces(make_ctx(tmp_path, runner=lsof_tools()))
    assert not f.exists() and other.exists() and res.items == 1 and res.bytes == 700
    assert "Instruments trace" in res.lines[0]


def test_a_ktrace_a_live_xctrace_holds_stays_even_when_old(tmp_path):
    root = tmp_path / "tmp"
    f = ktrace(root, seconds=3 * H)
    ctx = make_ctx(tmp_path, runner=lsof_tools(open_for=f), procs=["/usr/bin/xctrace record --time-limit 9s"])
    assert sw.instruments_traces(ctx).items == 0 and f.exists()
    ctx = make_ctx(tmp_path, runner=lsof_tools(open_for=f), procs=None)   # unknown process list
    assert sw.instruments_traces(ctx).items == 0 and f.exists()
    age(f, 60)
    ctx = make_ctx(tmp_path, runner=Runner(), procs=[])   # no lsof: unknown means open, and it is fresh
    assert sw.instruments_traces(ctx).items == 0 and f.exists()


def test_an_open_ktrace_with_no_instruments_process_goes_only_after_30_minutes(tmp_path):
    root = tmp_path / "tmp"
    fresh = ktrace(root, "instrumentsFresh1.ktrace", seconds=5 * 60)
    old = ktrace(root, "instrumentsOld001.ktrace", seconds=40 * 60)
    runner = lsof_tools()
    runner.run = lambda cmd, timeout=600: (0, "99\n")   # something holds every file
    res = sw.instruments_traces(make_ctx(tmp_path, runner=runner, procs=["/bin/zsh"]))
    assert fresh.exists() and not old.exists() and res.items == 1


def test_an_orphan_trace_bundle_needs_30_idle_minutes_and_no_xctrace(tmp_path):
    root = tmp_path / "tmp"
    bundle = root / "run1.trace"
    (bundle / "Trace1").mkdir(parents=True)
    (bundle / "Trace1" / "data").write_bytes(b"0" * 500)
    age(bundle, 5 * 60)
    assert sw.instruments_traces(make_ctx(tmp_path, runner=lsof_tools())).items == 0 and bundle.exists()
    age(bundle, 2 * H)
    assert sw.instruments_traces(make_ctx(tmp_path, runner=lsof_tools(), procs=["xctrace record"])).items == 0
    assert sw.instruments_traces(make_ctx(tmp_path, runner=lsof_tools())).items == 1 and not bundle.exists()


def test_the_same_root_twice_counts_a_ktrace_once_and_dry_removes_nothing(tmp_path):
    root = tmp_path / "tmp"
    f = ktrace(root)
    res = sw.instruments_traces(make_ctx(tmp_path, dry=True, runner=lsof_tools(), tmp_roots=[root, root]))
    assert f.exists() and res.items == 1 and "would remove" in res.lines[0]


def test_instruments_traces_are_in_the_temp_sweep():
    assert [c for c in sw.CATEGORIES if c[0] == "instruments traces"][0][2] is True


# --- accounting ---------------------------------------------------------------------------------------

def run_with(tmp_path, monkeypatch, claimed, free_before, free_after):
    monkeypatch.setattr(sw, "CATEGORIES", (("fake", lambda ctx: sw.Result("fake", bytes=claimed, items=1), False),))
    monkeypatch.setattr(storage, "state_dir", lambda *a: tmp_path / "state" / "sweep.lock")
    monkeypatch.setattr(storage, "disk", lambda *a: {"free": free_after})
    return sw.run(ctx=make_ctx(tmp_path, free=free_before))


def test_done_line_reports_claimed_and_freed_when_they_differ_by_more_than_1_gb(tmp_path, monkeypatch):
    res = run_with(tmp_path, monkeypatch, 46 * GIB, 20 * GIB, 23 * GIB)
    done = [l for l in res["lines"] if l.startswith("done:")][0]
    assert "removed 46.0G claimed, freed 3.0G" in done and res["freed"] == 3 * GIB


def test_done_line_stays_short_when_the_numbers_agree(tmp_path, monkeypatch):
    res = run_with(tmp_path, monkeypatch, 3 * GIB, 20 * GIB, 23 * GIB)
    done = [l for l in res["lines"] if l.startswith("done:")][0]
    assert "claimed" not in done and done.startswith("done: removed 3.0G;")
    res = run_with(tmp_path, monkeypatch, 3 * GIB + GIB // 2, 20 * GIB, 23 * GIB)   # 0.5 GB apart
    assert "claimed" not in [l for l in res["lines"] if l.startswith("done:")][0]


def test_the_same_app_cache_folder_by_two_names_counts_once(tmp_path):
    ship = app_cache(tmp_path, "com.example.app.ShipIt/update.7DPY08O")
    link = tmp_path / "home" / "Library" / "Caches" / "x-updater"
    link.symlink_to(ship.parent / "update.7DPY08O")
    res = sw.app_caches(make_ctx(tmp_path))
    assert res.items == 1


def test_a_trace_bundle_a_process_holds_open_is_never_removed(tmp_path):
    root = tmp_path / "tmp"
    bundle = root / "run1.trace"
    (bundle / "Trace1").mkdir(parents=True)
    (bundle / "Trace1" / "data").write_bytes(b"0" * 500)
    age(bundle, 5 * H)
    runner = lsof_tools(open_for=bundle)
    assert sw.instruments_traces(make_ctx(tmp_path, runner=runner, procs=["/bin/zsh"])).items == 0 and bundle.exists()


def test_the_instruments_app_counts_as_a_trace_writer_in_any_case(tmp_path):
    root = tmp_path / "tmp"
    f = ktrace(root, seconds=3 * H)
    app = "/Applications/Xcode.app/Contents/Applications/Instruments.app/Contents/MacOS/Instruments"
    runner = lsof_tools(open_for=f)
    assert sw.instruments_traces(make_ctx(tmp_path, runner=runner, procs=[app])).items == 0 and f.exists()
    hub = ["/Applications/Xcode.app/Contents/SharedFrameworks/DTServiceHub"]
    assert sw.instruments_traces(make_ctx(tmp_path, runner=runner, procs=hub)).items == 0 and f.exists()
    bundle = tmp_path / "tmp2" / "run2.trace"
    bundle.mkdir(parents=True)
    (bundle / "d").write_bytes(b"0")
    age(bundle, 3 * H)
    assert sw.instruments_traces(make_ctx(tmp_path, runner=lsof_tools(), procs=[app], tmp_roots=[bundle.parent])).items == 0 and bundle.exists()
