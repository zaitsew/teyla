import SwiftUI

/// Decisions: the questions that wait on the owner as master and detail (`DecisionsSplit`), and under the selected one what agents handle, the tasks only the owner can do,
/// notes and what got done. With triage the questions are grouped Pay, Decide, Do; without it they are one ranked list.
struct DecisionsView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Group {
            if model.snapshot == nil {
                Page(maxWidth: Space.readingPage) {
                    header
                    SnapshotEmptyView()
                }
            } else if model.ownerAsks.isEmpty {
                // Nothing waits: the same empty page as before, with the rest of what Decisions holds below it.
                Page(maxWidth: Space.readingPage) {
                    header
                    DecisionsExtras()
                }
            } else {
                DecisionsSplit(asks: model.ownerAsks)
            }
        }
        .navigationTitle("Decisions")
    }

    private var header: some View {
        PageHeader(title: "Decisions", context: model.snapshot == nil ? "" : Decisions.summary(count: model.ownerAsks.count))
    }
}

/// Everything else Decisions holds: what Teyla suggests closing, what agents can settle, the tasks only the owner can do,
/// notes and what got done. Under the selected decision, or under the empty page.
struct DecisionsExtras: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .leading, spacing: Space.xl) {
            CloseSuggestions()
            AgentsFold()
            OnlyYou()
            if model.capabilities.notes { NotesSection() }
            DoneFold()
        }
    }
}

/// "Teyla suggests closing 3": still open until the owner accepts. Nothing here closes on its own.
private struct CloseSuggestions: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let asks = model.closeAsks
        VStack(alignment: .leading, spacing: Space.s) {
            if let line = Decisions.closeLine(count: asks.count) {
                Fold(title: line) {
                    VStack(alignment: .leading, spacing: Space.s) {
                        ForEach(asks) { ask in
                            VStack(alignment: .leading, spacing: Space.xxs) {
                                Text(ask.question).font(Typo.body).fixedSize(horizontal: false, vertical: true)
                                Text(detail(ask)).font(Typo.caption).foregroundStyle(Palette.textSecondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            .padding(.leading, Space.l)
                        }
                    }
                }
                if model.capabilities.closeQuestions {
                    Button("Accept these \(asks.count)") { model.acceptClose(asks) }
                        .disabled(model.isAcceptingClose)
                }
            }
            if !model.acceptedClose.isEmpty, model.capabilities.closeQuestions {
                HStack(spacing: Space.s) {
                    Text("Closed \(model.acceptedClose.count)")
                        .font(Typo.body)
                        .foregroundStyle(Palette.textSecondary)
                    Button("Undo") { model.undoAcceptClose() }
                        .disabled(model.isAcceptingClose)
                }
            }
            if case .failed(let message) = model.closeChange {
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .font(Typo.body)
                    .foregroundStyle(Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Button("Back") { model.dismissCloseError() }
                    .buttonStyle(.borderless)
            }
        }
    }

    private func detail(_ ask: Ask) -> String {
        var parts = [Format.product(ask.product)]
        if let why = ask.triage?.why, !why.isEmpty { parts.append(why) }
        return parts.joined(separator: " · ")
    }
}

/// "Agents can settle 20": questions that need nothing from the owner but a go. Nothing runs by itself, so each is a
/// full card: "Use default" sends the proposed answer to its session. There is no bulk send: each answer resumes a session.
private struct AgentsFold: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let agents = model.agentAsks
        if let line = Decisions.agentLine(count: agents.count) {
            Fold(title: line, revealsFocus: agents.contains { $0.id == model.focusedAskID }) {
                VStack(alignment: .leading, spacing: Space.m) {
                    ForEach(agents) { ask in
                        AskCard(ask: ask)
                    }
                }
            }
        }
    }
}

/// Things only the owner can do that are not questions: a PR to merge, an issue assigned to the owner.
private struct OnlyYou: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let tasks = model.snapshot?.tasks ?? []
        if !tasks.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                SectionHeader(title: "Only you")
                ForEach(tasks) { task in
                    TaskRow(task: task)
                }
            }
        }
    }
}

/// "Done since yesterday", folded: four results, and the rest one click away.
private struct DoneFold: View {
    @Environment(AppModel.self) private var model
    @State private var showAll = false

    private static let collapsed = 4

    var body: some View {
        let items = model.snapshot?.done ?? []
        if !items.isEmpty {
            Fold(title: "Done since yesterday · \(items.count)") {
                VStack(alignment: .leading, spacing: Space.m) {
                    ForEach(showAll ? items : Array(items.prefix(Self.collapsed))) { item in
                        DoneCard(item: item)
                    }
                    if items.count > Self.collapsed {
                        Button(showAll ? "Show fewer" : "Show all \(items.count)") { showAll.toggle() }
                            .buttonStyle(.link)
                    }
                }
            }
        }
    }
}
