import SwiftUI
#if canImport(UIKit)
import UIKit
#endif

enum NestraTheme {
    static let canvas = Color(red: 0.980, green: 0.969, blue: 0.949)
    static let surface = Color.white
    static let teal = Color(red: 0.059, green: 0.463, blue: 0.431)
    static let tealSoft = Color(red: 0.059, green: 0.463, blue: 0.431).opacity(0.12)
    static let amber = Color(red: 0.706, green: 0.325, blue: 0.035)
    static let amberSoft = Color(red: 0.957, green: 0.620, blue: 0.043).opacity(0.16)
    static let crimson = Color(red: 0.725, green: 0.110, blue: 0.110)
    static let crimsonSoft = Color(red: 0.863, green: 0.149, blue: 0.149).opacity(0.12)
    static let slate = Color(red: 0.145, green: 0.165, blue: 0.180)
    static let muted = Color(red: 0.420, green: 0.447, blue: 0.478)
}

struct StatusPill: View {
    let status: String

    private var labelAndColors: (String, Color, Color) {
        switch status {
        case "WAITING_FOR_OWNER":
            return ("Needs decision", NestraTheme.amber, NestraTheme.amberSoft)
        case "RUNNING":
            return ("Running", NestraTheme.teal, NestraTheme.tealSoft)
        case "COMPLETED":
            return ("Completed", NestraTheme.teal, NestraTheme.tealSoft)
        case "BLOCKED", "STALLED":
            return (status.capitalized, NestraTheme.crimson, NestraTheme.crimsonSoft)
        case "QUEUED":
            return ("Queued (202)", NestraTheme.amber, NestraTheme.amberSoft)
        case "COMMITTED":
            return ("Committed", NestraTheme.teal, NestraTheme.tealSoft)
        case "SUPERSEDED":
            return ("Superseded", NestraTheme.amber, NestraTheme.amberSoft)
        case "DRAFT":
            return ("Draft", NestraTheme.muted, Color.gray.opacity(0.14))
        case "APPROVED_READY":
            return ("Approved · Ready", NestraTheme.amber, NestraTheme.amberSoft)
        case "STARTED":
            return ("Started", NestraTheme.teal, NestraTheme.tealSoft)
        case "CAPTURED":
            return ("Captured", NestraTheme.muted, Color.gray.opacity(0.14))
        case "CANDIDATE":
            return ("Candidate", NestraTheme.amber, NestraTheme.amberSoft)
        case "ARCHIVED":
            return ("Archived", NestraTheme.muted, Color.gray.opacity(0.10))
        default:
            return (status.replacingOccurrences(of: "_", with: " ").capitalized, NestraTheme.muted, Color.gray.opacity(0.14))
        }
    }

    var body: some View {
        let (text, fg, bg) = labelAndColors
        Text(text)
            .font(.caption.weight(.semibold))
            .foregroundStyle(fg)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(bg, in: Capsule())
    }
}

@MainActor
enum NestraHaptics {
    static func success() {
        #if canImport(UIKit)
        UINotificationFeedbackGenerator().notificationOccurred(.success)
        #endif
    }

    static func warning() {
        #if canImport(UIKit)
        UINotificationFeedbackGenerator().notificationOccurred(.warning)
        #endif
    }
}
