import SwiftUI

/// The sparkles button of Home and Products: opens the Ask Teyla sheet.
struct AskTeylaButton: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Button { model.assistantPresented = true } label: { Image(systemName: "sparkles") }
            .accessibilityLabel("Ask Teyla")
    }
}

/// "Ask Teyla": the owner asks about his products and work. The question goes to the Mac through the signed relay, the Mac
/// answers from Teyla's own state (`teyla ask`), and the chat stays in memory.
struct AssistantView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let chat: AssistantChat

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                transcript(chat)
                Divider()
                composer(chat)
            }
            .background(Palette.background)
            .navigationTitle("Ask Teyla")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button { chat.newChat(model: model) } label: { Label("New chat", systemImage: "square.and.pencil") }
                        .disabled(chat.turns.isEmpty && !chat.isWaiting)
                }
            }
        }
    }

    private func transcript(_ chat: AssistantChat) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Space.m) {
                    if chat.turns.isEmpty { starters(chat) }
                    ForEach(chat.turns) { turn in bubble(turn).id(turn.id) }
                    if chat.isWaiting {
                        HStack(spacing: Space.s) {
                            ProgressView().controlSize(.small)
                            Text(PhoneAssistant.waitingLine)
                                .font(Typo.caption)
                                .foregroundStyle(Palette.textSecondary)
                        }
                        .id("waiting")
                    }
                    if let error = chat.error {
                        HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                            Text(error)
                                .font(Typo.caption)
                                .foregroundStyle(Palette.danger)
                                .textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                            Button("Retry") { chat.retry(model: model) }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                        }
                        .id("error")
                    }
                }
                .padding(Space.l)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: chat.turns.count) { scrollToEnd(proxy, chat) }
            .onChange(of: chat.isWaiting) { scrollToEnd(proxy, chat) }
            .onChange(of: chat.error) { scrollToEnd(proxy, chat) }
        }
    }

    private func scrollToEnd(_ proxy: ScrollViewProxy, _ chat: AssistantChat) {
        withAnimation {
            if chat.error != nil {
                proxy.scrollTo("error", anchor: .bottom)
            } else if chat.isWaiting {
                proxy.scrollTo("waiting", anchor: .bottom)
            } else if let last = chat.turns.last {
                proxy.scrollTo(last.id, anchor: .bottom)
            }
        }
    }

    private func starters(_ chat: AssistantChat) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            Text("Ask about your products and work. Your Mac answers from Teyla's own state.")
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(AssistantLogic.starters, id: \.self) { question in
                Button { chat.send(question, model: model) } label: {
                    Text(question)
                        .font(Typo.body)
                        .multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Space.m)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: Radius.card))
                        .overlay(RoundedRectangle(cornerRadius: Radius.card).stroke(Palette.border, lineWidth: Space.hairline))
                }
                .buttonStyle(.plain)
                .disabled(chat.isWaiting)
            }
        }
    }

    @ViewBuilder private func bubble(_ turn: AssistantTurn) -> some View {
        let owner = turn.role == .user
        HStack(spacing: 0) {
            if owner { Spacer(minLength: Space.xl) }
            Text(owner ? AttributedString(turn.text) : AssistantLogic.styled(turn.text))
                .font(Typo.body)
                .foregroundStyle(owner ? Palette.onPrimary : Palette.text)
                .textSelection(.enabled)
                .padding(.horizontal, Space.m)
                .padding(.vertical, Space.s)
                .background(owner ? Palette.primary : Palette.surface, in: RoundedRectangle(cornerRadius: Radius.card))
                .overlay {
                    if !owner { RoundedRectangle(cornerRadius: Radius.card).stroke(Palette.border, lineWidth: Space.hairline) }
                }
            if !owner { Spacer(minLength: Space.xl) }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(owner ? "You" : "Teyla"): \(turn.text)")
    }

    private func composer(_ chat: AssistantChat) -> some View {
        @Bindable var chat = chat
        return HStack(alignment: .bottom, spacing: Space.s) {
            TextField("Ask Teyla\u{2026}", text: $chat.input, axis: .vertical)
                .lineLimit(1...4)
                .font(Typo.body)
                .onSubmit { chat.send(model: model) }
                .padding(Space.s)
                .background(Palette.surface, in: RoundedRectangle(cornerRadius: Radius.control))
                .overlay(RoundedRectangle(cornerRadius: Radius.control).stroke(Palette.border, lineWidth: Space.hairline))
            Button { chat.send(model: model) } label: {
                Image(systemName: "arrow.up.circle.fill").font(Typo.section)
            }
            .buttonStyle(.plain)
            .foregroundStyle(chat.canSend ? Palette.primary : Palette.textTertiary)
            .disabled(!chat.canSend)
            .frame(minWidth: Space.touchMin, minHeight: Space.touchMin)
            .accessibilityLabel("Send")
        }
        .padding(.horizontal, Space.l)
        .padding(.vertical, Space.s)
    }
}
