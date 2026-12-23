// Session decisions consumed by the controller and event tap. Finder's actual
// selection range and the application's response to marked text need a UI check.
import Cocoa

@main
enum InputSessionTests {
    static func main() {
        func read() -> YRMessage { YRMessage.parse(readLine()!)! }
        let table = read().keymap!
        let space = read(), unboundUp = read(), boundDown = read(), boundUp = read()
        let thumb = read(), letter = read(), released = read(), kana = read()
        let sDown = read(), sUp = read()
        let finder = InputClient.running("com.apple.finder")
        var published: [Bool] = []
        let session = InputSession(finder) { published.append($0) }
        func imeTakesSpace(_ caret: Int?, flags: NSEvent.ModifierFlags = [], time: UInt64? = 5,
                           roman: Bool = false, in input: InputSession = session) -> Bool {
            switch input.route(vk: 32, flags: flags, time: time, table: table, roman: roman, caret: { caret }) {
            case .pass: return false
            case .engine(32, _): return true
            default: fatalError("Space was remapped unexpectedly")
            }
        }
        precondition(!imeTakesSpace(NSNotFound), "Quick Look")
        precondition(imeTakesSpace(0) && imeTakesSpace(4), "editing in Finder")
        precondition(imeTakesSpace(nil), "a failed selection query must not disable typing")
        precondition(!imeTakesSpace(0, time: nil) && !imeTakesSpace(0, roman: true))
        precondition(imeTakesSpace(NSNotFound, flags: .shift), "preserve the Shift+Space binding")

        // The tap must not replace the next key while a chord is still undecided.
        session.perform {
            session.sent(1)
            precondition(imeTakesSpace(NSNotFound))
            session.perform {
                session.answered(1)
                precondition(!session.apply(space, answeringDown: true))
            }
        }
        precondition(!published.contains(true) && imeTakesSpace(NSNotFound))
        session.perform { _ = session.apply(unboundUp, answeringDown: false) }
        precondition(published.last == true && !imeTakesSpace(NSNotFound))

        // A pending conversion can still own Space even when nothing is visible.
        let pending = YRMessage.parse(#"{"phase":"empty","pending":true}"#)!
        session.perform { _ = session.apply(pending, answeringDown: false) }
        precondition(imeTakesSpace(NSNotFound))
        session.reset()

        // The selection query can start a composition before it returns.
        let route = session.route(vk: 32, flags: [], time: 5, table: table, roman: false) {
            session.perform { precondition(session.apply(kana, answeringDown: false)) }
            return NSNotFound
        }
        guard case .engine(32, _) = route else { fatalError("Quick Look interrupted composition") }
        precondition(!kana.composition.isEmpty)
        session.reset()
        precondition(session.takeMarkedText() == .text(kana.composition), "preserve the user's text")

        // Observe requests to display or clear a mark, without requiring a particular
        // point at which the session decides whether a placeholder is needed.
        func down(_ input: InputSession, _ message: YRMessage, vk: UInt32 = 32) -> Bool {
            let ticket = input.placeholderTicket(for: .engine(vk, 1), flags: [])
            if input.apply(message, answeringDown: true) { return true }
            return ticket.map(input.beginPlaceholder) ?? false
        }
        for (id, needsMark) in [
            ("com.apple.finder", false), ("com.apple.TextEdit", false),
            ("com.microsoft.Excel", true), ("com.google.Chrome", true), ("com.microsoft.edgemac", true), ("com.microsoft.VSCode", true)
        ] {
            let input = InputSession(.running(id)) { _ in }
            if id != "com.apple.finder" {
                precondition(imeTakesSpace(NSNotFound, in: input), "unexpected Quick Look in \(id)")
            }
            precondition(down(input, space) == needsMark, "unexpected mark on Space in \(id)")
            precondition(input.apply(unboundUp, answeringDown: false) == needsMark, "clear unused mark in \(id)")
            precondition(input.takeMarkedText() == .none, "unbound Space left text in \(id)")
        }

        for id in ["com.microsoft.Excel", "com.google.Chrome"] {
            let input = InputSession(.running(id)) { _ in }
            let stale = input.placeholderTicket(for: .engine(0x53, 1), flags: [])
            input.reset()
            // A new chord is being judged when an old reply arrives. The old
            // mark must not overwrite it, even when the field is empty again.
            let current = input.placeholderTicket(for: .engine(0x53, 2), flags: [])
            _ = input.apply(sDown, answeringDown: true)
            precondition(!(stale.map(input.beginPlaceholder) ?? false), "late mark in \(id)")
            precondition(current.map(input.beginPlaceholder) == true, "literal s would leak in \(id)")
            precondition(input.apply(sUp, answeringDown: false))
            precondition(input.takeMarkedText() == .text(sUp.composition) && !sUp.composition.isEmpty,
                         "replace the mark with kana in \(id)")
        }

        let excel = InputSession(.running("com.microsoft.Excel")) { _ in }
        precondition(!down(excel, thumb, vk: 0x1D), "a JIS thumb alone must not open the cell")
        excel.reset()
        for route in [KeyRoute.command("send_right"), .engine(0x53, 1)] {
            let ticket = excel.placeholderTicket(for: route, flags: .command)
            _ = excel.apply(sDown, answeringDown: true)
            precondition(!(ticket.map(excel.beginPlaceholder) ?? false), "shortcut started editing")
            excel.reset()
        }

        let browser = InputSession(.chromium) { _ in }
        precondition(down(browser, boundDown))
        precondition(!browser.apply(boundUp, answeringDown: false) && !boundUp.commit.isEmpty)
        precondition(browser.takeMarkedText() == .none, "committed text must not be inserted twice")

        for input in [browser, excel] {
            precondition(down(input, thumb))
            let redraw = input.apply(letter, answeringDown: true)
            precondition(!redraw || !letter.composition.isEmpty, "do not clear the mark during a chord")
            _ = input.apply(released, answeringDown: false)
            _ = input.apply(kana, answeringDown: false)
            precondition(input.takeMarkedText() == .text(kana.composition), "chord must replace the mark")
            input.reset()
        }

        // Ctrl+D mapped to send_right must wait behind earlier keys.
        func controlD() -> KeyRoute {
            browser.route(vk: 0x44, flags: .control, time: 10, table: table, roman: false) { nil }
        }
        guard case .command("send_right") = controlD() else { fatalError("Ctrl+D binding lost") }
        browser.sent(1)
        browser.sent(2)
        browser.answered(1)
        browser.reset()
        guard case .engine(0x44, _) = controlD() else { fatalError("Ctrl+D overtook the second request") }
        browser.reset(disconnected: true)
        guard case .command("send_right") = controlD() else { fatalError("Ctrl+D binding lost") }
        print("InputSession: ok")
    }
}
