// icon <text> <out.tiff>: an input source icon (1x and 2x): one character and nothing else. It is a
// template (Info.plist TISIconIsTemplate): the OS colours it for where it is shown. The menu bar,
// the input menu and the input source switcher all draw this one image (MACOS.md §7.3).
import Cocoa
let text = CommandLine.arguments[1]
let out = CommandLine.arguments[2]
let width: CGFloat = 22, height: CGFloat = 16
var reps: [NSBitmapImageRep] = []
for scale in [1, 2] {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(width) * scale, pixelsHigh: Int(height) * scale,
                               bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = NSSize(width: width, height: height)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 14, weight: .medium), .foregroundColor: NSColor.black]
    let s = NSAttributedString(string: text, attributes: attrs)
    let size = s.size()
    s.draw(at: NSPoint(x: (width - size.width) / 2, y: (height - size.height) / 2))
    NSGraphicsContext.restoreGraphicsState()
    reps.append(rep)
}
let data = NSBitmapImageRep.representationOfImageReps(in: reps, using: .tiff, properties: [:])!
try! data.write(to: URL(fileURLWithPath: out))
