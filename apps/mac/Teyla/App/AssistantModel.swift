import Foundation
import Observation

/// The "Ask Teyla" panel: the chat of this window (in memory only), the question in flight and the last failure.
@MainActor
@Observable
final class AssistantModel {
    var presented = false
    var input = ""
    private(set) var turns: [AssistantTurn] = []
    private(set) var isSending = false
    /// The failure of the last question; its question stays in the chat, and Retry asks it again.
    private(set) var error: String?

    @ObservationIgnored private let cli: any TeylaBackend
    @ObservationIgnored private var task: Task<Void, Never>?

    init(cli: any TeylaBackend) { self.cli = cli }

    var canSend: Bool { !isSending && AssistantLogic.cleanQuestion(input) != nil }

    func toggle() { presented.toggle() }

    /// Puts a question in the text field, unsent, and opens the panel: "Ask about this" on a decision.
    func prefill(_ text: String) {
        input = text
        presented = true
    }

    /// Sends the text field, or `question` (a starter).
    func send(_ question: String? = nil) {
        guard !isSending, let text = AssistantLogic.cleanQuestion(question ?? input) else { return }
        input = ""
        error = nil
        turns.append(AssistantTurn(role: .user, text: text))
        ask(history: Array(turns.dropLast()), question: text)
    }

    /// Asks the last question again, after a failure.
    func retry() {
        guard !isSending, error != nil, let last = turns.last, last.role == .user else { return }
        error = nil
        ask(history: Array(turns.dropLast()), question: last.text)
    }

    /// Clears the chat and drops a question in flight.
    func newChat() {
        task?.cancel()
        task = nil
        turns = []
        error = nil
        isSending = false
        input = ""
    }

    private func ask(history: [AssistantTurn], question: String) {
        isSending = true
        task = Task { [cli] in
            do {
                let answer = try await cli.ask(question: question, history: history)
                guard !Task.isCancelled else { return }
                turns.append(AssistantTurn(role: .assistant, text: answer.answer))
            } catch {
                guard !Task.isCancelled else { return }
                self.error = error.localizedDescription
            }
            isSending = false
        }
    }
}
