// The keys made here for the application and the OS: the one it gets in place of the pressed one
// (send_*, KEYBIND §7.5), a key the engine passed after it was eaten (resolved_keys), and a thumb
// key the event tap took that turned out to be the OS's. Making key events needs the
// "Accessibility" permission; without it the pressed key passes as it is.
import Cocoa

extension Keys {
    /// On the events made here, for the event tap. handle() does not get it: there the key is
    /// known by `expected`.
    private static let sentMark: Int64 = 0x79757261  // "yura"
    private static var askedToPost = false
    /// The downs made here that handle() has not had yet (main thread), and when each was made.
    private static var expected: [(code: UInt16, flags: NSEvent.ModifierFlags, at: UInt64)] = []
    private static let modifiers: NSEvent.ModifierFlags = [.shift, .control, .option, .command]
    private static let expectMs: UInt64 = 1000

    /// The event tap: this event was made here.
    static func made(_ event: CGEvent) -> Bool {
        event.getIntegerValueField(.eventSourceUserData) == sentMark
    }

    /// handle(): this down is one made here. It goes to the application as it is.
    static func takeSent(_ event: NSEvent) -> Bool {
        let now = nowMs()
        expected.removeAll { now - $0.at > expectMs }
        let flags = event.modifierFlags.intersection(modifiers)
        guard let at = expected.firstIndex(where: { $0.code == event.keyCode && $0.flags == flags }) else { return false }
        expected.remove(at: at)
        return true
    }

    /// Whether send() can send this key now. Without the permission the OS is asked for it once.
    static func canSend(_ vk: UInt32) -> Bool {
        guard code(vk) != nil else { return false }
        if CGPreflightPostEventAccess() { return true }
        askToPost()
        return false
    }

    /// Asks the OS once for the permission to make key events and to take keys (KeyTap).
    static func askToPost() {
        if askedToPost || CGPreflightPostEventAccess() { return }
        askedToPost = true
        Log.write("asking for the Accessibility permission: \(CGRequestPostEventAccess())")
    }

    /// Sends the key of a send_* command, down and up. false: it was not sent (canSend).
    @discardableResult
    static func send(_ vk: UInt32) -> Bool {
        guard canSend(vk), let code = code(vk) else { return false }
        return send(code: code)
    }

    /// Sends the key with this key code and these modifiers, down and up. false: it was not sent.
    @discardableResult
    static func send(code: UInt16, _ flags: NSEvent.ModifierFlags = []) -> Bool {
        guard CGPreflightPostEventAccess() else { return false }
        // The keys beside the main block carry these two flags when a keyboard makes them.
        let beside: Set<UInt16> = [117, 116, 121, 119, 115, 123, 126, 124, 125]
        let source = CGEventSource(stateID: .privateState)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else { return false }
            event.flags = CGEventFlags(rawValue: UInt64(flags.intersection(modifiers).rawValue))
                .union(beside.contains(code) ? [.maskNumericPad, .maskSecondaryFn] : [])
            event.setIntegerValueField(.eventSourceUserData, value: sentMark)
            if down { expected.append((code, flags.intersection(modifiers), nowMs())) }
            event.post(tap: .cgSessionEventTap)
        }
        return true
    }

    /// The keys send_* sends are where they are on every keyboard.
    private static func code(_ vk: UInt32) -> UInt16? {
        Keys.vk.filter { $0.value == vk }.keys.min()  // 36 before 76: Return, not the keypad's Enter
    }
}
