import AppKit
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

struct StepInput: Decodable {
    let step: Int
    let slug: String
    let screen: String
    let action: String
    let expected: String
    let filename: String
}

struct StepOutput: Encodable {
    let step: Int
    let slug: String
    let screen: String
    let action: String
    let expected: String
    let filename: String
    let width: Int
    let height: Int
    let mean_luma: Int
    let delta_luma: Int
    let appearance_jump_hint: Bool
    let ocr_preview: String
}

struct StoryboardResult: Encodable {
    let storyboard: String
    let steps: [StepOutput]
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(Data("journey_storyboard: \(msg)\n".utf8))
    exit(1)
}

func meanLuma(of image: CGImage) -> Int {
    var pixels = [UInt8](repeating: 0, count: 64 * 128)
    pixels.withUnsafeMutableBytes { bytes in
        guard let ctx = CGContext(
            data: bytes.baseAddress, width: 64, height: 128,
            bitsPerComponent: 8, bytesPerRow: 64,
            space: CGColorSpaceCreateDeviceGray(), bitmapInfo: 0
        ) else { return }
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: 64, height: 128))
    }
    return pixels.reduce(0) { $0 + Int($1) } / max(1, pixels.count)
}

func ocrPreview(of image: CGImage) -> String {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .fast
    request.usesLanguageCorrection = false
    do {
        try VNImageRequestHandler(cgImage: image).perform([request])
    } catch {
        return ""
    }
    let joined = request.results?
        .compactMap { $0.topCandidates(1).first?.string }
        .joined(separator: " | ") ?? ""
    return String(joined.prefix(320))
}

func drawText(_ text: String, in rect: CGRect, font: NSFont, color: NSColor, alignment: NSTextAlignment = .left) {
    let style = NSMutableParagraphStyle()
    style.alignment = alignment
    style.lineBreakMode = .byTruncatingTail
    let attrs: [NSAttributedString.Key: Any] = [
        .font: font,
        .foregroundColor: color,
        .paragraphStyle: style,
    ]
    NSAttributedString(string: text, attributes: attrs).draw(in: rect)
}

// Usage:
// 1) journey_storyboard --make-synthetic-png <out.png>
// 2) journey_storyboard <steps_dir> <journey_id> <appearance> <git_sha> <device_label> <out_storyboard.png> <out_metrics.json>
let args = CommandLine.arguments
if args.count == 3 && args[1] == "--make-synthetic-png" {
    let outURL = URL(fileURLWithPath: args[2])
    let w = 900, h = 600
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
        isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
    )!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSColor(calibratedRed: 0.08, green: 0.14, blue: 0.18, alpha: 1).setFill()
    NSBezierPath(rect: CGRect(x: 0, y: 0, width: w, height: h)).fill()
    NSColor(calibratedRed: 0.14, green: 0.28, blue: 0.34, alpha: 1).setFill()
    NSBezierPath(roundedRect: CGRect(x: 48, y: 48, width: w - 96, height: h - 96), xRadius: 28, yRadius: 28).fill()
    drawText(
        "Garden Journal — Synthetic Living Eyes",
        in: CGRect(x: 84, y: 390, width: w - 168, height: 60),
        font: NSFont.boldSystemFont(ofSize: 34),
        color: NSColor(calibratedRed: 0.33, green: 0.89, blue: 1.0, alpha: 1)
    )
    drawText(
        "Tulips, daffodils, and spring bloom timeline rendered cleanly.",
        in: CGRect(x: 84, y: 310, width: w - 168, height: 60),
        font: NSFont.systemFont(ofSize: 22),
        color: NSColor.white
    )
    NSGraphicsContext.restoreGraphicsState()
    guard let png = rep.representation(using: .png, properties: [:]) else { fail("PNG encode failed") }
    try png.write(to: outURL, options: .atomic)
    exit(0)
}

guard args.count == 8 else {
    fail("Usage: journey_storyboard <steps_dir> <journey_id> <appearance> <git_sha> <device> <out_png> <out_json>")
}

let stepsDir = URL(fileURLWithPath: args[1], isDirectory: true)
let journeyId = args[2]
let appearance = args[3]
let gitSha = args[4]
let deviceLabel = args[5]
let outPNG = URL(fileURLWithPath: args[6])
let outJSON = URL(fileURLWithPath: args[7])

let traceURL = stepsDir.appendingPathComponent("steps.jsonl")
guard let rawTrace = try? String(contentsOf: traceURL, encoding: .utf8) else {
    fail("Missing steps.jsonl at \(traceURL.path)")
}

let decoder = JSONDecoder()
let inputs: [StepInput] = rawTrace
    .split(whereSeparator: \.isNewline)
    .compactMap { line in
        let s = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty, let data = s.data(using: .utf8) else { return nil }
        return try? decoder.decode(StepInput.self, from: data)
    }
    .sorted { $0.step < $1.step }

guard !inputs.isEmpty else { fail("No steps recorded in \(traceURL.path)") }

var images: [CGImage] = []
var outputs: [StepOutput] = []
var prevLuma: Int? = nil

for item in inputs {
    let imgURL = stepsDir.appendingPathComponent(item.filename)
    guard let src = CGImageSourceCreateWithURL(imgURL as CFURL, nil),
          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        fail("Unreadable step PNG: \(imgURL.path)")
    }
    let luma = meanLuma(of: cg)
    let delta = prevLuma.map { luma - $0 } ?? 0
    let crossedPolarity = prevLuma.map { ($0 < 100 && luma > 150) || ($0 > 150 && luma < 100) } ?? false
    let jumpHint = prevLuma != nil && (abs(delta) >= 75 || crossedPolarity)
    prevLuma = luma
    images.append(cg)
    outputs.append(StepOutput(
        step: item.step,
        slug: item.slug,
        screen: item.screen,
        action: item.action,
        expected: item.expected,
        filename: item.filename,
        width: cg.width,
        height: cg.height,
        mean_luma: luma,
        delta_luma: delta,
        appearance_jump_hint: jumpHint,
        ocr_preview: ocrPreview(of: cg)
    ))
}

// Render chronological Journey Storyboard Contact Sheet
let cols = min(5, max(1, outputs.count))
let rows = (outputs.count + cols - 1) / cols
let thumbW = 260
let thumbH = 564
let cellPadX = 44
let cellGapY = 128
let marginX = 40
let headerH = 92
let footerPad = 36
let canvasW = marginX * 2 + cols * thumbW + (cols - 1) * cellPadX
let canvasH = headerH + rows * (thumbH + cellGapY) + footerPad

let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil, pixelsWide: canvasW, pixelsHigh: canvasH,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
    isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
)!

NSGraphicsContext.saveGraphicsState()
let gctx = NSGraphicsContext(bitmapImageRep: rep)!
NSGraphicsContext.current = gctx
let cgCtx = gctx.cgContext

// Neutral mid-slate backdrop so BOTH Light and Dark phone screens stand out clearly!
NSColor(calibratedRed: 0.14, green: 0.16, blue: 0.20, alpha: 1).setFill()
NSBezierPath(rect: CGRect(x: 0, y: 0, width: canvasW, height: canvasH)).fill()

// Header strip (AppKit origin is bottom-left)
let headerY = canvasH - headerH
NSColor(calibratedRed: 0.09, green: 0.11, blue: 0.14, alpha: 1).setFill()
NSBezierPath(rect: CGRect(x: 0, y: headerY, width: canvasW, height: headerH)).fill()

let titleStr = "NESTRA UX JOURNEY · \(journeyId.uppercased()) · \(appearance.uppercased()) MODE"
drawText(
    titleStr,
    in: CGRect(x: marginX, y: headerY + 42, width: canvasW - marginX * 2, height: 32),
    font: NSFont.boldSystemFont(ofSize: 22),
    color: NSColor(calibratedRed: 0.35, green: 0.89, blue: 1.0, alpha: 1)
)
let subStr = "Commit \(gitSha)  •  \(deviceLabel)  •  \(outputs.count) chronological steps  •  Luma/jump badges are advisory hints"
drawText(
    subStr,
    in: CGRect(x: marginX, y: headerY + 14, width: canvasW - marginX * 2, height: 22),
    font: NSFont.systemFont(ofSize: 14, weight: .medium),
    color: NSColor(calibratedRed: 0.72, green: 0.77, blue: 0.85, alpha: 1)
)

for (idx, step) in outputs.enumerated() {
    let row = idx / cols
    let col = idx % cols
    let x = marginX + col * (thumbW + cellPadX)
    let rowTop = headerY - 24 - row * (thumbH + cellGapY)
    let imgBottom = rowTop - 34 - thumbH

    // Step pill & screen header above frame
    let badgeRect = CGRect(x: x, y: rowTop - 26, width: 40, height: 22)
    NSColor(calibratedRed: 0.20, green: 0.65, blue: 0.78, alpha: 1).setFill()
    NSBezierPath(roundedRect: badgeRect, xRadius: 6, yRadius: 6).fill()
    drawText(
        String(format: "%02d", step.step),
        in: CGRect(x: x, y: rowTop - 25, width: 40, height: 18),
        font: NSFont.monospacedDigitSystemFont(ofSize: 13, weight: .bold),
        color: NSColor(calibratedRed: 0.03, green: 0.07, blue: 0.10, alpha: 1),
        alignment: .center
    )
    drawText(
        step.screen,
        in: CGRect(x: x + 48, y: rowTop - 26, width: thumbW - 48, height: 22),
        font: NSFont.boldSystemFont(ofSize: 15),
        color: NSColor.white
    )

    // Frame container + image
    let frameRect = CGRect(x: x, y: imgBottom, width: thumbW, height: thumbH)
    let clipPath = NSBezierPath(roundedRect: frameRect, xRadius: 18, yRadius: 18)
    cgCtx.saveGState()
    clipPath.addClip()
    cgCtx.interpolationQuality = .high
    cgCtx.draw(images[idx], in: frameRect)
    cgCtx.restoreGState()

    let borderColor = step.appearance_jump_hint
        ? NSColor(calibratedRed: 1.0, green: 0.74, blue: 0.25, alpha: 1)
        : NSColor(calibratedRed: 0.40, green: 0.46, blue: 0.56, alpha: 0.85)
    borderColor.setStroke()
    clipPath.lineWidth = step.appearance_jump_hint ? 3.5 : 1.5
    clipPath.stroke()

    // Transition arrow to next step in the same row
    if idx + 1 < outputs.count && col + 1 < cols {
        let arrowRect = CGRect(x: x + thumbW + 6, y: imgBottom + thumbH / 2 - 16, width: cellPadX - 12, height: 32)
        drawText(
            "→",
            in: arrowRect,
            font: NSFont.boldSystemFont(ofSize: 26),
            color: NSColor(calibratedRed: 0.78, green: 0.84, blue: 0.92, alpha: 1),
            alignment: .center
        )
    }

    // Action & advisory luma footer below frame
    drawText(
        "Action: \(step.action)",
        in: CGRect(x: x, y: imgBottom - 26, width: thumbW, height: 20),
        font: NSFont.systemFont(ofSize: 12, weight: .semibold),
        color: NSColor(calibratedRed: 0.90, green: 0.94, blue: 1.0, alpha: 1)
    )
    let lumaText = step.appearance_jump_hint
        ? "luma \(step.mean_luma) (Δ\(step.delta_luma >= 0 ? "+" : "")\(step.delta_luma)) · JUMP HINT"
        : "luma \(step.mean_luma) (Δ\(step.delta_luma >= 0 ? "+" : "")\(step.delta_luma))"
    drawText(
        lumaText,
        in: CGRect(x: x, y: imgBottom - 46, width: thumbW, height: 18),
        font: NSFont.monospacedSystemFont(ofSize: 11, weight: .medium),
        color: step.appearance_jump_hint
            ? NSColor(calibratedRed: 1.0, green: 0.80, blue: 0.35, alpha: 1)
            : NSColor(calibratedRed: 0.65, green: 0.71, blue: 0.80, alpha: 1)
    )
}

NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fail("Failed to encode storyboard PNG")
}
try pngData.write(to: outPNG, options: .atomic)

let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
let jsonData = try encoder.encode(StoryboardResult(storyboard: outPNG.lastPathComponent, steps: outputs))
try jsonData.write(to: outJSON, options: .atomic)
print("Storyboard written: \(outPNG.lastPathComponent) (\(outputs.count) steps, \(canvasW)x\(canvasH))")
