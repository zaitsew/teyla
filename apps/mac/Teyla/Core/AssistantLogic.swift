import Foundation

// "Ask Teyla" (docs/APP.md): a question about the owner's products and work, answered by `teyla ask` from Teyla's own
// state. This file holds what needs no view: the chat turns, the request the command reads on stdin, and the answer
// it prints. The chat lives in memory only.

struct AssistantTurn: Equatable, Identifiable, Sendable {
    enum Role: String, Sendable { case user, assistant }
    let id: UUID
    var role: Role
    var text: String

    init(id: UUID = UUID(), role: Role, text: String) {
        self.id = id
        self.role = role
        self.text = text
    }
}

/// What `teyla ask --json` prints.
struct AskAnswer: Decodable, Equatable, Sendable {
    var answer: String
    var model: String
    var contextChars: Int

    enum CodingKeys: String, CodingKey {
        case answer, model
        case contextChars = "context_chars"
    }

    init(answer: String, model: String = "", contextChars: Int = 0) {
        self.answer = answer
        self.model = model
        self.contextChars = contextChars
    }
}

enum AssistantLogic {
    /// The command keeps the last ten turns; the app sends no more than that.
    static let maxTurns = 10
    static let maxQuestionChars = 4_000

    static let starters = [
        "Which product needs me most this week?",
        "What shipped in the last 7 days?",
        "Where are users growing?",
    ]

    /// The text to send, or nil when there is nothing to ask. Whitespace and line breaks are folded to single spaces.
    static func cleanQuestion(_ raw: String) -> String? {
        let folded = raw.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        guard !folded.isEmpty else { return nil }
        return String(folded.prefix(maxQuestionChars))
    }

    /// The turns that go with a question: the last `maxTurns` with text.
    static func trimmed(_ turns: [AssistantTurn]) -> [AssistantTurn] {
        Array(turns.filter { !$0.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }.suffix(maxTurns))
    }

    /// The JSON the command reads on stdin: `{"history": [{"role": "user|assistant", "text": "..."}]}`.
    static func encodeRequest(history: [AssistantTurn]) throws -> Data {
        let rows = trimmed(history).map { ["role": $0.role.rawValue, "text": $0.text] }
        return try JSONSerialization.data(withJSONObject: ["history": rows], options: [.sortedKeys])
    }

    static func decodeAnswer(_ data: Data) throws -> AskAnswer {
        guard let answer = try? JSONDecoder().decode(AskAnswer.self, from: data) else {
            throw TeylaError.badOutput("ask")
        }
        guard !answer.answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw TeylaError.badOutput("ask: empty answer")
        }
        return answer
    }

    /// The reply as styled text. Inline Markdown (bold, italics, code, links) is read; line breaks stay. A text the
    /// parser rejects is shown as it is.
    static func styled(_ text: String) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        return (try? AttributedString(markdown: text, options: options)) ?? AttributedString(text)
    }

    /// The answer of a preview (a state fixture): the app is read-only there and no model is called.
    static func previewAnswer(for question: String) -> AskAnswer {
        AskAnswer(answer: "**Preview answer.** In a preview Teyla calls no model. You asked: \(question)", model: "preview", contextChars: 0)
    }
}
