"""`teyla storage fallback`: an external drive is optional, an internal folder stands in while it is away.

Nothing touches a real drive or the real HOME. A drive is a folder under tmp_path whose device number is faked
(`volumes._dev`); an absent drive is a path that does not exist. Examples use `/Volumes/External`.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import time

import pytest

from teyla import config, load, storage, storage_fallback as sf, storage_offload, volumes

SIMS = "Library/Developer/CoreSimulator/Devices"
DERIVED = "Library/Developer/Xcode/DerivedData"
GRADLE = ".gradle/caches"


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("TEYLA_HOME", raising=False)
    monkeypatch.setattr(storage, "LOG_PATH", tmp_path / "storage.log")
    drive = (tmp_path / "External").resolve()
    drive.mkdir()
    gone = tmp_path / "Absent"                     # stands for /Volumes/External when the drive is away
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", cfg_file)

    def fake_dev(p):
        real = os.path.realpath(p)
        if not os.path.exists(real):
            raise FileNotFoundError(p)
        return 2 if real == str(drive) or real.startswith(str(drive) + os.sep) else 1

    monkeypatch.setattr(volumes, "_dev", fake_dev)
    monkeypatch.setattr(sf, "free_gb", lambda path=None: 500.0)
    monkeypatch.setattr(storage_offload, "busy", lambda key: "")
    monkeypatch.setattr(volumes, "_bounded", lambda cmd, secs=8: "")          # no tmutil, no diskutil

    def configure(required=(), detached="fallback", min_free=30):
        q = lambda xs: "[%s]" % ", ".join(f'"{x}"' for x in xs)
        cfg_file.write_text(f"[storage]\nvolumes_required = {q(required)}\n"
                            f'when_detached = "{detached}"\nfallback_min_free_gb = {min_free}\n')
        return config.load()

    configure()
    return type("W", (), {"home": home, "drive": drive, "gone": gone, "tmp": tmp_path,
                          "configure": staticmethod(configure)})


def link(home, rel, target):
    p = home / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.symlink_to(target)
    return p


def args(**kw):
    return argparse.Namespace(**{**dict(apply=False, restore=False), **kw})


def fb(rel):
    return volumes.fallback_base() / rel


# --- switching -----------------------------------------------------------------------------------------

def test_a_dangling_link_of_an_absent_drive_switches_and_stays_a_symlink(world):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    done, why = sf.switch(config.load())
    assert why == "" and [r.link_at for r in done] == [str(p)]
    assert p.is_symlink() and os.readlink(p) == str(fb(DERIVED)) and p.is_dir()
    rec = volumes.fallback_records()[str(p)]
    assert rec["target"] == str(world.gone / "DerivedData") and rec["drive"] == str(world.gone) and rec["at"]
    assert not [x for x in p.parent.iterdir() if ".teyla-fb-" in x.name]        # the temp link is gone


def test_only_absent_drive_links_switch(world):
    plain = world.home / SIMS
    plain.mkdir(parents=True)                                                    # a plain folder
    (world.drive / "caches").mkdir()
    attached = link(world.home, GRADLE, world.drive / "caches")                  # a link whose drive is attached
    missing = link(world.home, DERIVED, world.drive / "no-such")                 # drive attached, target missing
    sf.switch(config.load())
    assert not plain.is_symlink() and os.readlink(attached) == str(world.drive / "caches")
    assert os.readlink(missing) == str(world.drive / "no-such")
    assert volumes.fallback_records() == {}


def test_a_replaced_link_is_not_switched(world):
    link(world.home, DERIVED, world.gone / "DerivedData")
    volumes.links(config.load(), remember=True)
    (world.home / DERIVED).unlink()
    (world.home / DERIVED).mkdir()                                               # a tool recreated it
    done, _ = sf.switch(config.load())
    assert done == [] and not (world.home / DERIVED).is_symlink()


def test_a_parent_link_switches_once_and_keeps_the_heavy_paths_working(world):
    link(world.home, ".gradle", world.gone / "gradle")
    done, _ = sf.switch(config.load())
    assert len(done) == 1 and done[0].names == ["Gradle caches", "Gradle wrapper"]
    assert (world.home / GRADLE).is_dir() and (world.home / ".gradle/wrapper").is_dir()
    assert (fb(".gradle") / "caches").is_dir()


def test_the_free_space_floor_refuses_with_the_reason(world, monkeypatch):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    monkeypatch.setattr(sf, "free_gb", lambda path=None: 12.0)
    done, why = sf.switch(config.load())
    assert done == [] and "12 GB free" in why and "30 GB" in why
    assert os.readlink(p) == str(world.gone / "DerivedData") and not volumes.fallback_state_path().exists()


def test_refuse_mode_and_a_required_drive_keep_todays_behaviour(world):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    for cfg in (world.configure(detached="refuse"), world.configure(required=[world.gone])):
        assert [r.status for r in sf.plan_switch(cfg)] == ["skip"]
        assert sf.switch(cfg) == ([], "")
        assert os.readlink(p) == str(world.gone / "DerivedData")
        msgs, why = sf.auto_switch(cfg)
        assert msgs == [] and why == ""
        assert "refused" in volumes.refusal("build", cfg)


def test_the_dry_run_changes_nothing_and_apply_switches(world, capsys):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    assert sf.cmd_fallback(args(), config.load()) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "switch" in out and os.readlink(p) == str(world.gone / "DerivedData")
    assert sf.cmd_fallback(args(apply=True), config.load()) == 0
    assert os.readlink(p) == str(fb(DERIVED))
    assert "switched to" in capsys.readouterr().out


def test_no_links_means_no_output_and_no_files(world, capsys):
    assert sf.auto_switch(config.load()) == ([], "")
    sf.auto_restore(config.load())
    assert capsys.readouterr().out == "" and not volumes.fallback_base().exists()
    assert not volumes.fallback_state_path().exists()
    assert load.volume_refusal("build", config.load()) == ""
    assert capsys.readouterr().err == ""


# --- reporting -----------------------------------------------------------------------------------------

def test_a_switched_link_is_reported_as_fallback_not_as_a_problem(world):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    sf.switch(config.load())
    (fb(DERIVED) / "App").mkdir()
    (fb(DERIVED) / "App" / "a.o").write_text("x" * 2048)
    cfg = config.load()
    assert [l.status for l in volumes.links(cfg, remember=True)] == [volumes.FALLBACK]
    assert volumes.broken(cfg) == [] and volumes.refusal("build", cfg) == ""
    rows = volumes.problems(cfg)
    assert [(r["level"], r["name"]) for r in rows] == [("INFO", "storage:fallback")]
    assert "internal fallback" in rows[0]["detail"]
    text = "\n".join(volumes.render(volumes.volume_rows(cfg)))
    assert "fallback" in text and "internal, 2K" in text
    volumes.write_hook_file(cfg)
    assert volumes.hook_file().read_text() == f"{world.gone}\t{p}\tfallback\n"


# --- restore -------------------------------------------------------------------------------------------

def _switched(world):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    sf.switch(config.load())
    (fb(DERIVED) / "junk").write_text("x" * 100)
    return p


def test_restore_waits_for_the_drive(world):
    p = _switched(world)
    rows = sf.plan_restore(config.load())
    assert [r.status for r in rows] == ["skip"] and "not attached" in rows[0].reason
    assert sf.restore(config.load()) == ([], rows)
    assert os.readlink(p) == str(fb(DERIVED))


def test_restore_switches_back_and_retires_the_fallback(world, monkeypatch):
    p = _switched(world)
    other = link(world.home, GRADLE, world.drive / "caches")                    # never recorded: never touched
    (world.drive / "caches").mkdir()
    target = world.gone / "DerivedData"
    target.mkdir(parents=True)                                                   # the drive is back
    monkeypatch.setattr(volumes, "attached", lambda v: v == str(world.gone))
    done, left = sf.restore(config.load())
    assert [r.link_at for r in done] == [str(p)] and left == []
    assert os.readlink(p) == str(target) and p.is_symlink()
    assert fb(DERIVED).is_dir() and volumes.fallback_records() == {}           # not deleted at restore time
    assert list(volumes.retired_records()) == [str(fb(DERIVED))]
    assert os.readlink(other) == str(world.drive / "caches")


def test_restore_leaves_a_path_in_use(world, monkeypatch):
    p = _switched(world)
    (world.gone / "DerivedData").mkdir(parents=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    monkeypatch.setattr(storage_offload, "busy", lambda key: "a running process uses it (xcodebuild)")
    rows = sf.plan_restore(config.load())
    assert rows[0].status == "busy" and "xcodebuild" in rows[0].reason
    done, left = sf.restore(config.load())
    assert done == [] and os.readlink(p) == str(fb(DERIVED)) and fb(DERIVED).is_dir()


def test_restore_never_follows_a_link_that_was_changed_by_hand(world, monkeypatch):
    p = _switched(world)
    (world.gone / "DerivedData").mkdir(parents=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    p.unlink()
    p.symlink_to(world.tmp)                                                      # someone repointed it
    done, left = sf.restore(config.load())
    assert done == [] and "no longer points" in left[0].reason
    assert fb(DERIVED).is_dir() and volumes.fallback_records() == {}


def test_restore_command_dry_run_then_apply(world, monkeypatch, capsys):
    p = _switched(world)
    (world.gone / "DerivedData").mkdir(parents=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    assert sf.cmd_fallback(args(restore=True), config.load()) == 0
    assert "dry run" in capsys.readouterr().out and fb(DERIVED).is_dir()
    assert sf.cmd_fallback(args(restore=True, apply=True), config.load()) == 0
    assert "deleted in an hour" in capsys.readouterr().out and fb(DERIVED).is_dir()


# --- `teyla load` ----------------------------------------------------------------------------------------

def test_admit_switches_prints_one_line_and_proceeds(world, monkeypatch, capsys):
    link(world.home, DERIVED, world.gone / "DerivedData")
    link(world.home, GRADLE, world.gone / "caches")
    link(world.home, SIMS, world.gone / "Devices")
    monkeypatch.setattr(load, "decisions_path", lambda: world.tmp / "decisions.tsv")
    assert load.volume_refusal("build") == ""
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and f"{world.gone} is not attached; 3 paths now use the internal fallback" in err
    assert "switch back when the drive returns" in err
    assert "fallback" in (world.tmp / "decisions.tsv").read_text()
    assert load.volume_refusal("sim") == "" and capsys.readouterr().err == ""    # already switched: silent


def test_admit_refuses_with_the_reason_when_the_disk_is_low(world, monkeypatch):
    link(world.home, DERIVED, world.gone / "DerivedData")
    monkeypatch.setattr(sf, "free_gb", lambda path=None: 5.0)
    monkeypatch.setattr(load, "decisions_path", lambda: world.tmp / "decisions.tsv")
    msg = load.volume_refusal("build")
    assert "build refused" in msg and "fallback was not used" in msg and "5 GB free" in msg


def test_admit_in_refuse_mode_refuses_as_before(world, monkeypatch):
    world.configure(detached="refuse")
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    monkeypatch.setattr(load, "decisions_path", lambda: world.tmp / "decisions.tsv")
    msg = load.volume_refusal("build")
    assert "build refused" in msg and "fallback was not used" not in msg and os.readlink(p) == str(world.gone / "DerivedData")


def test_admit_restores_when_the_drive_is_back_and_never_raises(world, monkeypatch):
    p = _switched(world)
    (world.gone / "DerivedData").mkdir(parents=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    monkeypatch.setattr(load, "decisions_path", lambda: world.tmp / "decisions.tsv")
    assert load.volume_refusal("build") == ""
    assert os.readlink(p) == str(world.gone / "DerivedData") and fb(DERIVED).is_dir()     # retired, not deleted
    monkeypatch.setattr(sf, "restore", lambda *a, **k: 1 / 0)
    sf.auto_restore(config.load())                                               # swallows the failure


def test_the_subcommand_and_config_defaults_exist():
    assert config.DEFAULTS["storage"]["when_detached"] == "fallback"
    assert config.DEFAULTS["storage"]["fallback_min_free_gb"] == 30
    from teyla import cli
    ns = cli.build_parser().parse_args(["storage", "fallback", "--restore", "--apply"])
    assert ns.action == "fallback" and ns.restore and ns.apply


# --- fix round: app data, the lock, admissions, the record order -------------------------------------------------

def _back(world, monkeypatch, target="DerivedData"):
    (world.gone / target).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)


def test_simulators_and_avds_are_kept_until_an_explicit_purge(world, monkeypatch, capsys):
    sims = link(world.home, SIMS, world.gone / "Devices")
    avd = link(world.home, ".android/avd", world.gone / "avd")
    sf.switch(config.load())
    (fb(SIMS) / "dev1").mkdir()
    (fb(SIMS) / "dev1" / "data").write_text("x" * 300)
    _back(world, monkeypatch, "Devices")
    (world.gone / "avd").mkdir()
    done, left = sf.restore(config.load())
    assert len(done) == 2 and os.readlink(sims) == str(world.gone / "Devices") and os.readlink(avd) == str(world.gone / "avd")
    assert all(r["keep"] for r in volumes.retired_records().values())
    monkeypatch.setattr(sf, "_now", lambda: time.time() + 10 * 86400)          # even days later: kept
    assert sf.collect(config.load()) == [] and fb(SIMS).is_dir() and fb(".android/avd").is_dir()
    sf.auto_restore(config.load())
    assert fb(SIMS).is_dir()
    text = "\n".join(volumes.retired_lines())                                   # reported with its size
    assert "Devices" in text and "may hold app data" in text and "300B" in text
    assert any(r["name"] == "storage:fallback" and "left after" in r["detail"] for r in volumes.problems(config.load()))
    assert sf.cmd_fallback(args(purge=True), config.load()) == 0               # dry run lists, deletes nothing
    out = capsys.readouterr().out
    assert "dry run" in out and "Devices" in out and fb(SIMS).is_dir()
    assert sf.cmd_fallback(args(purge=True, apply=True), config.load()) == 0
    assert not fb(SIMS).exists() and not fb(".android/avd").exists() and volumes.retired_records() == {}


def test_a_cache_fallback_goes_an_hour_after_the_repoint_and_only_when_idle(world, monkeypatch):
    _switched(world)
    _back(world, monkeypatch)
    t0 = time.time()
    monkeypatch.setattr(sf, "_now", lambda: t0)
    sf.restore(config.load())
    monkeypatch.setattr(sf, "_now", lambda: t0 + 600)
    assert sf.collect(config.load()) == [] and fb(DERIVED).is_dir()            # too early
    monkeypatch.setattr(sf, "_now", lambda: t0 + 3700)
    monkeypatch.setattr(storage_offload, "busy", lambda key: "a running process uses it (xcodebuild)")
    assert sf.collect(config.load()) == [] and fb(DERIVED).is_dir()            # in use
    monkeypatch.setattr(storage_offload, "busy", lambda key: "")
    assert [r.fallback for r in sf.collect(config.load())] == [str(fb(DERIVED))]
    assert not fb(DERIVED).exists() and volumes.retired_records() == {}


def test_a_retired_folder_is_never_deleted_while_a_link_points_at_it(world, monkeypatch):
    p = _switched(world)
    _back(world, monkeypatch)
    sf.restore(config.load())
    p.unlink()
    p.symlink_to(fb(DERIVED))                                                   # someone pointed the link back at it
    raw = sf._raw()
    raw[str(p)] = {"link_at": str(p), "target": str(world.gone / "DerivedData"), "drive": str(world.gone),
                   "fallback": str(fb(DERIVED)), "status": "active", "key": "x"}
    sf._save(raw)
    monkeypatch.setattr(sf, "_now", lambda: time.time() + 9999)
    assert sf.collect(config.load()) == [] and fb(DERIVED).is_dir()


def test_two_switches_planned_before_the_lock_record_the_drive_as_original(world):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    cfg = config.load()
    plan_a, plan_b = sf.plan_switch(cfg), sf.plan_switch(cfg)                  # both plans happen before any lock
    a, _ = sf.switch(cfg, rows=plan_a)
    b, _ = sf.switch(cfg, rows=plan_b)
    assert len(a) == 1 and b == []
    assert volumes.fallback_records()[str(p)]["target"] == str(world.gone / "DerivedData")
    assert os.readlink(p) == str(fb(DERIVED))


def test_a_link_already_in_the_fallback_is_never_recorded_as_an_original(world, monkeypatch):
    p = link(world.home, DERIVED, fb(DERIVED))                                  # points at the fallback, no record
    fb(DERIVED).mkdir(parents=True)
    plan = [sf.Row(str(p), ["Xcode DerivedData"], str(world.gone), str(world.gone / "x"), "switch", fallback=str(fb(DERIVED)))]
    monkeypatch.setattr(sf, "plan_switch", lambda *a, **k: plan)
    done, _ = sf.switch(config.load(), rows=plan)
    assert done == [] and volumes.fallback_records() == {}


def test_restore_checks_again_under_the_lock(world, monkeypatch):
    p = _switched(world)
    _back(world, monkeypatch)
    rows = sf.plan_restore(config.load())
    assert rows[0].status == "restore"
    monkeypatch.setattr(storage_offload, "busy", lambda key: "a running process uses it (xcodebuild)")   # a build began
    done, left = sf.restore(config.load(), rows=rows)
    assert done == [] and left[0].status == "busy" and os.readlink(p) == str(fb(DERIVED))


def test_restore_waits_out_a_recent_admission(world, monkeypatch):
    p = _switched(world)
    _back(world, monkeypatch)
    load.write_lease(load.Lease("build", time.time() - 20, ""))                 # let in 20 s ago, no process yet
    rows = sf.plan_restore(config.load())
    assert rows[0].status == "busy" and "let a build in" in rows[0].reason
    assert sf.restore(config.load())[0] == [] and os.readlink(p) == str(fb(DERIVED))
    load.write_lease(load.Lease("build", time.time() - 600, ""))                # settled
    assert len(sf.restore(config.load())[0]) == 1


def test_the_record_is_written_before_the_repoint_and_active_after(world, monkeypatch):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    seen = []
    real = sf._repoint
    monkeypatch.setattr(sf, "_repoint", lambda a, b: (seen.append(json.loads(volumes.fallback_state_path().read_text())), real(a, b)))
    sf.switch(config.load())
    assert seen[0][str(p)]["status"] == "switching" and seen[0][str(p)]["target"] == str(world.gone / "DerivedData")
    assert volumes.fallback_records()[str(p)]["status"] == "active"


def test_a_failed_repoint_leaves_no_record(world, monkeypatch):
    link(world.home, DERIVED, world.gone / "DerivedData")
    monkeypatch.setattr(sf, "_repoint", lambda a, b: (_ for _ in ()).throw(OSError(13, "denied")))
    done, _ = sf.switch(config.load())
    assert done == [] and volumes.fallback_records() == {}


def test_a_switching_record_is_resolved_on_the_next_run(world):
    a = link(world.home, DERIVED, fb(DERIVED))                                  # crashed after the repoint
    b = link(world.home, GRADLE, world.gone / "caches")                         # crashed before it
    fb(DERIVED).mkdir(parents=True)
    rec = lambda p, f: {"link_at": str(p), "target": str(world.gone / "x"), "drive": str(world.gone), "fallback": str(f),
                        "status": "switching", "key": "x"}
    sf._save({str(a): rec(a, fb(DERIVED)), str(b): rec(b, fb(GRADLE))})
    raw = sf._reconcile(sf._raw())
    assert raw[str(a)]["status"] == "active" and str(b) not in raw


# --- isolation: nothing outside tmp_path is ever touched -----------------------------------------------------------

def test_a_fallback_base_outside_the_home_folder_acts_on_nothing(world, monkeypatch):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    monkeypatch.setattr(volumes, "fallback_base", lambda: world.tmp / "elsewhere" / "fallback")
    assert "not under the home folder" in sf.inconsistent()
    assert sf.auto_switch(config.load())[0] == [] and os.readlink(p) == str(world.gone / "DerivedData")
    assert sf.switch(config.load())[0] == [] and not (world.tmp / "elsewhere").exists()


def test_the_admit_path_touches_nothing_outside_tmp(world, monkeypatch):
    link(world.home, DERIVED, world.gone / "DerivedData")
    link(world.home, SIMS, world.gone / "Devices")
    monkeypatch.setattr(load, "decisions_path", lambda: world.tmp / "decisions.tsv")
    root = str(world.tmp.resolve())

    def inside(*paths):
        for p in paths:
            if isinstance(p, (str, bytes, os.PathLike)) and not os.path.realpath(os.fsdecode(p)).startswith(root):
                raise AssertionError(f"touched {p!r} outside {root}")

    def guard(real):
        def wrapped(*a, **k):
            inside(*a[:2])
            return real(*a, **k)
        return wrapped

    for mod, name in ((os, "replace"), (os, "symlink"), (os, "unlink"), (shutil, "rmtree")):
        monkeypatch.setattr(mod, name, guard(getattr(mod, name)))
    assert load.volume_refusal("build") == "" and load.volume_refusal("sim") == ""     # switched, inside tmp only
    assert os.readlink(world.home / DERIVED).startswith(root)


def test_the_real_heavy_links_are_unchanged_and_volumes_home_is_not_the_real_home():
    from conftest import REAL_HOME, _REAL_LINKS_AT_START, _read_real_links
    assert _read_real_links() == _REAL_LINKS_AT_START
    assert pathlib.Path.home() != REAL_HOME or volumes.home() != REAL_HOME


# --- round 2: this home only, the admission lock, live targets, old records, interrupted runs ----------------------

def _rec(link, fallback, target, **kw):
    return {"link_at": str(link), "target": str(target), "drive": str(target.parent), "fallback": str(fallback),
            "status": "active", "key": "x", **kw}


def test_records_of_another_home_are_never_touched(world, monkeypatch, capsys):
    other = world.tmp / "otherhome"
    other_fb = other / ".teyla" / "fallback" / "Library" / "DerivedData"
    other_fb.mkdir(parents=True)
    (other_fb / "data").write_text("x")
    other_link = other / "Library" / "DerivedData"
    other_link.parent.mkdir(parents=True)
    other_link.symlink_to(other_fb)
    target = world.gone / "DerivedData"
    target.mkdir(parents=True)
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    retired = _rec(other_link, other_fb, target, status="retired", retired_at=0)
    sf._save({str(other_link): _rec(other_link, other_fb, target),
              str(world.tmp / "gone-fb"): {**retired, "fallback": str(world.tmp / "gone-fb")},
              str(other_fb): retired})
    (world.tmp / "gone-fb").mkdir()
    rows = sf.plan_restore(config.load())
    assert rows and all(r.status == "skip" and "not under this home" in r.reason for r in rows)
    assert sf.restore(config.load())[0] == [] and os.readlink(other_link) == str(other_fb)
    assert sf.collect(config.load(), grace=False) == [] and other_fb.is_dir() and (world.tmp / "gone-fb").is_dir()
    sf.switch(config.load())
    assert os.readlink(other_link) == str(other_fb) and len(sf._raw()) == 3
    assert sf.cmd_fallback(args(restore=True), config.load()) == 0
    assert "not under this home" in capsys.readouterr().out


def test_restore_checks_and_repoints_under_the_guards_admission_lock(world, monkeypatch):
    import contextlib
    p = _switched(world)
    _back(world, monkeypatch)
    held, seen = [], []

    @contextlib.contextmanager
    def fake_lock(*a, **k):
        held.append(1)
        try:
            yield
        finally:
            held.pop()

    real_busy, real_repoint = sf._busy_now, sf._repoint
    monkeypatch.setattr(load, "guard_lock", fake_lock)
    monkeypatch.setattr(sf, "_busy_now", lambda *a, **k: (seen.append(("busy", bool(held))), real_busy(*a, **k))[1])
    monkeypatch.setattr(sf, "_repoint", lambda a, b: (seen.append(("repoint", bool(held))), real_repoint(a, b))[1])
    sf.restore(config.load())
    assert ("repoint", True) in seen and ("busy", True) in seen and ("repoint", False) not in seen
    assert os.readlink(p) == str(world.gone / "DerivedData")


def test_collect_never_deletes_a_folder_a_heavy_path_still_resolves_into(world, monkeypatch):
    p = _switched(world)                                   # the link points at the fallback
    raw = sf._raw()
    rec = raw.pop(str(p))
    sf._save({str(fb(DERIVED)): {**rec, "status": "retired", "retired_at": 0}})   # a stale retire record
    assert volumes.fallback_records() == {}
    assert sf.collect(config.load(), grace=False) == [] and fb(DERIVED).is_dir()
    assert volumes.retired_records() == {} and volumes.fallback_records()[str(p)]["status"] == "active"
    assert os.readlink(p) == str(fb(DERIVED))


def test_a_record_without_status_is_active(world, monkeypatch):
    p = _switched(world)
    raw = sf._raw()
    del raw[str(p)]["status"]
    sf._save(raw)
    _back(world, monkeypatch)
    assert [l.status for l in volumes.links(config.load())] == [volumes.FALLBACK]
    rows = sf.plan_restore(config.load())
    assert rows[0].status == "restore"
    assert len(sf.restore(config.load())[0]) == 1 and os.readlink(p) == str(world.gone / "DerivedData")


def test_a_refused_base_prints_the_reason_and_exits_nonzero(world, monkeypatch, capsys):
    _switched(world)
    monkeypatch.setattr(volumes, "fallback_base", lambda: world.tmp / "elsewhere" / "fallback")
    for a in (args(restore=True), args(restore=True, apply=True), args(purge=True), args(purge=True, apply=True)):
        assert sf.cmd_fallback(a, config.load()) == 2
        out = capsys.readouterr().out
        assert "refused" in out and "not under the home folder" in out and "switching back" not in out


def test_restore_resolves_a_switching_record_by_where_the_link_points(world, monkeypatch):
    p = _switched(world)
    raw = sf._raw()
    raw[str(p)]["status"] = "switching"                      # a run stopped right after the repoint
    sf._save(raw)
    _back(world, monkeypatch)
    rows = sf.plan_restore(config.load())
    assert rows[0].status == "restore"
    assert len(sf.restore(config.load(), rows=rows)[0]) == 1 and os.readlink(p) == str(world.gone / "DerivedData")
    # a switching record whose link still points at the drive is dropped, not restored
    q = link(world.home, GRADLE, world.gone / "caches")
    sf._save({str(q): _rec(q, fb(GRADLE), world.gone / "caches", status="switching")})
    assert sf.plan_restore(config.load())[0].status == "skip"
    sf.restore(config.load())
    assert str(q) not in sf._raw()


def test_a_switch_drops_an_active_record_whose_link_is_back_on_the_drive(world, monkeypatch):
    p = link(world.home, DERIVED, world.gone / "DerivedData")     # an interrupted restore: link back, record left
    fb(DERIVED).mkdir(parents=True)
    sf._save({str(p): _rec(p, fb(DERIVED), world.gone / "DerivedData")})
    done, _ = sf.switch(config.load())
    assert len(done) == 1 and os.readlink(p) == str(fb(DERIVED))
    rec = volumes.fallback_records()[str(p)]
    assert rec["target"] == str(world.gone / "DerivedData") and rec["status"] == "active"


def test_an_interrupted_restore_with_the_drive_back_retires_the_folder(world, monkeypatch):
    p = link(world.home, DERIVED, world.gone / "DerivedData")
    (world.gone / "DerivedData").mkdir(parents=True)
    fb(DERIVED).mkdir(parents=True)
    sf._save({str(p): _rec(p, fb(DERIVED), world.gone / "DerivedData")})
    monkeypatch.setattr(volumes, "attached", lambda v: True)
    sf.collect(config.load()) if volumes.retired_records() else None
    with sf._lock():
        raw = sf._reconcile(sf._raw())
    assert str(p) not in raw and raw[str(fb(DERIVED))]["status"] == "retired"
