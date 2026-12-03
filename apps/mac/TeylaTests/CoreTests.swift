import XCTest

final class ModelDecodingTests: XCTestCase {
    /// tests/fixtures/state.json (version 1) and state.v2.json are the shared contract fixtures.
    private func fixtureData(_ name: String = "state.json") throws -> Data {
        let here = URL(fileURLWithPath: #filePath)
        let url = here.deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("tests/fixtures/\(name)")
        return try Data(contentsOf: url)
    }

    func testDecodesVersion2Fixture() throws {
        let snapshot = try TeylaCLI.decodeSnapshot(fixtureData("state.v2.json"))
        XCTAssertEqual(snapshot.version, 2)
        XCTAssertEqual(snapshot.totals.tasks, 2)
        XCTAssertEqual(snapshot.totals.done, 2)
        XCTAssertEqual(snapshot.tasks.map(\.kind), ["merge", "task"])
        XCTAssertEqual(snapshot.done.map(\.status), ["done", "needs_you"])
        XCTAssertEqual(snapshot.done[1].needs, "Add a tester email in the Play Console")
        XCTAssertEqual(snapshot.products.first { $0.name == "lens" }?.prsWaiting, 1)
        XCTAssertEqual(snapshot.running.last?.correct, "codex-queue")
        XCTAssertEqual(snapshot.running.last?.ref, "00000000-0000-0000-0000-000000000008")
        XCTAssertEqual(snapshot.relay, Relay())
    }

    func testVersion1HasEmptyVersion2Fields() throws {
        let snapshot = try TeylaCLI.decodeSnapshot(fixtureData())
        XCTAssertTrue(snapshot.tasks.isEmpty)
        XCTAssertTrue(snapshot.done.isEmpty)
        XCTAssertNil(snapshot.relay)
        XCTAssertEqual(snapshot.running.first?.correct, "open")
    }

    func testDecodesFixture() throws {
        let snapshot = try TeylaCLI.decodeSnapshot(fixtureData())
        XCTAssertEqual(snapshot.version, 1)
        XCTAssertEqual(snapshot.totals.questions, 3)
        XCTAssertEqual(snapshot.totals.spentTodayUSD, 4.1)
        XCTAssertEqual(snapshot.brief?.source, "rules")
        XCTAssertEqual(snapshot.asks.map(\.rank), [1, 2, 3])
        XCTAssertEqual(snapshot.asks[0].options, ["Keep iPhone 1.0", "Swap to 1.1"])
        XCTAssertEqual(snapshot.asks[0].unblocks, "the iPhone release")
        XCTAssertEqual(snapshot.asks[2].delivery, "codex")
        XCTAssertEqual(snapshot.asks[0].ageSeconds, 25200)
        XCTAssertEqual(snapshot.products.map(\.state), [.waiting, .waiting, .shipped, .quiet])
        XCTAssertEqual(snapshot.running.count, 2)
        XCTAssertNotNil(snapshot.generatedDate)
    }

    func testToleratesNullsMissingAndUnknownFields() throws {
        let json = """
        {"version": 2, "generated": null, "brief": null, "future_field": {"a": 1},
         "totals": {"questions": 1, "running": null, "spent_today_usd": null},
         "asks": [{"id": "x1", "question": null, "options": null, "age_s": 5, "extra": true},
                  {"question": "no id, dropped"}],
         "products": [{"name": "p", "state": "something-new"}],
         "running": null}
        """
        let snapshot = try TeylaCLI.decodeSnapshot(Data(json.utf8))
        XCTAssertNil(snapshot.brief)
        XCTAssertNil(snapshot.totals.spentTodayUSD)
        XCTAssertEqual(snapshot.asks.count, 1)
        XCTAssertEqual(snapshot.asks[0].question, "")
        XCTAssertEqual(snapshot.asks[0].options, [])
        XCTAssertEqual(snapshot.products[0].state, .quiet)
        XCTAssertEqual(snapshot.running, [])
    }

    func testGarbageIsAnError() {
        XCTAssertThrowsError(try TeylaCLI.decodeSnapshot(Data("not json".utf8)))
    }

    func testAnswerResult() throws {
        let data = Data(#"{"ok": true, "via": "claude-bg", "detail": "", "id": "7c222b3d"}"#.utf8)
        let result = try JSONDecoder().decode(AnswerResult.self, from: data)
        XCTAssertTrue(result.ok)
        XCTAssertEqual(Format.sentLine(via: result.via), "Sent to the session via claude-bg")
        XCTAssertTrue(result.closed, "a CLI that predates `closed` reads as before: closed when ok")
    }

    /// Ask 33110a0f: the answer went to a copy of the session and the card vanished. A result that leaves the
    /// question open must keep the card.
    func testAnswerResultThatLeavesTheQuestionOpen() throws {
        let opened = try JSONDecoder().decode(AnswerResult.self, from: Data(
            #"{"ok": true, "via": "opened", "detail": "pasted", "id": "33110a0f", "closed": false}"#.utf8))
        XCTAssertTrue(opened.ok)
        XCTAssertFalse(opened.closed)
        XCTAssertTrue(Format.pendingLine(via: opened.via, detail: opened.detail).hasPrefix("Copied to the clipboard"))
        XCTAssertEqual(Format.pendingLine(via: "claude-bg", detail: "started, not confirmed yet"),
                       "Sent, not confirmed in the session yet. This question stays until the answer shows there.")
        XCTAssertEqual(Format.sentLine(via: "claude-bg-copy", detail: "a copy took it"), "a copy took it")
        XCTAssertTrue(AnswerResult(ok: true, via: "sample").closed)
        XCTAssertFalse(AnswerResult(ok: true, via: "opened", closed: false).closed)
    }

    func testStatusSummaryKind() throws {
        func ask(_ kind: String) throws -> Ask {
            try JSONDecoder().decode(Ask.self, from: Data(
                #"{"id": "33110a0f", "kind": "\#(kind)", "product": "teyla", "question": "Next?"}"#.utf8))
        }
        XCTAssertTrue(try ask("blocked").isStatusSummary)
        XCTAssertFalse(try ask("question").isStatusSummary)
    }

    func testFormatting() {
        XCTAssertEqual(Format.product("cellar"), "Cellar")
        XCTAssertEqual(Format.product("wine-cellar"), "Wine Cellar")
        XCTAssertEqual(Format.product("(no repo)"), "Other")
        XCTAssertEqual(Format.age(seconds: 25200), "7h")
        XCTAssertEqual(Format.age(seconds: 30), "just now")
        XCTAssertEqual(Format.model("claude-sonnet-5-5"), "Sonnet")
    }
}

final class AnswerAndLinkTests: XCTestCase {
    func testAnswerTextFollowsDoubleDash() {
        XCTAssertEqual(TeylaCLI.answerArguments(id: "7c222b3d", text: "-1, keep it"),
                       ["answer", "7c222b3d", "--json", "--", "-1, keep it"])
    }

    func testLinkKinds() {
        XCTAssertEqual(SessionLink("claude://claude.ai/epitaxy/local_1"),
                       .url(URL(string: "claude://claude.ai/epitaxy/local_1")!))
        XCTAssertEqual(SessionLink("codex://threads/0000"), .url(URL(string: "codex://threads/0000")!))
        XCTAssertEqual(SessionLink("claude --resume abc-123"), .command("claude --resume abc-123"))
        XCTAssertEqual(SessionLink("  "), .none)
        XCTAssertEqual(SessionLink(""), .none)
        XCTAssertEqual(SessionLink("teyla answer <id> <option> <your reason>"), .none)
        XCTAssertEqual(SessionLink("file:///Users/x/Design/decisions/03/card.md"),
                       .url(URL(string: "file:///Users/x/Design/decisions/03/card.md")!))
    }
}

final class BinaryLookupTests: XCTestCase {
    func testOrder() {
        let list = TeylaBinary.candidates(env: ["TEYLA_BIN": "/custom/teyla"], home: "/h")
        XCTAssertEqual(list, ["/custom/teyla", "/h/.local/bin/teyla", "/opt/homebrew/bin/teyla", "/usr/local/bin/teyla"])
    }

    func testEmptyEnvIsIgnored() {
        let list = TeylaBinary.candidates(env: ["TEYLA_BIN": ""], home: "/h")
        XCTAssertEqual(list.first, "/h/.local/bin/teyla")
    }

    func testFirstExecutableWins() {
        let found = TeylaBinary.locate(env: [:], home: "/h", isExecutable: { $0 == "/opt/homebrew/bin/teyla" || $0 == "/usr/local/bin/teyla" })
        XCTAssertEqual(found, "/opt/homebrew/bin/teyla")
    }

    func testExplicitOverrideBeatsEverything() {
        let found = TeylaBinary.locate(env: ["TEYLA_BIN": "/x/teyla"], home: "/h", isExecutable: { _ in true })
        XCTAssertEqual(found, "/x/teyla")
    }

    func testNoneFound() {
        XCTAssertNil(TeylaBinary.locate(env: [:], home: "/h", isExecutable: { _ in false }))
    }
}

final class FixtureModeTests: XCTestCase {
    func testStateComesFromFixtureAndWritesAreSimulated() async throws {
        let here = URL(fileURLWithPath: #filePath)
        let path = here.deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("tests/fixtures/state.json").path
        let cli = TeylaCLI(env: ["TEYLA_STATE_FIXTURE": path], home: "/nonexistent")
        let snapshot = try await cli.state()
        XCTAssertEqual(snapshot.asks.count, 3)
        let result = try await cli.answer(id: "7c222b3d", text: "Swap to 1.1")
        XCTAssertEqual(result.via, "fixture")
    }

    func testMissingBinaryIsReported() async {
        // No chosen file and no login shell: only the fixed paths are tried, and none of them is real.
        let cli = TeylaCLI(env: ["PATH": ""], home: "/nonexistent-home", chosen: { nil }, shellPath: { nil })
        // Only meaningful where no system-wide teyla exists; skip otherwise.
        guard TeylaBinary.locate(env: [:], home: "/nonexistent-home") == nil else { return }
        do {
            _ = try await cli.state()
            XCTFail("expected an error")
        } catch {
            XCTAssertEqual(error as? TeylaError, .binaryNotFound)
        }
    }
}
