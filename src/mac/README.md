# macOS の入力プログラム

InputMethodKit の入力プログラム（`Yuragi.app`）。方針は [docs/MACOS.md](../../docs/MACOS.md)。
アプリから打鍵を受け取り、子プロセスのエンジン（`yuragi.engine`）に 1 行 1 JSON で送り、返事のとおりに変換中の文字を描いて確定する。

| ファイル | 中身 |
|---|---|
| `main.swift` | 起動。`IMKServer` を作り、エンジンの見張りを始める |
| `Controller.swift` | 入力欄ごとのコントローラ。InputMethodKit とのやりとり、要求、返事の反映、変換中の文字、確定、予測の問い合わせ、文書の左文脈、入力メニュー（「設定を開く」「もう一度試す」「許可の設定方法を表示」） |
| `InputSession.swift` | アプリごとの特性、打鍵の処理先、判定待ちと表示の状態、イベント監視に入力なしを伝える時点（MACOS.md §6.4）。試験は `tests/InputSessionTests.swift` と `tests/session_cases.py` |
| `Candidates.swift` | 候補窓と小さな表示。フォーカスもクリックも取らないパネル |
| `Permissions.swift` | 許可の案内の窓。2 つの許可の状態と、macOS の版に合わせた手順を示し、システム設定の画面を開く（MACOS.md §6.2） |
| `Engine.swift` | エンジンの子プロセスとその見張り、設定ウィンドウを開くこと。起動、行の読み書き、終了の検知、見張りのタイマー、返事を待つ。起動し直すか・止めるかの判断は `src/broker/broker_core`（DESIGN「見張り」） |
| `Launch.swift` | `engine.json` から Python のプロセスを作る。エンジン（`args`）と、設定ウィンドウの処理（`admin_args`）。入力プログラムと設定ウィンドウの両方が使う |
| `settings/` | 設定ウィンドウ（SwiftUI）。バンドルの中の別のアプリ（`Contents/Helpers/Yuragi Settings.app`）になる。`App.swift`（窓とサイドバー）、`Panes.swift`（一般・単語登録・学習・状態）、`KeyPane.swift`（キー）、`Model.swift`（表示するもの）、`Service.swift`（処理を頼む相手 `yuragi/ime/admin_service.py` との 1 行 1 JSON） |
| `Peers.swift` | 設定ウィンドウとの通信口。この利用者だけが開ける Unix ソケット（`~/Library/Application Support/yuragi-ime/broker.sock`）。相手は `yuragi/ime/broker_client.py` |
| `KeyTap.swift` | イベントの監視。専用のスレッドで押下の実際の時刻・キーボードの種類・解放を採り、起きた順に、メインスレッドからエンジンへ渡す。JIS のキーボードの英数・かな（親指キー）は、OS に渡さずに取る。OS の英字の配列を選んでいる間は、かな入力に入るキーを取って、かな キーを作る（MACOS.md §5.2）。キーを送るコマンド（`send_*`）のキーは、入力が無いときと英字モードのときに取って、コマンドのキーを作る（MACOS.md §6.4） |
| `KeyOrder.swift` | 監視が見たキーの順序の判断（解放と、監視が取った押下をいつエンジンへ送れるか、押下の実際の時刻とキーボード）。OS の部品を使わない。試験は `tests/KeyOrderTests.swift` |
| `Keys.swift` | macOS のキーコードから、エンジンが使う Win32 の仮想キーへの表（US と JIS）と、キーボードの種類から名前（`ansi101`・`jis106`）への判定。試験は `tests/KeysTests.swift`（OS の英字の配列と `data/keyboards/` の刻印に照らす） |
| `SentKeys.swift` | キーをアプリと OS に送る（`send_*`、エンジンが後から通すと決めたキー、監視が取ったがエンジンが食べなかった親指キー）。キーのイベントを作る。「アクセシビリティ」の許可が要る |
| `logic.h`・`logic.mm` | `src/tip/tip_logic.h` の判断（返事の解釈、食べる表）と `broker_core` の見張りを Swift から使うための層 |
| `strings/` | OS が入力メニューに出す名前（見出しと、モードの「ひらがな (Yuragi)」「英字 (Yuragi)」。標準の日本語入力のモードと見分けられる名前にする）。日本語と英語 |
| `Log.swift` | `~/Library/Logs/yuragi-ime/input.log` |
| `SelfTest.swift` | `Yuragi --selftest <engine.json>`。インストーラが切り替えの前に動かす試運転。その `engine.json` のエンジンを起動し、変換を 1 回行って終了コードを返す（Windows のブローカーの `--selftest` と同じ手順と終了コード） |
| `ctl.swift`・`icon.swift` | 入力ソースの選択・無効化の道具（バンドルの `Contents/MacOS/ctl` になる。インストーラも使う）、メニューバーのアイコンを作る道具 |
| `build.sh`・`dev-install.sh`・`dev-uninstall.sh` | ビルド、開発用のインストールと削除。`build.sh` は `TAG=<タグ>` で版を刻み（既定は `dev`）、`SIGN_IDENTITY=<Developer ID Application の証明書の名前>` があればその証明書で署名する（リリースのワークフローが使う） |
| `test.sh` | `tests/` の試験をビルドして動かす。CI は `build.sh` とこれを回す |
| `dev-identity.sh` | この Mac だけの署名「Yuragi Dev」を専用のキーチェーンに作る（1 回）。あれば `build.sh` が使い、無ければ簡易の署名になる |

## 開発用に入れる

[DEVELOPMENT.md](../../docs/DEVELOPMENT.md) の macOS の開発環境（`.venv`、辞書、モデル）を用意してから:

```sh
src/mac/dev-install.sh        # ビルドし、~/Library/Input Methods/Yuragi.app に置く。エンジンはこの作業ツリーから動く
src/mac/dev-uninstall.sh      # 消す。利用者のデータ（~/.yuragi-ime）と記録は残す
```

- 先に `src/mac/dev-identity.sh` を 1 回動かす。簡易の署名のままだと、ビルドのたびに「入力監視」の許可が外れる（MACOS.md §6.2）。
- 初回だけ、許可の案内の窓の手順で、2 つの許可を与える。「入力監視」を許可すると OS が入力プログラムを起動し直す。
- 初回だけ、システム設定 > キーボード > 入力ソース > 編集 > ＋ > 日本語 で「Yuragi」を追加する（MACOS.md §6.3）。入れ直しでは要らない。
- エンジンの起動のしかたは `~/Library/Application Support/yuragi-ime/versions/dev/engine.json`（形は `src/broker/support.h`）。`DATA_DIR=<フォルダ> src/mac/dev-install.sh` で、エンジンのデータの場所を利用者のもの（`~/.yuragi-ime`）から変えられる。
- JIS キーボードの動きを、JIS キーボードなしで確かめる: キーのイベントにキーボードの種類 42 を付けて（`CGEvent` の `keyboardEventKeyboardType`）、前面の入力欄へ送る（`CGEvent.post(tap: .cghidEventTap)`。「アクセシビリティ」の許可が要る）。英数 はキーコード 102、かな は 104。押下と解放を別々に送れば、同時打鍵になる。送る前に、送り先の窓が前面にあることを確かめる（前面でないと、キーはほかのアプリに入る）。
- 記録は `~/Library/Logs/yuragi-ime/` の `input.log`（入力プログラム）と `engine.log`（エンジンの標準エラー）。打った内容は書かない。同じフォルダに `debug` という名前のファイルを置いている間だけ、打鍵のキーコードを書く。
- 設定ウィンドウは、入力メニューの「設定を開く」か、`open "$HOME/Library/Input Methods/Yuragi.app/Contents/Helpers/Yuragi Settings.app"`。開いているときは、その窓が前に出る。`--args -pane words` を付けると、そのペインで開く（`general`・`words`・`learning`・`keys`・`status`。開いている窓には効かない）。
- 設定ウィンドウの処理だけを試す: `echo '{"op":"state"}' | .venv/bin/python -m yuragi.ime.admin_service --runtime-dir <フォルダ>`。
- 見張りの確認: `pkill -f yuragi.engine`（起動し直す。3 回続けると止まる）、`pkill -STOP -f yuragi.engine` のあと 1 キー打つ（5 秒で終わらせて起動し直す）。`input.log` に出る。
- 合成したキーでの確認: `tools/keyprobe/mac/out/probe hid io.github.yuragi.inputmethod.Yuragi.Japanese "wlhosdke {Space} {Return}" 2>/dev/null | python3 tools/keyprobe/mac/summary.py`（入力欄に「開発してきた」が入る）。先に入力ソースを選んで、`input.log` に `engine ready` が出るのを待つ。入れ方は `hid`（イベントの監視に届く）。`app` のキーは監視に届かず、変換せずに通る。

## 注意

| 規則 | 理由 |
|---|---|
| 入力プログラムのプロセスは、ほかの入力ソースを選んでから止める | 選ばれている間に止めると、動いていたアプリは開き直すまでつながらない（MACOS.md §4.2）。`dev-install.sh` はこの順で行う |
| エンジンへの書き込みは `write(2)` で行い、`SIGPIPE` を無視する | エンジンが消えていても、入力プログラムは落とさない |
| 見張りが入力欄へ送る行は、見張りの呼び出しが戻ってから配る（`Engine.call`） | 配った先が次の要求を出すと、見張りの処理の途中に入り直す |
| エンジンの終了は、標準出力を読み切り、プロセスが終わってから見張りに伝える | 終了コードが要る。古いエンジンの行が新しいエンジンの行に混ざらない |
| 食べたキーで何も表示しないときは、Chromium 系に限り、ゼロ幅の空白を変換中の文字として置く | Chromium 系は、変換中の文字も挿入も無いと、キーの文字を自分で入れる（MACOS.md §6.4） |
| `send_*` のキーは、入力欄で食べるのではなく、イベントの監視で取る（`KeyTap.sends`）。入力欄で食べるのは、監視が取れなかったときだけ | Chromium 系のページには、入力欄で食べたキーも押されたことが伝わり、ページのエディタがそのキーの自分の働きを動かす（MACOS.md §6.4） |
| 記録とエンジンの出力の読み書きは、失敗を返す呼び出し（`write(contentsOf:)`、`read(2)`）で行う | `FileHandle` の古い呼び出し（`write(_:)`、`availableData`、`seekToEndOfFile`）は、失敗すると Swift で捕まえられない例外を投げ、入力プログラムが落ちる（ディスクが一杯のとき） |
| 解放は、それより前の押下が `handle` に届くまでエンジンに送らない（`KeyOrder.swift`） | イベントの監視は押下を InputMethodKit より先に見る。解放を先に送ると、エンジンに届く順序が実際と変わる |
| 返事の反映（`Controller.receive`）は、コントローラの状態を全部書き換えてから、アプリを呼ぶ（`insertText`、`setMarkedText`、文字の位置の問い合わせ）。呼ぶたびに、その間に新しい反映があったかを見て、あれば残りをやめる | アプリを呼んでいる間に、OS が次の打鍵の `handle` を呼ぶ。その `handle` と返事は、書き換えた後の状態を見る。古い反映が新しい表示を上書きしない |
| 返事を待つ `handle` は、配っている途中でも、届いた行を自分で配る（`Engine.wait`）。エンジンから届いたものは 1 つずつ取り出す | 配っている途中に入り直した `handle` に返事が届かないと、`KEY_BUDGET_MS` いっぱい止まる |
| イベントの監視は専用のスレッドで動かす。監視の記録に無い押下はそのまま通す | 解放の記録が得られないキーは同時打鍵の判定に使えない |
| イベントの監視が打鍵を追うかどうかは、最後に頼んだ入力欄のものとする（`KeyTap.listen`）。ほかの入力欄の「やめる」は効かない | フォーカスが移るとき、OS は新しい入力欄の `activateServer` を、古い入力欄の `deactivateServer` より先に呼ぶことがある。古い側の「やめる」が後から効くと、監視が打鍵を見なくなり、同時打鍵が成り立たない |
| 入力が打ち切られたとき（`commitComposition`）は、表示が無くても、エンジンが同時打鍵の判定のために打鍵を持っていれば（返事の `fsm` が `S1` でない）`reset` を送る | 最初の 1 打は、判定が決まるまで何も表示しない。`reset` を送らないと、その打鍵は期限が来たときに、移った先の入力欄に入る |
| 返事に `again` があるときは、`handle` の中で同じキーをもう一度だけエンジンに送り、その返事で食べるかを決める。そのときエンジンに送らないキーになっていれば、アプリに通す（KEYBIND.md §7.6） | エンジンは、単独の無変換・変換のコマンドが次のキーで決まったとき、そのキーを処理せずに返す。コマンドは返事の反映で実行済みなので、そのあとの状態で決め直す |
| 入力メニュー（`menu()`）は、項目の無いメニューを返さない | 空のメニューを返すと、変換中の文字が変わるたびに OS が入力を打ち切る（`commitComposition` が呼ばれ、文字は入らない） |
| 設定ウィンドウに出す文言と、できる・できないの判断は、Python（`admin_service.py`）で決める | Windows 版の窓と同じ規則・同じ文言になる。Swift の側に写しを持つと、片方だけ変わる |
| 入力メニューに出る名前は、`strings/` の `InfoPlist.strings` に、バンドルの名前（`CFBundleName`）とモードの ID の両方を書く | 無い項目は、OS がキーの名前（`CFBundleName`、`com.apple.inputmethod.Japanese`）をそのまま出す |
| エンジンへ送らないキーは、「常時」の割り当て（`YRKeyTable.globalVk`）を引き、あれば入力プログラムが実行してキーを食べる。英字モードでは、かな入力に入るコマンドと `send_*` だけを実行する | 食べる表（`WantKey`）は、入力プログラムが自分で実行するキーを「エンジンへ送らない」と答える。Windows 版の TIP と同じ規則（KEYBIND §7.5） |
| 監視が取った押下は、それより前の押下が `handle` に届いてから、解放と同じ列でエンジンに送る（`KeyOrder.swift`）。食べるかどうかは `handle` の押下と同じ手順で決め、食べないなら同じキーを作って OS に渡す | 文字キーの直後の親指キーが、文字キーより先にエンジンに届くと、同時打鍵の順序が実際と変わる。食べなかった英数・かな は OS のもの（入力ソースの切り替え） |
| `handle` に届いた英数・かな は食べる | 監視が取らなかった英数・かな（修飾付き、許可が無い間）は、OS が入力ソースを切り替えたあとで届く。通すと、アプリが空白を入力する（MACOS.md §5.2） |
| 入力ソースの一覧（`TISCreateInputSourceList`）の結果は、無いこと（`nil`）を確かめてから使う | 条件に合う入力ソースが無いと、一覧ではなく `nil` が返る。そのまま使うと入力プログラムが落ちる |
| `send_*` で作ったキーは、入力プログラムが自分のものと見分けて素通しにする。イベントの監視が印（`eventSourceUserData`）で見分け、押下を「作ったキー」として並びに入れる。`handle` は、並びのその記録で見分ける | 印は `handle` に届くイベントには残らない。監視は `handle` より先にキーを見るので、記録は `handle` に届く前にある。作ったキーが「常時」の割り当てをもう一度引くと、送り続ける |
| 監視が取れず入力欄で実行する `send_*` では、Chromium 系に限りゼロ幅の空白を変換中の文字として置き、`handle` が戻ってからそれを消してキーを送る | VSCode は、食べたキーで何も変わらないと、自分のキー割り当て（Ctrl+H は 1 字削除）も実行する。送ったキーと合わせて 2 回効く |
| エンジンが後で決めると答えたキー（返事の `eat_pending`）は食べる。決まった結果（`resolved_keys`）がコマンドなら実行し、「食べない」なら同じキーを修飾キーごと作って送る | LM を待つ間のキーは、エンジンが前のキーの後ろに並べて処理する。先にアプリへ通すと、確定する文字と順序が入れ替わる |
| キーの返事は `KEY_BUDGET_MS`（200 ミリ秒）まで待ち、間に合わなければ食べる | アプリは `handle` の返事を待って止まる |

## まだ無いもの

- 返事が `KEY_BUDGET_MS` に間に合わずに食べたあとで、エンジンが「食べない」と返したキーをアプリへ渡し直すこと。いまは記録して捨てる（MACOS.md §8）。
- 「常時」のコマンドのうち、メニューを開くもの（`open_menu`）。
- `send_*` は「アクセシビリティ」の許可がある間だけ働く。無い間は、押したキーをそのまま通す。エンジンが後から通すと決めたキーも、許可が無い間は送れず、捨てる。
- ほかの入力プログラム（標準の日本語入力など）を選んでいる間の「常時」のキー。OS の英字の配列（ABC など）を選んでいる間は、かな入力に入るキーだけが働く（MACOS.md §5.2）。
- ログインしてから一度もゆらぎを選んでいない間の、かな入力に入るキー。入力プログラムがまだ起動していない。
- JIS キーボードの実物での確認（MACOS.md §9.2）。JIS の動きの確かさは、キーボードの種類を付けた合成のキーまで。IME をオフにするコマンドのあとの決め直し（返事の `again`）は、`selectMode` の結果（`setValue`）が `handle` の中で届くことを前提にしている。
- ISO キーボード。US として読む。
- 入力モードや入力ソースの切り替えで確定した変換の学習。見えている文字をそのまま確定し、エンジンには `reset` を送る（`commitComposition`）。
- 変換が止まったときの OS の通知。いまは記録と、次にかなを打ったときの小さな表示、入力メニューの「もう一度試す」。
