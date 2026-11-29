import AppKit
import SwiftUI

/// "Connect to the teyla CLI on this Mac": the store build's first step, and its status in Settings. It talks to the
/// `teyla bridge` agent on 127.0.0.1 (apps/mac/README.md). Both views read `AppModel.bridge`.
struct BridgeCard: View {
    @Environment(AppModel.self) private var model
    @State private var copied = false

    var body: some View {
        let bridge = model.bridge
        VStack(spacing: Space.m) {
            Text("Connect to the teyla CLI on this Mac")
                .font(Typo.cardTitle)
            switch bridge.state {
            case .checking:
                ProgressView().controlSize(.small)
            case .down:
                Text("Teyla runs its commands through a small agent on this Mac. It is not running yet. Run this once in Terminal:")
                    .foregroundStyle(Palette.textSecondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: Space.s) {
                    Text(BridgeTransport.installCommand)
                        .font(Typo.code)
                        .textSelection(.enabled)
                    Button(copied ? "Copied" : "Copy") {
                        StoreSetup.copy(BridgeTransport.installCommand)
                        copied = true
                    }
                    .controlSize(.small)
                }
                Button {
                    Task { await bridge.probe() }
                } label: {
                    Label("Retry", systemImage: "arrow.clockwise")
                        .padding(.horizontal, Space.m)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
            case .needsPairing:
                Text("The agent is running. Connect once; the next dialog asks you to allow this app.")
                    .foregroundStyle(Palette.textSecondary)
                    .multilineTextAlignment(.center)
                connectButton(bridge)
            case .pairing:
                ProgressView().controlSize(.small)
                Text("Click Allow in the dialog.")
                    .font(Typo.cardTitle)
                Text("If no dialog appeared, run teyla bridge pending in Terminal.")
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
            case .connected:
                Label("Connected", systemImage: "checkmark.circle.fill")
                    .foregroundStyle(Palette.saving)
            }
            if let notice = bridge.notice {
                Label(notice, systemImage: "exclamationmark.triangle.fill")
                    .font(Typo.caption)
                    .foregroundStyle(Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .frame(maxWidth: Space.readingWidth)
        .onChange(of: bridge.state) { _, _ in copied = false }
    }

    private func connectButton(_ bridge: BridgeConnection) -> some View {
        Button {
            Task { await bridge.connect() }
        } label: {
            Label("Connect", systemImage: "link")
                .padding(.horizontal, Space.m)
        }
        .buttonStyle(.borderedProminent)
        .controlSize(.large)
    }
}

/// Above the page while the app runs on the relay folder alone: the admin sections wait for the bridge.
struct BridgeBanner: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let bridge = model.bridge
        HStack(spacing: Space.s) {
            Image(systemName: "link.badge.plus")
                .foregroundStyle(Palette.primary)
                .accessibilityHidden(true)
            Text(text(bridge.state))
                .font(Typo.body.weight(.medium))
            Spacer(minLength: Space.s)
            switch bridge.state {
            case .needsPairing:
                Button("Connect") { Task { await bridge.connect() } }.controlSize(.small)
            case .down:
                Button("Copy command") { StoreSetup.copy(BridgeTransport.installCommand) }.controlSize(.small)
                Button("Retry") { Task { await bridge.probe() } }.controlSize(.small)
            default:
                EmptyView()
            }
        }
        .padding(.horizontal, Space.l)
        .padding(.vertical, Space.s)
        .background(Palette.primaryTint)
        .overlay(alignment: .bottom) { Divider() }
        .accessibilityElement(children: .combine)
    }

    private func text(_ state: BridgeConnection.State) -> String {
        switch state {
        case .down: return "Growth, Money, Operations and the rest need the teyla agent: run \(BridgeTransport.installCommand)"
        case .needsPairing: return "Connect to the teyla CLI on this Mac to open every section"
        case .pairing: return "Click Allow in the dialog"
        case .checking, .connected: return ""
        }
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
