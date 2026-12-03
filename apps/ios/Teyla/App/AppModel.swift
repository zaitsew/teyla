import Foundation
#if canImport(WidgetKit)
import WidgetKit
#endif
import Observation
import UIKit

/// What the screen shows about the link to the Mac.
enum Connection: Equatable {
    /// Reading for the first time.
    case reading
    /// No file, or a file that failed the signature check. Nothing from it is shown.
    case waiting
    /// The file is in iCloud and being downloaded.
    case syncing
    case live
    /// Sample data from `TEYLA_STATE_FIXTURE`; nothing is read or written.
    case fixture
    /// The bundled sample, shown while no Mac is paired; nothing is read or written.
    case sample
}

@MainActor
@Observable
final class AppModel {
    private(set) var snapshot: Snapshot?
    /// The startup blocks (docs/STARTUP.md) read from the same bytes as `snapshot`; `generated` says which snapshot they belong to.
    private var startupBlocks: (generated: String, byProduct: [String: PhoneStartup]) = ("", [:])
    private(set) var connection: Connection = .reading
    private(set) var pending: [PendingAction]
    private(set) var isRefreshing = false
    private(set) var folderName: String?
    private(set) var hasKey: Bool
    /// Set when sending fails before anything reached the folder.
    var sendError: String?
    /// The Ask Teyla sheet, opened from Home, Products or More. The chat lives here so it survives closing the sheet.
    var assistantPresented = false
    /// Set when a pairing link cannot be used; shown once, then cleared.
    var pairingError: String?
    /// A key that arrived by link while another key is stored. It replaces the stored one only after the
    /// owner confirms: any web page can open a `teyla-pair:` link.
    private(set) var pendingPairing: Data?
    /// A different link arrived while `pendingPairing` waited. A yes then stores nothing.
    private var pendingPairingConflict = false
    /// The onboarding step the owner has finished (`done` screen shown once).
    private(set) var setupFinished: Bool
    /// Forces an onboarding step for screenshots (`TEYLA_ONBOARDING_STEP`); never set in normal use.
    let forcedStep: Int?

    let fixtureURL: URL?
    var isFixture: Bool { fixtureURL != nil }
    /// True while the bundled sample is shown instead of a paired Mac. Every send is simulated.
    private(set) var isSample: Bool

    private let keyStore: KeyStore
    private let sampleData: () -> Data?
    private var pendingStore: PendingStore
    private let defaults: UserDefaults
    private var folderURL: URL?
    private var scopedURL: URL?
    private var key: Data?
    /// `kind:target` of the sends being written now; a second tap on the same card waits for the first.
    private(set) var sending: Set<String> = []
    /// Unsent answers by question id, kept here so a card that leaves the screen
    /// (the Older fold closing, a refresh) does not drop what was typed.
    var drafts: [String: String] = [:]
    /// A refresh was asked for while one was running (re-pairing, a new folder): run once more.
    private var refreshAgain = false

    private static let finishedKey = "setupFinished"
    private static let sampleKey = "sampleMode"

    init(environment: [String: String] = ProcessInfo.processInfo.environment,
         defaults: UserDefaults = .standard,
         keyStore: KeyStore = KeychainKeyStore(),
         sampleData: @escaping () -> Data? = { SampleData.bundled() }) {
        self.defaults = defaults
        self.keyStore = keyStore
        self.sampleData = sampleData
        let fixturePath = environment["TEYLA_STATE_FIXTURE"] ?? defaults.string(forKey: "TEYLA_STATE_FIXTURE")
        fixtureURL = fixturePath.flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0) }
        forcedStep = (environment["TEYLA_ONBOARDING_STEP"] ?? defaults.string(forKey: "TEYLA_ONBOARDING_STEP"))
            .flatMap(Int.init)
        // `TEYLA_SAMPLE=1` (or `-TEYLA_SAMPLE YES`) starts in sample mode; the owner's choice is kept in defaults.
        let requested = (environment["TEYLA_SAMPLE"] ?? defaults.string(forKey: "TEYLA_SAMPLE")).map {
            ["1", "yes", "true"].contains($0.lowercased())
        } ?? false
        let sample = fixtureURL == nil && (requested || defaults.bool(forKey: Self.sampleKey))
        isSample = sample
        let store: PendingStore = fixtureURL == nil && !sample ? DefaultsPendingStore(defaults: defaults) : MemoryPendingStore()
        pendingStore = store
        pending = store.load()
        let loaded = fixtureURL == nil ? keyStore.load() : nil
        key = loaded
        hasKey = loaded != nil
        setupFinished = defaults.bool(forKey: Self.finishedKey)
        if fixtureURL == nil { openFolder(FolderBookmark.resolve(defaults: defaults)) }
    }

    // MARK: Setup

    var hasFolder: Bool { folderURL != nil }

    /// 0 folder, 1 pair, 2 done, 3 the main screen.
    var setupStep: Int {
        if let forcedStep { return min(max(forcedStep, 0), 3) }
        if isFixture || isSample { return 3 }
        if !hasFolder { return 0 }
        if !hasKey { return 1 }
        return setupFinished ? 3 : 2
    }

    func chooseFolder(_ url: URL) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        do {
            try FolderBookmark.save(url, defaults: defaults)
        } catch {
            sendError = "Could not keep access to that folder: \(error.localizedDescription)"
            return
        }
        openFolder(FolderBookmark.resolve(defaults: defaults))
        Task { await refresh() }
    }

    /// Returns false when the string is not a pairing string.
    @discardableResult
    func pair(with string: String) -> Bool {
        guard let newKey = RelayCrypto.parsePairing(string) else { return false }
        return install(newKey)
    }

    /// What a `teyla-pair:` link did.
    enum PairingLinkOutcome: Equatable {
        /// No key was stored; this one is now.
        case paired
        /// The link carries the key already stored. Nothing changed.
        case unchanged
        /// A different key is stored. Nothing changed until `confirmPendingPairing()`.
        case needsConfirmation
        /// Not a pairing link; `pairingError` says so.
        case invalid
        /// The key was fine but could not be stored; `sendError` says why.
        case failed
        /// The stored key could not be read, so nothing was changed; `pairingError` says so.
        case unreadable
        /// A different link arrived while one waited for the owner's yes. Neither will be stored; `pairingError` says so.
        case conflicting
    }

    private static let pairingConflictMessage =
        "Two different pairing links arrived, so Teyla changed nothing. Scan the code on your Mac again."

    /// Handles a link opened from the Camera or a web page. The first pairing is automatic. A key that
    /// differs from the stored one is held back until the owner confirms.
    @discardableResult
    func handlePairingLink(_ url: URL) -> PairingLinkOutcome {
        guard url.scheme?.lowercased() == "teyla-pair", let newKey = RelayCrypto.parsePairing(url.absoluteString) else {
            pairingError = RelayError.badPairing.errorDescription
            return .invalid
        }
        // The launch may have read the Keychain while it was unavailable: read again before calling it empty.
        if key == nil, let stored = keyStore.load() {
            key = stored
            hasKey = true
        }
        guard let current = key else {
            guard keyStore.isKnownEmpty() else {
                pairingError = "Teyla could not read its stored key, so it changed nothing. Unlock your iPhone and open the link again."
                return .unreadable
            }
            return install(newKey) ? .paired : .failed
        }
        if current == newKey {
            return .unchanged
        }
        // The alert names no key, so a page must not swap the one the owner is about to accept. Only the owner's answer
        // clears a waiting key: a link that cleared it would let the next link take its place under the open alert.
        if let pendingPairing, pendingPairingConflict || pendingPairing != newKey {
            pendingPairingConflict = true
            pairingError = Self.pairingConflictMessage
            return .conflicting
        }
        pendingPairing = newKey
        return .needsConfirmation
    }

    /// The owner said yes: the held key replaces the stored one. After a conflict there is no telling which link the
    /// yes was for, so nothing is stored.
    func confirmPendingPairing() {
        guard let newKey = pendingPairing else { return }
        let conflict = pendingPairingConflict
        cancelPendingPairing()
        guard !conflict else {
            pairingError = Self.pairingConflictMessage
            return
        }
        if install(newKey) {
            // Whatever was read with the old key is not the new Mac's.
            snapshot = nil
            connection = .reading
            clearWidget()
        }
    }

    func cancelPendingPairing() {
        pendingPairing = nil
        pendingPairingConflict = false
    }

    private func install(_ newKey: Data) -> Bool {
        do {
            try keyStore.save(newKey)
        } catch {
            sendError = error.localizedDescription
            return false
        }
        key = newKey
        hasKey = true
        if isSample { leaveSample() }
        Task { await refresh() }
        return true
    }

    /// Shows the bundled sample. Nothing is read from the folder, and every send is simulated.
    func startSample() {
        isSample = true
        defaults.set(true, forKey: Self.sampleKey)
        pendingStore = MemoryPendingStore()
        pending = []
        loadSample()
    }

    /// Back to onboarding: the folder, the pairing and whatever was waiting to be sent come back as they were.
    func leaveSample() {
        isSample = false
        defaults.set(false, forKey: Self.sampleKey)
        snapshot = nil
        connection = .reading
        pendingStore = DefaultsPendingStore(defaults: defaults)
        pending = pendingStore.load()
    }

    func finishSetup() {
        defaults.set(true, forKey: Self.finishedKey)
        setupFinished = true
    }

    /// Forgets the Mac: the key, the folder and anything waiting to be sent.
    func forgetMac() {
        keyStore.delete()
        cancelPendingPairing()
        FolderBookmark.clear(defaults: defaults)
        defaults.set(false, forKey: Self.finishedKey)
        scopedURL?.stopAccessingSecurityScopedResource()
        scopedURL = nil
        folderURL = nil
        folderName = nil
        key = nil
        hasKey = false
        setupFinished = false
        snapshot = nil
        connection = .reading
        setPending([])
        clearWidget()
    }

    /// The widget's copy goes with the Mac it came from.
    private func clearWidget() {
        guard let url = ActivityWidgetStore.url(), (try? FileManager.default.removeItem(at: url)) != nil else { return }
        #if canImport(WidgetKit)
        WidgetCenter.shared.reloadTimelines(ofKind: ActivityWidgetStore.kind)
        #endif
    }

    func restartPairing() {
        keyStore.delete()
        key = nil
        hasKey = false
        setupFinished = false
        snapshot = nil
        connection = .reading
        clearWidget()
    }

    private func openFolder(_ url: URL?) {
        scopedURL?.stopAccessingSecurityScopedResource()
        scopedURL = nil
        folderURL = url
        folderName = url?.lastPathComponent
        if let url, url.startAccessingSecurityScopedResource() { scopedURL = url }
    }

    // MARK: Reading

    func refresh() async {
        guard !isRefreshing else {
            refreshAgain = true
            return
        }
        isRefreshing = true
        defer { isRefreshing = false }
        repeat {
            refreshAgain = false
            await refreshOnce()
        } while refreshAgain
    }

    private func refreshOnce() async {
        if isSample {
            loadSample()
            return
        }
        if let fixtureURL {
            loadFixture(fixtureURL)
            return
        }
        guard let folderURL, let key else { return }
        let store = RelayStore(folder: folderURL)
        let read = await Task.detached(priority: .utility) { store.readState() }.value
        // The folder or the key changed while the file was being read (a new pairing): this read was
        // verified against the old key, so it is dropped, not shown. The refresh that pairing asked for runs next.
        guard self.folderURL == folderURL, self.key == key else { return }
        switch read {
        case .missing, .failed:
            snapshot = nil
            connection = .waiting
        case .downloading:
            connection = .syncing
        case .data(let file):
            switch RelayCrypto.verifyStateFile(file, key: key) {
            case .valid(let json):
                if let decoded = try? PhoneFormat.decodeSnapshot(json) {
                    snapshot = decoded
                    startupBlocks = (decoded.generated, PhoneStartupIndex.decode(json))
                    connection = .live
                    publishWidget(decoded)
                } else {
                    snapshot = nil
                    connection = .waiting
                }
            case .malformed, .badSignature:
                // Nothing from an unsigned or wrongly signed file reaches the screen.
                snapshot = nil
                connection = .waiting
            }
        }
        await collectSent(store)
        await flushTasteQueue(store: store, key: key)
        prune()
    }

    /// Signs and writes what the Share extension saved (`TasteQueue`), oldest first. A request that cannot be written
    /// stays in the queue for the next refresh; one that can never be valid is dropped, so it does not block the rest.
    private(set) var tasteDelivered = 0

    func flushTasteQueue(store: RelayStore, key: Data, queue: TasteQueue? = TasteQueue.shared()) async {
        guard let queue else { return }
        let device = RelayCrypto.sanitizedDevice(UIDevice.current.name)
        let delivered = await Task.detached(priority: .utility) { () -> Int in
            var n = 0
            for item in queue.pending() {
                let drop: TasteDrop
                do {
                    drop = try TasteDrop.make(item.request, image: item.image, device: device, key: key)
                } catch {
                    queue.remove(id: item.request.id)
                    continue
                }
                do {
                    try store.writeTaste(drop)
                    queue.remove(id: item.request.id)
                    n += 1
                } catch {
                    break
                }
            }
            return n
        }.value
        tasteDelivered += delivered
    }

    /// The home-screen widget's copy (counts and levels only) goes to the App Group, and WidgetKit redraws when it changed.
    /// Only a signed snapshot from the paired Mac gets here: the sample and fixtures never write it.
    private func publishWidget(_ snapshot: Snapshot) {
        // A snapshot without activity (a Mac that sends none, or another Mac) must not leave older numbers on the widget.
        guard let data = WidgetBridge.data(from: snapshot) else { return clearWidget() }
        guard ActivityWidgetStore.write(data) else { return }
        #if canImport(WidgetKit)
        WidgetCenter.shared.reloadTimelines(ofKind: ActivityWidgetStore.kind)
        #endif
    }

    private func loadSample() {
        guard let data = sampleData(), let shifted = SampleData.shifted(data), let decoded = try? PhoneFormat.decodeSnapshot(shifted) else {
            snapshot = nil
            connection = .waiting
            return
        }
        snapshot = decoded
        startupBlocks = (decoded.generated, PhoneStartupIndex.decode(shifted))
        connection = .sample
    }

    private func loadFixture(_ url: URL) {
        guard let data = try? Data(contentsOf: url), let decoded = try? PhoneFormat.decodeSnapshot(data) else {
            snapshot = nil
            connection = .waiting
            return
        }
        snapshot = decoded
        startupBlocks = (decoded.generated, PhoneStartupIndex.decode(data))
        connection = .fixture
    }

    // MARK: Sending

    func action(for kind: OutboxKind, target: String) -> PendingAction? {
        pending.last { $0.kind == kind && $0.target == target }
    }

    func isSending(_ kind: OutboxKind, target: String) -> Bool {
        sending.contains("\(kind.rawValue):\(target)")
    }

    /// Sent from this phone and no longer on a card: new tasks, and answers or corrections whose question or
    /// session the Mac has since dropped. Their result stays visible until it is dismissed.
    func sentWithoutCard(in snapshot: Snapshot) -> [PendingAction] {
        pending.filter { action in
            switch action.kind {
            case .dispatch: return true
            case .answer: return !snapshot.asks.contains { $0.id == action.target }
            case .say: return !snapshot.running.contains { $0.ref == action.target }
            // Closing and reopening report on the Decisions tab, not in "Sent from this iPhone".
            case .close, .reopen: return false
            // A "+1" reports on the Growth tab's activity card.
            case .activity: return false
            // An Ask Teyla reply is read by its sheet and dismissed at once.
            case .ask: return false
            }
        }
    }

    /// Builds, signs and writes one outbox entry. Returns true when it was handed to the folder
    /// (or, in fixture mode, accepted), so the caller can clear its field.
    @discardableResult
    func send(kind: OutboxKind, target: String, aboutText: String, label: String, text: String) async -> Bool {
        let slot = "\(kind.rawValue):\(target)"
        guard !sending.contains(slot) else { return false }
        sending.insert(slot)
        defer { sending.remove(slot) }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let device = RelayCrypto.sanitizedDevice(UIDevice.current.name)
        if isFixture || isSample {
            guard let entry = try? OutboxEntry.make(kind: kind, target: target, aboutText: aboutText, text: trimmed,
                                                    device: device, key: Data(repeating: 0, count: 32)) else {
                sendError = "That cannot be sent."
                return false
            }
            record(entry, label: label)
            if isSample {
                apply(SentResult(id: entry.id, ok: true, via: SampleData.via, answer: previewAnswer(kind, aboutText)))
            } else {
                simulateReply(id: entry.id, answer: previewAnswer(kind, aboutText))
            }
            return true
        }
        guard let folderURL, let key else {
            sendError = "Choose the folder and pair with your Mac first."
            return false
        }
        do {
            let entry = try OutboxEntry.make(kind: kind, target: target, aboutText: aboutText, text: trimmed,
                                             device: device, key: key)
            let store = RelayStore(folder: folderURL)
            try await Task.detached(priority: .userInitiated) { try store.writeOutbox(entry) }.value
            record(entry, label: label)
            return true
        } catch {
            sendError = error.localizedDescription
            return false
        }
    }

    private func record(_ entry: OutboxEntry, label: String) {
        var list = pending
        // An Ask Teyla payload holds the chat: it is not kept on the phone.
        list.append(PendingAction(id: entry.id, kind: entry.kind, target: entry.target, label: label,
                                  text: entry.kind == .ask ? "" : entry.text, created: Date(), outcome: nil))
        setPending(list)
    }

    /// Fixture mode has no Mac: the reply comes back from here after a moment.
    private func simulateReply(id: String, answer: String = "") {
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(1.2))
            self?.apply(SentResult(id: id, ok: true, via: "fixture", answer: answer))
        }
    }

    private func collectSent(_ store: RelayStore) async {
        let waiting = Set(pending.filter(\.isWaiting).map(\.id))
        guard !waiting.isEmpty else { return }
        let results = await Task.detached(priority: .utility) { store.readSent(ids: waiting) }.value
        for result in results { apply(result) }
        // The result is stored on the phone first; only then is the Mac's file removed.
        await Task.detached(priority: .utility) { for result in results { store.deleteSent(id: result.id) } }.value
    }

    private func apply(_ result: SentResult) {
        var list = pending
        guard let index = list.firstIndex(where: { $0.id == result.id }) else { return }
        list[index].outcome = .init(ok: result.ok, via: result.via, detail: result.detail,
                                    answer: result.answer.isEmpty ? nil : result.answer)
        // A reply nobody waits for any more (the sheet timed out or the chat was cleared) is read, its file removed, and dropped.
        if abandonedAsks.remove(result.id) != nil { list.remove(at: index) }
        setPending(list)
    }

    // MARK: Ask Teyla

    /// A preview (sample or fixture) calls no model; the sheet shows a labelled stand-in.
    private func previewAnswer(_ kind: OutboxKind, _ question: String) -> String {
        kind == .ask ? AssistantLogic.previewAnswer(for: question).answer : ""
    }

    /// Signs and writes one `ask` entry. Returns its id, or nil when it was not handed to the folder (`sendError` says why).
    func sendAsk(question: String, history: [AssistantTurn]) async -> String? {
        guard let question = PhoneAssistant.question(question),
              let text = try? PhoneAssistant.payload(question: question, history: history) else {
            sendError = "That question cannot be sent."
            return nil
        }
        guard await send(kind: .ask, target: PhoneAssistant.target, aboutText: question, label: "Ask Teyla", text: text) else { return nil }
        return action(for: .ask, target: PhoneAssistant.target)?.id
    }

    /// The Mac's result for one entry, nil until `sent/<id>.json` has been read.
    func outcome(of id: String) -> PendingAction.Outcome? {
        pending.first { $0.id == id }?.outcome
    }

    /// True while a question waits for the Mac: the relay is then read every 3 s instead of every 15 s.
    var hasWaitingAsk: Bool { pending.contains { $0.kind == .ask && $0.isWaiting && !abandonedAsks.contains($0.id) } }

    /// The sheet stopped waiting for this entry. A late reply is still collected, so its `sent/` file is deleted, and then dropped.
    func abandonAsk(_ id: String) {
        guard pending.contains(where: { $0.id == id }) else { return }
        if outcome(of: id) != nil { dismiss(id) } else { abandonedAsks.insert(id) }
    }

    @ObservationIgnored private var abandonedAsks: Set<String> = []

    /// Removes a shown result (or a stuck entry) from the phone.
    func dismiss(_ id: String) {
        setPending(pending.filter { $0.id != id })
    }

    private func prune() {
        let now = Date()
        let kept = pending.filter { action in
            let age = now.timeIntervalSince(action.created)
            return action.isWaiting ? age < 7 * 86_400 : age < 86_400
        }
        if kept.count != pending.count { setPending(kept) }
    }

    private func setPending(_ list: [PendingAction]) {
        pending = list
        // Ask Teyla is memory only: its question and answer never reach UserDefaults.
        pendingStore.save(list.filter { $0.kind != .ask })
    }

    // MARK: Derived

    /// Questions with the result of an answer sent from this phone kept visible.
    var asks: [Ask] { snapshot?.asks ?? [] }

    /// The startup block of a product, or nil when the Mac sent none (an older Teyla, or it could not be computed).
    func startup(for productID: String) -> PhoneStartup? {
        guard let snapshot, startupBlocks.generated == snapshot.generated else { return nil }
        return startupBlocks.byProduct[productID]
    }

    var syncDate: Date? { snapshot.flatMap(PhoneFormat.syncDate(of:)) }

    /// Counts the taps that asked Decisions to open and show its Older fold.
    var olderReveals = 0

    /// A tap on Home's Next line: Decisions opens, and its Older fold too when the named question is in it.
    func openNext(revealingOlder: Bool) {
        if revealingOlder { olderReveals += 1 }
    }

    /// Questions that wait on the owner: all of them without triage, the owner's bucket with it.
    var ownerAsks: [Ask] { Decisions.split(asks).owner }

    /// Questions Teyla closed on its own that were not reopened from this phone. A reopen the Mac confirmed
    /// removes the row at once; a simulated one (sample mode) does not, because nothing happened.
    var autoClosed: (count: Int, items: [AutoClosedItem]) {
        let undone = Set(pending.filter { $0.kind == .reopen && $0.outcome?.ok == true && $0.outcome?.via != SampleData.via }
            .map(\.target))
        return snapshot?.autoClosed?.remaining(undone: undone) ?? (0, [])
    }

    var closeProgress: CloseProgress { CloseTracking.progress(pending) }

    /// Asks the Mac to close these questions, one signed entry each. The question stays open until it does.
    func acceptClose(_ asks: [Ask]) async {
        for ask in asks where action(for: .close, target: ask.id) == nil {
            await send(kind: .close, target: ask.id, aboutText: ask.question,
                       label: ask.title.isEmpty ? Format.product(ask.product) : ask.title, text: "close")
        }
    }

    /// Asks the Mac to log one activity of this kind (`teyla growth log --kind <kind>`). The result comes back in `activityResult`.
    @discardableResult
    func logActivity(kind: String) async -> Bool {
        await send(kind: .activity, target: kind, aboutText: kind, label: ActivityKind.label(kind), text: OutboxEntry.activityText)
    }

    /// The newest "+1" sent from this phone and what the Mac said, or nil when none is kept.
    var activityResult: PendingAction? { pending.last { $0.kind == .activity } }

    /// Asks the Mac to reopen one question (`id` is its id). `label` is for lists only.
    @discardableResult
    func reopen(id: String, label: String) async -> Bool {
        await send(kind: .reopen, target: id, aboutText: id, label: label, text: "reopen")
    }

    /// Undoes what this phone closed.
    func undoAcceptedClose() async {
        for id in closeProgress.closed { await reopen(id: id, label: id) }
    }

    /// Clears the finished closing results from the phone, whatever they say.
    func dismissCloseResults() {
        let closed = Set(pending.filter { $0.kind == .close }.map(\.target))
        setPending(pending.filter { action in
            switch action.kind {
            case .close: return action.isWaiting
            case .reopen: return action.isWaiting || !closed.contains(action.target)
            default: return true
            }
        })
    }

    /// Products a new task can go to: a name the relay accepts as a `target`.
    var dispatchTargets: [Product] {
        (snapshot?.products ?? []).filter { OutboxEntry.isTarget($0.name) }
    }
}
