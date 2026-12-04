import AppKit
import SwiftUI

/// Decisions as master and detail: the list on the left, the selected decision in full on the right. The keys work
/// while the window is on this page (and not while the reason field has the focus, except Return).
struct DecisionsSplit: View {
    @Environment(AppModel.self) private var model
    let asks: [Ask]

    @State private var filter: DecisionFilter = .all
    @State private var selection: String?
    @State private var picks: [String: String] = [:]
    @State private var reasons: [String: String] = [:]
    @State private var listWidth = Space.decisionsListMax
    @FocusState private var pageFocused: Bool
    @FocusState private var reasonFocused: Bool

    private var sections: [DecisionsLogic.Section] { DecisionsLogic.sections(asks, filter: filter) }
    private var rows: [Ask] { DecisionsLogic.flat(sections) }
    private var selected: Ask? { rows.first { $0.id == selection } }

    var body: some View {
        HStack(spacing: 0) {
            DecisionsList(asks: asks, sections: sections, filter: $filter, selection: $selection, onPick: { pageFocused = true })
                .frame(width: listWidth)
            Divider()
            detail
        }
        .onGeometryChange(for: CGFloat.self, of: \.size.width) { width in
            listWidth = min(Space.decisionsListMax, max(Space.decisionsListMin, width * 0.38))
        }
        .background(Palette.background)
        .focusable()
        .focusEffectDisabled()
        .focused($pageFocused)
        .onKeyPress(phases: [.down, .repeat]) { press in handle(press) }
        .onAppear {
            if selection == nil { selection = rows.first?.id }
            pageFocused = true
        }
        .onChange(of: rows.map(\.id)) { old, new in
            selection = DecisionsLogic.settle(selection: selection, previous: old, now: new)
        }
        .onChange(of: filter) { _, _ in
            selection = DecisionsLogic.settle(selection: selection, previous: [], now: rows.map(\.id))
        }
        // A notification opens a question: the list shows it, whatever the filter says.
        .onChange(of: model.focusedAskID, initial: true) { _, id in
            guard let id, asks.contains(where: { $0.id == id }) else { return }
            filter = .all
            selection = id
        }
    }

    @ViewBuilder private var detail: some View {
        if let ask = selected {
            ScrollView {
                VStack(alignment: .leading, spacing: Space.xl) {
                    DecisionDetail(
                        ask: ask,
                        pick: Binding(get: { picks[ask.id] ?? DecisionsLogic.preselected(ask) }, set: { picks[ask.id] = $0 }),
                        reason: Binding(get: { reasons[ask.id] ?? "" }, set: { reasons[ask.id] = $0 }),
                        reasonFocused: $reasonFocused,
                        onSend: { send(ask) },
                        onLeaveField: { reasonFocused = false; pageFocused = true })
                    UpNext(cards: DecisionsLogic.nextUp(after: ask.id, in: rows)) { selection = $0.id }
                    DecisionsExtras()
                }
                .padding(Space.page)
                .frame(maxWidth: Space.readingCard, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .id(ask.id)
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: Space.xl) {
                    Text("Nothing in this filter.")
                        .font(Typo.body)
                        .foregroundStyle(Palette.textSecondary)
                    DecisionsExtras()
                }
                .padding(Space.page)
                .frame(maxWidth: Space.readingCard, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func handle(_ press: KeyPress) -> KeyPress.Result {
        guard press.modifiers.isDisjoint(with: [.command, .control, .option]) else { return .ignored }
        let key: DecisionKey
        switch press.key {
        case .upArrow: key = .up
        case .downArrow: key = .down
        case .return: key = .enter
        default:
            guard let ch = press.characters.first, press.characters.count == 1 else { return .ignored }
            key = .character(ch)
        }
        guard let action = DecisionsLogic.action(for: key, typing: reasonFocused) else { return .ignored }
        // Return in the reason field belongs to the field (its own submit sends).
        if reasonFocused { return .ignored }
        switch action {
        case .move(let step):
            selection = DecisionsLogic.move(from: selection, by: step, in: rows.map(\.id))
        case .pick(let index):
            guard let ask = selected else { return .ignored }
            let choices = DecisionsLogic.choices(ask)
            guard choices.indices.contains(index) else { return .ignored }
            picks[ask.id] = choices[index].id
        case .send:
            guard let ask = selected else { return .ignored }
            send(ask)
        case .openSource:
            guard let ask = selected else { return .ignored }
            DecisionOpen.source(of: ask, model: model)
        case .snooze:
            guard let ask = selected, model.capabilities.closeQuestions else { return .ignored }
            model.snooze(ask)
        }
        return .handled
    }

    private func send(_ ask: Ask) {
        let choices = DecisionsLogic.choices(ask)
        let picked = choices.first { $0.id == (picks[ask.id] ?? DecisionsLogic.preselected(ask)) }
        guard model.cards[ask.id] == nil,
              let text = DecisionsLogic.answerText(ask: ask, choice: picked, reason: reasons[ask.id] ?? "") else { return }
        model.answer(ask, text: text)
        reasons[ask.id] = nil
    }
}

/// Opening a decision's source: a card file in Finder's default app, a session through the existing open-link logic.
enum DecisionOpen {
    @MainActor static func source(of ask: Ask, model: AppModel) {
        #if !STORE
        if let file = DecisionsLogic.fileTarget(ask.link) {
            NSWorkspace.shared.open(file)
            return
        }
        #endif
        model.openSession(ask.link, noteKey: ask.id)
    }
}

// MARK: The list

private struct DecisionsList: View {
    @Environment(AppModel.self) private var model
    let asks: [Ask]
    let sections: [DecisionsLogic.Section]
    @Binding var filter: DecisionFilter
    @Binding var selection: String?
    var onPick: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: Space.m) {
                PageHeader(title: "Decisions", context: Decisions.summary(count: asks.count))
                Picker("Filter", selection: $filter) {
                    ForEach(DecisionFilter.allCases) { which in
                        Text("\(which.title) \(DecisionsLogic.count(asks, which))").tag(which)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
            }
            .padding(.horizontal, Space.l)
            .padding(.top, Space.xl)
            .padding(.bottom, Space.m)
            ScrollViewReader { reader in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: Space.xxs, pinnedViews: []) {
                        ForEach(sections) { section in
                            Text("\(section.title.uppercased())  \(section.asks.count)")
                                .font(Typo.caption.weight(.semibold))
                                .foregroundStyle(section.filter == .pay ? Palette.needsYou : Palette.textSecondary)
                                .padding(.horizontal, Space.s)
                                .padding(.top, Space.m)
                                .padding(.bottom, Space.xs)
                            ForEach(section.asks) { ask in
                                DecisionRow(ask: ask, selected: ask.id == selection)
                                    .id(ask.id)
                                    .onTapGesture {
                                        selection = ask.id
                                        onPick()
                                    }
                            }
                        }
                    }
                    .padding(.horizontal, Space.s)
                }
                .onChange(of: selection) { _, id in
                    if let id { reader.scrollTo(id) }
                }
            }
            Divider()
            Text(DecisionsLogic.keyHint)
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .padding(.horizontal, Space.l)
                .padding(.vertical, Space.m)
        }
    }
}

private struct DecisionRow: View {
    @Environment(AppModel.self) private var model
    let ask: Ask
    let selected: Bool

    var body: some View {
        let status = model.cards[ask.id]
        HStack(spacing: Space.m) {
            Badge(product: ask.product)
            if case .done(let text) = status {
                Label(text, systemImage: "checkmark.circle.fill")
                    .font(Typo.body)
                    .foregroundStyle(Palette.saving)
                    .lineLimit(1)
                Spacer(minLength: Space.s)
            } else {
                Text(DecisionsLogic.headline(ask))
                    .font(Typo.body)
                    .fontWeight(selected ? .semibold : .regular)
                    .foregroundStyle(ask.muted ? Palette.textSecondary : Palette.text)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Spacer(minLength: Space.s)
                Image(systemName: DecisionsLogic.source(ask).symbol)
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .accessibilityHidden(true)
                Text(DecisionsLogic.ageLabel(seconds: DecisionsLogic.effectiveAge(ask, ageSeconds: model.age(of: ask), now: model.clock()),
                                              now: model.clock()))
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .monospacedDigit()
                    .lineLimit(1)
                    .frame(minWidth: Space.glyph, alignment: .trailing)
            }
        }
        .padding(.horizontal, Space.s)
        .padding(.vertical, Space.s)
        .background(selected ? Palette.primaryTint : Color.clear, in: RoundedRectangle(cornerRadius: Radius.control))
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}

/// The product's first letter on a tint, the same tile as Home's quiet rows at list size.
private struct Badge: View {
    let product: String

    var body: some View {
        MonogramTile(letter: Format.product(product).prefix(1).uppercased(), size: Space.markSize)
            .clipShape(RoundedRectangle(cornerRadius: Radius.iconRow))
            .accessibilityHidden(true)
    }
}

// MARK: The detail

private struct DecisionDetail: View {
    @Environment(AppModel.self) private var model
    let ask: Ask
    @Binding var pick: String?
    @Binding var reason: String
    var reasonFocused: FocusState<Bool>.Binding
    var onSend: () -> Void
    var onLeaveField: () -> Void

    private var choices: [AskChoice] { DecisionsLogic.choices(ask) }
    private var source: DecisionSource { DecisionsLogic.source(ask) }
    private var open: Bool { DecisionsLogic.isOpenQuestion(ask) }
    private var status: CardStatus? { model.cards[ask.id] }

    var body: some View {
        VStack(alignment: .leading, spacing: Space.l) {
            header
            Text(DecisionsLogic.headline(ask))
                .font(Typo.pageTitle)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .accessibilityAddTraits(.isHeader)
            context
            provenance
            if !choices.isEmpty { picker }
            if !ask.hint.isEmpty {
                Label(ask.hint, systemImage: "timer")
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            answerRow
        }
    }

    private var header: some View {
        HStack(spacing: Space.s) {
            Badge(product: ask.product)
            if model.hasPage(ask.product) {
                Button(Format.product(ask.product)) { model.openProduct(ask.product) }
                    .buttonStyle(.plain)
                    .font(Typo.body.weight(.semibold))
                    .help("Open the \(Format.product(ask.product)) page")
            } else {
                Text(Format.product(ask.product)).font(Typo.body.weight(.semibold))
            }
            Text("· \(source.kindLabel)")
                .font(Typo.body)
                .foregroundStyle(Palette.textSecondary)
            Chip(text: DecisionsLogic.waitingLabel(seconds: DecisionsLogic.effectiveAge(ask, ageSeconds: model.age(of: ask), now: model.clock())),
                 color: Palette.needsYou)
            Spacer(minLength: Space.s)
            if model.capabilities.closeQuestions {
                Button {
                    model.snooze(ask)
                } label: {
                    Image(systemName: "alarm")
                }
                .buttonStyle(.bordered)
                .help("Snooze 1 day (S)")
                .accessibilityLabel("Snooze 1 day")
                Menu {
                    Button("Mark done") { model.markDone(ask) }
                    Button("Copy question") { model.copyQuestion(ask) }
                } label: {
                    Image(systemName: "ellipsis")
                }
                .menuStyle(.button)
                .fixedSize()
                .accessibilityLabel("More")
            }
        }
    }

    @ViewBuilder private var context: some View {
        if !ask.unblocks.isEmpty || !ask.context.isEmpty {
            VStack(alignment: .leading, spacing: Space.xs) {
                if !ask.unblocks.isEmpty {
                    Text("Unblocks \(ask.unblocks).").font(Typo.body.weight(.semibold))
                }
                if !ask.context.isEmpty {
                    ClampedText(text: ask.context, lines: 4)
                }
            }
        }
    }

    private var provenance: some View {
        HStack(alignment: .top, spacing: Space.m) {
            Image(systemName: source.symbol)
                .font(Typo.body)
                .foregroundStyle(Palette.textSecondary)
                .frame(width: Space.glyph)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: Space.xxs) {
                Text(DecisionsLogic.sourceLabel(ask))
                    .font(Typo.body)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Text(provenanceNote)
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let note = model.notes[ask.id] {
                    Label(note, systemImage: "doc.on.clipboard")
                        .font(Typo.caption)
                        .foregroundStyle(Palette.textSecondary)
                }
            }
            Spacer(minLength: Space.s)
            if let label = DecisionsLogic.openLabel(ask) {
                Button {
                    DecisionOpen.source(of: ask, model: model)
                } label: {
                    Label(label, systemImage: "arrow.up.forward.square")
                }
                .buttonStyle(.bordered)
                .disabled(!ask.hasOpenableLink && DecisionsLogic.fileTarget(ask.link) == nil)
                .help("\(label) (O)")
            }
        }
        .padding(Space.m)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Palette.surface, in: RoundedRectangle(cornerRadius: Radius.card))
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.border, lineWidth: Space.hairline))
    }

    /// When it was written, and that the scan time is not the ask time.
    private var provenanceNote: String {
        let read = model.fetchedAt.map { $0.formatted(.dateTime.hour().minute()) }
        let readPart = read.map { "Teyla last read it at \($0) today" } ?? "Teyla read it from the last scan"
        if let written = DecisionsLogic.writtenDate(ask) {
            return "Written \(DecisionsLogic.dayMonth(written)) · \(readPart); that is not when it was asked."
        }
        let age = DecisionsLogic.ageLabel(seconds: DecisionsLogic.effectiveAge(ask, ageSeconds: model.age(of: ask), now: model.clock()),
                                          now: model.clock())
        return "Asked \(age == "just now" ? age : "\(age) ago") · \(readPart)."
    }

    private var picker: some View {
        VStack(alignment: .leading, spacing: Space.s) {
            Text(DecisionsLogic.preselected(ask) != nil ? "Pick one. Recommended is selected." : "Pick one.")
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
            ForEach(choices) { choice in
                ChoiceRow(choice: choice, selected: choice.id == pick) { pick = choice.id }
            }
        }
    }

    @ViewBuilder private var answerRow: some View {
        switch status {
        case .sending(let text):
            HStack(spacing: Space.s) {
                ProgressView().controlSize(.small)
                Text(text).foregroundStyle(Palette.textSecondary).lineLimit(2)
            }
        case .done(let text):
            Label(text, systemImage: "checkmark.circle.fill")
                .foregroundStyle(Palette.saving)
                .lineLimit(2)
        case .failed(let message):
            VStack(alignment: .leading, spacing: Space.s) {
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(Palette.danger)
                    .font(Typo.body)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Button("Back") { model.dismissError(ask) }.buttonStyle(.bordered)
            }
        case nil:
            HStack(spacing: Space.s) {
                TextField(open ? "Answer…" : "Reason for the agent (optional)", text: $reason)
                    .textFieldStyle(.roundedBorder)
                    .focused(reasonFocused)
                    .onSubmit(onSend)
                    .onExitCommand(perform: onLeaveField)
                Button(action: onSend) {
                    Text("Send answer ⏎")
                }
                .buttonStyle(.borderedProminent)
                .disabled(!canSend)
                if model.assistantAvailable {
                    Button {
                        model.askAbout(DecisionsLogic.headline(ask))
                    } label: {
                        Label("Ask about this", systemImage: "sparkles")
                    }
                    .buttonStyle(.bordered)
                    .help("Ask Teyla about this decision (⌘J)")
                }
            }
        }
    }

    private var canSend: Bool {
        let picked = choices.first { $0.id == pick }
        return DecisionsLogic.answerText(ask: ask, choice: picked, reason: reason) != nil
    }
}

private struct ChoiceRow: View {
    let choice: AskChoice
    let selected: Bool
    var onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            VStack(alignment: .leading, spacing: Space.s) {
                HStack(alignment: .firstTextBaseline, spacing: Space.s) {
                    Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                        .font(Typo.body)
                        .foregroundStyle(selected ? Palette.primary : Palette.textSecondary)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: Space.xxs) {
                        HStack(spacing: Space.s) {
                            Text(choice.title)
                                .font(Typo.body.weight(.semibold))
                                .foregroundStyle(Palette.text)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                            if choice.recommended { Chip(text: "Recommended", color: Palette.primary) }
                        }
                        if !choice.summary.isEmpty {
                            Text(choice.summary)
                                .font(Typo.body)
                                .foregroundStyle(Palette.textSecondary)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    Spacer(minLength: Space.s)
                    if !choice.cost.isEmpty {
                        Text("Cost: \(choice.cost)").font(Typo.caption).foregroundStyle(Palette.textSecondary)
                    }
                }
                if selected, !choice.details.isEmpty {
                    Divider()
                    VStack(alignment: .leading, spacing: Space.xs) {
                        ForEach(Array(choice.details.enumerated()), id: \.offset) { _, row in
                            HStack(alignment: .firstTextBaseline, spacing: Space.m) {
                                Text(row.label)
                                    .font(Typo.caption)
                                    .foregroundStyle(Palette.textSecondary)
                                    .frame(width: Space.tableFigure, alignment: .leading)
                                Text(row.text)
                                    .font(Typo.body)
                                    .foregroundStyle(Palette.text)
                                    .multilineTextAlignment(.leading)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .padding(.leading, Space.glyph)
                }
            }
            .padding(Space.m)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(selected ? Palette.primaryTint : Palette.surface, in: RoundedRectangle(cornerRadius: Radius.card))
            .overlay(
                RoundedRectangle(cornerRadius: Radius.card)
                    .strokeBorder(selected ? Palette.primary : Palette.border, lineWidth: selected ? Space.xxs : Space.hairline)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// MARK: Up next

private struct UpNext: View {
    @Environment(AppModel.self) private var model
    let cards: [Ask]
    var onSelect: (Ask) -> Void

    var body: some View {
        if !cards.isEmpty {
            VStack(alignment: .leading, spacing: Space.s) {
                Text("Up next").font(Typo.cardTitle)
                HStack(alignment: .top, spacing: Space.m) {
                    ForEach(cards) { ask in card(ask) }
                    if cards.count == 1 { Color.clear.frame(maxWidth: .infinity) }
                }
            }
        }
    }

    private func card(_ ask: Ask) -> some View {
        VStack(alignment: .leading, spacing: Space.s) {
            HStack(alignment: .top, spacing: Space.s) {
                Badge(product: ask.product)
                Text(DecisionsLogic.headline(ask))
                    .font(Typo.body.weight(.semibold))
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text(DecisionsLogic.sourceLabel(ask))
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
                .lineLimit(1)
            if let line = defaultLine(ask) {
                Text(line).font(Typo.caption).foregroundStyle(Palette.textSecondary).lineLimit(1)
            }
            HStack(spacing: Space.s) {
                if let label = DecisionsLogic.openLabel(ask) {
                    Button(label.replacingOccurrences(of: "Open ", with: "Open ")) {
                        DecisionOpen.source(of: ask, model: model)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!ask.hasOpenableLink && DecisionsLogic.fileTarget(ask.link) == nil)
                }
                if let proposed = ask.proposedAnswer, ask.canUseProposedAnswer, model.cards[ask.id] == nil {
                    Button("Use default") { model.answer(ask, text: proposed) }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .help("Send the proposed answer")
                }
            }
        }
        .padding(Space.m)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Palette.surface, in: RoundedRectangle(cornerRadius: Radius.card))
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.border, lineWidth: Space.hairline))
        .contentShape(Rectangle())
        .onTapGesture { onSelect(ask) }
    }

    /// "Recommended: …" for a card with choices, "Default: …" for a proposed answer.
    private func defaultLine(_ ask: Ask) -> String? {
        if let recommended = DecisionsLogic.choices(ask).first(where: \.recommended), !DecisionsLogic.isOpenQuestion(ask) {
            return "Recommended: \(recommended.title)"
        }
        if let proposed = ask.proposedAnswer { return "Default: \(proposed)" }
        return nil
    }
}
