import Foundation

/// One line of the ⌘K command bar. The list is fixed: it holds go-to pages, New task, Refresh, and the actions the
/// Tools page shows right now. No model is asked, and nothing the owner types becomes a command.
struct CommandEntry: Identifiable, Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case go(AppRoute)
        case newTask
        case refresh
        /// An action on the Tools page: choosing it opens that card at its preview or confirm step; it never runs by itself.
        case tool(itemID: String, action: ToolAction)
    }

    var id: String
    var title: String
    /// The line under the title: the exact command for a tool action, else a few words.
    var detail: String
    var symbol: String
    var kind: Kind
    /// Other words the entry is found by, besides its title.
    var keywords: [String] = []

    /// True for an entry that can change the machine, so the bar names its command and says a confirm follows.
    var changesState: Bool {
        if case .tool(_, let action) = kind { return ToolCommands.effect(action.command) != .reads }
        return false
    }
}

enum CommandBar {
    /// The entries for the current state. A product appears by name when it has a page to open; `productKeywords` (by id) adds
    /// the words it is also found by, such as its repo, stage and platforms.
    static func entries(products: [(id: String, name: String)], report: AttentionReport?, capabilities: Capabilities,
                        productKeywords: [String: [String]] = [:]) -> [CommandEntry] {
        var out: [CommandEntry] = [
            CommandEntry(id: "go:home", title: "Go to Home", detail: "Core products and top decisions", symbol: "house", kind: .go(.home),
                         keywords: ["home", "core"]),
            CommandEntry(id: "go:decisions", title: "Go to Decisions", detail: "Questions that wait on you", symbol: "tray", kind: .go(.decisions),
                         keywords: ["decisions", "questions", "asks"]),
            CommandEntry(id: "go:portfolio", title: "Go to Products", detail: "Every product, with its health", symbol: "square.grid.2x2",
                         kind: .go(.portfolio), keywords: ["products", "portfolio", "all products"]),
        ]
        if capabilities.console {
            out.append(contentsOf: [
                CommandEntry(id: "go:growth", title: "Go to Growth", detail: "Posts today, drafts to review", symbol: "megaphone",
                             kind: .go(.growth), keywords: ["growth", "posts", "marketing", "content"]),
                CommandEntry(id: "go:money", title: "Go to Money", detail: "What leaves your accounts", symbol: "creditcard",
                             kind: .go(.money), keywords: ["money", "cost", "subscriptions", "spend", "cash"]),
                CommandEntry(id: "go:operations", title: "Go to Operations", detail: "What failed or needs capacity", symbol: "gauge.with.dots.needle.67percent",
                             kind: .go(.operations), keywords: ["operations", "machine", "failures", "tools", "attention", "backend", "disk"]),
                CommandEntry(id: "go:playbook", title: "Go to Playbook", detail: "What you have learned and standardized", symbol: "book",
                             kind: .go(.playbook), keywords: ["playbook", "guidelines", "models", "quotes", "learned"]),
                CommandEntry(id: "go:settings", title: "Go to Settings", detail: "How Teyla is set up on this Mac", symbol: "gearshape",
                             kind: .go(.settings), keywords: ["settings", "config", "preferences", "options"]),
            ])
        }
        for product in products where ProductCommands.isProductID(product.id) && !product.id.hasPrefix("(") {
            out.append(CommandEntry(id: "product:\(product.id)", title: "Open \(product.name)", detail: "Product page", symbol: "shippingbox",
                                    kind: .go(.product(product.id)), keywords: [product.id] + (productKeywords[product.id] ?? [])))
        }
        out.append(CommandEntry(id: "new-task", title: "New task", detail: "⌘N", symbol: "square.and.pencil", kind: .newTask, keywords: ["dispatch", "start"]))
        out.append(CommandEntry(id: "refresh", title: "Refresh", detail: "Read everything again", symbol: "arrow.clockwise", kind: .refresh, keywords: ["reload", "update"]))
        if capabilities.tools, let report {
            for item in report.items {
                for action in item.actions where ToolCommands.check(action.command).isAllowed {
                    out.append(CommandEntry(id: "tool:\(item.id):\(action.id)", title: "\(action.label): \(item.title)",
                                            detail: ToolCommands.display(action.command), symbol: item.symbol,
                                            kind: .tool(itemID: item.id, action: action), keywords: [item.kind]))
                }
            }
        }
        return out
    }

    /// Plain matching, no model: every word of the query must start a word in the title or a keyword, or sit inside the title.
    /// Entries that start with the query come first; the order the entries came in breaks ties.
    static func filter(_ entries: [CommandEntry], query: String) -> [CommandEntry] {
        let words = query.lowercased().split(whereSeparator: { $0.isWhitespace }).map(String.init)
        guard !words.isEmpty else { return entries }
        var scored: [(score: Int, index: Int, entry: CommandEntry)] = []
        for (index, entry) in entries.enumerated() {
            guard let score = score(entry, words: words) else { continue }
            scored.append((score, index, entry))
        }
        return scored.sorted { ($0.score, $0.index) < ($1.score, $1.index) }.map(\.entry)
    }

    /// Lower is better; nil is no match.
    private static func score(_ entry: CommandEntry, words: [String]) -> Int? {
        let title = entry.title.lowercased()
        let titleWords = title.split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
        let keys = entry.keywords.map { $0.lowercased() }
        // A tool action is also found by its command: "sweep" finds "Free space".
        var command = ""
        if case .tool = entry.kind { command = entry.detail.lowercased() }
        var total = 0
        for word in words {
            if title.hasPrefix(word) {
                total += 0
            } else if titleWords.contains(where: { $0.hasPrefix(word) }) {
                total += 1
            } else if keys.contains(where: { $0.hasPrefix(word) }) {
                total += 2
            } else if title.contains(word) {
                total += 3
            } else if !command.isEmpty, command.contains(word) {
                total += 4
            } else {
                return nil
            }
        }
        return total
    }

    /// The highlighted row after an arrow key; it stops at the ends instead of wrapping, so Return never lands somewhere unseen.
    static func moved(_ selection: Int, by step: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return min(max(selection + step, 0), count - 1)
    }

    /// The row to highlight after the list changed.
    static func clamped(_ selection: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return min(max(selection, 0), count - 1)
    }
}
