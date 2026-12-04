import Foundation

// The Decisions page, master and detail (docs/APP.md): the list on the left, one decision in full on the right.
// This file holds what needs no view: the fallbacks for a CLI that sends no headline, choices or source, the filter and
// its counts, the age label, the next two cards and what each key does.

/// The segmented filter above the list.
enum DecisionFilter: Int, CaseIterable, Identifiable, Sendable {
    case all, pay, decide, doIt, muted

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .all: return "All"
        case .pay: return "Pay"
        case .decide: return "Decide"
        case .doIt: return "Do"
        case .muted: return "Muted"
        }
    }
}

/// Where a question came from, which picks its icon and the words of its provenance box.
enum DecisionSource: Equatable, Sendable {
    case designCard, claudeDesktop, claudeCode, codex, reminder, gate, other

    init(raw: String) {
        switch raw {
        case "design-card", "teyla-design": self = .designCard
        case "claude-desktop": self = .claudeDesktop
        case "claude-code", "claude": self = .claudeCode
        case "codex": self = .codex
        case "reminder": self = .reminder
        case "gate": self = .gate
        default: self = .other
        }
    }

    /// A document, a chat, a terminal or a bell.
    var symbol: String {
        switch self {
        case .designCard: return "doc.text"
        case .claudeDesktop: return "bubble.left"
        case .claudeCode, .codex: return "terminal"
        case .reminder: return "bell"
        case .gate, .other: return "questionmark.circle"
        }
    }

    /// "Design decision", "Claude session": what the header says before "Waiting on you".
    var kindLabel: String {
        switch self {
        case .designCard: return "Design decision"
        case .claudeDesktop, .claudeCode: return "Claude session"
        case .codex: return "Codex session"
        case .reminder: return "Reminder"
        case .gate: return "Gate"
        case .other: return "Question"
        }
    }

    var isSession: Bool { self == .claudeDesktop || self == .claudeCode || self == .codex }
}

/// What a key does on the Decisions page.
enum DecisionKeyAction: Equatable, Sendable {
    case move(Int)
    case pick(Int)
    case send
    case openSource
    case snooze
}

/// One key press, reduced to what the mapping needs.
enum DecisionKey: Equatable, Sendable {
    case up, down, enter
    case character(Character)
}

enum DecisionsLogic {
    /// A headline longer than this is cut at a word in the list.
    static let headlineWords = 15
    /// A date older than this reads "13 Nov" instead of "8d".
    static let datedAfter: TimeInterval = AskFold.olderAfter

    // MARK: Fallbacks

    /// The plain question: the CLI's headline, else the first sentence of the title or the question.
    static func headline(_ ask: Ask) -> String {
        let given = ask.headline.trimmingCharacters(in: .whitespacesAndNewlines)
        if !given.isEmpty { return given }
        for text in [ask.title, ask.question] {
            let sentence = firstSentence(text)
            if !sentence.isEmpty { return sentence }
        }
        return ask.question
    }

    /// The text up to the first full stop, question mark or line break that ends a sentence.
    static func firstSentence(_ text: String) -> String {
        let folded = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !folded.isEmpty else { return "" }
        var end = folded.endIndex
        var index = folded.startIndex
        while index < folded.endIndex {
            let ch = folded[index]
            let next = folded.index(after: index)
            if ch == "\n" { end = index; break }
            if ".?!".contains(ch), next == folded.endIndex || folded[next] == " " {
                end = ch == "." ? index : next
                break
            }
            index = next
        }
        return String(folded[folded.startIndex..<end]).trimmingCharacters(in: .whitespaces)
    }

    static func source(_ ask: Ask) -> DecisionSource {
        if let kind = ask.source?.kind, !kind.isEmpty { return DecisionSource(raw: kind) }
        return DecisionSource(raw: ask.harness)
    }

    /// "From <label>": the CLI's own label, else the harness and the product.
    static func sourceLabel(_ ask: Ask) -> String {
        if let label = ask.source?.label.trimmingCharacters(in: .whitespacesAndNewlines), !label.isEmpty { return label }
        let kind = source(ask)
        let product = Format.product(ask.product)
        switch kind {
        case .designCard: return "Design card in \(product)"
        case .claudeDesktop, .claudeCode: return "Claude session in \(product)"
        case .codex: return "Codex session in \(product)"
        case .reminder: return "A reminder you set"
        case .gate: return "A gate in \(product)"
        case .other: return product
        }
    }

    /// The button's words, or nil when the ask has nothing to open.
    static func openLabel(_ ask: Ask) -> String? {
        if let label = ask.source?.openLabel, !label.isEmpty { return label }
        return ask.hasOpenableLink ? ask.linkButtonTitle : nil
    }

    /// The radio rows. The CLI's choices when it sends them; else the option buttons, with "(recommended)" turned into
    /// the pill; else, for a question with a proposed default, that default as the one recommended row.
    static func choices(_ ask: Ask) -> [AskChoice] {
        if !ask.choices.isEmpty { return ask.choices }
        if !ask.options.isEmpty {
            return ask.options.enumerated().map { index, option in
                let (title, recommended) = stripRecommended(option)
                return AskChoice(id: "o\(index)", title: title, recommended: recommended)
            }
        }
        if let proposed = ask.proposedAnswer {
            return [AskChoice(id: "default", title: proposed, recommended: true)]
        }
        return []
    }

    /// The file a link names when it is an absolute path or `~/...`; a URL or a command is nil.
    static func fileTarget(_ link: String) -> URL? {
        let text = link.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix("file://") { return URL(string: text) }
        if text.hasPrefix("/") && !text.contains(" ") && !text.contains("<") { return URL(fileURLWithPath: text) }
        if text.hasPrefix("~/") && !text.contains(" ") { return URL(fileURLWithPath: NSString(string: text).expandingTildeInPath) }
        return nil
    }

    /// True when the rows are the stand-in for a question that has no choices of its own: a written answer is then
    /// the usual reply, and the reason field is that answer.
    static func isOpenQuestion(_ ask: Ask) -> Bool { ask.choices.isEmpty && ask.options.isEmpty }

    static func stripRecommended(_ option: String) -> (title: String, recommended: Bool) {
        let pattern = #"\s*\((?i:recommended)\)\s*"#
        guard option.range(of: pattern, options: .regularExpression) != nil else {
            return (option.trimmingCharacters(in: .whitespaces), false)
        }
        let stripped = option.replacingOccurrences(of: pattern, with: " ", options: .regularExpression)
        return (stripped.trimmingCharacters(in: .whitespaces), true)
    }

    /// The row a question opens on. The recommended one, except for a payment: a stray Return must not approve a charge.
    static func preselected(_ ask: Ask) -> String? {
        guard ask.decisionGroup != .pay else { return nil }
        return choices(ask).first { $0.recommended }?.id
    }

    /// The text `teyla answer` gets: the title of the picked row, then the reason after a dash. An open question sends
    /// the written text alone.
    static func answerText(ask: Ask, choice: AskChoice?, reason: String) -> String? {
        let note = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        if isOpenQuestion(ask), !note.isEmpty { return note }
        guard let choice else { return nil }
        return note.isEmpty ? choice.title : "\(choice.title) — \(note)"
    }

    // MARK: List

    static func filter(_ asks: [Ask], _ filter: DecisionFilter) -> [Ask] {
        switch filter {
        case .all: return asks
        case .muted: return asks.filter(\.muted)
        case .pay: return asks.filter { !$0.muted && $0.decisionGroup == .pay }
        case .decide: return asks.filter { !$0.muted && $0.decisionGroup == .decide }
        case .doIt: return asks.filter { !$0.muted && $0.decisionGroup == .doIt }
        }
    }

    static func count(_ asks: [Ask], _ which: DecisionFilter) -> Int { filter(asks, which).count }

    struct Section: Equatable, Identifiable {
        var filter: DecisionFilter
        var asks: [Ask]
        var id: Int { filter.id }
        var title: String { filter.title }
    }

    /// Pay, Decide, Do and Muted, each in rank order; an empty one is left out. The filter narrows to one.
    static func sections(_ asks: [Ask], filter chosen: DecisionFilter) -> [Section] {
        let kinds: [DecisionFilter] = chosen == .all ? [.pay, .decide, .doIt, .muted] : [chosen]
        return kinds.compactMap { kind in
            let rows = filter(asks, kind)
            return rows.isEmpty ? nil : Section(filter: kind, asks: rows)
        }
    }

    /// The rows in the order the list shows them: the order the arrow keys walk.
    static func flat(_ sections: [Section]) -> [Ask] { sections.flatMap(\.asks) }

    /// The row after `current` (or before, with a negative step); stays at the ends. With nothing selected, the first.
    static func move(from current: String?, by step: Int, in ids: [String]) -> String? {
        guard !ids.isEmpty else { return nil }
        guard let current, let index = ids.firstIndex(of: current) else { return ids[0] }
        return ids[min(max(index + step, 0), ids.count - 1)]
    }

    /// The selection after the list changed: kept when its row is still there, else the row that took its place.
    static func settle(selection: String?, previous: [String], now ids: [String]) -> String? {
        guard !ids.isEmpty else { return nil }
        if let selection, ids.contains(selection) { return selection }
        if let selection, let old = previous.firstIndex(of: selection) { return ids[min(old, ids.count - 1)] }
        return ids[0]
    }

    /// The next `count` rows after the selected one, for "Up next".
    static func nextUp(after id: String?, in rows: [Ask], count: Int = 2) -> [Ask] {
        guard let id, let index = rows.firstIndex(where: { $0.id == id }) else { return Array(rows.prefix(count)) }
        return Array(rows.dropFirst(index + 1).prefix(count))
    }

    // MARK: Age

    /// The age to show: since the card file was written when the CLI says so (a scan is not when it was asked), else the
    /// snapshot's age.
    static func effectiveAge(_ ask: Ask, ageSeconds: Double, now: Date) -> Double {
        if let written = writtenDate(ask) { return max(0, now.timeIntervalSince(written)) }
        return ageSeconds
    }

    static func writtenDate(_ ask: Ask) -> Date? {
        guard let text = ask.source?.writtenAt, !text.isEmpty else { return nil }
        return ISODate.parse(text)
    }

    /// "20 min", "7h", "5d"; a date older than seven days is "13 Nov".
    static func ageLabel(seconds: Double, now: Date) -> String {
        guard seconds > datedAfter else { return Format.age(seconds: seconds) }
        return dayMonth(now.addingTimeInterval(-seconds))
    }

    static func dayMonth(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone.current
        formatter.dateFormat = "d MMM"
        return formatter.string(from: date)
    }

    /// "Waiting on you · 20 d".
    static func waitingLabel(seconds: Double) -> String {
        let days = Int(seconds) / 86_400
        return days >= 1 ? "Waiting on you · \(days) d" : "Waiting on you · \(Format.age(seconds: seconds))"
    }

    // MARK: Keys

    /// What a key does. While the owner types in the reason field only Return is read (and the field sends it itself),
    /// so letters stay letters.
    static func action(for key: DecisionKey, typing: Bool) -> DecisionKeyAction? {
        switch key {
        case .enter: return .send
        case .up: return typing ? nil : .move(-1)
        case .down: return typing ? nil : .move(1)
        case .character(let ch):
            guard !typing else { return nil }
            switch Character(ch.lowercased()) {
            case "j": return .move(1)
            case "k": return .move(-1)
            case "o": return .openSource
            case "s": return .snooze
            default:
                if let digit = ch.wholeNumberValue, (1...9).contains(digit) { return .pick(digit - 1) }
                return nil
            }
        }
    }

    static let keyHint = "↑↓ move · 1–4 pick · ⏎ send · O open source · ⌘J ask"
}
