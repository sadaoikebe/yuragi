// The keys as the OS sees them (MACOS.md §6.1): InputMethodKit gives the downs late and no ups, so
// an event tap (it needs the "Input Monitoring" permission) supplies the real time of each down,
// its keyboard, and the ups. Whether a key is eaten is still answered in handle().
// With the "Accessibility" permission too, the tap takes the thumb keys of a JIS keyboard (英数 and
// かな, MACOS.md §5.2) before the OS changes the input source for them; they go to the engine from here.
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
    /// Guards what follows; signalled when the tap has seen a key.
    private let state = NSCondition()
    private var order = KeyOrder()
    private var outgoing: [KeyOrder.Event] = []  // keys the tap's thread found, until the main thread sends them
    private var tracked = false
    private weak var owner: KeyReceiver?
    private var takes = false  // the tap can keep a key from the OS
    private var taken: Set<UInt16> = []  // the thumb keys the tap took, until their up

    /// Keys are tracked only while an input field has this input method in its kana mode. The
    /// field that asked last owns it: when the focus moves, the new field may be activated before
    /// the old one is deactivated, and the old one's "off" must not undo the new one's "on".
    func listen(_ field: KeyReceiver, _ on: Bool) {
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
    /// its dialog, and starts this process again when the user allows it). A tap that only
    /// listens is made again once the "Accessibility" permission is there: then it takes keys.
    func start(ask: Bool) {
        let take = CGPreflightPostEventAccess()
        if port != nil && (takes || !take) { return }
        if !CGPreflightListenEventAccess() {
            if !ask || asked { return }
            asked = true
            // The request alone does not always bring the OS's dialog; creating the tap does.
            Log.write("asking for Input Monitoring: \(CGRequestListenEventAccess())")
        }
        let mask: CGEventMask = (1 << CGEventType.keyDown.rawValue) | (1 << CGEventType.keyUp.rawValue)
        func make(_ options: CGEventTapOptions) -> CFMachPort? {
            CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: options,
                              eventsOfInterest: mask, callback: { _, type, event, _ in
                KeyTap.shared.seen(type, event) ? Unmanaged.passUnretained(event) : nil
            }, userInfo: nil)
        }
        guard let port = make(take ? .defaultTap : .listenOnly), CGPreflightListenEventAccess() else {
            // Without the permission the tap gets nothing: the OS starts this process again once it is given.
            if self.port == nil { Log.write("event tap not usable yet") }
            return
        }
        if let old = self.port { CFMachPortInvalidate(old) }  // its thread ends with it
        self.port = port
        state.lock()
        takes = take
        state.unlock()
        let source = CFMachPortCreateRunLoopSource(nil, port, 0)
        let thread = Thread {
            CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
            CGEvent.tapEnable(tap: port, enable: true)
            CFRunLoopRun()
        }
        thread.name = "yuragi.keytap"
        thread.qualityOfService = .userInteractive
        thread.start()
        Log.write(take ? "event tap on, taking the thumb keys" : "event tap on")
    }

    /// On the tap's thread. false: the event is kept from the OS.
    private func seen(_ type: CGEventType, _ event: CGEvent) -> Bool {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let port = port { CGEvent.tapEnable(tap: port, enable: true) }
            return true
        }
        guard type == .keyDown || type == .keyUp, !Keys.made(event) else { return true }
        let code = UInt16(truncatingIfNeeded: event.getIntegerValueField(.keyboardEventKeycode))
        let t = event.timestamp / 1_000_000
        let down = type == .keyDown
        state.lock()
        guard tracked else {
            state.unlock()
            return true
        }
        let keyboard = Int(event.getIntegerValueField(.keyboardEventKeyboardType))
        // A thumb key of a JIS keyboard with no modifier is taken: the OS would change the input
        // source for it.
        var take: KeyOrder.Held?
        if down, let vk = Keys.thumbs[code], let owner = owner, Keys.keyboard(keyboard) == "jis106",
           event.flags.isDisjoint(with: [.maskShift, .maskControl, .maskAlternate, .maskCommand]) {
            if takes {
                take = KeyOrder.Held(receiver: owner, vk: vk)
                taken.insert(code)
            } else {
                DispatchQueue.main.async { Keys.askToPost() }
            }
        }
        let kept = take != nil || (!down && taken.remove(code) != nil)
        guard let keys = order.seen(code, t: t, down: down, keyboard: keyboard, taken: take) else {
            state.unlock()  // handle() has had this one
            return true
        }
        outgoing.append(contentsOf: keys)
        state.broadcast()
        state.unlock()
        if Log.debug { Log.write("tap \(down ? "down" : "up") \(code) t \(t) keyboard \(keyboard)\(kept ? " taken" : "")") }
        DispatchQueue.main.async {
            self.state.lock()
            let keys = self.pending([])
            self.state.unlock()
            self.send(keys)
            if down { self.scheduleSweep() }
        }
        return !kept
    }

    /// handle() has a key down. The keys that happened before it go to the engine first; the
    /// result is the time the key really went down and its keyboard type, or nil when the tap has
    /// not seen it.
    func arrive(_ code: UInt16) -> (t: UInt64, keyboard: Int)? {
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
        let keys = pending(found.keys)
        state.unlock()
        send(keys)
        if let t = found.t, let keyboard = found.keyboard { return (t, keyboard) }
        return nil
    }

    /// The down handle() just had went to the engine (receiver) or not (nil). Then the keys after it go.
    func settle(_ code: UInt16, vk: UInt32, sentTo receiver: KeyReceiver?) {
        state.lock()
        let keys = pending(order.settle(code, vk: vk, sentTo: receiver))
        state.unlock()
        send(keys)
    }

    /// With `state` held: the keys the tap's thread found, then `found`.
    private func pending(_ found: [KeyOrder.Event]) -> [KeyOrder.Event] {
        let keys = outgoing + found
        outgoing.removeAll()
        return keys
    }

    /// On the main thread, in the order they happened.
    private func send(_ keys: [KeyOrder.Event]) {
        for key in keys {
            if key.down {
                key.receiver.keyTaken(code: key.code, vk: key.vk, t: key.t)
            } else {
                key.receiver.keyUp(code: key.code, vk: key.vk, t: key.t)
            }
        }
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
            let keys = self.pending(swept.keys)
            self.state.unlock()
            self.send(keys)
            let more = swept.more
            if more { self.scheduleSweep() }
        }
        sweep = source
        source.resume()
    }
}
