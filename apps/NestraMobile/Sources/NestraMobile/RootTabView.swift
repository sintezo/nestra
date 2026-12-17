import NestraCore
import SwiftUI

struct RootTabView: View {
    private enum Destination { case command, chat, projects, ideas }

    let coordinator: NestraCoordinator
    @Binding var pendingDeepLinkPayload: PairingPayload?
    private let preview: DemoPreviewState?
    private let initialMission: FederatedRunItem?
    @State private var selectedTab: Destination
    private struct PlanRequest: Identifiable {
        let id = UUID()
        let handoff: IdeaVisionHandoff?
    }
    @EnvironmentObject private var appDelegate: NestraAppDelegate
    @State private var planRequest: PlanRequest?
    @State private var mission: FederatedRunItem?
    @State private var commandID = UUID()
    @State private var pairing: PairingEntry?
    @Environment(\.scenePhase) private var phase

    init(coordinator: NestraCoordinator, pendingDeepLinkPayload: Binding<PairingPayload?>,
         preview: DemoPreviewState? = nil) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = pendingDeepLinkPayload
        self.preview = preview
        let tab: Destination = switch preview?.screen {
        case .chat: .chat
        case .ideas: .ideas
        case .projects, .detail: .projects
        default: .command
        }
        _selectedTab = State(initialValue: tab)
        initialMission = preview?.screen == .detail ? coordinator.runs.first { $0.run.isRunning } : nil
    }

    #if DEBUG && targetEnvironment(simulator)
    init(coordinator: NestraCoordinator, qaScreen: LiveQA.Screen) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = .constant(nil)
        preview = nil
        let tab: Destination = switch qaScreen {
        case .command: .command
        case .chat: .chat
        case .detail: .projects
        }
        _selectedTab = State(initialValue: tab)
        initialMission = qaScreen == .detail ? coordinator.runs.first : nil
    }
    #endif

    var body: some View {
        Group {
            if coordinator.nodes.isEmpty {
                OnboardingHero { if preview == nil { pairing = $0 } }
                    .onAppear {
                        selectedTab = .command
                        planRequest = nil
                    }
            } else {
                TabView(selection: $selectedTab) {
                    CommandView(coordinator: coordinator) { createPlan(nil) }
                        .id(commandID)
                        .tabItem { Label("Command", systemImage: "command") }
                        .badge(coordinator.inboxItems.filter { $0.deliveryState == .open }.count)
                        .tag(Destination.command)

                    ChatView(coordinator: coordinator, onPlan: createPlan)
                        .tabItem { Label("Chat", systemImage: "bubble.left.and.bubble.right") }
                        .tag(Destination.chat)

                    ProjectsView(coordinator: coordinator, onPlan: createPlan,
                                 initialMission: initialMission)
                        .tabItem { Label("Projects", systemImage: "square.stack.3d.up") }
                        .tag(Destination.projects)

                    IdeaHiveView(coordinator: coordinator, onHandoffToVision: createPlan)
                        .tabItem { Label("Ideas", systemImage: "lightbulb") }
                        .tag(Destination.ideas)
                }
                .sheet(item: $planRequest) { request in
                    CreateView(coordinator: coordinator, pendingVisionHandoff: request.handoff)
                }
                .sheet(item: $mission) { item in
                    NavigationStack {
                        ProjectDetailView(coordinator: coordinator, item: item)
                            .toolbar {
                                ToolbarItem(placement: .cancellationAction) { Button("Done") { mission = nil } }
                            }
                    }
                }
                .task(id: preview == nil ? appDelegate.route : nil) {
                    guard preview == nil, let route = appDelegate.route else { return }
                    selectedTab = .command
                    commandID = route.id
                    mission = nil
                    guard let node = coordinator.nodes.first(where: { $0.id == route.nodeID }),
                          let runID = route.runID else {
                        appDelegate.route = nil
                        return
                    }
                    await coordinator.refreshNode(node)
                    guard appDelegate.route == route else { return }
                    appDelegate.route = nil
                    // Resolve only against paired host state. Owner decisions live in Command.
                    let matches = coordinator.runs.filter { $0.node == node && $0.run.runId == runID }
                    if route.event != "WAITING_FOR_OWNER", matches.count == 1, selectedTab == .command {
                        mission = matches.first
                    }
                }
                .task(id: phase == .background) {
                    guard preview == nil, phase != .background else { return }
                    await coordinator.runIndependentForegroundPolling { notes in
                        await LocalNotificationBridge.postZeroContent(notes)
                    }
                }
            }
        }
        .tint(NestraTheme.cyan)
        .fullScreenCover(item: $pairing) { entry in
            PairingFlowSheet(coordinator: coordinator, scanFirst: entry == .scan)
        }
        .fullScreenCover(isPresented: Binding(
            get: { pendingDeepLinkPayload != nil },
            set: { if !$0 { pendingDeepLinkPayload = nil } }
        )) {
            if let payload = pendingDeepLinkPayload {
                PairingFlowSheet(coordinator: coordinator, initialPayload: payload)
            }
        }
    }

    private func createPlan(_ handoff: IdeaVisionHandoff?) {
        planRequest = PlanRequest(handoff: handoff)
    }
}

enum PairingEntry: String, Identifiable {
    case scan, manual
    var id: String { rawValue }
}

private struct OnboardingHero: View {
    let pair: (PairingEntry) -> Void

    var body: some View {
        GeometryReader { proxy in
            ScrollView {
                VStack(spacing: 0) {
                    Text("NESTRA")
                        .font(.subheadline.weight(.bold))
                        .tracking(4)
                        .padding(.top, 24)
                    Spacer(minLength: 24)
                    NestraBrandMark()
                        .frame(width: min(proxy.size.width * 0.62, 265))
                        .background {
                            RadialGradient(colors: [NestraTheme.cyan.opacity(0.19), .clear],
                                           center: .center, startRadius: 10, endRadius: 215)
                                .frame(width: 440, height: 440)
                        }
                        .accessibilityHidden(true)
                    Spacer(minLength: 28)
                    VStack(alignment: .leading, spacing: 16) {
                        (Text("Your AI engineering studio, ") + Text("in your pocket.").foregroundColor(NestraTheme.cyan))
                            .font(.system(.largeTitle, design: .rounded, weight: .bold))
                            .tracking(-0.7)
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Pair your Mac to follow live work and approve decisions from anywhere.")
                            .foregroundStyle(NestraTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Spacer(minLength: 32)
                    Button { pair(.scan) } label: {
                        Label("Scan Mac QR", systemImage: "qrcode.viewfinder")
                            .font(.title3.bold())
                            .frame(maxWidth: .infinity, minHeight: 38)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                    Button("Enter code manually") { pair(.manual) }
                        .font(.subheadline.weight(.semibold))
                        .frame(minHeight: 56)
                        .padding(.top, 6)
                }
                .padding(.horizontal, 28)
                .frame(maxWidth: 520, minHeight: proxy.size.height)
                .frame(maxWidth: .infinity)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .foregroundStyle(NestraTheme.ink)
        .background(NestraTheme.canvas.ignoresSafeArea())
    }
}
