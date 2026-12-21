import NestraCore
import SwiftUI

struct RootTabView: View {
    let coordinator: NestraCoordinator
    @Binding var pendingDeepLinkPayload: PairingPayload?
    private let preview: DemoPreviewState?
    @State private var path = NavigationPath()
    @State private var projects = false
    private var openFixtureThread = false
    private struct PlanRequest: Identifiable {
        let id = UUID()
        let handoff: IdeaVisionHandoff?
    }
    @EnvironmentObject private var appDelegate: NestraAppDelegate
    @State private var planRequest: PlanRequest?
    @State private var nestedPlan: PlanRequest?
    @State private var pairing: PairingEntry?
    @Environment(\.scenePhase) private var phase

    init(coordinator: NestraCoordinator, pendingDeepLinkPayload: Binding<PairingPayload?>,
         preview: DemoPreviewState? = nil) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = pendingDeepLinkPayload
        self.preview = preview
        _projects = State(initialValue: preview?.screen == .projects)
        var initial = NavigationPath()
        if preview?.screen == .work { initial.append(Workspace.work) }
        if preview?.screen == .ideas { initial.append(Workspace.ideas()) }
        if preview?.screen == .detail, let item = coordinator.runs.first(where: { $0.run.isRunning }) {
            initial.append(item)
        }
        _path = State(initialValue: initial)
    }

    #if DEBUG && targetEnvironment(simulator)
    init(coordinator: NestraCoordinator, qaScreen: LiveQA.Screen) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = .constant(nil)
        preview = nil
        openFixtureThread = qaScreen == .chat
        if qaScreen == .detail, let mission = coordinator.runs.first {
            var initial = NavigationPath()
            initial.append(mission)
            _path = State(initialValue: initial)
        }
    }
    #endif

    var body: some View {
        Group {
            if coordinator.nodes.isEmpty {
                OnboardingHero { if preview == nil { pairing = $0 } }
                    .onAppear {
                        path = NavigationPath()
                        projects = false
                        planRequest = nil
                        nestedPlan = nil
                    }
            } else if let node = coordinator.nodes.first {
                NavigationStack(path: $path) {
                    ChatView(coordinator: coordinator, node: node, path: $path,
                             openFixtureThread: openFixtureThread) { planRequest = PlanRequest(handoff: $0) }
                        .navigationDestination(for: FederatedInboxItem.self) { item in
                            SeamResolveView(coordinator: coordinator, item: item)
                        }
                        .navigationDestination(for: FederatedRunItem.self) { item in
                            ProjectDetailView(coordinator: coordinator, item: item)
                        }
                        .navigationDestination(for: PlanDraft.self) { draft in
                            PlanPreview(coordinator: coordinator, draft: draft)
                        }
                }
                // Navigation values and presented sheets may retain a run, question, or plan.
                .onChange(of: coordinator.nodes.filter { coordinator.nodeStatuses[$0.id]?.unauthorized == true }) { _, locked in
                    guard !locked.isEmpty else { return }
                    path = NavigationPath()
                    projects = false
                    planRequest = nil
                    nestedPlan = nil
                }
                .sheet(isPresented: $projects) {
                    ProjectsView(coordinator: coordinator, onPlan: createNestedPlan)
                        .sheet(item: $nestedPlan, content: plan)
                }
                .sheet(item: $planRequest, content: plan)
                .task(id: preview == nil ? appDelegate.route : nil) {
                    guard preview == nil, let route = appDelegate.route else { return }
                    projects = false
                    planRequest = nil
                    nestedPlan = nil
                    path = NavigationPath()
                    guard let node = coordinator.nodes.first(where: { $0.id == route.nodeID }),
                          let runID = route.runID else {
                        appDelegate.route = nil
                        return
                    }
                    await coordinator.refreshNode(node)
                    guard appDelegate.route == route else { return }
                    appDelegate.route = nil
                    let matches = coordinator.runs.filter { $0.node == coordinator.currentNode(for: node) && $0.run.runId == runID }
                    guard matches.count == 1, let match = matches.first else { return }
                    if route.event == "WAITING_FOR_OWNER" {
                        if let question = coordinator.inboxItems.first(where: { $0.matches(match) }) {
                            path.append(question)
                        }
                    } else {
                        path.append(match)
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

    private func plan(_ request: PlanRequest) -> some View {
        CreateView(coordinator: coordinator, pendingVisionHandoff: request.handoff)
    }

    private func createNestedPlan(_ handoff: IdeaVisionHandoff?) {
        nestedPlan = PlanRequest(handoff: handoff)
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
                    StudioRibbon()
                        .overlay { NestraBrandMark().frame(width: 72, height: 72) }
                        .accessibilityHidden(true)
                    Spacer(minLength: 28)
                    VStack(alignment: .leading, spacing: 16) {
                        Text("Your engineering studio, in your pocket.")
                            .font(.system(.largeTitle, design: .default, weight: .bold))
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
