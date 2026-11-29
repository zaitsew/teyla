import XCTest

// The store build's client of `teyla bridge` (protocol v1): the transport against a stub URLProtocol,
// the connection's states, and the router that picks the bridge over the relay folder.

/// Answers every request from `handler`, and records what was asked.
final class StubBridge: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest, Data?) throws -> (Int, [String: Any]))?
    nonisolated(unsafe) static var seen: [(URLRequest, Data?)] = []
    private static let lock = NSLock()

    static func reset(_ handler: @escaping (URLRequest, Data?) throws -> (Int, [String: Any])) {
        lock.lock(); defer { lock.unlock() }
        self.handler = handler
        seen = []
    }

    static var requests: [(URLRequest, Data?)] { lock.lock(); defer { lock.unlock() }; return seen }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        Self.lock.lock()
        Self.seen.append((request, body))
        let handler = Self.handler
        Self.lock.unlock()
        do {
            let (status, object) = try handler?(request, body) ?? (500, [:])
            let data = try JSONSerialization.data(withJSONObject: object)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                                           headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubBridge.self]
        return URLSession(configuration: config)
    }
}

private final class MemoryToken: KeyStore, @unchecked Sendable {
    private let lock = NSLock()
    private var stored: Data?
    init(_ token: String? = nil) { stored = token.map { Data($0.utf8) } }
    func load() -> Data? { lock.lock(); defer { lock.unlock() }; return stored }
    func save(_ key: Data) throws { lock.lock(); stored = key; lock.unlock() }
    func delete() { lock.lock(); stored = nil; lock.unlock() }
    func isKnownEmpty() -> Bool { load() == nil }
}

private func b64(_ text: String) -> String { Data(text.utf8).base64EncodedString() }

private func json(_ data: Data?) -> [String: Any] {
    guard let data, let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [:] }
    return object
}

final class BridgeTransportTests: XCTestCase {
    private func transport(token: String? = "tok", ids: [String] = ["id-1", "id-2"],
                           onUnauthorized: @escaping @Sendable () -> Void = {}) -> BridgeTransport {
        let queue = IDs(ids)
        return BridgeTransport(session: StubBridge.session(), token: { token }, onUnauthorized: onUnauthorized,
                               newRequestID: { queue.next() })
    }

    private final class IDs: @unchecked Sendable {
        private let lock = NSLock()
        private var items: [String]
        init(_ items: [String]) { self.items = items }
        func next() -> String { lock.lock(); defer { lock.unlock() }; return items.isEmpty ? "extra" : items.removeFirst() }
    }

    func testRunSendsTheBearerTokenAndBase64Stdin() async throws {
        StubBridge.reset { _, _ in (200, ["exit": 0, "stdout_b64": b64("out"), "stderr_b64": b64("warn"), "timed_out": false]) }
        let out = try await transport().run(["note", "-"], timeout: 30, stdin: Data("héllo".utf8))
        XCTAssertEqual(out.status, 0)
        XCTAssertEqual(String(decoding: out.stdout, as: UTF8.self), "out")
        XCTAssertEqual(out.stderrText, "warn")
        let (request, body) = try XCTUnwrap(StubBridge.requests.first)
        XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:47321/v1/run")
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertNil(request.value(forHTTPHeaderField: "Origin"))
        let sent = json(body)
        XCTAssertEqual(sent["argv"] as? [String], ["note", "-"])
        XCTAssertEqual(sent["stdin_b64"] as? String, Data("héllo".utf8).base64EncodedString())
        XCTAssertEqual(sent["timeout"] as? Int, 30)
        XCTAssertEqual(sent["request_id"] as? String, "id-1")
    }

    func testNoStdinIsNull() async throws {
        StubBridge.reset { _, _ in (200, ["exit": 3, "stdout_b64": "", "stderr_b64": b64("teyla: no"), "timed_out": false]) }
        let out = try await transport().run(["state", "--json"], timeout: 60, stdin: nil)
        XCTAssertEqual(out.status, 3, "a failing command is output, not an error")
        XCTAssertTrue(json(StubBridge.requests.first?.1)["stdin_b64"] is NSNull)
    }

    func testClientTimeoutIsTheCommandTimeoutPlusTen() async throws {
        StubBridge.reset { _, _ in (200, ["exit": 0, "stdout_b64": "", "stderr_b64": "", "timed_out": false]) }
        _ = try await transport().run(["version"], timeout: 45, stdin: nil)
        XCTAssertEqual(try XCTUnwrap(StubBridge.requests.first).0.timeoutInterval, 55, accuracy: 0.01)
    }

    func testTimedOutAnswerIsTheTimeoutError() async {
        StubBridge.reset { _, _ in (200, ["exit": -9, "stdout_b64": "", "stderr_b64": "", "timed_out": true]) }
        do {
            _ = try await transport().run(["console", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected a timeout")
        } catch {
            XCTAssertEqual(error as? TeylaError, .timedOut)
        }
    }

    func test401ClearsTheTokenThroughTheCallback() async {
        let fired = IDs([])
        StubBridge.reset { _, _ in (401, ["error": "unauthorized"]) }
        let t = BridgeTransport(session: StubBridge.session(), token: { "stale" }, onUnauthorized: { _ = fired.next() })
        defer { XCTAssertEqual(fired.next(), "extra") }
        do {
            _ = try await t.run(["state", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected 401")
        } catch {
            XCTAssertEqual(error as? BridgeError, .unauthorized)
        }
        XCTAssertEqual(StubBridge.requests.count, 1, "a 401 is not retried")
    }

    func testNoTokenNeverSendsARequest() async {
        StubBridge.reset { _, _ in (200, [:]) }
        do {
            _ = try await transport(token: nil).run(["state", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected unauthorized")
        } catch {
            XCTAssertEqual(error as? BridgeError, .unauthorized)
        }
        XCTAssertTrue(StubBridge.requests.isEmpty)
    }

    func testRetryAfterADroppedConnectionReusesTheRequestID() async throws {
        StubBridge.reset { _, _ in
            if StubBridge.requests.count == 1 { throw URLError(.networkConnectionLost) }
            return (200, ["exit": 0, "stdout_b64": b64("ok"), "stderr_b64": "", "timed_out": false])
        }
        let out = try await transport().run(["answer", "q1", "--json", "--", "yes"], timeout: 30, stdin: nil)
        XCTAssertEqual(String(decoding: out.stdout, as: UTF8.self), "ok")
        let seen = StubBridge.requests
        XCTAssertEqual(seen.count, 2)
        XCTAssertEqual(json(seen[0].1)["request_id"] as? String, "id-1")
        XCTAssertEqual(json(seen[1].1)["request_id"] as? String, "id-1", "the retry carries the same id, so the bridge runs it once")
    }

    func testTwoTimeoutsEndAsTheTimeoutError() async {
        StubBridge.reset { _, _ in throw URLError(.timedOut) }
        do {
            _ = try await transport().run(["state", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected a timeout")
        } catch {
            XCTAssertEqual(error as? TeylaError, .timedOut)
        }
        XCTAssertEqual(StubBridge.requests.count, 2, "one try and one retry")
    }

    func testRefusedConnectionIsUnreachable() async {
        StubBridge.reset { _, _ in throw URLError(.cannotConnectToHost) }
        do {
            _ = try await transport().run(["state", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected unreachable")
        } catch {
            XCTAssertEqual(error as? BridgeError, .unreachable)
        }
    }

    func testNotAllowedIsRefusedWithTheBridgesWords() async {
        StubBridge.reset { _, _ in (403, ["error": "not allowed", "argv0": "rm"]) }
        do {
            _ = try await transport().run(["rm"], timeout: 5, stdin: nil)
            XCTFail("expected a refusal")
        } catch {
            XCTAssertEqual(error as? BridgeError, .refused(status: 403, message: "not allowed"))
        }
    }

    func testReadReturnsTheFileAndMissingIsNil() async throws {
        StubBridge.reset { _, body in
            json(body)["path"] as? String == "growth/ledger.jsonl"
                ? (200, ["path": "growth/ledger.jsonl", "content_b64": b64("{}\n"), "mtime": 1])
                : (404, ["error": "not found"])
        }
        let t = transport()
        let data = try await t.readFile("growth/ledger.jsonl")
        XCTAssertEqual(data.map { String(decoding: $0, as: UTF8.self) }, "{}\n")
        let missing = try await t.readFile("config.toml")
        XCTAssertNil(missing)
    }

    func testAPathOutsideTheReadListIsNeverSent() async {
        StubBridge.reset { _, _ in (200, [:]) }
        for path in ["console-cache.json.bak", "../secrets", "/etc/passwd", "growth/items/a/b.json", "growth/items/x.sh"] {
            do {
                _ = try await transport().readFile(path)
                XCTFail("\(path) must not be read")
            } catch {
                XCTAssertTrue(error is TeylaError, path)
            }
        }
        XCTAssertTrue(StubBridge.requests.isEmpty)
        XCTAssertTrue(BridgeTransport.isReadable("growth/items/abc123.json"))
        XCTAssertTrue(BridgeTransport.isReadable("gtm/goals.toml"))
        XCTAssertTrue(BridgeTransport.isReadable("console-cache.json"), "the console paints from the cache first")
    }

    func testListReturnsNames() async throws {
        StubBridge.reset { _, _ in (200, ["entries": [["name": "a.json", "mtime": 1, "size": 2], ["name": "b.md", "mtime": 1, "size": 2]]]) }
        let names = try await transport().listFiles("growth/items")
        XCTAssertEqual(names, ["a.json", "b.md"])
        XCTAssertEqual(json(StubBridge.requests.first?.1)["dir"] as? String, "growth/items")
    }

    func testPingNeedsTheTeylaBridge() async {
        StubBridge.reset { _, _ in (200, ["bridge": "teyla", "protocol": 1, "version": "0.62.0"]) }
        let ping = await transport(token: nil).ping()
        XCTAssertEqual(ping, BridgeTransport.Ping(protocolVersion: 1, version: "0.62.0"))
        XCTAssertNil(StubBridge.requests.first?.0.value(forHTTPHeaderField: "Authorization"), "ping carries no token")
        StubBridge.reset { _, _ in (200, ["hello": "world"]) }
        let other = await transport(token: nil).ping()
        XCTAssertNil(other, "something else on the port is not the bridge")
    }

    func testPairReturnsTheTokenAndMapsTheRefusals() async throws {
        StubBridge.reset { _, body in
            XCTAssertEqual(json(body)["client"] as? String, "Teyla for Mac")
            return (200, ["token": "abc", "client_id": "c1"])
        }
        let token = try await transport(token: nil).pair(device: "My Mac")
        XCTAssertEqual(token, "abc")
        XCTAssertNil(StubBridge.requests.first?.0.value(forHTTPHeaderField: "Authorization"))
        for (status, word) in [(403, "denied"), (408, "in time"), (429, "Another")] {
            StubBridge.reset { _, _ in (status, ["error": "x"]) }
            do {
                _ = try await transport(token: nil).pair(device: "My Mac")
                XCTFail("expected \(status)")
            } catch {
                XCTAssertTrue(error.localizedDescription.contains(word), "\(status): \(error.localizedDescription)")
            }
        }
    }

    func testTheCLIRunsOverTheTransport() async throws {
        StubBridge.reset { _, body in
            let argv = json(body)["argv"] as? [String] ?? []
            XCTAssertEqual(argv, ["asks", "snooze", "q7", "3"])
            return (200, ["exit": 0, "stdout_b64": "", "stderr_b64": "", "timed_out": false])
        }
        let cli = TeylaCLI(env: [:], home: "/nonexistent", transport: transport())
        try await cli.snooze(id: "q7", days: 3)
        let path = await cli.binaryPath()
        XCTAssertEqual(path, "bridge")
    }

    func testAnAnswerThatLeavesTheQuestionOpenKeepsItsClosedFlagThroughTheBridge() async throws {
        let verdict = #"{"ok": true, "via": "opened", "detail": "pasted", "id": "q1", "closed": false}"#
        StubBridge.reset { _, _ in (200, ["exit": 0, "stdout_b64": b64(verdict), "stderr_b64": "", "timed_out": false]) }
        let cli = TeylaCLI(env: [:], home: "/nonexistent", transport: transport())
        let result = try await cli.answer(id: "q1", text: "yes")
        XCTAssertTrue(result.ok)
        XCTAssertFalse(result.closed, "the card stays: the stdout verdict crosses the bridge unchanged")
        // A CLI that predates `closed` reads as closed when ok.
        let old = #"{"ok": true, "via": "claude-bg", "detail": "", "id": "q1"}"#
        StubBridge.reset { _, _ in (200, ["exit": 0, "stdout_b64": b64(old), "stderr_b64": "", "timed_out": false]) }
        let before = try await cli.answer(id: "q1", text: "yes")
        XCTAssertTrue(before.closed)
    }

    func testLedgerAndDraftsAreReadThroughTheBridge() async throws {
        let ledger = "{\"product\":\"widget\",\"ev\":\"published\"}\n"
        StubBridge.reset { request, body in
            switch request.url?.path {
            case "/v1/read": return json(body)["path"] as? String == "growth/ledger.jsonl"
                ? (200, ["content_b64": b64(ledger)]) : (404, [:])
            case "/v1/list": return (200, ["entries": []])
            default: return (500, [:])
            }
        }
        let cli = TeylaCLI(env: [:], home: "/nonexistent", transport: transport())
        let read = try await cli.saleAttempts()
        XCTAssertEqual(read.skipped, 0)
        XCTAssertTrue(read.byProduct.keys.contains("widget"))
        let drafts = try await cli.growthDrafts()
        XCTAssertEqual(drafts.drafts.count, 0)
        let cache = await cli.consoleCached()
        XCTAssertNil(cache, "the console cache is not on the bridge's read list")
        let config = try await cli.teylaConfig()
        XCTAssertFalse(config.exists, "a missing config is the defaults")
    }
}

@MainActor
final class BridgeConnectionTests: XCTestCase {
    private func connection(token: String?) -> (BridgeConnection, MemoryToken) {
        let keys = MemoryToken(token)
        return (BridgeConnection(keys: keys, session: StubBridge.session(), deviceName: "Test Mac"), keys)
    }

    private let pingOK: (URLRequest, Data?) throws -> (Int, [String: Any]) = { _, _ in
        (200, ["bridge": "teyla", "protocol": 1, "version": "0.62.0"])
    }

    func testPingFailsMeansDown() async {
        StubBridge.reset { _, _ in throw URLError(.cannotConnectToHost) }
        let (bridge, _) = connection(token: "tok")
        await bridge.probe()
        XCTAssertEqual(bridge.state, .down)
    }

    func testPingAndNoTokenNeedsPairing() async {
        StubBridge.reset(pingOK)
        let (bridge, _) = connection(token: nil)
        await bridge.probe()
        XCTAssertEqual(bridge.state, .needsPairing)
    }

    func testPingAndTokenIsConnectedAndTellsTheWindow() async {
        StubBridge.reset(pingOK)
        let (bridge, _) = connection(token: "tok")
        var told: [Bool] = []
        bridge.changed = { told.append($0) }
        await bridge.probe()
        XCTAssertEqual(bridge.state, .connected)
        XCTAssertEqual(bridge.version, "0.62.0")
        await bridge.probe()
        XCTAssertEqual(told, [true], "only a change is reported")
    }

    func testConnectStoresTheTokenInTheKeychainStore() async {
        StubBridge.reset { request, _ in
            request.url?.path == "/v1/pair" ? (200, ["token": "fresh", "client_id": "c"]) : (200, [:])
        }
        let (bridge, keys) = connection(token: nil)
        await bridge.connect()
        XCTAssertEqual(bridge.state, .connected)
        XCTAssertEqual(keys.load().map { String(decoding: $0, as: UTF8.self) }, "fresh")
    }

    func testDeniedPairingStaysOnConnectWithTheReason() async {
        StubBridge.reset { _, _ in (403, ["error": "denied"]) }
        let (bridge, keys) = connection(token: nil)
        await bridge.connect()
        XCTAssertEqual(bridge.state, .needsPairing)
        XCTAssertNotNil(bridge.notice)
        XCTAssertNil(keys.load())
    }

    func testA401ClearsTheTokenAndAsksToConnectAgain() async throws {
        StubBridge.reset { request, _ in
            request.url?.path == "/v1/ping" ? (200, ["bridge": "teyla", "protocol": 1, "version": "1"]) : (401, ["error": "unauthorized"])
        }
        let (bridge, keys) = connection(token: "revoked")
        var told: [Bool] = []
        bridge.changed = { told.append($0) }
        await bridge.probe()
        XCTAssertTrue(bridge.isConnected)
        _ = try? await bridge.transport.run(["state", "--json"], timeout: 5, stdin: nil)
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(bridge.state, .needsPairing)
        XCTAssertNil(keys.load(), "the token is gone from the keychain")
        XCTAssertFalse(bridge.hasToken)
        XCTAssertEqual(told, [true, false])
    }
}

@MainActor
final class BridgeFailureTests: XCTestCase {
    private func connected(token: String = "tok") async -> (BridgeConnection, [Bool]) {
        StubBridge.reset { _, _ in (200, ["bridge": "teyla", "protocol": 1, "version": "1"]) }
        let bridge = BridgeConnection(keys: MemoryToken(token), session: StubBridge.session(), deviceName: "Test Mac")
        await bridge.probe()
        return (bridge, [])
    }

    func testAStoppedAgentTakesTheAppOutOfConnectedAndKeepsTheToken() async throws {
        let (bridge, _) = await connected()
        var told: [Bool] = []
        bridge.changed = { told.append($0) }
        XCTAssertTrue(bridge.isConnected)
        StubBridge.reset { _, _ in throw URLError(.cannotConnectToHost) }
        do {
            _ = try await bridge.transport.run(["state", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected unreachable")
        } catch {
            XCTAssertEqual(error as? BridgeError, .unreachable)
        }
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertEqual(bridge.state, .down, "the install card shows, not a Connected window with failing commands")
        XCTAssertTrue(bridge.hasToken, "only a 401 clears the token")
        XCTAssertEqual(told, [false])
    }

    func testItReconnectsByItselfWhenThePingAnswersAgain() async throws {
        let (bridge, _) = await connected()
        var told: [Bool] = []
        bridge.changed = { told.append($0) }
        StubBridge.reset { _, _ in throw URLError(.cannotConnectToHost) }
        await bridge.transportFailed()
        XCTAssertEqual(bridge.state, .down)
        StubBridge.reset { _, _ in (200, ["bridge": "teyla", "protocol": 1, "version": "2"]) }
        await bridge.probe()
        XCTAssertEqual(bridge.state, .connected)
        XCTAssertEqual(told, [false, true])
    }

    func testACommandTimeoutIsNotAConnectionFailure() async throws {
        let (bridge, _) = await connected()
        StubBridge.reset { _, _ in throw URLError(.timedOut) }
        do {
            _ = try await bridge.transport.run(["console", "--json"], timeout: 5, stdin: nil)
            XCTFail("expected a timeout")
        } catch {
            XCTAssertEqual(error as? TeylaError, .timedOut)
        }
        try await Task.sleep(for: .milliseconds(200))
        XCTAssertEqual(bridge.state, .connected)
    }

    func testAFailedCallWithAnAnsweringPingStaysConnected() async {
        let (bridge, _) = await connected()
        // The call failed but the agent answers the ping: a blip, not a stopped agent.
        StubBridge.reset { _, _ in (200, ["bridge": "teyla", "protocol": 1, "version": "1"]) }
        await bridge.transportFailed()
        XCTAssertEqual(bridge.state, .connected)
    }
}

final class StoreRouterTests: XCTestCase {
    func testTheRouterUsesTheRelayUntilTheBridgeIsSelected() async throws {
        StubBridge.reset { _, _ in (200, ["exit": 0, "stdout_b64": "", "stderr_b64": "", "timed_out": false]) }
        let relay = StoreBackend(sampleData: { nil }, deviceName: { "d" })
        let bridged = TeylaCLI(env: [:], home: "/nonexistent",
                               transport: BridgeTransport(session: StubBridge.session(), token: { "t" }))
        let router = StoreRouter(relay: relay, bridged: bridged)
        XCTAssertFalse(router.isBridged)
        do {
            try await router.snooze(id: "q1", days: 1)
            XCTFail("the relay cannot snooze")
        } catch {
            XCTAssertTrue(error is TeylaError)
        }
        XCTAssertTrue(StubBridge.requests.isEmpty, "nothing reached the bridge")
        router.select(bridge: true)
        try await router.snooze(id: "q1", days: 1)
        XCTAssertEqual(StubBridge.requests.count, 1)
        let path = await router.binaryPath()
        XCTAssertEqual(path, "bridge")
        router.select(bridge: false)
        let relayPath = await router.binaryPath()
        XCTAssertNil(relayPath)
    }

    func testCapabilitiesForTheStoreBuildStayRelayOnly() {
        // The window offers everything only while the bridge is connected (AppModel.capabilities); the fallback is this set.
        XCTAssertFalse(Capabilities.store.console)
        XCTAssertTrue(Capabilities.full.console)
    }
}

/// The Connect page's state machine: not installed, idle, waiting, then connected, denied, timed out or failed.
@MainActor
final class BridgeConnectStageTests: XCTestCase {
    private func connection() -> BridgeConnection {
        BridgeConnection(keys: MemoryToken(nil), session: StubBridge.session(), deviceName: "Test Mac")
    }

    private func pingOrPair(_ pair: @escaping (URLRequest, Data?) throws -> (Int, [String: Any])) -> (URLRequest, Data?) throws -> (Int, [String: Any]) {
        { request, body in
            request.url?.path == "/v1/ping" ? (200, ["bridge": "teyla", "protocol": 1, "version": "1"]) : try pair(request, body)
        }
    }

    func testNotInstalledThenIdleAfterTheBridgeAppears() async {
        StubBridge.reset { _, _ in throw URLError(.cannotConnectToHost) }
        let bridge = connection()
        XCTAssertEqual(bridge.stage, .checking)
        await bridge.probe()
        XCTAssertEqual(bridge.stage, .notInstalled)
        StubBridge.reset(pingOrPair { _, _ in (500, [:]) })
        await bridge.probe()
        XCTAssertEqual(bridge.stage, .idle)
    }

    func testWaitingThenCancelGoesBackToIdle() async throws {
        StubBridge.reset(pingOrPair { _, _ in Thread.sleep(forTimeInterval: 1.0); return (408, [:]) })
        let bridge = connection()
        await bridge.probe()
        let pending = Task { await bridge.connect() }
        try await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(bridge.stage, .waiting)
        XCTAssertNotNil(bridge.pairingStarted)
        bridge.cancelPairing()
        await pending.value
        XCTAssertEqual(bridge.stage, .idle)
        XCTAssertNil(bridge.pairingStarted)
    }

    func testConnectedAfterAllow() async {
        StubBridge.reset(pingOrPair { _, _ in (200, ["token": "t", "client_id": "c"]) })
        let bridge = connection()
        await bridge.probe()
        await bridge.connect()
        XCTAssertEqual(bridge.stage, .connected)
    }

    func testDenied() async {
        StubBridge.reset(pingOrPair { _, _ in (403, ["error": "denied"]) })
        let bridge = connection()
        await bridge.probe()
        await bridge.connect()
        XCTAssertEqual(bridge.stage, .denied)
    }

    func testTimedOutThenTryAgainClearsTheOutcome() async throws {
        StubBridge.reset(pingOrPair { _, _ in (408, ["error": "timeout"]) })
        let bridge = connection()
        await bridge.probe()
        await bridge.connect()
        XCTAssertEqual(bridge.stage, .timedOut)
        StubBridge.reset(pingOrPair { _, _ in Thread.sleep(forTimeInterval: 1.0); return (403, [:]) })
        let again = Task { await bridge.connect() }
        try await Task.sleep(for: .milliseconds(150))
        XCTAssertEqual(bridge.stage, .waiting)
        bridge.cancelPairing()
        await again.value
    }

    func testShellFallbackNamesThePendingAndApproveCommands() {
        XCTAssertEqual(BridgeConnection.shellPending, "teyla bridge pending")
        XCTAssertEqual(BridgeConnection.shellApprove, "teyla bridge approve <code>")
    }

    func testAnotherErrorShowsItsText() async {
        StubBridge.reset(pingOrPair { _, _ in (429, ["error": "x"]) })
        let bridge = connection()
        await bridge.probe()
        await bridge.connect()
        guard case .failed(let text) = bridge.stage else { return XCTFail("\(bridge.stage)") }
        XCTAssertTrue(text.contains("Another pairing request"))
    }

    func testCountdownRunsFrom120AndStopsAtZero() {
        let start = Date()
        XCTAssertEqual(BridgeConnection.secondsLeft(since: start, now: start), 120)
        XCTAssertEqual(BridgeConnection.secondsLeft(since: start, now: start.addingTimeInterval(37.4)), 83)
        XCTAssertEqual(BridgeConnection.secondsLeft(since: start, now: start.addingTimeInterval(500)), 0)
    }

    func testTheLockedSectionsAreTodayAndTheFourAdminSections() {
        XCTAssertEqual(AppRoute.lockedWithoutBridge, [.today, .growth, .money, .operations, .playbook])
        for route in [AppRoute.home, .decisions, .portfolio, .settings, .connect] { XCTAssertFalse(route.needsBridge) }
        XCTAssertTrue(AppRoute.money.needsBridge)
    }

    func testTheBannerShowsOnlyOnTheRelayPages() {
        XCTAssertTrue(AppRoute.home.showsBridgeBanner)
        XCTAssertTrue(AppRoute.decisions.showsBridgeBanner)
        XCTAssertTrue(AppRoute.portfolio.showsBridgeBanner)
        XCTAssertFalse(AppRoute.connect.showsBridgeBanner)
        XCTAssertFalse(AppRoute.growth.showsBridgeBanner)
    }

    func testTheFullBuildIsUnchanged() {
        // The full target has every section and no lock: its first page is still Today.
        XCTAssertEqual(AppRoute.initial(capabilities: .full), .today)
        XCTAssertTrue(Capabilities.full.console)
        XCTAssertEqual(AppRoute.initial(capabilities: .store), .home)
    }
}
