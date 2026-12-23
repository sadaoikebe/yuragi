// The keys as the OS sees them (MACOS.md §6.1): InputMethodKit gives the downs late and no ups, so
// an event tap supplies the real time of each down, its keyboard, and the ups. Whether a key is
// eaten is still answered in handle(). The tap needs the "Input Monitoring" and "Accessibility"
// permissions: it keeps each key from the OS until it has seen it, so a down handle() gets that it
// has not seen never comes to it. It takes the thumb keys of a JIS keyboard (英数 and かな,
// MACOS.md §5.2) before the OS changes the input source for them; they go to the engine from here.
// 無変換, 変換 and カタカナひらがなローマ字 of a JIS keyboard made for Windows have no key code and
// never come to the tap: they are read as HID values, on the tap's thread, and go into the same
// KeyOrder as the tap's keys, in the order they come.
// The order the engine gets them in is KeyOrder's; this file owns the tap, its thread and the timer.
// While a Roman keyboard layout of the OS (ABC) is selected, a key whose 「常時」 command turns the
// kana input on is taken here, and the かな key is made in its place (MACOS.md §5.2).
// A key with a send_* command is taken here while the active field has no input, and the command's
// key is made in its place (MACOS.md §6.4).
//
// The tap has a thread of its own: the main thread stops while handle() waits for the engine and
// while the application is called, and a key pressed then must still be seen here before handle()
// gets it. What the tap saw is kept under `state`; the ups go to the engine on the main thread.
import Carbon
import Cocoa
import IOKit.hid

final class KeyTap {
    static let shared = KeyTap()

    private var port: CFMachPort?
    private var sweep: DispatchSourceTimer?
    /// Guards what follows.
    private let state = NSLock()
    private var order = KeyOrder()
    private var outgoing: [KeyOrder.Event] = []  // keys the tap's thread found, until the main thread sends them
    private var tracked = false
    private var asked = false
    private weak var owner: KeyReceiver?  // the input field that is active
    private var taken: Set<UInt16> = []  // the thumb keys the tap took, until their up
    private var hid: IOHIDManager?
    private var table: YRKeyTable?  // the engine's key table
    private var layout = false  // a keyboard layout of the OS is selected, not an input method
    private var woke: Set<UInt16> = []  // the keys that turned the kana input on, until their up
    private var quiet = false  // the active field, in its kana mode, has no input and awaits nothing
    private var replaced: [UInt16: UInt32] = [:]  // the keys sent in place of the pressed ones, until their up
    private var settingsInFront = false  // the settings window is the frontmost application

    private var excelPID: pid_t?

    private func opensEditor(_ code: UInt16, _ keyboard: Int) -> Bool {
        guard let vk = Keys.vk(code, on: Keys.keyboard(keyboard)) else { return false }
        return InputClient.opensEditor(vk)
    }

    /// The field that was activated last owns it: when the focus moves, the new field may be activated
    /// before the old one is deactivated, and the old one's "off" must not undo the new one's "on".
    func listen(_ field: KeyReceiver, _ input: InputSession, active: Bool, kana: Bool) {
        state.lock()
        defer { state.unlock() }
        if active {
            if !kana { order.clear() }
            else if input.client != .excel || (owner != nil && owner !== field) { order.discardCarried() }
            quiet = input.quiet
            tracked = kana
            owner = field
            return
        }
        guard owner == nil || owner === field else { return }
        // Excel opens an editor between the tap and handle() for the first key.
        if tracked, input.client == .excel, excelPID != nil, input.quiet || input.judgingFirstKey,
           !IsSecureEventInputEnabled() {
            order.leaveField(thumbOwner: input.judgingFirstKey ? field : nil, canStart: opensEditor)
        } else {
            order.clear()
        }
        tracked = false
        owner = nil
    }

    /// The active field has no input and awaits no reply, or not (InputSession.perform).
    func settled(_ field: KeyReceiver, _ quiet: Bool) {
        state.lock()
        if owner === field { self.quiet = quiet }
        state.unlock()
    }

    var running: Bool { port != nil }

    /// The engine's key table, when it comes or changes.
    func use(_ table: YRKeyTable) {
        state.lock()
        self.table = table
        state.unlock()
    }

    /// On the main thread, at the start and when the input source changes: whether the OS has a
    /// keyboard layout selected.
    private func lookAtSource() {
        let source = TISCopyCurrentKeyboardInputSource().takeRetainedValue()
        let type = TISGetInputSourceProperty(source, kTISPropertyInputSourceType)
            .map { Unmanaged<CFString>.fromOpaque($0).takeUnretainedValue() }
        state.lock()
        layout = type == kTISTypeKeyboardLayout
        state.unlock()
    }

    private func front(_ application: NSRunningApplication?) {
        state.lock()
        let pid = application?.bundleIdentifier == InputClient.excelID ? application?.processIdentifier : nil
        if pid != excelPID { order.discardCarried() }
        excelPID = pid
        settingsInFront = application?.bundleIdentifier == Keys.settingsID
        state.unlock()
    }

    /// With `state` held, on the tap's thread: this down turns the kana input on. A keyboard
    /// layout is selected, and the key has a 「常時」 command that turns the kana input on.
    private func wakes(_ vk: UInt32, on keyboard: String, _ flags: CGEventFlags) -> Bool {
        guard layout, !IsSecureEventInputEnabled(), let table = table?.forKeyboard(keyboard) else { return false }
        let command = table.globalVk(vk, shift: flags.contains(.maskShift), ctrl: flags.contains(.maskControl),
                                     alt: flags.contains(.maskAlternate), win: flags.contains(.maskCommand),
                                     phase: .direct)
        return ["ime_on", "ime_toggle", "mode_hiragana", "mode_katakana", "mode_full_alnum"].contains(command)
    }

    /// With `state` held, on the tap's thread: the key to send in place of this down. The down
    /// has a send_* command (KEYBIND §7.5) that the input program runs itself: the active field
    /// is in the Roman mode, or has no input, awaits nothing, and every key before this one has
    /// reached it. Otherwise the key goes to handle(), which asks the engine.
    private func sends(_ code: UInt16, _ keyboard: Int, _ flags: CGEventFlags) -> UInt32? {
        let name = Keys.keyboard(keyboard)
        guard owner != nil, !IsSecureEventInputEnabled(), !tracked || (quiet && order.settled && outgoing.isEmpty),
              let vk = Keys.vk(code, on: name), let table = table?.forKeyboard(name) else { return nil }
        let command = table.globalVk(vk, shift: flags.contains(.maskShift), ctrl: flags.contains(.maskControl),
                                     alt: flags.contains(.maskAlternate), win: flags.contains(.maskCommand),
                                     phase: tracked ? .empty : .direct)
        let sent = YRKeyTable.sentVk(command)
        return Keys.canSend(sent) ? sent : nil
    }

    /// From the tap's thread: the かな key is made for the OS, which changes to the Japanese input
    /// source used last. Selecting this input method's mode from here (TISSelectInputSource) shows
    /// it as selected, but the application in front often does not get it (MACOS.md §5.2).
    private func wake(_ code: UInt16) {
        DispatchQueue.main.async {
            let sent = Keys.send(code: Keys.kana)
            if Log.debug { Log.write("key \(code) turns the kana input on: \(sent)") }
        }
    }

    /// Starts the tap if both permissions are there. ask: request both once, together (the OS
    /// shows its dialogs, and starts this process again when the user allows Input Monitoring).
    func start(ask: Bool) {
        if port != nil { return }
        if !CGPreflightListenEventAccess() || !AXIsProcessTrusted() {
            if !ask || asked { return }
            asked = true
            // The request alone does not always bring the OS's dialog; creating the tap does.
            Log.write("asking for Input Monitoring and Accessibility: \(CGRequestListenEventAccess()) \(CGRequestPostEventAccess())")
        }
        let mask: CGEventMask = (1 << CGEventType.keyDown.rawValue) | (1 << CGEventType.keyUp.rawValue)
        func make(_ options: CGEventTapOptions) -> CFMachPort? {
            CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: options,
                              eventsOfInterest: mask, callback: { _, type, event, _ in
                KeyTap.shared.seen(type, event) ? Unmanaged.passUnretained(event) : nil
            }, userInfo: nil)
        }
        guard let port = make(.defaultTap), CGPreflightListenEventAccess(), AXIsProcessTrusted() else {
            // Without both permissions there is no tap: the OS starts this process again once Input
            // Monitoring is given, and they are looked at again when an input field is activated.
            Log.write("event tap not usable yet")
            return
        }
        self.port = port
        DistributedNotificationCenter.default().addObserver(
            forName: NSNotification.Name(kTISNotifySelectedKeyboardInputSourceChanged as String), object: nil,
            queue: .main) { [weak self] _ in self?.lookAtSource() }
        lookAtSource()
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] note in
            self?.front(note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)
        }
        front(NSWorkspace.shared.frontmostApplication)
        let source = CFMachPortCreateRunLoopSource(nil, port, 0)
        let hid = IOHIDManagerCreate(kCFAllocatorDefault, IOOptionBits(kIOHIDOptionsTypeNone))
        self.hid = hid
        IOHIDManagerSetDeviceMatching(hid, [kIOHIDDeviceUsagePageKey: kHIDPage_GenericDesktop,
                                            kIOHIDDeviceUsageKey: kHIDUsage_GD_Keyboard] as CFDictionary)
        IOHIDManagerSetInputValueMatching(hid, [kIOHIDElementUsagePageKey: kHIDPage_KeyboardOrKeypad] as CFDictionary)
        IOHIDManagerRegisterInputValueCallback(hid, { _, _, _, value in KeyTap.shared.seen(value) }, nil)
        let thread = Thread {
            CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
            IOHIDManagerScheduleWithRunLoop(hid, CFRunLoopGetCurrent(), CFRunLoopMode.commonModes.rawValue)
            let opened = IOHIDManagerOpen(hid, IOOptionBits(kIOHIDOptionsTypeNone))
            if opened != kIOReturnSuccess { Log.write("HID not open: \(opened)") }
            CGEvent.tapEnable(tap: port, enable: true)
            CFRunLoopRun()
        }
        thread.name = "yuragi.keytap"
        thread.qualityOfService = .userInteractive
        thread.start()
        Log.write("event tap on")
    }

    private func notifySettings(_ vk: UInt32, _ flags: CGEventFlags) {
        let mods = Keys.mods(NSEvent.ModifierFlags(rawValue: UInt(flags.rawValue)))
        DispatchQueue.main.async {
            DistributedNotificationCenter.default().postNotificationName(
                Keys.pressed, object: nil, userInfo: ["vk": Int(vk), "mods": mods], deliverImmediately: true)
        }
    }

    /// On the tap's thread. false: the event is kept from the OS.
    private func seen(_ type: CGEventType, _ event: CGEvent) -> Bool {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let port = port { CGEvent.tapEnable(tap: port, enable: true) }
            return true
        }
        guard type == .keyDown || type == .keyUp else { return true }
        let code = UInt16(truncatingIfNeeded: event.getIntegerValueField(.keyboardEventKeycode))
        let t = event.timestamp / 1_000_000
        let down = type == .keyDown
        // A down made here is queued also in the 英字 mode: handle() knows it by that (its event
        // does not carry the mark). Its up is not needed.
        let made = Keys.made(event)
        if made && !down { return true }
        state.lock()
        let keyboard = Int(event.getIntegerValueField(.keyboardEventKeyboardType))
        // The OS or the tap can take 英数 and かな before the key picker gets a keyDown.
        if down, !made, settingsInFront, let vk = Keys.thumbs[code], Keys.keyboard(keyboard) == "jis106",
           !event.flags.contains(.maskCommand), event.getIntegerValueField(.keyboardEventAutorepeat) == 0 {
            notifySettings(vk, event.flags)
        }
        // A key that turns the kana input on is kept from everyone, with its repeats and its up.
        // 英数, かな and Control+Space are not such keys: the OS changes the input source for them itself.
        let ofOS = Keys.thumbs[code] != nil || (code == Keys.space && event.flags.contains(.maskControl))
        if !made, woke.contains(code) || (down && !ofOS && wakes(code, keyboard, event.flags)) {
            let first = woke.insert(code).inserted
            if !down { woke.remove(code) }
            state.unlock()
            if first { wake(code) }
            return false
        }
        // A key with a send_* command is kept from everyone, with its repeats and its up, and the
        // command's key is made in its place: the application never gets the pressed key. A page
        // in a browser is told of every key its application gets, also of the ones eaten in
        // handle(), and may run a command of its own for it (MACOS.md §6.4).
        if !made {
            let again = down && event.getIntegerValueField(.keyboardEventAutorepeat) != 0
            let sent = down && !again ? sends(code, keyboard, event.flags) : replaced[code]
            replaced[code] = down ? sent : nil
            if let sent = sent {
                state.unlock()
                if down { Keys.send(sent) }
                if Log.debug { Log.write("tap \(down ? "down" : "up") \(code) t \(t) keyboard \(keyboard) replaced") }
                return false
            }
        }
        guard tracked || made || order.awaitingClient else {
            state.unlock()
            return true
        }
        let plain = event.flags.isDisjoint(with: [.maskShift, .maskControl, .maskAlternate, .maskCommand])
        // A plain JIS thumb would change the OS input source if passed through.
        var take: KeyOrder.Held?
        if down, !made, plain, let vk = Keys.thumbs[code], Keys.keyboard(keyboard) == "jis106" {
            take = KeyOrder.Held(receiver: owner, vk: vk)
        }
        if tracked || made {
            outgoing.append(contentsOf: order.seen(code, t: t, down: down, keyboard: keyboard, taken: take, made: made))
        } else {
            guard !IsSecureEventInputEnabled(), !down || (plain && (take != nil || opensEditor(code, keyboard))),
                  order.betweenClients(code, t: t, down: down, keyboard: keyboard, thumb: take, space: Keys.space)
            else {
                state.unlock()
                return true
            }
        }
        if take != nil { taken.insert(code) }
        let kept = take != nil || (!down && taken.remove(code) != nil)
        state.unlock()
        if Log.debug { Log.write("tap \(down ? "down" : "up") \(code) t \(t) keyboard \(keyboard)\(kept ? " taken" : "")\(made ? " made" : "")") }
        sendSoon(down)
        return !kept
    }

    /// On the tap's thread: a HID value of a keyboard. 無変換, 変換 and カタカナひらがなローマ字 go to
    /// the input field that is active: in its kana mode in the order of the other keys, down and
    /// up; otherwise the down alone (the field looks up its 「常時」 command). Nothing else gets
    /// these keys, so none is kept from anyone. With Command they are not read. While the settings
    /// window is in front, a down goes to it and nowhere else.
    private func seen(_ value: IOHIDValue) {
        let usage = IOHIDElementGetUsage(IOHIDValueGetElement(value))
        guard var vk = Keys.hid[usage] else { return }
        let code = Keys.hidCode(usage)
        let down = IOHIDValueGetIntegerValue(value) != 0
        let flags = CGEventSource.flagsState(.combinedSessionState)
            .intersection([.maskShift, .maskControl, .maskAlternate, .maskCommand])
        if down && flags.contains(.maskCommand) { return }
        if vk == 0xF2 && flags.contains(.maskShift) { vk = Keys.katakana }
        // The value's time is in the units of mach_absolute_time; the events' is in nanoseconds.
        var base = mach_timebase_info_data_t()
        mach_timebase_info(&base)
        let t = IOHIDValueGetTimeStamp(value) * UInt64(base.numer) / UInt64(base.denom) / 1_000_000
        state.lock()
        // The settings window picks a key by pressing it (KeyPane.swift), and gets no event for these.
        if down, settingsInFront {
            state.unlock()
            notifySettings(vk, flags)
            return
        }
        if down, wakes(vk, on: "jis106", flags) {
            state.unlock()
            wake(code)
            return
        }
        guard let owner = owner, tracked || down else {
            state.unlock()
            return
        }
        let kana = tracked
        if kana {
            let held = KeyOrder.Held(receiver: owner, vk: vk, flags: UInt(flags.rawValue))
            outgoing.append(contentsOf: order.seen(code, t: t, down: down, taken: down ? held : nil))
        }
        state.unlock()
        if Log.debug { Log.write("hid \(down ? "down" : "up") \(code) t \(t)") }
        if kana {
            sendSoon(down)
        } else {
            DispatchQueue.main.async { owner.keyTaken(code: code, vk: vk, flags: UInt(flags.rawValue), t: t) }
        }
    }

    /// With `state` held: this down of a key the OS knows turns the kana input on.
    private func wakes(_ code: UInt16, _ keyboard: Int, _ flags: CGEventFlags) -> Bool {
        let name = Keys.keyboard(keyboard)
        guard let vk = Keys.vk(code, on: name) else { return false }
        return wakes(vk, on: name, flags)
    }

    /// From the tap's thread: the main thread sends what was found.
    private func sendSoon(_ down: Bool) {
        DispatchQueue.main.async {
            self.state.lock()
            let keys = self.pending([])
            self.state.unlock()
            self.send(keys)
            if down { self.scheduleSweep() }
        }
    }

    /// handle() has a key down. The keys that happened before it go to the engine first; the
    /// result is the time the key really went down, its keyboard type and whether it was made here,
    /// or nil when the tap has not seen it (one the OS kept from the tap: secure input).
    func arrive(_ code: UInt16, time: UInt64, receiver: KeyReceiver) -> (t: UInt64, keyboard: Int, made: Bool)? {
        state.lock()
        let resume = order.awaitingClient && owner === receiver && !IsSecureEventInputEnabled()
        let found = order.arrive(code, receiver: resume ? receiver : nil, time: time, now: nowMs())
        let keys = pending(found.keys)
        state.unlock()
        send(keys)
        if let t = found.t, let keyboard = found.keyboard { return (t, keyboard, found.made) }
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
                key.receiver.keyTaken(code: key.code, vk: key.vk, flags: key.flags, t: key.t)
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
