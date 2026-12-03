import SwiftUI

/// "Ask Teyla": the trailing panel of the window (⌘J). The owner asks about his products and work; the answer is built
/// by `teyla ask` from Teyla's own state. The chat is kept in memory for this window only.
struct AssistantPanel: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let chat = model.assistant
        VStack(spacing: 0) {
            header(chat)
            Divider()
            transcript(chat)
            Divider()
            composer(chat)
        }
        .background(Palette.background)
    }

    private func header(_ chat: AssistantModel) -> some View {
        HStack(spacing: Space.s) {
            Label("Ask Teyla", systemImage: "sparkles")
                .font(Typo.cardTitle)
            Spacer(minLength: Space.s)
            Button {
                chat.newChat()
            } label: {
                Label("New chat", systemImage: "square.and.pencil")
            }
            .controlSize(.small)
            .disabled(chat.turns.isEmpty && !chat.isSending)
            .help("Start a new chat")
        }
        .padding(.horizontal, Space.m)
        .padding(.vertical, Space.s)
    }

    private func transcript(_ chat: AssistantModel) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: Space.m) {
                    if chat.turns.isEmpty {
                        starters(chat)
                    }
                    ForEach(chat.turns) { turn in
                        bubble(turn).id(turn.id)
                    }
                    if chat.isSending {
                        HStack(spacing: Space.s) {
                            ProgressView().controlSize(.small)
                            Text("Teyla is reading its state…")
                                .font(Typo.caption)
                                .foregroundStyle(Palette.textSecondary)
                        }
                        .id("sending")
                    }
                    if let error = chat.error {
                        HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                            Text(error)
                                .font(Typo.caption)
                                .foregroundStyle(Palette.danger)
                                .textSelection(.enabled)
                            Button("Retry") { chat.retry() }
                                .controlSize(.small)
                        }
                        .id("error")
                    }
                }
                .padding(Space.m)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .onChange(of: chat.turns.count) { scrollToEnd(proxy, chat) }
            .onChange(of: chat.isSending) { scrollToEnd(proxy, chat) }
            .onChange(of: chat.error) { scrollToEnd(proxy, chat) }
        }
    }

    private func scrollToEnd(_ proxy: ScrollViewProxy, _ chat: AssistantModel) {
        withAnimation {
            if chat.error != nil {
                proxy.scrollTo("error", anchor: .bottom)
            } else if chat.isSending {
                proxy.scrollTo("sending", anchor: .bottom)
            } else if let last = chat.turns.last {
                proxy.scrollTo(last.id, anchor: .bottom)
            }
        }
    }

    private func starters(_ chat: AssistantModel) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            Text("Ask about your products and work. Teyla answers from its own state.")
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
            ForEach(AssistantLogic.starters, id: \.self) { question in
                Button {
                    chat.send(question)
                } label: {
                    Text(question)
                        .font(Typo.body)
                        .multilineTextAlignment(.leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(Space.s)
                        .background(Palette.surface, in: RoundedRectangle(cornerRadius: Space.s))
                        .overlay(RoundedRectangle(cornerRadius: Space.s).stroke(Palette.border, lineWidth: Space.hairline))
                }
                .buttonStyle(.plain)
                .disabled(chat.isSending)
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
                .background(owner ? Palette.primary : Palette.surface, in: RoundedRectangle(cornerRadius: Space.m))
                .overlay {
                    if !owner { RoundedRectangle(cornerRadius: Space.m).stroke(Palette.border, lineWidth: Space.hairline) }
                }
            if !owner { Spacer(minLength: Space.xl) }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(owner ? "You" : "Teyla"): \(turn.text)")
    }

    private func composer(_ chat: AssistantModel) -> some View {
        @Bindable var chat = chat
        return HStack(spacing: Space.s) {
            TextField("Ask Teyla…", text: $chat.input, axis: .vertical)
                .textFieldStyle(.plain)
                .lineLimit(1...4)
                .font(Typo.body)
                .onSubmit { chat.send() }
                .padding(Space.s)
                .background(Palette.surface, in: RoundedRectangle(cornerRadius: Space.s))
                .overlay(RoundedRectangle(cornerRadius: Space.s).stroke(Palette.border, lineWidth: Space.hairline))
            Button {
                chat.send()
            } label: {
                Image(systemName: "arrow.up.circle.fill")
                    .font(Typo.section)
            }
            .buttonStyle(.plain)
            .foregroundStyle(chat.canSend ? Palette.primary : Palette.textTertiary)
            .disabled(!chat.canSend)
            .help("Send (Return)")
            .accessibilityLabel("Send")
        }
        .padding(Space.m)
    }
}
