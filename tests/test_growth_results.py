"""`teyla growth result | results | visits` (docs/GROWTH.md, Results). No network: ssh is a fake."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import subprocess
import time

import pytest

from teyla import cli, growth, growth_results as r, playbook

NOW = dt.datetime(2026, 12, 10, 12, 0).timestamp()
SOURCE = '[[visits]]\nproduct = "myapp"\nhost = "app.example.com"\nssh = "deploy@web.example.com"\n'


def run(*argv: str) -> int:
    return cli.main(["growth", *argv])


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    s = growth.Store()
    s.ensure()
    return s


def published(store, cards=("demand-one-line",), day="2026-12-01", status="published") -> str:
    it = growth.make_item(store, NOW, kind="clip", format="spec-product", idea="a reel", platform="instagram",
                          language="en", product="myapp")
    it.update(status=status, published_url="https://example.com/p/1", published_at=f"{day}T09:00:00",
              playbook_cards=list(cards))
    store.save(it, NOW)
    return it["id"]


def card(status="adopted", kind="hook", cid="demand-one-line") -> playbook.Card:
    meta = {"id": cid, "domain": "demand", "kind": kind, "status": status, "job": "see the day", "surface": "reel",
            "platform": "ios", "mechanism": "Show the line before and after.", "refuse": "Their colours.",
            "evidence": [{"product": "Example", "url": "https://example.com", "seen": "2026-11-28", "what": "Seen.",
                          "observed": True}], "added_by": "claude", "created": "2026-11-28"}
    if kind == "hook":
        meta.update(line="One line.", format="reel-15s", promise="A new line.", proof="A page.", cta="Look.")
    if status in ("candidate", "trial"):
        meta.update(problem={"product": "myapp", "text": "Seen.", "pointer": "intent myapp"}, severity=2, confidence="low")
    if status == "trial":
        meta["trial"] = {"hypothesis": "h", "metric": "visits", "baseline": 0, "threshold": 5, "direction": "up",
                         "window_days": 14, "guardrails": "none", "review_by": "2026-12-18", "variants": ["a", "b"],
                         "approved": "2026-12-01"}
    if status in playbook.CLOSED:
        meta["verdict"] = {"result": status, "numbers": "see results", "date": "2026-12-09", "pr": None}
    path = playbook.cards_dir() / "demand" / f"{cid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    c = playbook.Card(path, meta, "Body.")
    playbook.write_card(c)
    return c


def results_of(c) -> list:
    return playbook.read_card(c.path).meta.get("results") or []


def ledger(store) -> list:
    return [x for x in growth.Store().ledger() if x["ev"] == "result"]


# --- numbers ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["views", "views=1.2k", "views=1,200", "views=-1", "likes=3", "views=", "visits=1e3"])
def test_bad_numbers_are_refused(bad):
    with pytest.raises(growth.GrowthError):
        r.parse_metrics([bad])


def test_aliases_and_a_double_name():
    assert r.parse_metrics(["named_replies=2", "of=10", "views=none"]) == {"replies": 2, "denominator": 10, "views": None}
    with pytest.raises(growth.GrowthError):
        r.parse_metrics(["replies=1", "named_replies=2"])


def test_manual_result_lands_on_the_item_the_ledger_and_the_closed_card(store, capsys):
    c, i = card(), published(store)
    assert run("result", i, "views=900", "saves=8", "replies=1", "visits=14", "--date", "2026-12-08") == 0
    assert results_of(c) == [{"date": "2026-12-08", "channel": "instagram-en", "growth_item": i, "denominator": 900,
                              "views": 900, "saves": 8, "named_replies": 1, "visits": 14}]
    assert playbook.read_card(c.path).problems() == []
    reading = growth.Store().get(i)["results"]["readings"]["2026-12-08"]
    assert reading["views"] == 900 and reading["sources"]["views"] == "manual"
    assert ledger(store)[0]["metrics"]["visits"] == 14
    assert "visits 14 of 900 (1.6%)" in capsys.readouterr().out


def test_a_newer_reading_replaces_the_row_and_never_adds_a_second(store):
    c, i = card(), published(store)
    run("result", i, "views=100", "--date", "2026-12-02")
    run("result", i, "views=300", "saves=2", "--date", "2026-12-08")
    run("result", i, "visits=4", "--date", "2026-12-08")          # the same day merges
    assert [(x["date"], x["views"], x["saves"], x["visits"]) for x in results_of(c)] == [("2026-12-08", 300, 2, 4)]


def test_rows_of_other_items_stay(store):
    c, a, b = card(), published(store), published(store)
    run("result", a, "views=10")
    run("result", b, "views=20")
    run("result", a, "views=30")
    assert {x["growth_item"]: x["views"] for x in results_of(c)} == {a: 30, b: 20}


def test_no_base_no_card_row_and_the_card_keeps_the_last_whole_reading(store, capsys):
    c, i = card(), published(store)
    run("result", i, "saves=3")
    assert results_of(c) == [] and "no card row" in capsys.readouterr().out
    run("result", i, "views=50", "--date", "2026-12-03")
    run("result", i, "visits=7")
    assert results_of(c) == [{"date": "2026-12-03", "channel": "instagram-en", "growth_item": i, "denominator": 50,
                              "views": 50}]
    assert "the card keeps 2026-12-03" in capsys.readouterr().out


def test_an_explicit_denominator_stands_in_for_views(store):
    c, i = card(), published(store)
    run("result", i, "visits=3", "denominator=40")
    assert results_of(c)[0]["denominator"] == 40 and "views" not in results_of(c)[0]


def test_none_takes_a_wrong_number_back_from_the_card(store):
    c, i = card(), published(store)
    run("result", i, "views=999")
    assert run("result", i, "views=none") == 0
    assert results_of(c) == [] and growth.Store().get(i)["results"] == {"readings": {}}


def test_sync_takes_back_a_row_whose_write_failed(store, monkeypatch):
    c, i = card(), published(store)
    run("result", i, "views=999")
    real = playbook.write_card

    def broken(_):
        raise OSError("disk full")
    monkeypatch.setattr(playbook, "write_card", broken)
    assert run("result", i, "views=none") == 1 and results_of(c)
    monkeypatch.setattr(playbook, "write_card", real)
    assert run("results", "--sync") == 0
    assert results_of(c) == []


def test_sync_leaves_the_cards_of_an_unmeasured_item_alone(store):
    c, i = card(), published(store)
    row = {"date": "2026-12-02", "channel": "instagram-en", "growth_item": i, "denominator": 5}
    c.meta["results"] = [row]
    playbook.write_card(c)
    assert run("results", "--sync") == 0
    assert results_of(c) == [row]


@pytest.mark.parametrize("status", ["seen", "candidate", "trial"])
def test_an_open_card_holds_the_result_until_it_closes(store, status, capsys):
    c, i = card(status=status), published(store)
    assert run("result", i, "views=10") == 0
    assert results_of(c) == [] and f"held (the card is `{status}`" in capsys.readouterr().out
    c.path.unlink()
    c = card(status="inconclusive")
    assert run("results", "--sync") == 0
    assert results_of(c)[0]["views"] == 10
    assert run("results", "--sync") == 0
    assert len(results_of(c)) == 1 and "unchanged" in capsys.readouterr().out


def test_a_pattern_card_and_a_missing_card(store, capsys):
    card(kind="pattern", cid="demand-pattern")
    i = published(store, cards=("demand-pattern", "demand-gone"))
    assert run("result", i, "views=10") == 1
    out = capsys.readouterr().out
    assert "a pattern card takes no results" in out and "no such card" in out


def test_none_fit_stays_on_the_item(store, capsys):
    i = published(store, cards=("none fit",))
    assert run("result", i, "views=10") == 0
    assert "cites no playbook card" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [("--date", "2026-12-11"), ("--date", "2026-11-30"), ("--date", "yesterday"),
                                  ("--product", "myapp")])
def test_refused_dates_and_flags(store, argv):
    i = published(store)
    assert run("result", i, "views=1", *argv) == 2
    assert ledger(store) == []


def test_an_unpublished_item_has_no_results(store, capsys):
    i = published(store, status="approved")
    assert run("result", i, "views=1") == 2
    assert "only a published item" in capsys.readouterr().err


def test_an_agent_session_is_recorded_as_such(store, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    i = published(store)
    run("result", i, "views=1")
    assert ledger(store)[0]["source"] == "manual-agent"


# --- campaigns and the report -------------------------------------------------------------------------

def test_a_tag_keeps_its_numbers_off_every_post(store, capsys):
    c, i = card(), published(store)
    assert run("result", "tag:partner-plan", "--product", "myapp", "visits=40", "installs=5", "first_plans=2",
               "returns=1") == 0
    assert results_of(c) == [] and not growth.Store().get(i)["results"]
    assert run("results") == 0
    out = capsys.readouterr().out
    assert "installs 5 of 40 (12.5%) -> first_plans 2 of 5 (40.0%) -> returns 1 of 2 (50.0%)" in out
    assert "1 published, 1 without numbers, 1 campaign(s)" in out


def test_a_tag_needs_a_product_and_a_plain_name(store):
    assert run("result", "tag:partner-plan", "visits=1") == 2
    assert run("result", "tag:Bad Tag", "--product", "myapp", "visits=1") == 2


def test_a_ratio_never_mixes_two_dates():
    text = r.same_day_funnel({"2026-12-01": {"views": 100}, "2026-12-08": {"visits": 5}})
    assert text == "as of 2026-12-08: visits 5 (no base); older: views 100 (2026-12-01)"


def test_results_json(store, capsys):
    i = published(store)
    run("result", i, "views=7")
    capsys.readouterr()
    assert run("results", "--json") == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["posts"][0]["card_row"]["denominator"] == 7 and rep["campaigns"] == []


def test_a_broken_campaign_file_is_never_overwritten(store):
    r.campaigns_path(store).write_text("{broken")
    assert run("result", "tag:partner-plan", "--product", "myapp", "visits=1") == 2
    assert r.campaigns_path(store).read_text() == "{broken"


# --- the web server log -------------------------------------------------------------------------------

def line(day="2026-12-05", ip="198.51.100.1", ua="Mozilla/5.0 (iPhone) Instagram 300", uri="/?ref=partner-plan",
         host="app.example.com", method="GET", status=200) -> str:
    ts = dt.datetime.fromisoformat(f"{day}T10:00:00").timestamp()
    return json.dumps({"ts": ts, "msg": "handled request", "status": status,
                       "request": {"client_ip": ip, "host": host, "method": method, "uri": uri,
                                   "headers": {"User-Agent": [ua]}}})


def answer(lines, first="2026-09-12") -> str:
    ts = dt.datetime.fromisoformat(f"{first}T00:00:00").timestamp()
    return "\n".join([f'"ts":{ts}', "---", *lines, f"{r.END} 0"]) + "\n"


def fake(lines, first="2026-09-12", seen=None):
    def go(target, command):
        if seen is not None:
            seen.append((target, command))
        return 0, answer(lines, first)
    return go


def test_only_people_who_loaded_the_tagged_page_count():
    src = {"host": "app.example.com", "param": "ref"}
    lines = [line(), line(),                                            # the same client twice: one visit
             line(ip="198.51.100.2"),
             line(ua="facebookexternalhit/1.1"), line(ua="TelegramBot (like TwitterBot)"), line(ua=""),
             line(uri="/?ref=partner-plan-old"), line(uri="/?utm=partner-plan"), line(uri="/partner-plan"),
             line(host="other.example.com"), line(method="HEAD"), line(status=308), "not json partner-plan", "7"]
    assert r.count_visits(lines, src, "partner-plan") == {"2026-12-05": {"visits": 2, "bots": 3}}


def test_visits_are_counted_stored_without_addresses_and_pulled_again(store, monkeypatch, capsys):
    store.config_path.write_text(SOURCE)
    seen: list = []
    monkeypatch.setattr(r, "run_ssh", fake([line(), line(day="2026-12-06", ip="198.51.100.2")], seen=seen))
    assert run("visits", "partner-plan", "--product", "myapp") == 0
    assert "2 tagged visit(s) since 2026-11-12" in capsys.readouterr().out
    assert seen[0][0] == "deploy@web.example.com" and "docker logs --since" in seen[0][1]
    c = r.load_campaigns(store)["myapp:partner-plan"]
    assert c["complete"] and c["readings"]["2026-12-10"]["visits"] == 2
    assert c["readings"]["2026-12-10"]["sources"] == {"visits": "web-log"}
    saved = r.campaigns_path(store).read_text() + store.ledger_path.read_text()
    assert "198.51.100" not in saved and "Mozilla" not in saved


def test_a_recreated_container_never_shrinks_a_counted_day(store):
    store.config_path.write_text(SOURCE)
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line(), line(ip="198.51.100.2")]))
    c = r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line(day="2026-12-09")], first="2026-12-08"))
    assert {d: v["visits"] for d, v in c["days"].items()} == {"2026-12-05": 2, "2026-12-09": 1}
    assert c["readings"]["2026-12-10"]["visits"] == 3
    assert c["complete"]                           # the new log still reaches back past the last pull: no gap


def test_a_log_that_reaches_back_to_the_last_pull_stays_complete(store):
    store.config_path.write_text(SOURCE)
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line()]))
    c = r.pull_visits(store, "myapp", "partner-plan", NOW + 86400, run=fake([], first="2026-12-08"))
    assert c["complete"] and c["days"]["2026-12-05"]["visits"] == 1


def test_a_gap_between_the_last_pull_and_the_log_is_said(store):
    store.config_path.write_text(SOURCE)
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line()]))
    c = r.pull_visits(store, "myapp", "partner-plan", NOW + 5 * 86400, run=fake([], first="2026-12-12"))
    assert not c["complete"] and c["days"]["2026-12-05"]["visits"] == 1


@pytest.mark.parametrize("exit_code", [0, 1])
def test_the_remote_command_reports_a_failed_second_read(tmp_path, exit_code):
    """Run the real shell text against a fake `docker` whose `--since` read exits with `exit_code`."""
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\n"
                      "echo '{\"ts\":1.5,\"msg\":\"partner-plan\"}'\n"
                      f'[ "$2" = --since ] && exit {exit_code}\n'
                      "exit 0\n")
    docker.chmod(0o755)
    command = r.remote_command({"container": "caddy"}, "partner-plan", 0)
    out = subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"}).stdout
    if exit_code:
        with pytest.raises(growth.GrowthError):
            r.split_answer(out)
    else:
        assert r.split_answer(out) == (1.5, ['{"ts":1.5,"msg":"partner-plan"}'])


def run_log_read(tmp_path, log):
    """Run the real shell text for a `log` source; the fake `docker exec C sh -c S` runs S here."""
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\n[ "$1" = exec ] || exit 9\nshift 2\nexec "$@"\n')
    docker.chmod(0o755)
    command = r.remote_command({"container": "caddy", "log": str(log)}, "partner-plan", 0)
    return subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                          env={"PATH": f"{tmp_path}:/usr/bin:/bin"}).stdout


def test_a_rolled_log_file_is_read_oldest_first(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "access-2026-12-01T00-00-00.000-time.log.gz").write_bytes(gzip.compress(b'{"ts":1.5,"m":"partner-plan"}\n'))
    (folder / "access-2026-12-02T00-00-00.000-time.log").write_text('{"ts":2.5,"m":"partner-plan"}\n')
    (folder / "access.log").write_text('{"ts":3.5,"m":"partner-plan"}\n{"ts":4.5,"m":"other"}\n')
    first, lines = r.split_answer(run_log_read(tmp_path, folder / "access.log"))
    assert first == 1.5
    assert [line_[:9] for line_ in lines] == ['{"ts":1.5', '{"ts":2.5', '{"ts":3.5']


def test_a_log_with_only_its_live_file_reads(tmp_path):
    (tmp_path / "access.log").write_text('{"ts":3.5,"m":"x"}\n')
    assert r.split_answer(run_log_read(tmp_path, tmp_path / "access.log")) == (3.5, [])


@pytest.mark.parametrize("broken", ["missing", "corrupt"])
def test_a_log_file_that_does_not_read_is_not_zero_visits(tmp_path, broken):
    if broken == "corrupt":
        (tmp_path / "access-2026-12-01T00-00-00.000-time.log.gz").write_bytes(b"not gzip")
        (tmp_path / "access.log").write_text('{"ts":3.5,"m":"partner-plan"}\n')
    else:                                                     # a closed file alone: the live one is gone
        (tmp_path / "access-2026-12-01T00-00-00.000-time.log").write_text('{"ts":1.5,"m":"partner-plan"}\n')
    with pytest.raises(growth.GrowthError):
        r.split_answer(run_log_read(tmp_path, tmp_path / "access.log"))


@pytest.mark.parametrize("action", ["rotate", "compress"])
def test_a_rotation_during_the_read_counts_nothing(tmp_path, action):
    """The fake `cat` moves a file away while it reads, as the server's rotation or compression does. It acts on its
    third call: the first call of the second read, whose exit code is the one that counts."""
    folder = tmp_path / "logs"
    folder.mkdir()
    closed, live = folder / "access-2026-12-02T00-00-00.000-time.log", folder / "access.log"
    closed.write_text('{"ts":2.5,"m":"partner-plan"}\n')
    live.write_text('{"ts":3.5,"m":"partner-plan"}\n')
    move = (f'mv {live} {folder}/access-2026-12-03T00-00-00.000-time.log; : > {live}' if action == "rotate"
            else f'mv {closed} {closed}.gz')
    cat = tmp_path / "cat"
    cat.write_text(f'#!/bin/sh\necho x >> {tmp_path}/calls\n/bin/cat "$@"\n'
                   f'if [ "$(grep -c x {tmp_path}/calls)" = 3 ]; then {move}; : > {tmp_path}/done; fi\n')
    cat.chmod(0o755)
    with pytest.raises(growth.GrowthError):
        r.split_answer(run_log_read(tmp_path, live))
    assert (tmp_path / "done").exists()


@pytest.mark.parametrize("log", ['"/var/log/a b.log"', '"relative.log"', '"/data/../etc/x.log"', "\"/data/a'.log\"",
                                 '"/data/access.txt"', '""', '"/data/access.log\\n"'])
def test_a_log_path_that_could_reach_the_shell_is_refused(store, log):
    store.config_path.write_text(SOURCE + f"log = {log}\n")
    with pytest.raises(growth.GrowthError):
        r.visit_source(store, "myapp")


def test_a_log_path_is_taken_from_the_row(store):
    store.config_path.write_text(SOURCE + 'log = "/data/logs/myapp/access.log"\n')
    assert r.visit_source(store, "myapp")["log"] == "/data/logs/myapp/access.log"
    store.config_path.write_text(SOURCE)
    assert r.visit_source(store, "myapp")["log"] == ""


def test_a_result_typed_during_a_pull_survives_it(store):
    store.config_path.write_text(SOURCE)

    def slow(*_):
        r.record_campaign(store, "myapp", "partner-plan", {"installs": 3}, NOW)
        r.record_campaign(store, "myapp", "other-tag", {"visits": 9}, NOW)
        return 0, answer([line()])
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=slow)
    data = r.load_campaigns(store)
    reading = data["myapp:partner-plan"]["readings"]["2026-12-10"]
    assert (reading["installs"], reading["visits"]) == (3, 1)
    assert data["myapp:other-tag"]["readings"]["2026-12-10"]["visits"] == 9


def test_widening_the_window_past_the_log_is_not_complete(store):
    store.config_path.write_text(SOURCE)
    assert r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line()]))["complete"]
    c = r.pull_visits(store, "myapp", "partner-plan", NOW, since="2026-09-01", run=fake([line()]))
    assert c["since"] == "2026-09-01" and not c["complete"]


def test_a_day_cut_by_a_lost_log_is_a_floor(store, monkeypatch, capsys):
    store.config_path.write_text(SOURCE)
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line(), line(ip="198.51.100.2")]))
    cut = answer([line(ip="198.51.100.2"), line(ip="198.51.100.3")]).splitlines()
    cut[0] = f'"ts":{dt.datetime(2026, 12, 5, 9, 0).timestamp()}'        # the new log starts in the middle of that day
    monkeypatch.setattr(r, "run_ssh", lambda *_: (0, "\n".join(cut) + "\n"))
    assert run("visits", "partner-plan", "--product", "myapp") == 0
    assert "lost part of 2026-12-05: at least this many" in capsys.readouterr().out
    c = r.load_campaigns(store)["myapp:partner-plan"]
    assert c["days"]["2026-12-05"] == {"visits": 2, "bots": 0, "pulled": c["days"]["2026-12-05"]["pulled"],
                                       "at_least": True}
    assert run("results") == 0
    assert "at least this many on 2026-12-05" in capsys.readouterr().out


def test_a_covered_day_takes_the_new_count(store):
    store.config_path.write_text(SOURCE)
    r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line(), line(ip="198.51.100.2")]))
    c = r.pull_visits(store, "myapp", "partner-plan", NOW, run=fake([line()]))
    assert c["days"]["2026-12-05"]["visits"] == 1 and c["readings"]["2026-12-10"]["visits"] == 1


def test_a_log_that_starts_late_is_called_a_lower_bound(store, monkeypatch, capsys):
    store.config_path.write_text(SOURCE)
    monkeypatch.setattr(r, "run_ssh", fake([line()], first="2026-12-04"))
    assert run("visits", "partner-plan", "--product", "myapp") == 0
    assert "lower bound" in capsys.readouterr().out


def test_since_only_moves_the_window_back():
    held = {"since": "2026-11-28"}
    assert r.window_start(held, "2026-12-05", "2026-12-10") == "2026-11-28"
    assert r.window_start(held, "2026-11-01", "2026-12-10") == "2026-11-01"
    assert r.window_start({}, "", "2026-12-10") == "2026-11-12"


@pytest.mark.parametrize("reply", [(255, ""), (0, ""), (0, "---\n" + r.END + " 0\n"),
                                   (0, '"ts":1.0\n---\n'), (0, "permission denied\n---\n" + r.END + " 0\n"),
                                   (0, '"ts":1.0\n---\n' + r.END + " 1\n")])
def test_silence_is_not_zero_visits(store, reply):
    store.config_path.write_text(SOURCE)
    with pytest.raises(growth.GrowthError):
        r.pull_visits(store, "myapp", "partner-plan", NOW, run=lambda *_: reply)
    assert r.load_campaigns(store) == {} and ledger(store) == []


@pytest.mark.parametrize("bad", ['ssh = "-oProxyCommand=sh"', 'ssh = "a b"', 'container = "x; rm -rf /"',
                                 'container = "-f"', 'host = ""'])
def test_a_config_value_that_could_reach_a_shell_is_refused(store, bad):
    rows = [x for x in SOURCE.splitlines() if not x.startswith(bad.split(" =")[0] + " ")]
    store.config_path.write_text("\n".join(rows + [bad]))
    with pytest.raises(growth.GrowthError):
        r.visit_source(store, "myapp")


def test_dry_run_and_safe_mode_send_nothing(store, monkeypatch, capsys):
    store.config_path.write_text(SOURCE)
    monkeypatch.setattr(r, "run_ssh", lambda *_: pytest.fail("ssh ran"))
    assert run("visits", "partner-plan", "--product", "myapp", "--dry") == 0
    assert "nothing sent" in capsys.readouterr().out
    monkeypatch.setenv("TEYLA_SAFE", "1")
    assert run("visits", "partner-plan", "--product", "myapp") == 1
    assert "safe mode" in capsys.readouterr().err


def test_no_source_names_the_config_row(store, capsys):
    assert run("visits", "partner-plan", "--product", "myapp") == 2
    assert "[[visits]]" in capsys.readouterr().err
