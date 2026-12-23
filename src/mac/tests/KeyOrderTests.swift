// The order the engine gets key ups and taken downs in (KeyOrder.swift). Built and run by src/mac/test.sh.
import Foundation

final class Field: KeyReceiver {
    var ups: [String] = []
    func keyUp(code: UInt16, vk: UInt32, t: UInt64) { ups.append("\(code)/\(vk)@\(t)") }
    func keyTaken(code: UInt16, vk: UInt32, flags: UInt, t: UInt64) { ups.append("down \(code)/\(vk)@\(t)") }
}

var failures = 0

func check<T: Equatable>(_ got: T, _ want: T, _ what: String, line: Int = #line) {
    if got == want { return }
    failures += 1
    print("FAIL line \(line): \(what): got \(got), want \(want)")
}

func deliver(_ keys: [KeyOrder.Event]) {
    for key in keys {
        if key.down {
            key.receiver.keyTaken(code: key.code, vk: key.vk, flags: key.flags, t: key.t)
        } else {
            key.receiver.keyUp(code: key.code, vk: key.vk, t: key.t)
        }
    }
}

let A: UInt16 = 0, B: UInt16 = 11, X: UInt16 = 7, eisu: UInt16 = 102
let vkA: UInt32 = 0x41, vkB: UInt32 = 0x42, vkX: UInt32 = 0x58, vkLeft: UInt32 = 0x1D

/// A down the tap saw, then handle() got and sent to the engine.
func press(_ order: inout KeyOrder, _ code: UInt16, vk: UInt32, t: UInt64, to field: Field) {
    deliver(order.seen(code, t: t, down: true))
    deliver(order.arrive(code).keys)
    deliver(order.settle(code, vk: vk, sentTo: field))
}

func tests() {
    // A opens the editor. While IMK is dispatching it, B and a thumb are
    // pressed and released. The thumb belongs after B even if A never arrives.
    enum FirstKey { case delivered, skipped, expired }
    for first in [FirstKey.delivered, .skipped, .expired] {
        var order = KeyOrder()
        let editor = Field()
        deliver(order.seen(A, t: 100, down: true))
        order.leaveField(thumbOwner: nil) { _, _ in true }
        deliver(order.seen(B, t: 120, down: true))
        deliver(order.seen(eisu, t: 130, down: true, taken: .init(receiver: editor, vk: vkLeft)))
        deliver(order.seen(eisu, t: 140, down: false))
        deliver(order.seen(B, t: 150, down: false))
        let now: UInt64 = first == .expired ? 100 + KeyOrder.transitMs : 160
        if first == .expired { deliver(order.sweep(now: now).keys) }
        if first != .skipped {
            let a = order.arrive(A, receiver: editor, time: now, now: now)
            deliver(a.keys)
            check(a.t, first == .expired ? nil : 100, "late A must not start a chord")
            if a.t != nil { deliver(order.settle(A, vk: vkA, sentTo: editor)) }
        }
        let b = order.arrive(B, receiver: editor, time: now, now: now)
        deliver(b.keys)
        check(b.t, 120, "B must survive the switch")
        check(editor.ups, [], "thumb cannot overtake B")
        deliver(order.settle(B, vk: vkB, sentTo: editor))
        check(editor.ups, ["down 102/29@130", "102/29@140", "11/66@150"], "intact chord after B")
    }

    for thumbFirst in [true, false] {
        var order = KeyOrder()
        let sheet = Field(), editor = Field()
        let thumb = KeyOrder.Held(receiver: sheet, vk: vkLeft)
        if thumbFirst { deliver(order.seen(eisu, t: 90, down: true, taken: thumb)) }
        deliver(order.seen(A, t: 100, down: true, keyboard: 42))
        order.leaveField(thumbOwner: thumbFirst ? sheet : nil) { _, _ in true }
        if !thumbFirst {
            _ = order.betweenClients(eisu, t: 105, down: true, keyboard: 42, thumb: thumb, space: 49)
        }
        _ = order.betweenClients(A, t: 110, down: false, keyboard: 42, thumb: nil, space: 49)
        deliver(order.seen(eisu, t: 120, down: false))
        let key = order.arrive(A, receiver: editor, time: 125, now: 130)
        deliver(key.keys)
        check(key.t, 100, "letter timestamp")
        check(key.keyboard, 42, "original keyboard")
        check(editor.ups, thumbFirst ? ["down 102/29@90"] : [], "only preceding thumb before letter")
        deliver(order.settle(A, vk: vkA, sentTo: editor))
        check(editor.ups, [thumbFirst ? "down 102/29@90" : "down 102/29@105", "0/65@110", "102/29@120"],
              "one chord in editor")
        check(sheet.ups, thumbFirst ? ["down 102/29@90"] : [], "nothing sent to old field after reset")
    }
    do {
        var order = KeyOrder()
        let editor = Field()
        deliver(order.seen(49, t: 100, down: true))
        order.leaveField(thumbOwner: nil) { _, _ in true }
        _ = order.betweenClients(A, t: 107, down: true, keyboard: 91, thumb: nil, space: 49)
        let space = order.arrive(49, receiver: editor, time: 112, now: 113)
        check(space.t, 100, "Space opens the editor")
        deliver(order.settle(49, vk: 32, sentTo: editor))
        check(order.arrive(A).t, 107, "Space and letter overlap during switch")
    }
    do {
        var order = KeyOrder()
        let editor = Field()
        deliver(order.seen(A, t: 100, down: true))
        order.leaveField(thumbOwner: nil) { _, _ in true }
        deliver(order.seen(A, t: 120, down: true))
        check(order.arrive(A, receiver: editor, time: 130, now: 130).t, 120, "new down wins")
    }
    do {  // the down's real time; its up goes to the field it was sent to
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        let arrived = order.arrive(A)
        check(arrived.t, 100, "the time the tap saw")
        deliver(arrived.keys)
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, [], "nothing before the up")
        deliver(order.seen(A, t: 180, down: false))
        check(field.ups, ["0/65@180"], "the up")
    }
    do {  // an up the tap saw before handle() got the down waits for it
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(A, t: 110, down: false))
        check(field.ups, [], "the down is still on its way")
        let arrived = order.arrive(A)
        check(arrived.t, 100, "the time the tap saw")
        deliver(arrived.keys)
        check(field.ups, [], "not before the down is sent")
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, ["0/65@110"], "after the down is sent")
    }
    do {  // down A, down B, up A: the up of A goes after the down of B
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(B, t: 110, down: true))
        deliver(order.seen(A, t: 120, down: false))
        deliver(order.arrive(A).keys)
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, [], "B is still on its way")
        let arrived = order.arrive(B)
        check(arrived.t, 110, "the time of B")
        deliver(arrived.keys)
        check(field.ups, [], "not before B is sent")
        deliver(order.settle(B, vk: vkB, sentTo: field))
        check(field.ups, ["0/65@120"], "after B is sent")
        deliver(order.seen(B, t: 150, down: false))
        check(field.ups, ["0/65@120", "11/66@150"], "the up of B")
    }
    // Passing a key must not leave its up queued for the next press of that key.
    for earlyUp in [false, true] {
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        if earlyUp { deliver(order.seen(A, t: 110, down: false)) }
        deliver(order.arrive(A).keys)
        deliver(order.settle(A, vk: 0, sentTo: nil))
        if !earlyUp { deliver(order.seen(A, t: 110, down: false)) }
        press(&order, A, vk: vkA, t: 150, to: field)
        deliver(order.seen(A, t: 180, down: false))
        check(field.ups, ["0/65@180"], "only the second press goes to the engine")
    }
    do {  // a down that never comes to handle() is given up after transitMs; the ups behind it go then
        var order = KeyOrder()
        let field = Field()
        press(&order, X, vk: vkX, t: 100, to: field)
        deliver(order.seen(A, t: 200, down: true))
        deliver(order.seen(X, t: 210, down: false))
        check(field.ups, [], "behind a down on its way")
        var swept = order.sweep(now: 200 + KeyOrder.transitMs - 1)
        deliver(swept.keys)
        check(swept.more, true, "still on its way")
        check(field.ups, [], "not yet")
        swept = order.sweep(now: 200 + KeyOrder.transitMs)
        deliver(swept.keys)
        check(swept.more, false, "given up")
        check(field.ups, ["7/88@210"], "the up behind it")
        check(order.arrive(A).t, nil, "a given-up down is no longer known")
    }
    do {  // downs before the one handle() got were not for this input method
        var order = KeyOrder()
        let field = Field()
        press(&order, X, vk: vkX, t: 100, to: field)
        deliver(order.seen(A, t: 200, down: true))
        deliver(order.seen(X, t: 205, down: false))
        deliver(order.seen(B, t: 210, down: true))
        let arrived = order.arrive(B)
        check(arrived.t, 210, "the time of B")
        deliver(arrived.keys)
        check(field.ups, ["7/88@205"], "the up before B, once A is passed over")
    }
    do {  // clear() forgets what is on its way
        var order = KeyOrder()
        deliver(order.seen(A, t: 100, down: true))
        order.clear()
        check(order.arrive(A).t, nil, "forgotten")
    }
    do {  // the keyboard of the down's event
        var order = KeyOrder()
        deliver(order.seen(A, t: 100, down: true, keyboard: 42))
        check(order.arrive(A).keyboard, 42, "the keyboard the tap saw")
        check(order.arrive(B).keyboard, nil, "none for a down the tap has not seen")
    }
    do {  // a down the tap took goes to its field from here, and its up after it
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(eisu, t: 100, down: true, taken: KeyOrder.Held(receiver: field, vk: vkLeft)))
        check(field.ups, ["down 102/29@100"], "at once: nothing is on its way")
        deliver(order.seen(eisu, t: 150, down: false))
        check(field.ups, ["down 102/29@100", "102/29@150"], "its up")
        deliver(order.seen(eisu, t: 200, down: false))
        check(field.ups.count, 2, "one up")
    }
    do {  // a taken down waits for the downs before it to reach handle(), and goes before the ones after
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(eisu, t: 105, down: true, taken: KeyOrder.Held(receiver: field, vk: vkLeft)))
        deliver(order.seen(B, t: 110, down: true))
        deliver(order.seen(eisu, t: 115, down: false))
        check(field.ups, [], "A is still on its way")
        deliver(order.arrive(A).keys)
        check(field.ups, [], "not before A is sent")
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, ["down 102/29@105"], "after A; its up is behind B")
        let arrived = order.arrive(B)
        check(arrived.t, 110, "the time of B")
        deliver(arrived.keys)
        deliver(order.settle(B, vk: vkB, sentTo: field))
        check(field.ups, ["down 102/29@105", "102/29@115"], "after B is sent")
    }
    do {  // a taken down is not passed over by the down handle() gets after it
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(eisu, t: 105, down: true, taken: KeyOrder.Held(receiver: field, vk: vkLeft)))
        deliver(order.seen(B, t: 110, down: true))
        deliver(order.arrive(B).keys)
        check(field.ups, ["down 102/29@105"], "before B, once A is passed over")
    }
    do {  // a down made by this input program is known as one when handle() gets it
        var order = KeyOrder()
        deliver(order.seen(A, t: 100, down: true, made: true))
        check(order.arrive(A).made, true, "made here")
        deliver(order.seen(A, t: 200, down: true))
        check(order.arrive(A).made, false, "pressed")
    }
    do {  // a field that is gone gets nothing
        var order = KeyOrder()
        var field: Field? = Field()
        press(&order, A, vk: vkA, t: 100, to: field!)
        field = nil
        check(order.seen(A, t: 150, down: false).count, 0, "no up for a field that is gone")
    }
    do {  // a key seen while handle() is between arrive() and settle() does not drop the up before it
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(A, t: 110, down: false))
        deliver(order.arrive(A).keys)
        deliver(order.seen(B, t: 130, down: true))
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, ["0/65@110"], "the up of A")
    }
    do {  // handle() called again before it settles: the first down is not passed over
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(A, t: 110, down: false))
        deliver(order.seen(B, t: 120, down: true))
        deliver(order.seen(B, t: 130, down: false))
        deliver(order.arrive(A).keys)
        deliver(order.arrive(B).keys)
        deliver(order.settle(B, vk: vkB, sentTo: field))
        check(field.ups, [], "A is not settled yet")
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, ["0/65@110", "11/66@130"], "both ups, in order")
    }
    do {  // a down handle() has got is not given up while it waits for the engine
        var order = KeyOrder()
        let field = Field()
        deliver(order.seen(A, t: 100, down: true))
        deliver(order.seen(A, t: 110, down: false))
        deliver(order.arrive(A).keys)
        let swept = order.sweep(now: 100 + KeyOrder.transitMs)
        deliver(swept.keys)
        check(swept.more, false, "nothing on its way")
        deliver(order.settle(A, vk: vkA, sentTo: field))
        check(field.ups, ["0/65@110"], "the up of A")
    }
}

@main
enum KeyOrderTests {
    static func main() {
        tests()
        if failures > 0 { exit(1) }
        print("KeyOrder: ok")
    }
}
