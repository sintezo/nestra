import SwiftUI
import UIKit

enum NestraTheme {
    private static func adaptive(dark: Int, light: Int) -> Color {
        Color(uiColor: UIColor { traits in
            UIColor(cgColor: NestraNexus.rgb(traits.userInterfaceStyle == .dark ? dark : light))
        })
    }

    static let canvas = adaptive(dark: 0x0F1012, light: 0xF6F4EF)
    static let surface = adaptive(dark: 0x181A1E, light: 0xFFFFFF)
    static let secondarySurface = adaptive(dark: 0x22252B, light: 0xEDEAE2)
    static let hairline = adaptive(dark: 0x2B2E36, light: 0xDCD8CE)
    static let ink = adaptive(dark: 0xF3F1EC, light: 0x161513)
    static let muted = adaptive(dark: 0xA3A098, light: 0x5A5750)
    static let neon = adaptive(dark: 0x6EA8FF, light: 0x155EEF)
    static let astra = adaptive(dark: 0xF2935C, light: 0xB94A12)
    static let cyan = neon
    static let amber = adaptive(dark: 0xF5B74F, light: 0x9A5300)
    static let emerald = adaptive(dark: 0x55C595, light: 0x1F6F54)
    static let rose = adaptive(dark: 0xFF8594, light: 0xB4233C)
    static let actionFill = ink
    static let onAction = adaptive(dark: 0x0F1012, light: 0xFAF9F6)
    static let onSignal = adaptive(dark: 0x0F1012, light: 0xFFFFFF)

    enum Typography {
        static let display = Font.system(.largeTitle, design: .rounded, weight: .bold)
        static let title = Font.system(.title2, design: .default, weight: .bold)
        static let heading = Font.headline
        static let body = Font.body
        static let action = Font.system(.headline, design: .rounded, weight: .semibold)
        static let label = Font.system(.caption, design: .rounded, weight: .semibold)
        static let code = Font.system(.footnote, design: .monospaced)
    }
}

struct NestraBrandMark: View {
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        Canvas { canvas, size in
            // Leave room for the halo around the two outer nodes.
            let scale = min(size.width, size.height) / 912
            canvas.withCGContext { context in
                context.translateBy(x: size.width / 2, y: size.height / 2)
                context.scaleBy(x: scale, y: scale)
                NestraNexus.draw(in: context, light: scheme == .light)
            }
        }
        .aspectRatio(1, contentMode: .fit)
        .accessibilityLabel("Nestra")
    }
}

struct NestraCard: ViewModifier {
    @Environment(\.pixelLength) private var pixel
    var padding: CGFloat = 16
    var radius: CGFloat = 20

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        content
            .padding(padding)
            .background(NestraTheme.surface, in: shape)
            .overlay { shape.strokeBorder(NestraTheme.hairline, lineWidth: pixel) }
    }
}

extension View {
    func studioThumbCapsule() -> some View {
        background(.ultraThinMaterial, in: Capsule())
            .overlay { Capsule().strokeBorder(NestraTheme.hairline.opacity(0.85), lineWidth: 0.8) }
            .shadow(color: .black.opacity(0.08), radius: 10, y: 4)
    }

    func nestraCard(padding: CGFloat = 16, radius: CGFloat = 20) -> some View {
        modifier(NestraCard(padding: padding, radius: radius))
    }
}

struct NestraPrimaryButtonStyle: ButtonStyle {
    var tint: Color?

    func makeBody(configuration: Configuration) -> some View {
        configuration.label.modifier(NestraButtonSurface(
            fill: tint ?? NestraTheme.actionFill,
            ink: tint == nil ? NestraTheme.onAction : NestraTheme.onSignal,
            pressed: configuration.isPressed
        ))
    }
}

struct NestraSecondaryButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.modifier(NestraButtonSurface(fill: nil, ink: NestraTheme.ink, pressed: configuration.isPressed))
    }
}

private struct NestraButtonSurface: ViewModifier {
    @Environment(\.isEnabled) private var enabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.pixelLength) private var pixel
    let fill: Color?
    let ink: Color
    let pressed: Bool

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 15, style: .continuous)
        content
            .font(NestraTheme.Typography.action)
            .multilineTextAlignment(.center)
            .foregroundStyle(enabled ? ink : NestraTheme.muted)
            .tint(enabled ? ink : NestraTheme.muted)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .frame(minWidth: 44, minHeight: 48)
            .background(enabled ? (fill ?? NestraTheme.secondarySurface) : NestraTheme.secondarySurface, in: shape)
            .overlay {
                if fill == nil || !enabled { shape.strokeBorder(NestraTheme.hairline, lineWidth: pixel) }
            }
            .contentShape(shape)
            .opacity(enabled && pressed ? 0.78 : 1)
            .scaleEffect(pressed && !reduceMotion ? 0.98 : 1)
            .animation(reduceMotion ? nil : .snappy(duration: 0.18), value: pressed)
    }
}

struct LivePulseDot: View {
    @Environment(\.demoPreview) private var preview
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var phase
    var color: Color = NestraTheme.cyan

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 7, height: 7)
            .background {
                if preview == nil && !reduceMotion && phase == .active {
                    Circle().fill(color)
                        .phaseAnimator([false, true]) { halo, expanded in
                            halo.scaleEffect(expanded ? 2 : 1).opacity(expanded ? 0 : 0.36)
                        } animation: { _ in .easeInOut(duration: 1.2) }
                }
            }
            .frame(width: 12, height: 12)
            .accessibilityHidden(true)
    }
}

struct MilestoneProgressBar: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let completed: Int
    let total: Int
    var tint: Color = NestraTheme.actionFill

    var body: some View {
        let count = max(0, total)
        let done = min(count, max(0, completed))
        let fraction = count == 0 ? 0 : CGFloat(done) / CGFloat(count)
        let color = fraction == 1 ? NestraTheme.emerald : tint
        GeometryReader { proxy in
            // Keep individual steps distinct only while they fit comfortably.
            if count > 0 && CGFloat(count) * 12 <= proxy.size.width {
                HStack(spacing: 4) {
                    ForEach(0..<count, id: \.self) { step in
                        Capsule().fill(step < done ? color : NestraTheme.hairline)
                    }
                }
            } else {
                Capsule().fill(NestraTheme.hairline)
                    .overlay(alignment: .leading) {
                        Capsule().fill(color).frame(width: proxy.size.width * fraction)
                    }
            }
        }
        .frame(height: 6)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.25), value: fraction)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Milestones")
        .accessibilityValue(count == 0 ? "No milestones yet" : "\(done) of \(count) complete")
    }
}

struct StatusPill: View {
    let status: String

    // Only known display strings leave this boundary. A new host state can
    // contain an internal identifier and must never be treated as success.
    private var presentation: (title: String, color: Color, symbol: String?) {
        switch status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "WAITING_FOR_OWNER": ("Needs You", NestraTheme.amber, "hand.raised.fill")
        case "RUNNING", "STARTED": ("Running", NestraTheme.cyan, nil)
        case "COMPLETED", "DONE": ("Complete", NestraTheme.emerald, "checkmark")
        case "VERIFIED": ("Verified", NestraTheme.emerald, "checkmark.seal.fill")
        case "VERIFYING": ("Verifying", NestraTheme.cyan, "checkmark.seal")
        case "KEPT": ("Kept", NestraTheme.emerald, "checkmark.circle.fill")
        case "DISCARDED": ("Discarded", NestraTheme.muted, "xmark.circle")
        case "CANCELLED", "CANCELED": ("Cancelled", NestraTheme.muted, "xmark.circle")
        case "QUEUED", "SENDING": ("Sending…", NestraTheme.cyan, "paperplane.fill")
        case "COMMITTED", "CAPTURED", "SAVED": ("Saved", NestraTheme.emerald, "checkmark")
        case "SUPERSEDED": ("Replaced", NestraTheme.amber, "arrow.triangle.2.circlepath")
        case "READY", "APPROVED_READY": ("Ready to launch", NestraTheme.cyan, "play.fill")
        case "APPROVED_UNLINKED": ("Approved", NestraTheme.emerald, "checkmark")
        case "IN_PROGRESS", "INTERRUPTED", "PAUSED": ("Paused", NestraTheme.amber, "pause.fill")
        case "OFFLINE": ("Offline", NestraTheme.muted, "wifi.slash")
        case "STOPPED": ("Stopped", NestraTheme.muted, "stop.fill")
        case "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": ("Limit reached", NestraTheme.rose, "hourglass")
        case "BLOCKED", "STALLED": ("Blocked", NestraTheme.rose, "exclamationmark.circle.fill")
        case "ERROR", "FAILED", "CORRUPT": ("Needs attention", NestraTheme.rose, "exclamationmark.triangle.fill")
        case "PENDING": ("Up next", NestraTheme.muted, "clock")
        case "DRAFT": ("Draft", NestraTheme.muted, "pencil")
        case "CANDIDATE": ("Candidate", NestraTheme.amber, "star.fill")
        case "ARCHIVED": ("Archived", NestraTheme.muted, "archivebox.fill")
        default: ("Status unavailable", NestraTheme.muted, "questionmark.circle")
        }
    }

    var body: some View {
        let state = presentation
        HStack(spacing: 6) {
            if let symbol = state.symbol {
                Image(systemName: symbol).imageScale(.small).accessibilityHidden(true)
            } else {
                LivePulseDot(color: state.color)
            }
            Text(state.title)
        }
        .font(NestraTheme.Typography.label)
        .foregroundStyle(state.color)
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(state.color.opacity(0.10), in: Capsule())
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

@MainActor
enum NestraHaptics {
    static func success() {
        UINotificationFeedbackGenerator().notificationOccurred(.success)
    }

    static func warning() {
        UINotificationFeedbackGenerator().notificationOccurred(.warning)
    }
}

/// Inline formatting only. Model responses must never turn into interactive links.
struct NestraMarkdownText: View {
    private let content: AttributedString

    init(_ source: String) {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        guard var parsed = try? AttributedString(markdown: source, options: options),
              parsed.characters.contains(where: { !$0.isWhitespace }) else {
            content = AttributedString(source)
            return
        }
        parsed.link = nil
        content = parsed
    }

    var body: some View {
        Text(content)
    }
}
