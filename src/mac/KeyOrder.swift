// The order of the keys the event tap saw (KeyTap.swift), apart from the OS: which keys may go to
// the engine now, and the real time and keyboard of a down that handle() has got.
//
// The tap sees a down before handle() gets it, and may see its up, and other keys' ups, before that
// too. The engine must get them in the order they happened, so an up waits here until every down
// before it has reached handle() (or has been given up: a key that never comes to this input method).
// A down the tap took from the OS (a thumb key of a JIS keyboard) never comes to handle(): it waits
// here the same way, and then goes to its input field from here.

protocol KeyReceiver: AnyObject {
    func keyUp(code: UInt16, vk: UInt32, t: UInt64)
    /// A down the tap took from the OS.
    func keyTaken(code: UInt16, vk: UInt32, t: UInt64)
}

struct KeyOrder {
    /// A down the tap saw is given up when handle() has not got it after this long (ms).
    static let transitMs: UInt64 = 250

    /// A key to give its input field now: the up of a key it has, or a down the tap took.
    struct Event {
        let receiver: KeyReceiver
        let code: UInt16
        let vk: UInt32
        let t: UInt64
        let down: Bool
    }

    struct Held {
        weak var receiver: KeyReceiver?
        let vk: UInt32
    }

    private struct Entry {
        let code: UInt16
        let t: UInt64
        let down: Bool
        let keyboard: Int  // a down: the keyboard type of its event
        let taken: Held?  // a down the tap took: who gets it
        var settled = false  // a down: handle() has got it (or it was given up, or the tap took it)
    }

    private var queue: [Entry] = []
    private var held: [UInt16: Held] = [:]  // downs sent to the engine or taken, until their up
    private var early: [UInt16: UInt64] = [:]  // downs handle() got before the tap did: when

    /// No input field has this input method in its kana mode: what is on its way is forgotten.
    mutating func clear() {
        queue.removeAll()
        early.removeAll()
    }

    /// The tap saw a key at t. taken: a down it took from the OS, and who gets it.
    /// nil: a down handle() has had already; else the keys to send.
    mutating func seen(_ code: UInt16, t: UInt64, down: Bool, keyboard: Int = 0, taken: Held? = nil) -> [Event]? {
        if down, taken == nil, let at = early[code] {
            early[code] = nil
            if at >= t && at - t < KeyOrder.transitMs { return nil }
        }
        queue.append(Entry(code: code, t: t, down: down, keyboard: keyboard, taken: taken, settled: taken != nil))
        return flush()
    }

    /// handle() has a key down. The keys that happened before it go to the engine first; t is
    /// the time the key really went down and keyboard its keyboard type, or nil when the tap has
    /// not seen it. tracking: the tap is seeing keys, so it will see this one later.
    mutating func arrive(_ code: UInt16, now: UInt64, tracking: Bool) -> (t: UInt64?, keyboard: Int?, keys: [Event]) {
        guard let index = queue.firstIndex(where: { $0.down && !$0.settled && $0.code == code }) else {
            if tracking { early[code] = now }
            return (nil, nil, [])
        }
        // Downs before it that handle() never got were not for this input method.
        for i in 0..<index where queue[i].down { queue[i].settled = true }
        queue[index].settled = true
        let found = queue[index]
        // What the tap saw after this down waits for settle().
        let after = Array(queue[(index + 1)...])
        queue.removeSubrange((index + 1)...)
        let keys = flush()
        queue.append(contentsOf: after)
        return (found.t, found.keyboard, keys)
    }

    /// The down handle() just had went to the engine (receiver) or not (nil). Then the keys after it go.
    mutating func settle(_ code: UInt16, vk: UInt32, sentTo receiver: KeyReceiver?) -> [Event] {
        if let receiver = receiver { held[code] = Held(receiver: receiver, vk: vk) }
        return flush()
    }

    /// Gives up the downs handle() has not got in transitMs. more: some are still on their way.
    mutating func sweep(now: UInt64) -> (keys: [Event], more: Bool) {
        for i in queue.indices where queue[i].down && now >= queue[i].t + KeyOrder.transitMs {
            queue[i].settled = true
        }
        let keys = flush()
        return (keys, queue.contains { $0.down && !$0.settled })
    }

    /// Takes what is at the head of the queue, up to the first down still on its way to handle().
    private mutating func flush() -> [Event] {
        var keys: [Event] = []
        while let first = queue.first, !first.down || first.settled {
            queue.removeFirst()
            if let taken = first.taken { held[first.code] = taken }
            let key = first.down ? first.taken : held.removeValue(forKey: first.code)
            if let key = key, let receiver = key.receiver {
                keys.append(Event(receiver: receiver, code: first.code, vk: key.vk, t: first.t, down: first.down))
            }
        }
        return keys
    }
}
