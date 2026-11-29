// The Yuragi input program (docs/MACOS.md §4.2). The OS starts it when its input source is selected.
import Cocoa
import InputMethodKit
import notify

signal(SIGPIPE, SIG_IGN)  // an engine that is gone must not end this process
if CommandLine.arguments.count == 3, CommandLine.arguments[1] == "--selftest" { exit(SelfTest.run(CommandLine.arguments[2])) }
if CommandLine.arguments.count == 2, CommandLine.arguments[1] == "--register" { exit(Register.run()) }
Log.write("start pid \(getpid())")
let server = IMKServer(name: Bundle.main.infoDictionary?["InputMethodConnectionName"] as? String,
                       bundleIdentifier: Bundle.main.bundleIdentifier)
if server == nil { Log.write("IMKServer not created") }
Engine.shared.start()
Peers.shared.start()
KeyTap.shared.start(ask: false)
// The OS tells nothing about Accessibility given later (Input Monitoring starts this process again), but tccd
// posts this whenever a privacy permission changes (MACOS.md §6.2): the tap is tried again then.
var permissionToken: Int32 = 0
notify_register_dispatch("com.apple.tcc.access.changed", &permissionToken, .main) { _ in KeyTap.shared.start(ask: false) }
NSApplication.shared.run()
