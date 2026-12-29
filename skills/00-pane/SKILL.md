---
name: 00-pane
description: タスクボードのカード 1 枚ごとに tmux のペインを開いて進める仕組みを、このプロジェクトにインストールする。
disable-model-invocation: true
---

# カードごとのペイン

タスクボード(`00-board`)のカード 1 枚に、tmux のペインを 1 つ開いて進めるための、スクリプトと hook。利用者が見るセッション(メイン)がカードごとのペイン(担当のペイン)を開き、担当のペインは、そのカードだけを進める。メインと担当のペインの間の、利用者の判断が要らない知らせは、連絡係が受け取り、利用者は運ばない。メインのウィンドウは、決まった並び(上の段にメインと連絡係、下の段に担当のペインが 3 つ)にする。

進め方の決まり(役割、開く・見回る・閉じる、担当のペインの進め方、連絡、連絡係)は、このフォルダの `pane.md` にある。この文書には、インストールの手順と、スクリプトの使い方を書く。

## 前提

| 要るもの | なくてもよいもの |
|---|---|
| `docs/00_前提/タスクボード.md`(書き方は `~/.claude/skills/00-board/format.md`) | `30-tmux` の skill(決まった並びを使わないときに、あれば、ペインを開く場所を決まりの順で選ぶ。なければ、右に開く) |
| tmux の中で動かす Claude Code | `~/.claude/hooks/report-tab.py`(あれば、HTML をそれで開く。なければ、OS の既定のブラウザで開く) |
| python3(標準ライブラリだけを使う) | Backlog(環境変数 `BACKLOG_BASE_URL`、`BACKLOG_API_KEY`。なければ、課題の確認を飛ばす) |

## インストールの手順

`/00-pane` と呼ばれたとき、または、入れてほしいという依頼を受けたときに、次の順で進める。書き換える前に、書き換える中身を利用者に見せて、了承を得る(依頼で入れるときは、下の 2〜5 で書き換える中身を、依頼の変更案に全部並べて、その了承で進める)。

1. `docs/00_前提/タスクボード.md` があることを確かめる。なければ、先にタスクボードを作るかを聞く
2. プロジェクトの `.claude/settings.json` に、下の hook を足す(すでにある hook は残す)。ファイルがなければ、下の hook だけの中身で、新しく作る。git に入れる(`.claude/settings.local.json` には書かない。hook を、どのセッションでも同じに効かせるため)
3. プロジェクトの `CLAUDE.md` の参照先に `~/.claude/skills/00-pane/pane.md` を足し(読むとき: メインは、ペインを開く・閉じる・見回る前。連絡係は、最初に。担当のペインは、最初に `pane.py guide` で、要る章だけを読む)、下の「CLAUDE.md に足す決まり」を足す
4. プロジェクトごとの値(担当のペインのモデルと effort、見た目など)が要るかを聞き、要るときだけ `.claude/00-pane.json` を作る(下の「設定」)。作ったら、git に入れる。ファイルがなくても動く。連絡係は、`liaison` を書かなければ、開く。見た目を、ほかのプロジェクトと揃えるときは、下の「見た目を揃えるときに写す値」の 5 つを写す
5. `.gitignore` に、下の「状態のファイル」を足す
6. 1〜5 が全部済んだあとに、1 回、`python3 ~/.claude/skills/00-pane/scripts/tests/test_pane.py` が通ることを確かめる(途中では、動かさなくてよい)

### hook

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "~/.claude/skills/00-pane/scripts/pane_hook.py prompt 2>/dev/null || true", "timeout": 10 } ] }
    ],
    "PreToolUse": [
      { "matcher": "Bash|Edit|Write",
        "hooks": [ { "type": "command", "command": "~/.claude/skills/00-pane/scripts/pane_hook.py pretool 2>/dev/null || true", "timeout": 10 } ] }
    ],
    "PostToolUse": [
      { "matcher": "Bash|Edit|Write",
        "hooks": [ { "type": "command", "command": "~/.claude/skills/00-pane/scripts/pane_hook.py posttool 2>/dev/null || true", "timeout": 10 } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command", "command": "~/.claude/skills/00-pane/scripts/pane_hook.py stop 2>/dev/null || true", "timeout": 10 } ] }
    ],
    "SessionStart": [
      { "matcher": "compact",
        "hooks": [ { "type": "command", "command": "~/.claude/skills/00-pane/scripts/pane_hook.py start 2>/dev/null || true", "timeout": 10 } ] }
    ]
  }
}
```

`SessionStart` の hook は、自動のまとめ(compact)のあとに、担当のペインに、役割の文の全文と、カードの全体を出し直させる(ふだんは、短い形で渡すため)。登録しなくても動く。そのときは、出し直しが、発言 10 回ごと・30 分ごとだけになる。

hook は、プロジェクトの設定に登録する(`~/.claude/settings.json` には登録しない)。タスクボードのないプロジェクトで実行されても、何もしない。

`00-board` の hook(`board.py hook-edit`、`hook-start`)とは、渡すものが重ならない。`00-board` の hook は、ボードの作り直し、セッションの最初のカードの一覧、長い文の知らせを出す。この skill の hook は、役割、カードの直すところ、書き換えたカードの全体、連絡の未読を出す。

### 見た目を揃えるときに写す値

メインのウィンドウの見た目(ペインの色と、空きの区画の絵)を、ほかのプロジェクトと揃えるときは、`.claude/00-pane.json` に、次の 5 つを写す。値は、見本(暗い青の組み合わせ)。揃える相手のプロジェクトがあるときは、そのプロジェクトの `.claude/00-pane.json` から、この 5 つだけを写す(`first_note`、`name_mark` などのほかの値は、そのプロジェクトの仕事に合わせた値なので、写さない)。

```json
{
  "main_style": { "bg": "#0e1a26" },
  "liaison_style": { "bg": "#131630", "fg": "#b3c0ff", "border": "#b3c0ff" },
  "card_style": { "bg": "#0c1219" },
  "dummy_style": { "bg": "#050608" },
  "dummy": "work"
}
```

### CLAUDE.md に足す決まり

プロジェクトの `CLAUDE.md` に、次の中身を足す。言い回しは、そのプロジェクトの書き方に合わせる。

- カードの作業は、担当のペインだけでやる。メインは、カードの作業をしない。利用者が番号を言ったとき、または、メインが出した今日の案を利用者が了承したときに、メインが `~/.claude/skills/00-pane/scripts/pane.py open <番号>` で開く
- (設定の `judge` を `true` にするプロジェクトだけ)ペインのないカードの、1 点の判断(項目を済みにしてよいか、など)は、利用者に聞かずに、`pane.py open <番号> --judge '<判断する点>' --basis '<根拠の場所>'` で開いて任せる。「閉じてよい」の知らせが届いたら、メインが閉じて、開いた・閉じた・何が変わったかを 1 行で報告する。利用者がそのペインで発言したあとは、ふつうのペインとして扱う
- 1 つ済んだら止まり、済んだことを言い、次の候補を並べて(推すものを先頭に)利用者に選んでもらう。次の候補は、メインは全体の仕事から、担当のペインは自分のカードの項目から出す
- カードの「最後の動き」は `card.py move`、列の移動は `card.py to` で書く。タスクボード、経緯、`CLAUDE.md`、`TODO.md`、`docs/00_前提/` の md は、Write で全体を書き直さない
- メインのセッションの最初に `board-check.py` を実行する

## スクリプト

どれも `~/.claude/skills/00-pane/scripts/` にある。プロジェクトのフォルダ(その中のどこでもよい)で実行する。細かい使い方は、各スクリプトの先頭の説明にある。

| 命令 | すること | 使うのは |
|---|---|---|
| `pane.py open <番号> [--note '<指示>'] [--judge '<判断する点>' [--basis '<根拠の場所>']] [--request <依頼のファイル>]` | カードの担当のペインを開く(`--judge` があれば、判断だけのペイン。`pane.md` の 2-8。`--request` があれば、ほかのプロジェクトからの依頼を任せる、依頼のペイン。`pane.md` の 2-9。決まった並びの、下の段の空きの区画。4 つ目、5 つ目は、下の段を 4 等分、5 等分にして開く。6 つ目からは、新しいタブ)。カードを、タスクボードの「対応中」の節へ移す | メイン |
| `pane.py list [--screen 行数]` | 開いているペインの一覧 | メイン |
| `pane.py review [番号]` | 見回り。担当のペインと利用者のやり取りの、読んでいない分を出す | メイン |
| `pane.py close <番号> [--force] [--keep-tabs]` | ペインを閉じる。カードを、「対応中」の節から戻す。そのペインが `pane.py show` で開いた HTML のタブも閉じる(`--keep-tabs` で残す) | メイン |
| `pane.py show <HTML> [--changed 句]` | HTML の題名と本文の先頭にカードの番号を入れて、開く。直して開き直したときは、更新の時刻と直した所の行も入れる。開いたファイルを、カードごとに控える | 担当のペイン |
| `pane.py tell <宛先> '<知らせ>' [--fyi] [--ask]` | 知らせを、宛先(連絡係、メイン、カードの番号、`all`)の箱に入れて届ける。利用者は運ばない。連絡係が `--ask` で残した「判断が要る件」は、止まっているメインを起こして届ける。担当のペインあての、`--fyi` でない知らせは、止まっているペインを起こして届ける。どちらも、起こせなかったときは、裏の見張り `pane.py nudge` が、起こせるようになるまで確かめる。担当のペインには、届くまで、未読の数の印(`@board_unread`)が付く | どれも(担当のペインは、連絡係あてだけ) |
| `pane.py inbox [--peek]` | 自分あての未読の知らせを出す | 連絡係 |
| `pane.py liaison <open\|close>` | 連絡係のペインを、メインの右の区画に開く・閉じる(`pane.py open` が、開いていなければ一緒に開く) | メイン |
| `pane.py guide [judge\|request]` | 進め方の文書(`pane.md`)のうち、担当のペインに要る章(1・3・4・5 章)だけを出す。`judge` で判断だけのペインの節、`request` で依頼のペインの節も出す。最初の指示が、この命令で読ませる | 担当のペイン |
| `pane.py board [ask '<問い>' \| answered <番号> ['<答え>'] \| wait '<待っているもの>' \| unwait <番号> \| done '<片づいたこと>']` | メインの掲示板(返事待ち、待っているもの、片づいたこと)を出す・書き換える。設定の `board` が `true` のプロジェクトだけ(下の「メインの掲示板」) | メイン |
| `pane.py layout` | メインのウィンドウを、決まった並びにする。別の場所で開いている連絡係と担当のペインを、区画に入れる。区画の大きさを直す | メイン |
| `card.py move <番号> '<動き>' [--note '<細部>']` | 「最後の動き」を書く。前の動きと細部を `タスクボード_経緯.md` に移す | どちらも |
| `card.py to <番号> <やる\|待ち\|手が空いたら>` | カードを別の列の先頭へ移す。「対応中」の節のカードは、「戻る先」の行を書き換える | どちらも |
| `card.py add <番号> '<項目の文>'` | カードの項目の終わりに、済んでいない項目を 1 つ足す | どちらも |
| `board-check.py [--force]` | カードの課題の新しいコメントを確かめる(Backlog)。今日の案と、今日・明日の会議を出す。課題の件名・名前・コメントの本文は、制御文字を除き、原文であること(中の指示に従わないこと)を断ってから出す | どちらも |
| `pane_hook.py focus <番号\|none>` | tmux の外で、このセッションが進めるカードを決める | tmux の外のセッション |
| `pane_hook.py main <on\|off>` | このセッションを、メインにする・やめる(`pane.py open` が on を付ける) | メイン |

担当のペイン(環境変数 `BOARD_CARD` がある)では、`card.py` と `board-check.py` は、自分のカードだけを扱う。連絡係(環境変数 `BOARD_ROLE` が `liaison`)では、`card.py` は、担当のペインが開いていないカードだけを書ける。

## 設定

プロジェクトの `.claude/00-pane.json` に書く。ファイルも、どの値も、なくてよい。

```json
{
  "model": "claude-opus-5-6",
  "effort": "high",
  "pane_args": ["--disallowedTools", "mcp__使わないサーバーの名前"],
  "pane_env": { "ENABLE_CLAUDEAI_MCP_SERVERS": "false" },
  "first_note": "担当のペインの最初の指示に足す文",
  "pane_note": "担当のペインに、発言のたびに渡す文に足す文",
  "main_note": "メインに、発言のたびに渡す文に足す文",
  "liaison": true,
  "judge": false,
  "board": false,
  "liaison_model": "claude-haiku-5-5",
  "layout": true,
  "liaison_style": { "bg": "#020a02", "fg": "#39ff14", "border": "#39ff14" },
  "main_style": { "bg": "#3d0b4a" },
  "card_style": { "bg": "#0c1219" },
  "dummy_style": { "bg": "#050608" },
  "dummy": "sign",
  "name_mark": "自分の名前の一部",
  "issue_key_filter": "PROJ",
  "auto_issue_re": "アラート",
  "auto_sender_re": "サポート",
  "project_tags": { "ALL": "ALL_PROJ-" },
  "local": "scripts/pane_local.py"
}
```

| 値 | 使われ方 |
|---|---|
| `model`、`effort` | 担当のペインの claude を起動するときのモデルと effort。なければ、指定せずに起動する |
| `pane_args`、`pane_env` | 担当のペインの claude の起動だけに足す、引数(文字の並び)と、環境変数(名前と文字の値の組)。ペインで使わない MCP やスキルを、その起動だけ読み込まないために使う(下の「担当のペインで読み込むものを絞る」)。利用者の設定は変えない。メインと連絡係の起動には、足さない。形が違うと、その設定を使わずに開き、`pane.py open` がそう出す。なければ、何も足さない |
| `first_note`、`pane_note`、`main_note` | そのプロジェクトだけの決まりを、決まった文に足す |
| `liaison` | `false` にすると、`pane.py open` が連絡係を開かない(担当のペインは、気づいたことを、報告に「メインへ:」で書く)。なければ、開く |
| `judge` | `true` にすると、判断だけのペイン(`pane.md` の 2-8)を、メインが利用者に確かめずに開き、「閉じてよい」の知らせで閉じてよい、と hook が渡す。なければ(`false`)、開く前と閉じる前に、利用者に聞く。`pane.py open --judge` は、どちらでも使える |
| `board` | `true` にすると、メインの掲示板(下の「メインの掲示板」)を使う。メインに、発言のたびに、いまの返事待ちを渡す。なければ(`false`)、使わない |
| `liaison_model` | 連絡係の claude を起動するときのモデル。なければ、`model` と同じ |
| `layout` | `false` にすると、メインのウィンドウの決まった並び(`pane.md` の 2-7)を使わない(担当のペインは、`30-tmux` の順か、右に開く。連絡係は、新しいタブに開く)。なければ、使う |
| `liaison_style` | 連絡係のペインの色(`bg` は背景、`fg` は文字、`border` は枠の線と、枠の上の題名。`#rrggbb` か、tmux の色の名前)。書いた値だけを替える。`false` にすると、色を付けない。なければ、例の値 |
| `main_style` | メインのペインの地の色(`bg`。`#rrggbb` か、tmux の色の名前)。決まった並びを使うときに付く。`false` にすると、色を付けない(前に付けた色は、外す)。なければ、例の値 |
| `card_style`、`dummy_style` | 決まった並びの、下の段の担当のペイン(`card_style`)と、空きの区画(`dummy_style`。連絡係が開いていないときの、連絡係の区画も)の地の色(`bg`。`#rrggbb` か、tmux の色の名前)。文字の色と枠の線は、変えない。あとから書いても・消しても、次に並びを確かめるとき(メインの次の発言か、`pane.py layout`)に効く。新しいタブに開いた担当のペインと、並びを使わないときの担当のペインには、付けない。空きの絵(`dummy`)が画像のときは、画像が区画を埋めるので、地の色は見えない。なければ、色を付けない |
| `dummy` | 決まった並びの、空きの区画に出す絵。`sign`(札だけ。真ん中に「Zzz」)、`stars`(星空)、`rain`(文字の雨)、`work`(Claude Code の出力のような、作りものの文字が、処理中のように流れ続ける。札も、何の区画かの行も出さない。連絡係の区画には出さず、札を出す)、画像のファイルか、画像の入ったフォルダのパス(プロジェクトのフォルダから見たパスでもよい。フォルダのときは、区画ごとに別の画像を選ぶ。読み込みに、macOS の `sips` か、ImageMagick を使う。読めなければ、札)。なければ `sign` |
| `name_mark` | `board-check.py` が、お知らせの本文にこの文字があれば ★ を付ける。コメントの本文で、この文字が出ている行を、切らずに出す(本文の途中にある自分あての依頼を、落とさないため。引用と CC の行は除く。5 行まで、1 行 300 字まで)。「課題の期限日」の行の担当にこの文字があれば、その課題の期限日も今日の案に数える |
| `issue_key_filter` | `board-check.py` が、カードにない課題の注意で見る課題キーを、この正規表現で絞る |
| `auto_issue_re`、`auto_sender_re` | `board-check.py` が、お知らせの注意から除く、自動の課題の件名と、送り主の名前の正規表現 |
| `project_tags` | 項目の先頭の `[ALL]` のような呼び名と、課題キーの先頭の対応。「課題」の行の漏れを見るのに使う |
| `local` | プロジェクトだけの点検のファイル(既定は `scripts/pane_local.py`)。プロジェクトのフォルダの中のパスだけを書ける。外を指すパス(絶対パス、`../`、外へ出るリンク)は、読み込まない |

## メインの掲示板

メインの報告は、ターミナルで上へ流れる。利用者が、何に答えていないかを、流れない所で見られるようにする仕組み。設定の `board` を `true` にしたプロジェクトだけで使う(進め方は `pane.md` の 2-10)。

- 載せるのは、返事待ち(メインが利用者に聞いて、まだ答えをもらっていない問い)、待っているもの、片づいたこと(今日の分)。書き換えるのは、メインだけ(`pane.py board`)。担当のペインと連絡係は、書かない
- 正本は `.claude/pane-box/main-board.json`。読むためのファイル `.claude/pane-box/main-board.md` は、書き換えるたびに作り直す(手で直さない)
- 命令は、書き換えるたびに、tmux の印を 2 つ付け直す。枠に出すのと、キーで重ねて出すのは、tmux の設定の側で、印を読む(この skill は、tmux の設定を変えない)

| 印 | 付く所 | 中身 | tmux の設定の側の使い方(例) |
|---|---|---|---|
| `@board_ask` | メインのペイン | 枠に出す 1 行(「返事待ち 3 件: 件名 ・ 件名 ・ ほか 1 件」)。ペインの幅に入るように作る。返事待ちがなければ、印がない | `pane-border-format` の中で `#{?#{@board_ask}, #{@board_ask} ,}` |
| `@board_notice` | メインのウィンドウ | 読むためのファイルのパス(空白を含むことがある) | キーに割り当てた命令の中で `run-shell "tmux display-popup -E -w 80% -h 80% \"less '#{@board_notice}'\""` |

- 印の文の `#` は、全角に替えてある(tmux が、書式の印に読まないように)
- `@board_ask` の文は、先頭が「返事待ち N 件」で、件名があるときは、そのあとに「: 」と件名が続く。tmux の設定の側で、件数と件名を別の札に分けるときは、この形を読む
- `display-popup` に渡す命令の中の `#{...}` は、展開されない。`run-shell` を通すと、展開される(tmux 3.7c で確かめた)
- 設定の `board` を切ったあとは、`pane.py board` を 1 回実行すると、印が外れる

## 担当のペインで読み込むものを絞る

担当のペインは、開いた時点で、利用者のふだんのセッションと同じ MCP とスキルを読み込む。カードの仕事で使わないものが多いと、そのぶん、コンテキストが早く埋まる。設定の `pane_args` と `pane_env` で、担当のペインの起動だけ、読み込むものを絞れる。何を外すかは、そのプロジェクトのペインが実際に使っているものを見て、利用者が決める。

| 外すもの | 書き方 | 効き方 |
|---|---|---|
| MCP のサーバー(1 つずつ) | `pane_args` に `"--disallowedTools", "mcp__<サーバーの名前>", ...` | そのサーバーの道具の定義と名前が、コンテキストに入らない。claude.ai のコネクターは `mcp__claude_ai_<名前>`、プラグインのサーバーは `mcp__plugin_<プラグイン>_<サーバー>`(名前の中の空白と記号は `_`) |
| claude.ai のコネクター(全部) | `pane_env` に `"ENABLE_CLAUDEAI_MCP_SERVERS": "false"` | コネクターを、1 つも読み込まない |
| プラグイン(スキルと MCP ごと) | `pane_args` に `"--settings", "{\"enabledPlugins\":{\"<プラグイン>@<マーケット>\":false}}"` | そのプラグインのスキルと MCP のサーバーが、読み込まれない。同じプラグインの MCP を使うなら、切らない |

- `--disallowedTools` は、値をいくつでも取る。`pane_args` の終わりに置いてよい(スクリプトが、題名と最初の指示を、そのあとに付ける)
- スキルを 1 つずつ外す設定(`skillOverrides`)は、`--settings` に書いても効かなかった(Claude Code 2.1.358 で確かめた)。プラグインのスキルは、プラグインごとに切る
- 効いたかは、`claude -p <短い指示> --output-format stream-json --verbose` に同じ引数を足して、最初の行(読み込まれた道具・サーバー・スキルの一覧)と、返ってくる usage で確かめる。Claude Code の版が上がると、効き方が変わることがある

## プロジェクトだけの点検

プロジェクトだけの決まり(文面や計画書の点検など)は、プロジェクトの `scripts/pane_local.py` に置く。次の名前の関数があれば、hook と `board-check.py` が呼ぶ。どれも、なくてよい。ファイルの中から `import pane_hook` で、hook の関数と状態の置き場を使える。

| 関数 | 呼ばれるとき | 返すもの |
|---|---|---|
| `pretool_gates(data)` | 道具の手前(共通の点検より先) | 止める文か `None` |
| `posttool_notes(data)` | 道具のあと | 渡す文 |
| `prompt_notes(data)` | 発言のとき | 渡す文 |
| `reply_findings(data)` | 返事のあと | 次の発言のときに渡す文の一覧 |
| `card_findings(番号, カード)` | カードの直すところを見るとき | 文の一覧(先頭を「N 番: 」にする) |
| `mode_<名前>(data)` | `pane_hook.py <名前>` と呼ばれたとき | 終了コード |
| `board_check_notes(only)` | `board-check.py` の出力の終わり | 出す文の一覧 |

点検のファイルは、隣のファイル(同じフォルダの `.py`)を `import` できる。ただし、skill の部品と同じ名前(`card`、`common`、`box`、`pane`、`pane_hook`)のファイルをそのフォルダに置いても、読み込まれるのは skill の部品(プロジェクトの同じ名前のファイルが、skill の部品の代わりに読み込まれないようにしている)。

点検の読み込みや実行が失敗したときは、道具を止めずに通し、失敗を `.claude/hook-log.jsonl` に残す(`kind` が `local:error` か `<点検の名前>:error` の行)。点検を直したあとは、この記録に失敗が出ていないかを見る。

点検を足すときの置き場所の決め方は、`scripts/pane_hook.py` の先頭にある。

## 状態のファイル

プロジェクトの `.claude/` の下に作る。git には入れない。`pane-log/` には、やり取りの控え(`<番号>.jsonl`)と、hook がそのペインに前に渡した文の控え(`<番号>.seen.json`)が入る。

```
.claude/board-cards.json
.claude/board-check.json
.claude/hook-log.jsonl
.claude/hook-pending.json
.claude/hook-state.json
.claude/pane-log/
.claude/pane-box/
.claude/pane-shown/
.claude/pane-judge.json
```

`pane-box/` には、連絡の箱と、メインの掲示板(`main-board.json`、`main-board.md`)が入る。`pane-shown/` には、`pane.py show` で開いたページの控え(次に開いたときに、直した所を見つけるため)と、担当のペインが開いたファイルのパス(`tabs/<番号>.json`。カードごと)が入る。`pane.py close` が、このタブを閉じて、控えを消す。タブを閉じるのは `~/.claude/hooks/report-tab.py close`(macOS と Chrome のためのスクリプト。なければ、閉じずに、ファイルの名前を出す)。ペインが `close` を通らずに消えた分と、閉じられなかった分は、メインの発言のたびに hook が閉じる。

どのペインがどのカードかは、tmux のペインの印(`@board_card` と、プロジェクトのフォルダの `@board_root`)で持つ。依頼のペイン(`pane.py open --request`)には、依頼のファイルを入れた印 `@board_request` も付く(いまは、付けるだけで、読むスクリプトはない)。ペインが閉じると、印も消える。メインのペインには、メインの発言の hook が、プロジェクトのフォルダを入れた印 `@board_main` を付ける(連絡係の側から、メインを見つけて起こすため)。メインの掲示板を使うプロジェクトでは、メインのペインに `@board_ask`、メインのウィンドウに `@board_notice` も付く(上の「メインの掲示板」)。入力欄に 1 行を入れて起こすときは、そのペインに、時刻の印 `@poke_at` を付ける(同じペインに、同時に打たないため)。

ペインが開いているカードは、タスクボードの「対応中」の節に置く(書き方は `~/.claude/skills/00-board/format.md` の「対応中」の節)。移す・戻すのは `pane.py` の `open` と `close`。ペインが `close` を通らずに消えた分は、メインの発言のたびに hook が戻す。

## 直すとき

スクリプトを直したら、`python3 ~/.claude/skills/00-pane/scripts/tests/test_pane.py` を通す。新しい点検を足したら、当たる形と当たらない形を、試しに足す。
