import XCTest
import os

private final class AskStub: TeylaBackend, @unchecked Sendable {
    private struct State {
        var results: [Result<AskAnswer, Error>]
        var calls: [(question: String, history: [AssistantTurn])] = []
    }
    private let box: OSAllocatedUnfairLock<State>

    init(_ results: [Result<AskAnswer, Error>]) { box = OSAllocatedUnfairLock(initialState: State(results: results)) }

    var usesFixture: Bool { false }
    var calls: [(question: String, history: [AssistantTurn])] { box.withLock { $0.calls } }

    func ask(question: String, history: [AssistantTurn]) async throws -> AskAnswer {
        try await Task.sleep(for: .milliseconds(20))
        let next = box.withLock { s -> Result<AskAnswer, Error> in
            s.calls.append((question, history))
            return s.results.count > 1 ? s.results.removeFirst() : s.results[0]
        }
        return try next.get()
    }

    func state() async throws -> Snapshot { throw TeylaError.unavailable("stub") }
    func answer(id: String, text: String) async throws -> AnswerResult { throw TeylaError.unavailable("stub") }
    func say(ref: String, text: String) async throws -> AnswerResult { throw TeylaError.unavailable("stub") }
    func dispatch(product: String, harness: Harness, text: String) async throws -> AnswerResult { throw TeylaError.unavailable("stub") }
    func productPage(id: String, quick: Bool) async throws -> ProductPageData { throw TeylaError.unavailable("stub") }
    func binaryPath() async -> String? { "stub" }
}

final class AssistantLogicTests: XCTestCase {
    private func turns(_ n: Int) -> [AssistantTurn] {
        (0..<n).map { AssistantTurn(role: $0 % 2 == 0 ? .user : .assistant, text: "t\($0)") }
    }

    func testAQuestionIsFoldedAndAnEmptyOneIsNothing() {
        XCTAssertEqual(AssistantLogic.cleanQuestion("  What\n shipped?  "), "What shipped?")
        XCTAssertNil(AssistantLogic.cleanQuestion(" \n\t "))
        XCTAssertEqual(AssistantLogic.cleanQuestion(String(repeating: "a", count: 9_000))?.count, AssistantLogic.maxQuestionChars)
    }

    func testHistoryKeepsTheLastTenTurnsWithText() {
        var all = turns(14)
        all.insert(AssistantTurn(role: .user, text: "  "), at: 3)
        let kept = AssistantLogic.trimmed(all)
        XCTAssertEqual(kept.map(\.text), (4..<14).map { "t\($0)" })
    }

    func testTheRequestIsTheJSONTheCommandReads() throws {
        let data = try AssistantLogic.encodeRequest(history: turns(2))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: [[String: String]]])
        XCTAssertEqual(object["history"], [["role": "user", "text": "t0"], ["role": "assistant", "text": "t1"]])
        let empty = try AssistantLogic.encodeRequest(history: [])
        XCTAssertEqual(String(decoding: empty, as: UTF8.self), #"{"history":[]}"#)
    }

    func testTheAnswerIsDecodedFromTheCommandsOutput() throws {
        let json = #"{"answer": "Alpha.", "model": "claude-sonnet-5-5", "context_chars": 1234}"#
        let answer = try AssistantLogic.decodeAnswer(Data(json.utf8))
        XCTAssertEqual(answer, AskAnswer(answer: "Alpha.", model: "claude-sonnet-5-5", contextChars: 1234))
    }

    func testAnAnswerThatIsNotJSONOrIsEmptyIsBadOutput() {
        XCTAssertThrowsError(try AssistantLogic.decodeAnswer(Data("plain text".utf8)))
        XCTAssertThrowsError(try AssistantLogic.decodeAnswer(Data(#"{"answer": " ", "model": "m", "context_chars": 1}"#.utf8)))
    }

    func testTheRequestArgumentsPutTheQuestionAfterTheDashes() {
        XCTAssertEqual(TeylaCLI.askArguments(question: "-rm"), ["ask", "--json", "--", "-rm"])
    }

    func testMarkdownIsStyledAndPlainTextSurvives() {
        let styled = AssistantLogic.styled("**Alpha** has 3 PRs.\nNext line")
        XCTAssertEqual(String(styled.characters), "Alpha has 3 PRs.\nNext line")
        XCTAssertEqual(AssistantLogic.starters.count, 3)
    }

    func testTheStoreBuildHasNoAssistant() {
        XCTAssertFalse(Capabilities.store.assistant)
        XCTAssertTrue(Capabilities.full.assistant)
    }
}

@MainActor
final class AssistantModelTests: XCTestCase {
    private func until(_ what: String, _ condition: @MainActor () -> Bool) async throws {
        for _ in 0..<300 {
            if condition() { return }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTFail("timed out waiting for \(what)")
    }

    func testAQuestionIsAnsweredAndTheNextOneCarriesTheChat() async throws {
        let stub = AskStub([.success(AskAnswer(answer: "One.")), .success(AskAnswer(answer: "Two."))])
        let model = AssistantModel(cli: stub)
        model.input = "First?"
        model.send()
        XCTAssertTrue(model.isSending)
        XCTAssertEqual(model.input, "")
        try await until("first answer") { !model.isSending }
        model.send("Second?")
        try await until("second answer") { !model.isSending && model.turns.count == 4 }
        XCTAssertEqual(model.turns.map(\.text), ["First?", "One.", "Second?", "Two."])
        XCTAssertEqual(stub.calls[0].history.count, 0)
        XCTAssertEqual(stub.calls[1].history.map(\.text), ["First?", "One."])
    }

    func testAFailureKeepsTheQuestionAndRetryAsksItAgain() async throws {
        let stub = AskStub([.failure(TeylaError.failed(code: 2, message: "claude is not on PATH")), .success(AskAnswer(answer: "Fine."))])
        let model = AssistantModel(cli: stub)
        model.send("Why?")
        try await until("failure") { model.error != nil }
        XCTAssertEqual(model.error, "claude is not on PATH")
        XCTAssertEqual(model.turns.map(\.text), ["Why?"])
        model.retry()
        XCTAssertNil(model.error)
        try await until("retry") { model.turns.count == 2 }
        XCTAssertEqual(model.turns.last?.text, "Fine.")
        XCTAssertEqual(stub.calls.map(\.question), ["Why?", "Why?"])
        XCTAssertEqual(stub.calls[1].history.count, 0)       // the question is not its own history
    }

    func testNewChatClearsEverythingAndDropsTheQuestionInFlight() async throws {
        let model = AssistantModel(cli: AskStub([.success(AskAnswer(answer: "Late."))]))
        model.send("Slow?")
        model.newChat()
        XCTAssertTrue(model.turns.isEmpty)
        XCTAssertFalse(model.isSending)
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertTrue(model.turns.isEmpty, "a cancelled answer must not appear in the new chat")
    }

    func testAnEmptyFieldSendsNothingAndNothingSendsWhileWaiting() async throws {
        let stub = AskStub([.success(AskAnswer(answer: "A."))])
        let model = AssistantModel(cli: stub)
        model.input = "   "
        XCTAssertFalse(model.canSend)
        model.send()
        XCTAssertTrue(model.turns.isEmpty)
        model.send("Q1")
        model.send("Q2")
        try await until("answer") { !model.isSending }
        XCTAssertEqual(stub.calls.map(\.question), ["Q1"])
    }
}
