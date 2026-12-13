// What the settings window shows, as the Python side gives it (yuragi/ime/admin_service.py).
import SwiftUI

struct Outcome: Decodable {
    var ok: Bool
    var message: String
}

struct ImportPreview: Decodable, Identifiable {
    var count: Int
    var optional: Int
    var summary: String
    var details: String
    var token: String
    var id: String { token }
}

struct Word: Decodable, Identifiable, Hashable {
    var reading: String
    var surface: String
    var pos: String
    var cost: Int
    var id: String { reading + "\t" + surface }
}

struct Learned: Decodable, Identifiable, Hashable {
    var reading: String
    var surface: String
    var when: String
    var word: Bool
    var id: String { reading + "\t" + surface }
}

struct Setting: Decodable, Identifiable {
    var name: String
    var label: String
    var help: String
    var value: String
    var choices: [String]
    /// The choices are the steps of a range, in order.
    var slider: Bool
    var id: String { name }
}

struct Everything: Decodable {
    var words: [Word]
    var learned: [Learned]
    var counts: String
    var settings: [Setting]
    var pos: [String]
    var default_cost: Int
}

struct Status: Decodable {
    var engine: String
    var rows: [[String]]
}

struct KeyRow: Decodable, Identifiable {
    var key: String
    var label: String
    var cells: [String]
    var id: String { key }
}

struct KeyTable: Decodable {
    var keyboard: String
    var modifiers: String
    var presets: [String]
    var selected: Int
    var custom: Bool
    var name: String
    var notes: [String]
    var phases: [String]
    var rows: [KeyRow]
}

struct PhaseChoice: Decodable, Identifiable {
    var id: String
    var label: String
    var allowed: Bool
    var picked: String
    var now: String
    var choices: [String]
}

struct KeyDetail: Decodable {
    var key: String
    var label: String
    var phases: [PhaseChoice]
}

struct Pressed: Decodable {
    var ok: Bool
    var message: String
    var key: String?
}

@MainActor
final class Model: ObservableObject {
    @Published var words: [Word] = []
    @Published var learned: [Learned] = []
    @Published var counts = ""
    @Published var settings: [Setting] = []
    @Published var pos: [String] = []
    @Published var defaultCost = 0
    @Published var status: Status?
    @Published var keys: KeyTable?
    @Published var detail: KeyDetail?
    /// The last action's result, shown at the bottom of the window.
    @Published var notice: Outcome?
    /// The Python side could not be reached.
    @Published var unavailable = false

    private let service = Service()

    private func get<T: Decodable>(_ op: String, _ args: [String: Any] = [:]) async -> T? {
        let data = await service.call(op, args)
        unavailable = data == nil
        guard let data else { return nil }
        if let value = try? JSONDecoder().decode(T.self, from: data) { return value }
        // A request that failed answers with why.
        if let outcome = try? JSONDecoder().decode(Outcome.self, from: data) { notice = outcome }
        return nil
    }

    func previewImport(_ path: String) async -> ImportPreview? {
        await get("preview_import", ["path": path])
    }

    func reload() async {
        guard let all: Everything = await get("state") else { return }
        words = all.words
        learned = all.learned
        counts = all.counts
        settings = all.settings
        pos = all.pos
        defaultCost = all.default_cost
    }

    func loadStatus() async {
        if let now: Status = await get("status") { status = now }
    }

    /// A change: its result goes to the bottom of the window (unless `quiet`), and the lists are read again.
    @discardableResult
    func act(_ op: String, _ args: [String: Any] = [:], quiet: Bool = false) async -> Outcome {
        let outcome: Outcome = await get(op, args) ?? Outcome(ok: false, message: "ゆらぎの設定を読み書きできません")
        if !quiet || !outcome.ok { notice = outcome }
        await reload()
        keys = nil  // the keys typing uses may have changed: the key pane reads them again
        return outcome
    }

    // -- keys ------------------------------------------------------------------------------

    private var keyLayout = Keys.keyboard(0)

    func loadKeys(selected key: String?, keyboard: String? = nil) async {
        if let keyboard { keyLayout = keyboard }
        if let table: KeyTable = await get("keys", ["keyboard": keyLayout]) { keys = table }
        if let key, keys?.rows.contains(where: { $0.key == key }) == true {
            detail = await get("key_detail", ["key": key])
        } else {
            detail = nil
        }
    }

    func keyAct(_ op: String, _ args: [String: Any] = [:], selected key: String?) async {
        let outcome: Outcome = await get(op, args) ?? Outcome(ok: false, message: "ゆらぎの設定を読み書きできません")
        notice = outcome
        await loadKeys(selected: key)
        await reload()  // the first pane lists the user's own keys by name
    }

    func press(_ vk: UInt32, _ mods: [String], _ keyboard: String) async -> Pressed {
        let result: Pressed = await get("key_press", ["vk": Int(vk), "mods": mods, "keyboard": keyboard])
            ?? Pressed(ok: false, message: "ゆらぎの設定を読み書きできません", key: nil)
        if result.ok { keyLayout = keyboard }
        return result
    }
}
