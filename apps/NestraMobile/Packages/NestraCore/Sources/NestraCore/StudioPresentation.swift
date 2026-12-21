import Foundation

public enum ReplyBlock: Equatable, Sendable {
    case prose(String), heading(String), code(String, String)

    public static func parse(_ source: String) -> [Self] {
        var result: [Self] = []
        var lines: [String] = []
        var language: String?
        func flush() {
            if let language {
                result.append(.code(language, lines.joined(separator: "\n")))
            } else if !lines.isEmpty {
                result.append(.prose(lines.joined(separator: "\n")))
            }
            lines.removeAll(keepingCapacity: true)
        }
        for line in source.components(separatedBy: "\n") {
            if language != nil {
                if line.trimmingCharacters(in: .whitespacesAndNewlines) == "```" { flush(); language = nil }
                else { lines.append(line) }
            } else if line.hasPrefix("```") && !line.dropFirst(3).contains("`") {
                flush()
                language = String(line.dropFirst(3)).trimmingCharacters(in: .whitespacesAndNewlines)
            } else if line.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                flush()
            } else if let prefix = ["# ", "## ", "### ", "#### "].first(where: line.hasPrefix) {
                flush()
                result.append(.heading(String(line.dropFirst(prefix.count))))
            } else if line.hasPrefix("- ") || line.hasPrefix("* ") {
                lines.append("•  " + line.dropFirst(2))
            } else { lines.append(line) }
        }
        flush()
        return result
    }
}

#if canImport(SwiftUI)
import SwiftUI
#if canImport(UIKit)
import UIKit
private typealias NativeInk = UIColor
#else
import AppKit
private typealias NativeInk = NSColor
#endif

extension Color {
    public static let studioAccent = studio(0x6736CF, 0xB69BFF)

    public static func studio(_ light: Int, _ dark: Int) -> Color {
        #if canImport(UIKit)
        Color(uiColor: UIColor { traits in
            let hex = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(red: CGFloat(hex >> 16) / 255, green: CGFloat(hex >> 8 & 255) / 255,
                           blue: CGFloat(hex & 255) / 255, alpha: 1)
        })
        #else
        Color(nsColor: NSColor(name: nil) { appearance in
            let hex = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light
            return NSColor(srgbRed: CGFloat(hex >> 16) / 255, green: CGFloat(hex >> 8 & 255) / 255,
                           blue: CGFloat(hex & 255) / 255, alpha: 1)
        })
        #endif
    }
}

/// A fine ribbon of contours echoing the fold of the app mark.
public struct StudioRibbon: View {
    public init() {}
    public var body: some View {
        ZStack {
            Ellipse().fill(RadialGradient(colors: [Color.studioAccent.opacity(0.12), Color.studioAccent.opacity(0)],
                                          center: .center, startRadius: 2, endRadius: 53))
                .frame(width: 210, height: 106)
            Canvas { context, size in
                let w = size.width, h = size.height
                for index in 0..<38 {
                    let t = CGFloat(index) / 37
                    var path = Path()
                    path.move(to: CGPoint(x: 0, y: h * (0.50 + 0.16 * t)))
                    path.addCurve(to: CGPoint(x: w * 0.50, y: h * (0.56 - 0.12 * t)),
                        control1: CGPoint(x: w * 0.26, y: h * (1.7 - 1.05 * t)),
                        control2: CGPoint(x: w * 0.27, y: h * (-0.78 + 1.85 * t)))
                    path.addCurve(to: CGPoint(x: w, y: h * (0.39 + 0.18 * t)),
                        control1: CGPoint(x: w * 0.72, y: h * (1.7 - 1.9 * t)),
                        control2: CGPoint(x: w * 0.76, y: h * (-0.68 + 1.2 * t)))
                    let ink = Color.studio(0x6533CA, 0x9553FA)
                    let stops: [Gradient.Stop] = [
                        .init(color: ink.opacity(0), location: 0.02),
                        .init(color: ink.opacity(0.35 + t * 0.35), location: 0.26),
                        .init(color: Color.studioAccent.opacity(0), location: 0.455),
                        .init(color: Color.studioAccent.opacity(0), location: 0.545),
                        .init(color: Color.studioAccent.opacity(0.68 - t * 0.35), location: 0.73),
                        .init(color: ink.opacity(0), location: 0.98)
                    ]
                    context.stroke(path, with: .linearGradient(Gradient(stops: stops), startPoint: .zero,
                                                               endPoint: CGPoint(x: w, y: 0)), lineWidth: 0.65)
                }
            }
        }.frame(maxWidth: 740).frame(height: 106).accessibilityHidden(true)
    }
}

/// Paint a bounded set of tokens. Source and clipboard data always remain verbatim.
public enum SourceInk {
    private static let tokens = try! NSRegularExpression(
        pattern: #""(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|//[^\r\n]*|#[^\r\n]*|\b(?:[a-zA-Z_]\w*|\d+(?:\.\d+)?)\b"#)
    private static let keywords: Set<String> = [
        "as","async","await","break","case","catch","class","const","continue","def","do","else","enum","export",
        "false","False","fn","for","from","func","function","guard","if","impl","import","in","interface","let",
        "match","mut","new","nil","None","null","private","pub","public","return","self","static","struct",
        "switch","throw","true","True","try","type","use","var","while","yield"
    ]

    public static func render(_ code: String, language: String) -> AttributedString {
        let kind = language.lowercased()
        let hashComments = ["python","py","bash","sh","shell","zsh"].contains(kind)
        guard code.utf8.count <= 16_384, hashComments ||
                ["swift","rust","rs","javascript","js","jsx","ts","typescript","tsx","java","c","cpp","go","json"].contains(kind)
        else { return AttributedString(code) }
        let source = code as NSString
        let paint = NSMutableAttributedString(string: code)
        let palette = [0x6940B9, 0x08715C, 0x95500F, 0x546072, 0x1759A0]
        let night = [0xCA9CFF, 0x89DFCC, 0xF3BA82, 0x9E9DAA, 0x8CBFFF]
        let colors = zip(palette, night).map { NativeInk(Color.studio($0, $1)) }
        for match in tokens.matches(in: code, range: NSRange(location: 0, length: source.length)) {
            let word = source.substring(with: match.range)
            let slot: Int
            if (hashComments && word.hasPrefix("#")) || (!hashComments && word.hasPrefix("//")) { slot = 3 }
            else if word.hasPrefix("\"") || word.hasPrefix("'") { slot = 1 }
            else if keywords.contains(word) { slot = 0 }
            else if word.first?.isNumber == true { slot = 2 }
            else if word.first?.isUppercase == true || (NSMaxRange(match.range) < source.length &&
                        source.character(at: NSMaxRange(match.range)) == 40) { slot = 4 }
            else { continue }
            paint.addAttribute(.foregroundColor, value: colors[slot], range: match.range)
        }
        return AttributedString(paint)
    }
}
#endif
