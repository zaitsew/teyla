"""`teyla storage fallback`: an external drive is optional, an internal folder stands in while it is away.

Nothing touches a real drive or the real HOME. A drive is a folder under tmp_path whose device number is faked
(`volumes._dev`); an absent drive is a path that does not exist. Examples use `/Volumes/External`.
"""
from __future__ import annotations

import argparse
import os
import pathlib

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


def test_restore_switches_back_deletes_the_fallback_and_drops_the_record(world, monkeypatch):
    p = _switched(world)
    other = link(world.home, GRADLE, world.drive / "caches")                    # never recorded: never touched
    (world.drive / "caches").mkdir()
    target = world.gone / "DerivedData"
    target.mkdir(parents=True)                                                   # the drive is back
    monkeypatch.setattr(volumes, "attached", lambda v: v == str(world.gone))
    done, left = sf.restore(config.load())
    assert [r.link_at for r in done] == [str(p)] and left == []
    assert os.readlink(p) == str(target) and p.is_symlink()
    assert not fb(DERIVED).exists() and volumes.fallback_records() == {}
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
    assert "freed" in capsys.readouterr().out and not fb(DERIVED).exists()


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
    assert os.readlink(p) == str(world.gone / "DerivedData") and not fb(DERIVED).exists()
    monkeypatch.setattr(sf, "restore", lambda *a, **k: 1 / 0)
    sf.auto_restore(config.load())                                               # swallows the failure


def test_the_subcommand_and_config_defaults_exist():
    assert config.DEFAULTS["storage"]["when_detached"] == "fallback"
    assert config.DEFAULTS["storage"]["fallback_min_free_gb"] == 30
    from teyla import cli
    ns = cli.build_parser().parse_args(["storage", "fallback", "--restore", "--apply"])
    assert ns.action == "fallback" and ns.restore and ns.apply
