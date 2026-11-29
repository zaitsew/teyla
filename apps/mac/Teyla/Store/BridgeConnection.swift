import Foundation
import Observation
import os

/// The bridge token, readable from any thread: the transport asks for it on every call.
final class BridgeToken: Sendable {
    private let box = OSAllocatedUnfairLock<String?>(initialState: nil)
    var value: String? { box.withLock { $0 } }
    func set(_ token: String?) { box.withLock { $0 = token } }
}

/// The store build's link to the `teyla bridge` agent on this Mac (apps/mac/README.md): whether it runs, whether this app is
/// paired with it, and the pairing step. The token lives in the login keychain, like the relay key.
@MainActor
@Observable
final class BridgeConnection {
    enum State: Equatable {
        /// Not asked yet.
        case checking
        /// Nothing answers on the bridge port: `teyla bridge install` has not run, or the agent stopped.
        case down
        /// The bridge runs and this app holds no token (or lost it).
        case needsPairing
        /// A pairing request waits for Allow in the dialog on this Mac.
        case pairing
        case connected
    }

    /// What the Connect page shows, from the state and the last pairing outcome.
    enum Stage: Equatable {
        case checking
        /// Nothing answers on the bridge port: the install step comes first.
        case notInstalled
        /// The bridge runs and waits for "Connect".
        case idle
        /// The dialog on this Mac waits for Allow.
        case waiting
        case denied
        case timedOut
        /// Any other failure, with the text to show.
        case failed(String)
        case connected
    }

    /// How the last pairing request ended, when it did not connect. Cleared when a new request starts.
    enum Outcome: Equatable {
        case denied
        case timedOut
        case failed(String)
    }

    /// How long the bridge's dialog waits for an answer, in seconds.
    static let pairWaitSeconds = 120

    private(set) var state: State = .checking
    private(set) var outcome: Outcome?
    /// When the pairing request started, for the countdown.
    private(set) var pairingStarted: Date?
    @ObservationIgnored private var pairTask: Task<Void, Never>?
    /// The `teyla` version the bridge reported.
    private(set) var version: String?
    @ObservationIgnored private var verifying = false
    /// Why the last step failed.
    var notice: String?

    @ObservationIgnored private(set) var transport: BridgeTransport!
    @ObservationIgnored private let keys: any KeyStore
    @ObservationIgnored private let token = BridgeToken()
    @ObservationIgnored private let deviceName: String
    /// Called when the app becomes connected or stops being connected, so the window reads again from the right source.
    @ObservationIgnored var changed: (_ connected: Bool) -> Void = { _ in }

    static let service = "com.zaitsew.teyla.bridge"
    static let account = "bridge-token"

    init(keys: any KeyStore = MacKeyStore(service: BridgeConnection.service, account: BridgeConnection.account),
         session: URLSession? = nil,
         base: URL = URL(string: "http://127.0.0.1:\(BridgeTransport.defaultPort)")!,
         deviceName: String = Host.current().localizedName ?? "this Mac") {
        self.keys = keys
        self.deviceName = deviceName
        if let data = keys.load(), let text = String(data: data, encoding: .utf8), !text.isEmpty { token.set(text) }
        let box = token
        transport = BridgeTransport(base: base, session: session, token: { box.value },
                                    onUnauthorized: { [weak self] in Task { @MainActor in self?.tokenRejected() } },
                                    onUnreachable: { [weak self] in Task { @MainActor in await self?.transportFailed() } })
    }

    var isConnected: Bool { state == .connected }

    var stage: Stage {
        switch state {
        case .checking: return .checking
        case .down: return .notInstalled
        case .pairing: return .waiting
        case .connected: return .connected
        case .needsPairing:
            switch outcome {
            case .denied: return .denied
            case .timedOut: return .timedOut
            case .failed(let text): return .failed(text)
            case nil: return .idle
            }
        }
    }

    /// The shell route while the dialog waits: list the request, then approve it by its code.
    static let shellPending = "teyla bridge pending"
    static let shellApprove = "teyla bridge approve <code>"

    /// Whole seconds left in the dialog's wait, never below 0.
    static func secondsLeft(since start: Date, now: Date) -> Int {
        max(0, pairWaitSeconds - Int(now.timeIntervalSince(start)))
    }

    /// For the screenshots only: puts the connection in a state without a bridge.
    func showForPreview(_ state: State, outcome: Outcome? = nil, started: Date? = nil) {
        self.state = state
        self.outcome = outcome
        pairingStarted = started
    }
    var hasToken: Bool { token.value != nil }

    /// Asks the bridge whether it is there. With a token, the app counts as connected: the first call the bridge answers
    /// with 401 clears the token (`tokenRejected`).
    func probe() async {
        guard state != .pairing else { return }
        guard let ping = await transport.ping() else {
            move(to: .down)
            return
        }
        version = ping.version
        move(to: hasToken ? .connected : .needsPairing)
    }

    /// "Connect": asks the bridge for a token. The owner clicks Allow in the dialog the bridge shows on this Mac.
    func connect() async {
        guard state != .pairing else { return }
        notice = nil
        outcome = nil
        pairingStarted = Date()
        move(to: .pairing)
        let task = Task { await pairOnce() }
        pairTask = task
        await task.value
    }

    /// "Cancel" while the dialog waits: stops asking and goes back to the Connect button.
    func cancelPairing() {
        guard state == .pairing else { return }
        pairTask?.cancel()
        pairTask = nil
        pairingStarted = nil
        move(to: .needsPairing)
    }

    private func pairOnce() async {
        do {
            let issued = try await transport.pair(device: deviceName)
            guard !Task.isCancelled else { return }
            try keys.save(Data(issued.utf8))
            token.set(issued)
            pairingStarted = nil
            move(to: .connected)
        } catch {
            guard !Task.isCancelled, state == .pairing else { return }
            pairingStarted = nil
            switch error {
            case BridgeError.unreachable:
                notice = error.localizedDescription
                move(to: .down)
            case BridgeError.pairingDenied:
                outcome = .denied
                notice = error.localizedDescription
                move(to: .needsPairing)
            case BridgeError.pairingTimedOut:
                outcome = .timedOut
                notice = error.localizedDescription
                move(to: .needsPairing)
            default:
                outcome = .failed(error.localizedDescription)
                notice = error.localizedDescription
                move(to: .needsPairing)
            }
        }
    }

    /// A call could not reach the bridge (refused, or a connection that stayed dropped). Ask once more with a ping: when
    /// nothing answers, the agent is gone, so the window falls back to the setup card or the relay folder and shows
    /// the install command. The token is kept (only a 401 clears it); `probe` reconnects when the agent is back.
    func transportFailed() async {
        guard state == .connected, !verifying else { return }
        verifying = true
        defer { verifying = false }
        if await transport.ping() == nil { move(to: .down) }
    }

    /// The bridge answered 401: the token is revoked or unknown. Forget it and ask to connect again.
    func tokenRejected() {
        guard hasToken || state == .connected else { return }
        keys.delete()
        token.set(nil)
        notice = "The bridge no longer knows this app. Connect again."
        move(to: .needsPairing)
    }

    private func move(to next: State) {
        let was = state
        if next == .down || next == .connected { outcome = nil }
        state = next
        if (was == .connected) != (next == .connected) { changed(next == .connected) }
    }
}

/// The store build's backend: the teyla command through the bridge once this app is paired with it, else the relay folder
/// (or the sample). Every call goes to whichever is selected at that moment.
final class StoreRouter: TeylaBackend, Sendable {
    private let relay: any TeylaBackend
    private let bridged: any TeylaBackend
    private let useBridge = OSAllocatedUnfairLock(initialState: false)

    init(relay: any TeylaBackend, bridged: any TeylaBackend) {
        self.relay = relay
        self.bridged = bridged
    }

    func select(bridge: Bool) { useBridge.withLock { $0 = bridge } }
    var isBridged: Bool { useBridge.withLock { $0 } }
    private var active: any TeylaBackend { isBridged ? bridged : relay }

    var usesFixture: Bool { active.usesFixture }
    func state() async throws -> Snapshot { try await active.state() }
    func answer(id: String, text: String) async throws -> AnswerResult { try await active.answer(id: id, text: text) }
    func say(ref: String, text: String) async throws -> AnswerResult { try await active.say(ref: ref, text: text) }
    func dispatch(product: String, harness: Harness, text: String) async throws -> AnswerResult {
        try await active.dispatch(product: product, harness: harness, text: text)
    }
    func productPage(id: String, quick: Bool) async throws -> ProductPageData { try await active.productPage(id: id, quick: quick) }
    func binaryPath() async -> String? { await active.binaryPath() }
    func forgetBinary() { active.forgetBinary() }
    func snooze(id: String, days: Int) async throws { try await active.snooze(id: id, days: days) }
    func markDone(id: String) async throws { try await active.markDone(id: id) }
    func setStage(id: String, stage: ProductStage) async throws { try await active.setStage(id: id, stage: stage) }
    func setFocus(id: String, focus: Bool) async throws { try await active.setFocus(id: id, focus: focus) }
    func setCore(ids: [String]) async throws { try await active.setCore(ids: ids) }
    func setType(id: String, type: StartupType) async throws { try await active.setType(id: id, type: type) }
    func startupFocus() async throws -> String? { try await active.startupFocus() }
    func ycSheet(id: String) async throws -> YCSheet { try await active.ycSheet(id: id) }
    func ycAnswer(id: String, box: String, text: String) async throws { try await active.ycAnswer(id: id, box: box, text: text) }
    func undoAsk(id: String) async throws { try await active.undoAsk(id: id) }
    func acceptClose(ids: [String]) async throws { try await active.acceptClose(ids: ids) }
    func start() async throws -> StartReport { try await active.start() }
    func attention() async throws -> AttentionReport { try await active.attention() }
    func console(refresh: Bool) async throws -> ConsoleReport { try await active.console(refresh: refresh) }
    func consoleCached() async -> ConsoleReport? { await active.consoleCached() }
    func growthDrafts() async throws -> GrowthDrafts.Read { try await active.growthDrafts() }
    func saleAttempts() async throws -> SaleLedger.Read { try await active.saleAttempts() }
    func activity(weeks: Int) async throws -> ActivityReport { try await active.activity(weeks: weeks) }
    func gtmToday() async throws -> GtmToday { try await active.gtmToday() }
    func gtmGoalAdd(title: String, weekly: [GtmWeeklyNumber], deadline: String?, doneWhen: String?, perDay: Int?) async throws {
        try await active.gtmGoalAdd(title: title, weekly: weekly, deadline: deadline, doneWhen: doneWhen, perDay: perDay)
    }
    func gtmGoalSet(id: String, weekly: [GtmWeeklyNumber], title: String?, deadline: String?, doneWhen: String?) async throws {
        try await active.gtmGoalSet(id: id, weekly: weekly, title: title, deadline: deadline, doneWhen: doneWhen)
    }
    func teylaConfig() async throws -> TeylaConfig { try await active.teylaConfig() }
    func runTool(_ argv: [String]) async throws -> String { try await active.runTool(argv) }
    func apply(offerID: String) async throws -> String { try await active.apply(offerID: offerID) }
    func notes() async throws -> [NoteItem] { try await active.notes() }
    func suggestNote(text: String, products: [String]) async throws -> NoteSuggestion {
        try await active.suggestNote(text: text, products: products)
    }
    func saveNote(text: String, product: String) async throws -> NoteItem { try await active.saveNote(text: text, product: product) }
    func linkNote(id: String, product: String) async throws { try await active.linkNote(id: id, product: product) }
    func dropNote(id: String) async throws { try await active.dropNote(id: id) }
    func setRelay(on: Bool) async throws { try await active.setRelay(on: on) }
    func relayPair() async throws -> String { try await active.relayPair() }
}
