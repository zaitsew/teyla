"""`teyla ask`: the context is cut to a cap, history is bounded, the model call is mocked, and a missing claude is a clear error."""
import io
import json
import types

import pytest

from teyla import ask, net


def _product(i, **kw):
    p = {"id": f"p{i}", "title": f"Product {i}", "stage": "building", "focus": False, "primary": "ios", "users": "owner",
         "target": "public", "health": "on_track", "reasons": ["No session for 3 days"], "facts": ["fact " + "x" * 150] * 4,
         "platforms": [{"platform": "ios", "role": "primary", "state": "live", "version": "1.0", "build": "7", "detail": "d" * 300}] * 5,
         "prs": {"open": i % 3, "waiting": 0, "merged_7d": 2, "unreviewed_7d": 0, "open_p1": 0},
         "activity": {"last": "2026-01-02T00:00:00Z", "sessions_7d": 4, "spend_7d_usd": 1.5}, "waiting": 0, "tasks": 0,
         "milestone": "public: 4 of 11 requirements left", "next": "Ship it",
         "progress": {"shipped_7d": {"prs": 2, "top": ["Add a thing", "Fix a thing"]}},
         "metrics": {"users": {"total": 10 * i, "active": {"7d": i}, "new": {"7d": 1}}, "commits": {"7d": 3, "30d": 9}}}
    p.update(kw)
    return p


def _state(n=3):
    return {"generated": 1.0, "brief": {"line": "One answer unblocks a release."}, "totals": {"questions": 2, "running": 1},
            "asks": [{"id": "a1", "product": "p1", "kind": "question", "question": "Ship v2?", "age_s": 86400, "unblocks": "a release"},
                     {"id": "a2", "product": "p2", "kind": "question", "question": "muted one", "age_s": 5, "muted": True}],
            "tasks": [{"product": "p1", "title": "Merge PR 5", "kind": "merge", "age_s": 3600}],
            "done": [{"product": "p2", "title": "Daily", "result": ["done a thing"]}], "running": [{}],
            "console": {"growth": {"headline": {"label": "Posts today", "value": "1/6"}, "today": [{"platform": "x", "posted": 1, "target": 1}]}},
            "portfolio": {"counts": {"on_track": n}, "products": [_product(i) for i in range(n)]}}


def test_context_holds_the_portfolio_the_asks_and_growth():
    ctx = json.loads(ask.build_context(_state()))
    assert sorted(p["name"] for p in ctx["products"]) == ["Product 0", "Product 1", "Product 2"]
    assert ctx["products"][0]["name"] == "Product 2"      # most open PRs first among equals
    assert ctx["waiting_for_you"]["count"] == 1 and ctx["waiting_for_you"]["top"][0]["question"] == "Ship v2?"
    assert ctx["tasks"][0]["title"] == "Merge PR 5" and ctx["done_recently"][0]["result"] == "done a thing"
    assert ctx["growth_today"]["headline"]["value"] == "1/6"
    p = next(p for p in ctx["products"] if p["name"] == "Product 1")
    assert p["prs"]["open"] == 1 and p["metrics"]["users_total"] == 10 and p["next"] == "Ship it"


def test_context_is_cut_to_the_cap_and_detail_goes_before_products():
    full = ask.build_context(_state(40), max_chars=10**9)
    cap = len(full) // 2
    cut = ask.build_context(_state(40), max_chars=cap)
    assert len(cut) <= cap
    data = json.loads(cut)
    assert len(data["products"]) >= 20              # detail was dropped first, not the products
    assert "platforms" not in data["products"][0]
    assert data["waiting_for_you"]["count"] == 1    # the head always stays


def test_questions_triaged_to_agents_do_not_wait_for_you():
    st = _state()
    st["asks"].append({"id": "a3", "product": "p1", "kind": "question", "question": "agent job", "age_s": 5,
                       "triage": {"bucket": "agent"}})
    ctx = json.loads(ask.build_context(st))
    assert [a["question"] for a in ctx["waiting_for_you"]["top"]] == ["Ship v2?"]


def test_the_least_important_products_go_last():
    st = _state(30)
    st["portfolio"]["products"][5].update(focus=True, health="off_track", title="Starred")
    st["portfolio"]["products"][6].update(health="parked", title="Parked one")
    data = json.loads(ask.build_context(st, max_chars=len(ask.build_context(st)) // 4))
    names = [p["name"] for p in data["products"]]
    assert names[0] == "Starred" and "Parked one" not in names


def test_a_hopeless_cap_is_still_respected():
    assert len(ask.build_context(_state(5), max_chars=120)) <= 120


def test_an_empty_state_gives_a_valid_context():
    assert json.loads(ask.build_context({}))["products"] == []


def test_history_keeps_the_last_ten_good_turns():
    raw = [{"role": "user", "text": f"q{i}"} for i in range(15)] + [{"role": "bot", "text": "x"}, {"role": "user"}, "junk",
                                                                      {"role": "assistant", "text": "  "}]
    got = ask.clean_history(raw)
    assert [t["text"] for t in got] == [f"q{i}" for i in range(5, 15)]
    assert ask.clean_history("nope") == [] and ask.clean_history(None) == []
    assert len(ask.clean_history([{"role": "user", "text": "y" * 5000}])[0]["text"]) == ask.HISTORY_TURN_CHARS


def test_prompt_orders_state_history_question():
    p = ask.build_prompt("What now?", "{}", [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "hello"}])
    assert p.index("Teyla state") < p.index("Owner: hi") < p.index("Teyla: hello") < p.index("Question:\nWhat now?")


def test_command_is_the_briefs_with_the_ask_model_and_no_tools():
    cmd = ask.command()
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
    assert cmd[cmd.index("--system-prompt") + 1] == ask.SYSTEM
    assert cmd[cmd.index("--tools") + 1] == "" and "--no-session-persistence" in cmd and "--strict-mcp-config" in cmd


@pytest.fixture
def fake(monkeypatch):
    calls = []
    monkeypatch.setattr(ask.shutil, "which", lambda n: "/bin/claude")
    monkeypatch.setattr(ask, "_snapshot", lambda: _state())
    monkeypatch.setattr(net, "allowed", lambda cfg=None: True)

    def run(cmd, text):
        calls.append((cmd, text))
        return 0, json.dumps({"is_error": False, "result": "Product 1 has the most open PRs."})
    monkeypatch.setattr(ask, "_run", run)
    return calls


def test_ask_returns_the_answer_the_model_and_the_context_size(fake):
    res = ask.ask("Which product has the most open PRs?", [{"role": "user", "text": "earlier"}])
    assert res["answer"] == "Product 1 has the most open PRs." and res["model"] == ask.ASK_MODEL
    cmd, text = fake[0]
    assert res["context_chars"] == len(ask.build_context(_state())) and "Owner: earlier" in text and "Which product" in text
    assert "Which product" not in " ".join(cmd)          # the question goes in on stdin, never in `ps`


def test_json_mode_reads_history_from_stdin(fake, monkeypatch, capsys):
    hist = [{"role": "user", "text": f"t{i}"} for i in range(12)]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"history": hist})))
    code = ask.cmd_ask(types.SimpleNamespace(words=["What", "shipped?"], json=True))
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and set(out) == {"answer", "model", "context_chars"}
    text = fake[0][1]
    assert "Owner: t11" in text and "Owner: t2" in text and "Owner: t1\n" not in text


def test_plain_mode_prints_the_answer_and_ignores_stdin(fake, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 0
    assert capsys.readouterr().out == "Product 1 has the most open PRs.\n"


def test_bad_stdin_in_json_mode_means_no_history(fake, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("{oops"))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=True)) == 0
    assert "Earlier turns" not in fake[0][1]


def test_missing_claude_is_one_line_and_exit_2(monkeypatch, capsys):
    monkeypatch.setattr(ask.shutil, "which", lambda n: None)
    monkeypatch.setattr(net, "allowed", lambda cfg=None: True)
    monkeypatch.setattr(ask, "_snapshot", lambda: pytest.fail("no snapshot without claude"))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 2
    err = capsys.readouterr().err.strip()
    assert err.count("\n") == 0 and "claude" in err and "PATH" in err


def test_claude_failing_is_exit_2_and_a_bad_reply_is_exit_1(fake, monkeypatch, capsys):
    monkeypatch.setattr(ask, "_run", lambda c, t: (1, ""))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 2
    assert "signed in" in capsys.readouterr().err
    monkeypatch.setattr(ask, "_run", lambda c, t: (0, "not json"))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 1
    monkeypatch.setattr(ask, "_run", lambda c, t: (0, json.dumps({"is_error": True, "result": "x"})))
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 1


def test_an_empty_question_is_exit_2(fake, capsys):
    assert ask.cmd_ask(types.SimpleNamespace(words=["  "], json=False)) == 2
    assert fake == []


def test_safe_mode_refuses_before_any_call(monkeypatch, capsys):
    monkeypatch.setattr(net, "allowed", lambda cfg=None: False)
    monkeypatch.setattr(ask, "_run", lambda c, t: pytest.fail("no call in safe mode"))
    monkeypatch.setattr(ask.shutil, "which", lambda n: "/bin/claude")
    assert ask.cmd_ask(types.SimpleNamespace(words=["hi"], json=False)) == 2
    assert "safe mode" in capsys.readouterr().err


def test_the_command_is_wired_into_the_cli(monkeypatch, fake, capsys):
    from teyla import cli
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["ask", "--json", "--", "-what now?"]) == 0
    assert json.loads(capsys.readouterr().out)["answer"]
    assert "what now?" in fake[0][1]
