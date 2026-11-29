import AppKit
import SwiftUI

/// The steps to connect this app to the `teyla bridge` agent on this Mac. Shared by the Connect page, the first-run screen and
/// Settings. Reads `AppModel.bridge`, or `override` for a preview of a state this Mac is not in.
struct BridgeCard: View {
    @Environment(AppModel.self) private var model
    @State private var copied = false
    var override: BridgeConnection?

    private static let fallback = BridgeConnection.shellPending
    private static let approve = BridgeConnection.shellApprove

    var body: some View {
        let bridge = override ?? model.bridge
        VStack(spacing: Space.m) {
            switch bridge.stage {
            case .checking:
                ProgressView().controlSize(.small)
            case .notInstalled:
                Text("1. Install the bridge")
                    .font(Typo.cardTitle)
                Text("Run this once in Terminal. The bridge starts by itself after that.")
                    .foregroundStyle(Palette.textSecondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                commandRow(BridgeTransport.installCommand)
                Button {
                    Task { await bridge.probe() }
                } label: {
                    Label("Check again", systemImage: "arrow.clockwise")
                        .padding(.horizontal, Space.m)
                }
                .controlSize(.large)
                Text("2. Connect")
                    .font(Typo.cardTitle)
                    .foregroundStyle(Palette.textSecondary)
                connectButton(bridge, title: "Connect").disabled(true)
            case .idle:
                connectButton(bridge, title: "Connect")
                if let notice = bridge.notice { warning(notice) }
            case .waiting:
                waiting(bridge)
            case .denied:
                warning("You clicked Deny.")
                connectButton(bridge, title: "Try again")
            case .timedOut:
                warning("No answer within 2 minutes. The dialog may be behind other windows.")
                connectButton(bridge, title: "Try again")
            case .failed(let text):
                warning(text)
                connectButton(bridge, title: "Try again")
            case .connected:
                Label("Connected", systemImage: "checkmark.circle.fill")
                    .foregroundStyle(Palette.saving)
            }
        }
        .frame(maxWidth: Space.readingWidth)
        .onChange(of: bridge.state) { _, _ in copied = false }
    }

    private func waiting(_ bridge: BridgeConnection) -> some View {
        VStack(spacing: Space.m) {
            ProgressView().controlSize(.small)
            Text("A macOS dialog asks you to Allow Teyla for Mac. Click Allow.")
                .font(Typo.cardTitle)
                .multilineTextAlignment(.center)
            if let start = bridge.pairingStarted {
                TimelineView(.periodic(from: .now, by: 1)) { context in
                    Text("\(BridgeConnection.secondsLeft(since: start, now: context.date)) s left")
                        .font(Typo.caption)
                        .monospacedDigit()
                        .foregroundStyle(Palette.textSecondary)
                }
            }
            Button("Cancel") { bridge.cancelPairing() }
                .controlSize(.large)
            Text("No dialog? In Terminal run `\(Self.fallback)`, then `\(Self.approve)`.")
                .font(Typo.caption)
                .foregroundStyle(Palette.textSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            commandRow(Self.fallback)
        }
    }

    private func commandRow(_ command: String) -> some View {
        HStack(spacing: Space.s) {
            Text(command)
                .font(Typo.code)
                .textSelection(.enabled)
            Button(copied ? "Copied" : "Copy") {
                StoreSetup.copy(command)
                copied = true
            }
            .controlSize(.small)
        }
    }

    private func warning(_ text: String) -> some View {
        Label(text, systemImage: "exclamationmark.triangle.fill")
            .font(Typo.body)
            .foregroundStyle(Palette.danger)
            .multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }

    private func connectButton(_ bridge: BridgeConnection, title: String) -> some View {
        Button {
            Task { await bridge.connect() }
        } label: {
            Label(title, systemImage: "link")
                .padding(.horizontal, Space.m)
        }
        .buttonStyle(.borderedProminent)
        .controlSize(.large)
    }
}

/// The detail page of a section that needs the bridge, while this app is not paired with it: one step, in full.
struct BridgeConnectPage: View {
    @Environment(AppModel.self) private var model
    var override: BridgeConnection?

    var body: some View {
        let store = model.store
        ScrollView {
            VStack(spacing: Space.xl) {
                Image(systemName: "link.circle")
                    .font(Typo.pageTitle)
                    .foregroundStyle(Palette.primary)
                    .accessibilityHidden(true)
                VStack(spacing: Space.s) {
                    Text("Connect Teyla to this Mac")
                        .font(Typo.pageTitle)
                    Text("The App Store build is sandboxed. It runs teyla commands through the teyla bridge on this Mac.")
                        .foregroundStyle(Palette.textSecondary)
                        .multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: Space.readingWidth)
                BridgeCard(override: override)
                if !store.isSample {
                    Button {
                        store.useSample()
                    } label: {
                        Label("See a sample", systemImage: "play.rectangle")
                            .padding(.horizontal, Space.m)
                    }
                    .controlSize(.large)
                }
            }
            .padding(Space.xxl)
            .frame(maxWidth: .infinity)
        }
        .background(Palette.background)
    }
}

/// Above Home, Decisions and Products while the app runs on the relay folder alone: a short link to the Connect page.
struct BridgeBanner: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Button {
            model.go(.connect)
        } label: {
            HStack(spacing: Space.s) {
                Image(systemName: "link.badge.plus")
                    .foregroundStyle(Palette.primary)
                    .accessibilityHidden(true)
                Text("Connect to open every section →")
                    .font(Typo.body.weight(.medium))
                Spacer(minLength: Space.s)
            }
            .padding(.horizontal, Space.l)
            .padding(.vertical, Space.s)
            .background(Palette.primaryTint)
            .overlay(alignment: .bottom) { Divider() }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// Settings: the bridge's state, and the way to connect or forget it.
struct BridgeSettingsSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let bridge = model.bridge
        Section("teyla CLI on this Mac") {
            switch bridge.state {
            case .connected:
                LabeledContent("Bridge") {
                    Text(bridge.version.map { "Connected, teyla \($0)" } ?? "Connected").foregroundStyle(Palette.textSecondary)
                }
                Text("Every section runs the teyla command on this Mac through the teyla bridge agent. Revoke this app with teyla bridge revoke.")
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            default:
                BridgeCard()
            }
        }
    }
}
