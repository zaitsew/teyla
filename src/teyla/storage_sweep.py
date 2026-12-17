"""`teyla storage sweep` — the disk space agent work leaves behind in places no repo owns.

    teyla storage sweep [--dry] [--json] [--quiet]     everything below
    teyla storage sweep --temp                          only the temp build output (hourly)

`teyla storage clean` covers finished worktrees and build output inside repos; `storage sims`
covers idle simulators. This sweeps the rest, each category with its own age and process check
(no global "is anything building" gate: agents build around the clock):

- temp builds      Xcode DerivedData and .xcresult folders in /tmp, $TMPDIR and session scratchpads
                   idle >= sweep_temp_hours (24); only the parts Xcode wrote go, never anything
                   inside a git checkout, and no mount point is entered. Under sweep_urgent_free_gb (20)
                   free, 2 hours is enough. SwiftPM's own clones (SourcePackages/checkouts, repositories)
                   do not count as a checkout or as key files once git says every checkout is clean.
- temp dirs        `tmp.XXXXXXXXXX` (mktemp -d), `*-verify*` and `testflight-XXXXXXXX` (an upload script's
                   mkdtemp) folders, with their sibling `<name>.log`, directly
                   in /tmp and $TMPDIR, and pytest runs (`pytest-of-<user>/pytest-<N>`) but the newest 3;
                   same idle rule as temp builds, plus no open file (`lsof +D`). Never a mount point (or a
                   folder holding one), a git checkout (a pytest run may hold test repos), an edited Swift
                   package checkout, or a tree with .pem/.key/.p8/.p12 files
- instruments traces  `instruments*.ktrace` files (what DTServiceHub writes for `xctrace record`) and orphan
                   `*.trace` bundles directly in /tmp and $TMPDIR. A file goes when no process holds it
                   open (`lsof`), or when it is open and idle >= 30 min but no xctrace or DTServiceHub runs;
                   never one a live xctrace/DTServiceHub holds (2026-12-01: a hung `xctrace record` left 37
                   files, 44 GB, in 16 minutes). A `.trace` bundle also needs 30 min idle, and no xctrace
- release leftovers  XcodeDistPipeline.* folders `xcodebuild -exportArchive` leaves in $TMPDIR,
                   idle >= sweep_release_days (3)
- simulators       devices named by storage.sim_prune_pattern, shut down and unused >= sweep_sim_days
                   (7); with the pattern empty (the default) none
- DerivedData      ~/Library/Developer/Xcode/DerivedData/<project> idle >= sweep_derived_days (14);
                   a folder without info.plist is a cache every project shares and stays
- repo builds      under sweep_urgent_free_gb free only: git-ignored DerivedData folders and SwiftPM `.build`
                   folders in the repos under code_root and their worktrees, when the folder itself is idle >=
                   sweep_build_days (2). `storage clean` waits for the whole repo to be idle, so a repo in
                   daily use keeps every old build (2026-12-17: 24 GB). Of a DerivedData folder only what
                   Xcode wrote goes. One stays when a process, a LaunchAgent or a link in a bin folder
                   uses it, and when it holds open files, a tracked file, an archive or installer, key
                   files, a git checkout or an edited package. Debug symbols (*.dSYM) always stay: they
                   may be the only match for a build that shipped
- codex runtimes   ~/.cache/codex-runtimes/codex-runtime-install-* an update left, >= sweep_codex_days (2)
- app caches       in ~/Library/Caches: Playwright browser revisions older than the newest of the same
                   browser that no installed Playwright pins (`.links`), and app-updater downloads (`*.ShipIt/update.*`, `*-updater`,
                   $TMPDIR/DockerDesktopUpdates, com.docker.install/in_progress), each idle >= sweep_app_cache_days (7) and named by no process;
                   under sweep_urgent_free_gb free, idle 1 day is enough (the app downloads its update again).
                   Also Chrome's code-sign clones ($TMPDIR/../X) idle 1 h while Chrome is not running, and,
                   under sweep_urgent_free_gb, the clang module cache ($TMPDIR/../C/clang/ModuleCache) idle
                   2 h while no compiler runs
- headless profiles  ~/Library/Caches/Google/Chrome-headless/scoped_dir*: the profile each headless run makes
                   and a killed one leaves (2026-12-17: 4822 folders, 3 GB), idle 1 day
- test reports     ~/.maestro/tests/<date>_<time> idle >= sweep_log_days (14); 3 days under
                   sweep_urgent_free_gb
- package caches   `uv cache prune`, `pnpm store prune`, `npm cache verify`, each its own tool; under
                   sweep_critical_free_gb (10) free, `npm cache clean --force` and `deno clean` instead
- docker           dangling images and build cache older than sweep_docker_days (7), and — for
                   repositories listed in storage.docker_superseded_repos only — tags a newer image
                   of the same repository replaced and no container uses; only if the daemon runs.
                   Under sweep_critical_free_gb free, every image no container uses goes (`prune -a`)
- grok sessions    ~/.grok/sessions/<project>/<session> idle >= sweep_grok_days (14): tarred into
                   ~/.grok/sessions-archive/, the originals removed only after the archive is read
                   back and lists every file; skipped while grok is running
- claude cli logs  ~/Library/Caches/claude-cli-nodejs files older than sweep_log_days (14)
- routine logs     ~/Library/Logs/<sweep_log_glob> files over sweep_log_max_mb (50) cut to their last
                   20000 lines

`done:` reports the bytes the categories counted and, when that is more than 1 GB above what the disk
really gained, the measured gain too: APFS clones (Chrome's code-sign clones) share blocks, so each
one's size is counted in full and frees almost nothing (2026-12-01: "removed 46.4G" for 2.8 GB).

Under sweep_critical_free_gb the caches go whole: the next install or `docker pull` downloads again,
which beats a full disk (2026-10-27: 3.6 GB free, and the hourly sweeps had freed nothing for a day).

Never touched: agent transcripts, the Trash, iOS runtimes, model caches, Docker volumes, worktrees
(only the build output inside them, see repo builds).
`--dry` removes and runs nothing. When `ps` cannot list processes, nothing that needs "no process
uses it" is removed. One sweep runs at a time. The log is ~/Library/Logs/teyla-sweep.log.
"""
from __future__ import annotations

import calendar
import collections
import contextlib
import dataclasses
import datetime as _dt
import fnmatch
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import time
from typing import Callable

from . import config, storage, storage_sims

GIB = 1024 ** 3
KEEP_LOG_LINES = 20000
# Xcode's own output inside a DerivedData folder; anything else in the same directory stays.
DD_PARTS = ("Build", "Logs", "Index.noindex", "ModuleCache.noindex", "CompilationCache.noindex",
            "SDKStatCaches.noindex", "SDKExplicitPrecompiledModules", "SourcePackages", "info.plist")
SMALL_BUILD = 100 * 1024 ** 2   # a temp build folder smaller than this shares one log line with the rest
MAX_FIND_DEPTH = 7
EXPORT_NAME = re.compile(r"XcodeDistPipeline\.~~~[A-Za-z0-9]{6}")
EXPORT_INSIDE = re.compile(r"Packages|Root|Symbols|entitlements~~~[A-Za-z0-9]{6}")
RESULT_BUNDLE_INSIDE = {"Info.plist", "Data"}
# What marks a folder as DerivedData-shaped next to its Build directory.
DD_SIBLINGS = ("Logs", "info.plist", "Index.noindex", "CompilationCache.noindex", "ModuleCache.noindex")
TMP_DIR_NAME = re.compile(r"tmp\.[A-Za-z0-9]{6,12}")   # mktemp -d
VERIFY_GLOB = "*-verify*"
# tempfile.mkdtemp(prefix="testflight-") of a release script that exits before its cleanup
# (2026-11-15: 34 such folders, 450 MB, none newer than a day).
UPLOAD_TMP_NAME = re.compile(r"testflight-(smoke-)?[a-z0-9_]{8}")
SECRET_SUFFIXES = (".pem", ".key", ".p8", ".p12")
LSOF_TIMEOUT_S = 120
SPM_CLONES = ("checkouts", "repositories")
# The folders SwiftPM keeps its clones in: Xcode's, `swift build`'s, and the language server's inside that.
SPM_HOMES = ("SourcePackages", ".build", "index-build")
PYTEST_RUN = re.compile(r"pytest-(\d+)")
PYTEST_KEEP = 3   # pytest's own tmp_path_retention_count: the newest runs stay
# A compiler that may be reading the clang module cache right now.
COMPILER = re.compile(r"(^|/)(clang|clang\+\+|swiftc|swift-frontend|swift-build|xcodebuild)(\s|$)")


def settings(cfg: dict | None = None) -> dict:
    ci = storage.conf_int
    return {"temp_hours": ci(cfg, "sweep_temp_hours", 24), "release_days": ci(cfg, "sweep_release_days", 3),
            "urgent_free_gb": ci(cfg, "sweep_urgent_free_gb", 20), "sim_days": ci(cfg, "sweep_sim_days", 7),
            "critical_free_gb": ci(cfg, "sweep_critical_free_gb", 10),
            "app_cache_days": ci(cfg, "sweep_app_cache_days", 7),
            "derived_days": ci(cfg, "sweep_derived_days", 14), "build_days": ci(cfg, "sweep_build_days", 2),
            "codex_days": ci(cfg, "sweep_codex_days", 2),
            "grok_days": ci(cfg, "sweep_grok_days", 14), "log_days": ci(cfg, "sweep_log_days", 14),
            "docker_days": ci(cfg, "sweep_docker_days", 7), "log_max_mb": ci(cfg, "sweep_log_max_mb", 50),
            "log_glob": storage.conf_str(cfg, "sweep_log_glob", "*.log") or "*.log",
            "sim_pattern": storage.conf_str(cfg, "sim_prune_pattern", ""),
            "docker_repos": storage.conf_list(cfg, "docker_superseded_repos")}


def log_path() -> pathlib.Path:
    return pathlib.Path.home() / "Library" / "Logs" / "teyla-sweep.log"


# --- the context: everything a category reads from the machine --------------------------------

def _tool_path() -> str:
    """launchd starts jobs with a bare PATH; the package managers live in user directories."""
    home = pathlib.Path.home()
    extra = [str(home / ".local" / "bin"), str(home / ".bun" / "bin")]
    nvm = sorted((home / ".nvm" / "versions" / "node").glob("*/bin"))
    if nvm:
        extra.append(str(nvm[-1]))
    extra += ["/opt/homebrew/bin", "/usr/local/bin"]
    have = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(have + [p for p in extra if p not in have])


def run_command(cmd: list[str], timeout: int = 600) -> tuple[int, str]:
    """Run a tool for the sweep. GIT_OPTIONAL_LOCKS=0: a plain `git status` rewrites the index of every
    package checkout, and `idle()` then reads the folder as just used. Each dry sweep (the report, the
    attention page) restarted the clock that way, and a stale build never went (2026-12-17: 8.5 GB)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "PATH": _tool_path(), "GIT_OPTIONAL_LOCKS": "0"})
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError as e:
        return 127, str(e)
    return r.returncode, r.stdout + r.stderr


def have_tool(name: str) -> bool:
    return shutil.which(name, path=_tool_path()) is not None


def _darwin_temp_dir() -> str:
    """The per-user temp folder, for a job started without TMPDIR. "" off macOS or on error."""
    try:
        r = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def default_tmp_roots() -> list[pathlib.Path]:
    roots = []
    for p in (pathlib.Path("/tmp"), pathlib.Path(os.environ.get("TMPDIR") or _darwin_temp_dir() or "/tmp")):
        real = pathlib.Path(os.path.realpath(p))
        if real.is_dir() and real not in roots:
            roots.append(real)
    return roots


def _dev(path) -> int:
    return os.lstat(path).st_dev


@dataclasses.dataclass
class Ctx:
    cfg: dict
    now: float
    home: pathlib.Path
    dry: bool
    free: int
    tmp_roots: list
    procs: list | None
    run: Callable = run_command
    have: Callable = have_tool
    du: Callable = storage.du
    dev: Callable = _dev   # st_dev of a path: a different one than its parent's is a mount point
    uid: int = dataclasses.field(default_factory=os.getuid)
    claimed: list = dataclasses.field(default_factory=list)   # folders `temp dirs` took whole
    raw_cfg: dict | None = None   # the user's config, for [storage] volumes

    def named(self, path) -> bool:
        """A live process names `path` on its command line (as /tmp/x or /private/tmp/x). Unknown
        process list: assume yes."""
        if self.procs is None:
            return True
        p = str(path)
        needles = {p, p.removeprefix("/private")}
        return any(n in line for n in needles for line in self.procs)

    def size(self, *paths) -> int:
        return sum(self.du(p) for p in paths)

    def mount_point(self, path) -> bool:
        """`path` is on another device than its parent (a mounted DMG or volume). Unreadable: assume yes."""
        try:
            return self.dev(path) != self.dev(os.path.dirname(os.path.abspath(path)))
        except OSError:
            return True


def make_ctx(cfg: dict | None = None, dry: bool = False, now: float | None = None) -> Ctx:
    return Ctx(cfg=settings(cfg), now=time.time() if now is None else now, home=pathlib.Path.home(), dry=dry,
               free=storage.disk()["free"], tmp_roots=default_tmp_roots(), procs=storage.process_commands(),
               raw_cfg=cfg)


@dataclasses.dataclass
class Result:
    name: str
    bytes: int = 0
    items: int = 0
    lines: list = dataclasses.field(default_factory=list)
    skipped: str = ""

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


def _fmt(n: int) -> str:
    return storage.human(n)


def _verb(ctx: Ctx, did: str, would: str) -> str:
    return would if ctx.dry else did


def critical(ctx: Ctx) -> bool:
    """So little free that whole caches go, not only their stale parts."""
    return ctx.free < ctx.cfg["critical_free_gb"] * GIB


# --- small file helpers -------------------------------------------------------------------------

def _rm(path) -> bool:
    """Remove a file, link or tree. A symlink is unlinked, never followed."""
    p = pathlib.Path(path)
    try:
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)
        return not os.path.lexists(p)
    except OSError:
        return False


def _any_newer(path, cutoff: float, include_self: bool = True) -> bool:
    """Something at or under `path` changed after `cutoff`."""
    if include_self and storage._mtime(path) > cutoff:
        return True
    for dirpath, dirnames, filenames in os.walk(path):
        for n in dirnames + filenames:
            try:
                if os.lstat(os.path.join(dirpath, n)).st_mtime > cutoff:
                    return True
            except OSError:
                pass
    return False


def idle(ctx: Ctx, d, minutes: float) -> bool:
    """Nothing under `d` changed for `minutes` and no live process names it."""
    return not _any_newer(d, ctx.now - minutes * 60) and not ctx.named(d)


def only_has(d, allowed) -> bool:
    try:
        names = os.listdir(d)
    except OSError:
        return False
    if isinstance(allowed, (set, frozenset)):
        return all(n in allowed for n in names)
    return all(allowed.fullmatch(n) for n in names)


def _spm_clone(dirpath: str, name: str) -> bool:
    """`dirpath/name` is where SwiftPM keeps its own clones: checkouts/ (working trees) or
    repositories/ (bare mirrors) in one of SPM_HOMES. `_edited_packages` vouches for them."""
    return name in SPM_CLONES and os.path.basename(dirpath) in SPM_HOMES


def _tracked_package_file(ctx: Ctx, path: str) -> bool:
    """`path` is in <one of SPM_HOMES>/checkouts/<package> and that package's own git tracks it. A file
    in a submodule, untracked or ignored is not: `ls-files --error-unmatch` fails for each."""
    parts = pathlib.PurePath(path).parts
    for i in range(len(parts) - 3):
        if parts[i] in SPM_HOMES and parts[i + 1] == "checkouts":
            pkg = pathlib.Path(*parts[:i + 3])
            if pkg.is_symlink() or not (pkg / ".git").exists():
                return False
            rel = str(pathlib.PurePath(*parts[i + 3:]))
            rc, out = ctx.run(["git", "-C", str(pkg), "ls-files", "--error-unmatch", "--", rel], 60)
            return rc == 0 and out.strip() == rel
    return False


def in_checkout(d, parts) -> bool:
    """A .git in `d` or any directory above it, or anywhere inside any of `parts` outside SwiftPM's
    own clones (2026-11-06: every temp DerivedData with Swift packages stayed, 8.5 GB of it)."""
    p = pathlib.Path(d)
    return any((x / ".git").exists() for x in (p, *p.parents)) or _holds_checkout(parts)


def _holds_checkout(parts) -> bool:
    """A .git anywhere inside any of `parts` outside SwiftPM's own clones."""
    for part in parts:
        for dirpath, dirnames, filenames in os.walk(part):
            if ".git" in dirnames or ".git" in filenames:
                return True
            dirnames[:] = [n for n in dirnames if not _spm_clone(dirpath, n)]
    return False


def _age_days(ctx: Ctx, path) -> float:
    m = storage._mtime(path)
    return (ctx.now - m) / 86400 if m else 0.0


# --- temp builds ------------------------------------------------------------------------------

def _temp_candidates(ctx: Ctx) -> list[pathlib.Path]:
    """`*.xcresult` and `Build` directories owned by `ctx.uid` under the roots, down to depth 7. A
    match is not descended into; .git, node_modules, *.noindex, *.xcarchive and mount points (a
    mounted DMG is read-only and not ours) are never entered."""
    roots, uid = ctx.tmp_roots, ctx.uid
    found, seen = [], set()
    for root in roots:
        root = str(root)
        base = root.rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, _ in os.walk(root):
            depth = dirpath.rstrip(os.sep).count(os.sep) - base
            keep = []
            for n in dirnames:
                full = os.path.join(dirpath, n)
                if n in (".git", "node_modules") or n.endswith((".noindex", ".xcarchive")) or os.path.islink(full):
                    continue
                try:
                    mine = os.lstat(full).st_uid == uid
                except OSError:
                    continue
                if mine and ctx.mount_point(full):
                    continue
                if mine and (n.endswith(".xcresult") or n == "Build"):
                    if full not in seen:
                        seen.add(full)
                        found.append(pathlib.Path(full))
                    continue
                if depth + 1 < MAX_FIND_DEPTH:
                    keep.append(n)
            dirnames[:] = keep
    return found


def temp_builds(ctx: Ctx) -> Result:
    r = Result("temp builds")
    hours = 2 if ctx.free < ctx.cfg["urgent_free_gb"] * GIB else ctx.cfg["temp_hours"]
    minutes = hours * 60
    if hours != ctx.cfg["temp_hours"]:
        r.lines.append(f"under {ctx.cfg['urgent_free_gb']} GB free: temp build output idle {hours}h goes")
    small, small_dirs = [], []

    def gone(label: str, parts: list) -> None:
        size = ctx.size(*parts)
        if ctx.dry:
            r.lines.append(f"would remove {label} ({_fmt(size)})")
        elif all([_rm(p) for p in parts]):
            r.lines.append(f"removed {label} ({_fmt(size)})")
        else:
            r.lines.append(f"could not remove all of {label}")
            return
        r.bytes += size
        r.items += 1

    for p in _temp_candidates(ctx):
        if p.name.endswith(".xcresult"):
            d = p
            if not ((d / "Info.plist").is_file() and (d / "Data").is_dir() and only_has(d, RESULT_BUNDLE_INSIDE)):
                continue
            parts = [d]
        else:
            d = p.parent
            # A verify build that stopped early has no Intermediates.noindex or Products, and a
            # scripted one may have no Logs or info.plist: a *.noindex sibling is Xcode's mark too.
            if not ((p / "Intermediates.noindex").is_dir() or (p / "Products").is_dir()
                    or (d / "CompilationCache.noindex").is_dir() or (d / "Index.noindex").is_dir()):
                continue
            if not any(os.path.lexists(d / x) for x in DD_SIBLINGS):
                continue
            parts = [d / x for x in DD_PARTS if os.path.lexists(d / x)]
        if any(c == d or c in d.parents for c in ctx.claimed):
            continue
        # Key files stay whoever removes them: the Xcode parts of a tree that holds some are not ours.
        if any(_holds_keys_or_mount(ctx, x) for x in parts if x.is_dir()):
            continue
        if not os.path.lexists(d) or in_checkout(d, parts) or not idle(ctx, d, minutes):
            continue
        if any(_edited_packages(ctx, x) for x in parts if x.is_dir()):
            continue
        # xcodebuild drops hundreds of tiny ResultBundle_*.xcresult into $TMPDIR: those share one
        # line, anything from 100 MB up gets its own.
        if ctx.size(*parts) >= SMALL_BUILD:
            gone(f"temp build {str(d).removeprefix('/private')}", parts)
            if not ctx.dry:
                with contextlib.suppress(OSError):
                    d.rmdir()   # gone only if Xcode's parts were all it held
        else:
            small += parts
            small_dirs.append(d)
    if small:
        gone(f"{len(small_dirs)} small temp build folders", small)
        if not ctx.dry:
            for d in small_dirs:
                with contextlib.suppress(OSError):
                    d.rmdir()
    return r


# --- temp dirs --------------------------------------------------------------------------------

def _holds_keys_or_mount(ctx: Ctx, d) -> str:
    """Why the whole tree under `d` must stay: it holds key files, or a mount point (rmtree would
    reach into the mounted volume), or cannot be read. "" when neither."""
    def unreadable(e: OSError):
        raise e

    try:
        for dirpath, dirnames, filenames in os.walk(d, onerror=unreadable):
            # Test certificates a Swift package ships (swift-nio-ssl, swift-crypto) are its own files.
            # Only a file that package's git tracks is exempt: untracked, ignored or in a submodule, it stays.
            if any(n.lower().endswith(SECRET_SUFFIXES) and not _tracked_package_file(ctx, os.path.join(dirpath, n))
                   for n in filenames):
                return "it holds key files"
            if any(not os.path.islink(os.path.join(dirpath, n)) and ctx.mount_point(os.path.join(dirpath, n))
                   for n in dirnames):
                return "it holds a mount point"
    except OSError:
        return "it cannot be read"
    return ""


def _open_files(ctx: Ctx, d) -> bool:
    """A process has a file under `d` open or has it as its working directory (`lsof +D`). No lsof, a
    timeout or any output: assume yes."""
    if not ctx.have("lsof"):
        return True
    cmd = ["lsof", "-t", "--", str(d)] if os.path.isfile(d) else ["lsof", "-t", "+D", str(d)]
    rc, out = ctx.run(cmd, LSOF_TIMEOUT_S)
    return rc != 1 or bool(out.strip())


def _edited_packages(ctx: Ctx, tree) -> bool:
    """A SwiftPM checkout in one of SPM_HOMES anywhere under `tree` has changes git reports, is not a
    git checkout at all, or git cannot tell."""
    for dirpath, dirnames, _ in os.walk(tree):
        home = os.path.basename(dirpath) in SPM_HOMES
        if home and _edited_checkouts(ctx, pathlib.Path(dirpath), strict=True):
            return True
        dirnames[:] = [n for n in dirnames if n not in (".git", "node_modules") and not (home and n in SPM_CLONES)
                       and not os.path.islink(os.path.join(dirpath, n))]
    return False


def _pytest_runs(ctx: Ctx, root: pathlib.Path) -> list[pathlib.Path]:
    """`pytest-of-<user>/pytest-<N>` runs pytest left, except the newest PYTEST_KEEP and the one
    `pytest-current` points at (2026-11-06: 8 old runs, 1.4 GB)."""
    found = []
    for base in sorted(root.glob("pytest-of-*")):
        try:
            if base.is_symlink() or not base.is_dir() or os.lstat(base).st_uid != ctx.uid:
                continue
            current = os.path.realpath(base / "pytest-current") if (base / "pytest-current").is_symlink() else ""
            runs = sorted((int(m.group(1)), d) for d in base.iterdir()
                          if (m := PYTEST_RUN.fullmatch(d.name)) and d.is_dir() and not d.is_symlink())
        except OSError:
            continue
        found += [d for _, d in runs[:-PYTEST_KEEP] if os.path.realpath(d) != current]
    return found


def _temp_dir_candidates(ctx: Ctx) -> list[pathlib.Path]:
    found = []
    for root in ctx.tmp_roots:
        found += _pytest_runs(ctx, pathlib.Path(root))
        try:
            entries = sorted(pathlib.Path(root).iterdir())
        except OSError:
            continue
        for d in entries:
            if not (TMP_DIR_NAME.fullmatch(d.name) or fnmatch.fnmatchcase(d.name, VERIFY_GLOB)
                    or UPLOAD_TMP_NAME.fullmatch(d.name)):
                continue
            try:
                mine = os.lstat(d).st_uid == ctx.uid
            except OSError:
                continue
            if mine and d.is_dir() and not d.is_symlink():
                found.append(d)
    return found


def temp_dirs(ctx: Ctx) -> Result:
    r = Result("temp dirs")
    hours = 2 if ctx.free < ctx.cfg["urgent_free_gb"] * GIB else ctx.cfg["temp_hours"]
    minutes = hours * 60

    def keep(d, why: str) -> None:
        if ctx.dry:   # the hourly run stays quiet about folders it leaves
            r.lines.append(f"kept temp dir {str(d).removeprefix('/private')}: {why}")

    small, big = [], []
    for d in _temp_dir_candidates(ctx):
        # Cheap checks first: lsof +D reads the whole tree.
        if ctx.mount_point(d):
            keep(d, "it is a mount point")
            continue
        # Tests make throwaway repos in their tmp_path; pytest itself deletes old runs whatever they hold.
        pytest_run = d.parent.name.startswith("pytest-of-")
        if not pytest_run and in_checkout(d, [d]):
            keep(d, "it is a git checkout")
            continue
        if ctx.named(d):
            keep(d, "a running process names it, or ps cannot list processes")
            continue
        if not idle(ctx, d, minutes):
            keep(d, f"changed in the last {hours}h")
            continue
        why = _holds_keys_or_mount(ctx, d)
        if why:
            keep(d, why)
            continue
        if _edited_packages(ctx, d):
            keep(d, "a Swift package checkout in it has changes, or git cannot tell")
            continue
        if _open_files(ctx, d):
            keep(d, "a process has files in it open")
            continue
        parts = [d]
        log = d.with_name(d.name + ".log")
        if (log.is_file() and not log.is_symlink() and not _any_newer(log, ctx.now - minutes * 60)
                and not _open_files(ctx, log)):
            parts.append(log)
        ctx.claimed.append(d)   # temp builds leaves it alone: a dry run would count its bytes twice
        (big if ctx.size(*parts) >= SMALL_BUILD else small).append(parts)

    def gone(label: str, groups: list) -> None:
        parts = [p for g in groups for p in g]
        size = ctx.size(*parts)
        if ctx.dry:
            r.lines.append(f"would remove {label} ({_fmt(size)})")
        elif all([_rm(p) for p in parts]):
            r.lines.append(f"removed {label} ({_fmt(size)})")
        else:
            r.lines.append(f"could not remove all of {label}")
            return
        r.bytes += size
        r.items += len(groups)

    for g in big:
        gone(f"temp dir {str(g[0]).removeprefix('/private')}", [g])
    if small:
        gone(f"{len(small)} small temp dirs", small)
    return r


# --- release leftovers ----------------------------------------------------------------------

# --- instruments traces -----------------------------------------------------------------------

KTRACE_GLOB = "instruments*.ktrace"
TRACE_IDLE_MIN = 30
# A process that may be writing an Instruments trace right now.
# Instruments.app's executable is "Instruments": someone may be reading a trace in it.
TRACE_WRITER = re.compile(r"(^|/)(xctrace|DTServiceHub|instruments)(\s|$)", re.I)


def instruments_traces(ctx: Ctx) -> Result:
    r = Result("instruments traces")
    cutoff = ctx.now - TRACE_IDLE_MIN * 60
    writer = _running(ctx, TRACE_WRITER)   # unknown process list counts as running
    seen = set()
    for root in ctx.tmp_roots:
        found = [(f, False) for f in sorted(pathlib.Path(root).glob(KTRACE_GLOB))]
        found += [(f, True) for f in sorted(pathlib.Path(root).glob("*.trace"))]
        for f, bundle in found:
            real = os.path.realpath(f)
            if real in seen or f.is_symlink() or ctx.mount_point(f):
                continue
            seen.add(real)
            if bundle and (not f.is_dir() or writer):
                continue
            stale = not _any_newer(f, cutoff)
            if bundle and not stale:
                continue
            if _open_files(ctx, f):
                # A bundle some process holds open is never removed, whatever the process is called.
                if bundle or writer or not stale:
                    continue
            size = ctx.size(f)
            label = str(f).removeprefix("/private")
            if ctx.dry or _rm(f):
                r.bytes += size
                r.items += 1
                r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} Instruments trace {label} ({_fmt(size)})")
            else:
                r.lines.append(f"could not remove Instruments trace {label}")
    return r


def release_leftovers(ctx: Ctx) -> Result:
    r = Result("release leftovers")
    days = 2 / 24 if ctx.free < ctx.cfg["urgent_free_gb"] * GIB else ctx.cfg["release_days"]
    left = []
    for root in ctx.tmp_roots:
        try:
            entries = sorted(pathlib.Path(root).iterdir())
        except OSError:
            continue
        for d in entries:
            if (EXPORT_NAME.fullmatch(d.name) and d.is_dir() and not d.is_symlink() and only_has(d, EXPORT_INSIDE)
                    and not in_checkout(d, [d]) and idle(ctx, d, days * 1440)):
                left.append(d)
    if left:
        size = ctx.size(*left)
        r.bytes, r.items = size, len(left)
        label = f"{len(left)} export leftovers ({_fmt(size)})"
        if ctx.dry:
            r.lines.append(f"would remove {label}")
        else:
            ok = sum(_rm(d) for d in left)
            r.lines.append(f"removed {label}" if ok == len(left) else f"removed {ok} of {label}")
    return r


# --- simulators -----------------------------------------------------------------------------

def _volume_gone(ctx: Ctx, kind: str) -> str:
    """Why a category stays out of work: a path it needs is a link into an external volume that is not
    attached (or was replaced by a real folder). "" when all is well or no volume is configured."""
    from . import volumes
    bad = volumes.broken(ctx.raw_cfg, kind, root=ctx.home)
    if not bad:
        return ""
    return f"{', '.join(sorted({l.volume for l in bad}))} is not attached; nothing is touched under {bad[0].name}"


def simulators(ctx: Ctx) -> Result:
    r = Result("simulators")
    gone = _volume_gone(ctx, "sim")
    if gone:
        r.skipped = gone
        return r
    if not ctx.cfg["sim_pattern"]:
        r.skipped = "storage.sim_prune_pattern is empty: no device is ever deleted"
        return r
    devs = storage_sims.devices()
    if devs is None:
        r.skipped = "no simulators available"
        return r
    rows = storage_sims.prune(ctx.cfg["sim_pattern"], ctx.cfg["sim_days"], devs, ctx.procs, ctx.now, dry=ctx.dry,
                              root=ctx.home / "Library" / "Developer" / "CoreSimulator" / "Devices", du=ctx.du)
    for p in rows:
        if "error" in p:
            r.skipped = p["error"]
            continue
        if ctx.dry or p["deleted"]:
            r.bytes += p["bytes"]
            r.items += 1
        r.lines.append(f"{_verb(ctx, 'deleted' if p['deleted'] else 'could not delete', 'would delete')} simulator "
                       f"{p['name']} ({_fmt(p['bytes'])}), unused {p['idle_days']}d")
    return r


# --- Xcode DerivedData ----------------------------------------------------------------------

def _own_work(ctx: Ctx, clone: pathlib.Path) -> bool:
    """`clone` holds a stash or a commit only it has, which `git status` is silent on. SwiftPM clones each
    package from a mirror on this disk: every commit a branch, a tag or HEAD names must be in that mirror,
    and HEAD's history must be what SwiftPM does (clone, checkout, reset). Anything git cannot answer is work."""
    def ask(*args, at=clone) -> str | None:
        rc, out = ctx.run(["git", "-C", str(at), *args], 60)
        return out.strip() if rc == 0 else None

    if ask("for-each-ref", "refs/stash") != "":
        return True
    steps = (ask("log", "-g", "--format=%gs", "HEAD") or "").splitlines()
    if not steps or not all(x.startswith(("clone:", "checkout:", "reset:")) for x in steps):
        return True
    mirror, head = ask("config", "remote.origin.url"), ask("rev-parse", "HEAD")
    refs = ask("for-each-ref", "--format=%(objectname)", "refs/heads", "refs/tags")
    if not mirror or not os.path.isabs(mirror) or not os.path.isdir(mirror) or not head or refs is None:
        return True
    return ask("rev-list", "--no-walk", "--quiet", head, *refs.split(), at=pathlib.Path(mirror)) is None


def _edited_checkouts(ctx: Ctx, home: pathlib.Path, strict: bool = False) -> bool:
    """A Swift package checkout in `home` (one of SPM_HOMES) has uncommitted changes, or git cannot tell. `strict` (the
    temp sweeps, which skip the key-file check inside the clones): an entry in checkouts/ that is not a
    git checkout, or any file git ignores, counts as changed too, so a key file a .gitignore hides stays."""
    checkouts = home / "checkouts"
    if not checkouts.is_dir():
        return False
    for c in checkouts.iterdir():
        if c.is_symlink() or not (c / ".git").exists():
            if strict:
                return True
            continue
        # Untracked files count whatever the checkout's own config says.
        rc, out = ctx.run(["git", "-C", str(c), "-c", "status.showUntrackedFiles=all", "status", "--porcelain",
                           "--untracked-files=all", "--ignore-submodules=none",
                           *(["--ignored=matching"] if strict else [])], 60)
        if rc != 0 or out.strip():
            return True
        if strict and _own_work(ctx, c):
            return True
    return False


def derived_data(ctx: Ctx) -> Result:
    r = Result("DerivedData")
    root = ctx.home / "Library" / "Developer" / "Xcode" / "DerivedData"
    if os.path.islink(root) and not root.is_dir():
        r.skipped = _volume_gone(ctx, "build") or "the DerivedData link is dangling"
        return r
    if not root.is_dir():
        return r
    for d in sorted(root.iterdir()):
        info = d / "info.plist"
        # info.plist is rewritten whenever the project is opened or a build starts, so a folder a
        # live build uses is never old. Without one it is a cache every project shares.
        if d.is_symlink() or not d.is_dir() or not info.is_file() or _age_days(ctx, info) < ctx.cfg["derived_days"]:
            continue
        if ctx.named(d):
            continue
        # info.plist alone is not enough: a file written anywhere inside keeps the folder.
        if (ctx.now - storage.newest_mtime(d, limit=ctx.now - ctx.cfg["derived_days"] * 86400)) / 86400 < ctx.cfg["derived_days"]:
            continue
        if _edited_checkouts(ctx, d / "SourcePackages"):
            r.lines.append(f"kept DerivedData {d.name}: a package checkout has uncommitted changes")
            continue
        size = ctx.size(d)
        if ctx.dry or _rm(d):
            r.bytes += size
            r.items += 1
            r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} DerivedData {d.name} ({_fmt(size)})")
        else:
            r.lines.append(f"could not remove DerivedData {d.name}")
    return r


# --- repo builds ----------------------------------------------------------------------------

BUILD_DEPTH = 5   # <repo>/apps/mac/build/DerivedData-release is 4 levels down
# A rebuild is not the same file as one that shipped, so one of these keeps the whole folder. Every
# release build writes a .dSYM: those stay where they are and the rest goes (`_symbols`).
KEPT_PRODUCTS = tuple(x for x in storage.SHIPPED_SUFFIXES if x != ".dSYM")
BIN_DIRS = (".local/bin", "bin", ".bun/bin", "/usr/local/bin", "/opt/homebrew/bin")


def _checkouts(ctx: Ctx) -> list[pathlib.Path]:
    """Every repo under code_root, the ops root, and their linked worktrees."""
    cfg = ctx.raw_cfg if ctx.raw_cfg and "code_root" in ctx.raw_cfg else config.load()
    found = []
    for repo in storage.repos(config.code_root(cfg), [config.ops_root(cfg)]):
        found.append(repo)
        rc, out = storage._git(repo, "worktree", "list", "--porcelain")
        if rc == 0:
            found += [pathlib.Path(w["worktree"]) for w in storage._parse_worktrees(out)[1:] if w.get("worktree")]
    return [d for d in dict.fromkeys(found) if d.is_dir()]


def _swiftpm_wrote(d: pathlib.Path) -> bool:
    """`d` holds the state file every `swift build` writes; a `.build` of another tool does not."""
    try:
        state = json.loads((d / "workspace-state.json").read_text())
    except (OSError, ValueError):
        return False
    found = state.get("object") if isinstance(state, dict) and "version" in state else None
    return isinstance(found, dict) and all(isinstance(found.get(k), list) for k in ("artifacts", "dependencies"))


def _has_mount(ctx: Ctx, d) -> bool:
    """`d` is a mount point or holds one, as of now."""
    return ctx.mount_point(d) or any(
        not os.path.islink(os.path.join(dirpath, n)) and ctx.mount_point(os.path.join(dirpath, n))
        for dirpath, dirnames, _ in os.walk(d) for n in dirnames)


def _symbols(parts) -> list[pathlib.Path]:
    """The *.dSYM bundles in `parts`, outside SwiftPM's clones."""
    found = []
    for part in parts:
        for dirpath, dirnames, _ in os.walk(part):
            found += [pathlib.Path(dirpath, n) for n in dirnames if n.endswith(".dSYM")]
            dirnames[:] = [n for n in dirnames if not n.endswith(".dSYM") and not _spm_clone(dirpath, n)]
    return found


def _around(part: pathlib.Path, kept: list[pathlib.Path]) -> list[pathlib.Path]:
    """What to remove so that everything in `part` goes except `kept` and the folders leading to it."""
    if part in kept:
        return []
    if part.is_symlink() or not any(part in k.parents for k in kept):
        return [part]
    return [x for child in sorted(part.iterdir()) for x in _around(child, kept)]


def _build_dirs(checkout: pathlib.Path) -> list[tuple[pathlib.Path, list[pathlib.Path]]]:
    """(folder, what may go) for each SwiftPM `.build` and DerivedData-shaped folder in `checkout`. A
    nested repo or worktree is not entered: it is judged as its own checkout, or not at all."""
    found, base = [], len(checkout.parts)
    for dirpath, dirnames, _ in os.walk(checkout):
        here, keep = pathlib.Path(dirpath), []
        for n in dirnames:
            d = here / n
            if n in (".git", ".claude", ".worktrees") or n in storage.DEPENDENCIES:
                continue
            if d.is_symlink() or (d / ".git").exists():
                continue
            build = d / "Build"
            if ((build / "Intermediates.noindex").is_dir() or (build / "Products").is_dir()) and any(
                    os.path.lexists(d / x) for x in DD_SIBLINGS):
                found.append((d, [d / x for x in DD_PARTS if os.path.lexists(d / x)]))
            elif n == ".build":
                if _swiftpm_wrote(d):
                    found.append((d, [d]))
            elif len(d.parts) - base < BUILD_DEPTH:
                keep.append(n)
        dirnames[:] = keep
    return found


def _bin_targets(ctx: Ctx) -> list[str]:
    """Where the links in the usual bin folders point: a tool run from a build folder."""
    found = []
    for b in BIN_DIRS:
        with contextlib.suppress(OSError):
            found += [os.path.realpath(x) for x in (ctx.home / b).iterdir() if x.is_symlink()]
    return found


def _holds_product(parts) -> bool:
    """An archive or installer anywhere in `parts`, outside SwiftPM's clones."""
    for part in parts:
        for dirpath, dirnames, filenames in os.walk(part):
            if any(n.endswith(KEPT_PRODUCTS) for n in dirnames + filenames):
                return True
            dirnames[:] = [n for n in dirnames if not _spm_clone(dirpath, n)]
    return False


def repo_builds(ctx: Ctx) -> Result:
    r = Result("repo builds")
    if ctx.free >= ctx.cfg["urgent_free_gb"] * GIB:
        return r
    launched, bins, minutes = storage.launch_references(), _bin_targets(ctx), ctx.cfg["build_days"] * 1440

    def why_kept(checkout, d, parts) -> str:
        rel = str(d.relative_to(checkout))
        # A routine may run a tool out of its repo's `.build`; nothing runs out of DerivedData by itself.
        owner = checkout if d.name == ".build" else d
        if any(storage._names(launched, p) for p in {str(owner), os.path.realpath(owner)}):
            return "a LaunchAgent or Teyla wrapper names it"
        # A job that starts in the repo may name the folder relative to it.
        if rel in launched and storage._names(launched, str(checkout)):
            return "a LaunchAgent or Teyla wrapper names it"
        real = os.path.realpath(d) + os.sep
        if any(b.startswith(real) for b in bins):
            return "a link in a bin folder points into it"
        if storage._git(checkout, "check-ignore", "-q", rel)[0] != 0:
            return "git does not ignore it"
        rc, tracked = storage._git(checkout, "ls-files", "--", rel)
        if rc != 0 or tracked.strip():
            return "git tracks files in it"
        if _holds_checkout(parts):
            return "it holds a git checkout"
        if _holds_product(parts):
            return "it holds an archive or installer"
        if any(ctx.mount_point(p) for p in parts):
            return "it holds a mount point"
        why = next(filter(None, (_holds_keys_or_mount(ctx, p) for p in parts if p.is_dir())), "")
        if why:
            return why
        if any(_edited_packages(ctx, p) for p in parts if p.is_dir()):
            return "a Swift package checkout in it has changes, or git cannot tell"
        return "a process has files in it open" if _open_files(ctx, d) else ""

    for checkout in _checkouts(ctx):
        for d, parts in _build_dirs(checkout):
            if ctx.mount_point(d) or not idle(ctx, d, minutes):
                continue
            label = f"build output {d}"
            try:
                kept = _symbols(parts)
                going = [x for p in parts for x in _around(p, kept)]
            except OSError:
                continue   # something else is removing it right now
            if not going:
                continue   # an earlier sweep left only the debug symbols
            # Measure first, it takes seconds: the checks then stand right before the removal.
            size = ctx.size(*going)
            why = why_kept(checkout, d, parts)
            if why:
                if ctx.dry:
                    r.lines.append(f"kept {label}: {why}")
                continue
            if not ctx.dry and _open_files(ctx, d):
                continue
            if not idle(ctx, d, minutes) or any(_has_mount(ctx, p) for p in [d, *parts]):
                continue
            if not ctx.dry and not all([_rm(p) for p in going]):
                r.lines.append(f"could not remove all of {label}")
                continue
            if not ctx.dry:
                with contextlib.suppress(OSError):
                    d.rmdir()   # gone only if Xcode's parts were all it held
            r.bytes += size
            r.items += 1
            r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} {label} ({_fmt(size)})")
    return r


# --- codex runtimes -------------------------------------------------------------------------

def codex_runtimes(ctx: Ctx) -> Result:
    r = Result("codex runtimes")
    root = ctx.home / ".cache" / "codex-runtimes"
    if not root.is_dir():
        return r
    for d in sorted(root.glob("codex-runtime-install-*")):
        if d.is_symlink() or not d.is_dir() or _age_days(ctx, d) < ctx.cfg["codex_days"] or ctx.named(d):
            continue
        size = ctx.size(d)
        if ctx.dry or _rm(d):
            r.bytes += size
            r.items += 1
            r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} codex {d.name} ({_fmt(size)})")
    return r


# --- app caches -----------------------------------------------------------------------------

PLAYWRIGHT_REV = re.compile(r"(.+)-(\d+)")   # chromium-1243, chromium_headless_shell-1243, ffmpeg-1011
UPDATER_GLOBS = ("*.ShipIt/update.*", "*-updater")   # Squirrel.Mac and electron-updater downloads
URGENT_APP_CACHE_MIN = 1440                           # idle minutes enough for them under sweep_urgent_free_gb


def _playwright_pinned(pw: pathlib.Path) -> set[str] | None:
    """Browser folder names an installed Playwright still uses. Each file in `.links` names a
    playwright-core folder whose browsers.json lists its revisions; a folder that is gone is a removed
    project. None when a live one cannot be read: then no revision is known to be free."""
    pinned = set()
    links = pw / ".links"
    if not links.is_dir():
        return pinned
    for link in links.iterdir():
        try:
            core = pathlib.Path(link.read_text().strip())
            if not core.is_dir():
                continue
        except (OSError, ValueError):   # unreadable, or not a path at all
            return None
        try:
            browsers = json.loads((core / "browsers.json").read_text())["browsers"]
            pinned |= {f"{b['name'].replace('-', '_')}-{b['revision']}" for b in browsers}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
    return pinned


def _app_cache_dirs(ctx: Ctx) -> list[tuple[str, pathlib.Path]]:
    found = []
    for user in _user_dirs(ctx):
        d = user / "T" / "DockerDesktopUpdates"
        if d.is_dir() and not d.is_symlink():
            found.append(("Docker Desktop update download", d))
    d = ctx.home / "Library" / "Application Support" / "com.docker.install" / "in_progress"
    if d.is_dir() and not d.is_symlink():
        found.append(("Docker Desktop update download", d))
    caches = ctx.home / "Library" / "Caches"
    if not caches.is_dir():
        return found
    pw = caches / "ms-playwright"
    pinned = _playwright_pinned(pw) if pw.is_dir() else None
    if pinned is not None:
        revs = []
        for d in pw.iterdir():
            m = PLAYWRIGHT_REV.fullmatch(d.name)
            if m and d.is_dir() and not d.is_symlink():
                revs.append((m.group(1), int(m.group(2)), d))
        newest = {}
        for name, rev, _ in revs:
            newest[name] = max(newest.get(name, rev), rev)
        found += [(f"Playwright {d.name}", d) for name, rev, d in sorted(revs)
                  if rev < newest[name] and d.name not in pinned]
    for pattern in UPDATER_GLOBS:
        found += [(f"update download {d.relative_to(caches)}", d) for d in sorted(caches.glob(pattern))
                  if d.is_dir() and not d.is_symlink()]
    return found


def _user_dirs(ctx: Ctx) -> list[pathlib.Path]:
    """The per-user folder macOS keeps T (temp), C (caches) and X (code-sign clones) in: the parent
    of a temp root named T."""
    return [pathlib.Path(r).parent for r in ctx.tmp_roots if pathlib.Path(r).name == "T"]


def _running(ctx: Ctx, pattern: re.Pattern) -> bool:
    """A live process's command line matches `pattern`. Unknown process list: assume yes."""
    return ctx.procs is None or any(pattern.search(line) for line in ctx.procs)


def _tool_leftovers(ctx: Ctx) -> list[tuple[str, pathlib.Path]]:
    """What a tool rebuilds when it next starts, each only while that tool is not running:
    - X/com.google.Chrome*.code_sign_clone/*: the copy of the app Chrome makes at launch; crashed
      sessions leave theirs (2026-11-06: 1.4 GB). Idle 1 h and no Chrome.
    - C/clang/ModuleCache: shared by every compile, so only under sweep_urgent_free_gb, idle 2 h and
      no compiler running (2026-11-06: 1.2 GB)."""
    found = []
    chrome = re.compile(r"/Google Chrome[^/]*\.app/")
    for user in _user_dirs(ctx):
        if not _running(ctx, chrome):
            for clones in sorted((user / "X").glob("com.google.Chrome*.code_sign_clone")):
                if clones.is_dir() and not clones.is_symlink():
                    found += [("Chrome code-sign clone", c, 60) for c in sorted(clones.iterdir())
                              if c.is_dir() and not c.is_symlink()]
        modules = user / "C" / "clang" / "ModuleCache"
        if (ctx.free < ctx.cfg["urgent_free_gb"] * GIB and modules.is_dir() and not modules.is_symlink()
                and not _running(ctx, COMPILER)):
            found.append(("clang module cache", modules, 120))
    return found


def app_caches(ctx: Ctx) -> Result:
    r = Result("app caches")
    days = ctx.cfg["app_cache_days"] * 1440
    if ctx.free < ctx.cfg["urgent_free_gb"] * GIB:
        # 2026-11-15: 16 GB free, and pending updates downloaded 2-5 days earlier held 1.1 GB the
        # 7-day rule kept. An update the app fetches again beats a guard that refuses builds for disk.
        days = min(days, URGENT_APP_CACHE_MIN)
    seen = set()
    for label, d, minutes in [(*x, days) for x in _app_cache_dirs(ctx)] + _tool_leftovers(ctx):
        real = os.path.realpath(d)
        if real in seen:
            continue   # the same folder reached by two names counts once
        seen.add(real)
        if not idle(ctx, d, minutes) or ctx.mount_point(d):
            continue
        size = ctx.size(d)
        if ctx.dry or _rm(d):
            r.bytes += size
            r.items += 1
            r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} {label} ({_fmt(size)})")
        else:
            r.lines.append(f"could not remove {label}")
    return r


# --- folders a tool leaves by the hundred -----------------------------------------------------

MAESTRO_RUN = re.compile(r"\d{4}-\d{2}-\d{2}_\d{6}")
URGENT_REPORT_DAYS = 3


def _leftover_runs(ctx: Ctx, name: str, what: str, root: pathlib.Path, matches: Callable, minutes: float) -> Result:
    """The idle folders directly in `root` whose name `matches`, removed as one log line."""
    r = Result(name)
    if root.is_symlink() or not root.is_dir():
        return r
    old = [d for d in sorted(root.iterdir())
           if matches(d.name) and not d.is_symlink() and d.is_dir() and idle(ctx, d, minutes)
           and not _holds_keys_or_mount(ctx, d)]
    for d in old:
        size = ctx.size(d)
        if _has_mount(ctx, d):   # right before the removal: measuring the others took a while
            continue
        if ctx.dry or _rm(d):
            r.bytes += size
            r.items += 1
    if r.items:
        r.lines.append(f"{_verb(ctx, 'removed', 'would remove')} {r.items} {what} ({_fmt(r.bytes)})")
    if r.items < len(old):
        r.lines.append(f"could not remove {len(old) - r.items} {what}")
    return r


def headless_profiles(ctx: Ctx) -> Result:
    return _leftover_runs(ctx, "headless profiles", "headless Chrome profiles",
                          ctx.home / "Library" / "Caches" / "Google" / "Chrome-headless",
                          lambda n: n.startswith("scoped_dir"), 1440)


def test_reports(ctx: Ctx) -> Result:
    days = ctx.cfg["log_days"]
    if ctx.free < ctx.cfg["urgent_free_gb"] * GIB:
        days = min(days, URGENT_REPORT_DAYS)
    return _leftover_runs(ctx, "test reports", "Maestro test reports", ctx.home / ".maestro" / "tests",
                          MAESTRO_RUN.fullmatch, days * 1440)


# --- package caches -------------------------------------------------------------------------

PACKAGE_TOOLS = (("uv", ["uv", "cache", "prune"], ".cache/uv"),
                 ("pnpm", ["pnpm", "store", "prune"], "Library/pnpm"),
                 ("npm", ["npm", "cache", "verify"], ".npm"))
# Under sweep_critical_free_gb: the whole cache, not only what nothing references.
CRITICAL_TOOLS = (("uv", ["uv", "cache", "prune"], ".cache/uv"),
                  ("pnpm", ["pnpm", "store", "prune"], "Library/pnpm"),
                  ("npm", ["npm", "cache", "clean", "--force"], ".npm"),
                  ("deno", ["deno", "clean"], "Library/Caches/deno"))


def package_caches(ctx: Ctx) -> Result:
    r = Result("package caches")
    for tool, cmd, rel in CRITICAL_TOOLS if critical(ctx) else PACKAGE_TOOLS:
        if not ctx.have(tool):
            continue
        if ctx.dry:
            r.lines.append(f"would run: {' '.join(cmd)}")
            continue
        before = ctx.du(ctx.home / rel)
        rc, _ = ctx.run(cmd, 600)
        r.items += 1
        if rc == 0:
            freed = max(0, before - ctx.du(ctx.home / rel))
            r.bytes += freed
            r.lines.append(f"{' '.join(cmd)}: ok" + (f" ({_fmt(freed)})" if freed else ""))
        else:
            r.lines.append(f"{' '.join(cmd)}: failed (exit {rc})")
    return r


# --- docker ---------------------------------------------------------------------------------

_UNITS = {"B": 1, "KB": 10 ** 3, "MB": 10 ** 6, "GB": 10 ** 9, "TB": 10 ** 12}


def _reclaimed(out: str) -> int:
    m = re.search(r"reclaimed space:\s*([\d.]+)\s*([kKMGT]?B)", out, re.I)
    return int(float(m.group(1)) * _UNITS.get(m.group(2).upper(), 1)) if m else 0


def _parse_time(text: str) -> float | None:
    """`2026-08-07 20:16:48.56 +0000 UTC`, or RFC 3339 `2026-08-07T20:16:48.5Z`, as epoch seconds (UTC)."""
    t = (text or "").strip().split(".")[0].split(" +")[0].replace("T", " ").rstrip("Z").strip()
    try:
        return float(calendar.timegm(_dt.datetime.strptime(t, "%Y-%m-%d %H:%M:%S").timetuple()))
    except ValueError:
        return None


def _repo_listed(repo: str, listed: list[str]) -> bool:
    return any((repo + "/").startswith(p.rstrip("/") + "/") for p in listed)


def superseded_images(ctx: Ctx) -> list[dict]:
    """Tags of the configured repositories that a newer image of the same repository replaced,
    that no container (running or stopped) uses, and that were pulled or tagged >= sweep_docker_days
    ago. Unreadable timestamps keep the image."""
    listed = ctx.cfg["docker_repos"]
    if not listed:
        return []
    rc, cids = ctx.run(["docker", "ps", "-aq"], 60)
    used = set()
    if rc == 0 and cids.split():
        rc2, out = ctx.run(["docker", "inspect", "--format", "{{.Image}}", *cids.split()], 60)
        if rc2 != 0:
            return []   # cannot tell what a container uses: touch nothing
        used = set(out.split())
    elif rc != 0:
        return []
    rc, ids = ctx.run(["docker", "images", "-q", "--no-trunc"], 60)
    if rc != 0:
        return []
    rows = []
    for i in sorted(set(ids.split())):
        # One inspect per image: a single image without a field fails a whole batch.
        rc, line = ctx.run(["docker", "image", "inspect", "--format",
                            "{{.Id}}|{{.Created}}|{{.Metadata.LastTagTime}}|{{.Size}}|{{join .RepoTags \" \"}}", i], 60)
        parts = line.strip().split("|")
        if rc != 0 or len(parts) != 5:
            continue
        iid, created, tagged, size, tags = parts
        c = _parse_time(created)
        if c is None:
            continue
        try:
            size_n = int(size)
        except ValueError:
            size_n = 0
        for tag in tags.split():
            rows.append({"repo": tag.rsplit(":", 1)[0], "created": c, "id": iid, "tagged": tagged, "size": size_n, "tag": tag})
    rows.sort(key=lambda x: (x["repo"], -x["created"]))
    out, kept, last = [], None, None
    cutoff = ctx.now - ctx.cfg["docker_days"] * 86400
    for x in rows:
        if x["repo"] != last:
            last, kept = x["repo"], x   # the newest of a repository stays
            continue
        if x["id"] == kept["id"] or x["created"] == kept["created"]:
            continue   # another tag of the newest image, or as new as it: neither replaced the other
        if not _repo_listed(x["repo"], listed) or x["id"] in used:
            continue
        t = _parse_time(x["tagged"])
        if t is None or t > cutoff:
            continue
        out.append(x)
    return out


def docker(ctx: Ctx) -> Result:
    r = Result("docker")
    if not ctx.have("docker"):
        r.skipped = "docker is not installed"
        return r
    if ctx.run(["docker", "info"], 10)[0] != 0:
        r.skipped = "the docker daemon is not running (never started by a sweep)"
        return r
    until = f"{ctx.cfg['docker_days'] * 24}h"
    every = critical(ctx)   # every image no container uses, not only the dangling ones
    if ctx.dry:
        r.lines.append(f"would run: docker image prune ({'unused' if every else 'dangling'}) and docker builder prune, "
                       f"both --filter until={until}")
    else:
        image_cmd = ["docker", "image", "prune", "-f", *(["-a"] if every else []), "--filter", f"until={until}"]
        for label, cmd in (("images", image_cmd),
                           ("build cache", ["docker", "builder", "prune", "-f", "--filter", f"until={until}"])):
            rc, out = ctx.run(cmd, 600)
            n = _reclaimed(out)
            r.bytes += n
            r.lines.append(f"docker {label}: " + (f"reclaimed {_fmt(n)}" if rc == 0 else f"failed (exit {rc})"))
    for x in superseded_images(ctx):
        if ctx.dry:
            r.bytes += x["size"]
            r.items += 1
            r.lines.append(f"would remove superseded docker image {x['tag']} ({_fmt(x['size'])})")
        elif ctx.run(["docker", "rmi", x["tag"]], 120)[0] == 0:
            r.bytes += x["size"]
            r.items += 1
            r.lines.append(f"removed superseded docker image {x['tag']} ({_fmt(x['size'])})")
    return r


# --- grok sessions: archive, never delete -------------------------------------------------------

def grok_candidates(root: pathlib.Path, now: float, days: int) -> list[str]:
    """`<project>/<session>` directories under `root` where nothing changed for `days`."""
    cutoff = now - days * 86400
    out = []
    try:
        projects = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError:
        return []
    for proj in projects:
        for sess in sorted(proj.iterdir()):
            if sess.is_dir() and not sess.is_symlink() and not _any_newer(sess, cutoff):
                out.append(f"{proj.name}/{sess.name}")
    return out


def archive_sessions(root: pathlib.Path, rels: list[str], dest: pathlib.Path) -> bool:
    """Tar `rels` (relative to `root`) into `dest`, then read it back: it must open, decompress to
    the end, and list every file and directory it was meant to hold."""
    try:
        config.private_dir(dest.parent)   # session transcripts: this user only
        want = set()
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tf:
            for rel in rels:
                tf.add(root / rel, arcname=rel)
                for dirpath, dirnames, filenames in os.walk(root / rel):
                    for n in dirnames + filenames:
                        want.add(os.path.relpath(os.path.join(dirpath, n), root))
                want.add(rel)
        with tarfile.open(dest, "r:gz") as tf:
            have = {m.name.rstrip("/") for m in tf}   # reading the headers decompresses every byte
        return want <= have
    except (OSError, tarfile.TarError, EOFError):
        return False


def remove_archived(root: pathlib.Path, rels: list[str], mark: float, tag: str) -> tuple[int, int]:
    """(removed, kept). Each session is renamed out of grok's reach first, then looked at: one written
    to since the archive began (`mark`) goes back untouched."""
    aside = root / f".teyla-sweep-{tag}"
    aside.mkdir(exist_ok=True)
    removed = kept = 0
    for rel in rels:
        t = aside / rel.replace("/", "_")
        try:
            os.rename(root / rel, t)
        except OSError:
            kept += 1
            continue
        if _any_newer(t, mark, include_self=False):
            os.rename(t, root / rel)
            kept += 1
        else:
            removed += _rm(t)
    with contextlib.suppress(OSError):
        aside.rmdir()
    return removed, kept


def grok_sessions(ctx: Ctx, mark: float | None = None) -> Result:
    r = Result("grok sessions")
    root = ctx.home / ".grok" / "sessions"
    if not root.is_dir():
        return r
    if ctx.run(["pgrep", "-x", "grok"], 10)[0] == 0:
        r.skipped = "grok is running"
        return r
    rels = grok_candidates(root, ctx.now, ctx.cfg["grok_days"])
    if not rels:
        return r
    size = ctx.size(*(root / x for x in rels))
    r.items = len(rels)
    archive_dir = ctx.home / ".grok" / "sessions-archive"
    if ctx.dry:
        r.bytes = size
        r.lines.append(f"would archive {len(rels)} grok session dirs ({_fmt(size)}) into {archive_dir}/")
        return r
    started = time.time() if mark is None else mark
    tgz = archive_dir / f"{time.strftime('%F-%H%M%S')}-{os.getpid()}.tar.gz"
    if not archive_sessions(root, rels, tgz):
        _rm(tgz)
        r.items = 0
        r.lines.append("grok archive failed; sessions left in place")
        return r
    removed, kept = remove_archived(root, rels, started, str(os.getpid()))
    arch = ctx.du(tgz)
    r.items = removed
    r.bytes = max(0, size - arch) if removed == len(rels) else 0
    r.lines.append(f"archived {len(rels)} grok session dirs ({_fmt(size)}) into {tgz} ({_fmt(arch)}); "
                   f"{removed} removed, {kept} resumed meanwhile and left in place")
    return r


# --- logs -----------------------------------------------------------------------------------

def claude_logs(ctx: Ctx) -> Result:
    r = Result("claude cli logs")
    cutoff = ctx.now - ctx.cfg["log_days"] * 86400
    for root in (ctx.home / "Library" / "Caches" / "claude-cli-nodejs", ctx.home / ".cache" / "claude-cli-nodejs"):
        if not root.is_dir():
            continue
        old = []
        for dirpath, _, filenames in os.walk(root):
            for n in filenames:
                p = os.path.join(dirpath, n)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if st.st_mtime < cutoff:
                    old.append((p, st.st_size))
        if not old:
            continue
        size = sum(s for _, s in old)
        if ctx.dry:
            r.bytes += size
            r.items += len(old)
            r.lines.append(f"would remove {len(old)} claude-cli logs older than {ctx.cfg['log_days']}d ({_fmt(size)})")
            continue
        freed = 0
        for p, s in old:
            try:
                os.unlink(p)
                freed += s
                r.items += 1
            except OSError:
                pass
        for dirpath, _, _ in os.walk(root, topdown=False):
            if dirpath != str(root):
                with contextlib.suppress(OSError):
                    os.rmdir(dirpath)   # only an empty one goes
        r.bytes += freed
        r.lines.append(f"removed claude-cli logs older than {ctx.cfg['log_days']}d ({_fmt(freed)})")
    return r


def _tail(path: pathlib.Path, keep_lines: int = KEEP_LOG_LINES) -> collections.deque:
    with path.open("rb") as f:
        return collections.deque(f, maxlen=keep_lines)


def trim_log(path: pathlib.Path, keep_lines: int = KEEP_LOG_LINES, dry: bool = False) -> int:
    """Cut `path` to its last `keep_lines` lines in place (the writer keeps its descriptor). Returns
    the bytes freed (with dry, the bytes that would be)."""
    before = path.stat().st_size
    tail = _tail(path, keep_lines)
    freed = max(0, before - sum(len(x) for x in tail))
    if not dry and freed:
        with path.open("r+b") as f:
            # A writer appended since the snapshot: leave the file for the next sweep rather than
            # drop its new lines.
            if os.fstat(f.fileno()).st_size != before:
                return 0
            f.seek(0)
            f.writelines(tail)
            f.truncate()
    return freed


def routine_logs(ctx: Ctx) -> Result:
    r = Result("routine logs")
    logs = ctx.home / "Library" / "Logs"
    if not logs.is_dir():
        return r
    limit = ctx.cfg["log_max_mb"] * 1024 ** 2
    for f in sorted(logs.glob(ctx.cfg["log_glob"])):
        try:
            if f.is_symlink() or not f.is_file() or f.stat().st_size <= limit:
                continue
            size = f.stat().st_size
            freed = trim_log(f, dry=ctx.dry)
        except OSError:
            continue
        r.bytes += freed
        r.items += 1
        r.lines.append(f"{_verb(ctx, 'trimmed', 'would trim')} {f.name} ({_fmt(size)}) to its last {KEEP_LOG_LINES} lines"
                       + ("" if ctx.dry else f", {_fmt(freed)} freed"))
    return r


# --- the run ----------------------------------------------------------------------------------

# (name, function, part of --temp)
# temp dirs runs before temp builds: what it takes whole is not counted again as Xcode output.
CATEGORIES = (("temp dirs", temp_dirs, True), ("temp builds", temp_builds, True),
              ("instruments traces", instruments_traces, True), ("release leftovers", release_leftovers, True),
              ("simulators", simulators, False), ("DerivedData", derived_data, False),
              ("repo builds", repo_builds, False),
              ("codex runtimes", codex_runtimes, False), ("app caches", app_caches, False),
              ("headless profiles", headless_profiles, False), ("test reports", test_reports, False),
              ("package caches", package_caches, False),
              ("docker", docker, False), ("grok sessions", grok_sessions, False),
              ("claude cli logs", claude_logs, False), ("routine logs", routine_logs, False))


LOCK_GRACE_S = 60


def _read(p) -> str:
    try:
        return pathlib.Path(p).read_text()
    except OSError:
        return ""


class Busy(Exception):
    pass


@contextlib.contextmanager
def lock():
    """One sweep at a time: two would pick the same Grok sessions. A lock whose process is gone is taken over."""
    d = storage.state_dir("sweep.lock")
    d.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            d.mkdir()
            break
        except FileExistsError:
            try:
                pid = int((d / "pid").read_text().strip())
                os.kill(pid, 0)
            except (OSError, ValueError):
                # No pid yet may be a sweep that has just made the lock: only a stale one is taken over.
                if not _read(d / "pid").strip() and time.time() - storage._mtime(d) < LOCK_GRACE_S:
                    raise Busy(f"another sweep is starting ({d})") from None
                _rm(d)   # no readable pid or no such process
                continue
            raise Busy(f"another sweep is running (pid {pid}, {d})") from None
    else:
        raise Busy(f"another sweep holds {d}")
    try:
        (d / "pid").write_text(str(os.getpid()))
        yield
    finally:
        _rm(d)


INFLATED_BYTES = GIB   # claimed minus measured gain above this is reported


def inflated(claimed: int, freed: int) -> bool:
    """The categories counted more than 1 GB above what the disk gained (shared APFS blocks, or something else wrote)."""
    return claimed - freed > INFLATED_BYTES



def run(cfg: dict | None = None, dry: bool = False, temp_only: bool = False, ctx: Ctx | None = None) -> dict:
    """Sweep. Returns {"dry", "temp_only", "free_before", "free_after", "total", "categories", "lines"}.
    A dry run touches nothing and takes no lock."""
    ctx = ctx or make_ctx(cfg, dry=dry)
    dry = ctx.dry
    lines, results = [], []

    def go():
        for name, fn, in_temp in CATEGORIES:
            if temp_only and not in_temp:
                continue
            try:
                res = fn(ctx)
            except Exception as e:  # noqa: BLE001 — one category must never stop the others
                res = Result(name, skipped=f"failed: {type(e).__name__}: {e}")
            results.append(res)
            lines.extend(res.lines)
            if res.skipped and not temp_only:
                lines.append(f"{name}: skipped — {res.skipped}")

    busy = ""
    if dry:
        go()
    else:
        try:
            with lock():
                go()
        except Busy as e:
            busy = str(e)
    total = sum(r.bytes for r in results)
    free_after = ctx.free if dry else storage.disk()["free"]
    freed = max(0, free_after - ctx.free)
    out = []
    if busy:
        if not temp_only:
            out.append(busy + "; exiting")
    else:
        quiet_temp = temp_only and not total and not lines   # the hourly run says nothing when it did nothing
        if not quiet_temp:
            out.append(f"start: {_fmt(ctx.free)} free" + (" (dry)" if dry else "") + (" (--temp)" if temp_only else ""))
        out += lines
        if dry:
            out.append(f"done (dry): would free about {_fmt(total)}; {_fmt(ctx.free)} free now")
        elif not quiet_temp:
            out.append(f"done: removed {_fmt(total)}; {_fmt(free_after)} free, was {_fmt(ctx.free)}"
                       if not inflated(total, freed) else
                       f"done: removed {_fmt(total)} claimed, freed {_fmt(freed)}; {_fmt(free_after)} free, was {_fmt(ctx.free)}")
        if not temp_only:
            out.append("not touched: transcripts, the Trash, iOS runtimes, model caches, Docker volumes, worktrees "
                       "(see `teyla storage`)")
    return {"dry": dry, "temp_only": temp_only, "busy": bool(busy), "free_before": ctx.free, "free_after": free_after,
            "total": total, "freed": freed, "categories": [r.as_dict() for r in results], "lines": out}


def write_log(lines: list[str]) -> None:
    if not lines:
        return
    stamp = time.strftime("%F %T")
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.writelines(f"{stamp} {line}\n" for line in lines)
    except OSError:
        pass


def sweepable(cfg: dict | None = None, ctx: Ctx | None = None) -> list[dict]:
    """A dry full sweep: [{name, bytes, items}] for each category that has something to give back."""
    rep = run(cfg, dry=True, ctx=ctx)
    return [{"name": c["name"], "bytes": c["bytes"], "items": c["items"]} for c in rep["categories"] if c["bytes"] or c["items"]]


# --- CLI ----------------------------------------------------------------------------------------

def cmd_sweep(args, cfg: dict) -> int:
    dry = getattr(args, "dry", False)
    rep = run(cfg, dry=dry, temp_only=getattr(args, "temp", False))
    if not dry:
        write_log(rep["lines"])
    if args.json:
        print(json.dumps(rep, indent=2))
    elif not args.quiet:
        for line in rep["lines"]:
            print(line)
    return 0
