import Foundation
import Observation

/// The sheet's chat: turns in memory only, the question in flight and the last failure.
@MainActor
@Observable
final class AssistantChat {
    var input = ""
    private(set) var turns: [AssistantTurn] = []
    private(set) var isWaiting = false
    private(set) var error: String?
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var entryID: String?

    var canSend: Bool { !isWaiting && PhoneAssistant.question(input) != nil }

    func send(_ question: String? = nil, model: AppModel) {
        guard !isWaiting, let text = PhoneAssistant.question(question ?? input) else { return }
        input = ""
        error = nil
        turns.append(AssistantTurn(role: .user, text: text))
        ask(question: text, history: Array(turns.dropLast()), model: model)
    }

    func retry(model: AppModel) {
        guard !isWaiting, error != nil, let last = turns.last, last.role == .user else { return }
        error = nil
        ask(question: last.text, history: Array(turns.dropLast()), model: model)
    }

    /// Clears the chat and stops waiting for a question in flight.
    func newChat(model: AppModel) {
        task?.cancel()
        task = nil
        if let entryID { model.abandonAsk(entryID) }
        entryID = nil
        turns = []
        error = nil
        isWaiting = false
        input = ""
    }

    private func ask(question: String, history: [AssistantTurn], model: AppModel) {
        isWaiting = true
        task = Task {
            guard let id = await model.sendAsk(question: question, history: history) else {
                error = model.sendError ?? "That could not be sent."
                model.sendError = nil
                isWaiting = false
                return
            }
            entryID = id
            let deadline = Date().addingTimeInterval(PhoneAssistant.waitSeconds)
            while !Task.isCancelled {
                if let outcome = model.outcome(of: id) {
                    model.dismiss(id)
                    entryID = nil
                    switch PhoneAssistant.reply(outcome) {
                    case .success(let answer): turns.append(AssistantTurn(role: .assistant, text: answer))
                    case .failure(let failure): error = failure.message
                    }
                    isWaiting = false
                    return
                }
                if Date() > deadline {
                    model.abandonAsk(id)
                    entryID = nil
                    error = PhoneAssistant.notAnswered
                    isWaiting = false
                    return
                }
                try? await Task.sleep(for: .milliseconds(500))
            }
        }
    }
}
