import Foundation

/// Plain-text search over the products. No model, no network: every query word must start a word somewhere in the product.
/// Pure Foundation, so the iOS app can compile it later without a change here.
enum ProductSearch {
    /// The products that match, best first. An empty query returns every product in its original order.
    /// A match on the title or id ranks above a match on the repo, stage, focus, platforms, next step, reasons or facts;
    /// the original order breaks ties.
    static func filter(_ products: [PortfolioProduct], query: String) -> [PortfolioProduct] {
        let words = tokens(query)
        guard !words.isEmpty else { return products }
        var scored: [(score: Int, index: Int, product: PortfolioProduct)] = []
        for (index, product) in products.enumerated() {
            guard let score = score(product, words: words) else { continue }
            scored.append((score, index, product))
        }
        return scored.sorted { ($0.score, $0.index) < ($1.score, $1.index) }.map(\.product)
    }

    /// What the Products page lists: the segment and the parked switch, then the query. A non-empty query also searches
    /// parked products, so a search never answers "no match" for a product the owner parked.
    static func visible(_ products: [PortfolioProduct], filter: PortfolioFilter, showParked: Bool, query: String) -> [PortfolioProduct] {
        let searching = !query.trimmingCharacters(in: .whitespaces).isEmpty
        return Self.filter(filter.apply(products, showParked: showParked || searching), query: query)
    }

    /// The words the command bar finds a product by, besides its name: repo, stage, focus and platforms.
    static func keywords(_ product: PortfolioProduct) -> [String] {
        var out = [product.id, product.repo, product.stage]
        if product.focus { out.append("focus") }
        for platform in product.platforms {
            out.append(platform.platform)
            out.append(PortfolioText.platformName(platform.platform))
        }
        return out.filter { !$0.isEmpty }
    }

    /// Lower is better; nil is no match.
    private static func score(_ product: PortfolioProduct, words: [String]) -> Int? {
        let title = fold(product.title)
        let id = fold(product.id)
        let titleWords = tokens(product.title) + tokens(product.id)
        var otherWords: [String] = []
        for text in [product.repo, product.stage, product.next] + product.reasons + product.facts {
            otherWords.append(contentsOf: tokens(text))
        }
        if product.focus { otherWords.append("focus") }
        for platform in product.platforms {
            otherWords.append(contentsOf: tokens(platform.platform))
            otherWords.append(contentsOf: tokens(PortfolioText.platformName(platform.platform)))
        }
        var total = 0
        for word in words {
            if title == word || id == word {
                total += 0
            } else if title.hasPrefix(word) || id.hasPrefix(word) {
                total += 1
            } else if titleWords.contains(where: { $0.hasPrefix(word) }) {
                total += 2
            } else if otherWords.contains(where: { $0.hasPrefix(word) }) {
                total += 3
            } else {
                return nil
            }
        }
        return total
    }

    /// Lowercase, no diacritics.
    private static func fold(_ text: String) -> String {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }

    /// Folded words, split at anything that is not a letter or a digit.
    private static func tokens(_ text: String) -> [String] {
        fold(text).split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
    }
}
