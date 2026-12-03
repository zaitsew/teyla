import SwiftUI

/// The window: the not-found screen, the welcome, or the sidebar and the page it points at.
struct MainView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        content
        .background(Palette.background)
        .tint(Palette.primary)
        .navigationTitle("Teyla")
        .sheet(isPresented: Bindable(model.newTask).presented) {
            NewTaskSheet()
                .environment(model)
        }
        .sheet(isPresented: Bindable(model.commandBar).presented) {
            CommandBarView()
                .environment(model)
        }
        .sheet(isPresented: Bindable(model.startup).presented, onDismiss: { model.startup.close() }) {
            YCSheetView()
                .environment(model)
        }
        .sheet(isPresented: Bindable(model.relay).presented) {
            ConnectPhoneSheet()
                .environment(model)
        }
        #if STORE
        .alert("Replace the pairing with this Mac?", isPresented: Binding(
            get: { model.store.hasPendingPairing },
            set: { _ in })) {   // only the two buttons decide
            Button("Keep the current pairing", role: .cancel) { model.store.declinePendingPairing() }
            Button("Replace", role: .destructive) { model.store.confirmPendingPairing() }
        } message: {
            Text("A pairing link for a different Mac arrived. Replace only if you just ran teyla relay connect yourself. "
                 + "Otherwise keep the current pairing.")
        }
        #endif
        .onAppear {
            model.openMainWindow = { openWindow(id: "main") }
            Preview.runOnce(model: model, openSettings: { openSettings() })
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            #if STORE
            model.probeBridgeIfNeeded()
            #endif
            model.refresh()
        }
    }

    @ViewBuilder private var content: some View {
        #if STORE
        // Until a Mac is paired (or the sample chosen) there is nothing to read: the setup screen comes first.
        if model.store.mode == .setup && !model.bridge.isConnected {
            StoreSetupView()
        } else {
            window
        }
        #else
        if model.teylaMissing { NotFoundView() } else { window }
        #endif
    }

    @ViewBuilder private var window: some View {
        if model.showsWelcomeOnly {
            WelcomeView()
        } else {
            NavigationSplitView {
                SidebarView()
                    .navigationSplitViewColumnWidth(min: Space.sidebarMin, ideal: Space.sidebarIdeal, max: Space.sidebarMax)
            } detail: {
                DetailView()
            }
            #if !STORE
            .inspector(isPresented: Binding(get: { model.assistantAvailable && model.assistant.presented },
                                            set: { model.assistant.presented = $0 })) {
                AssistantPanel()
                    .environment(model)
                    .inspectorColumnWidth(min: Space.valueColumn, ideal: Space.sideColumn, max: Space.readingCard)
            }
            #endif
            // Every page carries its own title; the toolbar does not say it a second time.
            .toolbar(removing: .title)
            .toolbar {
                // Without a title the items would slide to the left edge of the toolbar.
                ToolbarItem(placement: .automatic) { Spacer() }
                ToolbarItem(placement: .primaryAction) { LiveIndicator() }
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        model.refresh()
                        if model.route.isConsole, model.capabilities.console { model.console.refresh(rebuild: true) }
                    } label: {
                        Label("Refresh", systemImage: "arrow.clockwise")
                    }
                    .help("Refresh now")
                    .disabled(model.isRefreshing)
                }
                #if !STORE
                if model.assistantAvailable {
                    ToolbarItem(placement: .primaryAction) {
                        Button {
                            model.toggleAssistant()
                        } label: {
                            Label("Ask Teyla", systemImage: "sparkles")
                        }
                        .help("Ask Teyla (⌘J)")
                    }
                }
                #endif
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        model.openNewTask()
                    } label: {
                        Label("New task", systemImage: "square.and.pencil")
                    }
                    .help("New task (⌘N)")
                }
            }
        }
    }
}

private struct DetailView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        page
        #if STORE
            // Under the toolbar, above the page: the sample is never taken for the owner's own data.
            .safeAreaInset(edge: .top, spacing: 0) {
                if model.store.isSample {
                    SampleBanner()
                } else if !model.bridge.isConnected && model.bridge.state != .checking && model.route.showsBridgeBanner {
                    BridgeBanner()
                }
            }
        #endif
    }

    @ViewBuilder private var page: some View {
        #if STORE
        // Not paired with the bridge: a section that needs it shows the Connect page, not an empty page.
        if !model.bridge.isConnected && (model.route.needsBridge || model.route == .connect) {
            BridgeConnectPage()
        } else {
            routed
        }
        #else
        routed
        #endif
    }

    @ViewBuilder private var routed: some View {
        switch model.route {
        case .today: TodayView()
        case .home: HomeView()
        case .decisions: DecisionsView()
        case .portfolio: PortfolioView()
        case .diagnosis: DiagnosisView()
        case .growth: GrowthView()
        case .playbook: PlaybookView()
        case .settings: SettingsPageView()
        case .money: MoneyView()
        case .operations: OperationsView()
        case .product(let id): ProductPageView(id: id)
        // Only the store build routes here, and only until it is connected; the route resets to the first page then.
        case .connect: HomeView()
        }
    }
}

/// Today (the admin build only), Home, Decisions and Products, then the four admin sections, and Settings at the foot. A product opens from a card or a
/// row, not from the sidebar.
private struct SidebarView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.openSettings) private var openSettings

    /// The store build, not paired with the bridge: the admin sections are listed with a lock and open the Connect page.
    private var locked: Bool {
        #if STORE
        return !model.bridge.isConnected
        #else
        return false
        #endif
    }

    var body: some View {
        // The diagnosis page has no row of its own: Operations stays selected while it shows.
        List(selection: Binding(get: { model.route == .diagnosis ? .operations : model.route }, set: { model.go($0 ?? .home) })) {
            if model.capabilities.console || locked {
                Label("Today", systemImage: "sun.max")
                    .lockBadge(locked)
                    .badge(locked ? 0 : (model.todayPage.today.map { TodayLogic.waitingTotal($0) } ?? 0))
                    .tag(AppRoute.today)
            }
            Label("Home", systemImage: "house")
                .tag(AppRoute.home)
            Label("Decisions", systemImage: "tray")
                .badge(model.ownerAsks.count)
                .tag(AppRoute.decisions)
            Label("Products", systemImage: "square.grid.2x2")
                .tag(AppRoute.portfolio)
            if model.capabilities.console || locked {
                Section {
                    Label(ConsoleText.growth.title, systemImage: ConsoleText.growth.symbol)
                        .lockBadge(locked)
                        .tag(AppRoute.growth)
                    Label(ConsoleText.money.title, systemImage: ConsoleText.money.symbol)
                        .lockBadge(locked)
                        .tag(AppRoute.money)
                    Label(ConsoleText.operations.title, systemImage: ConsoleText.operations.symbol)
                        .badge(locked ? nil : model.console.operationsBadge.map { Text($0) })
                        .lockBadge(locked)
                        .tag(AppRoute.operations)
                    Label(ConsoleText.playbook.title, systemImage: ConsoleText.playbook.symbol)
                        .lockBadge(locked)
                        .tag(AppRoute.playbook)
                }
            }
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            VStack(spacing: Space.s) {
                HStack(spacing: Space.s) {
                    BrandMark()
                    Text("Teyla").font(Typo.cardTitle)
                    Spacer()
                }
                SidebarFind()
            }
            .padding(.horizontal, Space.m)
            .padding(.vertical, Space.s)
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Button {
                // The full app opens the page; the store build has no settings file to show, so it keeps the window.
                if model.capabilities.console { model.go(.settings) } else { openSettings() }
            } label: {
                Label("Settings", systemImage: "gearshape")
                    .font(Typo.body)
                    .foregroundStyle(Palette.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .padding(.horizontal, Space.m)
            .padding(.vertical, Space.m)
            .help("Settings (⌘,)")
        }
    }
}

/// Above the pages: a look-alike of a search field that opens the ⌘K command bar, and the Ask Teyla button (⌘J).
/// Both were only in the View menu and the toolbar; here they cannot be missed.
private struct SidebarFind: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(spacing: Space.xs) {
            Button {
                model.openCommandBar()
            } label: {
                HStack(spacing: Space.s) {
                    Image(systemName: "magnifyingglass")
                    Text("Search")
                    Spacer(minLength: Space.xs)
                    Text("⌘K").foregroundStyle(Palette.textTertiary)
                }
                .font(Typo.body)
                .foregroundStyle(Palette.textSecondary)
                .padding(.horizontal, Space.s)
                .padding(.vertical, Space.s)
                .frame(maxWidth: .infinity)
                .background(Palette.track, in: RoundedRectangle(cornerRadius: Radius.control))
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Search pages, products and actions (⌘K)")
            .accessibilityLabel("Search")
            #if !STORE
            if model.assistantAvailable {
                Button {
                    model.toggleAssistant()
                } label: {
                    HStack(spacing: Space.s) {
                        Image(systemName: "sparkles")
                        Text("Ask Teyla")
                        Spacer(minLength: Space.xs)
                        Text("⌘J").foregroundStyle(Palette.textTertiary)
                    }
                    .font(Typo.body)
                    .foregroundStyle(Palette.primary)
                    .padding(.horizontal, Space.s)
                    .padding(.vertical, Space.s)
                    .frame(maxWidth: .infinity)
                    .background(Palette.primaryTint, in: RoundedRectangle(cornerRadius: Radius.control))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Ask Teyla (⌘J)")
                .accessibilityLabel("Ask Teyla")
            }
            #endif
        }
    }
}

private extension View {
    /// A small lock after the row's title while its section waits for the bridge.
    @ViewBuilder func lockBadge(_ locked: Bool) -> some View {
        if locked {
            HStack {
                self
                Spacer(minLength: Space.s)
                Image(systemName: "lock.fill")
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .accessibilityLabel("Needs the bridge")
            }
        } else {
            self
        }
    }
}

/// The toolbar status. It says what the data on screen is doing, not whether the command once answered:
/// updating (a refresh or the open page is reading), up to date, stale (older than two minutes) or offline.
/// Green is reserved for money saved, so "up to date" is a neutral dot.
private struct LiveIndicator: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let indicator = model.syncIndicator(at: context.date)
            HStack(spacing: Space.xs) {
                switch indicator.state {
                case .updating:
                    ProgressView().controlSize(.mini)
                case .upToDate:
                    dot(Palette.textSecondary)
                case .stale:
                    dot(Palette.needsYou)
                case .offline:
                    dot(Palette.danger)
                }
                Text(indicator.label)
                    .font(Typo.caption)
                    .foregroundStyle(Palette.textSecondary)
                    .monospacedDigit()
                    .lineLimit(1)
            }
            // The toolbar draws its capsule tight around an item: the inset keeps the dot off its edge.
            .padding(.horizontal, Space.s)
            .help(indicator.tooltip)
            .accessibilityElement(children: .combine)
            .accessibilityLabel(indicator.label)
        }
    }

    private func dot(_ color: Color) -> some View {
        Circle()
            .fill(color)
            .frame(width: Space.dot, height: Space.dot)
    }
}
