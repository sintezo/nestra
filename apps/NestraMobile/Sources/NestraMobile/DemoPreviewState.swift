import NestraCore
import SwiftUI

extension EnvironmentValues {
    @Entry var demoPreview: DemoPreviewState? = nil
}

/// Only a simulator launch can construct this state. All screens use the app's
/// normal views and the same wire decoders as a paired Mac.
@MainActor
final class DemoPreviewState {
    enum Screen: String { case onboarding, command, work, chat, projects, ideas, detail }

    let screen: Screen
    let appearance: ColorScheme
    let coordinator: NestraCoordinator
    let details: [String: RunDetail]
    let changes: [String: RunChanges]
    let image: UIImage
    let chatThread: ChatThread
    let browserThreads: [ChatThread]
    let chatMessages: [ChatMessage]

    init?(process: ProcessInfo) {
        #if targetEnvironment(simulator)
        let args = process.arguments
        func option(_ flag: String) -> String? {
            guard let index = args.firstIndex(of: flag), index + 1 < args.count else { return nil }
            return args[index + 1]
        }

        let key = "NESTRA_DEMO_PREVIEW"
        let enabled = ["1", "yes", "true"]
        let value = option("-" + key) ?? process.environment[key] ?? ""
        guard args.contains("--demo-preview") || args.contains(key) ||
              enabled.contains(value.lowercased()) ||
              enabled.contains(where: { args.contains("\(key)=\($0)") }) else { return nil }

        screen = Screen(rawValue: option("--demo-screen") ?? "") ?? .command
        appearance = option("--demo-appearance") == "light" ? .light : .dark

        let node = PairedNodeConfig(nodeId: "studio", origin: "https://studio.invalid",
                                    displayName: "Mac mini", deviceId: "preview",
                                    scopes: ["read", "code_read", "chat", "decide"])
        do {
            let decoder = JSONDecoder()
            let browser = args.contains("--demo-browser")
            browserThreads = browser ? try decoder.decode([ChatThread].self, from: Data(Self.chats.utf8)) : []
            chatThread = try browserThreads.first ?? decoder.decode(ChatThread.self, from: Data(Self.thread.utf8))
            chatMessages = try decoder.decode([ChatMessage].self, from: Data((browser ? Self.studioChat : Self.conversation).utf8))
            let missions = [Data(Self.trails.utf8), Data(Self.notes.utf8)]
            let runs = try missions.map { try decoder.decode(RunSummary.self, from: $0) }
            let records = try missions.map { try decoder.decode(RunDetail.self, from: $0) }
            details = Dictionary(uniqueKeysWithValues: records.map { ($0.runKey, $0) })
            changes = [
                "summit": try decoder.decode(RunChanges.self, from: Data(Self.patch.utf8)),
                "field": try decoder.decode(RunChanges.self, from: Data(#"{"available":true,"diff_preview":""}"#.utf8))
            ]
            let question = try decoder.decode(InboxItem.self, from: Data(Self.notes.utf8))
            let projects = try decoder.decode([RegisteredProject].self, from: Data(Self.projects.utf8))
            let ideas = try decoder.decode([ProjectIdea].self, from: Data(Self.ideas.utf8))
            coordinator = .simulatorPreview(node: screen == .onboarding ? nil : node, runs: runs,
                                            inbox: [question], projects: projects, ideas: ideas,
                                            secondMac: browser ? PairedNodeConfig(
                                                nodeId: "laptop", origin: "https://laptop.invalid",
                                                displayName: "MacBook Pro", deviceId: "preview",
                                                scopes: node.scopes) : nil)
        } catch {
            // A broken fixture must fail capture, never fall back to the real stores.
            fatalError("Invalid demo fixture: \(error)")
        }
        let renderer = ImageRenderer(content: TrailPreview())
        renderer.scale = 3
        guard let preview = renderer.uiImage else { fatalError("Cannot render trail preview") }
        image = preview
        #else
        return nil
        #endif
    }

    #if targetEnvironment(simulator)
    // The harness waits for this launch's scene, including the initial navigation
    // transition, instead of guessing how long a cold app launch will take.
    func signalReady() async {
        guard ProcessInfo.processInfo.environment["NESTRA_CAPTURE"] == "1" else { return }
        do {
            try await Task.sleep(for: .seconds(1))
            let style = appearance == .dark ? "dark" : "light"
            let url = FileManager.default.temporaryDirectory.appendingPathComponent("ready-\(screen.rawValue)-\(style)")
            try Data("ready".utf8).write(to: url, options: .atomic)
        } catch { /* Cancellation or a failed write leaves the harness waiting for its timeout. */ }
    }

    private static let chats = """
    [
      {"thread_id":"trail","project_id":"summit","project_uid":"summit","title":"Mapy szlaków bez internetu",
       "language":"pl","created_at":"09:38","updated_at":"2026-12-20T08:18:00.524000Z","message_count":4,
       "last_message_preview":"Mapa jest już dostępna w trybie offline.","linked_draft_ids":[]},
      {"thread_id":"notes","project_id":"field","project_uid":"field","title":"Jak udostępnić dziennik całej drużynie?",
       "created_at":"09:30","updated_at":"2026-12-19T13:07:00Z","message_count":2,
       "last_message_preview":"Zaproszenie możesz wysłać z ustawień grupy.","linked_draft_ids":[]},
      {"thread_id":"ideas","title":"Pomysły na weekend w Tatrach","created_at":"08:00","updated_at":"2026-12-18T17:15:00Z",
       "message_count":6,"last_message_preview":"Wybrałem trzy trasy na krótszy dzień.","linked_draft_ids":[]},
      {"thread_id":"watch","project_id":"summit","project_uid":"summit","title":"Nawigacja na zegarku",
       "created_at":"09:00","updated_at":"2026-12-17T12:15:00Z","message_count":8,
       "last_message_preview":"Dodałem ostrzeżenia przed zejściem ze szlaku.","linked_draft_ids":[]}
    ]
    """

    private static let thread = """
    {
      "thread_id":"trail","project_id":"summit","project_uid":"summit","title":"Offline trail maps",
      "created_at":"09:38","updated_at":"09:41","message_count":4,
      "last_message_preview":"Keep the last complete map.","linked_draft_ids":["trail-plan"]
    }
    """

    private static let studioChat = #"""
    [
      {"message_id":"1","role":"user","created_at":"09:38","content":"Czy mapa szlaku zadziała bez internetu?"},
      {"message_id":"2","role":"assistant","created_at":"09:39","model_status":"llm",
       "content":"Tak. Wszystkie **48 fragmentów mapy** jest już na telefonie. W trybie samolotowym nadal widać całą trasę."},
      {"message_id":"3","role":"user","created_at":"09:40","content":"A jeśli pobieranie przerwie się w połowie?"},
      {"message_id":"4","role":"assistant","created_at":"09:41","model_status":"llm",
       "content":"Zostawmy ostatnią pełną mapę. Po odzyskaniu zasięgu pobierzemy tylko brakujące fragmenty.\n\n```swift\nlet missing = tiles.subtracting(saved)\nfor tile in missing {\n    try await download(tile)\n}\n```\n\nNowa mapa zastąpi poprzednią dopiero po sprawdzeniu wszystkich plików."}
    ]
    """#

    private static let conversation = """
    [
      {"message_id":"1","role":"user","created_at":"09:38","content":"Can hikers use North Ridge without a signal?"},
      {"message_id":"2","role":"assistant","created_at":"09:39","model_status":"llm",
       "content":"Yes. **All 48 tiles** are saved. The route stayed visible in airplane mode."},
      {"message_id":"3","role":"user","created_at":"09:40","content":"Plan for interrupted downloads.",
       "context":{"title":"Offline trail maps","idea_ids":["ridge"]}},
      {"message_id":"4","role":"assistant","created_at":"09:41","model_status":"llm",
       "content":"Keep the last complete map. Resume missing tiles when the signal returns.",
       "plan_card":{"draft_id":"trail-plan","project_id":"summit","goal":"Resume interrupted trail downloads",
                    "milestone_count":3,"plan_sha256":"demo","execution_gate":"ready"}}
    ]
    """

    private static let projects = """
    [
      {"project_id":"summit","project_uid":"summit","name":"Summit Maps","has_plan":true},
      {"project_id":"field","project_uid":"field","name":"Field Notes","has_plan":true}
    ]
    """

    private static let trails = """
    {
      "node_id":"studio","run_key":"summit","project_id":"summit","primary_image":"North Ridge.png","run_id":"trail-guide","goal":"Bring trail maps offline",
      "status":"RUNNING","is_running":true,"milestones_done":2,"milestones_total":5,
      "wall_used_s":1122,"sessions_used":3,
      "milestones":[
        {"id":"M1","title":"Index trail regions","status":"DONE"},
        {"id":"M2","title":"Save route tiles","status":"DONE"},
        {"id":"M3","title":"Show download progress","status":"IN_PROGRESS"},
        {"id":"M4","title":"Test in airplane mode"},
        {"id":"M5","title":"Review the trail guide"}
      ],
      "journal":[
        {"seq":1,"event":"DONE","milestone":"M2","note":"Saved all 48 tiles for the North Ridge loop."},
        {"seq":2,"event":"VERIFY_PASS","milestone":"M2","note":"The route stays visible without a signal."},
        {"seq":3,"event":"START","milestone":"M3","note":"Adding a progress ring to the trail card."}
      ],
      "evidence":{"images":["North Ridge.png"]}
    }
    """

    private static let notes = """
    {
      "node_id":"studio","run_key":"field","project_id":"field","run_id":"field-notes","goal":"Share a field journal",
      "status":"WAITING_FOR_OWNER","is_running":false,"milestones_done":3,"milestones_total":4,
      "wall_used_s":2054,"sessions_used":4,
      "open_question":{"question_id":"location","milestone":"M4","seq":4,
        "prompt":"Who can see the exact trail location?",
        "options":["Only the author","Everyone invited"]},
      "consensus_status":"divergent","branch":"journal/sharing",
      "seam_comparison":{"question_id":"location","consensus_status":"divergent","options":[
        {"option":"Only the author","reviewer":"neon","summary":"Private trail coordinates",
         "consequence":"Guests see the journal without the exact trail location."},
        {"option":"Everyone invited","reviewer":"astra","summary":"A shared trail map",
         "consequence":"All invited readers can navigate to the exact location."}
      ]},
      "evidence":{"has_digest":true},
      "digest":{"run_id":"field-notes","status":"WAITING_FOR_OWNER","milestone":"M4",
        "blockers":["Location sharing needs your approval."],
        "next_decision":"Choose who can see the trail location.","observations_captured":2}
    }
    """

    private static let patch = #"""
    {
      "available":true,"total_insertions":3,"total_deletions":1,
      "files":[{"path":"TrailCard.swift","insertions":3,"deletions":1}],
      "diff_preview":"diff --git a/TrailCard.swift b/TrailCard.swift\n@@ -24,2 +24,4 @@\n Text(trail.name)\n-Image(systemName: \"map\")\n+ProgressView(value: progress)\n+    .progressViewStyle(.circular)\n+    .tint(.mint)"
    }
    """#

    private static let ideas = """
    [
      {"id":"ridge","project_uid":"summit","state":"candidate","source":{"role":"agent","milestone":"M2"},
       "text":"Save the return route with every hike.","why":"The way back can cross a different map region."},
      {"id":"sunset","project_uid":"summit","text":"Show daylight left at the summit."},
      {"id":"size","project_uid":"summit","kind":"observation","occurrences":2,
       "source":{"role":"agent","milestone":"M1"},"text":"Preview download size before saving a region."},
      {"id":"watch","project_uid":"summit","text":"Send the next turn to Apple Watch."}
    ]
    """
    #endif
}

#if targetEnvironment(simulator)
/// Embedded evidence for the sample mission, rendered locally at phone scale.
private struct TrailPreview: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("SUMMIT MAPS", systemImage: "mountain.2.fill")
                .font(.caption.bold()).tracking(2).foregroundStyle(.mint)
            Text("North Ridge").font(.largeTitle.bold())
            Canvas { context, size in
                for index in 0..<18 {
                    let inset = CGFloat(index) * 7
                    let rect = CGRect(x: -70 + inset, y: -70 + inset,
                                      width: size.width + 90 - inset * 2, height: 330 - inset * 2)
                    context.stroke(Path(ellipseIn: rect), with: .color(.mint.opacity(0.23)), lineWidth: 1)
                }
                var path = Path()
                path.move(to: CGPoint(x: 24, y: 145))
                path.addCurve(to: CGPoint(x: 238, y: 44), control1: CGPoint(x: 180, y: 170),
                              control2: CGPoint(x: 64, y: 20))
                context.stroke(path, with: .color(.mint), style: StrokeStyle(lineWidth: 6, lineCap: .round))
                for point in [CGPoint(x: 24, y: 145), CGPoint(x: 238, y: 44)] {
                    context.fill(Path(ellipseIn: CGRect(x: point.x - 7, y: point.y - 7, width: 14, height: 14)),
                                 with: .color(.white))
                }
            }
            .background(.mint.opacity(0.09), in: RoundedRectangle(cornerRadius: 20))
            .clipShape(RoundedRectangle(cornerRadius: 20))
            HStack {
                Text("8.4 km  ·  3 h 10 m")
                Spacer()
                ProgressView(value: 0.75).progressViewStyle(.circular).tint(.mint)
            }
        }
        .padding(24)
        .frame(width: 320, height: 390)
        .foregroundStyle(.white)
        .background(Color(red: 0.04, green: 0.11, blue: 0.14))
    }
}
#endif
