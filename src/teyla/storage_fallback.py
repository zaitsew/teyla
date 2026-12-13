"""`teyla storage fallback`: heavy folders on an external drive that is away work on an internal fallback.

The drive is optional. A heavy path (`volumes.HEAVY`) that is a symlink into a drive that is not attached
dangles. With `[storage] when_detached = "fallback"` (the default) Teyla points that link at a folder under
`~/.teyla/fallback/<the same path>`, atomically (a temporary link renamed over the old one), so tools keep
working and nothing ever recreates a real folder on the path. When the drive returns and nothing uses the
path, the link goes back to its original target. The fallback folder is kept (`retired`): caches go an hour later,
simulators and AVDs only with `--purge --apply`, since they can hold data nothing can rebuild.
`~/.teyla/state/fallback.json` lists every link switched; only those are ever restored,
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
import time

from . import storage, storage_offload, volumes

TMUTIL_MARK = ".teyla-excluded"
RETIRE_GRACE_S = 3600        # a cache fallback is deleted at least this long after its link went back to the drive
KEEP_NAMES = ("iOS simulators", "Android virtual devices")     # may hold data that exists nowhere else


@dataclasses.dataclass
class Row:
    link_at: str
    names: list[str]
    drive: str
    target: str
    status: str            # switch | skip | restore | busy | purge
    reason: str = ""
    fallback: str = ""
    size: int = 0
    keep: bool = False
    key: str = "x"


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


def inconsistent(root: pathlib.Path | None = None) -> str:
    """"" when the fallback folder sits under the home folder the links live in; else why nothing may act. A
    fallback base outside that home (a test's faked Teyla home beside the real links, 2026-12-13) is a bug."""
    home = os.path.realpath(str(root or volumes.home()))
    base = os.path.realpath(str(volumes.fallback_base()))
    if base == home or base.startswith(home.rstrip(os.sep) + os.sep):
        return ""
    return f"the fallback folder {base} is not under the home folder {home}; nothing was changed"


def _now() -> float:
    return time.time()


def _save(raw: dict) -> None:
    """Write the whole state: link records keyed by link, retired folders keyed by folder."""
    p = volumes.fallback_state_path()
    if not raw:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _raw() -> dict:
    return volumes._fallback_raw()


def _in_fallback(path: str) -> bool:
    base = os.path.realpath(str(volumes.fallback_base()))
    return os.path.realpath(path) == base or os.path.realpath(path).startswith(base + os.sep) \
        or os.path.normpath(path).startswith(os.path.normpath(str(volumes.fallback_base())) + os.sep)


def _abs_target(link_at: str) -> str:
    raw = os.readlink(link_at)
    return os.path.normpath(raw if os.path.isabs(raw) else os.path.join(os.path.dirname(link_at), raw))


def _status(rec: dict) -> str:
    """A record written before `status` existed is `active`."""
    return rec.get("status") or "active"


def _under(path: str, base: str) -> bool:
    p, b = os.path.normpath(path), os.path.normpath(base)
    return p == b or p.startswith(b.rstrip(os.sep) + os.sep)


def _real_leaf(path: str) -> str:
    """The path with its folder resolved and the leaf (maybe a symlink) kept."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def foreign(rec: dict, key: str = "", root: pathlib.Path | None = None) -> str:
    """"" when the record belongs to this home; else why it is skipped. A state file can name links of another
    home (a test's, a moved account): those are never touched. The link must be under the current home, the
    fallback folder under `fallback_base()`, and that base under the same home."""
    home = os.path.realpath(str(root or volumes.home()))
    base = os.path.realpath(str(volumes.fallback_base()))
    link_at = rec.get("link_at") or key
    if not _under(_real_leaf(link_at), home):
        return f"{_short(link_at)} is not under this home folder ({home}); left untouched"
    if not _under(base, home):
        return f"the fallback folder {base} is not under the home folder {home}; nothing was changed"
    if not _under(os.path.realpath(rec.get("fallback", "")), base):
        return f"{rec.get('fallback', '')} is not under {base}; left untouched"
    return ""


def _points_at(link_at: str, target: str) -> bool:
    try:
        return os.path.islink(link_at) and os.path.normpath(_abs_target(link_at)) == os.path.normpath(target)
    except OSError:
        return False


def _effective(key: str, rec: dict) -> str:
    """What a record means by where its link points now: `active` (at the fallback, or a `switching` one that got
    that far), `back` (at the drive target: a switch that never happened, or a restore that stopped), or `other`."""
    if _points_at(key, rec.get("fallback", "")):
        return "active"
    if _points_at(key, rec.get("target", "")):
        return "back"
    return "other"


def _reconcile(raw: dict) -> dict:
    """Make the records say what the links say. Call it under the lock; records of another home stay as they are.
    `switching` at the fallback becomes `active`, at the drive it is dropped. `active` whose link already points
    back at the drive target (a restore that stopped before it retired the folder) is dropped, and its fallback
    folder becomes `retired` when the drive is attached (nothing else would ever delete it)."""
    for k, r in list(raw.items()):
        if not isinstance(r, dict) or _status(r) == "retired" or foreign(r, k):
            continue
        eff = _effective(k, r)
        if _status(r) == "switching":
            if eff == "active":
                r["status"] = "active"
            else:
                raw.pop(k)
        elif eff == "back":
            raw.pop(k)
            if volumes.attached(r.get("drive", "")) and r.get("fallback"):
                raw[r["fallback"]] = {**r, "status": "retired", "retired_at": _now()}
    return raw


def _busy_now(key: str, cfg: dict | None = None) -> str:
    """Why the paths of `key` may be in use: the process check, then an admission the guard let in within its
    settle window (`load.read_lease`, `guard.settle_s`) whose work may not have started a process yet."""
    why = storage_offload.busy(key)
    if why:
        return why
    return _recent_admission(cfg)


def _recent_admission(cfg: dict | None = None) -> str:
    try:
        from . import load
        lease = load.read_lease()
        settle = load.settle_s(load.guard_conf(cfg))
        if lease is not None and settle > 0 and 0 <= _now() - lease.ts < settle:
            return f"the guard let a {lease.kind} in {int(_now() - lease.ts)} s ago (settle window {settle:g} s)"
    except Exception:
        return ""
    return ""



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


def plan_switch(cfg: dict | None = None, root: pathlib.Path | None = None, only: list[Row] | None = None) -> list[Row]:
    """The links that can switch now. `only` (an earlier dry-run listing) narrows it to those links."""
    rows = []
    for at, ls in _groups(cfg, root).items():
        if only is not None and at not in {o.link_at for o in only}:
            continue
        l = ls[0]
        row = Row(at, [x.name for x in ls], l.volume, os.readlink(at) if os.path.islink(at) else l.target, "switch",
                  fallback=_fallback_dir(at, root), keep=any(x.name in KEEP_NAMES for x in ls),
                  key="sim" if any(x.name == "iOS simulators" for x in ls) else "x")
        if any(x.required for x in ls) or not volumes.fallback_allowed(cfg, l.volume):
            row.status = "skip"
            row.reason = ("the drive is in storage.volumes_required" if any(x.required for x in ls)
                          else 'storage.when_detached is "refuse"')
        rows.append(row)
    return rows


def switch(cfg: dict | None = None, root: pathlib.Path | None = None, rows: list[Row] | None = None) -> tuple[list[Row], str]:
    """Switch the dangling links of absent drives. The plan is made again under the lock: `rows` (a dry-run
    listing) only narrows it, so a link another run switched meanwhile is never touched twice and a fallback
    is never recorded as an original target. Returns (the rows switched, "" or why nothing was). Raises Locked."""
    if not any(r.status == "switch" for r in plan_switch(cfg, root, only=rows)):
        return [], ""
    bad = inconsistent(root)
    if bad:
        return [], bad
    floor = volumes.fallback_min_free_gb(cfg)
    free = free_gb()
    if free < floor:
        return [], (f"the internal disk has {free:.0f} GB free and the fallback needs {floor} GB "
                    f"(storage.fallback_min_free_gb); free some space or attach the drive")
    done: list[Row] = []
    with _lock():
        raw = _reconcile(_raw())
        _save(raw)
        base = volumes.fallback_base()
        for r in plan_switch(cfg, root, only=rows):               # re-read under the lock
            if r.status != "switch" or r.link_at in raw:
                continue
            try:
                if not os.path.islink(r.link_at) or _in_fallback(_abs_target(r.link_at)):
                    continue
                original = _abs_target(r.link_at)
                base.mkdir(parents=True, exist_ok=True)
                _exclude_from_backup(base)
                pathlib.Path(r.fallback).mkdir(parents=True, exist_ok=True)
                for l in _groups(cfg, root).get(r.link_at, []):
                    rest = os.path.relpath(l.path, r.link_at)
                    if rest != ".":
                        os.makedirs(os.path.join(r.fallback, rest), exist_ok=True)
                raw[r.link_at] = {"link_at": r.link_at, "target": original, "drive": r.drive, "fallback": r.fallback,
                                  "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                                  "status": "switching", "keep": r.keep, "key": r.key}
                _save(raw)                                         # the record first, then the repoint
                _repoint(r.link_at, r.fallback)
            except OSError as e:
                raw.pop(r.link_at, None)
                _save(raw)
                r.status, r.reason = "skip", f"could not switch: {e.strerror or e}"
                continue
            raw[r.link_at]["status"] = "active"
            _save(raw)
            done.append(r)
    return done, ""


# --- restore -------------------------------------------------------------------------------------------------

def _key(link_at: str, root: pathlib.Path | None = None) -> str:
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
        row = Row(at, [], drive, target, "restore", fallback=fb, size=volumes._du(fb), keep=bool(rec.get("keep")))
        eff = _effective(at, rec)
        if foreign(rec, at, root):
            row.status, row.reason = "skip", foreign(rec, at, root)
        elif _status(rec) == "switching" and eff != "active":
            row.status, row.reason = "skip", "an unfinished switch that never repointed the link; the record is dropped on the next run"
        elif eff == "back":
            row.status, row.reason = "skip", "the link already points back at the drive; the record is dropped on the next run"
        elif not volumes.attached(drive):
            row.status, row.reason = "skip", f"{drive} is not attached"
        elif not os.path.exists(target):
            row.status, row.reason = "skip", f"{target} does not exist on the drive"
        else:
            why = _busy_now(rec.get("key") or _key(at, root), cfg)
            if why:
                row.status, row.reason = "busy", why
        rows.append(row)
    return rows


def restore(cfg: dict | None = None, root: pathlib.Path | None = None, rows: list[Row] | None = None) -> tuple[list[Row], list[Row]]:
    """Switch each `restore` row back to its drive. The fallback folder is not deleted here: the record becomes
    `retired` (see `collect`). The in-use check runs again under the lock, right before each repoint.
    Returns (restored, left). Raises Locked."""
    rows = plan_restore(cfg, root) if rows is None else rows
    done, left = [], [r for r in rows if r.status != "restore"]
    if not any(r.status == "restore" for r in rows):
        if rows:
            with _lock():                                    # stale records are resolved on every pass
                before = _raw()
                after = _reconcile(json.loads(json.dumps(before)))
                if after != before:
                    _save(after)
        return done, left
    from . import load
    with _lock():
        raw = _reconcile(_raw())
        _save(raw)
        for r in rows:
            rec = raw.get(r.link_at)
            if r.status != "restore" or not rec or _status(rec) != "active":
                continue
            why = foreign(rec, r.link_at, root)
            if why:
                r.status, r.reason = "skip", why
                left.append(r)
                continue
            with load.guard_lock():              # the admission lock: an admission and this repoint cannot interleave
                why = _busy_now(rec.get("key") or _key(r.link_at, root), cfg)
                if not why:
                    ok = _restore_one(r, rec, raw, left)
                    if ok:
                        done.append(r)
                    continue
            r.status, r.reason = "busy", why
            left.append(r)
    return done, left


def _restore_one(r: Row, rec: dict, raw: dict, left: list[Row]) -> bool:
    """The repoint, under both locks. True when the link is back on the drive; else the row is in `left`."""
    try:
        cur = _abs_target(r.link_at) if os.path.islink(r.link_at) else ""
        if os.path.normpath(cur) != os.path.normpath(r.fallback):
            raw.pop(r.link_at, None)                          # the link was changed by hand: stop tracking, delete nothing
            _save(raw)
            r.status, r.reason = "skip", "the link no longer points at the fallback; record dropped, nothing deleted"
            left.append(r)
            return False
        _repoint(r.link_at, r.target)
    except OSError as e:
        r.status, r.reason = "skip", f"could not switch back: {e.strerror or e}"
        left.append(r)
        return False
    if not os.path.exists(r.link_at):                          # the target went away meanwhile: undo
        with contextlib.suppress(OSError):
            _repoint(r.link_at, r.fallback)
        r.status, r.reason = "skip", "the target does not resolve; kept the fallback"
        left.append(r)
        return False
    raw.pop(r.link_at, None)
    raw[r.fallback] = {**rec, "status": "retired", "retired_at": _now()}
    _save(raw)
    return True


def _retired_rows(grace: bool) -> list[Row]:
    rows = []
    for folder, rec in volumes.retired_records().items():
        row = Row(rec.get("link_at", ""), [], rec.get("drive", ""), rec.get("target", ""), "purge", fallback=folder,
                  size=volumes._du(folder), keep=bool(rec.get("keep")))
        age = _now() - float(rec.get("retired_at") or 0)
        if foreign(rec, rec.get("link_at") or folder):
            row.status, row.reason = "skip", foreign(rec, rec.get("link_at") or folder)
        elif grace and row.keep:
            row.status, row.reason = "skip", "may hold app data: only `teyla storage fallback --purge --apply` deletes it"
        elif grace and age < RETIRE_GRACE_S:
            row.status, row.reason = "skip", f"retired {int(age // 60)} min ago; deleted after {RETIRE_GRACE_S // 60} min"
        rows.append(row)
    return rows


def _resolves_into(folder: str, root: pathlib.Path | None = None) -> bool:
    """One of the six heavy paths of this home resolves into `folder`: a build can be using it."""
    home = str(root or volumes.home())
    return any(_under(os.path.realpath(os.path.join(home, rel)), os.path.realpath(folder)) for _n, rel, _k in volumes.HEAVY)


def collect(cfg: dict | None = None, grace: bool = True) -> list[Row]:
    """Delete retired fallback folders. Automatic passes (`grace`) delete caches only, at least `RETIRE_GRACE_S`
    after the repoint, when nothing uses them and the guard let nothing in recently; `--purge --apply` (grace
    False) deletes everything retired, except what is in use. A folder a heavy path still resolves into is
    never deleted: its record becomes `active` again. Records of another home are skipped. Raises Locked."""
    if not volumes.retired_records():
        return []
    from . import load
    done: list[Row] = []
    with _lock():
        raw = _reconcile(_raw())
        live = {os.path.normpath(r.get("fallback", "")) for r in raw.values() if _status(r) != "retired"}
        for r in _retired_rows(grace):
            rec = raw.get(r.fallback)
            if r.status != "purge" or not rec:
                continue
            if _resolves_into(r.fallback):                    # a link points into it after all: it is live again
                raw.pop(r.fallback, None)
                if rec.get("link_at"):
                    raw[rec["link_at"]] = {k: v for k, v in rec.items() if k != "retired_at"} | {"status": "active"}
                _save(raw)
                continue
            if os.path.normpath(r.fallback) in live or os.path.islink(r.fallback):
                continue
            with load.guard_lock():
                if _busy_now(rec.get("key") or _key(rec.get("link_at", "")), cfg):
                    continue
                shutil.rmtree(r.fallback, ignore_errors=True)
            raw.pop(r.fallback, None)
            _save(raw)
            done.append(r)
    return done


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
    """Switch records back whose drive is attached again, then delete cache fallbacks that are old enough.
    Cheap without a state file; silent; never raises."""
    try:
        if not volumes.fallback_state_path().exists():
            return
        recs = volumes.fallback_records()
        if any(volumes.attached(r.get("drive", "")) for r in recs.values()):
            restore(cfg)
        collect(cfg)
    except Exception:
        return


# --- the command ---------------------------------------------------------------------------------------------

def _label(r: Row) -> str:
    return f"{_short(r.link_at)}" + (f" ({', '.join(r.names)})" if r.names else "")


def _cmd_purge(apply: bool) -> int:
    bad = inconsistent()
    if bad:
        print(f"refused: {bad}")
        return 2
    rows = _retired_rows(grace=False)
    if not rows:
        print("no internal fallback folder is waiting")
        return 0
    print("purge " + ("(deleting)" if apply else "(dry run: nothing is deleted; --purge --apply deletes)"))
    for r in rows:
        print(f"  {'kept' if r.keep else 'cache':5} {_short(r.fallback)}  {storage.human(r.size)}"
              + ("  (may hold app data)" if r.keep else ""))
    if not apply:
        return 0
    try:
        done = collect(grace=False)
    except Locked as e:
        print(f"refused: {e}")
        return 2
    for r in done:
        print(f"{_short(r.fallback)}: deleted, {storage.human(r.size)} freed")
    for r in rows:
        if r not in done and os.path.exists(r.fallback):
            print(f"{_short(r.fallback)}: left (in use)")
    return 0


def cmd_fallback(args, cfg) -> int:
    apply = bool(getattr(args, "apply", False))
    if getattr(args, "purge", False):
        return _cmd_purge(apply)
    if getattr(args, "restore", False):
        bad = inconsistent()
        if bad:
            print(f"refused: {bad}")
            return 2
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
            tail = (f"  -> {r.target}; the fallback ({storage.human(r.size)}) is "
                    + ("kept until --purge" if r.keep else "deleted an hour later")) if r.status == "restore" else f"  ({r.reason})"
            print(f"  {r.status:7} {_label(r)}{tail}")
        if not apply:
            return 0
        try:
            done, left = restore(cfg, rows=rows)
        except Locked as e:
            print(f"refused: {e}")
            return 2
        for r in done:
            print(f"{_short(r.link_at)}: back on {r.drive}; fallback folder {storage.human(r.size)} "
                  + ("kept (`teyla storage fallback --purge` lists it)" if r.keep else "deleted in an hour"))
        for r in left:
            if r.status != "restore":
                print(f"{_short(r.link_at)}: left on the fallback ({r.reason})")
        return 0
    rows = plan_switch(cfg)
    if not rows:
        if volumes.fallback_records() or volumes.retired_records():
            print("every path that needs it is already on the internal fallback; `--restore` lists the way back")
            for l in volumes.retired_lines():
                print(l)
        else:
            print("nothing to switch: no heavy path dangles because its drive is away")
        return 0
    print("fallback " + ("(switching)" if apply else "(dry run: nothing changes; --apply switches)"))
    for r in rows:
        tail = f"  -> {_short(r.fallback)}  (was {r.target})" if r.status == "switch" else f"  ({r.reason})"
        print(f"  {r.status:6} {_label(r)}{tail}")
    for l in volumes.retired_lines():
        print(l)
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
