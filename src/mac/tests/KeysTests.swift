// The key codes of the two keyboards (Keys.swift) against what the OS types with them in its ABC
// layout, and the keyboards' files (data/keyboards). Built and run by src/mac/test.sh, which gives
// the folder of the files.
import Carbon
import Foundation

@main
enum KeysTests {
    static func main() {
        let abc = [kTISPropertyInputSourceID as String: "com.apple.keylayout.ABC"] as CFDictionary
        let source = (TISCreateInputSourceList(abc, true).takeRetainedValue() as! [TISInputSource])[0]
        let data = unsafeBitCast(TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData), to: CFData.self)
        let layout = unsafeBitCast(CFDataGetBytePtr(data), to: UnsafePointer<UCKeyboardLayout>.self)
        func typed(_ code: UInt16, type: Int) -> String {
            var dead: UInt32 = 0, count = 0
            var chars = [UniChar](repeating: 0, count: 4)
            UCKeyTranslate(layout, code, UInt16(kUCKeyActionDown), 0, UInt32(type),
                           OptionBits(kUCKeyTranslateNoDeadKeysMask), &dead, 4, &count, &chars)
            return String(utf16CodeUnits: chars, count: count)
        }
        var failures = 0
        // A keyboard type of each kind (the OS's own tells them apart: KBGetLayoutType).
        for (type, name) in [(40, "ansi101"), (42, "jis106")] {
            if Keys.keyboard(type) != name {
                failures += 1
                print("FAIL keyboard type \(type) is \(Keys.keyboard(type)), want \(name)")
            }
            let file = URL(fileURLWithPath: CommandLine.arguments[1]).appendingPathComponent(name + ".json")
            let rows = (try! JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any])["keys"] as! [[String]]
            for row in rows {
                let vk = UInt32(row[0], radix: 16)!
                let codes = (0..<128).filter { Keys.vk(UInt16($0), on: name) == vk }
                // The JIS key right of / is engraved _ on a Mac: the file's Shift face.
                let want = name == "jis106" && vk == 0xE2 ? row[2] : row[1]
                if codes.count != 1 || typed(UInt16(codes[0]), type: type) != want {
                    failures += 1
                    print("FAIL \(name) \(row[0]) (\(row[1])): key codes \(codes) type \(codes.map { typed(UInt16($0), type: type) })")
                }
            }
        }
        if failures > 0 { exit(1) }
        print("Keys: ok")
    }
}
