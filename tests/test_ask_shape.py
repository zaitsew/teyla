"""The readable shape of an ask: headline, choices, source, hint. Generic English fixtures."""
from __future__ import annotations

import json
import pathlib

import pytest

from teyla import ask_shape, asks, state

NOW = 1_800_000_000.0
OLD_KEYS = {"id", "kind", "product", "title", "question", "context", "options", "archived", "link", "pr",
            "harness", "status", "ts", "age_s"}

LONG_Q = ("Which structure should the shop keep for every item and its parts, including where each part "
          "sits and why each one left, so that the owner can answer at a glance?")
OPTIONS = """decision: 02-items
question: %s
options:
  - id: item-with-exits
    recommended: true
    title: The item, its parts by place, and why each left
    summary: "You see the item. Parts are a count per place. Every part that leaves says why. This sentence is a long extra that should not fit into the limit of one hundred and sixty characters at all."
    user_does: Opens the item and sees the counts.
    removes_or_moves: Nothing is deleted.
    cost: Medium, because two screens merge.
    evidence:
      - "Rival app shows counts per place, with a long description of what it does (observation, rival.example, checked in May)"
  - id: plain
    title: Plain list
    summary: A list.
""" % LONG_Q


def design_ask(tmp_path: pathlib.Path, link: str = "") -> asks.Ask:
    d = tmp_path / "shop" / "Design" / "decisions" / "02-items"
    d.mkdir(parents=True)
    (d / "options.yaml").write_text(OPTIONS)
    return asks.Ask(id="d1", kind="question", product="shop", title="Design decision: Items", question="Long blob",
                    context="", options=["item-with-exits (recommended)", "plain"], when=NOW, archived=False,
                    link=link or (d / "card.md").as_uri(), pr="", harness=asks.DESIGN_HARNESS,
                    session=f"{tmp_path / 'shop'}::02-items")


def session_ask(**kw) -> asks.Ask:
    base = dict(id="s1", kind="question", product="shop", title="T", question="Which font? We need one soon. Pick.",
                context="", options=["Serif (recommended)", "Sans"], when=NOW, archived=False,
                link="claude://claude.ai/epitaxy/local_1", pr="", harness="claude-desktop", session="x")
    base.update(kw)
    return asks.Ask(**base)


REG = {"product": {"shop": {"name": "Shop"}}}


def test_design_card_mapping(tmp_path):
    d = design_ask(tmp_path).to_dict(NOW, reg=REG)
    assert d["headline"] == LONG_Q                    # a question is never cut
    first, second = d["choices"]
    assert first["id"] == "item-with-exits" and first["recommended"] is True and first["cost"] == "medium"
    assert len(first["summary"]) <= 160 and first["summary"].startswith("You see the item.")
    assert [x["label"] for x in first["details"]] == ["You do", "It changes", "Evidence"]
    assert all(len(x["text"]) <= 160 for x in first["details"])
    assert first["details"][2]["text"].endswith("(observation)")
    assert second["recommended"] is False and second["cost"] is None and second["details"] == []
    assert d["source"] == {"kind": "design-card", "label": "Shop design decision · 02-items/card.md",
                           "written_at": "2027-01-15T08:00:00Z", "open_label": "Open card"}
    assert d["hint"] is None
    assert OLD_KEYS <= set(d)


def test_design_card_hint(tmp_path):
    a = design_ask(tmp_path)
    p = tmp_path / "shop" / "Design" / "decisions" / "02-items" / "options.yaml"
    p.write_text(OPTIONS + "test_task: Try it for two minutes. Then say which felt faster.\n")
    assert a.to_dict(NOW, reg=REG)["hint"] == "Try it for two minutes."


def test_short_question_kept_whole(tmp_path):
    a = design_ask(tmp_path)
    p = tmp_path / "shop" / "Design" / "decisions" / "02-items" / "options.yaml"
    p.write_text(OPTIONS.replace(LONG_Q, "What does the shop keep?"))
    assert a.to_dict(NOW, reg=REG)["headline"] == "What does the shop keep?"


def test_session_ask_without_brief():
    d = session_ask().to_dict(NOW, reg=REG)
    assert d["headline"] == "Which font?"
    assert [c["title"] for c in d["choices"]] == ["Serif", "Sans"]
    assert [c["recommended"] for c in d["choices"]] == [True, False]
    assert d["choices"][0]["summary"] is None and d["choices"][0]["details"] == []
    assert d["source"]["kind"] == "claude-desktop" and d["source"]["label"] == "Claude session in Shop"
    assert d["source"]["open_label"] == "Open session" and d["source"]["written_at"]
    assert OLD_KEYS <= set(d)


def test_session_ask_with_brief_headline():
    d = session_ask().to_dict(NOW, reg=REG, headline="Which font should the shop use?")
    assert d["headline"] == "Which font should the shop use?"


def test_codex_and_code_labels_and_resume_command():
    c = session_ask(harness="codex", link="codex resume abc").to_dict(NOW, reg=REG)
    assert c["source"]["label"] == "Codex session in Shop" and c["source"]["open_label"] == "Open session"
    cc = session_ask(harness="claude-code", link="claude --resume abc").to_dict(NOW, reg=REG)
    assert cc["source"]["label"] == "Claude Code session in Shop"


def test_template_link_has_no_open_label():
    d = session_ask(link="claude --resume <session-id>").to_dict(NOW, reg=REG)
    assert d["source"]["open_label"] is None
    assert session_ask(link="").to_dict(NOW, reg=REG)["source"]["open_label"] is None


def test_reminder_and_gate():
    r = session_ask(kind="reminder", harness="teyla", title="Renew the licence by Friday now please ok", options=[],
                    link="").to_dict(NOW, reg=REG)
    assert r["source"]["kind"] == "reminder" and r["choices"] == [] and r["source"]["open_label"] is None
    g = session_ask(kind="gate", harness="teyla", options=["approve", "reject"], link="teyla inbox show 1").to_dict(NOW, reg=REG)
    assert g["source"]["kind"] == "gate" and [c["title"] for c in g["choices"]] == []
    o = session_ask(kind="question", harness="teyla", options=[], link="").to_dict(NOW, reg=REG)
    assert o["source"]["kind"] == "other"


def test_long_first_sentence_is_kept_whole_without_a_brief():
    q = "Should the app open on the collection first, or should it show one answer for tonight instead of that?"
    assert session_ask(question=q).to_dict(NOW, reg=REG)["headline"] == q


def test_long_brief_headline_is_rejected():
    long = " ".join(["word"] * 16) + "?"
    d = session_ask().to_dict(NOW, reg=REG, headline=long)
    assert d["headline"] == "Which font?"


def test_refine_marks_triage_default():
    row = session_ask(options=["Serif", "Sans"]).to_dict(NOW, reg=REG)
    ask_shape.refine(row, default="sans")
    assert [c["recommended"] for c in row["choices"]] == [False, True]


def test_validate_brief_rejects_a_long_headline():
    reply = {"brief": "Two things matter today.",
             "items": [{"id": "a", "rank": 1, "unblocks": "", "headline": " ".join(["word"] * 30) + "?"},
                       {"id": "b", "rank": 2, "unblocks": ""}]}
    ok = state.validate_brief(reply, {"a", "b"})
    assert ok["items"][0]["headline"] == "" and ok["items"][1]["headline"] == ""


def test_cached_headlines_and_json_row(tmp_path, monkeypatch):
    bc = state._brief_cache()
    bc.parent.mkdir(parents=True, exist_ok=True)
    bc.write_text(json.dumps({"brief": "x", "ask_ids_hash": "other", "items": [
        {"id": "s1", "rank": 1, "unblocks": "", "headline": "Which font should the shop use?"},
        {"id": "s2", "rank": 2, "unblocks": ""}]}))
    assert state.cached_headlines() == {"s1": "Which font should the shop use?"}
    out = json.loads(asks.render_json([session_ask()], NOW, reg=REG))
    row = out["items"][0]
    assert row["headline"] == "Which font should the shop use?" and OLD_KEYS <= set(row)


def test_missing_cache_gives_no_headlines():
    assert state.cached_headlines() == {}
