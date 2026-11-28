import Foundation

/// What one `teyla` call returned.
struct CommandOutput: Sendable {
    var status: Int32
    var stdout: Data
    var stderr: Data
    var stderrText: String { String(decoding: stderr, as: UTF8.self) }
}

/// How `TeylaCLI` reaches the `teyla` command and the few files the command writes. The full app spawns the command
/// (`ProcessTransport`); the sandboxed store build asks the `teyla bridge` agent on this Mac to run it (`BridgeTransport`).
/// Paths are relative to Teyla's home (`~/.teyla`, or `TEYLA_HOME`).
protocol CommandTransport: Sendable {
    /// Runs `teyla <args>`. `stdin` is sent as is. Throws `TeylaError.timedOut` when the command ran past `timeout`.
    func run(_ args: [String], timeout: TimeInterval, stdin: Data?) async throws -> CommandOutput
    /// A file under Teyla's home; nil when it does not exist.
    func readFile(_ relative: String) async throws -> Data?
    /// The file names directly inside a folder under Teyla's home; none when the folder does not exist.
    func listFiles(_ relative: String) async throws -> [String]
    /// Where `teyla` is, or nil. The bridge answers "bridge".
    func binaryPath() async -> String?
    /// "Check again": forget what was found.
    func forget()
    /// How the settings page names Teyla's home, e.g. `~/.teyla`.
    var homeLabel: String { get }
}
