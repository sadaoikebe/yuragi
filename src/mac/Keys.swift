// macOS key codes (positions on the keyboard) to the Win32 virtual keys the engine speaks
// (yuragi/chord/keys.py), on the two keyboards the OS tells apart (MACOS.md §5).
import Carbon
import Cocoa

enum Keys {
    /// A US keyboard (data/keyboards/ansi101.json).
    static let vk: [UInt16: UInt32] = [
            50: 0xC0, 18: 0x31, 19: 0x32, 20: 0x33, 21: 0x34, 23: 0x35, 22: 0x36, 26: 0x37, 28: 0x38, 25: 0x39,
            29: 0x30, 27: 0xBD, 24: 0xBB,
            12: 0x51, 13: 0x57, 14: 0x45, 15: 0x52, 17: 0x54, 16: 0x59, 32: 0x55, 34: 0x49, 31: 0x4F, 35: 0x50,
            33: 0xDB, 30: 0xDD, 42: 0xDC,
            0: 0x41, 1: 0x53, 2: 0x44, 3: 0x46, 5: 0x47, 4: 0x48, 38: 0x4A, 40: 0x4B, 37: 0x4C, 41: 0xBA, 39: 0xDE,
            6: 0x5A, 7: 0x58, 8: 0x43, 9: 0x56, 11: 0x42, 45: 0x4E, 46: 0x4D, 43: 0xBC, 47: 0xBE, 44: 0xBF,
            49: 0x20, 36: 0x0D, 76: 0x0D, 51: 0x08, 48: 0x09, 53: 0x1B, 117: 0x2E,
            115: 0x24, 119: 0x23, 116: 0x21, 121: 0x22, 123: 0x25, 124: 0x27, 126: 0x26, 125: 0x28,
            122: 0x70, 120: 0x71, 99: 0x72, 118: 0x73, 96: 0x74, 97: 0x75, 98: 0x76, 100: 0x77, 101: 0x78,
            109: 0x79, 103: 0x7A, 111: 0x7B,
            82: 0x60, 83: 0x61, 84: 0x62, 85: 0x63, 86: 0x64, 87: 0x65, 88: 0x66, 89: 0x67, 91: 0x68, 92: 0x69,
            67: 0x6A, 69: 0x6B, 78: 0x6D, 65: 0x6E, 75: 0x6F,
    ]
    /// The keys a JIS keyboard has more of or engraves differently (data/keyboards/jis106.json):
    /// ^ @ [ ; : ] ¥ _ and, on a keyboard made for Windows, 半角/全角.
    static let jis: [UInt16: UInt32] = [24: 0xDE, 33: 0xC0, 30: 0xDB, 41: 0xBB, 39: 0xBA, 42: 0xDD, 93: 0xDC,
                                        94: 0xE2, 50: 0xF3]
    /// 英数 and かな of a JIS keyboard, as the thumb keys 無変換 and 変換 (MACOS.md §5.2). The
    /// event tap takes them; one that reaches handle() is the OS's and has no virtual key.
    static let thumbs: [UInt16: UInt32] = [102: 0x1D, 104: 0x1C]
    static let eisu: UInt16 = 102
    static let kana: UInt16 = 104
    static let space: UInt16 = 49
    /// 無変換, 変換 and カタカナひらがなローマ字 of a JIS keyboard made for Windows: HID usages of the
    /// keyboard page. The OS gives them no key code (MACOS.md §5.2); here theirs is hidCode.
    /// カタカナひらがなローマ字 with Shift is カタカナ.
    static let hid: [UInt32: UInt32] = [0x8B: 0x1D, 0x8A: 0x1C, 0x88: 0xF2]
    static let katakana: UInt32 = 0xF1
    static func hidCode(_ usage: UInt32) -> UInt16 { 0x8000 | UInt16(usage) }
    /// The input program tells the settings window of a JIS thumb key or a HID key pressed while
    /// that window is in front: a notification between processes, with "vk" and "mods".
    static let pressed = Notification.Name("io.github.yuragi.inputmethod.Yuragi.pressed")
    static let settingsID = "io.github.yuragi.settings"
    /// A key the OS knows: one read as a HID value is not, and cannot be made for it.
    static func ofOS(_ code: UInt16) -> Bool { code < 0x8000 }

    static func vk(_ code: UInt16, on keyboard: String) -> UInt32? {
        keyboard == "jis106" ? jis[code] ?? vk[code] : vk[code]
    }

    /// The engine's name for a key event's keyboard (its keyboard type). InputMethodKit's events
    /// carry none (0): then it is the keyboard the OS saw last.
    static func keyboard(_ type: Int) -> String {
        KBGetLayoutType(Int16(truncatingIfNeeded: type != 0 ? type : Int(LMGetKbdType()))) == kKeyboardJIS ? "jis106" : "ansi101"
    }

    /// The engine's names for the modifiers held (DESIGN「通信」): Command is "win".
    static func mods(_ flags: NSEvent.ModifierFlags) -> [String] {
        var out: [String] = []
        if flags.contains(.shift) { out.append("shift") }
        if flags.contains(.control) { out.append("ctrl") }
        if flags.contains(.option) { out.append("alt") }
        if flags.contains(.command) { out.append("win") }
        return out
    }
}
