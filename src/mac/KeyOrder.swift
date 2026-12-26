// The order of the keys the event tap saw (KeyTap.swift), apart from the OS: which keys may go to
// the engine now, and the real time and keyboard of a down that handle() has got.
//
// The tap keeps each key from the OS until it has seen it (KeyTap.swift), so it sees a down before
// handle() gets it, and may see its up, and other keys' ups, before that too. The engine must get them in the order they happened, so an up waits here until every down
// before it has reached handle() (or has been given up: a key that never comes to this input method),
// and until handle() has sent that down to the engine (settle): before that, the up has nowhere to go.
// A down the tap took from the OS (a thumb key of a JIS keyboard) never comes to handle(): it waits
// here the same way, and then goes to its input field from here. So does a key read as a HID value.

protocol KeyReceiver: AnyObject {
    func keyUp(code: UInt16, vk: UInt32, t: UInt64)
    /// A down the tap took from the OS, or read as a HID value. flags: the modifiers held (the
    /// bits of NSEvent.ModifierFlags).
    func keyTaken(code: UInt16, vk: UInt32, flags: UInt, t: UInt64)
}

struct KeyOrder {
    /// A down the tap saw is given up when handle() has not got it after this long (ms).
    static let transitMs: UInt64 = 250

    /// A key to give its input field now: the up of a key it has, or a down the tap took.
    struct Event {
        let receiver: KeyReceiver
        let code: UInt16
        let vk: UInt32
        let flags: UInt
        let t: UInt64
        let down: Bool

        func deliver() {
            if down {
                receiver.keyTaken(code: code, vk: vk, flags: flags, t: t)
            } else {
                receiver.keyUp(code: code, vk: vk, t: t)
            }
        }
    }

    struct Held {
        weak var receiver: KeyReceiver?
        let vk: UInt32
        var flags: UInt = 0
        var takenAt: UInt64?
    }

    private struct Entry {
        let code: UInt16
        let t: UInt64
        let down: Bool
        let keyboard: Int  // a down: the keyboard type of its event
        var taken: Held?  // a down the tap took: who gets it
        let made: Bool  // a down made by this input program (SentKeys.swift)
        var arrived = false  // a down handle() has got, until settle()
        var settled = false  // a down: handle() has sent it on (or it was given up, or the tap took it)
    }

    private var queue: [Entry] = []
    private var held: [UInt16: Held] = [:]  // downs sent to the engine or taken, until their up

    // Keep the start of the queue in place until the next client confirms its
    // first down. Later events always follow it, even if confirmation fails.
    private var carried = 0
    var awaitingClient: Bool { carried > 0 }

    mutating func clear() {
        carried = 0
        queue.removeAll()
    }

    mutating func leaveField(thumbOwner: KeyReceiver?, canStart: (UInt16, Int) -> Bool) {
        guard !awaitingClient, let first = queue.first, onItsWay(first),
              canStart(first.code, first.keyboard), queue.allSatisfy({ !$0.arrived && !$0.made })
        else { clear(); return }

        // A still-held thumb was already sent to the session being reset.
        // Put its down back before the letter, with its original time.
        if let owner = thumbOwner {
            guard held.count == 1, let (code, thumb) = held.first, thumb.receiver === owner,
                  thumb.vk == 0x1D || thumb.vk == 0x1C, let t = thumb.takenAt,
                  t <= first.t, first.t - t < Self.transitMs else { clear(); return }
            held.removeValue(forKey: code)
            queue.insert(Entry(code: code, t: t, down: true, keyboard: 0, taken: thumb,
                               made: false, settled: true), at: 0)
        }
        carried = queue.count
    }

    // During the gap accept just the other half of a chord, or a matching up.
    mutating func betweenClients(_ code: UInt16, t: UInt64, down: Bool, keyboard: Int,
                                 thumb: Held?, space: UInt16) -> Bool {
        guard awaitingClient, let first = queue.first, t < first.t + Self.transitMs else { return false }
        if down {
            guard queue.count == 1, (first.code == space) != (code == space || thumb != nil) else { return false }
        } else {
            guard queue.contains(where: { $0.down && $0.code == code }) else { return false }
        }
        _ = seen(code, t: t, down: down, keyboard: keyboard, taken: thumb)
        carried = queue.count
        return true
    }

    mutating func discardCarried() {
        queue.removeFirst(carried)
        carried = 0
    }

    /// The tap saw a key at t. taken: a down it took from the OS, and who gets it. made: a down
    /// made by this input program. The keys to send.
    mutating func seen(_ code: UInt16, t: UInt64, down: Bool, keyboard: Int = 0, taken: Held? = nil,
                       made: Bool = false) -> [Event] {
        queue.append(Entry(code: code, t: t, down: down, keyboard: keyboard, taken: taken, made: made,
                           settled: taken != nil))
        return flush()
    }

    /// handle() has a key down. The keys that happened before it go to the engine first; t is
    /// the time the key really went down and keyboard its keyboard type, or nil when the tap has
    /// not seen it. made: the down was made by this input program.
    mutating func arrive(_ code: UInt16, receiver: KeyReceiver? = nil, time: UInt64 = 0,
                         now: UInt64 = 0) -> (t: UInt64?, keyboard: Int?, made: Bool, keys: [Event]) {
        if awaitingClient {
            // IMK's time can lag the tap. Prefer a fresh down of the same code.
            if let receiver = receiver, let first = queue.first(where: onItsWay),
               first.code == code, first.t <= time, max(time, now) < first.t + Self.transitMs,
               !queue.dropFirst(carried).contains(where: { $0.down && $0.code == code }) {
                for i in 0..<carried { queue[i].taken?.receiver = receiver }
                carried = 0
            } else {
                discardCarried()
            }
        }
        guard let index = queue.firstIndex(where: { onItsWay($0) && $0.code == code }) else {
            return (nil, nil, false, flush())
        }
        // Downs before it that handle() never got were not for this input method. One handle() has
        // got is not: handle() may be called again for the next key before it settles the first.
        for i in 0..<index where onItsWay(queue[i]) { queue[i].settled = true }
        // What the tap saw after this down waits for settle().
        queue[index].arrived = true
        let found = queue[index]
        return (found.t, found.keyboard, found.made, flush())
    }

    /// The down handle() just had went to the engine (receiver) or not (nil). Then the keys after it go.
    mutating func settle(_ code: UInt16, vk: UInt32, sentTo receiver: KeyReceiver?) -> [Event] {
        if let receiver = receiver { held[code] = Held(receiver: receiver, vk: vk) }
        if let index = queue.firstIndex(where: { $0.arrived && !$0.settled && $0.code == code }) {
            queue[index].settled = true
        }
        return flush()
    }

    /// Gives up the downs handle() has not got in transitMs. more: some are still on their way.
    mutating func sweep(now: UInt64) -> (keys: [Event], more: Bool) {
        if awaitingClient, let first = queue.first(where: onItsWay), now >= first.t + Self.transitMs {
            discardCarried()
        }
        for i in queue.indices where onItsWay(queue[i]) && now >= queue[i].t + KeyOrder.transitMs {
            queue[i].settled = true
        }
        let keys = flush()
        return (keys, queue.contains(where: onItsWay))
    }

    /// Nothing the tap saw waits here, but keys made by this input program.
    var settled: Bool { !queue.contains { !$0.made } }

    /// A down that has not reached handle().
    private func onItsWay(_ entry: Entry) -> Bool {
        entry.down && !entry.arrived && !entry.settled
    }

    /// Takes what is at the head of the queue, up to the first down not yet settled.
    private mutating func flush() -> [Event] {
        guard !awaitingClient else { return [] }
        var keys: [Event] = []
        while let first = queue.first, !first.down || first.settled {
            queue.removeFirst()
            if var taken = first.taken {
                taken.takenAt = first.t
                held[first.code] = taken
            }
            let key = first.down ? first.taken : held.removeValue(forKey: first.code)
            if let key = key, let receiver = key.receiver {
                keys.append(Event(receiver: receiver, code: first.code, vk: key.vk, flags: key.flags, t: first.t, down: first.down))
            }
        }
        return keys
    }
}
