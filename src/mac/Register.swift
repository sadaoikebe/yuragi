// Yuragi --register: what the installer runs once the input program is in place (MACOS.md §6.3). The steps are
// those of Mozc's --register_input_source: the input program registers itself, and when its input source is not
// enabled yet, enables it (the OS then enables the modes that are on by default in Info.plist) and selects its
// mode (the input source itself cannot be selected). One that is enabled already is left as the user has it.
import Carbon
import Foundation

enum Register {
    static func run() -> Int32 {
        TISRegisterInputSource(Bundle.main.bundleURL as CFURL)
        func all() -> [TISInputSource] { (TISCreateInputSourceList(nil, true).takeRetainedValue() as? [TISInputSource]) ?? [] }
        func value<T>(_ source: TISInputSource, _ key: CFString) -> T? {
            guard let p = TISGetInputSourceProperty(source, key) else { return nil }
            return Unmanaged<AnyObject>.fromOpaque(p).takeUnretainedValue() as? T
        }
        guard let id = Bundle.main.bundleIdentifier,
              let source = all().first(where: { (value($0, kTISPropertyInputSourceID) as String?) == id }) else {
            print("register: no input source")
            return 0
        }
        if value(source, kTISPropertyInputSourceIsEnabled) == true {
            print("register: enabled already")
            return 0
        }
        let enabled = TISEnableInputSource(source)
        let mode = all().first { (value($0, kTISPropertyBundleID) as String?) == id
            && value($0, kTISPropertyInputSourceIsEnabled) == true && value($0, kTISPropertyInputSourceIsSelectCapable) == true }
        print("register: enable \(enabled) select \(mode.map { "\(TISSelectInputSource($0))" } ?? "none")")
        return 0
    }
}
