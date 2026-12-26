# yuragi_tip（TSF テキストサービス、DESIGN「TIP」）

他人のアプリの中で動く DLL（`yuragi_tip.dll`。32 ビットのアプリ用に同じソースを x86 でビルドした `yuragi_tip32.dll`）。**できることを減らしてある**: 打鍵をブローカーへ送り、
返事を画面に書く。それだけ。Python を起動せず、再試行しない。読むファイルは `tip.json` だけ（ログは頼まれたときだけ書く）。
起動してよいのはブローカーだけで、条件は DESIGN「ブローカーを起動する条件」の 2 つ。

| ファイル | 中身 |
|---|---|
| `yuragi_tip.cpp` | TSF とのやりとり（キー、変換中の文字の描画、候補ウィンドウ、言語バー、トグル）と、変換中の範囲の編集セッション（`Tip`・`EditSession`・`ReadSession`） |
| `broker_link.h` `broker_link.cpp` | ブローカーとの接続（`BrokerLink`）と、ブローカーを起動してよいかの判定、パイプの相手の確認 |
| `attributes.h` `attributes.cpp` | 表示属性（`AttributeInfo`・`AttributeEnum`） |
| `icons.h` `icons.cpp` | タスクバーの記号の描画（`MakeModeIcon`） |
| `registration.cpp` | COM の登録と DLL の入口（`Factory`・`DllMain`・`DllGetClassObject`・`DllRegisterServer`・`DllUnregisterServer`） |
| `tip_common.h` `tip_common.cpp` | ログ、DLL の場所、モジュールの共有値、`Tip` の生成（`CreateTip`） |
| `com_object.h` | COM の参照数とインターフェースの問い合わせの共通の土台（`ComObject`） |
| `tip_logic.h` | TSF に依存しない判断: 返事の読み取り（知らない項目は無視、無い項目は既定値）、食べるかどうか、返事の順序、状態と表示 |
| `tip_popup.h` | 候補ウィンドウと 1 行の通知の描画（同じ GDI の窓を使う） |
| `tip_json.h` | 小さな JSON 解析器（ブローカーと共有） |
| `tip_peer.h` | パイプを作った者の確認（所有者と整合性レベル）。相手のプロセスを開けないアプリコンテナーの中で、つないだ相手を確かめる（DESIGN「通信」） |
| `default_keymap.h`（ビルド時に生成） | 同梱の `ms-ime.json` から作る食べる表（`python -m yuragi.ime.keymap`）。ブローカーから表が届くまで使う。ビルドに Python が要る |
| `yuragi_tip.rc` `resource.h` | 製品アイコン（`assets/icon/yuragi.ico`）を DLL に持たせる。登録時に `RegisterProfile` がこの DLL とリソース番号を渡し、入力方式の切り替え一覧に出る。言語バーの「ゆ/Y」は実行時に描くモード表示で、これとは別 |
| `tests/tip_logic_test.cpp` `tests/tip_json_test.cpp` | 上の 2 つの単体試験（どの OS でも動く） |
| `tests/tip_link_test.cpp` `tests/tip_focus_test.cpp` | TIP をそのまま取り込む Windows の試験（接続の再開、文書間のフォーカス移動） |

設定ファイルは `%USERPROFILE%\.yuragi-ime\tip.json`。各項目の既定値を示す。

```json
{"log":false,"log_text":false,"document_context":true}
```

`document_context` を `false` にすると、文書の左文脈の読み取り、確定位置の監視、打鍵への文脈情報の付加を停止する。
`log` を有効にすると、本文を含めずに文書取得とキー処理の経過時間を `%TEMP%\yuragi_tip.log`（UTF-8）に記録する。
キーを処理せずにアプリへ通したときは、その理由を `keys pass reason=…` の 1 行で書く（入力欄が閉じている・無効・空の文脈、入力欄の種類が未確認、変換の準備中など）。同じフォーカスで理由が変わったときだけ書くので、普通の入力欄ではほとんど増えない。
`log_text` も有効にすると、返事ごとに入力中の文字と確定した文字も書く（`reply text seq=… comp=… commit=…`）。打った文字がファイルに残るので、調べるときだけ使う。

ビルドと試験は [DEVELOPMENT.md](../../docs/DEVELOPMENT.md)。
