import Foundation

private final class DataBox: @unchecked Sendable {
    private let lock = NSLock()
    private var stored = Data()
    var data: Data {
        get { lock.lock(); defer { lock.unlock() }; return stored }
        set { lock.lock(); stored = newValue; lock.unlock() }
    }
}

/// The full app's way: the `teyla` command runs as a child process and the files are read from disk.
/// Not part of the store build, which is sandboxed and cannot run a child (it uses `BridgeTransport`).
struct ProcessTransport: CommandTransport {
    private let env: [String: String]
    private let home: String
    /// The file the owner picked with "Choose…", and what a login shell finds. Injected so a test never runs the real ones.
    private let chosen: @Sendable () -> String?
    private let shellPath: @Sendable () -> String?

    init(env: [String: String], home: String,
         chosen: @escaping @Sendable () -> String?, shellPath: @escaping @Sendable () -> String?) {
        self.env = env
        self.home = home
        self.chosen = chosen
        self.shellPath = shellPath
    }

    func binaryPath() async -> String? {
        TeylaBinary.locate(env: env, home: home, chosen: chosen(), shellPath: shellPath)
    }

    func forget() { TeylaBinary.forgetShellAnswer() }

    // MARK: Files

    private var base: String {
        env["TEYLA_HOME"].map { ($0 as NSString).expandingTildeInPath } ?? (home as NSString).appendingPathComponent(".teyla")
    }

    var homeLabel: String { ConfigFile.shown(base, home: home) }

    func readFile(_ relative: String) async throws -> Data? {
        let url = URL(fileURLWithPath: (base as NSString).appendingPathComponent(relative))
        return try await Task.detached {
            do {
                return try Data(contentsOf: url)
            } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError {
                return nil
            }
        }.value
    }

    func listFiles(_ relative: String) async throws -> [String] {
        let folder = URL(fileURLWithPath: (base as NSString).appendingPathComponent(relative))
        return try await Task.detached {
            guard FileManager.default.fileExists(atPath: folder.path) else { return [] }
            return try FileManager.default.contentsOfDirectory(atPath: folder.path)
        }.value
    }

    // MARK: Process

    private func childEnvironment() -> [String: String] {
        var e = env
        // A Finder-launched app has a bare PATH, but `teyla answer` needs `claude` and `codex`.
        let extra = ["\(home)/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
        let existing = (e["PATH"] ?? "").split(separator: ":").map(String.init)
        e["PATH"] = (extra + existing.filter { !extra.contains($0) }).joined(separator: ":")
        return e
    }

    func run(_ args: [String], timeout: TimeInterval, stdin: Data?) async throws -> CommandOutput {
        guard let bin = TeylaBinary.locate(env: env, home: home, chosen: chosen(), shellPath: shellPath) else {
            throw TeylaError.binaryNotFound
        }
        let environment = childEnvironment()
        return try await withCheckedThrowingContinuation { (cont: CheckedContinuation<CommandOutput, Error>) in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: bin)
                process.arguments = args
                process.environment = environment
                let inPipe = stdin == nil ? nil : Pipe()
                process.standardInput = inPipe ?? FileHandle.nullDevice
                let outPipe = Pipe()
                let errPipe = Pipe()
                process.standardOutput = outPipe
                process.standardError = errPipe
                do { try process.run() } catch {
                    cont.resume(throwing: error)
                    return
                }
                if let inPipe, let stdin {
                    // Written off this thread so a long text cannot fill the pipe and stall the read below.
                    // A child that exits early closes the pipe; the write then fails quietly instead of raising SIGPIPE.
                    signal(SIGPIPE, SIG_IGN)
                    DispatchQueue.global().async {
                        try? inPipe.fileHandleForWriting.write(contentsOf: stdin)
                        try? inPipe.fileHandleForWriting.close()
                    }
                }
                let timedOut = DataBox()
                let killer = DispatchWorkItem {
                    timedOut.data = Data([1])
                    process.terminate()
                }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
                // Drain stderr on its own thread so a chatty child cannot fill the pipe and stall.
                let errBox = DataBox()
                let group = DispatchGroup()
                group.enter()
                DispatchQueue.global().async {
                    errBox.data = errPipe.fileHandleForReading.readDataToEndOfFile()
                    group.leave()
                }
                let outData = outPipe.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                group.wait()
                killer.cancel()
                if !timedOut.data.isEmpty {
                    cont.resume(throwing: TeylaError.timedOut)
                } else {
                    cont.resume(returning: CommandOutput(status: process.terminationStatus, stdout: outData, stderr: errBox.data))
                }
            }
        }
    }
}

extension TeylaCLI {
    /// The full app's client: runs the command as a child process.
    init(env: [String: String] = ProcessInfo.processInfo.environment, home: String = NSHomeDirectory(),
         chosen: @escaping @Sendable () -> String? = { TeylaBinary.chosenPath() },
         shellPath: @escaping @Sendable () -> String? = { TeylaBinary.loginShellPath() }) {
        self.init(env: env, home: home,
                  transport: ProcessTransport(env: env, home: home, chosen: chosen, shellPath: shellPath))
    }
}
