// One input field's side of the input program (MACOS.md §4.2): takes the keys, asks the engine,
// draws the text being converted, commits.
import Carbon
import Cocoa
import InputMethodKit

/// DESIGN「定数」 CONTEXT_CHARS: the code points of left context an input start carries.
let contextChars = 200
/// DESIGN「定数」 KEY_BUDGET_MS: how long one key may keep the application waiting.
let keyBudget = 0.2
/// Marked text for an eaten key that shows nothing yet (the chord is still being judged): a zero
/// width space. Chromium types the key's own character when an eaten key leaves no marked text
/// and inserts nothing (docs/MACOS.md §6.4).
let waitingMark = "\u{200B}"

@objc(YuragiController)
final class YuragiController: IMKInputController, EngineSession, KeyReceiver {
    /// A key down: from handle(), or one the event tap took (KeyTap).
    private struct Down {
        let code: UInt16
        let vk: UInt32?  // nil: a key the engine has no name for
        let flags: NSEvent.ModifierFlags
        let keyboard: String  // the engine's name for the keyboard it was typed on (MACOS.md §5.1)
        let t: UInt64?  // when it really went down; nil: the tap did not see it (a program made it)
    }

    private var sid = 0
    private lazy var input = InputSession(.running(field?.bundleIdentifier())) { [weak self] quiet in
        if let self = self { KeyTap.shared.settled(self, quiet) }
    }
    // handle() is entered again while the application is being called (a reply is being shown, or
    // an outer handle() waits): each one's down and its answer are kept by request number.
    private var asked: Set<Int> = []  // the downs handle() is waiting for
    private var answers: [Int: (eat: Bool, again: Bool)] = [:]  // what their replies said
    // The downs the engine has not decided. One it decides later (eat_pending) was eaten: it is sent
    // to the application if the engine passes it then (resolved_keys).
    private var undecided: [Int: (code: UInt16, flags: NSEvent.ModifierFlags)] = [:]
    private var applied = 0  // the changes of what is shown: a newer one ends the calls of an older one
    private var ignoreBefore = 0  // replies to requests older than this change nothing (a reset followed)
    private var roman = false
    private var timer: DispatchSourceTimer?
    private var suggestTimer: DispatchSourceTimer?
    private var lastSent = 0  // the newest request: a suggestion answered after it is stale
    private var focusStart = 0  // UTF-16 offset of the focused clause in the marked text
    private var noticed = false  // the notice was shown since this field became active
    private var lastCommit: (seq: Int, text: String)?  // for the engine to tell that the input goes on from it

    override init!(server: IMKServer!, delegate: Any!, client inputClient: Any!) {
        super.init(server: server, delegate: delegate, client: inputClient)
        sid = Engine.shared.open(self)
    }

    deinit { Engine.shared.close(sid) }

    private var field: IMKTextInput? { client() }

    // -- keys ---------------------------------------------------------------------------

    override func handle(_ event: NSEvent!, client sender: Any!) -> Bool {
        guard let event = event, event.type == .keyDown else { return false }
        return input.perform {
            let tap = KeyTap.shared
            let real = tap.arrive(event.keyCode, time: UInt64(max(0, event.timestamp) * 1000), receiver: self)
            // The OS already handled 英数・かな. Passing them types a space in some clients.
            if real?.made == true || Keys.thumbs[event.keyCode] != nil {
                tap.settle(event.keyCode, vk: 0, sentTo: nil)
                return Keys.thumbs[event.keyCode] != nil
            }
            let keyboard = Keys.keyboard(real?.keyboard ?? 0)
            let key = Down(code: event.keyCode, vk: Keys.vk(event.keyCode, on: keyboard),
                           flags: event.modifierFlags, keyboard: keyboard, t: real?.t)
            return decide(key) { sent in
                tap.settle(key.code, vk: key.vk ?? 0, sentTo: sent ? self : nil)
            }
        }
    }

    func keyTaken(code: UInt16, vk: UInt32, flags: UInt, t: UInt64) {
        let key = Down(code: code, vk: vk, flags: NSEvent.ModifierFlags(rawValue: flags), keyboard: "jis106", t: t)
        input.perform {
            if !decide(key, settle: { _ in }) { Keys.send(code: code) }
        }
    }

    private func route(_ key: Down) -> KeyRoute {
        let engine = Engine.shared
        let route = input.route(vk: key.vk, flags: key.flags, time: engine.state == .ready ? key.t : nil,
                           table: engine.table?.forKeyboard(key.keyboard), roman: roman) {
            let caret = self.field?.selectedRange().location
            if Log.debug { Log.write("shortcut query: missing selection \(caret == NSNotFound)") }
            return caret
        }
        if Log.debug { Log.write("route \(key.code) \(route)") }
        return route
    }

    // Settle the physical down exactly once, before waiting. Its up may already be queued.
    private func decide(_ key: Down, settle: (Bool) -> Void) -> Bool {
        let target = route(key)
        let ticket = input.placeholderTicket(for: target, flags: key.flags)
        switch target {
        case .pass:
            settle(false)
            notice(key)
            return false
        case .command(let command):
            settle(false)
            guard let field = field else { return false }
            let sent = YRKeyTable.sentVk(command)
            if sent != 0 {
                guard Keys.canSend(sent) else { return false }
                if let ticket = ticket { mark(field, ticket) }
            }
            return run(command, field)
        case .engine(let vk, let time):
            let seq = send(key, vk, time)
            settle(true)
            var answer = self.answer(to: seq)
            // KEYBIND §7.6: the reply ran a command. Retry once in the resulting phase.
            if answer?.again == true {
                guard case .engine(let vk, let time) = route(key) else { return false }
                answer = self.answer(to: send(key, vk, time))
            }
            let eat = answer?.eat ?? true
            if eat, let ticket = ticket, let field = field { mark(field, ticket) }
            return eat
        }
    }

    private func mark(_ field: IMKTextInput, _ ticket: Int) {
        guard input.beginPlaceholder(ticket) else { return }
        applied += 1
        field.setMarkedText(waitingMark, selectionRange: NSRange(location: 1, length: 0),
                            replacementRange: NSRange(location: NSNotFound, length: NSNotFound))
    }

    /// Waits for the reply to a down that was sent: nil when none came within the key budget.
    private func answer(to seq: Int) -> (eat: Bool, again: Bool)? {
        let answered = Engine.shared.wait(until: Date(timeIntervalSinceNow: keyBudget)) { !self.input.waiting.contains(seq) }
        asked.remove(seq)
        let answer = answers.removeValue(forKey: seq)
        if !answered { Log.write("no reply within the key budget") }
        if Log.debug { Log.write("handled seq \(seq) eat \(answer.map { "\($0.eat)" } ?? "none") again \(answer?.again ?? false)") }
        return answer
    }

    private func send(_ key: Down, _ vk: UInt32, _ t: UInt64) -> Int {
        let engine = Engine.shared
        let flags = key.flags
        var request: [String: Any] = ["op": "down", "vk": vk, "keyboard": key.keyboard,
                                      "t": t, "mods": Keys.mods(flags)]
        if flags.contains(.capsLock) { request["caps_lock"] = true }
        // The context calls the application, and handle() may be entered for the next key:
        // the number is taken after it, so the downs reach the engine in their order.
        if input.phase == .empty { addContext(&request) }
        let seq = engine.nextSeq()
        request["seq"] = seq
        input.sent(seq)
        // Register before send: even a synchronous reply from the watcher belongs to this down.
        asked.insert(seq)
        undecided[seq] = (key.code, flags)
        lastSent = seq
        engine.send(sid, request)
        if Log.debug {
            Log.write("down \(key.code) on \(key.keyboard) seq \(seq) phase \(input.phase.rawValue) late \(Int(nowMs()) - Int(t))")
        }
        return seq
    }

    /// DESIGN「通信」: the text left of the caret when an input starts, and the commit it follows.
    private func addContext(_ request: inout [String: Any]) {
        // Terminal answers with the text on its screen, prompt included (MACOS.md §6.4).
        guard let field = field, input.client != .terminal else { return }
        let caret = field.selectedRange().location
        var left: String?
        if caret != NSNotFound {
            let units = min(caret, 2 * contextChars)
            let text = units == 0 ? "" : field.attributedSubstring(from: NSRange(location: caret - units, length: units))?.string
            left = text.map { String(String.UnicodeScalarView($0.unicodeScalars.suffix(contextChars))) }
        }
        request["left_context"] = left ?? NSNull()
        if Log.debug { Log.write("context \(left.map { "\($0.count)" } ?? "none") follows \(lastCommit.map { left == nil || left!.hasSuffix($0.text) } ?? false)") }
        if let last = lastCommit {
            // null: the caret is not where that commit ended.
            request["after_commit_seq"] = (left == nil || left!.hasSuffix(last.text)) ? last.seq : NSNull()
        }
    }

    /// DESIGN「小さな表示」: a character key typed for kana while nothing converts, once per field.
    private func notice(_ key: Down) {
        guard !roman, !noticed, let problem = Engine.shared.problem, let field = field,
              key.flags.intersection([.command, .control, .option]).isEmpty,
              let vk = key.vk, vk >= 0x30 else { return }
        noticed = true
        var caret = NSRect.zero
        field.attributes(forCharacterIndex: 0, lineHeightRectangle: &caret)
        CandidateWindow.shared.notice(problem, at: caret)
    }

    func keyUp(code: UInt16, vk: UInt32, t: UInt64) {
        if Log.debug { Log.write("up \(code) t \(t)") }
        request("up", ["vk": vk, "mods": [String](), "t": t])
    }

    private func request(_ op: String, _ extra: [String: Any] = [:]) {
        let seq = Engine.shared.nextSeq()
        var message: [String: Any] = ["seq": seq, "op": op, "t": nowMs()]
        message.merge(extra) { _, new in new }
        input.sent(seq)
        lastSent = seq
        Engine.shared.send(sid, message)
    }

    // -- the engine's answers --------------------------------------------------------------

    func receive(_ m: YRMessage) {
        input.perform { apply(m) }
    }

    private func apply(_ m: YRMessage) {
        if m.event == "lm_done" { request("resolve") }
        // DESIGN「見えている文字の確定」: the engine ended, and every conversion with it.
        if m.event == "reset" || m.state == "down" { engineLost() }
        if m.event == "state" { noticed = false }
        guard m.hasSeq else { return }
        let seq = Int(m.seq)
        input.answered(seq)
        // DESIGN「打鍵の処理」4: the engine did not get this request (it is starting or down):
        // its key goes to the application.
        if !m.state.isEmpty {
            undecided[seq] = nil
            if asked.contains(seq) { answers[seq] = (false, false) }
            return
        }
        if Log.debug {
            Log.write("reply \(seq) eat \(m.hasEat ? "\(m.eat)" : "none") commit \(m.commit.count) shown \(m.composition.count)"
                      + " phase \(m.phase.rawValue) global \(m.global) again \(m.again)")
        }
        if m.hasEat {
            let eat = m.eat || m.eatPending
            if !m.eatPending { undecided[seq] = nil }
            if asked.contains(seq) { answers[seq] = (eat, m.again) } else if !eat { Log.write("a late reply passed its key: lost") }
        }
        if seq < ignoreBefore { return }
        guard let field = field else { return }
        // While the application is called, the OS may give the next key: handle() is entered, and
        // its reply comes here before this one is done. So everything this object keeps is brought
        // up to date first, the application is called after that, and each call is followed by a
        // look at `applied`: when a newer change was shown meanwhile, the rest of this one is left.
        if m.suggestionOnly {
            // Only the window and the next deadline; nothing if a key went out since.
            if seq == lastSent {
                applied += 1
                setSuggestTimer(m.hasSuggestAt ? m.suggestAt : nil)
                showCandidates(m, field, applied)
            }
            return
        }
        applied += 1
        let mine = applied
        if m.error {
            input.reset()
            setTimer(nil)
            setSuggestTimer(nil)
            CandidateWindow.shared.hide()
            commitShown(field)
            return
        }
        let commit = m.commit
        if !commit.isEmpty { lastCommit = (seq, commit) }
        let marked = input.apply(m, answeringDown: !asked.isEmpty) ? markedText(m) : nil
        setSuggestTimer(m.hasSuggestAt ? m.suggestAt : nil)
        setTimer(input.deadline)

        let nowhere = NSRange(location: NSNotFound, length: NSNotFound)
        if !commit.isEmpty { field.insertText(commit, replacementRange: nowhere) }
        if let marked = marked, mine == applied {
            field.setMarkedText(marked.text, selectionRange: NSRange(location: marked.caret, length: 0),
                                replacementRange: nowhere)
        }
        if mine == applied { showCandidates(m, field, mine) }
        // KEYBIND §7.2: the key of a reply whose command ran is eaten.
        if !m.global.isEmpty, run(m.global, field), asked.contains(seq) { answers[seq]?.eat = true }
        for key in m.resolvedKeys {
            guard let down = undecided.removeValue(forKey: Int(key.seq)) else { continue }
            if !key.global.isEmpty { run(key.global, field) } else if !key.eat { Keys.send(code: down.code, down.flags) }
        }
    }

    private func showCandidates(_ m: YRMessage, _ field: IMKTextInput, _ mine: Int) {
        guard m.showsCandidates else { CandidateWindow.shared.hide(); return }
        var caret = NSRect.zero
        field.attributes(forCharacterIndex: m.suggesting ? 0 : focusStart, lineHeightRectangle: &caret)
        guard mine == applied else { return }  // asking the position called the application
        if Log.debug { Log.write("candidates \(m.candidates.count) selected \(m.candIndex) suggesting \(m.suggesting) at \(Int(caret.minX)),\(Int(caret.minY)) h \(Int(caret.height))") }
        CandidateWindow.shared.show(
            CandidateList(items: m.candidates, notes: m.candidateNotes, selected: m.candIndex, page: m.page,
                          hasNextPage: m.hasNextPage, suggesting: m.suggesting,
                          suggestionHint: m.suggestionHint), at: caret)
    }

    /// A 「常時」 command the input program runs itself (KEYBIND §7.5): from the engine's reply, or
    /// for a key that did not go to the engine. false: it did not run.
    @discardableResult
    private func run(_ command: String, _ field: IMKTextInput) -> Bool {
        let kana = "com.apple.inputmethod.Japanese"  // MACOS.md §4.3
        switch command {
        case "ime_toggle": roman ? field.selectMode(kana) : leaveKana(field)
        case "ime_on": if roman { field.selectMode(kana) }
        case "ime_off": if !roman { leaveKana(field) }
        case "mode_hiragana", "mode_katakana", "mode_full_alnum":
            if roman { field.selectMode(kana) }
            request("set_mode", ["mode": String(command.dropFirst("mode_".count))])
        case "open_settings": Engine.shared.openSettings()
        case "open_word_register": Engine.shared.openSettings(pane: "words")
        default:
            let vk = YRKeyTable.sentVk(command)
            if vk == 0 { Log.write("command \(command) not handled yet") }
            guard Keys.canSend(vk) else { return false }
            // Once the pressed key is answered: the waiting mark it got goes, then the key is sent.
            DispatchQueue.main.async {
                if self.input.marked == .waiting, let field = self.field {
                    self.applied += 1
                    self.input.perform { self.commitShown(field) }
                }
                Keys.send(vk)
            }
        }
        return true
    }

    /// To the Roman mode. Where the user has not enabled it, the 英数 key is made for the OS,
    /// which changes to the Roman input source used last (MACOS.md §4.3).
    private func leaveKana(_ field: IMKTextInput) {
        let mode = Bundle.main.bundleIdentifier! + ".Roman"
        // No list at all when nothing matches.
        let enabled = TISCreateInputSourceList([kTISPropertyInputSourceID: mode] as CFDictionary, false)?.takeRetainedValue() as NSArray?
        if (enabled?.count ?? 0) > 0 || !Keys.send(code: Keys.eisu) { field.selectMode("com.apple.inputmethod.Roman") }
    }

    private func engineLost() {
        applied += 1
        input.reset(disconnected: true)
        undecided.removeAll()
        setTimer(nil)
        setSuggestTimer(nil)
        CandidateWindow.shared.hide()
        if let field = field { commitShown(field) }
    }

    /// The text being converted: a thick underline under the focused clause, a thin one elsewhere.
    /// Before the conversion, and the clause whose reading is edited: a thin one and no clauses, as
    /// the system's input method (MACOS.md §6.4): a focused clause becomes the application's selection.
    /// Also where the candidate window goes (`focusStart`).
    private func markedText(_ m: YRMessage) -> (text: NSAttributedString, caret: Int) {
        let text = m.composition
        let scalars = Array(text.unicodeScalars)
        func utf16(_ codePoints: Int) -> Int {
            scalars.prefix(max(0, codePoints)).reduce(0) { $0 + $1.utf16.count }
        }
        let length = (text as NSString).length
        let marked = NSMutableAttributedString(string: text)
        if length > 0 {
            marked.addAttribute(.underlineStyle, value: NSUnderlineStyle.single.rawValue,
                                range: NSRange(location: 0, length: length))
        }
        var caret = length
        focusStart = 0
        let editing = m.phase == .editing
        for (index, value) in m.segments.enumerated() where m.converted {
            let from = min(utf16(value.rangeValue.location), length)
            let to = min(utf16(value.rangeValue.location + value.rangeValue.length), length)
            guard to > from else { continue }
            let focused = index == m.focus
            if !(focused && editing) {
                marked.addAttributes([.underlineStyle: (focused ? NSUnderlineStyle.thick : .single).rawValue,
                                      .markedClauseSegment: index], range: NSRange(location: from, length: to - from))
            }
            if focused {
                focusStart = from
                if editing { caret = to }
            }
        }
        if m.caret >= 0 { caret = min(utf16(m.caret), length) }
        return (marked, caret)
    }

    private func setTimer(_ at: UInt64?) {
        timer?.cancel()
        timer = nil
        guard let at = at else { return }
        let source = DispatchSource.makeTimerSource(queue: .main)
        let now = nowMs()
        source.schedule(deadline: .now() + .milliseconds(Int(at > now ? at - now : 0)))
        source.setEventHandler { [weak self] in
            guard let self = self else { return }
            self.timer = nil
            self.request("timeout", ["t": max(at, nowMs())])
        }
        timer = source
        source.resume()
    }

    /// DESIGN「タイマー」: predictions are asked for at the engine's deadline, unless a key is being answered.
    private func setSuggestTimer(_ at: UInt64?) {
        suggestTimer?.cancel()
        suggestTimer = nil
        guard let at = at else { return }
        let source = DispatchSource.makeTimerSource(queue: .main)
        let now = nowMs()
        source.schedule(deadline: .now() + .milliseconds(Int(at > now ? at - now : 0)))
        source.setEventHandler { [weak self] in
            guard let self = self else { return }
            self.suggestTimer = nil
            if self.input.waiting.isEmpty { self.request("suggest") }
        }
        suggestTimer = source
        source.resume()
    }

    // -- ending the input -------------------------------------------------------------------

    private func commitShown(_ field: IMKTextInput) {
        switch input.takeMarkedText() {
        case .none: return
        case .waiting:
            field.setMarkedText("", selectionRange: NSRange(location: 0, length: 0),
                                replacementRange: NSRange(location: NSNotFound, length: NSNotFound))
        case .text(let text):
            field.insertText(text, replacementRange: NSRange(location: NSNotFound, length: NSNotFound))
        }
    }

    /// The OS ends the input (a click, another field, another input source): what is on screen is
    /// committed as it is, and the engine starts afresh.
    override func commitComposition(_ sender: Any!) {
        input.perform {
            applied += 1
            CandidateWindow.shared.hide()
            setSuggestTimer(nil)
            if input.needsReset {
                setTimer(nil)
                input.reset()
                undecided.removeAll()
                request("reset")
                ignoreBefore = lastSent
            }
            if let field = (sender as? IMKTextInput) ?? field { commitShown(field) }
        }
    }

    // -- the input menu (DESIGN「メニュー」) ----------------------------------------------------

    override func menu() -> NSMenu! {
        let menu = NSMenu()
        func add(_ title: String, _ action: Selector?) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        if !KeyTap.shared.running {
            add("「入力監視」と「アクセシビリティ」の許可が要ります", nil)
            add("許可の設定を開く", #selector(openPermission(_:)))
        } else if Engine.shared.state == .down {
            add("もう一度試す", #selector(retry(_:)))
        } else if Engine.shared.state == .starting {
            add("（変換の準備をしています）", nil)
        }
        // A menu without items makes the OS end the input after every change of the marked text.
        add("設定を開く", #selector(openSettings(_:)))
        return menu
    }

    @objc func openPermission(_ sender: Any?) {
        KeyTap.shared.start(ask: true)
        let pane = CGPreflightListenEventAccess() ? "Privacy_Accessibility" : "Privacy_ListenEvent"
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc func openSettings(_ sender: Any?) { Engine.shared.openSettings() }

    @objc func retry(_ sender: Any?) { Engine.shared.retry() }

    override func activateServer(_ sender: Any!) {
        if Log.debug { Log.write("activate sid \(sid) roman \(roman)") }
        noticed = false
        Engine.shared.start()
        KeyTap.shared.start(ask: true)
        KeyTap.shared.listen(self, input, active: true, kana: !roman)
        super.activateServer(sender)
    }

    override func deactivateServer(_ sender: Any!) {
        if Log.debug { Log.write("deactivate sid \(sid)") }
        KeyTap.shared.listen(self, input, active: false, kana: false)
        commitComposition(sender)
        super.deactivateServer(sender)
    }

    override func setValue(_ value: Any!, forTag tag: Int, client sender: Any!) {
        if tag == kTextServiceInputModePropertyTag, let mode = value as? String {
            if Log.debug { Log.write("mode \(mode) sid \(sid)") }
            let nowRoman = mode == "com.apple.inputmethod.Roman"
            if nowRoman && !roman { commitComposition(sender) }
            roman = nowRoman
            KeyTap.shared.listen(self, input, active: true, kana: !roman)
        }
        super.setValue(value, forTag: tag, client: sender)
    }

    override func recognizedEvents(_ sender: Any!) -> Int { Int(NSEvent.EventTypeMask.keyDown.rawValue) }
}
