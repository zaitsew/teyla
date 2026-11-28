"""`teyla growth result | results | visits` — what a published post and a campaign actually brought (docs/GROWTH.md, Results).

    teyla growth result ITEM views=N saves=N replies=N visits=N [installs=N ...] [--date D] [--note T]
    teyla growth result tag:TAG --product P visits=N installs=N first_plans=N returns=N
    teyla growth results [--product P] [--sync] [--json]
    teyla growth visits TAG --product P [--since D] [--dry] [--allow-network]

A number is a running total as of its date, typed by someone who read it, or counted from the product's own web server
log. Nothing is estimated: an unknown number stays absent, never 0. A published item's numbers go to the closed hook
cards it cites (`results[]`, one row per item). A tag on a shared bio link belongs to a campaign, so its numbers stay
with the campaign and are never assigned to one post.

The only call that leaves the Mac is `visits`: one `ssh` to the host you named in `[[visits]]`, reading the proxy's
log. The log lines carry IP addresses; they are counted in memory and only daily counts are written.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.parse

from . import net, playbook

# key typed on the command line -> field stored
METRICS = ("views", "saves", "replies", "visits", "installs", "first_plans", "returns", "denominator")
ALIASES = {"named_replies": "replies", "first_plan": "first_plans", "return": "returns", "of": "denominator"}
CARD_FIELDS = (("views", "views"), ("saves", "saves"), ("replies", "named_replies"), ("visits", "visits"),
               ("installs", "installs"))
# each step of the funnel (PLAN P11) and the number it is read against
FUNNEL = (("visits", "denominator"), ("installs", "visits"), ("first_plans", "installs"), ("returns", "first_plans"))
MAX_VALUE = 10**9
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,200}$")
SSH_RE = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
LOG_RE = re.compile(r"^/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_-]*\.log$")   # no spaces, quotes or ".."
BOT_RE = re.compile(r"bot\b|bot/|crawl|spider|slurp|facebookexternalhit|meta-externalagent|whatsapp|preview|curl/|wget/|"
                    r"python|go-http-client|okhttp|java/|headless|lighthouse|uptime|monitor|scanner|zgrab|censys", re.I)
VISITS_DAYS = 28
SSH_TIMEOUT_S = 180
END = "__TEYLA_END__"


def _growth():
    from . import growth                      # growth imports this module to register the commands
    return growth


def _error(msg: str):
    return _growth().GrowthError(msg)


# --- numbers ---------------------------------------------------------------------------------------

def parse_metrics(pairs: list[str]) -> dict[str, int | None]:
    """`views=120` -> {"views": 120}. `views=none` takes a wrong number back."""
    out: dict[str, int | None] = {}
    for p in pairs:
        key, sep, raw = p.partition("=")
        key = ALIASES.get(key.strip().lower(), key.strip().lower())
        if not sep or key not in METRICS:
            raise _error(f"`{p}`: give NAME=NUMBER; the names are {', '.join(METRICS)}")
        if key in out:
            raise _error(f"`{key}` is given twice")
        raw = raw.strip()
        if raw.lower() == "none":
            out[key] = None
        elif re.fullmatch(r"[0-9]+", raw) and int(raw) <= MAX_VALUE:
            out[key] = int(raw)
        else:
            raise _error(f"`{p}`: a whole number of 0 or more (not 1.2k or 1,200), or `none` to remove it")
    if not out:
        raise _error("give at least one NAME=NUMBER, for example views=1200 saves=8")
    return out


def _date(s: str, today: str, earliest: str = "") -> str:
    try:
        d = _dt.date.fromisoformat(s).isoformat() if s else today
    except ValueError:
        raise _error(f"--date must be YYYY-MM-DD, got {s!r}") from None
    if d > today:
        raise _error(f"{d} is in the future")
    if earliest and d < earliest:
        raise _error(f"{d} is before the item was published ({earliest})")
    return d


def merge_reading(readings: dict, date: str, metrics: dict, source: str, stamp: str, note: str = "") -> dict | None:
    """Put the numbers on the date's reading. A reading with no numbers left is removed."""
    r = dict(readings.get(date) or {})
    sources = dict(r.get("sources") or {})
    for k, v in metrics.items():
        if v is None:
            r.pop(k, None)
            sources.pop(k, None)
        else:
            r[k] = v
            sources[k] = source
    if not any(k in r for k in METRICS):
        readings.pop(date, None)
        return None
    r.update(sources=sources, recorded=stamp)
    if note:
        r["note"] = note[:400]
    readings[date] = r
    return r


def latest(readings: dict) -> tuple[str, dict]:
    """Each number's newest value, with the date of the newest reading."""
    out: dict = {}
    date = ""
    for d in sorted(readings):
        out.update({k: v for k, v in readings[d].items() if k in METRICS})
        date = d
    return date, out


def base_of(reading: dict) -> int | None:
    """What a post's numbers are read against: the explicit denominator, else its views."""
    v = reading.get("denominator", reading.get("views"))
    return v if isinstance(v, int) else None


# --- items and cards -------------------------------------------------------------------------------

def item_readings(item: dict) -> dict:
    res = item.get("results")
    return dict(res.get("readings") or {}) if isinstance(res, dict) else {}


def card_ids(item: dict) -> list[str]:
    raw = item.get("playbook_cards")
    return [c for c in raw if isinstance(c, str) and c != playbook.NONE_FIT] if isinstance(raw, list) else []


def channel_of(item: dict) -> str:
    return str(item.get("channel") or f"{item.get('platform')}-{item.get('language') or 'en'}")


def card_row(item: dict) -> dict | None:
    """The item's `results[]` row: the newest reading that has a denominator, and only that day's numbers."""
    readings = item_readings(item)
    for d in sorted(readings, reverse=True):
        r = readings[d]
        base = base_of(r)
        if base is None:
            continue
        row = {"date": d, "channel": channel_of(item), "growth_item": item["id"], "denominator": base}
        row.update({field: r[k] for k, field in CARD_FIELDS if k in r})
        return row
    return None


def write_back(item: dict, cards: list | None = None) -> list[tuple[str, str, str]]:
    """Put the item's row on every closed hook card it cites. Returns (card id, state, detail) for each citation;
    state is written, unchanged, held, skipped or failed."""
    ids = card_ids(item)
    if not ids:
        return []
    if cards is None:
        base = playbook.root()
        cards = playbook.load_all(base)[0] if base.exists() else []
    by_id = {c.id: c for c in cards}
    row = card_row(item)
    out = []
    for cid in ids:
        c = by_id.get(cid)
        if c is None:
            out.append((cid, "failed", "no such card in the playbook"))
        elif c.meta.get("kind") != "hook":
            out.append((cid, "skipped", "a pattern card takes no results"))
        elif c.status not in playbook.CLOSED:
            out.append((cid, "held", f"the card is `{c.status}`; its results are written once it is closed (`results --sync`)"))
        else:
            old = [r for r in (c.meta.get("results") or []) if isinstance(r, dict)]
            others = [r for r in old if r.get("growth_item") != item["id"]]
            new = others + ([row] if row else [])
            new.sort(key=lambda r: (str(r.get("date")), str(r.get("growth_item"))))
            if new == old:
                out.append((cid, "unchanged" if row else "held", str(c.path) if row else "no reading has views or a denominator"))
                continue
            before = c.meta.get("results")
            if new:
                c.meta["results"] = new
            else:
                c.meta.pop("results", None)
            try:
                problems = c.problems()
                if problems:
                    raise playbook.CardError("; ".join(problems[:3]))
                playbook.write_card(c)
            except (playbook.CardError, OSError) as e:
                if before is None:
                    c.meta.pop("results", None)
                else:
                    c.meta["results"] = before
                out.append((cid, "failed", str(e)))
                continue
            out.append((cid, "written", str(c.path)))
    return out


def record_item(store, ref: str, metrics: dict, now: float, date: str = "", note: str = "", by: str = "") -> tuple[dict, str]:
    g = _growth()
    it = store.get(ref)
    if it.get("status") != "published":
        raise _error(f"{it['id']} is {it.get('status')}: only a published item has results "
                     f"(`teyla growth published {it['id']} URL`)")
    date = _date(date, g.day_of(now), g.local_day(it.get("published_at")) or "")
    readings = item_readings(it)
    source = "manual-agent" if by == "agent" else "manual"
    merge_reading(readings, date, metrics, source, g.iso(now), note)
    it["results"] = {"readings": readings}      # kept when empty: `--sync` still has a card row to take back
    store.save(it, now)
    store.log("result", now, id=it["id"], product=it.get("product", ""), as_of=date, metrics=metrics, source=source)
    return it, date


# --- campaigns (a tag on a shared link) --------------------------------------------------------------

def campaigns_path(store):
    return store.root / "campaigns.json"


def load_campaigns(store) -> dict:
    try:
        text = campaigns_path(store).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise _error(f"{campaigns_path(store)} does not read ({e.strerror or e})") from e
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:                # never overwrite counts that may be the only copy of an expired log
        raise _error(f"{campaigns_path(store)} is not valid JSON; fix or move it, nothing was written") from None
    return data


def save_campaigns(store, data: dict) -> None:
    store.ensure()
    _growth()._write(campaigns_path(store), json.dumps(data, indent=2, sort_keys=True) + "\n")


@contextlib.contextmanager
def campaigns_lock(store):
    """One writer at a time: load, change and save inside it, so a typed result and a pull never erase each other."""
    store.ensure()
    fd = os.open(store.root / "campaigns.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                      # closing releases the lock


def _campaign(data: dict, product: str, tag: str) -> dict:
    return data.setdefault(f"{product}:{tag}", {"product": product, "tag": tag, "readings": {}, "days": {}})


def _check_target(product: str, tag: str) -> None:
    if not TAG_RE.match(tag):
        raise _error(f"bad tag {tag!r}: 2 to 40 characters, lower case letters, digits and hyphens")
    if not product or not NAME_RE.match(product):
        raise _error("a tag needs --product ID")


def record_campaign(store, product: str, tag: str, metrics: dict, now: float, date: str = "", note: str = "",
                    by: str = "") -> tuple[dict, str]:
    g = _growth()
    _check_target(product, tag)
    date = _date(date, g.day_of(now))
    source = "manual-agent" if by == "agent" else "manual"
    with campaigns_lock(store):
        data = load_campaigns(store)
        c = _campaign(data, product, tag)
        merge_reading(c["readings"], date, metrics, source, g.iso(now), note)
        save_campaigns(store, data)
    store.log("result", now, tag=tag, product=product, as_of=date, metrics=metrics, source=source)
    return c, date


# --- the web server log ------------------------------------------------------------------------------

def visit_source(store, product: str) -> dict:
    """The `[[visits]]` row of the growth config for this product, checked: its parts go into a remote command."""
    try:
        raw = tomllib.loads(store.config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise _error(f"config.toml does not parse ({e})") from None
    rows = [r for r in raw.get("visits") or [] if isinstance(r, dict) and r.get("product") == product]
    if not rows:
        raise _error(f"no visit source for `{product}`: add a [[visits]] row to {store.config_path} (docs/GROWTH.md, Results)")
    r = rows[0]
    src = {"host": str(r.get("host") or ""), "ssh": str(r.get("ssh") or ""),
           "container": str(r.get("container") or "caddy"), "param": str(r.get("param") or "ref"),
           "log": str(r.get("log") or "")}
    for key, rx in (("host", HOST_RE), ("ssh", SSH_RE), ("container", NAME_RE), ("param", NAME_RE), ("log", LOG_RE)):
        if not rx.fullmatch(src[key]) and not (key == "log" and "log" not in r):
            raise _error(f"[[visits]] {product}: `{key}` is missing or has characters Teyla will not send to a shell")
    return src


def remote_command(src: dict, tag: str, since_ts: int) -> str:
    """First the oldest line's time (proves the log answers, and from when), then the lines that name the tag. The end
    mark carries the exit code of that second read, so a log that failed to read never counts as no visits."""
    c = src["container"]
    if src.get("log"):
        first = again = _read_log_files(c, src["log"])
    else:
        first, again = f"docker logs {c} 2>&1", f"docker logs --since {int(since_ts)} {c} 2>&1"
    return (f"{first} | grep -m1 -o '\"ts\":[0-9.]*'; echo ---; "
            f"{{ {again}; echo \"{END} $?\"; }} | grep -F -e '{tag}' -e {END}")


def _read_log_files(container: str, log: str) -> str:
    """The shell text that prints a rolled log file inside the container, oldest first: the compressed closed files,
    the closed files not compressed yet, then the live one. All of them are read whatever the window (`merge_days`
    drops earlier days). Any file that does not read, the live one included, makes the whole read fail, and so does
    a rotation while reading: the folder must hold the same files, by name and inode, before and after."""
    stem, folder = log[:-len(".log")], log.rsplit("/", 1)[0] or "/"
    script = (f'before=$(ls -i {folder}) || exit 1; '
              f'for f in {stem}-*.log.gz {stem}-*.log {log}; do case "$f" in *"*"*) continue;; '
              '*.gz) gzip -dc "$f" || exit 1;; *) cat "$f" || exit 1;; esac; done; '
              f'[ "$before" = "$(ls -i {folder})" ] || exit 1')
    return f"docker exec {container} sh -c '{script}' 2>/dev/null"


def run_ssh(target: str, command: str) -> tuple[int, str]:
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", target, command],
                           capture_output=True, text=True, errors="replace", timeout=SSH_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, type(e).__name__
    return r.returncode, r.stdout


def split_answer(out: str) -> tuple[float, list[str]]:
    """(the oldest retained time, the matching lines). Raises when the answer is not complete: silence is not zero."""
    lines = out.splitlines()
    m = re.match(r'^"ts":([0-9]+(?:\.[0-9]+)?)$', lines[0].strip()) if lines else None
    if not m or "---" not in lines or lines[-1].strip() != f"{END} 0":
        raise _error("the web server log did not read completely (no first line, no end mark, or the read failed); "
                     "nothing was counted")
    return float(m.group(1)), lines[lines.index("---") + 1:-1]


def count_visits(lines: list[str], src: dict, tag: str) -> dict[str, dict]:
    """day -> {visits, bots}. A visit is one client (address and user agent) on one local day that loaded a page of
    the host with `param=tag`. Link previews, crawlers and scripts count as bots."""
    people: dict[str, set] = {}
    bots: dict[str, int] = {}
    for line in lines:
        try:
            row = json.loads(line)
            req = row["request"]
            if row.get("msg") != "handled request" or req.get("method") != "GET" or row.get("status") not in (200, 304):
                continue
            if str(req.get("host", "")).split(":")[0].lower() != src["host"].lower():
                continue
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(req.get("uri", ""))).query)
            if tag not in query.get(src["param"], []):
                continue
            day = _growth().day_of(float(row["ts"]))
            ua = " ".join((req.get("headers") or {}).get("User-Agent") or [])
            who = str(req.get("client_ip") or req.get("remote_ip") or "")
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
            continue
        if not ua or BOT_RE.search(ua):
            bots[day] = bots.get(day, 0) + 1
        else:
            people.setdefault(day, set()).add((who, ua))
    return {d: {"visits": len(people.get(d, ())), "bots": bots.get(d, 0)} for d in sorted({*people, *bots})}


def _day_start(day: str) -> float:
    return time.mktime(_dt.date.fromisoformat(day).timetuple())


def merge_days(old: dict, new: dict, since: str, covered_from: float, stamp: str, lost: bool = False) -> dict:
    """A day the log covers from its first minute takes the new count (0 included). An older, partly retained day
    never shrinks: the log lost lines, the visits happened. When the log `lost` lines since the last pull and both
    pulls saw clients on such a day, the two sets may differ, and no addresses are kept to join them: the day keeps
    the larger count and is marked `at_least`."""
    out = {d: dict(v) for d, v in old.items()}
    for d in sorted({*old, *new}):
        if d < since:
            continue
        got = new.get(d, {"visits": 0, "bots": 0})
        had = out.get(d, {})
        partial = _day_start(d) < covered_from
        floor = bool(had.get("at_least") or (partial and lost and had.get("visits") and got["visits"]))
        if not (partial and had and had.get("visits", 0) >= got["visits"]):
            out[d] = dict(got, pulled=stamp)
        if floor:
            out[d]["at_least"] = True
    return out


def window_start(prior: dict, since: str, today: str) -> str:
    """The first day to count. A campaign keeps its earliest start: --since can only move it back, so every pull
    reads the whole window and no gap can pass as "no visits"."""
    held = prior.get("since")
    if since:
        since = _date(since, today)
        return min(since, held) if held else since
    return held or (_dt.date.fromisoformat(today) - _dt.timedelta(days=VISITS_DAYS)).isoformat()


def pull_visits(store, product: str, tag: str, now: float, since: str = "", run=None) -> dict:
    g = _growth()
    _check_target(product, tag)
    src = visit_source(store, product)
    today = g.day_of(now)
    since = window_start(load_campaigns(store).get(f"{product}:{tag}") or {}, since, today)
    rc, out = (run or run_ssh)(src["ssh"], remote_command(src, tag, int(_day_start(since))))
    if rc != 0:
        raise _error(f"ssh to the web server failed (exit {rc}); nothing was counted")
    covered_from, lines = split_answer(out)
    found = count_visits(lines, src, tag)
    with campaigns_lock(store):
        data = load_campaigns(store)                      # read again: the ssh call takes minutes
        c = _campaign(data, product, tag)
        held = dict(c)
        c["since"] = min(since, held.get("since") or since)
        lost = covered_from > held.get("log_ts", covered_from)
        c["days"] = merge_days(c.get("days") or {}, found, since, covered_from, g.iso(now), lost)
        # Complete when the oldest line is older than the window, or an earlier pull already covered the gap.
        bridged = bool(held.get("complete") and held.get("since") == c["since"]
                       and covered_from <= _ts(held.get("pulled")))
        c.update(complete=covered_from <= _day_start(c["since"]) or bridged, log_from=g.day_of(covered_from),
                 log_ts=covered_from, pulled=g.iso(now))
        total = sum(v.get("visits", 0) for d, v in c["days"].items() if d >= c["since"])
        merge_reading(c["readings"], today, {"visits": total}, "web-log", g.iso(now))
        save_campaigns(store, data)
    store.log("result", now, tag=tag, product=product, as_of=today, metrics={"visits": total}, source="web-log")
    return c


def _ts(s) -> float:
    return _growth().parse_ts(s) or 0.0


def floor_days(campaign: dict) -> list[str]:
    since = campaign.get("since") or ""
    return sorted(d for d, v in (campaign.get("days") or {}).items() if d >= since and v.get("at_least"))


# --- reading it back ---------------------------------------------------------------------------------

def funnel_text(date: str, nums: dict) -> str:
    """`visits 14 of 900 (1.6%) -> installs 2 of 14 (14.3%)`. A missing number or base is said, never filled in."""
    parts = []
    for key in ("views", "saves", "replies"):
        if key in nums:
            parts.append(f"{key} {nums[key]}")
    steps = []
    for key, base_key in FUNNEL:
        if key not in nums:
            continue
        base = base_of(nums) if base_key == "denominator" else nums.get(base_key)
        if not isinstance(base, int):
            steps.append(f"{key} {nums[key]} (no base)")
        elif base == 0 or nums[key] > base:
            steps.append(f"{key} {nums[key]} of {base}")
        else:
            steps.append(f"{key} {nums[key]} of {base} ({100 * nums[key] / base:.1f}%)")
    body = ", ".join(parts)
    if steps:
        body += ("; " if body else "") + " -> ".join(steps)
    return f"as of {date}: {body}" if body else "no numbers yet"


def same_day_funnel(readings: dict) -> str:
    """The newest reading as one funnel, then older numbers apart, so a ratio never mixes two dates."""
    if not readings:
        return "no numbers yet"
    date = max(readings)
    now_ = {k: v for k, v in readings[date].items() if k in METRICS}
    text = funnel_text(date, now_)
    _, every = latest(readings)
    older = [k for k in METRICS if k in every and k not in now_]
    if older:
        text += "; older: " + ", ".join(f"{k} {every[k]} ({max(d for d in readings if k in readings[d])})" for k in older)
    return text


def report(store, product: str = "") -> dict:
    posts = []
    for it in sorted(store.items().values(), key=lambda i: (i.get("published_at") or "", i["id"])):
        if it.get("status") != "published" or (product and it.get("product") != product):
            continue
        readings = item_readings(it)
        posts.append(dict(id=it["id"], product=it.get("product", ""), channel=channel_of(it),
                          published=_growth().local_day(it.get("published_at")) or "", url=it.get("published_url", ""),
                          cards=card_ids(it), readings=readings, card_row=card_row(it), angle=it.get("angle", "")))
    data = load_campaigns(store)
    for a in _growth().load_config(store)["angles"]:         # a configured angle tag lists before its first number
        if not product or a["product"] == product:
            data.setdefault(f"{a['product']}:{a['tag']}", {"product": a["product"], "tag": a["tag"], "readings": {}, "days": {}})
    campaigns = [c for _, c in sorted(data.items()) if not product or c.get("product") == product]
    return dict(posts=posts, campaigns=campaigns)


def render_report(rep: dict) -> str:
    L = []
    for p in rep["posts"]:
        L.append(f"{p['id']}  {p['channel']:<14} {p['product'] or '-':<12} published {p['published'] or '?'}  "
                 f"cards: {', '.join(p['cards']) or 'none'}" + (f"  angle: {p['angle']}" if p.get("angle") else ""))
        L.append(f"  {same_day_funnel(p['readings'])}")
    for c in rep["campaigns"]:
        L.append(f"tag {c['tag']}  {c['product']}  (shared link: not assigned to a post)")
        L.append(f"  {same_day_funnel(c.get('readings') or {})}")
        if c.get("since"):
            gap = "" if c.get("complete") else f"; the log starts {c.get('log_from')}, so earlier days may be missing"
            if floor_days(c):
                gap += f"; at least this many on {', '.join(floor_days(c))} (the log lost part of the day)"
            L.append(f"  web log: counted from {c['since']}, last pull {c.get('pulled')}{gap}")
    waiting = sum(1 for p in rep["posts"] if not p["readings"])
    if not L:
        return "no published items and no campaigns yet\n"
    L.append(f"{len(rep['posts'])} published, {waiting} without numbers, {len(rep['campaigns'])} campaign(s)")
    return "\n".join(L) + "\n"


# --- commands ----------------------------------------------------------------------------------------

def _print_cards(rows: list[tuple[str, str, str]]) -> int:
    rc = 0
    for cid, state, detail in rows:
        print(f"  card {cid}: {state} ({detail})")
        rc = 1 if state == "failed" else rc
    if any(state == "written" for _, state, _ in rows):
        print("  the card files changed on disk; commit them in the playbook's repo")
    return rc


def cmd_result(args) -> int:
    g = _growth()
    from . import startup
    store = g.Store()
    now = time.time()
    by = "agent" if startup.in_agent_session() else ""
    try:
        metrics = parse_metrics(args.metrics)
        if args.target.startswith("tag:"):
            c, date = record_campaign(store, args.product or "", args.target[4:], metrics, now, args.date or "", args.note or "", by)
            print(f"tag {c['tag']} ({c['product']}) {same_day_funnel(c['readings'])}")
            return 0
        if args.product:
            raise _error("--product goes with tag:TAG only; an item already names its product")
        it, date = record_item(store, args.target, metrics, now, args.date or "", args.note or "", by)
    except g.GrowthError as e:
        return g._fail(e)
    print(f"{it['id']} {same_day_funnel(item_readings(it))}")
    if not card_ids(it):
        print("  cites no playbook card; the numbers stay on the item")
        return 0
    row = card_row(it)
    if row is None:
        print("  no views and no denominator=, so no card row: a result without a base is not a result")
    elif row["date"] < date:
        print(f"  the reading of {date} has no views or denominator; the card keeps {row['date']}")
    return _print_cards(write_back(it))


def cmd_results(args) -> int:
    g = _growth()
    store = g.Store()
    rc = 0
    try:
        rep = report(store, args.product or "")
    except g.GrowthError as e:
        return g._fail(e)
    if args.sync:
        base = playbook.root()
        cards = playbook.load_all(base)[0] if base.exists() else []
        for p in rep["posts"]:
            it = store.get(p["id"])
            if p["cards"] and "readings" in (it.get("results") or {}):     # never measured: leave its cards alone
                p["sync"] = write_back(it, cards)
                rc = max(rc, int(any(s == "failed" for _, s, _ in p["sync"])))
    if args.json:
        print(json.dumps(rep, indent=2))
        return rc
    sys.stdout.write(render_report(rep))
    for p in rep["posts"]:
        if p.get("sync"):
            print(p["id"])
            _print_cards(p["sync"])
    return rc


def cmd_visits(args) -> int:
    g = _growth()
    store = g.Store()
    now = time.time()
    try:
        _check_target(args.product, args.tag)
        if args.dry:
            src = visit_source(store, args.product)
            prior = load_campaigns(store).get(f"{args.product}:{args.tag}") or {}
            since = window_start(prior, args.since or "", g.day_of(now))
            print(f"would run on {src['ssh']} (nothing sent):\n  {remote_command(src, args.tag, int(_day_start(since)))}")
            return 0
        if not net.gate("reading the web server log over ssh"):
            return 1
        c = pull_visits(store, args.product, args.tag, now, args.since or "")
    except g.GrowthError as e:
        return g._fail(e)
    days = {d: v for d, v in c["days"].items() if d >= c["since"]}
    for d, v in sorted(days.items()):
        print(f"  {d}  visits {v['visits']}" + (f"  (bots and previews skipped: {v['bots']})" if v.get("bots") else ""))
    total = sum(v["visits"] for v in days.values())
    print(f"tag {args.tag} ({args.product}): {total} tagged visit(s) since {c['since']}")
    if not c["complete"]:
        print(f"  the log starts {c['log_from']}: days before that are unknown, so this is a lower bound")
    if floor_days(c):
        print(f"  the log lost part of {', '.join(floor_days(c))}: at least this many on those days")
    return 0


def register(g) -> None:
    a = g.add_parser("result", help="record what a published item (or tag:TAG) brought: views=, saves=, replies=, visits=, installs=")
    a.set_defaults(fn=cmd_result)
    a.add_argument("target", metavar="ITEM|tag:TAG")
    a.add_argument("metrics", nargs="+", metavar="NAME=N",
                   help=f"{', '.join(METRICS)}; running totals as of the date; NAME=none removes one")
    a.add_argument("--date", metavar="YYYY-MM-DD", help="the day the numbers were read (default today)")
    a.add_argument("--product", help="with tag:TAG: the product the campaign sells")
    a.add_argument("--note", default="")

    a = g.add_parser("results", help="published items and campaigns with their numbers and bases")
    a.set_defaults(fn=cmd_results)
    a.add_argument("--product")
    a.add_argument("--sync", action="store_true", help="write held results to hook cards that have closed since")
    a.add_argument("--json", action="store_true")

    a = g.add_parser("visits", help="count visits to a tagged link in the product's own web server log (ssh, [[visits]])")
    a.set_defaults(fn=cmd_visits)
    a.add_argument("tag")
    a.add_argument("--product", required=True)
    a.add_argument("--since", metavar="YYYY-MM-DD", help=f"first day counted (default: the last pull's, else {VISITS_DAYS} days back)")
    a.add_argument("--dry", action="store_true", help="print the remote command; send nothing")
    a.add_argument("--allow-network", action="store_true", help="safe mode: allow the ssh call for this one run")
