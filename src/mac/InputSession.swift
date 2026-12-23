// The rules for one input client. No calls to InputMethodKit during a state transition.
import Cocoa

enum InputClient {
    case standard, terminal, chromium, finder, excel

    static let excelID = "com.microsoft.Excel"

    // Classify once per client. Empty documents occur in every kind of application.
    static func running(_ id: String?) -> Self {
        guard let id = id else { return .standard }
        switch id {
        case excelID: return .excel
        case "com.apple.finder": return .finder
        case "com.apple.Terminal": return .terminal
        case "com.google.Chrome", "com.microsoft.edgemac", "com.microsoft.VSCode": return .chromium
        default:
            guard !id.hasPrefix("com.apple."),
                  let app = NSRunningApplication.runningApplications(withBundleIdentifier: id).first,
                  let url = app.bundleURL?.appendingPathComponent("Contents/Frameworks"),
                  let names = try? FileManager.default.contentsOfDirectory(atPath: url.path) else { return .standard }
            let chromium = ["Electron", "Chromium", "Google Chrome", "Microsoft Edge", "Brave Browser"]
            return chromium.contains { names.contains($0 + " Framework.framework") } ? .chromium : .standard
        }
    }

    static func opensEditor(_ vk: UInt32) -> Bool {
        vk == 0x20 || (0x30...0x39).contains(vk) || (0x41...0x5A).contains(vk) || (0xBA...0xE2).contains(vk)
    }

    // A missing selection only has a special meaning here. In other clients it may
    // simply mean that the position is unavailable. Zero is a valid insertion point.
    func reservesShortcut(_ vk: UInt32, _ flags: NSEvent.ModifierFlags, caret: () -> Int?) -> Bool {
        self == .finder && vk == 0x20 &&
            flags.intersection([.shift, .control, .option, .command, .function]).isEmpty &&
            caret() == NSNotFound
    }
}

enum KeyRoute {
    case pass, command(String), engine(UInt32, UInt64)
}

// A placeholder is never committed, even when the input ends in the middle of a chord.
enum MarkedText: Equatable {
    case none, waiting, text(String)
}

final class InputSession {
    let client: InputClient
    private(set) var phase = YRPhase.empty
    private(set) var marked = MarkedText.none
    private var revision = 0  // invalidates delayed placeholder operations
    private(set) var waiting: [Int] = []
    private(set) var deadline: UInt64?
    private var judging = false
    private var pending = false  // the engine will resolve keys after conversion
    private var depth = 0
    private let publish: (Bool) -> Void

    init(_ client: InputClient, publish: @escaping (Bool) -> Void) {
        self.client = client
        self.publish = publish
    }

    // A visible composition and a key whose outcome is still unknown are different.
    private var unsettled: Bool { judging || pending || deadline != nil || !waiting.isEmpty }
    var judgingFirstKey: Bool {
        phase == .empty && marked == .none && judging && !pending && waiting.isEmpty && depth == 0
    }
    var needsReset: Bool { phase != .empty || unsettled }
    private var empty: Bool { !needsReset && marked == .none }
    var quiet: Bool { depth == 0 && empty }

    // Client calls may deliver another event before the outer one returns. Keep the tap
    // from replacing keys until the entire change, including nested calls, is complete.
    func perform<T>(_ body: () -> T) -> T {
        depth += 1
        if depth == 1 { publish(false) }
        defer {
            depth -= 1
            if depth == 0 { publish(quiet) }
        }
        return body()
    }

    func sent(_ seq: Int) {
        waiting.append(seq)
        if depth == 0 { publish(false) }
    }

    func answered(_ seq: Int) { waiting.removeAll { $0 <= seq } }

    func route(vk: UInt32?, flags: NSEvent.ModifierFlags, time: UInt64?, table: YRKeyTable?,
               roman: Bool, caret: () -> Int?) -> KeyRoute {
        guard let vk = vk, let table = table else { return .pass }
        let shift = flags.contains(.shift), ctrl = flags.contains(.control)
        let alt = flags.contains(.option), win = flags.contains(.command)
        if !roman, let time = time {
            // The selection query can reenter the controller.
            if empty, client.reservesShortcut(vk, flags, caret: caret), empty { return .pass }
            if table.sendsVk(vk, shift: shift, ctrl: ctrl, alt: alt, win: win,
                             phase: phase, unsettled: unsettled) { return .engine(vk, time) }
        }
        let command = table.globalVk(vk, shift: shift, ctrl: ctrl, alt: alt, win: win,
                                     phase: roman ? .direct : phase)
        return command.isEmpty ? .pass : .command(command)
    }

    // Return whether the client needs a setMarkedText call, including clearing an old mark.
    func apply(_ m: YRMessage, answeringDown: Bool) -> Bool {
        if m.hasPhase { phase = m.phase }
        judging = !m.fsmIdle
        pending = m.pending
        deadline = m.hasTimer && !pending ? m.timer : nil
        if !m.commit.isEmpty {
            revision += 1
            marked = .none  // insertText replaces any mark
        }
        if m.composition.isEmpty {
            if marked == .none || (marked == .waiting && answeringDown) { return false }
            marked = .none
        } else {
            marked = .text(m.composition)
            revision += 1
        }
        return true
    }

    // Capture before dispatch. Chromium also needs a mark for send commands.
    // Excel needs one only while judging the first printable key or Space.
    func placeholderTicket(for route: KeyRoute, flags: NSEvent.ModifierFlags) -> Int? {
        guard marked == .none else { return nil }
        switch (client, route) {
        case (.chromium, .engine), (.chromium, .command): return revision
        case (.excel, .engine(let vk, _)) where phase == .empty && InputClient.opensEditor(vk)
            && flags.intersection([.command, .control, .option]).isEmpty: return revision
        default: return nil
        }
    }

    func beginPlaceholder(_ ticket: Int) -> Bool {
        guard marked == .none, revision == ticket, client != .excel || judging else { return false }
        revision += 1
        marked = .waiting
        return true
    }

    func takeMarkedText() -> MarkedText {
        defer { marked = .none }
        return marked
    }

    func reset(disconnected: Bool = false) {
        revision += 1
        phase = .empty
        judging = false
        pending = false
        deadline = nil
        if disconnected { waiting.removeAll() }
    }
}
