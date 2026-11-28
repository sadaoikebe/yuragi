// The keys as the OS sees them (MACOS.md §6.1): InputMethodKit gives the downs late and no ups, so
// an event tap (it needs the "Input Monitoring" permission) supplies the real time of each down
// and the ups. It only listens; whether a key is eaten is still answered in handle().
// The order the engine gets them in is KeyOrder's; this file owns the tap, its thread and the timer.
//
// The tap has a thread of its own: the main thread stops while handle() waits for the engine and
// while the application is called, and a key pressed then must still be seen here before handle()
// gets it. What the tap saw is kept under `state`; the ups go to the engine on the main thread.
import Cocoa

final class KeyTap {
    static let shared = KeyTap()

    /// How long handle() waits for the tap to see a down it has not seen yet (ms). The tap sees a
    /// key first; one it has not seen after this was made by a program.
    static let confirmMs = 20

    private var port: CFMachPort?
    private var asked = false
    private var sweep: DispatchSourceTimer?
    /// Guards `order`, `outgoing` and `tracked`; signalled when the tap has seen a key.
    private let state = NSCondition()
    private var order = KeyOrder()
    private var outgoing: [KeyOrder.Up] = []  // ups the tap's thread found, until the main thread sends them
    private var tracked = false
    private weak var owner: AnyObject?

    /// Keys are tracked only while an input field has this input method in its kana mode. The
    /// field that asked last owns it: when the focus moves, the new field may be activated before
    /// the old one is deactivated, and the old one's "off" must not undo the new one's "on".
    func listen(_ field: AnyObject, _ on: Bool) {
        state.lock()
        defer { state.unlock() }
        if on {
            owner = field
            tracked = true
        } else if owner == nil || owner === field {
            owner = nil
            tracked = false
            order.clear()
        }
    }

    var running: Bool { port != nil }

    /// Starts the tap if the permission is there. ask: request the permission once (the OS shows
    /// its dialog, and starts this process again when the user allows it).
    func start(ask: Bool) {
        if port != nil { return }
        if !CGPreflightListenEventAccess() {
            if !ask || asked { return }
            asked = true
            // The request alone does not always bring the OS's dialog; creating the tap does.
            Log.write("asking for Input Monitoring: \(CGRequestListenEventAccess())")
        }
        let mask: CGEventMask = (1 << CGEventType.keyDown.rawValue) | (1 << CGEventType.keyUp.rawValue)
        port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                 eventsOfInterest: mask, callback: { _, type, event, _ in
            KeyTap.shared.seen(type, event)
            return Unmanaged.passUnretained(event)
        }, userInfo: nil)
        guard let port = port, CGPreflightListenEventAccess() else {
            // Without the permission the tap gets nothing: the OS starts this process again once it is given.
            Log.write("event tap not usable yet")
            self.port = nil
            return
        }
        let source = CFMachPortCreateRunLoopSource(nil, port, 0)
        let thread = Thread {
            CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
            CGEvent.tapEnable(tap: port, enable: true)
            CFRunLoopRun()
        }
        thread.name = "yuragi.keytap"
        thread.qualityOfService = .userInteractive
        thread.start()
        Log.write("event tap on")
    }

    /// On the tap's thread.
    private func seen(_ type: CGEventType, _ event: CGEvent) {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let port = port { CGEvent.tapEnable(tap: port, enable: true) }
            return
        }
        guard type == .keyDown || type == .keyUp,
              event.getIntegerValueField(.keyboardEventAutorepeat) == 0 else { return }
        let code = UInt16(truncatingIfNeeded: event.getIntegerValueField(.keyboardEventKeycode))
        let t = event.timestamp / 1_000_000
        let down = type == .keyDown
        state.lock()
        guard tracked, let ups = order.seen(code, t: t, down: down) else {  // nil: handle() has had this one
            state.unlock()
            return
        }
        outgoing.append(contentsOf: ups)
        state.broadcast()
        state.unlock()
        if Log.debug { Log.write("tap \(down ? "down" : "up") \(code) t \(t)") }
        DispatchQueue.main.async {
            self.state.lock()
            let ups = self.taken([])
            self.state.unlock()
            self.send(ups)
            if down { self.scheduleSweep() }
        }
    }

    /// handle() has a key down (not a repeat). The ups that happened before it go to the engine
    /// first; the result is the time the key really went down, or nil when the tap has not seen it.
    func arrive(_ code: UInt16) -> UInt64? {
        state.lock()
        // Not recorded as early yet: the tap's copy, if it comes, is to be queued.
        var found = order.arrive(code, now: nowMs(), tracking: false)
        if found.t == nil && port != nil && tracked {
            let deadline = Date(timeIntervalSinceNow: Double(KeyTap.confirmMs) / 1000)
            while found.t == nil && state.wait(until: deadline) {  // the tap's thread works meanwhile
                found = order.arrive(code, now: nowMs(), tracking: false)
            }
            if found.t == nil { found = order.arrive(code, now: nowMs(), tracking: true) }
        }
        let ups = taken(found.ups)
        state.unlock()
        send(ups)
        return found.t
    }

    /// The down handle() just had went to the engine (receiver) or not (nil). Then the ups after it go.
    func settle(_ code: UInt16, vk: UInt32, sentTo receiver: KeyUpReceiver?) {
        state.lock()
        let ups = taken(order.settle(code, vk: vk, sentTo: receiver))
        state.unlock()
        send(ups)
    }

    /// With `state` held: the ups the tap's thread found, then `found`.
    private func taken(_ found: [KeyOrder.Up]) -> [KeyOrder.Up] {
        let ups = outgoing + found
        outgoing.removeAll()
        return ups
    }

    /// On the main thread, in the order they happened.
    private func send(_ ups: [KeyOrder.Up]) {
        for up in ups { up.receiver.keyUp(code: up.code, vk: up.vk, t: up.t) }
    }

    private func scheduleSweep() {
        guard sweep == nil else { return }
        let source = DispatchSource.makeTimerSource(queue: .main)
        source.schedule(deadline: .now() + .milliseconds(Int(KeyOrder.transitMs)))
        source.setEventHandler { [weak self] in
            guard let self = self else { return }
            self.sweep = nil
            self.state.lock()
            let swept = self.order.sweep(now: nowMs())
            let ups = self.taken(swept.ups)
            self.state.unlock()
            self.send(ups)
            let more = swept.more
            if more { self.scheduleSweep() }
        }
        sweep = source
        source.resume()
    }
}
