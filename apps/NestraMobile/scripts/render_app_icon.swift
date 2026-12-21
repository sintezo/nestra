// Regenerate with: swift apps/NestraMobile/scripts/render_app_icon.swift
// The iOS target uses the same vector artwork in NestraBrandMark.
import CoreGraphics
import Foundation

enum NestraNexus {
    static let space = CGColorSpace(name: CGColorSpace.sRGB)!

    static func rgb(_ hex: Int, alpha: CGFloat = 1) -> CGColor {
        CGColor(colorSpace: space, components: [
            CGFloat(hex >> 16) / 255, CGFloat(hex >> 8 & 255) / 255, CGFloat(hex & 255) / 255, alpha
        ])!
    }

    // A single folded N. The cut ends are also the tails of two opposing speech bubbles.
    static func draw(in context: CGContext, light: Bool) {
        func ribbon(_ path: CGPath, _ colors: [Int], from: CGPoint, to: CGPoint) {
            let gradient = CGGradient(colorsSpace: space, colors: colors.map { rgb($0) } as CFArray, locations: nil)!
            context.saveGState()
            context.addPath(path)
            context.clip()
            context.drawLinearGradient(gradient, start: from, end: to,
                                       options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
            context.restoreGState()
        }
        #if os(macOS) && (NESTRA_SANDBOX || SWIFT_PACKAGE || DESKTOP_ICON)
        let stemColors = light ? [0x311566, 0x6330D4, 0x994BEA] : [0x5221BA, 0x864AFF, 0xC897FF]
        let foldColors = light ? [0x923CEF, 0x5724C4, 0x37116D] : [0xD5B3FF, 0xF5F0FF, 0xAD7CFF]
        #else
        let stemColors = light ? [0x142A68, 0x1265BB, 0x008B96] : [0x1759C0, 0x429EFF, 0x60F4E3]
        let foldColors = light ? [0x008E98, 0x105CCD, 0x142A68] : [0xB0FFF4, 0xF5FFFE, 0x92D4FF]
        #endif
        let stem = CGMutablePath()
        stem.move(to: CGPoint(x: -322, y: -190))
        stem.addLine(to: CGPoint(x: -125, y: -190))
        stem.addLine(to: CGPoint(x: -125, y: 120))
        stem.addQuadCurve(to: CGPoint(x: -167, y: 202), control: CGPoint(x: -125, y: 169))
        stem.addLine(to: CGPoint(x: -292, y: 303))
        stem.addQuadCurve(to: CGPoint(x: -322, y: 287), control: CGPoint(x: -322, y: 325))
        stem.closeSubpath()
        for direction: CGFloat in [1, -1] {
            context.saveGState()
            context.scaleBy(x: direction, y: direction)
            ribbon(stem, stemColors,
                   from: CGPoint(x: -218, y: -100), to: CGPoint(x: -274, y: 282))
            context.restoreGState()
        }

        let fold = CGMutablePath()
        fold.move(to: CGPoint(x: -322, y: -190))
        fold.addCurve(to: CGPoint(x: -96, y: -264), control1: CGPoint(x: -322, y: -324),
                      control2: CGPoint(x: -180, y: -372))
        fold.addLine(to: CGPoint(x: 242, y: 147))
        fold.addQuadCurve(to: CGPoint(x: 322, y: 190), control: CGPoint(x: 274, y: 190))
        fold.addCurve(to: CGPoint(x: 96, y: 264), control1: CGPoint(x: 322, y: 324),
                      control2: CGPoint(x: 180, y: 372))
        fold.addLine(to: CGPoint(x: -242, y: -147))
        fold.addQuadCurve(to: CGPoint(x: -322, y: -190), control: CGPoint(x: -274, y: -190))
        fold.closeSubpath()
        ribbon(fold, foldColors,
               from: CGPoint(x: -235, y: -287), to: CGPoint(x: 247, y: 272))
    }
}

#if os(macOS) && !NESTRA_SANDBOX && !SWIFT_PACKAGE
import AppKit
import ImageIO
import UniformTypeIdentifiers

private func renderIcon() throws {
    let size = 1024
    let context = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8,
                            bytesPerRow: size * 4, space: NestraNexus.space,
                            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
    context.translateBy(x: 512, y: 512)
    context.scaleBy(x: 1, y: -1)
    #if DESKTOP_ICON
    let colors = [NestraNexus.rgb(0x301C4E), NestraNexus.rgb(0x09080D)]
    let url = URL(fileURLWithPath: CommandLine.arguments[1])
    #else
    let colors = [NestraNexus.rgb(0x16304C), NestraNexus.rgb(0x050D1D)]
    let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png")
    #endif
    let background = CGGradient(colorsSpace: NestraNexus.space,
                                colors: colors as CFArray,
                                locations: [0, 1])!
    let focus = CGPoint(x: 0, y: -112)
    context.drawRadialGradient(background, startCenter: focus, startRadius: 0,
                               endCenter: focus, endRadius: 666, options: [.drawsAfterEndLocation])
    NestraNexus.draw(in: context, light: false)

    let data = NSMutableData()
    guard let image = context.makeImage(),
          let png = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil) else {
        throw CocoaError(.fileWriteUnknown)
    }
    CGImageDestinationAddImage(png, image, nil)
    guard CGImageDestinationFinalize(png) else { throw CocoaError(.fileWriteUnknown) }
    try (data as Data).write(to: url, options: .atomic)
}

private let generate: Void = try renderIcon()
#endif
