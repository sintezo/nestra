#if NESTRA_DIRECT && !NESTRA_SANDBOX
import SwiftUI

@MainActor
struct RestartSystem {
    var uptime = { ProcessInfo.processInfo.systemUptime }
    var now = { Date() }
    var build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String
    var invisible: @MainActor (NSWindow?) -> Bool = RestartSystem.invisible
    var canRestore: @MainActor (NSWindow) -> Bool = { window in
        window.isKeyWindow && !NSApp.isHidden && NSApp.isActive
    }
    var terminate: @MainActor () -> Void = { NSApp.terminate(nil) }
    var prepare: @MainActor (String) -> Bool = HiddenLaunch.prepare

    static func invisible(_ window: NSWindow?) -> Bool {
        guard let app = NSApp, let window, app.windows.contains(window), !window.styleMask.contains(.fullScreen),
              !window.isKeyWindow, (!window.isVisible || window.isMiniaturized), !window.occlusionState.contains(.visible) else { return false }
        let other = app.windows.contains { $0 !== window && !$0.isMiniaturized && ($0.isVisible || $0.isKeyWindow) }
        return InvisibleInterval.invisible(hidden: app.isHidden, active: app.isActive,
            mainMinimized: window.isMiniaturized, visibleOtherWindow: other)
    }
}

struct InvisibleInterval {
    private var since: TimeInterval?
    static let cooldown: TimeInterval = 3 * 60 * 60

    static func invisible(hidden: Bool, active: Bool, mainMinimized: Bool?, visibleOtherWindow: Bool) -> Bool {
        guard let mainMinimized, !active, !visibleOtherWindow else { return false }
        return hidden || mainMinimized
    }

    mutating func reset() { since = nil }

    mutating func ready(safe: Bool, uptime: TimeInterval, now: Date, last: Date?) -> Bool {
        guard safe else { reset(); return false }
        guard let since, uptime >= since else { self.since = uptime; return false }
        return uptime - since >= 90 && (last.map { now.timeIntervalSince($0) >= Self.cooldown } ?? true)
    }
}

// One-shot view state. Content stays in the existing protected continuity store.
// A changed host identity, project registration, permissions or draft invalidates
// the corresponding position. Never send a message or replay an action here.
struct RestartViewState: Codable {
    static let key = "updates.viewState"
    let build: String
    let frame: NSRect
    let sidebar: Bool
    let work: Bool
    let scope: String
    let draftDigest: String
    let selection: NSRange?
    let scrollY: CGFloat?

    @MainActor init?(app: Desktop, build: String, window: NSWindow, scroll: NSScrollView?) {
        self.build = build
        frame = window.frame
        sidebar = app.showSidebar
        work = app.showWork
        scope = app.draftKey.digest
        let draft = app.draft()
        draftDigest = draft.digest
        if let editor = window.firstResponder as? NSTextView {
            guard !editor.hasMarkedText() else { return nil }
            selection = editor.string == draft.text && editor.selectedRanges.count == 1 ? editor.selectedRange() : nil
        } else {
            selection = nil
        }
        // Keep normal tail-following behavior if the reader was already there.
        if let scroll, let document = scroll.documentView, document.isFlipped,
           document.bounds.maxY - scroll.documentVisibleRect.maxY > 2 {
            scrollY = scroll.documentVisibleRect.minY
        } else {
            scrollY = nil
        }
    }

    func save(_ defaults: UserDefaults) -> Bool {
        guard let data = try? JSONEncoder().encode(self) else { return false }
        defaults.set(data, forKey: Self.key)
        return defaults.synchronize() && defaults.data(forKey: Self.key) == data
    }

    static func take(_ defaults: UserDefaults, build: String?) -> Self? {
        defer { defaults.removeObject(forKey: key) }
        guard let data = defaults.data(forKey: key), let state = try? JSONDecoder().decode(Self.self, from: data),
              state.build == build else { return nil }
        return state
    }

    @MainActor func restorePosition(app: Desktop, window: NSWindow, scroll: NSScrollView?) {
        guard app.sheet == nil, scope == app.draftKey.digest else { return }
        if let scrollY, let scroll, let document = scroll.documentView, document.isFlipped {
            let maxY = max(0, document.bounds.height - scroll.documentVisibleRect.height)
            scroll.contentView.scroll(to: NSPoint(x: 0, y: min(maxY, max(0, scrollY))))
            scroll.reflectScrolledClipView(scroll.contentView)
        }
        guard let selection, app.draft().digest == draftDigest,
              let editor = window.firstResponder as? NSTextView,
              !editor.hasMarkedText(), editor.string == app.draft().text,
              Range(selection, in: editor.string) != nil else { return }
        editor.setSelectedRange(selection)
        editor.scrollRangeToVisible(selection)
    }
}

// Track the actual desktop even when NSApp.keyWindow and mainWindow are nil.
struct RestartProbe: NSViewRepresentable {
    let attach: (NSView) -> Void
    final class Probe: NSView {
        var attach: ((NSView) -> Void)?
        override func viewDidMoveToWindow() {
            if window != nil { attach?(self) }
        }
    }
    func makeNSView(context: Context) -> Probe {
        let view = Probe()
        view.attach = attach
        return view
    }
    func updateNSView(_ nsView: Probe, context: Context) {}
}
#endif
