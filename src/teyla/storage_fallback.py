"""`teyla storage fallback`: heavy folders on an external drive that is away work on an internal fallback.

The drive is optional. A heavy path (`volumes.HEAVY`) that is a symlink into a drive that is not attached
dangles. With `[storage] when_detached = "fallback"` (the default) Teyla points that link at a folder under
`~/.teyla/fallback/<the same path>`, atomically (a temporary link renamed over the old one), so tools keep
working and nothing ever recreates a real folder on the path. When the drive returns and nothing uses the
path, the link goes back to its original target and the fallback folder is deleted: it holds only data a tool
can build again. `~/.teyla/state/fallback.json` lists every link switched; only those are ever restored,
and only their fallback folders are ever deleted.

    teyla storage fallback                  dry run: each dangling link, and why it can or cannot switch
    teyla storage fallback --apply          switch them
    teyla storage fallback --restore        dry run: each switched link whose drive is back
    teyla storage fallback --restore --apply

A drive in `[storage] volumes_required`, and `when_detached = "refuse"`, keep the old behaviour: refuse.
`teyla load --admit/--wait sim|build` runs the switch and the restore by itself (`auto_switch`, `auto_restore`).
"""
from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import os
import pathlib
import shutil
import sys

from . import storage, storage_offload, volumes

TMUTIL_MARK = ".teyla-excluded"


@dataclasses.dataclass
class Row:
    link_at: str
    names: list[str]
    drive: str
    target: str
    status: str            # switch | skip | restore | busy
    reason: str = ""
    fallback: str = ""
    size: int = 0


class Locked(Exception):
    pass


@contextlib.contextmanager
def _lock():
    """One fallback change at a time; a second one skips instead of waiting."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    p = storage.state_dir("fallback.lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Locked("another `teyla storage fallback` is running")
        yield


def _short(p: str) -> str:
    return volumes._short(p)


def free_gb(path: str | None = None) -> float:
    """Free space on the home volume in GB."""
    return shutil.disk_usage(path or str(volumes.home())).free / 1e9


def _save(rec: dict) -> None:
    p = volumes.fallback_state_path()
    if not rec:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _repoint(link_at: str, target: str) -> None:
    """Atomic: a temporary symlink next to the link, renamed over it. The link is a symlink before and after."""
    tmp = f"{link_at}.teyla-fb-{os.getpid()}"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    os.symlink(target, tmp)
    try:
        os.replace(tmp, link_at)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _exclude_from_backup(base: pathlib.Path) -> None:
    """`tmutil addexclusion` once, best effort and bounded: a failure changes nothing."""
    mark = base / TMUTIL_MARK
    if mark.exists():
        return
    if sys.platform == "darwin" and shutil.which("tmutil"):
        volumes._bounded(["tmutil", "addexclusion", str(base)])
    with contextlib.suppress(OSError):
        mark.write_text("")


def _groups(cfg: dict | None, root: pathlib.Path | None) -> dict[str, list[volumes.Link]]:
    """The dangling heavy links of absent drives, by the symlink that carries them (a parent such as ~/.gradle
    carries two heavy paths)."""
    out: dict[str, list[volumes.Link]] = {}
    for l in volumes.links(cfg, root=root, remember=True):
        if l.status == volumes.DANGLING and l.absent:
            out.setdefault(l.link_at, []).append(l)
    return out


def _fallback_dir(link_at: str, root: pathlib.Path | None) -> str:
    return str(volumes.fallback_base() / os.path.relpath(link_at, str(root or volumes.home())))


def plan_switch(cfg: dict | None = None, root: pathlib.Path | None = None) -> list[Row]:
    rows = []
    for at, ls in _groups(cfg, root).items():
        l = ls[0]
        row = Row(at, [x.name for x in ls], l.volume, os.readlink(at) if os.path.islink(at) else l.target, "switch",
                  fallback=_fallback_dir(at, root))
        if any(x.required for x in ls) or not volumes.fallback_allowed(cfg, l.volume):
            row.status = "skip"
            row.reason = ("the drive is in storage.volumes_required" if any(x.required for x in ls)
                          else 'storage.when_detached is "refuse"')
        rows.append(row)
    return rows


def switch(cfg: dict | None = None, root: pathlib.Path | None = None, rows: list[Row] | None = None) -> tuple[list[Row], str]:
    """Switch every `switch` row. Returns (the rows switched, "" or why nothing was). Raises Locked."""
    rows = plan_switch(cfg, root) if rows is None else rows
    todo = [r for r in rows if r.status == "switch"]
    if not todo:
        return [], ""
    floor = volumes.fallback_min_free_gb(cfg)
    free = free_gb()
    if free < floor:
        return [], (f"the internal disk has {free:.0f} GB free and the fallback needs {floor} GB "
                    f"(storage.fallback_min_free_gb); free some space or attach the drive")
    done: list[Row] = []
    with _lock():
        rec = volumes.fallback_records()
        base = volumes.fallback_base()
        for r in todo:
            if not os.path.islink(r.link_at):
                continue                                      # changed since the plan: leave it alone
            try:
                base.mkdir(parents=True, exist_ok=True)
                _exclude_from_backup(base)
                pathlib.Path(r.fallback).mkdir(parents=True, exist_ok=True)
                for l in _groups(cfg, root).get(r.link_at, []):
                    rest = os.path.relpath(l.path, r.link_at)
                    if rest != ".":
                        os.makedirs(os.path.join(r.fallback, rest), exist_ok=True)
                original = os.path.normpath(os.readlink(r.link_at) if os.path.isabs(os.readlink(r.link_at))
                                            else os.path.join(os.path.dirname(r.link_at), os.readlink(r.link_at)))
                _repoint(r.link_at, r.fallback)
            except OSError as e:
                r.status, r.reason = "skip", f"could not switch: {e.strerror or e}"
                continue
            rec[r.link_at] = {"link_at": r.link_at, "target": original, "drive": r.drive, "fallback": r.fallback,
                              "at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
            _save(rec)
            done.append(r)
    return done, ""


# --- restore -------------------------------------------------------------------------------------------------

def _key(link_at: str, root: pathlib.Path | None) -> str:
    """The in-use check for what lives under `link_at`: the simulator check also asks simctl."""
    r = str(root or volumes.home())
    for name, rel, _k in volumes.HEAVY:
        p = os.path.join(r, rel)
        if (p == link_at or p.startswith(link_at + os.sep)) and name == "iOS simulators":
            return "sim"
    return "x"


def plan_restore(cfg: dict | None = None, root: pathlib.Path | None = None) -> list[Row]:
    rows = []
    for at, rec in volumes.fallback_records().items():
        fb, drive, target = rec.get("fallback", ""), rec.get("drive", ""), rec.get("target", "")
        row = Row(at, [], drive, target, "restore", fallback=fb, size=volumes._du(fb))
        if not volumes.attached(drive):
            row.status, row.reason = "skip", f"{drive} is not attached"
        elif not os.path.exists(target):
            row.status, row.reason = "skip", f"{target} does not exist on the drive"
        else:
            why = storage_offload.busy(_key(at, root))
            if why:
                row.status, row.reason = "busy", why
        rows.append(row)
    return rows


def _under(path: str, base: pathlib.Path) -> bool:
    p = os.path.realpath(path)
    return p.startswith(os.path.realpath(str(base)) + os.sep)


def restore(cfg: dict | None = None, root: pathlib.Path | None = None, rows: list[Row] | None = None) -> tuple[list[Row], list[Row]]:
    """Switch each `restore` row back and delete its fallback folder. Returns (restored, left). Raises Locked."""
    rows = plan_restore(cfg, root) if rows is None else rows
    done, left = [], [r for r in rows if r.status != "restore"]
    with _lock():
        rec = volumes.fallback_records()
        for r in rows:
            if r.status != "restore" or r.link_at not in rec:
                continue
            try:
                cur = os.readlink(r.link_at) if os.path.islink(r.link_at) else ""
                if os.path.normpath(cur) != os.path.normpath(r.fallback):
                    rec.pop(r.link_at, None)                  # the link was changed by hand: stop tracking, delete nothing
                    _save(rec)
                    r.status, r.reason = "skip", "the link no longer points at the fallback; record dropped, nothing deleted"
                    left.append(r)
                    continue
                _repoint(r.link_at, r.target)
            except OSError as e:
                r.status, r.reason = "skip", f"could not switch back: {e.strerror or e}"
                left.append(r)
                continue
            if not os.path.exists(r.link_at):                  # the target went away meanwhile: undo
                with contextlib.suppress(OSError):
                    _repoint(r.link_at, r.fallback)
                r.status, r.reason = "skip", "the target does not resolve; kept the fallback"
                left.append(r)
                continue
            rec.pop(r.link_at, None)
            _save(rec)
            if _under(r.fallback, volumes.fallback_base()) and not os.path.islink(r.fallback):
                shutil.rmtree(r.fallback, ignore_errors=True)
            done.append(r)
    return done, left


# --- called by `teyla load` ------------------------------------------------------------------------------------

def auto_switch(cfg: dict | None = None) -> tuple[list[str], str]:
    """The guard's switch: (one message per drive switched, "" or why the fallback could not be used).
    Never raises."""
    try:
        rows, why = switch(cfg)
    except Locked:
        return [], "another fallback change is running; retry in a moment"
    except Exception as e:
        return [], f"the fallback failed: {e}"
    msgs = []
    for drive in dict.fromkeys(r.drive for r in rows):
        n = sum(len(r.names) for r in rows if r.drive == drive)
        msgs.append(f"teyla guard: {drive} is not attached; {n} path{'' if n == 1 else 's'} now use the internal "
                    f"fallback (~/.teyla/fallback). They switch back when the drive returns.")
    return msgs, why


def auto_restore(cfg: dict | None = None) -> None:
    """Switch records back whose drive is attached again. Cheap without records; silent; never raises."""
    try:
        if not volumes.fallback_state_path().exists() or not volumes.fallback_records():
            return
        if not any(volumes.attached(r.get("drive", "")) for r in volumes.fallback_records().values()):
            return
        restore(cfg)
    except Exception:
        return


# --- the command ---------------------------------------------------------------------------------------------

def _label(r: Row) -> str:
    return f"{_short(r.link_at)}" + (f" ({', '.join(r.names)})" if r.names else "")


def cmd_fallback(args, cfg) -> int:
    apply = bool(getattr(args, "apply", False))
    if getattr(args, "restore", False):
        try:
            rows = plan_restore(cfg)
        except Exception as e:
            print(f"refused: {e}")
            return 2
        if not rows:
            print("nothing is on the internal fallback")
            return 0
        print("restore " + ("(switching back)" if apply else "(dry run: nothing changes; --apply switches back)"))
        for r in rows:
            tail = f"  -> {r.target}, frees {storage.human(r.size)}" if r.status == "restore" else f"  ({r.reason})"
            print(f"  {r.status:7} {_label(r)}{tail}")
        if not apply:
            return 0
        try:
            done, left = restore(cfg, rows=rows)
        except Locked as e:
            print(f"refused: {e}")
            return 2
        for r in done:
            print(f"{_short(r.link_at)}: back on {r.drive}; deleted the fallback folder, {storage.human(r.size)} freed")
        for r in left:
            if r.status != "restore":
                print(f"{_short(r.link_at)}: left on the fallback ({r.reason})")
        return 0
    rows = plan_switch(cfg)
    if not rows:
        if volumes.fallback_records():
            print("every path that needs it is already on the internal fallback; `--restore` lists the way back")
        else:
            print("nothing to switch: no heavy path dangles because its drive is away")
        return 0
    print("fallback " + ("(switching)" if apply else "(dry run: nothing changes; --apply switches)"))
    for r in rows:
        tail = f"  -> {_short(r.fallback)}  (was {r.target})" if r.status == "switch" else f"  ({r.reason})"
        print(f"  {r.status:6} {_label(r)}{tail}")
    if not apply:
        return 0
    try:
        done, why = switch(cfg, rows=rows)
    except Locked as e:
        print(f"refused: {e}")
        return 2
    if why:
        print(f"refused: {why}")
        return 2
    for r in done:
        print(f"{_short(r.link_at)}: switched to {_short(r.fallback)}; it switches back when {r.drive} returns")
    return 0
