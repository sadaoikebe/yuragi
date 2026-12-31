// The guide to the two permissions Yuragi needs (docs/MACOS.md §6.2): both at once, whether each is given, and
// how to give it on this version of macOS. The user gives them in System Settings; this opens its pages.
import SwiftUI

struct PermissionState: Equatable {
    var inputMonitoring = false, control = false
    static var now: PermissionState {
        PermissionState(inputMonitoring: CGPreflightListenEventAccess(), control: AXIsProcessTrusted())
    }
}

/// What to do on a page of System Settings, in the words macOS shows there: Japanese, or English when
/// the Mac is not in Japanese.
struct PermissionStep {
    let name: String
    let lines: [String]
    var note: String?

    static func inputMonitoring(ja: Bool) -> PermissionStep {
        PermissionStep(name: ja ? "入力監視" : "Input Monitoring", lines: [
            "一覧で「Yuragi」をオンにします。",
            "「\(ja ? "終了して再度開く" : "Quit & Reopen")」をクリックします。"])
    }

    static func control(_ os: OperatingSystemVersion, ja: Bool) -> PermissionStep {
        if (os.majorVersion, os.minorVersion) >= (27, 3) {
            return PermissionStep(name: ja ? "システムとアプリの保護の上書き" : "System & App Protection Override", lines: [
                "＋ をクリックして、「\(ja ? "最近の要求" : "Recently Requested")」にある「Yuragi」を選択します。",
                "「\(ja ? "システム保護を上書き" : "Override System Protections")」をクリックします。",
                "表示された項目を確認し、それぞれ「OK」をクリックします。",
                "「\(ja ? "システムとアプリの保護の上書きを許可" : "Allow System & App Protection Override")」をクリックし、Mac のパスワードを入力します。",
            ], note: "「\(ja ? "アプリを選択" : "Choose Apps")」をクリックしてしまった場合は、一覧で「Yuragi」を選択し、− をクリックして削除してから、手順 1 に戻ってください。")
        }
        let name = os.majorVersion >= 27
            ? (ja ? "デバイスの制御とデータへのアクセス" : "Device Control and Data Access")
            : (ja ? "アクセシビリティ" : "Accessibility")
        return PermissionStep(name: name, lines: ["一覧で「Yuragi」をオンにします。"],
                              note: "オンにしてもチェックマークが付かない場合は、一覧で「Yuragi」を選択し、− をクリックして削除してから、もう一度「設定を開く」をクリックしてください。")
    }
}

struct PermissionGuide: View {
    let state: PermissionState
    let inputMonitoring: PermissionStep
    let control: PermissionStep
    let openInputMonitoring: () -> Void
    let openControl: () -> Void
    let close: () -> Void

    /// README「プライバシーと安全性」
    private static let details = URL(string: "https://github.com/sadaoikebe/yuragi#%E3%83%97%E3%83%A9%E3%82%A4%E3%83%90%E3%82%B7%E3%83%BC%E3%81%A8%E5%AE%89%E5%85%A8%E6%80%A7")!

    private var done: Bool { state.inputMonitoring && state.control }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(done ? "設定が完了しました。ゆらぎを使い始められます。" : "ゆらぎを使うには、システム設定で次の 2 つを許可してください。")
                .font(.headline)
            row(state.inputMonitoring, inputMonitoring, openInputMonitoring)
            Divider()
            row(state.control, control, openControl)
            if done {
                HStack {
                    Spacer()
                    // The panel never has the focus, and macOS draws the button of such a window grey.
                    Button("完了", action: close).buttonStyle(.borderedProminent).environment(\.controlActiveState, .key)
                }
            } else {
                Divider()
                VStack(alignment: .leading, spacing: 6) {
                    Text("許可すると、ゆらぎは入力した内容を読み取り、Mac やほかのアプリを操作できるようになります。ゆらぎを信頼できる場合にのみ許可してください。")
                    Link("詳しく見る", destination: Self.details).foregroundStyle(Color.accentColor)
                }
                .font(.callout).foregroundStyle(.secondary)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(20)
        .frame(width: 480)
    }

    private func row(_ given: Bool, _ step: PermissionStep, _ open: @escaping () -> Void) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: given ? "checkmark.circle.fill" : "circle")
                .foregroundStyle(given ? Color.green : Color.secondary).font(.title2)
                .accessibilityLabel(given ? "許可済み" : "未許可")
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(step.name).fontWeight(.semibold)
                    Spacer()
                    if !given { Button("設定を開く", action: open) }
                }
                if !given {
                    ForEach(Array(step.lines.enumerated()), id: \.offset) { i, line in
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            if step.lines.count > 1 { Text("\(i + 1).").monospacedDigit() }
                            Text(line)
                        }
                    }
                    if let note = step.note { Text(note).font(.callout).foregroundStyle(.secondary) }
                }
            }
        }
    }
}

final class PermissionWindow {
    static let shared = PermissionWindow()
    private var panel: NSPanel?
    private var timer: Timer?
    private var offered = false

    /// When an input field becomes active, or a character is typed, without the permissions: once in the
    /// life of this process.
    func offer() {
        if offered || KeyTap.shared.running { return }
        show()
    }

    func show() {
        offered = true
        let panel = self.panel ?? make()
        self.panel = panel
        draw(.now)
        panel.orderFrontRegardless()
        // Looked at while the window is there: right after the OS tells of a change, the answer may
        // still be the old one (MACOS.md §6.2).
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] timer in
            guard let self, panel.isVisible else { return timer.invalidate() }
            KeyTap.shared.start()
            self.draw(.now)
        }
    }

    private func make() -> NSPanel {
        // Takes no focus: the user goes on in System Settings, beside it.
        let panel = NSPanel(contentRect: .zero, styleMask: [.titled, .closable, .nonactivatingPanel],
                            backing: .buffered, defer: true)
        panel.title = "ゆらぎの初期設定"
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        return panel
    }

    private var drawn: PermissionState?

    private func draw(_ state: PermissionState) {
        guard let panel, state != drawn else { return }
        let first = drawn == nil
        drawn = state
        let ja = Locale.preferredLanguages.first?.hasPrefix("ja") ?? true
        let view = NSHostingView(rootView: PermissionGuide(
            state: state, inputMonitoring: .inputMonitoring(ja: ja),
            control: .control(ProcessInfo.processInfo.operatingSystemVersion, ja: ja),
            openInputMonitoring: { KeyTap.shared.askInputMonitoring(); Self.open("Privacy_ListenEvent") },
            openControl: { _ = CGRequestPostEventAccess(); Self.open("Privacy_Accessibility") },
            close: { panel.close() }))
        let top = NSPoint(x: panel.frame.minX, y: panel.frame.maxY)
        panel.contentView = view
        panel.setContentSize(view.fittingSize)
        if first, let area = NSScreen.main?.visibleFrame {
            panel.setFrameTopLeftPoint(NSPoint(x: area.maxX - panel.frame.width - 20, y: area.maxY - 20))
        } else {
            panel.setFrameTopLeftPoint(top)
        }
    }

    private static func open(_ page: String) {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(page)") {
            NSWorkspace.shared.open(url)
        }
    }
}
