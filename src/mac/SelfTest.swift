// Yuragi --selftest <engine.json>: what the installer runs before it switches versions
// (DESIGN「インストールと更新」 3). Starts the engine of that engine.json, converts once and ends it.
// The same steps and exit codes as the Windows broker's (src/broker/support.cpp SelfTest).
import Foundation

enum SelfTest {
    static func run(_ engineJson: String) -> Int32 {
        Launch.config = URL(fileURLWithPath: engineJson)
        guard let (child, _) = Launch.python("args") else { return end(5, "engine.json unreadable") }
        let toEngine = Pipe(), fromEngine = Pipe()
        child.standardInput = toEngine
        child.standardOutput = fromEngine
        do { try child.run() } catch { return end(5, "the engine could not be started: \(error.localizedDescription)") }
        let arrived = NSCondition()
        var lines: [String] = [], closed = false
        Thread.detachNewThread {
            Engine.lines(of: fromEngine.fileHandleForReading, raw: { _ in }) { line in
                arrived.lock(); lines.append(line); arrived.signal(); arrived.unlock()
            }
            arrived.lock(); closed = true; arrived.signal(); arrived.unlock()
        }
        /// The engine's next line as JSON. nil: none by the deadline, or its output ended.
        func read(_ deadline: Date) -> [String: Any]? {
            arrived.lock()
            defer { arrived.unlock() }
            while lines.isEmpty { if closed || !arrived.wait(until: deadline) { return nil } }
            return (try? JSONSerialization.jsonObject(with: Data(lines.removeFirst().utf8))) as? [String: Any] ?? [:]
        }
        func write(_ line: String) { try? toEngine.fileHandleForWriting.write(contentsOf: Data((line + "\n").utf8)) }
        func stop(_ code: Int32, _ why: String) -> Int32 {
            try? toEngine.fileHandleForWriting.close()
            let deadline = Date(timeIntervalSinceNow: 10)
            while child.isRunning && Date() < deadline { usleep(50_000) }
            if child.isRunning { kill(child.processIdentifier, SIGKILL) }
            return end(code, why)
        }

        var deadline = Date(timeIntervalSinceNow: 600)  // broker_core.h ENGINE_START_MS
        while true {
            guard let message = read(deadline) else { return stop(1, "the engine was not ready") }
            if message["ready"] as? Bool == true { break }
        }
        var sent = 0, answered = 0, converted = false
        func send(_ op: String, _ vk: Int, _ t: Int) {
            sent += 1
            write("{\"sid\":1,\"seq\":\(sent),\"op\":\"\(op)\",\"vk\":\(vk),\"t\":\(t)}")
        }
        write("{\"op\":\"open\",\"sid\":1}")
        // かいはつ on the NICOLA-A plain layer, then Space: one conversion.
        for (i, vk) in [0x57, 0x4C, 0x48, 0x4F, 0x20].enumerated() {
            send("down", vk, i * 300)
            send("up", vk, i * 300 + 20)
        }
        deadline = Date(timeIntervalSinceNow: 15)  // a conversion that needs the LM can wait up to 10 s
        while true {
            guard let message = read(deadline) else { return stop(4, "no reply from the engine") }
            if message["seq"] == nil { continue }
            if message["error"] as? Bool == true { return stop(2, "the conversion request failed") }
            answered += 1
            if message["converted"] as? Bool == true { converted = true }
            if answered < sent { continue }
            guard message["pending"] as? Bool == true, let timer = message["timer"] as? Int else { break }
            usleep(10_000)
            send("timeout", 0, timer)
        }
        return converted ? stop(0, "converted") : stop(2, "the conversion did not convert")
    }

    private static func end(_ code: Int32, _ why: String) -> Int32 {
        print("selftest: \(why)")
        return code
    }
}
