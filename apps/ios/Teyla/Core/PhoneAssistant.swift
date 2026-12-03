import Foundation

// "Ask Teyla" on the iPhone (docs/APP.md, docs/RELAY.md): the phone has no `claude`, so the question travels as one signed
// outbox entry of kind `ask`; the Mac runs `teyla ask` on it and writes the answer into `sent/<id>.json`. The chat turns
// and the Markdown are the Mac app's own code (AssistantLogic.swift); this file holds what is different on the phone.

enum PhoneAssistant {
    /// The entry's fixed `target`. The Mac refuses any other.
    static let target = OutboxEntry.askTarget
    /// The Mac refuses, and never trims, a payload over these caps. The phone trims first.
    static let maxQuestionChars = 2_000
    static let maxHistoryTurns = 10
    static let maxHistoryChars = 12_000
    /// The whole entry text: the JSON with the question and the history.
    static let maxPayloadChars = 16_000
    /// How long the sheet waits for the Mac, and how often the relay is read meanwhile.
    static let waitSeconds: TimeInterval = 180
    static let askPollSeconds = 3
    static let idlePollSeconds = 15
    static let waitingLine = "Asked your Mac\u{2026} answers take up to a minute"
    static let notAnswered = "Your Mac did not answer. Is it awake?"

    static func pollSeconds(waiting: Bool) -> Int { waiting ? askPollSeconds : idlePollSeconds }

    private static func scalars(_ text: String) -> Int { text.unicodeScalars.count }

    private static func clip(_ text: String, _ limit: Int) -> String {
        scalars(text) <= limit ? text : String(String.UnicodeScalarView(text.unicodeScalars.prefix(limit)))
    }

    /// The question to send, or nil when there is nothing to ask: folded to single spaces, at most 2,000 characters.
    static func question(_ raw: String) -> String? {
        guard let folded = AssistantLogic.cleanQuestion(raw) else { return nil }
        // The cut can end on a space; trimming makes the result its own fixed point, so the hash of the question the
        // owner saw is the hash of the question in the payload.
        let cut = clip(folded, maxQuestionChars).trimmingCharacters(in: .whitespaces)
        return cut.isEmpty ? nil : cut
    }

    /// The turns that go with a question: the last 10, then the oldest dropped until the turns fit 12,000 characters.
    static func history(_ turns: [AssistantTurn]) -> [AssistantTurn] {
        var kept = AssistantLogic.trimmed(turns).map { AssistantTurn(id: $0.id, role: $0.role, text: clip($0.text, 2_000)) }
        while kept.map({ scalars($0.text) }).reduce(0, +) > maxHistoryChars, !kept.isEmpty { kept.removeFirst() }
        return kept
    }

    /// The entry's `text`: `{"history": [{"role", "text"}], "question": "..."}`. When the JSON itself runs over the
    /// payload cap (escapes in long answers), the oldest turns are dropped until it fits.
    static func payload(question rawQuestion: String, history rawHistory: [AssistantTurn]) throws -> String {
        guard let question = question(rawQuestion) else { throw RelayError.textEmpty }
        var turns = history(rawHistory)
        while true {
            let rows = turns.map { ["role": $0.role.rawValue, "text": $0.text] }
            let data = try JSONSerialization.data(withJSONObject: ["question": question, "history": rows],
                                                  options: [.sortedKeys, .withoutEscapingSlashes])
            let text = String(decoding: data, as: UTF8.self)
            if scalars(text) <= maxPayloadChars || turns.isEmpty {
                if scalars(text) > maxPayloadChars { throw RelayError.textTooLong }
                return text
            }
            turns.removeFirst()
        }
    }

    /// What the Mac's reply says: the answer, or one line for the error row.
    static func reply(_ outcome: PendingAction.Outcome) -> Result<String, AskFailure> {
        if outcome.ok {
            let answer = (outcome.answer ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return answer.isEmpty ? .failure(AskFailure("The Mac sent no answer.")) : .success(answer)
        }
        let detail = outcome.detail.trimmingCharacters(in: .whitespacesAndNewlines)
        return .failure(AskFailure(detail.isEmpty ? "Your Mac could not answer." : detail))
    }
}

struct AskFailure: Error, Equatable, LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}
