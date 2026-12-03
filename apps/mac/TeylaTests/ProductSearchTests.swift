import XCTest

final class ProductSearchTests: XCTestCase {
    private let products: [PortfolioProduct] = [
        PortfolioProduct(id: "sample-app", title: "Sample App", stage: "beta", focus: true,
                         platforms: [PlatformStatus(platform: "ios", state: "live")], next: "Ship the onboarding fix",
                         repo: "sample-org/sample-app"),
        PortfolioProduct(id: "tool", title: "Café Tool", stage: "live", reasons: ["Review is overdue"],
                         platforms: [PlatformStatus(platform: "web", state: "live")], repo: "sample-org/cafe-tool",
                         facts: ["2 questions wait"]),
        PortfolioProduct(id: "app-two", title: "Second", stage: "building",
                         platforms: [PlatformStatus(platform: "ios", state: "none"), PlatformStatus(platform: "macos", state: "none")],
                         repo: "sample-org/second"),
    ]

    private func ids(_ query: String) -> [String] { ProductSearch.filter(products, query: query).map(\.id) }

    func testEmptyQueryKeepsEveryProductInOrder() {
        XCTAssertEqual(ids(""), ["sample-app", "tool", "app-two"])
        XCTAssertEqual(ids("   "), ["sample-app", "tool", "app-two"])
    }

    func testTitleAndIDMatchesRankFirst() {
        // "app" is a word prefix in two titles/ids and only a repo word elsewhere.
        XCTAssertEqual(ids("app"), ["app-two", "sample-app"])
        XCTAssertEqual(ids("sample-app").first, "sample-app")
        XCTAssertEqual(ids("tool"), ["tool"])
    }

    func testExactBeatsPrefix() {
        let list = [PortfolioProduct(id: "tools", title: "Tools"), PortfolioProduct(id: "tool", title: "Tool")]
        XCTAssertEqual(ProductSearch.filter(list, query: "tool").map(\.id), ["tool", "tools"])
    }

    func testOtherFieldsMatchByWordPrefix() {
        XCTAssertEqual(ids("ios"), ["sample-app", "app-two"])
        XCTAssertEqual(ids("macos"), ["app-two"])
        XCTAssertEqual(ids("beta"), ["sample-app"])
        XCTAssertEqual(ids("focus"), ["sample-app"])
        XCTAssertEqual(ids("onboarding"), ["sample-app"])
        XCTAssertEqual(ids("overdue"), ["tool"])
        XCTAssertEqual(ids("questions"), ["tool"])
        XCTAssertEqual(ids("cafe-tool"), ["tool"])
    }

    func testMidWordIsNotAMatch() {
        XCTAssertEqual(ids("nboard"), [])
    }

    func testCaseAndDiacriticsAreIgnored() {
        XCTAssertEqual(ids("CAFE"), ["tool"])
        XCTAssertEqual(ids("café"), ["tool"])
        XCTAssertEqual(ids("IOS"), ["sample-app", "app-two"])
    }

    func testEveryWordMustMatch() {
        XCTAssertEqual(ids("ios beta"), ["sample-app"])
        XCTAssertEqual(ids("ios web"), [])
        XCTAssertEqual(ids("second macos"), ["app-two"])
    }

    func testNoMatchIsEmpty() {
        XCTAssertEqual(ids("zzz"), [])
    }

    func testCommandKeywords() {
        let words = ProductSearch.keywords(products[0])
        XCTAssertTrue(words.contains("sample-org/sample-app"))
        XCTAssertTrue(words.contains("beta"))
        XCTAssertTrue(words.contains("focus"))
        XCTAssertTrue(words.contains("iOS"))
        XCTAssertFalse(words.contains(""))
    }

    func testCommandBarFindsAProductByRepoAndPlatform() {
        let entries = CommandBar.entries(products: [(id: "sample-app", name: "sample-app")], report: nil,
                                         capabilities: Capabilities.full,
                                         productKeywords: ["sample-app": ProductSearch.keywords(products[0])])
        XCTAssertEqual(CommandBar.filter(entries, query: "ios").first?.id, "product:sample-app")
        XCTAssertEqual(CommandBar.filter(entries, query: "sample-org").first?.id, "product:sample-app")
    }

    func testSearchReachesParkedProducts() {
        let list = [PortfolioProduct(id: "live", title: "Live"), PortfolioProduct(id: "old", title: "Old", health: "parked")]
        func ids(_ filter: PortfolioFilter, _ query: String) -> [String] {
            ProductSearch.visible(list, filter: filter, showParked: false, query: query).map(\.id)
        }
        XCTAssertEqual(ids(.all, ""), ["live"])
        XCTAssertEqual(ids(.all, "old"), ["old"])
        XCTAssertEqual(ids(.all, "  "), ["live"])
        XCTAssertEqual(ids(.needsAttention, "old"), [])
    }
}
