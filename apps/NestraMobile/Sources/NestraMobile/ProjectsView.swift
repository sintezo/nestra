import NestraCore
import SwiftUI

struct ProjectsView: View {
    let coordinator: NestraCoordinator
    let onPlan: (IdeaVisionHandoff) -> Void
    @State private var search = ""
    @State var initialMission: FederatedRunItem?

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    OfflineNotice(coordinator: coordinator)
                    ForEach(coordinator.nodes) { node in
                        let projects = (coordinator.projectsByNode[node.id] ?? []).filter {
                            matches($0.name, node: node)
                        }
                        if !projects.isEmpty {
                            MissionHeading(title: node.displayName, count: projects.count)
                            ForEach(projects) { project in
                                Button {
                                    onPlan(IdeaVisionHandoff(nodeId: node.id, projectId: project.id,
                                                             ideaIds: [], suggestedVision: ""))
                                } label: {
                                    HStack(spacing: 12) {
                                        Image(systemName: "folder.fill").foregroundStyle(NestraTheme.cyan)
                                        Text(project.name).font(.headline).multilineTextAlignment(.leading)
                                        Spacer()
                                        Label("Plan", systemImage: "plus").font(.subheadline.bold())
                                            .foregroundStyle(NestraTheme.cyan)
                                    }
                                    .nestraCard()
                                }
                                .buttonStyle(.plain)
                                .accessibilityHint("Create or review a plan for \(project.name)")
                            }
                        }
                    }
                    let runs = coordinator.runs.filter { matches($0.missionTitle, node: $0.node) }
                    if !runs.isEmpty {
                        MissionHeading(title: "Missions", count: runs.count)
                        ForEach(runs) { item in
                            MissionLink(coordinator: coordinator, item: item)
                        }
                    }
                    if runs.isEmpty && coordinator.nodeStatuses.values.contains(where: { $0.online }) &&
                        !coordinator.nodes.contains(where: { node in
                        (coordinator.projectsByNode[node.id] ?? []).contains { matches($0.name, node: node) }
                    }) {
                        if search.isEmpty {
                            ContentUnavailableView("No projects yet", systemImage: "folder",
                                                   description: Text("Add a project on your Mac to start planning."))
                        } else {
                            ContentUnavailableView.search(text: search)
                        }
                    }
                }
                .padding(.horizontal, 18)
                .padding(.bottom)
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Projects")
            .navigationDestination(item: $initialMission) { item in
                ProjectDetailView(coordinator: coordinator, item: item)
            }
            .searchable(text: $search, prompt: "Project, mission or Mac")
            .toolbar { ClusterButton(coordinator: coordinator) }
            .refreshable { await coordinator.refreshAndNotify() }
        }
    }

    private func matches(_ name: String, node: PairedNodeConfig) -> Bool {
        search.isEmpty || name.localizedCaseInsensitiveContains(search) || node.displayName.localizedCaseInsensitiveContains(search)
    }
}
