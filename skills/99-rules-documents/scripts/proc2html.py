#!/usr/bin/env python3
"""手順書の Markdown(正本)から、作業しながら読むための 1 ファイルの HTML を作る。

使い方: python3 proc2html.py [--issue-url URL] <入力.md> [出力.html]
  出力を省くと、入力と同じフォルダに同じ名前の .html を作る。
  --issue-url を付けると、本文の課題キー(ABC_DEF-123 の形)を、URL の後ろにキーを付けたリンクにする。
    例: --issue-url https://example.com/issues/
  ほかのファイルを読み込まずに、この 1 本で動く(どのプロジェクトからでも使えるように)。

md の書き方(決まりの全体は、同じ skill の procedure.md にある):
  表紙       # 題 のすぐ下に「課題: 」「作業日: 2026-12-18」「作業者: 」「作成日: 」の行
  章         ## N 題(15:55〜16:00、条件)   時刻と条件は省いてよい
  カード     ### A. 題 [参照]  または  ### A. 題 [変更]   [参照]・[変更] のどちらかを必ず付ける
  カードの中 - 何をするか: … / - 確かめること: … / ```コマンド``` / 画面: … / 1. 押す所(「ボタン名」)
             期待: …(直後のコードは出力の例) / NG のとき: … / 注意: …
  判断       OK なら: … / NG なら: …

HTML にすること:
- 左に章の一覧(時刻、章、カードの記号。変更のカードは赤)。作業日の当日は、いまの時刻の章に「いまここ」
- カードに、参照(🔍、見るだけ)か変更(⚠️、環境やデータを変える)の札。変更のカードは赤い枠にする
- コマンドは黒い枠にコピーのボタン。画面の操作は「開く画面」と、押す所(「」の中)をボタンの形で出す
- 番号付きの箇条書きは、チェックできる手順にする(チェックはブラウザに残る)
作るときに知らせること(HTML は作る):
- 人が時刻を入れる行に見えるのに、UTC も日本時間もない行(コードの枠の中、見出し、日付だけの値は見ない)
外部の読み込みはしない。生成した HTML は直接編集しない。直すときは md かこのスクリプトを直して作り直す。
"""
import argparse
import html
import re
import sys
from pathlib import Path
from typing import Any, Iterator

META_KEYS = ("課題", "作業日", "作業者", "作成日")
BOX = {"期待": "ok", "OK なら": "ok", "NG のとき": "ng", "NG なら": "ng", "注意": "warn", "連絡": "info"}
ROWS = ("何をするか", "確かめること")
ABSORB = ("ok", "ng")  # 直後のコードを、出力の例として枠の中に入れる種類(注意・連絡の直後のコードは、コマンドのまま)
KINDS = {"参照": ("ref", "🔍", "参照", "見るだけで、何も変えない"),
         "変更": ("chg", "⚠️", "変更", "環境やデータを変える")}
LABEL_RE = re.compile(r"^(" + "|".join(map(re.escape, list(BOX) + list(ROWS) + ["画面"])) + r")[:：]\s*(.*)$", re.S)
CARD_RE = re.compile(r"^([A-Z])\.\s+(.*?)\s*\[(参照|変更)\]\s*$")
CARD_LOOSE_RE = re.compile(r"^([A-Z])\.\s+")
KEY_RE = re.compile(r"(?<![\w/#-])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+-\d+)(?![\w-])")

CSS = """
:root { --bg:#f3f5f8; --card:#fff; --fg:#1f2328; --sub:#59636e; --line:#d8dee4; --soft:#f6f8fa;
  --accent:#0969da; --ok:#1a7f37; --okbg:#e8f6ec; --ng:#cf222e; --ngbg:#fdeeee; --warn:#9a6700; --warnbg:#fff6dd;
  --info:#0969da; --infobg:#eaf2fd; --cmdbg:#161b22; --cmdfg:#e6edf3;
  --mono:ui-monospace,SFMono-Regular,Menlo,monospace; }
* { box-sizing:border-box; }
html { scroll-behavior:smooth; scroll-padding-top:16px; }
body { margin:0; background:var(--bg); color:var(--fg); font-size:15.5px; line-height:1.75;
  font-family:-apple-system,"Hiragino Sans","Noto Sans JP",sans-serif; }
a { color:var(--accent); text-underline-offset:3px; }
code { font-family:var(--mono); font-size:.88em; background:#eef1f4; padding:.1em .35em; border-radius:4px; overflow-wrap:anywhere; }
.layout { display:grid; grid-template-columns:260px minmax(0,1fr); gap:28px; max-width:1320px; margin:0 auto; padding:24px; }
@media (max-width:960px) { .layout { grid-template-columns:1fr; } nav.toc { position:static !important; max-height:none !important; } }

/* 左の章の一覧 */
nav.toc { position:sticky; top:16px; align-self:start; max-height:calc(100vh - 32px); overflow:auto;
  background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 10px; }
nav.toc .ttl { font-weight:700; font-size:.85em; color:var(--sub); padding:0 8px 6px; }
nav.toc ol { list-style:none; margin:0; padding:0; }
nav.toc a { display:block; text-decoration:none; color:var(--fg); padding:6px 8px; border-radius:8px; border-left:3px solid transparent; }
nav.toc a:hover { background:var(--soft); }
nav.toc .t { display:block; font-family:var(--mono); font-size:.78em; color:var(--sub); }
nav.toc .n { display:block; font-size:.9em; font-weight:600; line-height:1.4; }
nav.toc .k { display:block; font-family:var(--mono); font-size:.75em; color:var(--accent); letter-spacing:.08em; }
nav.toc .k .chg { color:var(--ng); font-weight:700; }
nav.toc li.now a { border-left-color:var(--accent); background:var(--infobg); }
nav.toc li.done .n::after { content:" ✓"; color:var(--ok); }
nav.toc .reset { margin:10px 8px 0; font-size:.78em; background:none; border:1px solid var(--line); border-radius:6px; padding:3px 8px; color:var(--sub); cursor:pointer; }

/* 表紙 */
header.doc { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:20px 24px; margin-bottom:24px; }
header.doc h1 { margin:0 0 10px; font-size:1.5em; line-height:1.4; }
.meta { display:flex; flex-wrap:wrap; gap:6px 18px; font-size:.9em; color:var(--sub); margin-bottom:8px; }
.meta b { color:var(--fg); font-weight:600; margin-right:.3em; }
.legend { display:flex; flex-wrap:wrap; gap:6px 10px; align-items:center; font-size:.85em; color:var(--sub); margin:6px 0 10px; }
.legend .sep { width:10px; }
header.doc > p, header.doc > ul { margin:.5em 0; }

/* 章 */
section.step { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:18px 24px 20px; margin:0 0 24px; }
section.step.now { border-color:var(--accent); box-shadow:0 0 0 3px rgba(9,105,218,.15); }
.step-head { display:flex; align-items:center; flex-wrap:wrap; gap:8px 12px; padding-bottom:12px; margin-bottom:6px; border-bottom:1px solid var(--line); }
.step-head .num { display:inline-grid; place-items:center; width:32px; height:32px; border-radius:50%; background:var(--fg); color:#fff; font-weight:700; }
.step-head .time { font-family:var(--mono); font-weight:700; font-size:.95em; background:var(--soft); border:1px solid var(--line); padding:1px 12px; border-radius:999px; }
.step-head h2 { margin:0; font-size:1.25em; }
.step-head .cond { font-size:.8em; font-weight:600; color:var(--warn); background:var(--warnbg); border-radius:999px; padding:2px 10px; }
.step-head .nowtag { display:none; font-size:.8em; font-weight:700; color:#fff; background:var(--accent); border-radius:999px; padding:2px 10px; }
section.step.now .nowtag { display:inline-block; }
section.step h3 { font-size:1.05em; margin:1.4em 0 .4em; }

/* カード */
.kind { display:inline-block; font-size:.8em; font-weight:700; border-radius:999px; padding:1px 10px; white-space:nowrap; }
.kind.ref { color:#0550ae; background:#ddf4ff; border:1px solid #b6e3ff; }
.kind.chg { color:#fff; background:var(--ng); border:1px solid var(--ng); }
article.card { border:1px solid var(--line); border-radius:10px; margin:18px 0; overflow:hidden; }
article.card > header { display:flex; align-items:center; gap:10px; background:var(--soft); padding:8px 14px; border-bottom:1px solid var(--line); }
article.card > header h3 { margin:0; font-size:1.05em; flex:1; }
.badge { display:inline-grid; place-items:center; min-width:30px; height:30px; padding:0 6px; border-radius:7px; background:var(--accent); color:#fff; font-weight:700; font-family:var(--mono); }
article.card.chg { border:2px solid var(--ng); }
article.card.chg > header { background:var(--ngbg); }
article.card.chg .badge { background:var(--ng); }
article.card.done > header { background:var(--okbg); }
article.card.done .badge { background:var(--ok); }
label.donebox { font-size:.85em; color:var(--sub); display:flex; align-items:center; gap:4px; cursor:pointer; white-space:nowrap; }
.card-body { padding:12px 16px 14px; }
dl.rows { display:grid; grid-template-columns:7em 1fr; gap:6px 14px; margin:0 0 10px; }
dl.rows dt { font-weight:700; color:var(--sub); font-size:.92em; padding-top:.1em; }
dl.rows dd { margin:0; }

/* コマンド */
.cmd { margin:12px 0; border-radius:8px; overflow:hidden; background:var(--cmdbg); }
.cmd-head { display:flex; justify-content:space-between; align-items:center; padding:4px 8px 4px 12px; background:#0d1117; color:#8b949e; font-size:.78em; }
.cmd.chg .cmd-head { background:#6e1b1b; color:#ffd8d3; font-weight:700; }
.cmd pre { margin:0; padding:12px 14px; color:var(--cmdfg); overflow-x:auto; font-family:var(--mono); font-size:13px; line-height:1.6; }
button.copy { font:inherit; font-size:1em; font-weight:400; color:#e6edf3; background:#30363d; border:1px solid #484f58; border-radius:6px; padding:2px 10px; cursor:pointer; }
button.copy:hover { background:#484f58; }
button.copy.copied { background:var(--ok); border-color:var(--ok); }

/* 画面の操作 */
.screen { border:1px dashed #8c959f; background:var(--soft); border-radius:6px; padding:6px 12px; margin:10px 0; }
.screen .lbl { font-weight:700; margin-right:.5em; color:var(--sub); }
.ui { display:inline-block; font-size:.9em; font-weight:600; color:var(--fg); background:#fff; border:1px solid #8c959f; border-bottom-width:2px;
  border-radius:6px; padding:0 .55em; line-height:1.55; margin:0 .15em; }

/* 期待・NG・注意の枠 */
.box { border-left:4px solid; border-radius:6px; padding:8px 14px; margin:10px 0; }
.box .lbl { display:inline-block; font-weight:700; margin-right:.5em; }
.box.ok { border-color:var(--ok); background:var(--okbg); } .box.ok .lbl { color:var(--ok); }
.box.ng { border-color:var(--ng); background:var(--ngbg); } .box.ng .lbl { color:var(--ng); }
.box.warn { border-color:#d4a72c; background:var(--warnbg); } .box.warn .lbl { color:var(--warn); }
.box.info { border-color:var(--info); background:var(--infobg); } .box.info .lbl { color:var(--info); }
.box pre { margin:8px 0 2px; background:rgba(255,255,255,.75); border:1px solid var(--line); border-radius:6px; padding:8px 10px; overflow-x:auto; font-family:var(--mono); font-size:12.5px; line-height:1.55; }

/* チェックできる手順 */
ol.check { list-style:none; padding:0; margin:8px 0; }
ol.check li { display:flex; gap:10px; align-items:flex-start; padding:6px 8px; border-radius:8px; }
ol.check li:hover { background:var(--soft); }
ol.check input { width:18px; height:18px; margin-top:.35em; flex:none; cursor:pointer; }
ol.check .no { flex:none; font-weight:700; color:var(--sub); min-width:1.2em; }
ol.check li.done .tx { color:var(--sub); text-decoration:line-through; text-decoration-color:#afb8c1; }

/* 表 */
.table-wrap { overflow-x:auto; margin:12px 0; }
table { border-collapse:collapse; width:100%; font-size:.92em; }
th, td { border:1px solid var(--line); padding:6px 10px; text-align:left; vertical-align:top; }
th { background:var(--soft); white-space:nowrap; }
.foot { color:var(--sub); font-size:.8em; margin-top:8px; }

@media print {
  body { background:#fff; font-size:12px; } .layout { display:block; padding:0; } nav.toc, button.copy, label.donebox { display:none; }
  section.step, article.card { break-inside:avoid; box-shadow:none !important; }
  .cmd { background:#fff; border:1px solid #999; } .cmd-head { background:#eee !important; color:#333 !important; } .cmd pre { color:#000; }
}
"""

JS = r"""
(function(){
  const KEY = 'proc:' + document.title + ':';
  // コピーのボタン
  document.querySelectorAll('button.copy').forEach(b => b.addEventListener('click', () => {
    const text = b.closest('.cmd').querySelector('pre').innerText;
    const done = () => { b.textContent = 'コピーしました'; b.classList.add('copied');
      setTimeout(() => { b.textContent = 'コピー'; b.classList.remove('copied'); }, 1500); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(done); }
    else { const t = document.createElement('textarea'); t.value = text; document.body.appendChild(t); t.select();
      document.execCommand('copy'); t.remove(); done(); }
  }));
  // チェック(ブラウザに残す)
  const boxes = [...document.querySelectorAll('input[data-key]')];
  const paint = () => {
    boxes.forEach(c => { const el = c.closest('li, article'); if (el) el.classList.toggle('done', c.checked); });
    document.querySelectorAll('section.step').forEach(s => {
      const cs = s.querySelectorAll('input[data-key]');
      const li = document.querySelector('nav.toc li[data-sec="' + s.id + '"]');
      if (li) li.classList.toggle('done', cs.length > 0 && [...cs].every(c => c.checked));
    });
  };
  boxes.forEach(c => { c.checked = localStorage.getItem(KEY + c.dataset.key) === '1';
    c.addEventListener('change', () => { localStorage.setItem(KEY + c.dataset.key, c.checked ? '1' : '0'); paint(); }); });
  const reset = document.querySelector('nav.toc .reset');
  if (reset) reset.addEventListener('click', () => { boxes.forEach(c => { c.checked = false; localStorage.removeItem(KEY + c.dataset.key); }); paint(); });
  paint();
  // 作業日の当日は、いまの時刻の章に印を付ける
  const day = document.body.dataset.day;
  const mark = () => {
    const now = new Date();
    const today = now.getFullYear() + '-' + String(now.getMonth()+1).padStart(2,'0') + '-' + String(now.getDate()).padStart(2,'0');
    const hm = now.getHours() * 60 + now.getMinutes();
    document.querySelectorAll('section.step').forEach(s => {
      const a = s.dataset.start, e = s.dataset.end;
      let on = false;
      if (day === today && a && e) { const p = x => +x.split(':')[0] * 60 + +x.split(':')[1]; on = p(a) <= hm && hm < p(e); }
      s.classList.toggle('now', on);
      const li = document.querySelector('nav.toc li[data-sec="' + s.id + '"]');
      if (li) li.classList.toggle('now', on);
    });
  };
  mark(); setInterval(mark, 60000);
})();
"""


def inline(text: str, issue_url: str = "", ui: bool = False) -> str:
    """インラインの書式: `コード`、**太字**、[リンク](URL)、課題キーのリンク(issue_url があるとき)、「ボタン名」(ui のとき)。"""
    codes: list[str] = []

    def keep(m):
        codes.append(html.escape(m.group(1)))
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`]+)`", keep, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', text)
    if issue_url:
        # すでにリンクの中にあるものと、コードの中は触らない
        parts = re.split(r"(<a\b.*?</a>)", text)
        for k in range(0, len(parts), 2):
            parts[k] = KEY_RE.sub(lambda m: f'<a href="{html.escape(issue_url)}{m.group(1)}" target="_blank" rel="noopener">{m.group(1)}</a>', parts[k])
        text = "".join(parts)
    if ui:
        text = re.sub(r"「([^」]+)」", r'<span class="ui">\1</span>', text)
    return re.sub(r"\x00(\d+)\x00", lambda m: f"<code>{codes[int(m.group(1))]}</code>", text)


def table(rows: list[str], issue_url: str) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    head, body = cells[0], cells[2:]
    out = ['<div class="table-wrap"><table><thead><tr>']
    out += [f"<th>{inline(c, issue_url)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for r in body:
        out.append("<tr>" + "".join(f"<td>{inline(c, issue_url)}</td>" for c in r) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def blocks(lines: list[str]) -> Iterator[tuple[str, Any]]:
    """md の行を、(種類, 中身) の並びにする。種類は code / h1〜h4 / table / list / para。"""
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            yield "code", "\n".join(lines[i + 1:j])
            i = j + 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            yield "h%d" % len(m.group(1)), m.group(2).strip()
            i += 1
            continue
        if line.startswith("|"):
            j = i
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            yield "table", lines[i:j]
            i = j
            continue
        if re.match(r"^\s*(-|\d+\.)\s+", line):
            ordered = bool(re.match(r"^\d+\.", line))
            items: list[list] = []
            while i < len(lines) and re.match(r"^\s*(-|\d+\.)\s+", lines[i]):
                text = re.sub(r"^\s*(-|\d+\.)\s+", "", lines[i])
                if lines[i][:1].isspace() and items:
                    items[-1][1].append(text)   # 字下げした行は、前の項目の中に入れる
                else:
                    items.append([text, []])
                i += 1
            yield "list", (ordered, items)
            continue
        if not line.strip():
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].strip() and not re.match(r"^(#|\||```|\s*(-|\d+\.)\s)", lines[j]):
            j += 1
        yield "para", " ".join(l.strip() for l in lines[i:j])
        i = j


def split_heading(text: str):
    """「2 反映の前の記録(15:55〜16:00、条件)」を、番号・題・時刻・条件に分ける。"""
    m = re.match(r"^(\d+)\s+(.*)$", text)
    num, rest = (m.group(1), m.group(2)) if m else ("", text)
    time, conds = "", []
    m = re.match(r"^(.*?)[(（]([^()（）]*)[)）]\s*$", rest)
    if m:
        pieces = [p.strip() for p in re.split(r"[、,]", m.group(2)) if p.strip()]
        if pieces and re.search(r"\d{1,2}:\d{2}", pieces[0]):
            rest, time, conds = m.group(1).strip(), pieces[0], pieces[1:]
    return num, rest, time, conds


def build(md: str, issue_url: str):
    lines = md.splitlines()
    # 表紙の項目(課題: … など)は、最初の ## より前の行から抜き出す
    meta, body_lines, seen_h2 = [], [], False
    for line in lines:
        if line.startswith("## "):
            seen_h2 = True
        m = re.match(r"^(" + "|".join(META_KEYS) + r")[:：]\s*(.*)$", line)
        if m and not seen_h2:
            meta.append((m.group(1), m.group(2)))
        else:
            body_lines.append(line)

    il = lambda t, ui=False: inline(t, issue_url, ui)   # noqa: E731
    title, head, out, nav, errors = "手順書", [], [], [], []
    st = {"sec": None, "key": None, "card": None, "kind": None, "screen": False, "box": None, "cards": None}
    cnt = {"chk": 0}
    target = head   # 最初の ## までは表紙に入れる

    def close_box():
        if st["box"]:
            target.append("</div>")
            st["box"] = None

    def close_card():
        close_box()
        if st["card"]:
            target.append("</div></article>")
            st["card"], st["kind"], st["screen"] = None, None, False

    def close_sec():
        close_card()
        if st["sec"]:
            target.append("</section>")
            st["sec"] = None

    def checkbox(key=None):
        # チェックの記録の名前。カードは記号(card-A)、手順は章の番号と章の中の通し番号(step3-2)。
        # 文書全体の通し番号にすると、md に手順を 1 つ足しただけで、後ろのチェックがずれるため
        if key is None:
            cnt["chk"] += 1
            key = f'{st["key"]}-{cnt["chk"]}'
        return f'<input type="checkbox" data-key="{html.escape(key)}">'

    for kind, val in blocks(body_lines):
        if kind != "code" or st["box"] not in ABSORB:
            close_box()
        if kind == "h1":
            title = val
            continue
        if kind == "h2":
            close_sec()
            target = out
            num, name, time, conds = split_heading(val)
            sid = f"s{len(nav) + 1}"
            start = end = ""
            m = re.match(r"^(\d{1,2}:\d{2})\s*[〜~-]\s*(\d{1,2}:\d{2})$", time)
            if m:
                start, end = m.group(1), m.group(2)
            st["sec"], st["key"], st["cards"] = sid, (f"step{num}" if num else sid), []
            cnt["chk"] = 0
            nav.append({"id": sid, "num": num, "name": name, "time": time, "conds": conds, "cards": st["cards"]})
            target.append(
                f'<section class="step" id="{sid}" data-start="{start}" data-end="{end}"><div class="step-head">'
                + (f'<span class="num">{html.escape(num)}</span>' if num else "")
                + (f'<span class="time">{html.escape(time)}</span>' if time else "")
                + f"<h2>{il(name)}</h2>"
                + "".join(f'<span class="cond">{il(c)}</span>' for c in conds)
                + '<span class="nowtag">いまここ</span></div>')
            continue
        if kind == "h3":
            close_card()
            m = CARD_RE.match(val)
            if m:
                letter, name, k = m.group(1), m.group(2), KINDS[m.group(3)]
                if st["cards"] is not None:
                    st["cards"].append((letter, k[0]))
                st["card"], st["kind"] = letter, k[0]
                target.append(
                    f'<article class="card {k[0]}" id="c{letter}"><header><span class="badge">{letter}</span>'
                    f"<h3>{il(name)}</h3>"
                    f'<span class="kind {k[0]}" title="{k[3]}">{k[1]} {k[2]}</span>'
                    f'<label class="donebox">{checkbox("card-" + letter)}済み</label></header><div class="card-body">')
            else:
                if CARD_LOOSE_RE.match(val):
                    errors.append(f"「### {val}」に [参照] か [変更] がない")
                target.append(f"<h3>{il(val)}</h3>")
            continue
        if kind == "h4":
            target.append(f"<h4>{il(val)}</h4>")
            continue
        if kind == "code":
            code = html.escape(val)
            if st["box"] in ABSORB:   # 期待・NG の枠の直後のコードは、出力の例として枠の中に入れる
                target.append(f"<pre>{code}</pre>")
            else:
                cls, label = "", "コマンド"
                if st["kind"] == "chg":
                    cls, label = " chg", "⚠️ コマンド(環境を変える)"
                elif st["kind"] == "ref":
                    label = "🔍 コマンド(参照のみ)"
                target.append(f'<div class="cmd{cls}"><div class="cmd-head"><span>{label}</span>'
                              f'<button class="copy" type="button">コピー</button></div><pre>{code}</pre></div>')
            continue
        if kind == "table":
            target.append(table(val, issue_url))
            continue
        if kind == "list":
            ordered, items = val
            labels = [LABEL_RE.match(t) for t, _ in items]
            if all(labels) and all(m.group(1) in ROWS for m in labels if m):
                target.append('<dl class="rows">' + "".join(
                    f"<dt>{m.group(1)}</dt><dd>{il(m.group(2))}</dd>" for m in labels if m) + "</dl>")
                continue
            ui = st["screen"]
            sub = lambda ch: ("<ul>" + "".join(f"<li>{il(c, ui)}</li>" for c in ch) + "</ul>") if ch else ""  # noqa: E731
            if ordered and st["sec"]:
                target.append('<ol class="check">' + "".join(
                    f'<li>{checkbox()}<span class="no">{n}.</span><span class="tx">{il(t, ui)}{sub(ch)}</span></li>'
                    for n, (t, ch) in enumerate(items, 1)) + "</ol>")
            else:
                tag = "ol" if ordered else "ul"
                target.append(f"<{tag}>" + "".join(f"<li>{il(t, ui)}{sub(ch)}</li>" for t, ch in items) + f"</{tag}>")
            continue
        if kind == "para":
            m = LABEL_RE.match(val)
            if m and m.group(1) == "画面":
                st["screen"] = True
                target.append(f'<div class="screen"><span class="lbl">🖥 開く画面</span>{il(m.group(2))}</div>')
                continue
            if m and m.group(1) in BOX:
                target.append(f'<div class="box {BOX[m.group(1)]}"><span class="lbl">{m.group(1)}</span>'
                              f"{il(m.group(2))}")   # 期待の「」は画面に出る文なので、ボタンの形にしない
                st["box"] = BOX[m.group(1)]
                continue
            target.append(f"<p>{il(val)}</p>")
    close_sec()

    day = next((v for k, v in meta if k == "作業日"), "")
    meta_html = ('<div class="meta">' + "".join(
        f"<span><b>{html.escape(k)}</b>{il(v)}</span>" for k, v in meta) + "</div>") if meta else ""
    has_cards = any(n["cards"] for n in nav)
    legend = ('<div class="legend">' + "".join(
        f'<span class="kind {k[0]}">{k[1]} {k[2]}</span><span>{k[3]}</span><span class="sep"></span>' for k in KINDS.values())
        + "</div>") if has_cards else ""
    nav_html = ('<nav class="toc"><div class="ttl">流れ</div><ol>' + "".join(
        f'<li data-sec="{n["id"]}"><a href="#{n["id"]}">'
        + ((f'<span class="t">{html.escape(n["time"])}'
            + (" ・" + html.escape("・".join(n["conds"])) if n["conds"] else "") + "</span>") if n["time"] else "")
        + f'<span class="n">{html.escape((n["num"] + " ") if n["num"] else "")}{html.escape(n["name"].replace("`", ""))}</span>'
        + (('<span class="k">' + " ".join(f'<span class="{c}">{l}</span>' for l, c in n["cards"]) + "</span>") if n["cards"] else "")
        + "</a></li>" for n in nav) + '</ol><button class="reset" type="button">チェックを全部外す</button></nav>')
    doc_head = f'<header class="doc"><h1>{il(title)}</h1>{meta_html}{legend}{"".join(head)}</header>'
    return title, day, nav_html, doc_head + "".join(out), errors


# 人が時刻を入れる行に見えるのに、UTC も日本時間もない行を探す(止めずに知らせる)。
# 見るのは、時刻と、入れる所を表す語が、同じ行にあるものだけ。コードの枠の中、見出し、日付だけの値は見ない
CLOCK_RE = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")
ZONE_RE = re.compile(r"UTC|JST|GMT|日本時間|協定世界時|[+-]\d{2}:?\d{2}\b|\dZ\b")
ENTER_RE = re.compile(r"入れる|入れて|入力|指定|選ぶ|選んで|開始日|終了日|時刻」|の時刻")
CHECKED_RE = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?\s*に確かめた")  # 確かめた日時は、人の作業の時刻なので見ない


def zoneless_lines(md: str) -> list[str]:
    """人が時刻を入れる行のうち、UTC か日本時間かがないものの「行の番号と、文」。"""
    out, code = [], False
    for i, line in enumerate(md.splitlines(), 1):
        if line.lstrip().startswith("```"):
            code = not code
            continue
        if code or line.startswith("#"):
            continue
        text = CHECKED_RE.sub("", line)
        if CLOCK_RE.search(text) and ENTER_RE.search(text) and not ZONE_RE.search(text):
            out.append("%d 行目: %s" % (i, line.strip()[:120]))
    return out


def project_name(src: Path) -> str:
    """md の場所から、プロジェクトのフォルダ名を探す(CLAUDE.md か .git のある、いちばん近いフォルダ)。"""
    for d in [src.resolve().parent, *src.resolve().parents]:
        if (d / "CLAUDE.md").exists() or (d / ".git").exists():
            return d.name
    return src.resolve().parent.name


def main():
    ap = argparse.ArgumentParser(description="手順書の md から HTML を作る")
    ap.add_argument("--issue-url", default="", help="課題キーのリンク先の頭(例: https://example.com/issues/)")
    ap.add_argument("src")
    ap.add_argument("dst", nargs="?")
    a = ap.parse_args()
    src = Path(a.src)
    dst = Path(a.dst) if a.dst else src.with_suffix(".html")
    md = src.read_text(encoding="utf-8")
    title, day, nav, body, errors = build(md, a.issue_url)
    if errors:
        sys.exit("HTML を作らずに止めました:\n" + "\n".join("- " + e for e in errors))
    page_title = f"{project_name(src)} {title.replace('`', '')}"
    note = f'<p class="foot">この HTML は <code>{html.escape(src.name)}</code> から <code>proc2html.py</code> で生成。直接編集しない。</p>'
    page = (f'<!doctype html><html lang="ja"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{html.escape(page_title)}</title><style>{CSS}</style></head>"
            f'<body data-day="{html.escape(day)}"><div class="layout">{nav}<main>{body}{note}</main></div>'
            f"<script>{JS}</script></body></html>\n")
    dst.write_text(page, encoding="utf-8")
    print(dst)
    zoneless = zoneless_lines(md)
    if zoneless:
        print("時刻に、UTC か日本時間かがない行(人が時刻を入れる所なら、同じ行に書く。入れる所でなければ、直さなくてよい):\n"
              + "\n".join("- " + x for x in zoneless), file=sys.stderr)


if __name__ == "__main__":
    main()
