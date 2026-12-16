import NestraCore
import SwiftUI

struct RootTabView: View {
    private enum Destination { case command, projects, ideas, create }

    let coordinator: NestraCoordinator
    @Binding var pendingDeepLinkPayload: PairingPayload?
    private let preview: DemoPreviewState?
    @State private var selectedTab: Destination
    @State private var pendingVisionHandoff: IdeaVisionHandoff?
    @State private var pairing: PairingEntry?
    @Environment(\.scenePhase) private var phase

    init(coordinator: NestraCoordinator, pendingDeepLinkPayload: Binding<PairingPayload?>,
         preview: DemoPreviewState? = nil) {
        self.coordinator = coordinator
        _pendingDeepLinkPayload = pendingDeepLinkPayload
        self.preview = preview
        let tab: Destination = switch preview?.screen {
        case .ideas: .ideas
        case .projects, .detail: .projects
        default: .command
        }
        _selectedTab = State(initialValue: tab)
    }

    var body: some View {
        Group {
            if coordinator.nodes.isEmpty {
                OnboardingHero { if preview == nil { pairing = $0 } }
                    .onAppear {
                        selectedTab = .command
                        pendingVisionHandoff = nil
                    }
            } else {
                TabView(selection: $selectedTab) {
                    CommandView(coordinator: coordinator) { selectedTab = .create }
                        .tabItem { Label("Command", systemImage: "command") }
                        .badge(coordinator.inboxItems.filter { $0.deliveryState == .open }.count)
                        .tag(Destination.command)

                    ProjectsView(coordinator: coordinator, onPlan: createPlan,
                                 initialMission: preview?.screen == .detail ? coordinator.runs.first { $0.run.isRunning } : nil)
                        .tabItem { Label("Projects", systemImage: "square.stack.3d.up") }
                        .tag(Destination.projects)

                    IdeaHiveView(coordinator: coordinator, onHandoffToVision: createPlan)
                        .tabItem { Label("Ideas", systemImage: "lightbulb") }
                        .tag(Destination.ideas)

                    CreateView(coordinator: coordinator, pendingVisionHandoff: $pendingVisionHandoff)
                        .tabItem { Label("Create", systemImage: "plus.circle.fill") }
                        .tag(Destination.create)
                }
                .task {
                    if preview == nil { await LocalNotificationBridge.requestPermissionIfNeeded() }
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

    private func createPlan(_ handoff: IdeaVisionHandoff) {
        pendingVisionHandoff = handoff
        selectedTab = .create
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
