"""Positioning angles (docs/GROWTH.md, "Angles"). A product has a few angles; each has a link tag. An idea or an item may
carry one, the planner rotates them, and the code builds the tagged link: `<landing>?<param>=<tag>`. The model never writes it.

The allowed angles come from the owner's growth config, never from free text:

    [[angle]]
    product = "myapp"
    name = "partner-plan"          # what an idea or item carries
    tag = "partner-plan"           # the link tag; default: the name
    landing = "https://example.com/get"   # the page the link opens; required

No import of `growth` here: it imports this module.
"""
from __future__ import annotations

import re
import urllib.parse

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
PARAM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
CTA_KINDS = ("none", "early-access")      # a format with its own ask (talk, follow, research, founder question) keeps it


class AngleError(Exception):
    """A usage error; the message says what to fix."""


def parse(raw: dict) -> tuple[list[dict], dict[str, dict], list[str]]:
    """(angles in config order, {product: {host, param}} from the `[[visits]]` rows, errors) from the raw config.toml."""
    errors: list[str] = []
    visits: dict[str, dict] = {}
    for r in raw.get("visits") or []:
        if isinstance(r, dict) and isinstance(r.get("product"), str) and r["product"] not in visits:
            visits[r["product"]] = dict(host=str(r.get("host") or ""), param=str(r.get("param") or "ref"))
    angles: list[dict] = []
    seen: set[tuple[str, str]] = set()
    tags: set[tuple[str, str]] = set()
    for r in raw.get("angle") or []:
        if not isinstance(r, dict):
            errors.append("[[angle]] rows must be tables")
            continue
        product, name = str(r.get("product") or "").lower(), str(r.get("name") or "")
        tag = str(r.get("tag") or name)
        landing = str(r.get("landing") or "").strip()
        label = f"[[angle]] {product or '?'}/{name or '?'}"
        if not product or not NAME_RE.match(name) or not NAME_RE.match(tag):
            errors.append(f"{label}: needs `product`, a `name` and a `tag` of 2 to 40 lower case letters, digits and hyphens")
            continue
        if (product, name) in seen or (product, tag) in tags:
            errors.append(f"{label}: the name and the tag must be unique within a product")
            continue
        try:
            p = urllib.parse.urlsplit(landing)
        except ValueError:
            p = urllib.parse.urlsplit("")
        if p.scheme != "https" or not p.netloc or p.query or p.fragment:
            errors.append(f"{label}: `landing` must be an https address with no query")
            continue
        seen.add((product, name))
        tags.add((product, tag))
        angles.append(dict(product=product, name=name, tag=tag, landing=landing))
    return angles, visits, errors


def for_product(cfg: dict, product: str) -> list[dict]:
    return [a for a in cfg.get("angles") or [] if a["product"] == str(product or "").lower()]


def check(cfg: dict, product: str, name: str) -> dict:
    """The configured angle `name` of `product`, or an AngleError that lists what is allowed."""
    rows = for_product(cfg, product)
    for a in rows:
        if a["name"] == name:
            return a
    allowed = ", ".join(a["name"] for a in rows)
    raise AngleError(f"unknown angle {name!r} for {product or 'no product'}: " + (f"allowed: {allowed}" if rows else
                     "the product has no [[angle]] rows in the growth config"))


def link(cfg: dict, product: str, name: str) -> str:
    """`<landing>?<param>=<tag>` for a configured angle, or "" when it is not configured or its landing cannot be built."""
    try:
        a = check(cfg, product, name)
    except AngleError:
        return ""
    visit = (cfg.get("visits") or {}).get(a["product"], {})
    param = visit.get("param") or "ref"
    if not PARAM_RE.match(param):
        return ""
    p = urllib.parse.urlsplit(a["landing"])
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path or "/", urllib.parse.urlencode([(param, a["tag"])]), ""))


def next_angle(cfg: dict, product: str, items, picked=()) -> str:
    """The least recently used angle of `product`: one no item carries comes first (config order breaks ties), then the one
    whose newest item is oldest. `picked` are angles chosen earlier in the same plan run; they count as newest."""
    rows = for_product(cfg, product)
    if not rows:
        return ""
    last: dict[str, str] = {}
    for it in items:
        n = it.get("angle")
        if n and it.get("product") == product and it.get("status") != "rejected" and it.get("platform") != "master":
            last[n] = max(last.get(n, ""), str(it.get("created") or ""))
    for i, n in enumerate(picked):
        last[n] = "~" + format(i, "06d")
    return min(rows, key=lambda a: (last.get(a["name"], ""), rows.index(a)))["name"]
