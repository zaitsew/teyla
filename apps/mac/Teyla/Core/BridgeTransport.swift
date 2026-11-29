import Foundation

/// Why a call to the `teyla bridge` agent failed. A command that ran and failed is not one of these: it comes back as output.
enum BridgeError: LocalizedError, Equatable {
    /// No token, or the bridge answered 401. The token is cleared and the window asks to connect again.
    case unauthorized
    /// Nothing listens on the bridge port.
    case unreachable
    /// The bridge refused (403, 404, 429 and others); `message` is what it said.
    case refused(status: Int, message: String)
    /// The pairing request was denied, or nobody answered the dialog.
    case pairing(String)
    /// The owner clicked Deny in the dialog (403).
    case pairingDenied
    /// Nobody answered the dialog within the bridge's 120 s (408).
    case pairingTimedOut
    case badAnswer

    var errorDescription: String? {
        switch self {
        case .unauthorized:
            return "Teyla is not connected to the teyla bridge. Connect again."
        case .unreachable:
            return "The teyla bridge is not running. Run \(BridgeTransport.installCommand) in a terminal."
        case .refused(let status, let message):
            return message.isEmpty ? "The teyla bridge refused the request (\(status))." : message
        case .pairing(let why):
            return why
        case .pairingDenied:
            return "The pairing was denied on this Mac."
        case .pairingTimedOut:
            return "Nobody clicked Allow in time. Try again."
        case .badAnswer:
            return "The teyla bridge sent an answer the app could not read."
        }
    }
}

/// The store build's way (protocol v1, apps/mac/README.md): `teyla bridge serve` runs under launchd as the owner and listens on
/// 127.0.0.1 only; the sandboxed app asks it to run each command. Every call after pairing carries the bearer token.
final class BridgeTransport: CommandTransport, Sendable {
    static let installCommand = "teyla bridge install"
    static let defaultPort = 47321
    /// Longest the client waits for a pairing answer: the bridge's dialog times out at 120 s.
    static let pairTimeout: TimeInterval = 130
    /// Added to a command's own timeout, so the bridge's answer ("timed_out") arrives before the client gives up.
    static let slack: TimeInterval = 10

    private let base: URL
    private let session: URLSession
    private let token: @Sendable () -> String?
    private let onUnauthorized: @Sendable () -> Void
    private let onUnreachable: @Sendable () -> Void
    private let newRequestID: @Sendable () -> String

    init(base: URL = URL(string: "http://127.0.0.1:\(BridgeTransport.defaultPort)")!,
         session: URLSession? = nil,
         token: @escaping @Sendable () -> String?,
         onUnauthorized: @escaping @Sendable () -> Void = {},
         onUnreachable: @escaping @Sendable () -> Void = {},
         newRequestID: @escaping @Sendable () -> String = { UUID().uuidString.lowercased() }) {
        self.base = base
        if let session {
            self.session = session
        } else {
            let config = URLSessionConfiguration.ephemeral
            // Loopback only: never through a system proxy, never wait for a network to come back.
            config.connectionProxyDictionary = [:]
            config.waitsForConnectivity = false
            config.timeoutIntervalForResource = 24 * 3600
            self.session = URLSession(configuration: config)
        }
        self.token = token
        self.onUnauthorized = onUnauthorized
        self.onUnreachable = onUnreachable
        self.newRequestID = newRequestID
    }

    var homeLabel: String { "~/.teyla" }
    func binaryPath() async -> String? { "bridge" }
    func forget() {}

    // MARK: Files the bridge may read (the same list the bridge enforces; a path outside it is never sent)

    static func isReadable(_ relative: String) -> Bool {
        if relative.hasPrefix("/") || relative.contains("..") { return false }
        if ["config.toml", "console-cache.json", "growth/ledger.jsonl", "growth/targets.toml", "gtm/goals.toml"].contains(relative) { return true }
        let parts = relative.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0] == "growth", parts[1] == "items", !parts[2].isEmpty else { return false }
        return [".json", ".toml", ".md"].contains { parts[2].hasSuffix($0) }
    }

    // MARK: Calls

    struct Ping: Equatable, Sendable {
        var protocolVersion: Int
        var version: String
    }

    /// `GET /v1/ping`, no token. Nil when nothing answers or the answer is not the teyla bridge.
    func ping() async -> Ping? {
        var request = URLRequest(url: base.appendingPathComponent("v1/ping"))
        request.timeoutInterval = 3
        guard let (data, response) = try? await session.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              object["bridge"] as? String == "teyla" else { return nil }
        return Ping(protocolVersion: object["protocol"] as? Int ?? 0, version: object["version"] as? String ?? "")
    }

    /// `POST /v1/pair`: blocks until the owner clicks Allow or Deny in the dialog the bridge shows. Returns the token.
    func pair(device: String) async throws -> String {
        let body = try JSONSerialization.data(withJSONObject: ["client": "Teyla for Mac", "device": device])
        let (status, data) = try await send("v1/pair", body: body, timeout: Self.pairTimeout, authorized: false, retries: 0)
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        switch status {
        case 200:
            guard let token = object?["token"] as? String, !token.isEmpty else { throw BridgeError.badAnswer }
            return token
        case 403: throw BridgeError.pairingDenied
        case 408: throw BridgeError.pairingTimedOut
        case 429: throw BridgeError.pairing("Another pairing request is waiting. Answer its dialog, or run teyla bridge deny.")
        default: throw BridgeError.refused(status: status, message: Self.message(object))
        }
    }

    func run(_ args: [String], timeout: TimeInterval, stdin: Data?) async throws -> CommandOutput {
        // One id for the call and its retry: the bridge returns the stored result instead of running a second time.
        let id = newRequestID()
        let payload: [String: Any] = [
            "argv": args,
            "stdin_b64": stdin.map { $0.base64EncodedString() } ?? NSNull(),
            "timeout": max(1, min(600, Int(timeout.rounded(.up)))),
            "request_id": id,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let (status, data) = try await send("v1/run", body: body, timeout: timeout + Self.slack, authorized: true, retries: 1)
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        guard status == 200 else { throw BridgeError.refused(status: status, message: Self.message(object)) }
        guard let object, let exit = object["exit"] as? Int,
              let out = Data(base64Encoded: object["stdout_b64"] as? String ?? ""),
              let err = Data(base64Encoded: object["stderr_b64"] as? String ?? "") else { throw BridgeError.badAnswer }
        if object["timed_out"] as? Bool == true { throw TeylaError.timedOut }
        return CommandOutput(status: Int32(truncatingIfNeeded: exit), stdout: out, stderr: err)
    }

    func readFile(_ relative: String) async throws -> Data? {
        guard Self.isReadable(relative) else { throw TeylaError.unavailable("The teyla bridge does not serve \(relative).") }
        let body = try JSONSerialization.data(withJSONObject: ["path": relative])
        let (status, data) = try await send("v1/read", body: body, timeout: 30, authorized: true, retries: 1)
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        if status == 404 { return nil }
        guard status == 200 else { throw BridgeError.refused(status: status, message: Self.message(object)) }
        guard let content = Data(base64Encoded: object?["content_b64"] as? String ?? "") else { throw BridgeError.badAnswer }
        return content
    }

    func listFiles(_ relative: String) async throws -> [String] {
        guard relative == "growth/items" else { throw TeylaError.unavailable("The teyla bridge does not list \(relative).") }
        let body = try JSONSerialization.data(withJSONObject: ["dir": relative])
        let (status, data) = try await send("v1/list", body: body, timeout: 30, authorized: true, retries: 1)
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        if status == 404 { return [] }
        guard status == 200 else { throw BridgeError.refused(status: status, message: Self.message(object)) }
        guard let entries = object?["entries"] as? [[String: Any]] else { throw BridgeError.badAnswer }
        return entries.compactMap { $0["name"] as? String }
    }

    // MARK: Wire

    private static func message(_ object: [String: Any]?) -> String { object?["error"] as? String ?? "" }

    /// One POST. A timeout or a dropped connection is tried once more (`retries`) with the same body, so the same request id.
    private func send(_ path: String, body: Data, timeout: TimeInterval, authorized: Bool, retries: Int) async throws -> (Int, Data) {
        var request = URLRequest(url: base.appendingPathComponent(path))
        request.httpMethod = "POST"
        request.httpBody = body
        request.timeoutInterval = timeout
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if authorized {
            guard let token = token(), !token.isEmpty else { throw BridgeError.unauthorized }
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        var attempts = retries
        while true {
            do {
                let (data, response) = try await session.data(for: request)
                guard let http = response as? HTTPURLResponse else { throw BridgeError.badAnswer }
                if http.statusCode == 401 {
                    onUnauthorized()
                    throw BridgeError.unauthorized
                }
                return (http.statusCode, data)
            } catch let error as URLError {
                switch error.code {
                case .timedOut, .networkConnectionLost:
                    if attempts > 0 { attempts -= 1; continue }
                    // A read timeout is the command running long. A dropped connection that stays dropped is the agent gone.
                    if error.code == .timedOut { throw TeylaError.timedOut }
                    onUnreachable()
                    throw BridgeError.unreachable
                case .cannotConnectToHost, .cannotFindHost, .notConnectedToInternet, .secureConnectionFailed:
                    onUnreachable()
                    throw BridgeError.unreachable
                case .cancelled:
                    throw CancellationError()
                default:
                    throw error
                }
            }
        }
    }
}
