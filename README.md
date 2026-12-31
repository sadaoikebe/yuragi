# ゆらぎ

ゆらぎは、親指シフト（NICOLA）で日本語を打つための IME です。Windows・macOS・Ubuntu で使えます。

専用の親指シフトキーボードがなくても、普通のキーボードで親指シフトが使えます。

## インストール・更新・アンインストール

<details>
<summary><b>Windows</b></summary>

**インストール・更新**

1. 下の1行を、右端のボタンでコピーします。
2. Windows キーを押して `powershell` と打ち、Enter を押します（管理者として開く必要はありません）。
3. 開いた窓で右クリックして貼り付け、Enter を押します。

```powershell
$f = "$env:TEMP\yuragi-setup.ps1"; Remove-Item $f -ErrorAction Ignore; iwr -UseBasicParsing https://github.com/sadaoikebe/yuragi/releases/latest/download/setup.ps1 -OutFile $f; if ($?) { powershell -ExecutionPolicy Bypass -File $f }
```

途中で、ライセンスの確認と、管理者の確認が1回ずつ出ます。アプリは開いたままで構いません。

**アンインストール**

同じく PowerShell で、次の1行を実行します。

```powershell
$f = "$env:TEMP\yuragi-uninstall.ps1"; Remove-Item $f -ErrorAction Ignore; iwr -UseBasicParsing https://github.com/sadaoikebe/yuragi/releases/latest/download/uninstall.ps1 -OutFile $f; if ($?) { powershell -ExecutionPolicy Bypass -File $f }
```

学習した内容・登録した単語・設定は残ります。

全部消す場合は、次の1行を実行します。

```powershell
$f = "$env:TEMP\yuragi-uninstall.ps1"; Remove-Item $f -ErrorAction Ignore; iwr -UseBasicParsing https://github.com/sadaoikebe/yuragi/releases/latest/download/uninstall.ps1 -OutFile $f; if ($?) { powershell -ExecutionPolicy Bypass -File $f -RemoveData }
```

</details>

<details>
<summary><b>macOS</b>（Apple シリコン、macOS 13 以降）</summary>

**インストール・更新**

ターミナルで次の1行を実行します。

```sh
f=$(mktemp) && curl -fsSL https://github.com/sadaoikebe/yuragi/releases/latest/download/setup-mac.sh -o "$f" && sh "$f"
```

初めて入れたときは、続けて次のことをします。

1. Mac からログアウトして、ログインし直す。
2. 入力メニューで「ひらがな (Yuragi)」を選ぶ。無ければ、システム設定 > キーボード > 入力ソース で「Yuragi」を追加する。
3. 文字を入力する場所をクリックし、「ゆらぎの初期設定」の案内に従って許可する。

「ゆらぎの初期設定」は、入力メニューの「許可の設定方法を表示」からもう一度開けます。

**アンインストール**

ターミナルで次の1行を実行します。

```sh
f=$(mktemp) && curl -fsSL https://github.com/sadaoikebe/yuragi/releases/latest/download/uninstall-mac.sh -o "$f" && sh "$f"
```

学習した内容・登録した単語・設定は残ります。全部消す場合は、末尾に ` --remove-data` を付けます。

</details>

<details>
<summary><b>Ubuntu</b>（Ubuntu 26.04、x86_64・arm64）</summary>

**インストール・更新**

端末で次の1行を実行します。

```sh
f=$(mktemp) && wget -qO "$f" https://github.com/sadaoikebe/yuragi/releases/latest/download/setup-ubuntu.sh && sh "$f"
```

途中で、管理者のパスワードを1回聞かれます。

初めて入れたときは、続けて次のことをします。

1. 「設定」の「キーボード」で、「入力ソースを追加」から「日本語」の「ゆらぎ（JIS）」か「ゆらぎ（US）」を足す。日本語のキーボードなら JIS、英語のキーボードなら US。
2. **Super+Space**（Windows キー＋スペース）で、ゆらぎを選ぶ。

**アンインストール**

端末で次の1行を実行します。

```sh
f=$(mktemp) && wget -qO "$f" https://github.com/sadaoikebe/yuragi/releases/latest/download/uninstall-ubuntu.sh && sh "$f"
```

学習した内容・登録した単語・設定は残ります。全部消す場合は、末尾に ` --remove-data` を付けます。

</details>

## プライバシーと安全性

日本語入力ソフトは、入力した文章や、入力欄にすでにある文章を読み取れます。ゆらぎに限らず、信頼できるものだけを使ってください。

ゆらぎは、日本語の変換や学習をすべてお使いのパソコンの中で行います。入力した内容を外部に送信しません。ソースコードはすべて公開しています。

ゆらぎは、親指シフトの同時打鍵を判定するために、キーを押したタイミングだけでなく、離したタイミングも知る必要があります。また、アプリにキー入力を送るための許可も必要です。macOS では、これらの動作にそれぞれ許可が必要で、何度か警告が表示されます。

## 使い始め

Windows では、**Win+Space** で「ゆらぎ」を選びます。タスクバーの右下に、入力モードが出ます。
macOS では、入力メニューで「ひらがな (Yuragi)」を選びます。メニューバーに「ゆ」が出ます。
Ubuntu では、**Super+Space**（Windows キー＋スペース）で「ゆらぎ」を選びます。上端に入力モード（最初はかな入力の「ゆ」）が出ます。

Windows の表示は次のとおりです。

| 表示 | 意味 |
|---|---|
| ゆ | かな入力 |
| Y | 直接入力（英字がそのまま入る） |
| 薄い ゆ | 準備中。打った文字は、変換されずにそのまま（英字で）入ります |
| ! | 日本語変換が止まっています。右クリックで「もう一度試す」 |

「ゆ」と「Y」は、クリックで切り替わります。キーでは `` Alt+` ``（JIS 配列では半角/全角）です。

## 親指の使い方

親指は自然な位置で、専用の親指シフトキーボードと同じように左右を使い分けてください。
US 配列では、左右どちらの親指もスペースバーを打ちます。JIS 配列では、親指がスペースバー・無変換・変換のどれにかかっても、複数にかかってもかまいません。
速く打って左右の押下がつながっても、打ち間違いではありません。左右が交互だった手がかりとして、変換に使います。

## もっと詳しく

- [使い方](docs/USAGE.md) — キー操作、候補窓、設定ウィンドウ、困ったとき、更新とアンインストール
- [開発と技術文書](docs/DEVELOPMENT.md) — 技術文書の一覧、開発環境、ビルドと試験

## ライセンス

自前のコードは [MIT](LICENSE) です。インストール時に取得する Mozc の辞書・Python と PyTorch などの部品・言語モデルには、それぞれの条件が付きます。
詳しくは [NOTICE.md](NOTICE.md) を見てください。
