"""Positioning angles: config checks, rotation, the tagged link, refusal of an unknown angle (docs/GROWTH.md, "Angles")."""
from __future__ import annotations

import pytest

from teyla import growth, growth_angles as A, growth_formats as F, growth_results as R
from test_growth import DAY, NOW, env, make, master  # noqa: F401

ANGLES = """
[[visits]]
product = "alpha"
host = "alpha.example.com"
ssh = "deploy@web.example.com"

[[angle]]
product = "alpha"
name = "one-way"
landing = "https://alpha.example.com/get"

[[angle]]
product = "alpha"
name = "two-way"
tag = "two"
landing = "https://alpha.example.com/get"

[[angle]]
product = "alpha"
name = "three-way"
landing = "https://alpha.example.com/get"
"""


def raw_cfg(text):
    import tomllib
    angles, visits, errors = A.parse(tomllib.loads(text))
    return dict(angles=angles, visits=visits), errors


def test_config_rows_and_defaults():
    cfg, errors = raw_cfg(ANGLES)
    assert errors == []
    assert [(a["name"], a["tag"]) for a in cfg["angles"]] == [("one-way", "one-way"), ("two-way", "two"), ("three-way", "three-way")]


@pytest.mark.parametrize("row,why", [
    ('product = "alpha"\nname = "Bad Name"', "lower case"),
    ('product = "alpha"\nname = "one-way"\nlanding = "https://alpha.example.com/get"', "unique"),
    ('product = "alpha"\nname = "x-y"\ntag = "one-way"\nlanding = "https://alpha.example.com/get"', "unique"),
    ('product = "beta"\nname = "no-landing"', "`landing`"),
    ('product = "beta"\nname = "http-site"\nlanding = "http://beta.example.com/"', "https"),
    ('product = "beta"\nname = "query-site"\nlanding = "https://beta.example.com/?x=1"', "no query"),
    ('name = "no-product"', "needs `product`"),
])
def test_bad_rows_are_reported_and_skipped(row, why):
    cfg, errors = raw_cfg(ANGLES + f"\n[[angle]]\n{row}\n")
    assert len(cfg["angles"]) == 3
    assert len(errors) == 1 and why in errors[0]


def test_a_landing_row_needs_no_visits_row():
    cfg, errors = raw_cfg('[[angle]]\nproduct = "beta"\nname = "solo"\nlanding = "https://beta.example.com/start"')
    assert errors == [] and A.link(cfg, "beta", "solo") == "https://beta.example.com/start?ref=solo"


def test_link_uses_the_landing_and_the_visits_param():
    cfg, _ = raw_cfg(ANGLES.replace('host = "alpha.example.com"', 'host = "alpha.example.com"\nparam = "src"'))
    assert A.link(cfg, "alpha", "two-way") == "https://alpha.example.com/get?src=two"
    assert A.link(cfg, "alpha", "nope") == "" and A.link(cfg, "beta", "one-way") == ""


def test_unknown_angle_is_refused_with_the_allowed_ones():
    cfg, _ = raw_cfg(ANGLES)
    with pytest.raises(A.AngleError, match="allowed: one-way, two-way, three-way"):
        A.check(cfg, "alpha", "made-up")
    with pytest.raises(A.AngleError, match="no \\[\\[angle\\]\\] rows"):
        A.check(cfg, "beta", "one-way")


def test_set_angle_command_refuses_unknown_and_clears(env):
    store, cfg = make(extra=ANGLES)
    m = master(store)
    with pytest.raises(growth.GrowthError, match="unknown angle"):
        growth.set_angle(store, cfg, m["id"], "made-up", NOW)
    assert "angle" not in store.get(m["id"])
    assert growth.set_angle(store, cfg, m["id"], "two-way", NOW)["angle"] == "two-way"
    assert "angle" not in growth.set_angle(store, cfg, m["id"], "none", NOW)


def test_load_config_lists_a_bad_angle_in_errors(env):
    store, cfg = make(extra=ANGLES + '\n[[angle]]\nproduct = "alpha"\nname = "X"\n')
    assert len(cfg["angles"]) == 3 and "lower case" in cfg["errors"][0]


def test_rotation_visits_every_angle_before_repeating(env):
    store, cfg = make(channels=("x-en",), extra=ANGLES)
    got = []
    for i in range(4):
        master(store, f"Idea {i}")
        day = f"2026-11-{10 + i}"
        item = growth.plan(store, cfg, day, NOW + i)[0]["item"]
        got.append(item["angle"])
    assert got == ["one-way", "two-way", "three-way", "one-way"]


def test_rotation_within_one_plan_run_and_for_a_dry_plan(env):
    store, cfg = make(channels=("x-en", "linkedin-en", "threads-en"), extra=ANGLES)
    master(store, "Idea one")
    rows = growth.plan(store, cfg, DAY, NOW, commit=False)
    assert [r["item"]["angle"] for r in rows] == ["one-way", "two-way", "three-way"]


def test_an_angle_on_the_idea_is_copied_and_not_rotated(env):
    store, cfg = make(channels=("x-en", "linkedin-en"), extra=ANGLES)
    master(store, "Idea one", angle="three-way")
    rows = growth.plan(store, cfg, DAY, NOW)
    assert [r["item"]["angle"] for r in rows] == ["three-way", "three-way"]


def test_a_product_without_angles_gets_none(env):
    store, cfg = make(channels=("x-en",), extra=ANGLES)
    master(store, "Idea one", product="beta")
    assert "angle" not in growth.plan(store, cfg, DAY, NOW)[0]["item"]


def test_the_cta_builds_the_tagged_link_and_strips_the_models(env):
    store, cfg = make(extra=ANGLES)
    item = dict(format="worklog", product="alpha", platform="x", angle="two-way", tags=[])
    cta = F.resolve(item, cfg)
    assert (cta["kind"], cta["link"]) == ("angle", "https://alpha.example.com/get?ref=two")
    item.update(cta=cta, first_comment="Two people, one plan. https://evil.example/x")
    F.apply_cta(item)
    assert item["first_comment"] == "Two people, one plan. https://alpha.example.com/get?ref=two"


def test_an_ask_of_its_own_keeps_it_and_adds_no_angle_link(env):
    store, cfg = make(extra=ANGLES)
    cta = F.resolve(dict(format="case-study", product="alpha", platform="x", angle="two-way"), cfg)
    assert cta["kind"] == "talk" and cta["link"] == ""


def test_a_removed_angle_builds_no_link_and_says_so(env):
    store, cfg = make(extra=ANGLES)
    cta = F.resolve(dict(format="worklog", product="alpha", platform="x", angle="gone"), cfg)
    assert cta["kind"] == "none" and cta["link"] == "" and "not in the growth config" in cta["note"]


def test_results_list_every_configured_tag(env):
    store, cfg = make(extra=ANGLES)
    rep = R.report(store, "alpha")
    assert [c["tag"] for c in rep["campaigns"]] == ["one-way", "three-way", "two"]
    assert R.report(store, "beta")["campaigns"] == []
    assert "no numbers yet" in R.render_report(rep)


def test_an_unparsable_landing_is_reported_not_raised():
    cfg, errors = raw_cfg('[[angle]]\nproduct = "beta"\nname = "broken"\nlanding = "https://[invalid/get"')
    assert cfg["angles"] == [] and "`landing`" in errors[0]


def test_a_drafted_item_keeps_its_angle(env):
    store, cfg = make(extra=ANGLES)
    m = master(store)
    m["body"] = "Already drafted."
    store.save(m, NOW)
    with pytest.raises(growth.GrowthError, match="already drafted"):
        growth.set_angle(store, cfg, m["id"], "two-way", NOW)
