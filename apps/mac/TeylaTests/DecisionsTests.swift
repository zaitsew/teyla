import XCTest

final class DecisionsTests: XCTestCase {
    private func ask(_ json: String) throws -> Ask {
        try JSONDecoder().decode(Ask.self, from: Data(json.utf8))
    }

    private func make(id: String, group: String = "decide", muted: Bool = false, options: [String] = [],
                      proposed: String = "", harness: String = "") throws -> Ask {
        let opts = options.map { "\"\($0)\"" }.joined(separator: ",")
        return try ask("""
        {"id":"\(id)","product":"demo","question":"Q \(id)?","options":[\(opts)],"harness":"\(harness)","muted":\(muted),
         "triage":{"bucket":"owner","action":"\(group)","default":"\(proposed)"}}
        """)
    }

    // MARK: Decoding

    func testNewFieldsDecode() throws {
        let a = try ask("""
        {"id":"a","headline":"Keep which?","hint":"Try it for two minutes.",
         "source":{"kind":"design-card","label":"From a card","written_at":"2026-11-13T10:00:00Z","open_label":"Open card"},
         "choices":[{"id":"x","title":"One","summary":"s","recommended":true,"cost":"low","details":[{"label":"You do","text":"t"}]},{"title":"Two"}]}
        """)
        XCTAssertEqual(a.headline, "Keep which?")
        XCTAssertEqual(a.source?.openLabel, "Open card")
        XCTAssertEqual(a.choices.count, 2)
        XCTAssertEqual(a.choices[0].details, [AskDetail(label: "You do", text: "t")])
        XCTAssertEqual(a.choices[1].id, "Two", "a choice with no id is named by its title")
    }

    func testAskWithoutNewFieldsStillDecodes() throws {
        let a = try ask(#"{"id":"a","question":"Old?"}"#)
        XCTAssertEqual(a.headline, "")
        XCTAssertTrue(a.choices.isEmpty)
        XCTAssertNil(a.source)
        XCTAssertFalse(a.muted)
    }

    func testBadChoiceIsDroppedNotFatal() throws {
        let a = try ask(#"{"id":"a","choices":[7,{"title":"Fine"}],"source":"nope"}"#)
        XCTAssertEqual(a.choices.map(\.title), ["Fine"])
        XCTAssertNil(a.source)
    }

    // MARK: Fallbacks

    func testHeadlineFallsBackToFirstSentence() throws {
        XCTAssertEqual(DecisionsLogic.headline(try ask(#"{"id":"a","headline":"Plain one?","question":"Other."}"#)), "Plain one?")
        XCTAssertEqual(DecisionsLogic.headline(try ask(#"{"id":"a","title":"","question":"Keep 1.0 or swap? Mac is in review."}"#)), "Keep 1.0 or swap?")
        XCTAssertEqual(DecisionsLogic.headline(try ask(#"{"id":"a","title":"Card title. More.","question":"Q"}"#)), "Card title")
        XCTAssertEqual(DecisionsLogic.headline(try ask(#"{"id":"a","question":"Version 1.2 is out"}"#)), "Version 1.2 is out")
    }

    func testChoicesFromOptionsStripRecommended() throws {
        let a = try make(id: "a", options: ["Keep", "Swap (recommended)"])
        let rows = DecisionsLogic.choices(a)
        XCTAssertEqual(rows.map(\.title), ["Keep", "Swap"])
        XCTAssertEqual(rows.map(\.recommended), [false, true])
        XCTAssertEqual(DecisionsLogic.preselected(a), rows[1].id)
        XCTAssertFalse(DecisionsLogic.isOpenQuestion(a))
    }

    func testProposedDefaultBecomesTheOneRecommendedRow() throws {
        let a = try make(id: "a", proposed: "No, remote")
        let rows = DecisionsLogic.choices(a)
        XCTAssertEqual(rows.map(\.title), ["No, remote"])
        XCTAssertTrue(rows[0].recommended)
        XCTAssertTrue(DecisionsLogic.isOpenQuestion(a))
        // The written text is the answer when there is one; else the default.
        XCTAssertEqual(DecisionsLogic.answerText(ask: a, choice: rows[0], reason: " Yes, in person "), "Yes, in person")
        XCTAssertEqual(DecisionsLogic.answerText(ask: a, choice: rows[0], reason: ""), "No, remote")
    }

    func testPaymentIsNeverPreselected() throws {
        let a = try make(id: "a", group: "pay", options: ["Variant 1 (recommended)", "Variant 2"])
        XCTAssertNil(DecisionsLogic.preselected(a))
        XCTAssertNil(DecisionsLogic.answerText(ask: a, choice: nil, reason: ""))
    }

    func testAnswerTextAddsReason() throws {
        let a = try make(id: "a", options: ["Keep", "Swap"])
        let swap = DecisionsLogic.choices(a)[1]
        XCTAssertEqual(DecisionsLogic.answerText(ask: a, choice: swap, reason: "  cheaper "), "Swap — cheaper")
        XCTAssertEqual(DecisionsLogic.answerText(ask: a, choice: swap, reason: ""), "Swap")
    }

    func testSourceFallsBackToHarness() throws {
        XCTAssertEqual(DecisionsLogic.source(try make(id: "a", harness: "teyla-design")), .designCard)
        XCTAssertEqual(DecisionsLogic.source(try make(id: "a", harness: "claude-desktop")), .claudeDesktop)
        XCTAssertEqual(DecisionsLogic.source(try make(id: "a", harness: "codex")), .codex)
        XCTAssertEqual(DecisionsLogic.source(try make(id: "a", harness: "mystery")), .other)
        let given = try ask(#"{"id":"a","harness":"codex","source":{"kind":"gate","label":"A gate"}}"#)
        XCTAssertEqual(DecisionsLogic.source(given), .gate)
        XCTAssertEqual(DecisionsLogic.sourceLabel(given), "A gate")
        XCTAssertEqual(DecisionsLogic.sourceLabel(try make(id: "a", harness: "claude-desktop")), "Claude session in Demo")
    }

    func testOpenLabel() throws {
        XCTAssertEqual(DecisionsLogic.openLabel(try ask(#"{"id":"a","source":{"kind":"codex","open_label":"Open session"}}"#)), "Open session")
        XCTAssertNil(DecisionsLogic.openLabel(try ask(#"{"id":"a","source":{"kind":"reminder","open_label":null}}"#)))
        XCTAssertEqual(DecisionsLogic.openLabel(try ask(#"{"id":"a","link":"claude://x/y","harness":"claude-desktop"}"#)), "Open session")
    }

    func testFileTarget() {
        XCTAssertEqual(DecisionsLogic.fileTarget("/tmp/card.md")?.path, "/tmp/card.md")
        XCTAssertEqual(DecisionsLogic.fileTarget("file:///tmp/card.md")?.path, "/tmp/card.md")
        XCTAssertNil(DecisionsLogic.fileTarget("claude://x/y"))
        XCTAssertNil(DecisionsLogic.fileTarget("cd /tmp && claude --resume abc"))
        XCTAssertNil(DecisionsLogic.fileTarget(""))
    }

    // MARK: List

    func testFilterCountsAndSections() throws {
        let asks = [try make(id: "p", group: "pay"), try make(id: "d1"), try make(id: "d2"), try make(id: "o", group: "do"),
                    try make(id: "m", muted: true)]
        XCTAssertEqual(DecisionFilter.allCases.map { DecisionsLogic.count(asks, $0) }, [5, 1, 2, 1, 1])
        XCTAssertEqual(DecisionsLogic.sections(asks, filter: .all).map(\.title), ["Pay", "Decide", "Do", "Muted"])
        XCTAssertEqual(DecisionsLogic.flat(DecisionsLogic.sections(asks, filter: .all)).map(\.id), ["p", "d1", "d2", "o", "m"])
        XCTAssertEqual(DecisionsLogic.flat(DecisionsLogic.sections(asks, filter: .decide)).map(\.id), ["d1", "d2"])
        XCTAssertTrue(DecisionsLogic.sections([], filter: .all).isEmpty)
    }

    func testMoveStaysAtTheEnds() {
        let ids = ["a", "b", "c"]
        XCTAssertEqual(DecisionsLogic.move(from: "a", by: 1, in: ids), "b")
        XCTAssertEqual(DecisionsLogic.move(from: "c", by: 1, in: ids), "c")
        XCTAssertEqual(DecisionsLogic.move(from: "a", by: -1, in: ids), "a")
        XCTAssertEqual(DecisionsLogic.move(from: nil, by: 1, in: ids), "a")
        XCTAssertNil(DecisionsLogic.move(from: "a", by: 1, in: []))
    }

    func testSettleKeepsOrReplacesTheSelection() {
        XCTAssertEqual(DecisionsLogic.settle(selection: "b", previous: ["a", "b", "c"], now: ["a", "b"]), "b")
        XCTAssertEqual(DecisionsLogic.settle(selection: "b", previous: ["a", "b", "c"], now: ["a", "c"]), "c")
        XCTAssertEqual(DecisionsLogic.settle(selection: "c", previous: ["a", "b", "c"], now: ["a", "b"]), "b")
        XCTAssertNil(DecisionsLogic.settle(selection: "a", previous: ["a"], now: []))
        XCTAssertEqual(DecisionsLogic.settle(selection: nil, previous: [], now: ["x"]), "x")
    }

    func testNextUpIsTheTwoAfterTheSelection() throws {
        let rows = [try make(id: "a"), try make(id: "b"), try make(id: "c"), try make(id: "d")]
        XCTAssertEqual(DecisionsLogic.nextUp(after: "a", in: rows).map(\.id), ["b", "c"])
        XCTAssertEqual(DecisionsLogic.nextUp(after: "c", in: rows).map(\.id), ["d"])
        XCTAssertTrue(DecisionsLogic.nextUp(after: "d", in: rows).isEmpty)
        XCTAssertEqual(DecisionsLogic.nextUp(after: nil, in: rows).map(\.id), ["a", "b"])
    }

    // MARK: Age

    func testAgeLabelDatesOlderThanSevenDays() {
        let now = ISODate.parse("2026-12-03T12:00:00Z")!
        let day = 86_400.0
        XCTAssertEqual(DecisionsLogic.ageLabel(seconds: 300, now: now), "5 min")
        XCTAssertEqual(DecisionsLogic.ageLabel(seconds: 7 * day, now: now), "7d")
        let label = DecisionsLogic.ageLabel(seconds: 20 * day, now: now)
        XCTAssertTrue(label == "13 Nov" || label == "14 Nov", label)   // the zone moves the day by at most one
    }

    func testWrittenDateWinsOverScanAge() throws {
        let now = ISODate.parse("2026-12-03T12:00:00Z")!
        let a = try ask(#"{"id":"a","age_s":0,"source":{"kind":"design-card","written_at":"2026-11-13T12:00:00Z"}}"#)
        XCTAssertEqual(DecisionsLogic.effectiveAge(a, ageSeconds: 0, now: now), 20 * 86_400, accuracy: 1)
        let b = try ask(#"{"id":"b","age_s":3600}"#)
        XCTAssertEqual(DecisionsLogic.effectiveAge(b, ageSeconds: 3600, now: now), 3600)
        XCTAssertEqual(DecisionsLogic.waitingLabel(seconds: 20 * 86_400), "Waiting on you · 20 d")
        XCTAssertEqual(DecisionsLogic.waitingLabel(seconds: 7200), "Waiting on you · 2h")
    }

    // MARK: Keys

    func testKeyMapping() {
        let a = DecisionsLogic.action
        XCTAssertEqual(a(.up, false), .move(-1))
        XCTAssertEqual(a(.down, false), .move(1))
        XCTAssertEqual(a(.character("j"), false), .move(1))
        XCTAssertEqual(a(.character("K"), false), .move(-1))
        XCTAssertEqual(a(.character("1"), false), .pick(0))
        XCTAssertEqual(a(.character("4"), false), .pick(3))
        XCTAssertEqual(a(.character("o"), false), .openSource)
        XCTAssertEqual(a(.character("s"), false), .snooze)
        XCTAssertEqual(a(.enter, false), .send)
        XCTAssertNil(a(.character("0"), false))
        XCTAssertNil(a(.character("x"), false))
    }

    func testTypingKeepsLettersAndArrowsForTheField() {
        let a = DecisionsLogic.action
        XCTAssertNil(a(.character("j"), true))
        XCTAssertNil(a(.character("1"), true))
        XCTAssertNil(a(.up, true))
        XCTAssertEqual(a(.enter, true), .send)
    }
}
