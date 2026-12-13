"""External volumes: heavy folders that live on a drive that may not be attached.

Simulators, DerivedData, the Android SDK and the Gradle caches are often moved to an external
drive and left behind as symlinks. When the drive is absent the link dangles, and a tool that sees
"No such file" under it may delete the link and recreate the folder on the internal disk, which
then fills up without a sound. This module finds those links, says which dangle, and names the
drive, so that `teyla storage`, `teyla doctor`, the session-start hook and `teyla load` can report
the absence instead of a failing build discovering it.

It needs no config. A heavy path that is a symlink (or sits under one) is looked at; a plain folder
never is, so a machine with no drive sees no change at all. A link whose target is missing dangles on
any machine; a link whose target is on another device is "on <mount point>". Config only adds to that,
in `~/.teyla/config.toml`:

    [storage]
    volumes          = ["/Volumes/External"]   # also shown in `teyla storage`, attached or not
    volumes_required = ["/Volumes/External"]   # a drive that never leaves: its absence fails `teyla doctor`

An absent drive is a normal state for a laptop that leaves the desk: by default the hook and doctor say so
(exit 0). The drive is optional: with `when_detached = "fallback"` (the default) the first `teyla load --admit
sim|build` (or `teyla storage fallback --apply`) points each dangling link at an internal folder under
`~/.teyla/fallback` (see storage_fallback.py) and switches it back when the drive returns; such a link has the
status `fallback` here. With `when_detached = "refuse"`, or a drive in `volumes_required`, `teyla load --admit
sim|build` refuses instead, for the kinds whose path dangles. This module only reads: it writes
`~/.teyla/volumes.list` (the hook's input) and `~/.teyla/state/volumes.json` (the links it has seen), and only
when there is a link. The fallback state it reads is `~/.teyla/state/fallback.json`.

    [storage]
    when_detached      = "fallback"   # or "refuse": the behaviour before the fallback existed
    fallback_min_free_gb = 30         # never switch to the internal fallback below this much free space
"""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import plistlib
import subprocess
import sys

from . import storage

# (name, path under the home folder, the `teyla load` kinds that cannot start without it).
HEAVY = (
    ("iOS simulators", "Library/Developer/CoreSimulator/Devices", ("sim",)),
    ("Xcode DerivedData", "Library/Developer/Xcode/DerivedData", ("build",)),
    ("Android SDK", "Library/Android/sdk", ("build",)),
    ("Android virtual devices", ".android/avd", ()),
    ("Gradle caches", ".gradle/caches", ("build",)),
    ("Gradle wrapper", ".gradle/wrapper", ("build",)),
)

OK, DANGLING, REPLACED, FALLBACK = "ok", "dangling", "replaced", "fallback"
DO_NOT = "Never mkdir these folders yourself"
DO_NOT_REFUSE = "Do not recreate these paths on the internal disk"
ADVICE_TIMEOUT_S = 8     # `diskutil` hung for minutes behind a system dialog: every macOS-only check is bounded


@dataclasses.dataclass
class Link:
    name: str
    path: str            # the heavy path, as the tools see it
    link_at: str         # the symlink on the way to it (the path itself, or a parent such as ~/.gradle)
    target: str          # where the heavy path points ("" when there is no link any more)
    volume: str          # the drive: its mount point, or the first missing folder when it is absent
    status: str          # ok | dangling | replaced | fallback (the link points at Teyla's internal fallback folder)
    absent: bool = False  # the drive is not there, rather than a target missing on a drive that is
    required: bool = False
    kinds: tuple = ()


def home() -> pathlib.Path:
    return pathlib.Path.home()


def _norm(v: str) -> str:
    return os.path.normpath(os.path.expanduser(v))


def _volume_list(cfg: dict | None, key: str) -> list[str]:
    out: list[str] = []
    for v in storage.conf_list(cfg, key):
        p = _norm(v)
        if os.path.isabs(p) and p != os.sep and p not in out:
            out.append(p)
    return out


def configured(cfg: dict | None = None) -> list[str]:
    """`[storage] volumes` and `volumes_required`: absolute, `~` expanded, no duplicates."""
    return list(dict.fromkeys(_volume_list(cfg, "volumes") + _volume_list(cfg, "volumes_required")))


def required(cfg: dict | None = None) -> list[str]:
    return _volume_list(cfg, "volumes_required")


def _inside(path: str, volume: str) -> bool:
    return path == volume or path.startswith(volume + os.sep)


def _dev(path: str) -> int:
    return os.stat(path).st_dev


def _same_device(a: str, b: str) -> bool:
    try:
        return _dev(a) == _dev(b)
    except OSError:
        return True      # unknown: not external


def mount_point(path: str) -> str:
    """The top of the filesystem `path` is on: climb while the parent has the same device. No `/Volumes`
    is assumed, so it works for /media/<user>/<drive> on Linux as it does for a macOS volume."""
    p = os.path.realpath(path)
    try:
        dev = _dev(p)
        while True:
            parent = os.path.dirname(p)
            if parent == p or _dev(parent) != dev:
                return p
            p = parent
    except OSError:
        return p


def attached(volume: str) -> bool:
    """The volume is there: a folder on a device other than the home folder's. A stub folder an agent made
    on the internal disk by `mkdir -p` through a dangling link is a folder, not a drive."""
    return os.path.isdir(volume) and not _same_device(volume, str(home()))


def _first_link(root: pathlib.Path, rel: str) -> str:
    """The first symlink on the way from `root` down to `root/rel`, itself included ("" when there is none)."""
    p = str(root)
    for part in rel.split("/"):
        p = os.path.join(p, part)
        if os.path.islink(p):
            return p
    return ""


def _target(path: str) -> str:
    """The link's target as written, made absolute, without resolving anything (the drive may be gone)."""
    raw = os.readlink(path)
    return os.path.normpath(raw if os.path.isabs(raw) else os.path.join(os.path.dirname(path), raw))


def _missing_volume(target: str) -> tuple[str, bool]:
    """(the drive a missing target was on, whether the drive itself is gone). The nearest folder that exists
    decides: on another device it is the drive and only the target is missing; on the home device the drive is
    the first folder that does not exist below it."""
    parts = target.split(os.sep)
    for i in range(len(parts), 0, -1):
        cand = os.sep.join(parts[:i]) or os.sep
        if os.path.exists(cand):
            if not _same_device(cand, str(home())):
                return mount_point(cand), False
            nxt = os.sep.join(parts[:i + 1]) if i < len(parts) else target
            return nxt, True
    return target, True


def state_path() -> pathlib.Path:
    return storage.state_dir() / "volumes.json"


# --- the internal fallback (written by storage_fallback.py; only read here) ----------------------------------

def fallback_base() -> pathlib.Path:
    """`~/.teyla/fallback`: the folder the links point into while their drive is away."""
    return storage.state_dir().parent / "fallback"


def fallback_state_path() -> pathlib.Path:
    return storage.state_dir() / "fallback.json"


def _fallback_raw() -> dict:
    try:
        d = json.loads(fallback_state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def fallback_records() -> dict:
    """`{link_at: {link_at, target, drive, fallback, at, status, keep, key}}`: the links Teyla switched and that
    still point at their fallback (status `switching` or `active`). {} when there are none."""
    return {k: v for k, v in _fallback_raw().items() if isinstance(v, dict) and v.get("status", "active") != "retired"}


def retired_records() -> dict:
    """`{fallback folder: record}`: links switched back whose fallback folder is still on disk (`status` retired,
    with `retired_at`). Kept simulators and AVDs wait for `teyla storage fallback --purge --apply`; caches go
    one hour after the switch back."""
    return {k: v for k, v in _fallback_raw().items() if isinstance(v, dict) and v.get("status") == "retired"}


def retired_lines() -> list[str]:
    ls = []
    for folder, r in sorted(retired_records().items()):
        what = "kept: may hold app data" if r.get("keep") else "caches: deleted later"
        ls.append(f"  retired {_short(folder)}  ({storage.human(_du(folder))}; {what})")
    if ls:
        ls = ["internal fallback folders left after the drive came back (`teyla storage fallback --purge` lists them)"] + ls
    return ls


def when_detached(cfg: dict | None = None) -> str:
    """`[storage] when_detached`: "fallback" (default) or "refuse"."""
    return "refuse" if storage.conf_str(cfg, "when_detached", "fallback").strip().lower() == "refuse" else "fallback"


def fallback_min_free_gb(cfg: dict | None = None) -> int:
    return storage.conf_int(cfg, "fallback_min_free_gb", 30)


def fallback_allowed(cfg: dict | None, volume: str) -> bool:
    """The fallback may stand in for `volume`: the setting is on and the drive is not required."""
    return when_detached(cfg) == "fallback" and not any(_inside(volume, r) for r in required(cfg))


def _remembered() -> dict:
    try:
        d = json.loads(state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(rec: dict, before: dict) -> None:
    if rec == before:
        return
    try:
        f = state_path()
        if not rec:
            f.unlink(missing_ok=True)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(rec, indent=1, sort_keys=True))
    except OSError:
        pass


def links(cfg: dict | None = None, root: pathlib.Path | None = None, remember: bool = False) -> list[Link]:
    """Every heavy path that is a symlink to another device or to nothing (or sits under one), with its state.

    A link seen before (`remember=True` keeps a record in `~/.teyla/state/volumes.json`) that is now a plain
    folder while its drive is absent is `replaced`: the failure this module exists to catch, after the fact.
    No symlink on a heavy path and no record: an empty list, after a few `lstat` calls."""
    root = root or home()
    vols, req = configured(cfg), required(cfg)
    seen = _remembered() if remember else {}
    fb = fallback_records()
    out: list[Link] = []
    now: dict = {}
    for name, rel, kinds in HEAVY:
        p = str(root / rel)
        at = _first_link(root, rel)
        if not at:
            v = seen.get(p)
            if v and not attached(v["volume"]):
                out.append(Link(name, p, v.get("link_at", p), "", v["volume"], REPLACED, True,
                                any(_inside(v["volume"], r) for r in req), kinds))
                now[p] = v                        # replaced stays replaced until the link is back or the drive is
            continue
        rest = os.path.relpath(p, at)
        target = _target(at) if rest == "." else os.path.normpath(os.path.join(_target(at), rest))
        rec = fb.get(at)
        if rec and os.path.normpath(_target(at)) == os.path.normpath(rec.get("fallback", "")):
            drive = rec.get("drive", "")
            link = Link(name, p, at, target, drive, FALLBACK, not attached(drive), False, kinds)
            link.required = any(_inside(drive, r) for r in req)
            out.append(link)
            continue
        cfg_vol = next((v for v in vols if _inside(target, v)), "")
        if os.path.exists(p):
            if cfg_vol:
                vol = cfg_vol
            elif _same_device(p, str(home())):
                continue                          # a link that stays on the internal disk is nobody's business
            else:
                vol = mount_point(p)
            link = Link(name, p, at, target, vol, OK, False)
        else:
            vol, gone = _missing_volume(target)
            if cfg_vol:
                vol, gone = cfg_vol, not attached(cfg_vol)
            link = Link(name, p, at, target, vol, DANGLING, gone)
        link.required = any(_inside(link.volume, r) for r in req)
        link.kinds = kinds
        out.append(link)
        now[p] = {"volume": link.volume, "link_at": at}
    if remember:
        _save(now, seen)
    return out


BUILD_DIR_SKIPS = ("Xcode DerivedData", "Android SDK", "Gradle caches", "Gradle wrapper")


def build_dir_problem(path: str, cfg: dict | None = None) -> str:
    """Why `path`, the one folder an opted-in build writes to (`--build-dir`), cannot be used: it is, or sits
    under, a dangling link or a folder of a drive that is not there. "" when it is fine, or when it does not
    exist yet on the internal disk (the build creates it). Reads only; never creates or removes anything."""
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        p = os.path.join(os.getcwd(), p)          # no normpath: `..` after a dangling link must still hit the link
    parts = p.split(os.sep)
    for i in range(2, len(parts) + 1):
        cand = os.sep.join(parts[:i])
        if os.path.islink(cand) and not os.path.exists(cand):
            return f"{_short(cand)} is a link to {_target(cand)}, which is missing"
        if i == 3 and parts[1] == "Volumes":
            if not attached(cand):                  # missing, or a stub folder an agent made on the internal disk
                return f"{cand} is on a drive that is not attached"
        if not os.path.lexists(cand):
            break
    for v in configured(cfg):
        if _inside(p, v) and not attached(v):
            return f"{v} is not attached"
    return ""


SIM_DEVICES = "Library/Developer/CoreSimulator/Devices"
NUEZ = "/Volumes/Nuez"


def _in_build_dir(real: str) -> bool:
    """`real` is, or sits under, a folder named `build` whose parent holds `.git` (a git worktree's or clone's root)."""
    p = real
    while p not in ("", os.sep):
        parent = os.path.dirname(p)
        if os.path.basename(p) == "build" and os.path.lexists(os.path.join(parent, ".git")):
            return True
        p = parent
    return False


def sim_set_problem(path: str, cwd: str | None = None, cfg: dict | None = None) -> str:
    """Why `path`, the device set of a `simctl --set PATH` call, cannot stand in for the default set while a drive
    is away. "" when it can: a real folder on the internal disk, inside a git worktree's `build/` (where a project's
    build-output fallback lives), that is not the default device set and not on a configured drive or
    /Volumes/Nuez. Reads only."""
    if not path:
        return "no --set path"
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    real = os.path.realpath(p)
    default = os.path.join(str(home()), SIM_DEVICES)
    for cand in (os.path.normpath(p), real):
        if _inside(cand, default) or _inside(cand, os.path.realpath(default)):
            return "it is the default device set"
    if any(_inside(r, v) for r in (real, os.path.normpath(p)) for v in ["/Volumes", *configured(cfg)]):
        return "it is on an external drive"
    if not os.path.isdir(real):
        return f"{_short(p)} is not an existing folder"
    if not _in_build_dir(real):
        return "it is not inside a git worktree's build/ folder"
    return ""


def broken(cfg: dict | None = None, kind: str | None = None, root: pathlib.Path | None = None,
           skip: tuple = ()) -> list[Link]:
    """The links whose tool would refill the internal disk, and so block work: dangling ones, and remembered
    ones with nothing at the path any more. A real folder where a link was is a warning, never a block: it is
    also what retiring the drive looks like. With `kind`, only those a `teyla load --kind <kind>` needs."""
    return [l for l in links(cfg, root=root, remember=True)
            if (l.status == DANGLING or (l.status == REPLACED and not os.path.lexists(l.path)))
            and (kind is None or kind in l.kinds) and l.name not in skip]


def volume_rows(cfg: dict | None = None, root: pathlib.Path | None = None) -> list[dict]:
    """One row per drive that is configured or that a heavy path points into: its disk figures when attached,
    and the links into it. Empty when there is nothing to show (no config, no link)."""
    ls = links(cfg, root=root, remember=True)
    names = list(dict.fromkeys(configured(cfg) + [l.volume for l in ls]))
    rows = []
    for v in names:
        mine = [l for l in ls if l.volume == v]
        row = {"volume": v, "attached": attached(v), "links": [dataclasses.asdict(l) for l in mine],
               "fallback_on": fallback_allowed(cfg, v)}
        if row["attached"]:
            try:
                row["disk"] = storage.disk(pathlib.Path(v))
            except OSError:
                row["attached"] = False
        rows.append(row)
    return rows


def external(path: str, cfg: dict | None = None) -> str:
    """The drive `path` is on when it is (or sits under) a symlink to another device, else "": its size is
    not internal usage. A dangling path has no drive to name: "" ."""
    if not os.path.exists(path):
        return ""
    p, linked = path, False
    while p not in ("", os.sep) and not linked:
        linked = os.path.islink(p)
        p = os.path.dirname(p)
    if not linked:
        return ""
    real = os.path.realpath(path)
    vol = next((v for v in configured(cfg) if _inside(real, v)), "")
    if vol:
        return vol
    return "" if _same_device(path, str(home())) else mount_point(path)


def _short(p: str) -> str:
    return p.replace(str(home()), "~", 1)


def render(rows: list[dict]) -> list[str]:
    """The `disk` lines and the link table of `teyla storage`."""
    L = []
    for r in rows:
        n = len(r["links"])
        if r["attached"]:
            d = r["disk"]
            L.append(f"disk    {r['volume']}  {storage.human(d['free'])} free of {storage.human(d['total'])} ({d['free_fraction']:.0%})")
        else:
            fbn = sum(1 for l in r["links"] if l["status"] == FALLBACK)
            if fbn and fbn == n:
                L.append(f"disk    {r['volume']}  not attached — {n} path(s) use the internal fallback until it returns")
            else:
                L.append(f"disk    {r['volume']}  not attached — {n} path(s) point into it; {_advice_line(r)}")
    if any(r["links"] for r in rows):
        L.append("")
        L.append("paths on external volumes (their size is not internal usage)")
        for r in rows:
            for l in r["links"]:
                what = {OK: "ok", DANGLING: "DANGLING", REPLACED: "REPLACED", FALLBACK: "fallback"}[l["status"]]
                to = f" -> {l['target']}" if l["target"] else "  (was a link; now a folder or missing)"
                if l["status"] == FALLBACK:
                    to += f"  (internal, {storage.human(_du(l['target']))})"
                L.append(f"  {what:8} {_short(l['path'])}{to}  [on {r['volume']}]")
    return L


def _du(path: str) -> int:
    """Bytes under `path` (the fallback folder), never following links. 0 on any error."""
    total = 0
    try:
        for dp, _dn, fn in os.walk(path):
            for f in fn:
                try:
                    total += os.lstat(os.path.join(dp, f)).st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _advice_line(row: dict) -> str:
    """What to tell an agent about dangling paths: the fallback switches them (or, when it is off, refuse)."""
    if any(l["status"] == DANGLING and not l["required"] for l in row["links"]) and row.get("fallback_on", False):
        return ("the next build or `teyla storage fallback --apply` switches them to the internal fallback; "
                + DO_NOT.lower() + ": Teyla does the switch")
    return DO_NOT_REFUSE.lower()


def _bounded(cmd: list[str], secs: float = ADVICE_TIMEOUT_S) -> str | None:
    """Stdout of `cmd`, or None on any failure or after `secs`. The child is killed and not waited for: a
    `diskutil` stuck behind a system dialog does not answer a kill either."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=secs)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        return None
    return out.decode("utf-8", "replace") if proc.returncode == 0 else None


def advice(volume: str) -> list[str]:
    """macOS-only hints for an attached drive, each bounded to `ADVICE_TIMEOUT_S`; nothing elsewhere or on any
    failure. Ownership off makes files written by one user unreadable to another; Spotlight indexing a
    drive of build output slows it for nothing."""
    if sys.platform != "darwin":
        return []
    out = []
    raw = _bounded(["diskutil", "info", "-plist", volume])
    if raw:
        try:
            if plistlib.loads(raw.encode()).get("GlobalPermissionsEnabled") is False:
                out.append(f"ownership is off on {volume}: run `sudo diskutil enableOwnership {volume}` yourself, "
                           f"then `sudo chown` the volume root to your user (Teyla never runs sudo)")
        except (ValueError, plistlib.InvalidFileException):
            pass
    raw = _bounded(["mdutil", "-s", volume])
    if raw and "Indexing enabled" in raw:
        out.append(f"Spotlight indexes {volume}: `sudo mdutil -i off {volume}` (it only slows a drive of build output)")
    return out


def _plural(n: int) -> str:
    return f"{n} path" + ("" if n == 1 else "s")


def problems(cfg: dict | None = None, root: pathlib.Path | None = None, with_advice: bool = False) -> list[dict]:
    """Doctor rows. An absent drive is a normal state: one INFO note per drive (exit 0), unless the drive is
    in `volumes_required`, then one FIX per path. A target missing on an attached drive, and a path replaced
    by a folder while its drive is away, are WARN (FIX when required). Nothing when there is nothing to say."""
    out = []
    for r in volume_rows(cfg, root):
        ls = [Link(**{k: (tuple(v) if k == "kinds" else v) for k, v in l.items()}) for l in r["links"]]
        fbs = [l for l in ls if l.status == FALLBACK]
        bad = [l for l in ls if l.status not in (OK, FALLBACK)]
        for l in bad:
            if l.status == REPLACED:
                out.append({"level": "FIX" if l.required else "WARN", "name": "storage:link",
                            "detail": f"{_short(l.path)} was a link into {l.volume} and is now a folder or missing: it fills the "
                                      "internal disk",
                            "fix": f"attach {l.volume}, move the data back and restore the link; if you no longer use the "
                                   f"drive, delete {_short(str(storage.state_dir() / 'volumes.json'))} to stop watching"})
            elif not l.absent:
                out.append({"level": "FIX" if l.required else "WARN", "name": "storage:link",
                            "detail": f"{_short(l.path)} -> {l.target} dangles: {l.volume} is attached but the target is missing",
                            "fix": f"restore the target; {DO_NOT_REFUSE.lower()}: {_short(l.path)}"})
            elif l.required:
                out.append({"level": "FIX", "name": "storage:link",
                            "detail": f"{_short(l.path)} -> {l.target} dangles: {l.volume} is required and not attached",
                            "fix": f"attach {l.volume}; {DO_NOT_REFUSE.lower()}: {_short(l.path)}"})
        loose = [l for l in bad if l.absent and l.status == DANGLING and not l.required]
        is_required = r["volume"] in required(cfg)
        if loose or (not r["attached"] and not r["links"] and not is_required):
            if loose and r["fallback_on"]:
                out.append({"level": "INFO", "name": "storage:volume",
                            "detail": f"{r['volume']} is not attached; {_plural(len(loose))} point into it",
                            "fix": "the next build or `teyla storage fallback --apply` switches them to the internal "
                                   f"fallback. {DO_NOT}: Teyla does the switch"})
            else:
                out.append({"level": "INFO", "name": "storage:volume",
                            "detail": f"{r['volume']} is not attached"
                                      + (f"; {_plural(len(loose))} point into it. {DO_NOT_REFUSE}" if loose else ""),
                            "fix": (f"attach {r['volume']} when you are at the desk; builds that need these paths are refused until then"
                                    if loose else None)})
        if fbs:
            size = storage.human(sum(_du(l.target) for l in fbs))
            if r["attached"]:
                out.append({"level": "INFO", "name": "storage:fallback",
                            "detail": f"{r['volume']} is back; {_plural(len(fbs))} still use the internal fallback ({size})",
                            "fix": "the next idle build, or `teyla storage fallback --restore --apply`, switches them back"})
            else:
                out.append({"level": "INFO", "name": "storage:fallback",
                            "detail": f"{r['volume']} is not attached; {_plural(len(fbs))} use the internal fallback ({size})",
                            "fix": "they switch back when the drive returns"})
        if not r["attached"] and not r["links"] and is_required:
            out.append({"level": "FIX", "name": "storage:volume",
                        "detail": f"{r['volume']} is required and not attached",
                        "fix": f"attach {r['volume']}; {DO_NOT_REFUSE.lower()}"})
        elif r["attached"] and r["links"] and not bad and not fbs:
            out.append({"level": "OK", "name": "storage:volume",
                        "detail": f"{r['volume']} attached, {_plural(len(ls))} point into it", "fix": None})
        if with_advice and r["attached"] and r["links"]:
            out += [{"level": "INFO", "name": "storage:volume-advice", "detail": a, "fix": None} for a in advice(r["volume"])]
    ret = retired_records()
    if ret:
        out.append({"level": "INFO", "name": "storage:fallback",
                    "detail": f"{_plural(len(ret))} of internal fallback left after the drive came back "
                              f"({storage.human(sum(_du(f) for f in ret))})",
                    "fix": "`teyla storage fallback --purge` lists them; `--purge --apply` deletes them"})
    return out


def refusal(kind: str, cfg: dict | None = None, root: pathlib.Path | None = None,
            build_dir: str | None = None, sim_set: str | None = None, cwd: str | None = None) -> str:
    """The message that refuses `teyla load --admit <kind>`, or "" when the paths that kind needs are fine.
    `build_dir` (`--build-dir`, kind build only): the build writes only there, so DerivedData, the Android SDK
    and the Gradle links are not needed; the folder itself must not be on a missing drive.
    `sim_set` (the `simctl --set` path, kind sim only): a private device set that passes `sim_set_problem` does
    not need the default devices link, so that link alone no longer refuses; `cwd` resolves a relative path."""
    opt = bool(build_dir) and kind == "build"
    private = bool(sim_set) and kind == "sim" and not sim_set_problem(sim_set, cwd, cfg)
    if opt:
        why = build_dir_problem(build_dir, cfg)
        if why:
            return (f"teyla guard: build refused — --build-dir {build_dir}: {why}.\n"
                    f"{DO_NOT_REFUSE}. Pick a folder on the internal disk or attach the drive.")
    bad = broken(cfg, kind, root, BUILD_DIR_SKIPS if opt else (("iOS simulators",) if private else ()))
    if not bad:
        return ""
    vols = sorted({l.volume for l in bad})
    lines = [f"teyla guard: {kind} refused — {', '.join(vols)} is not available and {_plural(len(bad))} this needs "
             f"point into it: {', '.join(_short(l.path) for l in bad)}.",
             f"{DO_NOT_REFUSE}: the build would refill it. Attach the drive and retry."]
    lines.append("Not using the drive any more: replace each link with a real folder yourself "
                 "(and remove the drive from [storage] volumes if you listed it).")
    if kind == "sim":
        lines.append("A private device set is allowed: xcrun simctl --set <worktree>/build/<dir> ... "
                     "(a real folder inside a git worktree's build/, not under the drive).")
    if kind == "build":
        lines.append("A build that writes only to one folder (xcodebuild -derivedDataPath, swift build, swift test) "
                     "passes it: teyla load --kind build --build-dir <folder>.")
    return "\n".join(lines)


def hook_file() -> pathlib.Path:
    return storage.state_dir().parent / "volumes.list"


def write_hook_file(cfg: dict | None = None, root: pathlib.Path | None = None) -> None:
    """`~/.teyla/volumes.list` for the session-start hook: `<volume><TAB><path><TAB>dangling|replaced|fallback`
    for each path whose drive is absent (`fallback`: the path works, on the internal fallback). The hook tests the path itself, live, so a stale file never reports a drive that
    is back. The file is removed when there is nothing to say. Never raises."""
    try:
        f = hook_file()
        rows = [l for l in links(cfg, root=root, remember=True) if l.absent and l.status != OK]  # fallback rows too
        if not rows:
            f.unlink(missing_ok=True)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        def state(l: Link) -> str:
            if l.status == DANGLING and not l.required and fallback_allowed(cfg, l.volume):
                return "switchable"          # the next build switches it to the internal fallback
            return l.status
        f.write_text("".join(f"{l.volume}\t{l.path}\t{state(l)}\n" for l in rows))
    except OSError:
        pass
