import XCTest

@MainActor
final class NestraMobileJourneyTests: XCTestCase {
    private let app = XCUIApplication()
    private var directory: URL!
    private var step = 0

    // The test runner receives these only in the disposable simulator.
    private func launch(_ journey: String, polish: Bool = false) throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        guard let root = env["NESTRA_JOURNEY_OUT_DIR"] else {
            throw XCTSkip("Use scripts/verify_journey_ux.sh to provide a synthetic server and capture directory.")
        }
        directory = URL(fileURLWithPath: root).appendingPathComponent(journey)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        app.launchArguments = ["-AppleLanguages", polish ? "(pl)" : "(en)", "-AppleLocale", polish ? "pl_PL" : "en_US"]
        if journey == "onboarding_pairing" {
            app.launchArguments += ["--qa-unpaired"]
        } else {
            app.launchArguments += ["--qa-journey", "--qa-screen", "command",
                                    "--qa-live-origin", try XCTUnwrap(env["NESTRA_JOURNEY_ORIGIN"]),
                                    "--qa-live-code", try XCTUnwrap(env["NESTRA_JOURNEY_CODE_" + journey])]
        }
        app.launchArguments += ["--qa-mock-biometrics"]
        app.launch()
    }

    private func button(containing title: String) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
    }

    @discardableResult
    private func ready(_ element: XCUIElement) -> XCUIElement {
        XCTAssertTrue(element.exists || element.waitForExistence(timeout: 12), "Missing control: \(element)")
        XCTAssertTrue(element.isEnabled || element.wait(for: \.isEnabled, toEqual: true, timeout: 8))
        XCTAssertTrue(element.isHittable || element.wait(for: \.isHittable, toEqual: true, timeout: 8))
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

    private var resolve: XCUIElement { app.buttons["Resolve decision"] }
    private var work: XCUIElement { app.buttons["Work"] }
    private var mission: XCUIElement { button(containing: "Build a garden journal") }

    // Run separately against live_simulator_server.py workspace-serve with journey-config.
    func testConversationWorkspace() throws {
        guard ProcessInfo.processInfo.environment["NESTRA_JOURNEY_CODE_workspace"] != nil else {
            throw XCTSkip("Use workspace-serve and journey-config for this isolated owner journey.")
        }
        try launch("workspace")

        func visible(_ element: XCUIElement) -> XCUIElement {
            if !element.waitForExistence(timeout: 12) {
                print(app.debugDescription)
                XCTFail("Missing control: \(element)")
            }
            for _ in 0..<5 where !element.isHittable { app.swipeUp() }
            return ready(element)
        }

        let composer = app.descendants(matching: .any)["agent-composer"]
        let scope = app.descendants(matching: .any)["architect-scope"]
        let create = app.buttons["architect-plan"]
        let inspect = app.buttons["architect-inspect"]
        let summary = app.descendants(matching: .any)["architect-summary"]
        let commands = app.descendants(matching: .any)["architect-commands"]
        let missionLink = app.buttons["conversation-mission"].firstMatch

        func enterGoal(_ goal: String) throws {
            ready(composer).tap()
            composer.typeText(goal)
            try capture("typing", "Conversation", "Type a goal", "Keep method and Send visible above the keyboard",
                        showing: app.buttons["composer-method"])
            ready(app.buttons["Send message"]).tap()
            visible(scope).tap()
            scope.typeText("Sources")
            _ = visible(create)
        }

        ready(button(containing: "Project, General")).tap()
        ready(app.buttons["Garden Journal"]).tap()
        ready(button(containing: "Project, Garden Journal"))
        let starter = ready(app.buttons["starter-challenge"])
        try capture("welcome", "Conversation", "Select project", "Offer methods without submitting", showing: starter)
        starter.tap()
        XCTAssertTrue(starter.isSelected)
        XCTAssertFalse(app.buttons["Send message"].isEnabled)
        starter.tap()
        XCTAssertFalse(starter.isSelected)
        try enterGoal("Zbuduj aplikację do planowania ogrodu")
        XCTAssertTrue(create.label.contains("Przygotuj plan"))
        try capture("polish", "ARCHITECT", "Send a Polish app goal using AUTO",
                    "Review the editable goal, project, scope and limits", showing: create)
        create.tap()
        visible(inspect).tap()
        XCTAssertTrue(ready(commands).label.contains("swift"))
        let decline = visible(app.buttons["architect-decline"])
        XCTAssertTrue(decline.label.contains("Odrzuć"))
        try capture("decline", "Szkic", "Inspect commands", "Offer refusal before running experiments", showing: decline)
        decline.tap()
        let refused = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Odrzucono")).firstMatch
        try capture("refused", "Conversation", "Decline the plan", "Keep a receipt without starting", showing: refused)
        XCTAssertFalse(missionLink.exists)

        ready(app.buttons["conversation-project"]).tap()
        ready(app.buttons["Garden Journal"]).tap()
        try enterGoal("Build an app for spring planting")
        create.tap()
        let failure = app.descendants(matching: .any).matching(identifier: "architect-error").firstMatch
        _ = visible(failure)
        try capture("retry", "ARCHITECT", "Lose the reply after saving", "Keep the original brief for retry", showing: failure)
        visible(create).tap()
        _ = visible(inspect)
        XCTAssertTrue(summary.label.contains("Readiness"))
        try capture("draft", "Conversation", "Retry once", "Show one draft and readiness", showing: inspect)
        XCTAssertEqual(app.buttons.matching(identifier: "architect-inspect").count, 1)
        inspect.tap()
        let detail = ready(commands).label
        XCTAssertTrue(detail.contains("swift") && detail.contains("Sources") && detail.contains("7200"))
        let review = visible(app.buttons["architect-review"])
        try capture("review", "Draft", "Read the exact commands", "Separate experiment consent from execution", showing: review)
        review.tap()
        ready(app.alerts.buttons["plan-consent-confirm"].firstMatch).tap()
        let reviewed = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "swift test passed")).firstMatch
        XCTAssertTrue(reviewed.waitForExistence(timeout: 12))
        visible(inspect).tap()
        let approve = visible(app.buttons["architect-approve"])
        try capture("approve", "Reviewed", "Inspect reviewed plan", "Approve only the reviewed revision", showing: approve)
        approve.tap()
        ready(app.alerts.buttons["Cancel"].firstMatch).tap()
        XCTAssertFalse(missionLink.exists)
        ready(approve).tap()
        ready(app.alerts.buttons["plan-consent-confirm"].firstMatch).tap()
        _ = visible(missionLink)
        try capture("ready", "Conversation", "Approve", "Show the linked mission awaiting Start", showing: missionLink)
        ready(composer).tap()
        composer.typeText("Keep this draft")
        visible(missionLink).tap()
        let duration = app.descendants(matching: .any)["run-card-duration"]
        let sessions = app.descendants(matching: .any)["run-card-sessions"]
        let progress = app.descendants(matching: .any)["run-card-progress"]
        try capture("card", "Mission", "Open the approved plan", "Show duration before sessions", showing: duration)
        XCTAssertLessThan(duration.frame.midY, ready(sessions).frame.midY)
        XCTAssertLessThan(sessions.frame.midY, ready(progress).frame.midY)
        ready(app.buttons["Start"]).tap()
        try capture("started", "Mission", "Start the approved plan", "Keep section order while usage updates", showing: app.buttons["Stop"])
        XCTAssertEqual(sessions.value as? String, "1 / 20")
        XCTAssertLessThan(duration.frame.midY, sessions.frame.midY)
        XCTAssertTrue(progress.exists)
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        visible(missionLink).tap()
        try capture("revisited", "Mission", "Reopen the running task", "Use the updated section order", showing: sessions)
        XCTAssertLessThan(sessions.frame.midY, ready(duration).frame.midY)
        XCTAssertFalse(progress.exists)
        _ = ready(button(containing: "Plan spring planting"))
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        try capture("returned", "Conversation", "Back from work", "Keep the unsent draft", showing: work)
        XCTAssertTrue((ready(composer).value as? String)?.contains("Keep this draft") == true)
        ready(work).tap()
        ready(app.buttons["conversation-link"]).tap()
        ready(app.buttons["Link to this conversation"]).tap()
        XCTAssertTrue(app.buttons["conversation-link"].waitForNonExistence(timeout: 10))
        let linked = app.buttons.matching(identifier: "work-linked-item")
        let archivedTask = linked.matching(NSPredicate(format: "label CONTAINS %@", "Build a garden journal")).firstMatch
        try capture("linked", "Work", "Link an earlier project task", "Keep both tasks on this thread", showing: archivedTask)
        XCTAssertEqual(linked.count, 2)
        ready(app.buttons["Done"]).tap()
        let result = visible(app.buttons["conversation-result"])
        try capture("handoff", "Conversation", "Inspect linked result", "Offer one result action", showing: result)
        result.tap()
        let image = visible(app.buttons["evidence-tile-living_eyes_garden.png"])
        try capture("delivery", "Result", "Open result", "Read the recorded preview and any limitations", showing: image)
        XCTAssertTrue(sessions.waitForExistence(timeout: 5) && duration.exists)
        try capture("delivery_facts", "Result", "Check cost", "Show sessions and time below the result",
                    showing: visible(duration))
        ready(app.buttons["result-done"]).tap()
        XCTAssertTrue((ready(composer).value as? String)?.contains("Keep this draft") == true)
        ready(app.buttons["Threads"]).tap()
        let previousThread = ready(button(containing: "Zbuduj aplikację"))
        try capture("chats", "Chats", "Switch conversations", "Compare titles, projects and last activity", showing: previousThread)
        previousThread.tap()
        ready(refused)
        XCTAssertFalse((ready(composer).value as? String)?.contains("Keep this draft") == true)
        ready(app.buttons["Threads"]).tap()
        let search = ready(app.searchFields.firstMatch)
        search.tap()
        search.typeText("spring planting")
        let found = ready(button(containing: "Build an app for spring planting"))
        XCTAssertNotEqual(found.identifier, "search-task")
        try capture("matches", "Search", "Find matching titles", "Show conversations before tasks", showing: found)
        found.tap()
        XCTAssertTrue(app.staticTexts["Draft restored"].waitForExistence(timeout: 10))
        XCTAssertTrue((ready(composer).value as? String)?.contains("Keep this draft") == true)
        _ = visible(missionLink)
        try capture("restored", "Conversation", "Search for the English thread and reopen it",
                    "Restore the unsent draft and its linked work", showing: missionLink)
        ready(app.buttons["Threads"]).tap()
        let quickSearch = ready(app.searchFields.firstMatch)
        quickSearch.tap()
        quickSearch.typeText("Build a garden journal")
        let task = ready(app.buttons["search-task"].firstMatch)
        try capture("search", "Chats", "Look up a task by title", "Show matching tasks on this Mac", showing: task)
        task.tap()
        try capture("legacy", "Mission", "Open a task from an older host", "Keep the original milestone rail",
                    showing: button(containing: "List spring flowers"))
        XCTAssertFalse(duration.exists || sessions.exists || progress.exists)
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        XCTAssertTrue((ready(composer).value as? String)?.contains("Keep this draft") == true)
        // A failed AUTO review may be rewritten as a question before resubmission.
        ready(app.buttons["Threads"]).tap()
        ready(button(containing: "Zbuduj aplikację")).tap()
        ready(refused)
        ready(composer).tap()
        composer.typeText("Review my changes")
        ready(app.buttons["Send message"]).tap()
        wait(for: [expectation(for: NSPredicate(format: "value == %@", "Review my changes"), evaluatedWith: composer)], timeout: 10)
        ready(composer).coordinate(withNormalizedOffset: CGVector(dx: 0.96, dy: 0.5)).tap()
        composer.typeText("?")
        ready(app.buttons["Send message"]).tap()
        wait(for: [expectation(for: NSPredicate(format: "value == %@", "Review my changes?"), evaluatedWith: composer)], timeout: 10)
    }

    func testConversationBrowser() throws {
        let env = ProcessInfo.processInfo.environment
        guard let root = env["NESTRA_JOURNEY_OUT_DIR"] else { throw XCTSkip("Requires simulator journey capture") }
        continueAfterFailure = false
        directory = URL(fileURLWithPath: root).appendingPathComponent("workspace")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        app.launchArguments = ["--demo-preview", "--demo-browser", "--demo-screen", "chat",
                               "--demo-appearance", env["NESTRA_JOURNEY_APPEARANCE"] ?? "dark",
                               "-AppleLanguages", "(pl)", "-AppleLocale", "pl_PL"]
        app.launch()
        let copy = ready(app.buttons["copy-code"])
        try capture("reply", "Conversation", "Read a Swift example", "Keep code legible and selectable", showing: copy)
        XCTAssertEqual(copy.label, "Kopiuj")
        copy.tap()
        XCTAssertTrue(copy.wait(for: \.label, toEqual: "Skopiowano", timeout: 2))
        ready(app.buttons["Threads"]).tap()
        try capture("chats", "Rozmowy", "Open history", "Show conversations and active project",
                    showing: button(containing: "Nawigacja na zegarku"))
        ready(app.buttons["Wszystkie"]).tap()
        ready(app.buttons["Summit Maps"]).tap()
        XCTAssertTrue(button(containing: "Pomysły na weekend").waitForNonExistence(timeout: 3))
        _ = ready(button(containing: "Nawigacja na zegarku"))
        ready(app.buttons["Projekty"]).tap()
        let duplicates = app.buttons.matching(identifier: "Summit Maps")
        try capture("projects", "Projekty", "Switch to projects", "Group same-name projects by Mac",
                    showing: duplicates.firstMatch)
        XCTAssertEqual(duplicates.count, 2)
        XCTAssertEqual(app.buttons.matching(identifier: "Bez projektu").count, 1)
        let addProject = app.buttons["Nowy projekt…"]
        XCTAssertTrue(addProject.exists)
        XCTAssertFalse(addProject.isEnabled)
        ready(app.buttons["Bez projektu"]).tap()
        try capture("choose", "Mac", "Start a general conversation", "Choose the destination before switching",
                    showing: app.buttons["MacBook Pro · Offline"])
        ready(app.buttons["MacBook Pro · Offline"]).tap()
        XCTAssertTrue(app.segmentedControls.firstMatch.waitForNonExistence(timeout: 4))
        ready(app.buttons["conversation-project"]).tap()
        let general = ready(app.buttons["Bez projektu"])
        XCTAssertTrue(general.isSelected)
        XCTAssertEqual(general.value as? String, "MacBook Pro")
        try capture("selected", "Projekty", "Check the selected Mac", "Identify General on the chosen Mac", showing: general)
    }

    func testChatTimeline() throws {
        guard ProcessInfo.processInfo.environment["NESTRA_JOURNEY_CODE_workspace"] != nil else {
            throw XCTSkip("Requires the synthetic workspace server")
        }
        try launch("workspace", polish: true)
        let project = app.buttons["conversation-project"]
        try capture("home", "Chat", "Open chat", "Quick access to projects and chats", showing: project)
        ready(work).tap()
        let filter = app.buttons["work-project-filter"]
        try capture("tasks", "Tasks", "Open tasks", "Lead with decisions, then active work", showing: filter)
        filter.tap()
        let filterSearch = ready(app.searchFields.firstMatch)
        filterSearch.tap()
        filterSearch.typeText("Garden")
        ready(button(containing: "Garden Journal")).tap()
        XCTAssertTrue(ready(filter).value as? String == "Garden Journal · Garden Mac")
        ready(app.navigationBars["Zadania"].buttons.firstMatch).tap()
        ready(project).tap()
        try capture("picker", "Projects", "Choose a project", "One list by Mac and a single general action", showing: app.buttons["Garden Journal"])
        let search = ready(app.searchFields.firstMatch)
        search.tap()
        search.typeText("Garden")
        let garden = ready(app.buttons["Garden Journal"])
        try capture("projects", "Projects", "Search by name", "Show the project and its Mac", showing: garden)
        garden.tap()
        let composer = ready(app.descendants(matching: .any)["agent-composer"])
        composer.tap()
        composer.typeText("Porównaj układy ekranu rozmowy")
        ready(app.buttons["Send message"]).tap()
        let stage = app.staticTexts["Sprawdzam wpływ zmian"].firstMatch
        try capture("progress", "Chat", "Receive 40 heartbeats", "One stage with two model states", showing: stage)
        ready(button(containing: "Wcześniejsze etapy")).tap()
        let previous = app.staticTexts["Zbieram propozycje"].firstMatch
        XCTAssertTrue(ready(app.staticTexts["Porównuję podejścia"].firstMatch).exists)
        try capture("history", "Chat", "Expand earlier steps", "Prior stages only", showing: previous)
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Odbieranie odpowiedzi")).firstMatch.exists)
        XCTAssertEqual(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Neon · w toku")).count, 1)
    }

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
        try capture("review", "Confirm Pairing", "Review Link", "Show read-only code access",
                    showing: app.staticTexts["Inspect project code (read-only)"])
        if !confirm.isHittable {
            app.swipeUp()
            try capture("confirm", "Confirm Pairing", "Scroll to confirm", "Expose confirmation", showing: confirm)
        }
        ready(confirm).tap()
        try capture("paired", "Nestra", "Confirm pairing", "Open chat with a pending decision", showing: resolve)
    }

    func testChatPlanReview() throws {
        try launch("chat_plan_review")
        try capture("home", "Nestra", "Launch paired", "Start a fresh thread", showing: work)
        XCTAssertFalse(button(containing: "Remove attachment").exists)
        work.tap()
        let ideas = app.buttons["Saved Ideas"]
        try capture("work", "Work", "Open Work", "Find saved ideas and runs", showing: ideas)
        ideas.tap()
        ready(app.buttons["Mine"]).tap()
        let explore = app.buttons.matching(NSPredicate(
            format: "label == %@ AND value == %@", "Explore", "Track the first bloom date.")).firstMatch
        try capture("ideas", "Saved Ideas", "Open Saved Ideas", "Offer Explore on a project idea", showing: explore)
        explore.tap()
        let chip = button(containing: "Remove attachment, Track the first bloom date.")
        try capture("explore", "Nestra", "Explore the saved idea", "Show a live turn and Stop", showing: app.buttons["Stop"])
        ready(chip)
        let reply = app.descendants(matching: .any).matching(NSPredicate(
            format: "label CONTAINS %@", "Keep the earliest bloom date")).firstMatch
        try capture("reply", "Nestra", "Wait for the host", "Render the project reply and context chip", showing: reply)
        ready(button(containing: "Mac hosts"))
        let prepare = app.buttons["Prepare plan"]
        ready(app.buttons["Compare approaches"])
        try capture("actions", "Nestra", "Inspect suggestions", "Offer planning and negotiation", showing: prepare)
        prepare.tap()
        let review = app.buttons["Review & Launch"]
        try capture("card", "Nestra", "Tap Prepare plan", "Show the inline plan and execution gate", showing: review)
        XCTAssertTrue(app.buttons["Revise in chat"].exists)
        XCTAssertTrue(app.staticTexts["Ready"].exists)
        review.tap()
        let back = app.navigationBars["Plan Review"].buttons["Done"]
        try capture("plan", "Plan Review", "Review & Launch", "Present milestones and limits", showing: back)
        let approve = app.buttons["plan-approve-launch-button"]
        if !approve.isHittable {
            for index in 1...5 {
                app.swipeUp()
                try capture("checks_\(index)", "Plan Review", "Scroll through checks",
                            "Show criteria and the approval action", showing: back)
                if approve.isHittable { break }
            }
        }
        XCTAssertTrue(app.staticTexts["Acceptance checks"].exists)
        XCTAssertTrue(app.staticTexts["Save a flower and its first bloom date in the garden journal."].exists)
        try capture("approval", "Plan Review", "Inspect approval action", "Leave the draft unapproved", showing: approve)
        back.tap()
        XCTAssertTrue(back.waitForNonExistence(timeout: 5))
        try capture("return_chat", "Nestra", "Dismiss Plan Review", "Restore the inline plan", showing: review)
    }

    func testGeneralPlanRecovery() throws {
        try launch("general_plan_recovery")
        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("Show dates for each flower")
        ready(app.buttons["Send message"]).tap()
        try capture("offer", "General", "Recover after a dropped stream and failed status read",
                    "Display the original offer once", showing: app.buttons["Prepare plan"])
        ready(composer).tap()
        composer.typeText("Tak")
        ready(app.buttons["Send message"]).tap()
        try capture("draft", "General", "Confirm in the original conversation",
                    "Show exactly one unapproved plan", showing: app.buttons["Review & Launch"])
        XCTAssertFalse(app.buttons["Choose project"].exists)
        XCTAssertEqual(app.buttons.matching(identifier: "Review & Launch").count, 1)
        XCTAssertTrue(app.staticTexts["Garden Journal"].exists)
        ready(composer).tap()
        composer.typeText("Show ideas")
        ready(app.buttons["Send message"]).tap()
        let idea = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Track the first bloom date")).firstMatch
        try capture("ideas", "General", "Ask for ideas in chat", "Show the saved idea in the reply", showing: idea)
    }

    func testMissionDetailHosts() throws {
        try launch("mission_detail_hosts")
        try capture("home", "Nestra", "Launch paired", "Show the pending decision", showing: resolve)
        resolve.tap()
        let center = app.buttons["50 / 50"]
        ready(center).tap()
        try capture("split", "Seam Resolve", "Compare 50 / 50", "Show both layouts", showing: center)
        XCTAssertFalse(button(containing: "Approve answer").isEnabled)
        let canvas = app.descendants(matching: .any)["seam-canvas"]
        let handle = canvas.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        handle.press(forDuration: 0.1, thenDragTo: canvas.coordinate(withNormalizedOffset: CGVector(dx: 0.25, dy: 0.5)))
        ready(button(containing: "Approve Timeline"))
        ready(app.buttons["A · Neon"]).tap()
        try capture("gallery", "Seam Resolve", "Inspect A · Neon", "Show gallery impact",
                    showing: button(containing: "Approve Gallery"))
        ready(app.buttons["B · Astra"]).tap()
        try capture("timeline", "Seam Resolve", "Inspect B · Astra", "Show timeline impact",
                    showing: button(containing: "Approve Timeline"))
        ready(app.navigationBars["Resolve"].buttons.firstMatch).tap()
        try capture("return_home", "Nestra", "Back to Nestra", "Leave the decision open", showing: resolve)
        ready(work).tap()
        ready(app.navigationBars["Work"])
        if !mission.isHittable { app.swipeUp() }
        try capture("work", "Work", "Open Work", "Find the garden journal run", showing: mission)
        mission.tap()
        let consult = app.buttons["Consult"]
        try capture("mission", "Mission", "Open mission", "Show activity and controls", showing: consult)
        consult.tap()
        let closeConsult = app.navigationBars["Consult"].buttons["Done"]
        try capture("consult", "Consult", "Tap Consult", "Present the consultation sheet", showing: closeConsult)
        closeConsult.tap()
        let eyes = app.segmentedControls.buttons["Eyes"]
        try capture("return_mission", "Mission", "Close Consult", "Restore the mission", showing: eyes)
        eyes.tap()
        let tile = app.buttons["evidence-tile-living_eyes_garden.png"]
        try capture("eyes", "Living Eyes", "Select Eyes", "Load the evidence tile", showing: tile)
        tile.tap()
        try capture("viewer", "Image viewer", "Open evidence", "Show the full image", showing: app.buttons["Reset zoom"])
        ready(app.navigationBars["Garden"].buttons["Done"]).tap()
        try capture("return_eyes", "Living Eyes", "Close viewer", "Restore evidence", showing: tile)
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        ready(app.navigationBars["Work"].buttons.firstMatch).tap()
        let cluster = button(containing: "Mac hosts")
        try capture("return_nestra", "Nestra", "Back to Nestra", "Restore the Macs toolbar", showing: cluster)
        cluster.tap()
        let done = app.navigationBars["Hosts & Pairing"].buttons["Done"]
        try capture("hosts", "Hosts & Pairing", "Tap Macs", "Present paired hosts", showing: done)
        let standard = app.buttons["authorization-standard"]
        for _ in 0..<4 where !standard.isHittable { app.swipeUp() }
        XCTAssertTrue(ready(standard).isSelected)
        for option in ["strict", "relaxed", "standard"] {
            let choice = app.buttons["authorization-" + option]
            ready(choice).tap()
            XCTAssertTrue(choice.wait(for: \.isSelected, toEqual: true, timeout: 5))
        }
        done.tap()
        try capture("close_hosts", "Nestra", "Close Hosts", "Restore the thread", showing: resolve)
    }

    func testInterventionHistory() throws {
        try launch("intervention_history")
        ready(work).tap()
        ready(app.buttons["Saved Ideas"]).tap()
        let insights = button(containing: "Friction Insights")
        try capture("overview", "Saved Ideas", "Open Saved Ideas", "Find project interventions", showing: insights)
        insights.tap()
        let recent = button(containing: "Recent interventions")
        try capture("report", "Friction Insights", "Expand project insights",
                    "Separate repeat blockers and owner judgment", showing: recent)
        let save = app.buttons["Save as candidate"]
        XCTAssertEqual(app.buttons.matching(identifier: "Save as candidate").count, 1)
        XCTAssertEqual(save.value as? String, "The garden import needs a local calendar.")
        recent.tap()
        let decision = app.descendants(matching: .any).matching(NSPredicate(
            format: "label CONTAINS %@", "Choose planting dates")).firstMatch
        try capture("history", "Recent interventions", "Expand intervention history",
                    "Show reason, session and action without inbox answers", showing: decision)
        ready(app.navigationBars["Recent interventions"].buttons["Done"]).tap()
        if !save.isHittable { app.swipeUp() }
        ready(save).tap()
        let result = app.staticTexts.matching(NSPredicate(
            format: "label == %@ OR label == %@", "Saved to Candidates. No mission started.", "No new candidate to add."
        )).firstMatch
        try capture("saved", "Friction Insights", "Save one candidate",
                    "Show outcome without starting a mission", showing: result)
        if !insights.isHittable { app.swipeDown() }
        ready(insights).tap()
        ready(insights).tap()
        ready(recent)
        XCTAssertFalse(result.exists)
        ready(insights).tap()
        ready(app.buttons["Candidates"]).tap()
        let candidate = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "local calendar")).firstMatch
        try capture("candidate", "Saved Ideas", "Filter to Candidates", "Offer the idea for review", showing: candidate)
    }

    func testNegotiateRecovery() throws {
        try launch("negotiate_recovery")
        try capture("home", "Nestra", "Launch paired", "Start a fresh thread for negotiation", showing: work)
        ready(button(containing: "Project, General")).tap()
        ready(app.buttons["Garden Journal"]).tap()
        ready(button(containing: "Project, Garden Journal"))

        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("$nestra Plan frost alerts for spring seedlings")
        let send = app.buttons["Send message"]
        try capture("compose", "Nestra", "Select Garden Journal and enter $nestra prompt",
                    "Prepare dual-model negotiation turn", showing: send)
        send.tap()

        let resume = app.buttons["Resume negotiation"]
        let solo = app.buttons["Plan without comparing"]
        XCTAssertTrue(resume.waitForExistence(timeout: 20), "Missing Resume negotiation after Astra R1 timeouts")
        if !resume.isHittable { app.swipeUp() }
        ready(resume)
        ready(solo)
        XCTAssertFalse(app.descendants(matching: .any)["draft-failure-banner"].exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Comparison paused")).firstMatch.exists)
        for raw in ["empty_response", "process_error", "budget_exhausted", "partners_unavailable", "missing_binary"] {
            XCTAssertFalse(
                app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", raw)).firstMatch.exists,
                "Raw technical code visible: \(raw)"
            )
        }
        try capture("paused", "Nestra", "Wait for Astra R1 timeout pause",
                    "Show paused summary and Resume negotiation next to SOLO fallback", showing: resume)

        let detailsToggle = app.buttons["negotiate-diagnostics-toggle"].firstMatch
        if detailsToggle.exists && detailsToggle.isHittable {
            detailsToggle.tap()
            let timedOut = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "timed out")).firstMatch
            try capture("diagnostics", "Nestra", "Expand Attempt details",
                        "Show humanized Astra Round 1 timeout attempts without raw codes", showing: timedOut)
        }

        if !resume.isHittable { app.swipeUp() }
        ready(resume).tap()

        let review = app.buttons["Review & Launch"]
        XCTAssertTrue(review.waitForExistence(timeout: 20), "Missing negotiated plan card after Resume negotiation")
        if !review.isHittable { app.swipeUp() }
        ready(review)
        XCTAssertTrue(app.buttons["Revise in chat"].exists)
        XCTAssertTrue(app.staticTexts["Ready"].exists)
        XCTAssertTrue(app.staticTexts["Add frost alerts for spring seedlings"].exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Approved after resume")).firstMatch.exists)
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Prior attempts")).firstMatch.exists)
        XCTAssertFalse(app.descendants(matching: .any)["draft-failure-banner"].exists)
        try capture("resumed_card", "Nestra", "Tap Resume negotiation",
                    "Complete R2 approval with prior attempts and inline plan card", showing: review)

        review.tap()
        let back = app.navigationBars["Plan Review"].buttons["Done"]
        try capture("plan_review", "Plan Review", "Tap Review & Launch",
                    "Inspect negotiated frost alerts plan without approving", showing: back)
        back.tap()
        XCTAssertTrue(back.waitForNonExistence(timeout: 5))
        try capture("return_chat", "Nestra", "Dismiss Plan Review",
                    "Restore chat with negotiated plan card", showing: review)
    }

    func testProjectSetup() throws {
        try launch("project_setup")
        let appearance = ProcessInfo.processInfo.environment["NESTRA_JOURNEY_APPEARANCE"] ?? "light"
        let suffix = appearance == "dark" ? "Dark" : "Light"
        let newProjectName = "Cedar\(suffix)"
        let typedProjectName = "Faktury\(suffix)"

        func tapReachable(_ element: XCUIElement) {
            XCTAssertTrue(element.exists || element.waitForExistence(timeout: 12), "Missing control: \(element)")
            for _ in 0..<3 where !element.isHittable {
                app.swipeUp()
            }
            ready(element).tap()
        }

        try capture("home", "Nestra", "Launch paired", "Start on General chat", showing: work)

        // 1. Browse Mac folders and create a brand new project folder.
        ready(button(containing: "Project, General")).tap()
        ready(app.buttons["New Project…"]).tap()
        let projectsRoot = app.buttons["project-setup-folder-Projects"]
        try capture("browse_roots", "New Project", "Open New Project from project menu",
                    "List named project roots on the Mac", showing: projectsRoot)
        projectsRoot.tap()

        let orchardFolder = app.buttons["project-setup-folder-Projects/Orchard"]
        let nameField = app.textFields["project-setup-name-field"]
        ready(nameField)
        try capture("browse_projects", "New Project", "Open Projects root",
                    "Show existing Orchard subfolder and new project form", showing: orchardFolder)

        nameField.tap()
        nameField.typeText(newProjectName)
        tapReachable(app.buttons["project-setup-preview-create"])

        let confirm = app.buttons["project-setup-confirm-button"]
        let previewFolder = app.descendants(matching: .any)["project-setup-preview-folder"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 12))
        if !confirm.isHittable { app.swipeUp() }
        XCTAssertTrue(app.staticTexts[newProjectName].exists)
        XCTAssertEqual(previewFolder.value as? String, "Projects/\(newProjectName)")
        try capture("preview_new", "Project Preview", "Preview new project folder",
                    "Review logical folder and empty initial commit plan before Face ID", showing: confirm)

        tapReachable(confirm)
        let newProjectMenu = app.buttons.matching(identifier: "conversation-project")
            .matching(NSPredicate(format: "label CONTAINS %@", newProjectName)).firstMatch
        try capture("created_new_chat", "Nestra", "Confirm new project with Face ID",
                    "Switch immediately to a clean new chat for the created project", showing: newProjectMenu)

        // 2. Select an existing folder (Projects/Orchard).
        newProjectMenu.tap()
        ready(app.buttons["New Project…"]).tap()
        ready(app.buttons["project-setup-folder-Projects"]).tap()
        ready(app.buttons["project-setup-folder-Projects/Orchard"]).tap()

        let previewExisting = app.buttons["project-setup-preview-existing"]
        try capture("browse_existing", "New Project", "Navigate to existing Orchard folder",
                    "Offer connecting the existing folder", showing: previewExisting)
        tapReachable(previewExisting)

        XCTAssertTrue(confirm.waitForExistence(timeout: 12))
        XCTAssertEqual(previewFolder.value as? String, "Projects/Orchard")
        try capture("preview_existing", "Project Preview", "Preview existing Orchard folder",
                    "Review existing folder state before Face ID", showing: confirm)
        tapReachable(confirm)

        let orchardMenu = app.buttons.matching(identifier: "conversation-project")
            .matching(NSPredicate(format: "label CONTAINS %@", "Orchard")).firstMatch
        try capture("selected_existing_chat", "Nestra", "Confirm existing Orchard project",
                    "Switch immediately to a clean new chat for Orchard", showing: orchardMenu)

        // 3. Polish typed project setup command via durable chat turn -> auto-preview -> cancel -> reopen -> apply.
        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("Załóż nowy projekt o nazwie \(typedProjectName) w folderze Projects")
        ready(app.buttons["Send message"]).tap()

        XCTAssertTrue(confirm.waitForExistence(timeout: 20), "Expected automatic project setup preview from typed command")
        XCTAssertTrue(app.staticTexts[typedProjectName].exists)
        XCTAssertEqual(previewFolder.value as? String, "Projects/\(typedProjectName)")
        try capture("typed_command_preview", "Podgląd projektu", "Send Polish create-project command in chat",
                    "Automatically present Polish preview without auto-applying", showing: confirm)

        ready(app.buttons["project-setup-cancel-button"]).tap()
        let reopen = app.buttons["reopen-project-setup-button"]
        try capture("cancel_and_reopen", "Nestra", "Cancel preview",
                    "Preserve thread and offer message button to reopen project setup", showing: reopen)
        XCTAssertTrue(orchardMenu.exists)

        tapReachable(reopen)
        XCTAssertTrue(confirm.waitForExistence(timeout: 12))
        tapReachable(confirm)

        let typedProjectMenu = app.buttons.matching(identifier: "conversation-project")
            .matching(NSPredicate(format: "label CONTAINS %@", typedProjectName)).firstMatch
        try capture("typed_command_completed", "Nestra", "Reopen and confirm typed project setup",
                    "Switch immediately to a clean new chat for the newly created project", showing: typedProjectMenu)
        ready(composer).tap()
        composer.typeText("Przygotuj plan dodania listy faktur")
        ready(app.buttons["Send message"]).tap()
        try capture("project_draft", "Nestra", "Ask for an invoice plan without naming the project",
                    "Show an unapproved draft for the new project", showing: app.buttons["Sprawdź i uruchom"])
        XCTAssertTrue(typedProjectMenu.exists)
        XCTAssertTrue(app.staticTexts["Dodaj listę faktur"].exists)
        XCTAssertFalse(app.buttons["Choose project"].exists)

        // A bad location and no name should open the actual picker, without a retry loop.
        ready(composer).tap()
        composer.typeText("Utworz projekt w folderze Unknown")
        ready(app.buttons["Send message"]).tap()
        try capture("unknown_folder", "Nowy projekt", "Request a project in an unknown workspace",
                    "Recover to the workspace picker automatically", showing: projectsRoot)
        XCTAssertFalse(app.buttons["project-setup-retry-button"].exists)
        projectsRoot.tap()
        ready(orchardFolder).tap()
        let label = app.textFields["project-setup-label-field"]
        ready(label).tap()
        label.typeText("Temporary")
        ready(app.buttons["project-setup-up-button"]).tap()
        ready(app.buttons["project-setup-folder-Projects/\(newProjectName)"]).tap()
        XCTAssertNotEqual(ready(label).value as? String, "Temporary")
        try capture("recovered_folder", "Nowy projekt", "Switch from Orchard to another folder",
                    "Discard the previous folder’s display name", showing: previewExisting)
        ready(app.buttons["project-setup-cancel-button"]).tap()
        ready(typedProjectMenu)
    }

    func testSharedFolders() throws {
        try launch("shared_folders")

        func ensureVisible(_ element: XCUIElement, timeout: TimeInterval = 12) {
            XCTAssertTrue(element.exists || element.waitForExistence(timeout: timeout), "Missing control: \(element)")
            for _ in 0..<4 where !element.isHittable {
                app.swipeUp()
            }
        }

        func tapReachable(_ element: XCUIElement, timeout: TimeInterval = 12) {
            ensureVisible(element, timeout: timeout)
            ready(element).tap()
        }

        try capture("home", "Nestra", "Launch paired", "Start on General chat", showing: work)

        // 1. Open Macs → host settings → Shared Folders.
        ready(button(containing: "Mac hosts")).tap()
        tapReachable(button(containing: "Shared Folders"))

        let workSuggestion = app.buttons["shared-folder-suggestion-Work"]
        ensureVisible(workSuggestion)
        XCTAssertTrue(app.descendants(matching: .any)["shared-folder-active-Projects"].exists)
        try capture("settings_initial", "Shared Folders", "Open Macs → Shared Folders",
                    "Show Projects active and Work offered as ~/Work suggestion", showing: workSuggestion)

        // 2. Preview adding Work, verify exact name & location, then cancel without applying.
        tapReachable(workSuggestion)
        let confirm = app.buttons["shared-folders-confirm-button"]
        let previewName = app.descendants(matching: .any)["shared-folders-preview-name"]
        let previewLocation = app.descendants(matching: .any)["shared-folders-preview-location"]
        ensureVisible(confirm)
        XCTAssertEqual(previewName.value as? String, "Work")
        XCTAssertEqual(previewLocation.value as? String, "~/Work")
        try capture("preview_add_cancel", "Share Folder", "Tap Work suggestion",
                    "Show exact name, location and global subfolder notice before Face ID", showing: confirm)

        ready(app.buttons["shared-folders-cancel-button"]).tap()
        ensureVisible(workSuggestion)
        XCTAssertFalse(app.buttons["shared-folder-remove-Work"].exists)

        // A failed refresh must keep the expired ticket disabled and offer another refresh.
        tapReachable(workSuggestion)
        ready(confirm).tap()
        let refreshPreview = button(containing: "Refresh Preview")
        tapReachable(refreshPreview)
        let unavailable = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "drive is connected")).firstMatch
        XCTAssertTrue(unavailable.waitForExistence(timeout: 8))
        XCTAssertFalse(confirm.isEnabled)
        // Cancel the next refresh while it is in flight.
        tapReachable(refreshPreview)
        XCTAssertTrue(app.staticTexts["Refreshing preview…"].waitForExistence(timeout: 2))
        ready(app.buttons["shared-folders-cancel-button"]).tap()
        ready(workSuggestion)
        XCTAssertTrue(app.buttons["shared-folders-refresh-button"].isEnabled)
        XCTAssertTrue(app.buttons["shared-folder-remove-Projects"].isEnabled)
        XCTAssertFalse(app.buttons["shared-folder-remove-Work"].exists)

        // 3. Confirm sharing Work with Face ID.
        tapReachable(workSuggestion)
        ensureVisible(confirm)
        ready(confirm).tap()

        let stopWork = app.buttons["shared-folder-remove-Work"]
        ensureVisible(stopWork)
        try capture("added_in_settings", "Shared Folders", "Confirm sharing Work with Face ID",
                    "List Work as an active shared folder alongside Projects", showing: stopWork)

        // 4. Close Hosts and confirm Work/Sample is immediately visible in the New Project picker.
        ready(app.navigationBars["Shared Folders"].buttons.firstMatch).tap()
        ready(app.navigationBars["Hosts & Pairing"].buttons["Done"]).tap()

        let generalMenu = button(containing: "Project, General")
        ready(generalMenu).tap()
        ready(app.buttons["New Project…"]).tap()

        let workRoot = app.buttons["project-setup-folder-Work"]
        ensureVisible(workRoot)
        XCTAssertTrue(app.buttons["project-setup-manage-shared-folders"].exists)
        try capture("picker_work_root", "New Project", "Open New Project picker",
                    "Show newly shared Work workspace immediately without host restart", showing: workRoot)

        workRoot.tap()
        let sampleFolder = app.buttons["project-setup-folder-Work/Sample"]
        ensureVisible(sampleFolder)
        try capture("picker_work_sample", "New Project", "Open Work in project picker",
                    "Show existing Sample subfolder ready to connect", showing: sampleFolder)
        ready(app.buttons["project-setup-cancel-button"]).tap()
        ready(generalMenu)

        // 5. Stop sharing Work via Polish chat -> auto-open preview -> cancel -> reopen -> confirm.
        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("Przestań udostępniać folder Work")
        ready(app.buttons["Send message"]).tap()

        ensureVisible(confirm, timeout: 20)
        XCTAssertEqual(previewName.value as? String, "Work")
        XCTAssertEqual(previewLocation.value as? String, "~/Work")
        try capture("chat_remove_preview", "Przestań udostępniać", "Send Polish stop-sharing request in chat",
                    "Automatically present Polish removal preview without auto-applying", showing: confirm)

        ready(app.buttons["shared-folders-cancel-button"]).tap()
        let reopen = app.buttons["reopen-shared-folders-button"]
        ensureVisible(reopen)
        XCTAssertTrue(generalMenu.exists)
        let receipt = app.staticTexts["shared-folders-chat-result"]
        XCTAssertFalse(receipt.exists)
        try capture("chat_remove_reopen", "Nestra", "Cancel chat removal preview",
                    "Preserve chat context and offer reopen button on the reply", showing: reopen)

        tapReachable(reopen)
        ensureVisible(confirm)
        ready(confirm).tap()
        XCTAssertTrue(confirm.waitForNonExistence(timeout: 12))
        ready(generalMenu)
        XCTAssertTrue(receipt.waitForExistence(timeout: 8))
        XCTAssertTrue(receipt.label.contains("Work"))
        XCTAssertTrue(ready(reopen).label.contains("Otwórz udostępnione katalogi"))
        try capture("chat_after_remove", "Nestra", "Confirm stopping Work with Face ID",
                    "Confirm the change in General chat and offer to manage folders", showing: reopen)

        // 6. Verify clean removal in Macs → Shared Folders (keeps state clean across appearances).
        ready(button(containing: "Mac hosts")).tap()
        tapReachable(button(containing: "Shared Folders"))
        ensureVisible(workSuggestion)
        XCTAssertFalse(app.buttons["shared-folder-remove-Work"].exists)
        try capture("settings_cleaned", "Shared Folders", "Verify Work stopped in Macs settings",
                    "Restore Projects as active and Work as a suggestion without deleting files",
                    showing: workSuggestion)
        ready(app.navigationBars["Shared Folders"].buttons.firstMatch).tap()
        ready(app.navigationBars["Hosts & Pairing"].buttons["Done"]).tap()
    }

    func testFolderBrowser() throws {
        try launch("folder_browser")

        func ensureVisible(_ element: XCUIElement, timeout: TimeInterval = 12) {
            XCTAssertTrue(element.exists || element.waitForExistence(timeout: timeout), "Missing control: \(element)")
            for _ in 0..<4 where !element.isHittable {
                app.swipeUp()
            }
        }

        func tapReachable(_ element: XCUIElement, timeout: TimeInterval = 12) {
            ensureVisible(element, timeout: timeout)
            ready(element).tap()
        }

        try capture("home", "Nestra", "Launch paired", "Start on General chat", showing: work)

        // 1. Open Mac folder browser via Polish chat command without auto-sharing.
        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("Pokaż foldery na Macu")
        ready(app.buttons["Send message"]).tap()

        let homeEntry = app.buttons["shared-folders-browse-item-~"]
        let drivesEntry = app.buttons["shared-folders-browse-item-/Volumes"]
        ensureVisible(homeEntry, timeout: 20)
        XCTAssertTrue(homeEntry.label.contains("Katalog domowy"))
        XCTAssertTrue(drivesEntry.exists)
        XCTAssertTrue(drivesEntry.label.contains("Dyski"))
        XCTAssertFalse(app.buttons["shared-folders-confirm-button"].exists)
        XCTAssertFalse(app.buttons["shared-folders-browse-share-button"].exists)
        try capture("chat_browser_root", "Foldery na Macu", "Send Polish browse command in chat",
                    "Auto-open Mac folder browser at localized Home and Drives without auto-sharing",
                    showing: homeEntry)

        // Close once and verify the reopen button stays available in conversation with no receipt.
        ready(app.buttons["shared-folders-done-button"]).tap()
        let reopen = app.buttons["reopen-shared-folders-button"]
        ensureVisible(reopen)
        XCTAssertTrue(reopen.label.contains("Przeglądaj foldery na Macu"))
        XCTAssertFalse(app.staticTexts["shared-folders-chat-result"].exists)
        try capture("chat_browser_reopen", "Nestra", "Close folder browser without sharing",
                    "Keep General chat and offer reopen button to browse Mac folders", showing: reopen)

        // 2. Reopen browser and navigate down: "" -> ~ -> ~/Studio -> ~/Studio/Clients -> ~/Studio/Clients/Sample.
        tapReachable(reopen)
        tapReachable(homeEntry)
        let studioEntry = app.buttons["shared-folders-browse-item-~/Studio"]
        ensureVisible(studioEntry)
        XCTAssertFalse(app.buttons["shared-folders-browse-share-button"].exists)

        tapReachable(studioEntry)
        let clientsEntry = app.buttons["shared-folders-browse-item-~/Studio/Clients"]
        ensureVisible(clientsEntry)

        tapReachable(clientsEntry)
        let sampleEntry = app.buttons["shared-folders-browse-item-~/Studio/Clients/Sample"]
        ensureVisible(sampleEntry)

        tapReachable(sampleEntry)
        let emptyLeaf = app.descendants(matching: .any)["shared-folders-browse-empty"]
        ensureVisible(emptyLeaf)
        try capture("browser_deep_sample", "Sample", "Navigate down to Studio/Clients/Sample",
                    "Show empty subfolder state with Back navigation", showing: emptyLeaf)

        // 3. Navigate back to ~/Studio/Clients and preview sharing, then cancel back to browser.
        ready(app.buttons["shared-folders-browse-back-button"]).tap()
        let shareThisFolder = app.buttons["shared-folders-browse-share-button"]
        ensureVisible(shareThisFolder)
        XCTAssertTrue(sampleEntry.exists)
        try capture("browser_clients", "Clients", "Navigate back to Studio/Clients",
                    "Offer Share This Folder on ~/Studio/Clients alongside Sample subfolder",
                    showing: shareThisFolder)

        tapReachable(shareThisFolder)
        let confirm = app.buttons["shared-folders-confirm-button"]
        let previewName = app.descendants(matching: .any)["shared-folders-preview-name"]
        let previewLocation = app.descendants(matching: .any)["shared-folders-preview-location"]
        ensureVisible(confirm)
        XCTAssertEqual(previewName.value as? String, "Clients")
        XCTAssertEqual(previewLocation.value as? String, "~/Studio/Clients")
        try capture("preview_cancel", "Udostępnij katalog", "Tap Share This Folder",
                    "Show Polish preview with exact name and ~/Studio/Clients before Face ID",
                    showing: confirm)

        ready(app.buttons["shared-folders-cancel-button"]).tap()
        ensureVisible(shareThisFolder)
        XCTAssertTrue(sampleEntry.exists)
        XCTAssertFalse(confirm.exists)

        // 4. Confirm sharing ~/Studio/Clients with Face ID.
        tapReachable(shareThisFolder)
        ensureVisible(confirm)
        ready(confirm).tap()
        XCTAssertTrue(confirm.waitForNonExistence(timeout: 12))

        let generalMenu = button(containing: "Project, General")
        ready(generalMenu)
        let receipt = app.staticTexts["shared-folders-chat-result"]
        XCTAssertTrue(receipt.waitForExistence(timeout: 8))
        XCTAssertTrue(receipt.label.contains("Clients"))
        try capture("chat_confirmed", "Nestra", "Confirm sharing Clients with Face ID",
                    "Return to General chat with confirmation receipt for Clients", showing: receipt)

        // 5. Verify Clients and Clients/Sample immediately appear in the project picker.
        ready(generalMenu).tap()
        ready(app.buttons["New Project…"]).tap()

        let clientsRoot = app.buttons["project-setup-folder-Clients"]
        ensureVisible(clientsRoot)
        try capture("picker_clients_root", "Nowy projekt", "Open New Project picker",
                    "Show newly shared Clients workspace immediately", showing: clientsRoot)

        tapReachable(clientsRoot)
        let sampleProject = app.buttons["project-setup-folder-Clients/Sample"]
        ensureVisible(sampleProject)
        try capture("picker_clients_sample", "Nowy projekt", "Open Clients in project picker",
                    "Show Sample subfolder ready to connect", showing: sampleProject)

        // 6. Return to picker roots, open Shared Folders, verify prominent browser CTA, and remove Clients.
        ready(app.buttons["project-setup-up-button"]).tap()
        tapReachable(app.buttons["project-setup-manage-shared-folders"])

        let stopClients = app.buttons["shared-folder-remove-Clients"]
        ensureVisible(stopClients)
        XCTAssertTrue(app.buttons["shared-folders-browse-button"].exists)
        tapReachable(stopClients)
        ensureVisible(confirm)
        XCTAssertEqual(previewName.value as? String, "Clients")
        XCTAssertEqual(previewLocation.value as? String, "~/Studio/Clients")
        ready(confirm).tap()

        XCTAssertTrue(stopClients.waitForNonExistence(timeout: 12))
        let browseCta = app.buttons["shared-folders-browse-button"]
        ensureVisible(browseCta)
        try capture("restored_shared_folders", "Udostępnione katalogi", "Stop sharing Clients to restore state",
                    "Remove Clients without deleting files and keep Browse Mac Folders prominent",
                    showing: browseCta)

        ready(app.buttons["shared-folders-done-button"]).tap()
        ready(app.buttons["project-setup-cancel-button"]).tap()
        ready(generalMenu)
    }

    func testHillClimb() throws {
        try launch("hill_climb")

        func ensureVisible(_ element: XCUIElement, timeout: TimeInterval = 12) {
            XCTAssertTrue(element.exists || element.waitForExistence(timeout: timeout), "Missing control: \(element)")
            if element.identifier == "plan-approve-launch-button" {
                for _ in 0..<10 where !element.isHittable { app.swipeUp() }
                return
            }
            // Static text and chart groups have no activation point. Scroll until their
            // content is visible between the navigation bar and bottom safe area.
            let viewport = app.frame.insetBy(dx: 0, dy: app.frame.height * (element.elementType == .button ? 0.055 : 0.14))
            for _ in 0..<12 {
                let frame = element.frame
                let visible = frame.intersection(viewport)
                if !visible.isEmpty, visible.height >= min(frame.height, viewport.height) * 0.65,
                   element.elementType != .button || element.isHittable {
                    return
                }
                if frame.midY < viewport.midY { app.swipeDown(velocity: .slow) }
                else { app.swipeUp(velocity: .slow) }
            }
            XCTFail("Could not bring into view: \(element.identifier)")
        }

        func tapReachable(_ element: XCUIElement, timeout: TimeInterval = 12) {
            ensureVisible(element, timeout: timeout)
            ready(element).tap()
        }

        func tapTrialChip(_ number: Int) {
            let chip = app.buttons["climb-trial-button-\(number)"]
            let strip = app.descendants(matching: .any)["climb-trial-strip"]
            ensureVisible(strip)
            for _ in 0..<4 {
                if chip.exists && chip.isHittable { break }
                strip.swipeLeft()
            }
            if !chip.exists || !chip.isHittable {
                for _ in 0..<4 {
                    if chip.exists && chip.isHittable { break }
                    strip.swipeRight()
                }
            }
            ready(chip).tap()
        }

        try capture("home", "Nestra", "Launch paired", "Start on General chat", showing: work)

        // 1. Select Garden Journal and send the Polish hill-climbing prompt.
        ready(button(containing: "Project, General")).tap()
        ready(app.buttons["Garden Journal"]).tap()
        ready(button(containing: "Project, Garden Journal"))

        let composer = app.descendants(matching: .any)["agent-composer"]
        ready(composer).tap()
        composer.typeText("Przyspiesz otwieranie czatu do 200 ms przez 30 minut")
        let send = app.buttons["Send message"]
        try capture("compose", "Garden Journal", "Select Garden Journal and enter Polish optimization prompt",
                    "Prepare selected-project hill climbing request", showing: send)
        send.tap()

        // 2. Verify native Polish climb card (`Optymalizacja`) in chat.
        let reviewClimb = app.buttons["climb-review-launch-button"]
        ensureVisible(reviewClimb, timeout: 20)
        XCTAssertTrue(app.buttons["climb-revise-chat-button"].exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Optymalizacja")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "200 ms")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "30 min")).firstMatch.exists)
        try capture("draft_card", "Garden Journal", "Wait for climb card",
                    "Render native Polish Optymalizacja card with target, bounds, and guards", showing: reviewClimb)

        // 3. Review explicit hill-climb contract agreement before Face ID approval.
        tapReachable(reviewClimb)
        let approveLaunch = app.buttons["plan-approve-launch-button"]
        let agreement = app.descendants(matching: .any)["climb-agreement-card"]
        XCTAssertTrue(agreement.waitForExistence(timeout: 12))
        XCTAssertTrue(app.descendants(matching: .any)["climb-context-policy-row"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["climb-review-policy-row"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["climb-review-policy-note"].exists)
        try capture("agreement", "Przegląd optymalizacji", "Tap Sprawdź i uruchom",
                    "Present immutable objective contract, context policy, evidence review policy, guards, and bounds", showing: agreement)

        tapReachable(approveLaunch)
        ready(app.alerts.buttons["plan-consent-confirm"].firstMatch).tap()

        // 4. Inspect live interactive detail Swift Chart, missing-metric band, trial inspector, and denominators.
        let chart = app.descendants(matching: .any)["climb-detail-chart"]
        XCTAssertTrue(chart.waitForExistence(timeout: 15), "Expected live Swift Chart on climb Mission detail")
        XCTAssertTrue(app.descendants(matching: .any)["climb-headline-metric"].exists)
        let activity = app.descendants(matching: .any)["climb-worker-activity"].firstMatch
        try capture("agent_activity", "Mission · Wykres", "Inspect activity before the proposal arrives",
                    "Display the active author, stage and time since last signal", showing: activity)
        ensureVisible(chart)
        try capture("live_chart", "Mission · Wykres", "Approve & launch with mock Face ID",
                    "Show live Swift Chart with step line, target rule, and author marks", showing: chart)

        // Select trial #4 (infra / missing metric) to confirm missing metrics are separated and explained.
        let trial4 = app.buttons["climb-trial-button-4"]
        tapReachable(trial4)
        let inspector = app.descendants(matching: .any)["climb-trial-inspector"]
        XCTAssertTrue(inspector.exists)
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "brak pomiaru")).firstMatch.exists)
        try capture("missing_metric_trial", "Mission · Wykres", "Select trial #4 (infra failure)",
                    "Display missing metric band and Awaria środowiska without plotting 0", showing: inspector)

        // Inspect trial #6 (blocked by host-reproduced veto with PL/EN public catalog counterexamples)
        // and follow its repair link to trial #7 (corrective attempt accepted by opposite reviewer).
        tapTrialChip(6)
        let trialEvidence = app.descendants(matching: .any)["climb-trial-review-evidence"]
        XCTAssertTrue(trialEvidence.waitForExistence(timeout: 8))
        let evidenceBadge = app.descendants(matching: .any)["climb-trial-review-evidence-badge"]
        XCTAssertTrue(evidenceBadge.exists)
        XCTAssertTrue(evidenceBadge.label.contains("Potwierdzony"))
        XCTAssertTrue(app.descendants(matching: .any)["climb-trial-review-case-folder-sort-pl"].exists)
        let lostCommand = app.descendants(matching: .any)["climb-trial-review-case-cmd-show-projekty"]
        XCTAssertTrue(lostCommand.exists)
        XCTAssertTrue(lostCommand.label.contains("lista projektów"))
        let moreExamples = app.descendants(matching: .any)["climb-more-cases-folder-sort-pl"].firstMatch
        tapReachable(moreExamples)
        XCTAssertTrue(app.descendants(matching: .any)["climb-trial-review-case-folder-sort"].waitForExistence(timeout: 4))
        tapReachable(moreExamples)
        let repairedByLink = app.buttons["climb-trial-repaired-by-link"]
        XCTAssertTrue(repairedByLink.exists)
        ensureVisible(trialEvidence)
        try capture("blocked_review_evidence", "Mission · Wykres", "Select trial #6 (reproduced reviewer veto)",
                    "Display host-reproduced PL/EN catalog counterexamples, verdict, and corrective repair link", showing: trialEvidence)

        tapReachable(repairedByLink)
        let repairLink = app.descendants(matching: .any)["climb-trial-repair-link"]
        XCTAssertTrue(repairLink.waitForExistence(timeout: 8))
        XCTAssertTrue(repairLink.label.contains("#6"))
        XCTAssertTrue(evidenceBadge.label.contains("Kontrola zaliczona"))
        ensureVisible(trialEvidence)
        try capture("repaired_trial_outcome", "Mission · Wykres", "Follow repair link to trial #7",
                    "Show corrective attempt lineage, full regression pass, and opposite-model approval", showing: trialEvidence)

        // Highlight Astra, switch X-axis to Time and back to Trial, and expand accessible table.
        tapReachable(app.buttons["climb-filter-astra"])
        let axisTime = app.segmentedControls["climb-axis-picker"].buttons["Czas"]
        // The translucent navigation bar can cover an otherwise hittable segment.
        if !axisTime.isHittable || axisTime.frame.midY < app.frame.height * 0.18 {
            app.swipeDown(velocity: .slow)
        }
        ready(axisTime).tap()
        XCTAssertTrue(axisTime.wait(for: \.isSelected, toEqual: true, timeout: 3))
        try capture("chart_time_astra", "Mission · Wykres", "Filter Astra and switch X-axis to Time",
                    "Highlight Astra trials while preserving full mission step history", showing: chart)
        let axisTrial = app.segmentedControls["climb-axis-picker"].buttons["Próba"]
        ready(axisTrial).tap()
        XCTAssertTrue(axisTrial.wait(for: \.isSelected, toEqual: true, timeout: 3))
        tapReachable(app.buttons["climb-filter-all"])

        // Verify 0.27 app performance drill-down, p50/p95 breakdown, phases, and regression guards.
        let trialPerf = app.descendants(matching: .any)["climb-trial-app-performance"]
        ensureVisible(trialPerf)
        let appPerfCard = app.descendants(matching: .any)["climb-app-performance-card"]
        ensureVisible(appPerfCard)
        XCTAssertTrue(app.descendants(matching: .any)["climb-app-performance-phases"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["climb-app-performance-guards"].exists)
        try capture("app_performance", "Mission · Wykres", "Inspect app performance p50/p95 and phases",
                    "Show native PL p50/p95 metrics, phase breakdown, memory/hitches, guards, and Mac sandbox and unverified device status",
                    showing: appPerfCard)

        // Verify 0.28 quality vs token cost chart, missing telemetry coverage, no savings claims, and role breakdown.
        let efficiencyCard = app.descendants(matching: .any)["climb-efficiency-card"]
        ensureVisible(efficiencyCard)
        XCTAssertTrue(app.descendants(matching: .any)["climb-efficiency-coverage-notice"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["climb-efficiency-chart"].exists)
        let efficiencyRoles = app.descendants(matching: .any)["climb-efficiency-roles"]
        ensureVisible(efficiencyRoles)
        try capture("efficiency_chart", "Mission · Wykres", "Inspect quality vs token cost and role breakdown",
                    "Show PL quality vs token cost scatter chart, missing coverage notice without savings claims, and role breakdown",
                    showing: efficiencyRoles)

        let agentsCard = app.descendants(matching: .any)["climb-agents-card"]
        ensureVisible(agentsCard)
        try capture("agent_contributions", "Mission · Wykres", "Scroll to agent contributions",
                    "Show agent gains, resolved denominators, lab errors, and non-winner disclaimer", showing: agentsCard)

        let historyToggle = app.buttons["climb-history-table-toggle"]
        tapReachable(historyToggle)
        try capture("accessible_table", "Mission · Wykres", "Expand accessible trial table",
                    "Expose full tabular trial history without color reliance", showing: historyToggle)

        // Verify 0.33 mission-wide review evidence summary (unconfirmed veto, guard rejection after approval,
        // host-reproduced counterexamples, and bounded corrective repair).
        let reviewEvidenceCard = app.descendants(matching: .any)["climb-review-evidence-card"]
        ensureVisible(reviewEvidenceCard)
        let check2 = app.descendants(matching: .any)["climb-review-check-2"]
        let check3 = app.descendants(matching: .any)["climb-review-check-3"]
        let check6 = app.descendants(matching: .any)["climb-review-check-6"]
        let check7 = app.descendants(matching: .any)["climb-review-check-7"]
        XCTAssertTrue(check2.exists && check2.label.contains("Niepotwierdzone"))
        XCTAssertTrue(check3.exists && check3.label.contains("kontrola hosta"))
        XCTAssertTrue(check6.exists && check6.label.contains("Potwierdzony"))
        XCTAssertTrue(check7.exists && check7.label.contains("#6"))
        try capture("review_evidence_summary", "Mission · Wykres", "Inspect mission review evidence and repairs",
                    "Distinguish unconfirmed vetoes, host guard rejections, reproduced counterexamples, and bounded repairs",
                    showing: reviewEvidenceCard)

        // 5. Exercise explicit owner controls: Pause -> Resume -> Finish & Verify -> Keep Branch.
        let pauseBtn = app.buttons["climb-action-pause"]
        tapReachable(pauseBtn)
        let confirmPause = app.buttons["Potwierdź wstrzymanie"]
        ensureVisible(confirmPause)
        try capture("confirm_pause", "Mission · Wykres", "Tap Wstrzymaj",
                    "Require explicit confirmation before pause", showing: confirmPause)
        confirmPause.tap()

        let resumeBtn = app.buttons["climb-action-resume"]
        ensureVisible(resumeBtn, timeout: 15)
        try capture("paused_state", "Mission · Wykres", "Confirm Pause",
                    "Transition mission to PAUSED and expose Resume control", showing: resumeBtn)

        tapReachable(resumeBtn)
        ready(app.buttons["Potwierdź wznowienie"]).tap()
        let finishBtn = app.buttons["climb-action-finish"]
        tapReachable(finishBtn)
        let confirmFinish = app.buttons["Zakończ z Face ID"]
        ensureVisible(confirmFinish)
        confirmFinish.tap()

        let review = app.descendants(matching: .any)["climb-cross-review"]
        ensureVisible(review)
        XCTAssertTrue(review.label.contains("Nie potwierdzono"))
        try capture("review_separation", "Mission · Wykres", "Inspect cumulative review",
                    "Disclose shared authorship despite approval", showing: review)
        let keepBtn = app.buttons["climb-action-keep"]
        ensureVisible(keepBtn, timeout: 15)
        XCTAssertTrue(app.buttons["climb-action-discard"].exists)
        try capture("verified_finish", "Mission · Wykres", "Confirm Finish & Verify with Face ID",
                    "Show holdout-verified target confirmation and Keep/Discard controls", showing: keepBtn)

        tapReachable(keepBtn)
        let confirmKeep = app.buttons["Zachowaj z Face ID"]
        ensureVisible(confirmKeep)
        confirmKeep.tap()

        let actionNotice = app.staticTexts["climb-action-notice"]
        ensureVisible(actionNotice, timeout: 15)
        try capture("kept_branch", "Mission · Wykres", "Confirm Keep Branch with Face ID",
                    "Record owner decision without auto-merging or deleting files", showing: actionNotice)

        // 6. Navigate back to Garden Journal chat and verify live inline Swift Chart card.
        ready(app.navigationBars["Mission"].buttons.firstMatch).tap()
        let doneBtn = app.buttons["plan-review-done-button"]
        ready(doneBtn).tap()
        let inlineCard = app.descendants(matching: .any)["climb-inline-live-card"]
        ensureVisible(inlineCard, timeout: 15)
        let holdout = app.staticTexts["climb-inline-holdout"]
        XCTAssertTrue(holdout.waitForExistence(timeout: 8))
        XCTAssertTrue(holdout.label.contains("197"))
        try capture("inline_chat_card", "Garden Journal", "Return to Garden Journal chat",
                    "Display live inline climb card with Swift Chart in the conversation", showing: inlineCard)
    }

    func testAutonomousDelivery() throws {
        try launch("autonomous_delivery")

        func ensureVisible(_ element: XCUIElement, timeout: TimeInterval = 12) {
            XCTAssertTrue(element.exists || element.waitForExistence(timeout: timeout), "Missing control: \(element)")
            let viewport = app.frame.insetBy(dx: 0, dy: app.frame.height * 0.12)
            for _ in 0..<10 {
                let frame = element.frame
                let visible = frame.intersection(viewport)
                if !visible.isEmpty, visible.height >= min(frame.height, viewport.height) * 0.6 {
                    return
                }
                if frame.midY < viewport.midY { app.swipeDown(velocity: .slow) }
                else { app.swipeUp(velocity: .slow) }
            }
        }

        try capture("home", "Nestra", "Launch paired", "Start on General chat", showing: work)
        ready(work).tap()
        ready(app.navigationBars["Work"])

        let pipelineMission = button(containing: "Przyspiesz otwieranie czatu")
        ensureVisible(pipelineMission)
        try capture("work_list", "Work", "Open Work", "List autonomous delivery mission", showing: pipelineMission)
        pipelineMission.tap()

        let card = app.descendants(matching: .any)["pipeline-mission-card"]
        XCTAssertTrue(card.waitForExistence(timeout: 15), "Expected single mission outcome card on ProjectDetailView")
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-phase-badge"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-criteria-list"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-budget-row"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-telemetry-row"].exists)
        try capture("mission_outcome_card", "Mission", "Open autonomous mission detail",
                    "Render Polish/English single mission outcome card with phase, criteria, budget, and telemetry coverage",
                    showing: card)

        // Wait for live SSE `event: pipeline` refresh updating phase, delivery evidence, blocking decision, and disconnected T3 banner.
        let blockingDecision = app.descendants(matching: .any)["pipeline-blocking-decision"]
        ensureVisible(blockingDecision, timeout: 15)
        try capture("blocking_decision", "Mission", "Receive live v0.30 pipeline SSE update",
                    "Show Mac-only blocking delivery decision and single unlocking step",
                    showing: blockingDecision)

        let deliverySection = app.descendants(matching: .any)["pipeline-delivery-section"]
        ensureVisible(deliverySection)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-partial-delivery-banner"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-delivery-link-open_pr"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-delivery-unsafe-testflight_group"].exists)
        XCTAssertFalse(app.links["pipeline-delivery-link-testflight_group"].exists)
        try capture("delivery_evidence", "Mission", "Inspect external delivery evidence",
                    "Show partial delivery banner, safe HTTPS PR link, intermediate Apple upload, and blocked unsafe URL",
                    showing: deliverySection)

        let t3Disconnected = app.descendants(matching: .any)["pipeline-t3-disconnected-banner"]
        ensureVisible(t3Disconnected, timeout: 15)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-t3-activity"].exists)
        XCTAssertTrue(app.descendants(matching: .any)["pipeline-mac-permissions-note"].exists)
        try capture("t3_live_sse_update", "Mission", "Inspect T3 read-only status",
                    "Show T3 read-only freshness and disconnected notice without cancelling agent",
                    showing: t3Disconnected)

        // Verify v0.31 device evidence, bounded queue, and policy learning sections.
        let deviceEvidence = app.descendants(matching: .any)["pipeline-device-evidence"]
        ensureVisible(deviceEvidence)
        let queueSection = app.descendants(matching: .any)["pipeline-queue-section"]
        ensureVisible(queueSection)
        let learningSection = app.descendants(matching: .any)["pipeline-learning-section"]
        ensureVisible(learningSection)
        try capture("queue_learning_device", "Mission", "Inspect v0.31 queue, learning, and device evidence",
                    "Show bounded queue progress, 240/300 policy learning gate, and unverified device evidence",
                    showing: learningSection)

        // Open explicit offline Performance Export and verify simulator/synthetic separation.
        let perfExportBtn = app.buttons["pipeline-open-perf-export-button"]
        ensureVisible(perfExportBtn)
        ready(perfExportBtn).tap()
        let provenanceCard = app.descendants(matching: .any)["perf-export-provenance-card"]
        XCTAssertTrue(provenanceCard.waitForExistence(timeout: 12))
        XCTAssertTrue(app.descendants(matching: .any)["perf-export-separation-notice"].exists)
        XCTAssertTrue(app.textFields["perf-first-pair"].exists)
        try capture("offline_perf_metadata", "Eksport pomiarów", "Inspect source and pairing controls",
                    "Display source, AB or BA, and the first pair number", showing: provenanceCard)
        let physicalExportBtn = app.buttons["perf-export-physical-button"]
        ensureVisible(physicalExportBtn)
        XCTAssertFalse(physicalExportBtn.isEnabled, "Physical Release export must be disabled on Simulator/Debug/synthetic runs")
        XCTAssertTrue(app.descendants(matching: .any)["perf-export-physical-locked-note"].exists)
        try capture("offline_perf_export", "Eksport pomiarów", "Open Offline Performance Export",
                    "Show strict simulator/Debug separation and locked Physical Release JSONL export",
                    showing: app.descendants(matching: .any)["perf-export-physical-locked-note"])
        ready(app.buttons["pipeline-close-perf-export"]).tap()

        // Verify quick link jumps to Diff studio panel.
        let diffLink = app.buttons["pipeline-link-diff"]
        ensureVisible(diffLink)
        ready(diffLink).tap()
        let diffFile = app.buttons["ChatView.swift"]
        ensureVisible(diffFile)
        try capture("linked_diff", "Mission · Diff", "Tap Diff link on mission card",
                    "Jump directly to mission changes panel", showing: diffFile)

        app.navigationBars.buttons.firstMatch.tap()
        let observer = button(containing: "Wydanie Nestry")
        ensureVisible(observer)
        ready(observer).tap()
        let count = app.staticTexts["4 z 5"]
        ready(count)
        XCTAssertTrue(app.staticTexts["Sprawdzam poprawkę Neona po wecie Astry."].exists)
        XCTAssertTrue(app.staticTexts["Ponowna recenzja i test końcowy."].exists)
        XCTAssertFalse(app.buttons["Consult"].exists)
        XCTAssertFalse(app.buttons["Resume"].exists)
        try capture("observer_progress", "T3", "Open a live T3 observer after SSE update",
                    "Show task, stage, result and plan without mission controls", showing: count)

        app.navigationBars.buttons.firstMatch.tap()
        let stale = button(containing: "dostawa aplikacji")
        ensureVisible(stale)
        ready(stale).tap()
        let offline = app.staticTexts["To ostatni znany stan. Praca na Macu może nadal trwać."]
        ready(offline)
        XCTAssertFalse(app.staticTexts["4 z 5"].exists)
        XCTAssertFalse(app.staticTexts["Sprawdzam poprawkę Neona po wecie Astry."].exists)
        XCTAssertFalse(app.buttons["Consult"].exists)
        try capture("observer_offline", "T3", "Open a disconnected observer without a report",
                    "Disclose stale state and keep the previous task private", showing: offline)
    }
}
