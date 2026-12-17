import NestraCore
import SwiftUI

struct RootTabView: View {
    private struct SteerRequest: Identifiable {
        let id = UUID()
        let mission: FederatedRunItem?
        let segment: SteerSegment
    }

    let coordinator: NestraCoordinator
    @Binding var pendingDeepLinkPayload: PairingPayload?
    private let preview: DemoPreviewState?
    @State private var steer: SteerRequest?
    @State private var projects = false
    @State private var decisions: [FederatedInboxItem] = []
    private struct PlanRequest: Identifiable {
        let id = UUID()
        let handoff: IdeaVisionHandoff?
    }
    @EnvironmentObject private var appDelegate: NestraAppDelegate
    @State private var planRequest: PlanRequest?
    @State private var nestedPlan: PlanRequest?
    @State private var mission: FederatedRunItem?
    @State private var commandID = UUID()
    @State private var pairing: PairingEntry?
    @Environment(\.scenePhase) private var phase

    init(coordinator: NestraCoordinator, pendingDeepLinkPayload: Binding<PairingPayload?>,
         preview: DemoPreviewState? = nil) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = pendingDeepLinkPayload
        self.preview = preview
        _projects = State(initialValue: preview?.screen == .projects)
        if preview?.screen == .chat || preview?.screen == .ideas {
            _steer = State(initialValue: SteerRequest(mission: coordinator.runs.first { $0.run.isRunning },
                                                       segment: preview?.screen == .ideas ? .ideas : .chat))
        }
        if preview?.screen == .detail {
            _mission = State(initialValue: coordinator.runs.first { $0.run.isRunning })
        }
    }

    #if DEBUG && targetEnvironment(simulator)
    init(coordinator: NestraCoordinator, qaScreen: LiveQA.Screen) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = .constant(nil)
        preview = nil
        if qaScreen == .chat {
            _steer = State(initialValue: SteerRequest(mission: coordinator.runs.first, segment: .chat))
        }
        if qaScreen == .detail { _mission = State(initialValue: coordinator.runs.first) }
    }
    #endif

    var body: some View {
        Group {
            if coordinator.nodes.isEmpty {
                OnboardingHero { if preview == nil { pairing = $0 } }
                    .onAppear {
                        steer = nil
                        mission = nil
                        projects = false
                        decisions = []
                        planRequest = nil
                        nestedPlan = nil
                    }
            } else {
                NavigationStack(path: $decisions) {
                    CommandView(coordinator: coordinator, onCreate: { planRequest = PlanRequest(handoff: $0) },
                                onMission: { mission = $0 },
                                onSteer: { steer = SteerRequest(mission: $0, segment: .chat) })
                        .navigationDestination(for: FederatedInboxItem.self) { item in
                            SeamResolveView(coordinator: coordinator, item: item)
                        }
                }
                .id(commandID)
                .sheet(item: $steer) { request in
                    ChatView(coordinator: coordinator, pinnedMission: request.mission,
                             initialSegment: request.segment, onPlan: createNestedPlan)
                        .sheet(item: $nestedPlan, content: plan)
                }
                .sheet(isPresented: $projects) {
                    ProjectsView(coordinator: coordinator, onPlan: createNestedPlan)
                        .sheet(item: $nestedPlan, content: plan)
                }
                .sheet(item: $planRequest, content: plan)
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
                    steer = nil
                    projects = false
                    planRequest = nil
                    nestedPlan = nil
                    decisions = []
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
                    let matches = coordinator.runs.filter { $0.node == node && $0.run.runId == runID }
                    guard matches.count == 1, let match = matches.first else { return }
                    if route.event == "WAITING_FOR_OWNER" {
                        if let question = coordinator.inboxItems.first(where: { $0.matches(match) }) {
                            decisions = [question]
                        }
                    } else {
                        mission = match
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
                    NestraBrandMark()
                        .frame(width: min(proxy.size.width * 0.62, 265))
                        .accessibilityHidden(true)
                    Spacer(minLength: 28)
                    VStack(alignment: .leading, spacing: 16) {
                        Text("Your engineering studio, in your pocket.")
                            .font(.system(.largeTitle, design: .serif, weight: .bold))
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
