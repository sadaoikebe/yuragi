// The keys made here for the application: the one it gets in place of the pressed one (send_*,
// KEYBIND §7.5), and a key the engine passed after it was eaten (resolved_keys). Making key
// events needs the "Accessibility" permission; without it the pressed key passes as it is.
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
        if !askedToPost {
            askedToPost = true
            Log.write("asking for the permission to send keys: \(CGRequestPostEventAccess())")
        }
        return false
    }

    /// Sends the key with these modifiers, down and up. false: it was not sent (canSend).
    @discardableResult
    static func send(_ vk: UInt32, _ flags: NSEvent.ModifierFlags = []) -> Bool {
        guard canSend(vk), let code = code(vk) else { return false }
        // The keys beside the main block carry these two flags when a keyboard makes them.
        let beside: Set<UInt32> = [0x2E, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28]
        let source = CGEventSource(stateID: .privateState)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else { return false }
            event.flags = CGEventFlags(rawValue: UInt64(flags.intersection(modifiers).rawValue))
                .union(beside.contains(vk) ? [.maskNumericPad, .maskSecondaryFn] : [])
            event.setIntegerValueField(.eventSourceUserData, value: sentMark)
            if down { expected.append((code, flags.intersection(modifiers), nowMs())) }
            event.post(tap: .cgSessionEventTap)
        }
        return true
    }

    private static func code(_ vk: UInt32) -> UInt16? {
        Keys.vk.filter { $0.value == vk }.keys.min()  // 36 before 76: Return, not the keypad's Enter
    }
}
