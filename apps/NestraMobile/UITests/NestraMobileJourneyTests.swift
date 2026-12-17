import XCTest

@MainActor
final class NestraMobileJourneyTests: XCTestCase {
    private let app = XCUIApplication()
    private var directory: URL!
    private var step = 0

    // The test runner receives these only in the disposable simulator.
    private func launch(_ journey: String) throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let root = env["NESTRA_JOURNEY_OUT_DIR"] else {
            throw XCTSkip("Use scripts/verify_journey_ux.sh to provide a synthetic server and capture directory.")
        }
        directory = URL(fileURLWithPath: root).appendingPathComponent(journey)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        app.launchArguments = ["-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        if journey == "onboarding_pairing" {
            app.launchArguments += ["--qa-unpaired"]
        } else {
            app.launchArguments += ["--qa-journey", "--qa-screen", "command",
                                    "--qa-live-origin", try XCTUnwrap(env["NESTRA_JOURNEY_ORIGIN"]),
                                    "--qa-live-code", try XCTUnwrap(env["NESTRA_JOURNEY_CODE_" + journey])]
        }
        app.launch()
    }

    private func button(containing title: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
    }

    @discardableResult
    private func ready(_ element: XCUIElement) -> XCUIElement {
        XCTAssertTrue(element.waitForExistence(timeout: 12), "Missing control: \(element)")
        XCTAssertTrue(element.wait(for: \.isEnabled, toEqual: true, timeout: 8))
        XCTAssertTrue(element.wait(for: \.isHittable, toEqual: true, timeout: 8))
        return element
    }

    private func capture(_ slug: String, _ screen: String, _ action: String, _ expected: String,
                         showing element: XCUIElement) throws {
        ready(element)
        step += 1
        let filename = String(format: "%02d_%@.png", step, slug)
        try XCUIScreen.main.screenshot().pngRepresentation
            .write(to: directory.appendingPathComponent(filename), options: .atomic)
        let record: [String: Any] = ["step": step, "slug": slug, "screen": screen, "action": action,
                                     "expected": expected, "filename": filename]
        var line = try JSONSerialization.data(withJSONObject: record, options: [.sortedKeys])
        line.append(10)
        let trace = directory.appendingPathComponent("steps.jsonl")
        if step == 1 { try Data().write(to: trace, options: .atomic) }
        let log = try FileHandle(forWritingTo: trace)
        defer { try? log.close() }
        try log.seekToEnd()
        try log.write(contentsOf: line)
    }

    private var mission: XCUIElement { button(containing: "Build a garden journal") }

    func testOnboardingPairing() throws {
        try launch("onboarding_pairing")
        let scan = app.buttons["Scan Mac QR"]
        try capture("onboarding", "Onboarding", "Launch unpaired", "Offer scan and manual entry", showing: scan)
        scan.tap()
        let manual = app.buttons["Enter code manually"].firstMatch
        ready(app.buttons["Close scanner"].firstMatch)
        try capture("scanner", "QR scanner", "Scan Mac QR", "Offer a manual fallback", showing: manual)
        manual.tap()
        let link = app.textFields["Paste a link from your Mac"]
        try capture("manual", "Pair a Mac", "Enter code manually", "Show the pairing form", showing: link)
        link.tap()
        link.typeText(try XCTUnwrap(ProcessInfo.processInfo.environment["NESTRA_JOURNEY_URI"]))
        let review = app.buttons["Review Link"]
        try capture("link", "Pair a Mac", "Enter synthetic link", "Enable link review", showing: review)
        review.tap()
        let confirm = app.buttons["Confirm pairing"]
        try capture("review", "Confirm Pairing", "Review Link", "Show host and owner access",
                    showing: app.staticTexts["Verify your Mac"])
        if !confirm.isHittable {
            app.swipeUp()
            try capture("confirm", "Confirm Pairing", "Scroll to confirm", "Expose confirmation", showing: confirm)
        }
        ready(confirm).tap()
        try capture("paired", "Command", "Confirm pairing", "Show the synced mission", showing: mission)
    }

    func testChatPlanReview() throws {
        try launch("chat_plan_review")
        try capture("command", "Command", "Launch paired", "Show the synced mission", showing: mission)
        ready(app.tabBars.buttons["Chat"]).tap()
        let draft = app.buttons["Draft Plan"]
        try capture("chat", "Chat", "Tap Chat", "Load the project conversation", showing: draft)
        ready(app.buttons["Threads"]).tap()
        let thread = button(containing: "Spring planting")
        try capture("threads", "Threads", "Open Threads", "List saved conversations", showing: thread)
        thread.tap()
        try capture("thread", "Chat", "Select Spring planting", "Return to the thread", showing: draft)
        draft.tap()
        let back = app.navigationBars["Plan Review"].buttons.firstMatch
        try capture("plan", "Plan Review", "Draft Plan", "Present milestones and limits", showing: back)
        let approve = button(containing: "Approve & Launch")
        if !approve.isHittable {
            for index in 1...5 {
                app.swipeUp()
                try capture("checks_\(index)", "Plan Review", "Scroll through checks",
                            "Show criteria and the approval action", showing: back)
                if approve.isHittable { break }
            }
        }
        ready(approve) // Never approve or launch the proposed mission.
        back.tap()
        try capture("return_chat", "Chat", "Back to Chat", "Restore the conversation", showing: draft)
    }

    func testMissionDetailHosts() throws {
        try launch("mission_detail_hosts")
        try capture("command", "Command", "Launch paired", "Show the synced mission", showing: mission)
        mission.tap()
        let consult = app.buttons["Consult"]
        try capture("mission", "Mission", "Open mission", "Show activity and controls", showing: consult)
        consult.tap()
        let done = app.buttons["Done"]
        try capture("consult", "Consult", "Tap Consult", "Present the consultation sheet", showing: done)
        done.tap()
        let eyes = app.segmentedControls.buttons["Eyes"]
        try capture("return_mission", "Mission", "Close Consult", "Restore the mission", showing: eyes)
        eyes.tap()
        let tile = button(containing: "Garden")
        try capture("eyes", "Living Eyes", "Select Eyes", "Load the evidence tile", showing: tile)
        tile.tap()
        try capture("viewer", "Image viewer", "Open evidence", "Show the full image", showing: app.buttons["Reset zoom"])
        ready(done).tap()
        try capture("return_eyes", "Living Eyes", "Close viewer", "Restore evidence", showing: tile)
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        let cluster = button(containing: "Mac hosts")
        try capture("return_command", "Command", "Back to Command", "Restore the cluster toolbar", showing: cluster)
        cluster.tap()
        try capture("hosts", "Hosts & Pairing", "Tap Cluster", "Present paired hosts", showing: done)
        done.tap()
        try capture("close_hosts", "Command", "Close Hosts", "Restore the mission list", showing: mission)
    }
}
