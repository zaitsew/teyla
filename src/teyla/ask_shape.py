"""The readable shape of an ask: `headline`, `choices`, `source` and `hint`, added to every row of
`teyla asks --json` and `teyla state --json`. All four are optional for a client; every older field
stays as it was. Design cards read the decision's options.yaml; a session ask uses the model brief's
headline when one is cached, else the first sentence of the question."""
from __future__ import annotations

import pathlib
import re

HEADLINE_WORDS = 15            # only the model brief is held to it
SUMMARY_CHARS = 160
DETAIL_CHARS = 160
HINT_CHARS = 200
_MARK = re.compile(r"\s*\(recommended\)\s*$", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_NOTE = re.compile(r"\s*\((?:observation|second opinion|derived)[^)]*\)\s*$", re.I)

KIND_BY_HARNESS = {"teyla-design": "design-card", "claude-desktop": "claude-desktop",
                   "claude-code": "claude-code", "codex": "codex"}
LABEL_BY_HARNESS = {"claude-desktop": "Claude session in", "claude-code": "Claude Code session in",
                    "codex": "Codex session in"}


def _flat(text) -> str:
    return " ".join(str(text or "").split())


def first_sentence(text: str) -> str:
    return _SENTENCE.split(_flat(text), maxsplit=1)[0]


def brief_headline(text) -> str:
    """The model's headline when it is a plain question of at most 15 words; "" otherwise (the caller
    then falls back to the full question). A question is never cut: a cut can change its meaning."""
    t = _flat(text)
    return t if t and len(t.split()) <= HEADLINE_WORDS else ""


def cut_chars(text, n: int) -> str:
    """Whole sentences while they fit in n characters; a first sentence that is too long is cut at a
    word and ends with an ellipsis."""
    t = _flat(text)
    if len(t) <= n:
        return t
    out = ""
    for s in _SENTENCE.split(t):
        nxt = f"{out} {s}".strip()
        if len(nxt) > n:
            break
        out = nxt
    if out:
        return out
    return t[:n - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def _evidence(text) -> str:
    t = _flat(text)
    m = _NOTE.search(t)
    note = ""
    if m:
        note = " (" + _flat(m.group(0)).strip("() ").split(",")[0] + ")"
        t = t[:m.start()]
    room = DETAIL_CHARS - len(note)
    if len(t) > room:
        t = t[:room - 1].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"
    return t + note


def real_link(link) -> bool:
    """A link the owner can open or copy: not empty, not a template with <...> in it."""
    s = str(link or "").strip()
    return bool(s) and not re.search(r"<[^>]*>", s)


def _design_data(a) -> dict:
    from . import design_cycle
    repo, _, did = str(a.session).rpartition("::")
    try:
        return design_cycle.load_options(pathlib.Path(repo), did)
    except (design_cycle.DesignError, OSError, ValueError):
        return {}


def _design_choice(o: dict) -> dict:
    details = []
    for label, key in (("You do", "user_does"), ("It changes", "removes_or_moves")):
        if _flat(o.get(key)):
            details.append({"label": label, "text": cut_chars(o[key], DETAIL_CHARS)})
    ev = o.get("evidence")
    if isinstance(ev, list) and ev and _flat(ev[0]):
        details.append({"label": "Evidence", "text": _evidence(ev[0])})
    cost = re.sub(r"[^\w-]", "", (_flat(o.get("cost")).split(" ") or [""])[0]).lower()
    return {"id": str(o.get("id") or ""), "title": _flat(o.get("title")) or str(o.get("id") or ""),
            "summary": cut_chars(o["summary"], SUMMARY_CHARS) if _flat(o.get("summary")) else None,
            "recommended": o.get("recommended") is True, "cost": cost or None, "details": details}


def _plain_choice(text: str, default: str = "") -> dict:
    t = _flat(text)
    rec = bool(_MARK.search(t))
    title = _MARK.sub("", t).strip()
    rec = rec or bool(default and title.lower() == _flat(default).lower())
    return {"id": title, "title": title, "summary": None, "recommended": rec, "cost": None, "details": []}


def shape(a, reg: dict, *, headline: str = "", default: str = "") -> dict:
    """The four new keys for ask `a`. `headline` is the model brief's, `default` the proposed answer."""
    harness = a.harness
    hint = None
    choices: list = []
    written = None
    from . import asks
    written = asks._iso(a.when) if a.when else None
    product_name = asks.display_name(reg, a.product)
    open_label = "Open session" if real_link(a.link) and harness in LABEL_BY_HARNESS else None
    if harness == asks.DESIGN_HARNESS:
        data = _design_data(a)
        head = _flat(data.get("question")) or first_sentence(a.question)
        opts = [o for o in data.get("options") or [] if isinstance(o, dict)]
        choices = [_design_choice(o) for o in opts]
        t = _flat(data.get("test_task"))
        hint = cut_chars(first_sentence(t) or t, HINT_CHARS) if t else None
        did = str(a.session).rpartition("::")[2]
        kind, label = "design-card", f"{product_name} design decision · {did}/card.md"
        open_label = "Open card" if real_link(a.link) else None
    elif harness in LABEL_BY_HARNESS:
        head = brief_headline(headline) or first_sentence(a.question)
        choices = [_plain_choice(o, default) for o in a.options]
        kind, label = KIND_BY_HARNESS[harness], f"{LABEL_BY_HARNESS[harness]} {product_name}"
    else:
        head = _flat(a.title) or first_sentence(a.question)
        kind = a.kind if a.kind in ("reminder", "gate") else "other"
        label = {"reminder": "Reminder", "gate": "Gated run waiting for approval"}.get(kind, "Teyla")
        open_label = None
    return {"headline": head or None, "choices": choices, "hint": hint,
            "source": {"kind": kind, "label": label, "written_at": written, "open_label": open_label}}


def refine(row: dict, headline: str = "", default: str = "") -> None:
    """Fill a built row (a `ranked` dict) from the model brief: its headline for a session ask, and the
    triage default as the recommended choice when none is marked."""
    if headline and row.get("harness") != "teyla-design" and row.get("source", {}).get("kind") in (
            "claude-desktop", "claude-code", "codex"):
        row["headline"] = brief_headline(headline) or row.get("headline")
    ch = row.get("choices") or []
    if default and ch and not any(c["recommended"] for c in ch):
        for c in ch:
            if c["title"].lower() == _flat(default).lower():
                c["recommended"] = True
