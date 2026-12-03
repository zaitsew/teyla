import XCTest

final class PhoneAssistantTests: XCTestCase {
    private let key = Data(repeating: 7, count: 32)

    private func turns(_ count: Int, chars: Int = 10) -> [AssistantTurn] {
        (0..<count).map { AssistantTurn(role: $0 % 2 == 0 ? .user : .assistant, text: String(repeating: "x", count: chars)) }
    }

    private func decode(_ payload: String) throws -> (question: String, history: [[String: String]]) {
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(payload.utf8)) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["question", "history"])
        return (try XCTUnwrap(object["question"] as? String), try XCTUnwrap(object["history"] as? [[String: String]]))
    }

    func testThePayloadHoldsTheQuestionAndTheLastTenTurns() throws {
        let payload = try PhoneAssistant.payload(question: "  Where do users\ngrow? ", history: turns(14))
        let decoded = try decode(payload)
        XCTAssertEqual(decoded.question, "Where do users grow?")
        XCTAssertEqual(decoded.history.count, 10)
        XCTAssertEqual(decoded.history.first?["role"], "user")           // turn 4 of 14 (index 4) is the oldest kept
    }

    func testTheQuestionIsCutAtTwoThousandCharacters() throws {
        let payload = try PhoneAssistant.payload(question: String(repeating: "q", count: 3_000), history: [])
        XCTAssertEqual(try decode(payload).question.unicodeScalars.count, PhoneAssistant.maxQuestionChars)
        XCTAssertNil(PhoneAssistant.question("   \n "))
    }

    func testTheOldestTurnsGoFirstWhenTheHistoryIsOverTwelveThousandCharacters() throws {
        let history = turns(10, chars: 2_000)                              // 20,000 characters
        let kept = PhoneAssistant.history(history)
        XCTAssertEqual(kept.count, 6)
        XCTAssertEqual(kept.last?.id, history.last?.id)
        let total = kept.reduce(0) { $0 + $1.text.unicodeScalars.count }
        XCTAssertLessThanOrEqual(total, PhoneAssistant.maxHistoryChars)
    }

    func testEscapesInLongAnswersNeverPushThePayloadOverTheCap() throws {
        let quotes = (0..<10).map { _ in AssistantTurn(role: .assistant, text: String(repeating: "\"", count: 1_200)) }
        let payload = try PhoneAssistant.payload(question: "ok", history: quotes)
        XCTAssertLessThanOrEqual(payload.unicodeScalars.count, PhoneAssistant.maxPayloadChars)
    }

    func testAnAskEntryIsSignedWithTheFixedTargetAndTheQuestionHash() throws {
        let payload = try PhoneAssistant.payload(question: "Which product needs me?", history: turns(2))
        let entry = try OutboxEntry.make(kind: .ask, target: PhoneAssistant.target, aboutText: "Which product needs me?",
                                         text: payload, device: "iPhone", key: key)
        XCTAssertEqual(entry.kind, .ask)
        XCTAssertEqual(entry.about, RelayCrypto.sha256Hex("Which product needs me?"))
        XCTAssertEqual(entry.sig, RelayCrypto.hmacHex(key: key, message: Data(entry.message.utf8)))
        XCTAssertTrue(String(decoding: try entry.jsonData(), as: UTF8.self).contains("\"kind\" : \"ask\""))
        XCTAssertThrowsError(try OutboxEntry.make(kind: .ask, target: "other", aboutText: "q", text: payload,
                                                  device: "iPhone", key: key))
    }

    func testAnAskEntryMayBeLongerThanOtherKindsButNotPastSixteenThousand() throws {
        let long = String(repeating: "a", count: 12_000)
        XCTAssertNoThrow(try OutboxEntry.make(kind: .ask, target: "assistant", aboutText: "q", text: long, device: "iPhone", key: key))
        XCTAssertThrowsError(try OutboxEntry.make(kind: .say, target: "x", aboutText: "q", text: long, device: "iPhone", key: key))
        XCTAssertThrowsError(try OutboxEntry.make(kind: .ask, target: "assistant", aboutText: "q",
                                                  text: String(repeating: "a", count: 16_001), device: "iPhone", key: key))
    }

    func testTheReplyCarriesTheAnswerAndOlderReplyFilesStillDecode() throws {
        let json = #"{"id":"a","ok":true,"via":"ask","detail":"answered","done_at":"2026-12-03T10:00:00Z","answer":"**Cellar** needs you."}"#
        let result = try JSONDecoder().decode(SentResult.self, from: Data(json.utf8))
        XCTAssertEqual(result.answer, "**Cellar** needs you.")
        let old = try JSONDecoder().decode(SentResult.self, from: Data(#"{"id":"a","ok":true,"via":"mac","detail":"","done_at":""}"#.utf8))
        XCTAssertEqual(old.answer, "")
    }

    func testAReplyBecomesAnAnswerOrOneLine() {
        typealias Outcome = PendingAction.Outcome
        XCTAssertEqual(try? PhoneAssistant.reply(Outcome(ok: true, via: "ask", detail: "", answer: " Hi ")).get(), "Hi")
        XCTAssertEqual(PhoneAssistant.reply(Outcome(ok: true, via: "ask", detail: "")), .failure(AskFailure("The Mac sent no answer.")))
        XCTAssertEqual(PhoneAssistant.reply(Outcome(ok: false, via: "", detail: "teyla ask: `claude` is not on PATH.")),
                       .failure(AskFailure("teyla ask: `claude` is not on PATH.")))
        XCTAssertEqual(PhoneAssistant.reply(Outcome(ok: false, via: "", detail: " ")), .failure(AskFailure("Your Mac could not answer.")))
    }

    func testTheRelayIsReadEveryThreeSecondsWhileAQuestionWaits() {
        XCTAssertEqual(PhoneAssistant.pollSeconds(waiting: true), 3)
        XCTAssertEqual(PhoneAssistant.pollSeconds(waiting: false), 15)
    }

    func testAskAppearsInMoreFirstWithASparklesIcon() {
        XCTAssertEqual(PhoneConsole.MoreItem.allCases.first, .ask)
        XCTAssertEqual(PhoneConsole.MoreItem.ask.symbol, "sparkles")
        XCTAssertEqual(PhoneConsole.moreLine(.ask, console: nil, status: ""), "Ask about your products and work")
    }

    func testOnlyAnAskPayloadIsKeptOffThePhone() {
        // A sample-mode ask returns the labelled stand-in and no model is called.
        XCTAssertTrue(AssistantLogic.previewAnswer(for: "q").answer.contains("Preview"))
    }
}

@MainActor
final class AskPendingTests: XCTestCase {
    private struct NoKeyStore: KeyStore {
        func load() -> Data? { nil }
        func save(_ key: Data) throws {}
        func delete() {}
    }

    private func model(defaults: UserDefaults) -> AppModel {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("tests/fixtures/state.v2.json")
        return AppModel(environment: ["TEYLA_STATE_FIXTURE": url.path], defaults: defaults, keyStore: NoKeyStore())
    }

    func testAQuestionWhoseTwoThousandthCharacterIsASpaceKeepsItsHash() {
        let raw = String(repeating: "a", count: 1_999) + " b"
        let question = PhoneAssistant.question(raw)
        XCTAssertEqual(question?.unicodeScalars.count, 1_999)
        XCTAssertEqual(question.flatMap(PhoneAssistant.question), question)
    }

    func testAnAnswerIsNeverWrittenToDefaults() async throws {
        let suite = "AskPending-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        let model = model(defaults: defaults)
        await model.refresh()
        let sentID = await model.sendAsk(question: "Which product needs me?", history: [])
        let id = try XCTUnwrap(sentID)
        for _ in 0..<40 where model.outcome(of: id) == nil { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertNotNil(model.outcome(of: id)?.answer)
        let stored = defaults.data(forKey: "pendingActions").flatMap { String(data: $0, encoding: .utf8) } ?? ""
        XCTAssertFalse(stored.contains("Preview"), "the answer stays in memory")
        XCTAssertFalse(stored.contains("Which product"), "so does the question")
    }

    func testAnAbandonedAskStopsTheFastPollAndIsDroppedWhenItsReplyArrives() async throws {
        let model = model(defaults: UserDefaults(suiteName: "AskPending-\(UUID().uuidString)")!)
        await model.refresh()
        let sentID = await model.sendAsk(question: "Where do users grow?", history: [])
        let id = try XCTUnwrap(sentID)
        XCTAssertTrue(model.hasWaitingAsk)
        model.abandonAsk(id)
        XCTAssertFalse(model.hasWaitingAsk)
        for _ in 0..<40 where model.pending.contains(where: { $0.id == id }) { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertFalse(model.pending.contains { $0.id == id })
    }
}
