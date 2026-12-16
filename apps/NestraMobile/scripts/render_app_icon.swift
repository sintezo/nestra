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

    static func glow(_ context: CGContext, at point: CGPoint, radius: CGFloat, hue: Int, opacity: CGFloat) {
        let colors = [rgb(hue, alpha: opacity), rgb(hue, alpha: opacity * 0.32), rgb(hue, alpha: 0)]
        let gradient = CGGradient(colorsSpace: space, colors: colors as CFArray, locations: [0, 0.42, 1])!
        context.drawRadialGradient(gradient, startCenter: point, startRadius: 0,
                                   endCenter: point, endRadius: radius, options: [])
    }

    private static func circle(_ point: CGPoint, radius: CGFloat) -> CGPath {
        CGPath(ellipseIn: CGRect(x: point.x - radius, y: point.y - radius,
                                 width: 2 * radius, height: 2 * radius), transform: nil)
    }

    // The near rail passes in front at the poles, the far rail at the equator.
    // Cut actual negative space so the weave works over either app surface.
    private static func rail(_ angle: CGFloat, inset: CGFloat = 0) -> CGPath {
        var rotation = CGAffineTransform(rotationAngle: angle)
        let bounds = CGRect(x: -416, y: -176, width: 832, height: 352)
        let orbit = CGPath(ellipseIn: bounds, transform: &rotation)
        return orbit.copy(strokingWithWidth: 68 + 2 * inset, lineCap: .round, lineJoin: .round, miterLimit: 1)
    }

    private static var spark: CGPath {
        let path = CGMutablePath()
        path.move(to: CGPoint(x: 0, y: -128))
        for index in 0..<4 {
            let turn = CGAffineTransform(rotationAngle: CGFloat(index) * .pi / 2)
            path.addCurve(to: CGPoint(x: 128, y: 0), control1: CGPoint(x: 22, y: -30),
                          control2: CGPoint(x: 30, y: -22), transform: turn)
        }
        path.closeSubpath()
        return path
    }

    // Centered, y-down design coordinates. Use deeper pigment on porcelain.
    static func draw(in context: CGContext, light: Bool) {
        let tilt = CGFloat.pi / 4
        for cyan in [false, true] {
            let angle = cyan ? -tilt : tilt
            let crossing = cyan ? CGRect(x: -512, y: -126, width: 1024, height: 252)
                                : CGRect(x: -126, y: -512, width: 252, height: 1024)
            let overlap = rail(-angle, inset: 25).intersection(CGPath(rect: crossing, transform: nil))
            let node = CGPoint(x: (cyan ? 1 : -1) * 416 * cos(tilt), y: -416 * sin(tilt))
            let ribbon = rail(angle).subtracting(overlap).subtracting(circle(node, radius: 83))
            let shades: [Int] = switch (cyan, light) {
            case (true, false): [0xD5FFFF, 0x47F5FF, 0x02BFFF, 0x1265EF]
            case (false, false): [0xFFF4BC, 0xFFCE55, 0xFF9423, 0xF05010]
            case (true, true): [0x029CAF, 0x008EA8, 0x006AD2, 0x163DA6]
            case (false, true): [0xE08A06, 0xE07800, 0xDA5409, 0xAD2B04]
            }
            let colors = shades.map { rgb($0) }
            let gradient = CGGradient(colorsSpace: space, colors: colors as CFArray,
                                      locations: [0, 0.28, 0.65, 1])!
            context.saveGState()
            if !light {
                context.setShadow(offset: .zero, blur: 45 * abs(context.ctm.a), color: rgb(shades[2], alpha: 0.28))
                context.addPath(ribbon)
                context.setFillColor(colors[2])
                context.fillPath()
                context.setShadow(offset: .zero, blur: 0, color: nil)
            }
            context.addPath(ribbon)
            context.clip()
            context.drawLinearGradient(gradient, start: node, end: CGPoint(x: -node.x, y: -node.y),
                                       options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
            if !light {
                // Reflected light on the leading edge and contact shadows below the crossings.
                let edge = CGPoint(x: cyan ? -173 : 173, y: -173)
                glow(context, at: edge, radius: 203, hue: 0xFFFFFF, opacity: 0.46)
                for side: CGFloat in [-1, 1] {
                    let shadow = cyan ? CGPoint(x: side * 228, y: 0) : CGPoint(x: 0, y: side * 228)
                    glow(context, at: shadow, radius: 147, hue: 0x051125, opacity: 0.70)
                }
            }
            context.addPath(ribbon)
            context.setLineWidth(5)
            context.setStrokeColor(rgb(0xFFFFFF, alpha: 0.44))
            context.strokePath()
            context.restoreGState()

            if !light {
                glow(context, at: node, radius: 149, hue: shades[1], opacity: 0.38)
            }
            context.saveGState()
            context.addPath(circle(node, radius: 54))
            context.clip()
            context.drawRadialGradient(gradient, startCenter: CGPoint(x: node.x - 15, y: node.y - 28),
                                       startRadius: 0, endCenter: node, endRadius: 78,
                                       options: [.drawsAfterEndLocation])
            context.restoreGState()
        }
        if !light {
            glow(context, at: .zero, radius: 173, hue: 0x9FE8FF, opacity: 0.38)
        }
        context.addPath(spark)
        context.setFillColor(rgb(light ? 0x101829 : 0xFFFFFF))
        context.fillPath()
    }
}

#if os(macOS)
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
    let background = CGGradient(colorsSpace: NestraNexus.space,
                                colors: [NestraNexus.rgb(0x101829), NestraNexus.rgb(0x07090F)] as CFArray,
                                locations: [0, 1])!
    let focus = CGPoint(x: 0, y: -112)
    context.drawRadialGradient(background, startCenter: focus, startRadius: 0,
                               endCenter: focus, endRadius: 666, options: [.drawsAfterEndLocation])
    for sign: CGFloat in [-1, 1] {
        let hue = sign > 0 ? 0x00C8FF : 0xFF921B
        NestraNexus.glow(context, at: CGPoint(x: sign * 242, y: -224), radius: 368, hue: hue, opacity: 0.16)
        NestraNexus.glow(context, at: CGPoint(x: -sign * 260, y: 240), radius: 298, hue: hue, opacity: 0.10)
    }

    // A quiet instrument grid with registration points on the major divisions.
    context.setLineWidth(1)
    context.setStrokeColor(NestraNexus.rgb(0xBCCDFF, alpha: 0.047))
    for i in stride(from: -448, through: 448, by: 64) {
        let offset = CGFloat(i) + 0.5
        context.move(to: CGPoint(x: offset, y: -512))
        context.addLine(to: CGPoint(x: offset, y: 512))
        context.move(to: CGPoint(x: -512, y: offset))
        context.addLine(to: CGPoint(x: 512, y: offset))
    }
    context.strokePath()
    context.setFillColor(NestraNexus.rgb(0xDBF5FF, alpha: 0.32))
    for x in stride(from: -384, through: 384, by: 128) {
        for y in stride(from: -384, through: 384, by: 128) {
            context.fillEllipse(in: CGRect(x: x - 1, y: y - 1, width: 3, height: 3))
        }
    }
    NestraNexus.draw(in: context, light: false)

    let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png")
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
