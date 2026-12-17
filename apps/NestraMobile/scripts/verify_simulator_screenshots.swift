// Local macOS check for missing captures, launch screens, wrong screens and appearance.
// Uses Apple Vision on the original PNGs. Never modifies the captured pixels.
import Foundation
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data("Living Eyes: \(message)\n".utf8))
    exit(1)
}

let live = CommandLine.arguments.count == 4 && CommandLine.arguments[2] == "--live"
guard CommandLine.arguments.count == 2 || live else { fail("Expected the capture directory") }
let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let screens = live ? [
    ("live_01_command", "Build a garden journal"),
    ("live_02_chat", "tulips and daffodils"),
    ("live_03_detail", "List spring flowers"),
    ("live_04_pulse", "Happening Now"),
    ("live_05_completed", "Completed")
].filter { $0.0 == CommandLine.arguments[3] } : [
    ("01_onboarding_dark", "Scan Mac"),
    ("02_command_dark", "Resolve decision"),
    ("03_command_light", "Resolve decision"),
    ("04_projects_dark", "Field Notes"),
    ("05_ideas_dark", "Idea Hive"),
    ("06_detail_dark", "Activity"),
    ("08_chat_dark", "Draft Plan"),
    ("09_chat_light", "Draft Plan")
]

guard !screens.isEmpty else { fail("Unknown live screen") }
for (screen, landmark) in screens {
    let url = directory.appendingPathComponent("living_eyes_\(screen).png")
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
          image.width >= 800, image.height >= 1400, image.height > image.width else {
        fail("Missing or invalid portrait capture for \(screen)")
    }

    // Sample the whole frame so highlighted controls cannot determine the palette.
    var pixels = [UInt8](repeating: 0, count: 64 * 128)
    pixels.withUnsafeMutableBytes { bytes in
        guard let context = CGContext(data: bytes.baseAddress, width: 64, height: 128,
                                      bitsPerComponent: 8, bytesPerRow: 64,
                                      space: CGColorSpaceCreateDeviceGray(), bitmapInfo: 0) else {
            fail("Cannot sample \(screen)")
        }
        context.draw(image, in: CGRect(x: 0, y: 0, width: 64, height: 128))
    }
    let mean = pixels.reduce(0) { $0 + Int($1) } / pixels.count
    guard screen.hasSuffix("_light") ? mean > 160 : mean < 100 else {
        fail("Unexpected appearance for \(screen)")
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = live ? .accurate : .fast
    request.usesLanguageCorrection = false
    do {
        try VNImageRequestHandler(cgImage: image).perform([request])
    } catch {
        fail("Cannot read \(screen): \(error.localizedDescription)")
    }
    let text = request.results?.compactMap { $0.topCandidates(1).first?.string }.joined(separator: " ") ?? ""
    guard text.localizedCaseInsensitiveContains(landmark) else {
        fail("Expected ‘\(landmark)’ on \(screen)")
    }
    if live {
        guard text.contains("Garden Mac"), !text.contains("**") else {
            fail("Missing QA host or unrendered Markdown on \(screen)")
        }
        if screen == "live_01_command" && (!text.contains("Open mission") || !text.contains("Details")) {
            fail("Missing Today mission action or collapsed details")
        }
        if screen == "live_03_detail" && (!text.contains("saved the approved plan") || text.contains("Live")) {
            fail("Expected the approved plan without a Live badge")
        }
        if screen == "live_04_pulse" && (!text.contains("Astra") || !text.contains("Running tests")
            || !text.contains("Live") || text.contains("QA_ENV") || text.contains("hidden-value")) {
            fail("Expected the live Astra test step")
        }
        if screen == "live_05_completed" && (text.contains("Live") || text.contains("Happening Now")) {
            fail("A stopped mission must hide both indicators")
        }
    }
    print("Verified \(screen) (\(image.width) × \(image.height))")
}
