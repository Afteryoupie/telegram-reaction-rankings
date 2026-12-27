import Cocoa

let size: CGFloat = 1024
let colorSpace = CGColorSpaceCreateDeviceRGB()

guard let ctx = CGContext(
    data: nil,
    width: Int(size),
    height: Int(size),
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: colorSpace,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else {
    fatalError("Failed to create CGContext")
}

ctx.setAllowsAntialiasing(true)
ctx.setShouldAntialias(true)
ctx.interpolationQuality = .high

func makeColor(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1.0) -> CGColor {
    CGColor(colorSpace: colorSpace, components: [r / 255.0, g / 255.0, b / 255.0, a])!
}

func roundedRectPath(_ rect: CGRect, radius: CGFloat) -> CGPath {
    CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}

func drawLinearGradient(
    in ctx: CGContext,
    colors: [CGColor],
    locations: [CGFloat],
    start: CGPoint,
    end: CGPoint
) {
    guard let gradient = CGGradient(colorsSpace: colorSpace, colors: colors as CFArray, locations: locations) else { return }
    ctx.drawLinearGradient(gradient, start: start, end: end, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
}

// 1. Outer macOS Squircle Tile with soft drop shadow
let tileRect = CGRect(x: 100, y: 100, width: 824, height: 824)
let tileRadius: CGFloat = 186
let tilePath = roundedRectPath(tileRect, radius: tileRadius)

ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -18), blur: 36, color: makeColor(2, 10, 24, 0.42))
ctx.addPath(tilePath)
ctx.setFillColor(makeColor(11, 27, 48))
ctx.fillPath()
ctx.restoreGState()

// Clip everything inside the squircle tile
ctx.saveGState()
ctx.addPath(tilePath)
ctx.clip()

// 2. Deep Slate-Navy to Oceanic Blue Background Gradient
drawLinearGradient(
    in: ctx,
    colors: [
        makeColor(24, 62, 104),
        makeColor(13, 36, 66),
        makeColor(7, 19, 38)
    ],
    locations: [0.0, 0.52, 1.0],
    start: CGPoint(x: 160, y: 924),
    end: CGPoint(x: 860, y: 100)
)

// Subtle atmospheric cyan radial glow behind upper-center/right
if let glow = CGGradient(
    colorsSpace: colorSpace,
    colors: [makeColor(46, 178, 242, 0.24), makeColor(46, 178, 242, 0.0)] as CFArray,
    locations: [0.0, 1.0]
) {
    ctx.drawRadialGradient(
        glow,
        startCenter: CGPoint(x: 560, y: 690),
        startRadius: 0,
        endCenter: CGPoint(x: 560, y: 690),
        endRadius: 460,
        options: [.drawsAfterEndLocation]
    )
}

// Subtle bottom-left deep indigo ambient fill
if let glow2 = CGGradient(
    colorsSpace: colorSpace,
    colors: [makeColor(20, 96, 168, 0.14), makeColor(20, 96, 168, 0.0)] as CFArray,
    locations: [0.0, 1.0]
) {
    ctx.drawRadialGradient(
        glow2,
        startCenter: CGPoint(x: 240, y: 220),
        startRadius: 0,
        endCenter: CGPoint(x: 240, y: 220),
        endRadius: 360,
        options: [.drawsAfterEndLocation]
    )
}

// 3. Subtle architectural horizontal chart hairlines
for y in [365.0, 480.0, 595.0] {
    ctx.saveGState()
    let lineRect = CGRect(x: 220, y: y, width: 584, height: 2)
    ctx.addRect(lineRect)
    ctx.clip()
    drawLinearGradient(
        in: ctx,
        colors: [
            makeColor(255, 255, 255, 0.0),
            makeColor(255, 255, 255, 0.07),
            makeColor(255, 255, 255, 0.07),
            makeColor(255, 255, 255, 0.0)
        ],
        locations: [0.0, 0.18, 0.82, 1.0],
        start: CGPoint(x: 220, y: y),
        end: CGPoint(x: 804, y: y)
    )
    ctx.restoreGState()
}

// 4. Three Ascending Ranking Bars
let baseY: CGFloat = 248
let barWidth: CGFloat = 114
let barGap: CGFloat = 46
let totalBarsWidth = barWidth * 3 + barGap * 2
let startX = (size - totalBarsWidth) / 2.0

struct BarSpec {
    let height: CGFloat
    let topColor: CGColor
    let bottomColor: CGColor
    let highlightAlpha: CGFloat
}

let bars: [BarSpec] = [
    BarSpec(
        height: 152,
        topColor: makeColor(74, 132, 180),
        bottomColor: makeColor(38, 76, 114),
        highlightAlpha: 0.14
    ),
    BarSpec(
        height: 248,
        topColor: makeColor(64, 166, 224),
        bottomColor: makeColor(28, 104, 164),
        highlightAlpha: 0.20
    ),
    BarSpec(
        height: 362,
        topColor: makeColor(98, 214, 252),
        bottomColor: makeColor(26, 142, 212),
        highlightAlpha: 0.28
    )
]

for (i, spec) in bars.enumerated() {
    let x = startX + CGFloat(i) * (barWidth + barGap)
    let rect = CGRect(x: x, y: baseY, width: barWidth, height: spec.height)
    let path = roundedRectPath(rect, radius: 24)

    // Bar shadow
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 22, color: makeColor(2, 10, 24, 0.36))
    ctx.addPath(path)
    ctx.setFillColor(spec.bottomColor)
    ctx.fillPath()
    ctx.restoreGState()

    // Bar vertical gradient fill
    ctx.saveGState()
    ctx.addPath(path)
    ctx.clip()
    drawLinearGradient(
        in: ctx,
        colors: [spec.topColor, spec.bottomColor],
        locations: [0.0, 1.0],
        start: CGPoint(x: rect.midX, y: rect.maxY),
        end: CGPoint(x: rect.midX, y: rect.minY)
    )

    // Top specular glass sheen
    let sheenRect = CGRect(x: rect.minX, y: rect.maxY - 36, width: rect.width, height: 36)
    drawLinearGradient(
        in: ctx,
        colors: [makeColor(255, 255, 255, spec.highlightAlpha), makeColor(255, 255, 255, 0.0)],
        locations: [0.0, 1.0],
        start: CGPoint(x: rect.midX, y: rect.maxY),
        end: CGPoint(x: rect.midX, y: sheenRect.minY)
    )
    ctx.restoreGState()

    // Subtle crisp border on each bar
    ctx.saveGState()
    ctx.addPath(roundedRectPath(rect.insetBy(dx: 1, dy: 1), radius: 23))
    ctx.setStrokeColor(makeColor(255, 255, 255, i == 2 ? 0.30 : 0.14))
    ctx.setLineWidth(2.0)
    ctx.strokePath()
    ctx.restoreGState()
}

// Baseline accent bar under the 3 ranking columns
ctx.saveGState()
let baseLineRect = CGRect(x: startX - 24, y: baseY - 22, width: totalBarsWidth + 48, height: 5)
ctx.addPath(roundedRectPath(baseLineRect, radius: 2.5))
ctx.clip()
drawLinearGradient(
    in: ctx,
    colors: [
        makeColor(130, 205, 245, 0.0),
        makeColor(130, 205, 245, 0.38),
        makeColor(130, 205, 245, 0.38),
        makeColor(130, 205, 245, 0.0)
    ],
    locations: [0.0, 0.16, 0.84, 1.0],
    start: CGPoint(x: baseLineRect.minX, y: baseLineRect.midY),
    end: CGPoint(x: baseLineRect.maxX, y: baseLineRect.midY)
)
ctx.restoreGState()

// 5. Precision Telegram Paper Plane soaring upward-right above bars 1 & 2
// Coordinates carefully balanced in upper-left/center negative space
let tip = CGPoint(x: 568, y: 786)
let leftWing = CGPoint(x: 274, y: 654)
let innerTop = CGPoint(x: 386, y: 612)
let innerBottom = CGPoint(x: 422, y: 540)
let bottomWing = CGPoint(x: 492, y: 588)
let foldCrease = CGPoint(x: 420, y: 606)

let fullPlanePath = CGMutablePath()
fullPlanePath.move(to: tip)
fullPlanePath.addLine(to: leftWing)
fullPlanePath.addLine(to: innerTop)
fullPlanePath.addLine(to: innerBottom)
fullPlanePath.addLine(to: bottomWing)
fullPlanePath.closeSubpath()

// Soft elevation shadow under the paper plane
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -14), blur: 26, color: makeColor(2, 12, 28, 0.48))
ctx.addPath(fullPlanePath)
ctx.setFillColor(makeColor(240, 248, 255))
ctx.fillPath()
ctx.restoreGState()

// Main upper & right wings (crisp luminous white-ice gradient)
let mainWingPath = CGMutablePath()
mainWingPath.move(to: tip)
mainWingPath.addLine(to: leftWing)
mainWingPath.addLine(to: innerTop)
mainWingPath.addLine(to: tip)
mainWingPath.addLine(to: foldCrease)
mainWingPath.addLine(to: bottomWing)
mainWingPath.closeSubpath()

ctx.saveGState()
ctx.addPath(mainWingPath)
ctx.clip()
drawLinearGradient(
    in: ctx,
    colors: [makeColor(255, 255, 255), makeColor(218, 240, 254)],
    locations: [0.0, 1.0],
    start: tip,
    end: leftWing
)
ctx.restoreGState()

// Inner folded valley (medium cool blue-silver)
let innerFoldPath = CGMutablePath()
innerFoldPath.move(to: tip)
innerFoldPath.addLine(to: innerTop)
innerFoldPath.addLine(to: innerBottom)
innerFoldPath.addLine(to: foldCrease)
innerFoldPath.closeSubpath()

ctx.saveGState()
ctx.addPath(innerFoldPath)
ctx.setFillColor(makeColor(168, 214, 244))
ctx.fillPath()
ctx.restoreGState()

// Lower underside triangle (deeper shaded blue for crisp 3D depth)
let underFoldPath = CGMutablePath()
underFoldPath.move(to: foldCrease)
underFoldPath.addLine(to: innerBottom)
underFoldPath.addLine(to: bottomWing)
underFoldPath.closeSubpath()

ctx.saveGState()
ctx.addPath(underFoldPath)
ctx.setFillColor(makeColor(118, 178, 220))
ctx.fillPath()
ctx.restoreGState()

// 6. Crisp Inner Rim Bevel on the Squircle Tile (Apple HIG glass finish)
ctx.saveGState()
let rimPath = roundedRectPath(tileRect.insetBy(dx: 1.5, dy: 1.5), radius: tileRadius - 1.5)
ctx.addPath(rimPath)
ctx.setLineWidth(3.0)
ctx.replacePathWithStrokedPath()
ctx.clip()
drawLinearGradient(
    in: ctx,
    colors: [
        makeColor(255, 255, 255, 0.28),
        makeColor(255, 255, 255, 0.08),
        makeColor(255, 255, 255, 0.03)
    ],
    locations: [0.0, 0.4, 1.0],
    start: CGPoint(x: 512, y: 924),
    end: CGPoint(x: 512, y: 100)
)
ctx.restoreGState()

// Restore tile clip
ctx.restoreGState()

// Export PNG
guard let cgImage = ctx.makeImage() else {
    fatalError("Failed to create CGImage")
}
let rep = NSBitmapImageRep(cgImage: cgImage)
rep.size = NSSize(width: size, height: size)
guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fatalError("Failed to encode PNG")
}
try pngData.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
