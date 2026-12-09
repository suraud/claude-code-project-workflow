#!/usr/bin/env python3
"""タスクボード: 各プロジェクトの docs/00_前提/タスクボード.md を集めて、1 枚の HTML にする。

使い方:
  board.py build        ボードを作り直す
  board.py open         作り直して、ブラウザで開く
  board.py hook-edit    PostToolUse hook 用。タスクボード.md がボードより新しいとき、
                        またはボードが前の日のものであるときだけ作り直し、Claude に知らせる
  board.py hook-start   SessionStart hook 用。作り直し、このプロジェクトのカードの一覧を Claude に渡す

対象のプロジェクトは ~/.claude/kickoff-projects.txt(1 行 1 つの絶対パス)にあるものだけ。
読むのは各プロジェクトの タスクボード.md だけで、書くのは ~/.claude/board/ だけ。
外部のライブラリは使わない。
"""
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse

HOME = os.path.expanduser("~")
PROJECTS_FILE = os.environ.get("BOARD_PROJECTS", os.path.join(HOME, ".claude", "kickoff-projects.txt"))
OUT_FILE = os.environ.get("BOARD_OUT", os.path.join(HOME, ".claude", "board", "board.html"))
SOURCE_REL = os.path.join("docs", "00_前提", "タスクボード.md")
RELOAD_SECONDS = 60  # 開いたままのボードが自分で読み直す間隔

# 正本の節。見出しにこの語が含まれていれば、その節として扱う
SECTIONS = [
    ("wait", "回答待ち"),
    ("do", "やる"),
    ("ask", "質問"),
    ("later", "手が空いたら"),
    ("meet", "会議"),
]
# ボードの区画。最初の「いま対応する」は上の段に置き、期限が今日までのカードが、節に関係なく集まる。
# 「会議の準備」は、その下の段に置き、カードがあるときだけ出す。残りは、下の段に列として並べる
COLUMNS = [
    ("now", "いま対応する", "期限が今日まで、または過ぎたもの"),
    ("meet", "会議の準備", "会議ごとの最新の資料。日時の近い順"),
    ("do", "自分の番", "自分がやる・決める"),
    ("ask", "質問に答える", "Claude からの質問"),
    ("wait", "相手の番", "相手の回答待ち"),
    ("later", "手が空いたら", "急がないもの"),
]
ORIGIN_LABEL = {"wait": "相手の番 → 催促する", "do": "自分の番", "ask": "質問に答える", "later": "手が空いたら"}
SECTION_NAMES = {"wait": "相手の回答待ち", "do": "自分がやる・決める", "ask": "Claude からの質問", "later": "手が空いたら",
                 "meet": "会議の準備"}
FIELD_ORDER = ["相手", "課題", "場所", "期限", "最後の動き", "次にやること", "メモ", "日時", "資料", "常設"]
# 上の段に、横に並べて置く区画
TOP_COLUMNS = ("now", "meet")
# 「会議の準備」のカードの「日時」。日付がなくても、「毎週木曜」のように曜日があれば、次の開催日を計算する
WEEKLY_RE = re.compile(r"毎週\s*([月火水木金土日])")
# ファイルの先頭(最初の節より前)に書く「課題のリンク: URL の頭」。この後ろに課題キーをつなげて、リンクにする
ISSUE_BASE_RE = re.compile(r"^課題のリンク[::]\s*(https?://\S+)\s*$")
DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
# 項目の行: 字下げした「- [ ] 文」「- [x] 文」。文の中の「(期限: 2026-01-15)」が、その項目の期限になる
ITEM_RE = re.compile(r"^\[([ xX])\]\s+(.+)$")
ITEM_DUE_RE = re.compile(r"\s*[((]期限[::]\s*(\d{4}-\d{1,2}-\d{1,2})\s*[))]")
URL_RE = re.compile(r"https?://[^\s<>\"'）)」]+")
WEEKDAYS = "月火水木金土日"


def find_date(text):
    m = DATE_RE.search(text or "")
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def read_projects():
    try:
        with open(PROJECTS_FILE, encoding="utf-8") as f:
            lines = [line.strip() for line in f]
    except OSError:
        return []
    return [p for p in lines if p and not p.startswith("#")]


def parse(path):
    """タスクボード.md を読んで、カードの一覧を返す。"""
    cards = []
    column = None
    card = None
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return cards
    in_comment = False
    issue_base = None
    for line in lines:
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.lstrip().startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        if line.startswith("#"):
            card = None
            column = None
            if line.startswith("## "):
                for key, word in SECTIONS:
                    if word in line:
                        column = key
                        break
            continue
        if column is None and issue_base is None:
            m = ISSUE_BASE_RE.match(line.strip())
            if m:
                issue_base = m.group(1)
                continue
        if column is None or not line.strip():
            continue
        m = re.match(r"^[-*]\s+(?:\[[ xX]\]\s+)?(.+)$", line)
        if m:
            title = m.group(1).strip()
            no = None
            n = re.match(r"^#(\d+)\s+(.+)$", title)
            if n:
                no, title = int(n.group(1)), n.group(2).strip()
            card = {"column": column, "no": no, "title": title, "fields": {}, "notes": [], "items": [], "docs": []}
            cards.append(card)
            continue
        m = re.match(r"^\s+[-*]\s+(.+)$", line)
        if m and card is not None:
            body = m.group(1).strip()
            item = ITEM_RE.match(body)
            if item:
                text = item.group(2).strip()
                due = ITEM_DUE_RE.search(text)
                card["items"].append({
                    "done": item.group(1) != " ",
                    "text": ITEM_DUE_RE.sub("", text).strip() if due else text,
                    "due": find_date(due.group(1)) if due else None,
                })
                continue
            kv = re.match(r"^([^::]{1,12})[::]\s*(.*)$", body)
            if kv and kv.group(1).strip() == "資料":
                # 「資料」の行は、2 つ以上書ける
                if kv.group(2).strip():
                    card["docs"].append(kv.group(2).strip())
            elif kv and kv.group(1).strip() in FIELD_ORDER:
                card["fields"][kv.group(1).strip()] = kv.group(2).strip()
            else:
                card["notes"].append(body)
    for c in cards:
        c["issue_base"] = issue_base
    return cards


def issue_keys(card):
    """「課題」の行を、課題キーの一覧にする。区切りは「、」とカンマ。"""
    raw = card["fields"].get("課題") or ""
    return [k.strip() for k in re.split(r"[、,,]", raw) if k.strip()]


def issue_links(card):
    """課題キーを、ボードに出す形にする。URL の頭が分かればリンクに、分からなければ文字のままにする。"""
    out = []
    for key in issue_keys(card):
        if URL_RE.fullmatch(key):
            url, label = key, key.rstrip("/").rsplit("/", 1)[-1] or key
        elif card.get("issue_base"):
            url, label = card["issue_base"] + key, key
        else:
            url, label = None, key
        if url:
            out.append('<a class="issue" href="%s" target="_blank" rel="noopener">%s</a>' % (esc(url), esc(label)))
        else:
            out.append('<span class="issue">%s</span>' % esc(label))
    return out


def collect():
    """全プロジェクトのカードを集める。"""
    projects = []
    for root in read_projects():
        src = os.path.join(root, SOURCE_REL)
        if not os.path.isfile(src):
            continue
        name = os.path.basename(root.rstrip("/"))
        cards = parse(src)
        for c in cards:
            c["project"] = name
            c["root"] = root
            # カードの期限は、「期限」の行と、済んでいない項目の期限のうち、いちばん近い日
            dues = [find_date(c["fields"].get("期限"))]
            dues += [i["due"] for i in c["items"] if not i["done"]]
            dues = [d for d in dues if d is not None]
            c["due"] = min(dues) if dues else None
            if c["column"] == "meet":
                # 会議の日時は、期限ではない。「いま対応する」には移さない
                c["due"] = None
                c["when"] = meeting_date(c, datetime.date.today())
            c["moved"] = find_date(c["fields"].get("最後の動き"))
        projects.append({"name": name, "root": root, "cards": cards})
    return projects


def is_regular(card):
    """常設のカード(「常設: はい」)か。会議が終わっても消さない。"""
    return (card["fields"].get("常設") or "").strip() not in ("", "いいえ", "no", "No")


def meeting_date(card, today):
    """会議の日。「日時」に日付があればその日、「毎週木曜」のように曜日があれば、今日以降でいちばん近いその曜日。"""
    raw = card["fields"].get("日時") or ""
    day = find_date(raw)
    if day is not None:
        return day
    m = WEEKLY_RE.search(raw)
    if m:
        return today + datetime.timedelta(days=(WEEKDAYS.index(m.group(1)) - today.weekday()) % 7)
    return None


def meeting_label(card, today):
    """会議のカードに出す日時。日付は「12/3(木)」の形に直し、今日までの日数を添える。"""
    raw = (card["fields"].get("日時") or "").strip()
    if not raw:
        return '<span class="nodue">日時 未設定</span>'
    when = card.get("when")
    if when is None:
        return '<span class="nodue">%s</span>' % esc(raw)
    short = "%d/%d(%s)" % (when.month, when.day, WEEKDAYS[when.weekday()])
    weekly = find_date(raw) is None
    text = raw if weekly else DATE_RE.sub(short, raw, count=1)
    days = (when - today).days
    if days == 0:
        return '<span class="due late">%s ・ 今日</span>' % esc(text)
    if days < 0:
        note = "日時を直す" if is_regular(card) else "終わったら消す"
        return '<span class="due late">%s ・ %d 日前(%s)</span>' % (esc(text), -days, note)
    if weekly:
        return '<span class="due">%s ・ 次は %s、あと %d 日</span>' % (esc(text), short, days)
    return '<span class="due">%s ・ あと %d 日</span>' % (esc(text), days)


def doc_link(card, doc):
    """「資料」の行を、押すと開くリンクにする。プロジェクトの中にあるファイルだけをリンクにする。"""
    if URL_RE.fullmatch(doc):
        return '<span class="doc">資料を開く:%s</span>' % linkify(doc)
    path = doc.strip("`")
    root = os.path.realpath(card["root"])
    full = os.path.realpath(os.path.join(root, path))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return '<span class="doc nodoc">資料: %s(ファイルがありません)</span>' % esc(path)
    url = "file://" + urllib.parse.quote(full)
    return '<span class="doc">資料を開く:<a href="%s" target="_blank" rel="noopener">%s</a></span>' % (
        esc(url), esc(os.path.basename(full)))


def render_meeting(card, today):
    """会議のカード。件名、日時、資料のリンクは、開かなくても見える。残りは、カードを押すと開く。"""
    f = card["fields"]
    no = '<span class="no">%d 番</span>' % card["no"] if card["no"] is not None else ""
    tag = '<span class="tag">常設</span>' if is_regular(card) else ""
    head = [meeting_label(card, today)]
    head.extend(doc_link(card, d) for d in card["docs"])
    if not card["docs"]:
        head.append("資料は、まだありません")
    rows = []
    who = " / ".join(linkify(f[k]) for k in ("相手", "場所") if f.get(k))
    if who:
        rows.append(who)
    if f.get("次にやること"):
        rows.append("次にやること: " + linkify(f["次にやること"]))
    if f.get("メモ"):
        rows.append(linkify(f["メモ"]))
    rows.extend(render_item(i, today) for i in card["items"])
    rows.extend(linkify(n) for n in card["notes"])
    top = '<span class="proj">%s</span>%s%s<b>%s</b>%s' % (
        esc(card["project"]), no, tag, linkify(card["title"]),
        "".join('<span class="meta">%s</span>' % r for r in head))
    attrs = 'class="card" data-project="%s"' % esc(card["project"])
    if not rows:
        return "<div %s>%s</div>" % (attrs, top)
    key = "%s#%s" % (card["project"], card["no"] if card["no"] is not None else card["title"])
    more = "".join('<div class="meta">%s</div>' % r for r in rows)
    return '<details %s data-key="%s"><summary>%s</summary><div class="more">%s</div></details>' % (
        attrs, esc(key), top, more)


def is_late(card, today):
    return card["due"] is not None and card["due"] < today


def is_now(card, today):
    return card["due"] is not None and card["due"] <= today


def board_column(card, today):
    return "now" if is_now(card, today) else card["column"]


def esc(text):
    return html.escape(text or "", quote=True)


def linkify(text):
    out = []
    pos = 0
    for m in URL_RE.finditer(text or ""):
        out.append(esc(text[pos:m.start()]))
        url = m.group(0)
        out.append('<a href="%s" target="_blank" rel="noopener">%s</a>' % (esc(url), esc(url)))
        pos = m.end()
    out.append(esc((text or "")[pos:]))
    return "".join(out)


def due_label(card, today):
    due = card["due"]
    raw = card["fields"].get("期限")
    if due is None:
        # 期限の行がないものも、「未設定」と書いたものも、同じ表示にそろえる
        if card["column"] == "wait":
            return '<span class="due late">期限 未設定(催促する日を決める)</span>'
        if raw and raw != "未設定":
            return '<span class="nodue">期限 %s</span>' % esc(raw)
        return '<span class="nodue">期限 未設定</span>'
    days = (due - today).days
    text = "期限 %d/%d(%s)" % (due.month, due.day, WEEKDAYS[due.weekday()])
    if days < 0:
        return '<span class="due late">%s ・ %d 日超過</span>' % (text, -days)
    if days == 0:
        return '<span class="due late">%s ・ 今日</span>' % text
    return '<span class="due">%s ・ あと %d 日</span>' % (text, days)


def progress_label(card):
    items = card["items"]
    if not items:
        return ""
    return "%d つのうち %d つ済み" % (len(items), sum(1 for i in items if i["done"]))


def render_item(item, today):
    text = ("☑ " if item["done"] else "☐ ") + linkify(item["text"])
    due = item["due"]
    if due is not None and not item["done"]:
        late = " late" if due <= today else ""
        text += ' <span class="due%s">期限 %d/%d(%s)</span>' % (late, due.month, due.day, WEEKDAYS[due.weekday()])
    return '<span class="item%s">%s</span>' % (" done" if item["done"] else "", text)


def moved_label(card, today):
    raw = card["fields"].get("最後の動き")
    if not raw:
        return ""
    moved = card["moved"]
    ago = ""
    if moved is not None:
        days = (today - moved).days
        ago = "(今日)" if days == 0 else "(%d 日前)" % days if days > 0 else ""
    return "最後の動き: %s %s" % (linkify(raw), ago)


def render_card(card, today):
    if card["column"] == "meet":
        return render_meeting(card, today)
    f = card["fields"]
    late = " is-late" if is_late(card, today) else ""
    # 閉じていても見えるのは、件名と、だれの番か・期限だけ。残りは、カードを押すと開く
    head = []
    if is_now(card, today):
        head.append('<span class="origin">%s</span>' % esc(ORIGIN_LABEL[card["column"]]))
    progress = progress_label(card)
    if progress:
        head.append(esc(progress))
    due = due_label(card, today)
    if due:
        head.append(due)
    head.extend(issue_links(card))
    rows = []
    who = " / ".join(linkify(f[k]) for k in ("相手", "場所") if f.get(k))
    if who:
        rows.append(who)
    moved = moved_label(card, today)
    if moved:
        rows.append(moved)
    if f.get("次にやること"):
        rows.append("次にやること: " + linkify(f["次にやること"]))
    if f.get("メモ"):
        rows.append(linkify(f["メモ"]))
    rows.extend(render_item(i, today) for i in card["items"])
    rows.extend(linkify(n) for n in card["notes"])
    no = '<span class="no">%d 番</span>' % card["no"] if card["no"] is not None else ""
    top = '<span class="proj">%s</span>%s<b>%s</b>' % (esc(card["project"]), no, linkify(card["title"]))
    if head:
        top += '<span class="meta">%s</span>' % " ・ ".join(head)
    # 資料は、カードを開かなくても押せるように、期限の下に 1 つ 1 行で出す
    top += "".join('<span class="meta">%s</span>' % doc_link(card, d) for d in card["docs"])
    attrs = 'class="card%s" data-project="%s"' % (late, esc(card["project"]))
    if not rows:
        return "<div %s>%s</div>" % (attrs, top)
    key = "%s#%s" % (card["project"], card["no"] if card["no"] is not None else card["title"])
    more = "".join('<div class="meta">%s</div>' % r for r in rows)
    return '<details %s data-key="%s"><summary>%s</summary><div class="more">%s</div></details>' % (
        attrs, esc(key), top, more)


def sort_key(card):
    # 期限のあるものを期限の早い順に、期限のないものはそのあとに、書かれた順で並べる
    day = card.get("when") if card["column"] == "meet" else card["due"]
    return (0, day.toordinal()) if day else (1, 0)


CSS = """
:root{--bg:#f6f8fa;--card:#fff;--fg:#1f2328;--sub:#57606a;--line:#d0d7de;--now:#c0392b;--wait:#b8641a;--do:#0969da;--ask:#8250df;--later:#57606a;--meet:#1a7f37;--late:#c0392b;--latebg:#fdecea}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#161b22;--fg:#e6edf3;--sub:#9da7b3;--line:#30363d;--now:#e0675a;--wait:#e09a4f;--do:#4493f8;--ask:#a371f7;--later:#9da7b3;--meet:#3fb950;--late:#e0675a;--latebg:#3a1d1a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,"Hiragino Sans","Noto Sans JP",sans-serif;font-size:14px;line-height:1.6}
main{max-width:1280px;margin:0 auto;padding:20px 16px 48px}
h1{font-size:1.3em;margin:0}
.head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 0 4px}
.sub{color:var(--sub);font-size:.9em;margin:0 0 12px}
.filters{margin:0 0 16px}
.filters .row{display:flex;gap:6px;align-items:flex-start;margin:0 0 6px}
.filters .tab{font:inherit;font-size:.9em;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:3px 12px;cursor:pointer;user-select:none;-webkit-user-select:none;white-space:nowrap}
.filters .tab.on{background:var(--do);border-color:var(--do);color:#fff}
.filters .tab[draggable=true]{cursor:grab}
.filters .tab.moving{opacity:.4}
.filters .tab{flex:none}
.tabs{display:flex;flex-wrap:wrap;gap:6px;align-items:center;min-width:24px;min-height:30px}
#tabs-shown{flex:1}
.tabs.hidden{flex:1;border:1px dashed var(--line);border-radius:8px;padding:2px 10px}
#toggle-all{flex:none;font:inherit;font-size:.85em;color:var(--sub);background:transparent;border:1px solid var(--line);border-radius:6px;padding:3px 10px;cursor:pointer;white-space:nowrap}
#toggle-all:hover{color:var(--fg);border-color:var(--sub)}
.tabs.hidden .name{color:var(--sub);font-size:.85em}
.tabs.hidden .tab:not(.on){opacity:.6}
.filters.dragging .tabs.hidden{border-color:var(--do);background:var(--card)}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px;align-items:start}
.top{margin:0 0 20px}
.top .cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:0 14px;align-items:start}
.col h2{font-size:1em;margin:0;padding-bottom:2px}
.col .desc{color:var(--sub);font-size:.82em;margin:0 0 8px;padding-bottom:6px;border-bottom:3px solid var(--c)}
.origin{font-weight:700;color:var(--late)}
.col h2 span{color:var(--sub);font-weight:400;font-size:.9em}
.card{display:block;background:var(--card);border:1px solid var(--line);border-left:4px solid var(--c);border-radius:6px;padding:7px 10px;margin-bottom:8px;overflow-wrap:anywhere}
.card summary{cursor:pointer;list-style:none}
.card summary::-webkit-details-marker{display:none}
.card summary b::after{content:" ▸";color:var(--sub);font-weight:400}
.card[open] summary b::after{content:" ▾"}
.card .more{margin-top:6px;padding-top:6px;border-top:1px dashed var(--line)}
.card .more .meta+.meta{margin-top:2px}
.card.is-late{border-color:var(--late);border-left-color:var(--late);background:var(--latebg)}
.card b{display:block}
.proj{display:inline-block;font-size:.78em;color:var(--sub);border:1px solid var(--line);border-radius:4px;padding:0 6px;margin-bottom:4px}
.no{display:inline-block;font-size:.78em;font-weight:700;color:var(--c);border:1px solid var(--c);border-radius:4px;padding:0 6px;margin:0 0 4px 6px}
.card.is-late .no{color:var(--late);border-color:var(--late)}
.meta{display:block;color:var(--sub);font-size:.88em}
.due{font-weight:700;color:var(--c)}
.due.late{color:var(--late)}
.issue{white-space:nowrap}
.tag{display:inline-block;font-size:.78em;color:var(--sub);border:1px solid var(--line);border-radius:999px;padding:0 8px;margin:0 0 4px 6px}
.doc{font-weight:700;color:var(--fg)}
.doc.nodoc{font-weight:400;color:var(--sub)}
.item{display:block;padding-left:1.4em;text-indent:-1.4em}
.item.done{text-decoration:line-through;opacity:.6}
.empty{color:var(--sub);font-size:.9em}
a{color:var(--do)}
"""

JS = """
(function(){
  var KEY='board-project';
  var buttons=document.querySelectorAll('.filters .tab');
  // タブの並び順と、非表示にしたプロジェクトは、ブラウザが覚える
  var ORDER='board-order',HIDDEN='board-hidden';
  var bar=document.querySelector('.filters');
  var shown=document.getElementById('tabs-shown'),hid=document.getElementById('tabs-hidden');
  var cur='';
  function list(k){try{var v=JSON.parse(localStorage.getItem(k)||'[]');return Array.isArray(v)?v:[]}catch(e){return []}}
  function names(box){var a=[];if(box)box.querySelectorAll('.tab').forEach(function(b){a.push(b.dataset.project)});return a}
  function store(){
    try{
      localStorage.setItem(ORDER,JSON.stringify(names(shown).concat(names(hid))));
      localStorage.setItem(HIDDEN,JSON.stringify(names(hid)));
    }catch(e){}
  }
  if(shown&&hid){
    var tabs={},order=list(ORDER),gone=list(HIDDEN);
    shown.querySelectorAll('.tab').forEach(function(b){tabs[b.dataset.project]=b});
    // 覚えていた順に並べる。順番を覚えていないもの(新しいプロジェクト)は、表示している側の末尾に置く
    var seq=order.filter(function(n){return tabs[n]});
    Object.keys(tabs).forEach(function(n){if(seq.indexOf(n)<0)seq.push(n)});
    seq.forEach(function(n){(gone.indexOf(n)>=0?hid:shown).appendChild(tabs[n])});
  }
  function load(){try{return localStorage.getItem(KEY)||''}catch(e){return ''}}
  function save(v){try{localStorage.setItem(KEY,v)}catch(e){}}
  function apply(name){
    cur=name;
    var gone={};names(hid).forEach(function(n){gone[n]=1});
    buttons.forEach(function(b){b.classList.toggle('on',b.dataset.project===name)});
    // 「すべて」には、非表示のプロジェクトを出さない。非表示のタブを選べば、そのプロジェクトだけ出る
    var total=0;
    document.querySelectorAll('.card').forEach(function(c){
      if(!gone[c.dataset.project])total++;
      c.style.display=(name?c.dataset.project===name:!gone[c.dataset.project])?'':'none';
    });
    if(shown){
      var np=document.getElementById('n-projects'),nc=document.getElementById('n-cards');
      if(np)np.textContent=names(shown).length;
      if(nc)nc.textContent=total;
    }
    document.querySelectorAll('.col').forEach(function(col){
      var n=0;col.querySelectorAll('.card').forEach(function(c){if(c.style.display!=='none')n++});
      col.querySelector('h2 span').textContent=n+' 件';
      var e=col.querySelector('.empty');if(e)e.style.display=n?'none':'';
      if(col.classList.contains('opt'))col.style.display=n?'':'none';
    });
  }
  function pick(name){
    save(name);
    try{history.replaceState(null,'',name?'#'+encodeURIComponent(name):location.pathname)}catch(e){}
    apply(name);
    label();
  }
  buttons.forEach(function(b){
    b.addEventListener('click',function(){pick(b.dataset.project)});
    b.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();pick(b.dataset.project)}});
  });
  // タブをドラッグして並べ替える。「非表示」の枠に落とすと隠れ、枠から出すと戻る
  var drag=null;
  function before(box,x,y){
    var els=box.querySelectorAll('.tab');
    for(var i=0;i<els.length;i++){
      if(els[i]===drag)continue;
      var r=els[i].getBoundingClientRect();
      if(y<r.top||(y<=r.bottom&&x<r.left+r.width/2))return els[i];
    }
    return null;
  }
  if(shown&&hid){
    [shown,hid].forEach(function(box){
      box.addEventListener('dragover',function(e){
        if(!drag)return;
        e.preventDefault();
        var hit=before(box,e.clientX,e.clientY);
        if(drag.parentNode!==box||drag.nextElementSibling!==hit)box.insertBefore(drag,hit);
      });
      box.addEventListener('drop',function(e){e.preventDefault()});
    });
    buttons.forEach(function(b){
      if(!b.draggable)return;
      b.addEventListener('dragstart',function(e){
        drag=b;b.classList.add('moving');bar.classList.add('dragging');
        try{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',b.dataset.project)}catch(x){}
      });
      b.addEventListener('dragend',function(){
        drag=null;b.classList.remove('moving');bar.classList.remove('dragging');
        store();apply(cur);label();
      });
    });
  }
  var want='';
  try{want=decodeURIComponent(location.hash.slice(1))}catch(e){}
  if(!want)want=load();
  var known=false;buttons.forEach(function(b){if(b.dataset.project===want)known=true});
  apply(known?want:'');
  // 開いたカードを覚えておき、読み直しても開いたままにする
  var OPEN='board-open';
  var cards=document.querySelectorAll('details.card');
  function opened(){try{return JSON.parse(localStorage.getItem(OPEN)||'[]')}catch(e){return []}}
  function remember(){
    var keys=[];cards.forEach(function(d){if(d.open)keys.push(d.dataset.key)});
    try{localStorage.setItem(OPEN,JSON.stringify(keys))}catch(e){}
  }
  // ボタンは 1 つ。見えているカードに閉じたものがあれば「開く」、すべて開いていれば「閉じる」になる
  var all=document.getElementById('toggle-all');
  function anyClosed(){
    var n=false;cards.forEach(function(d){if(d.style.display!=='none'&&!d.open)n=true});return n;
  }
  function label(){if(all)all.textContent=anyClosed()?'詳細を開く':'詳細を閉じる'}
  var was=opened();
  cards.forEach(function(d){
    if(was.indexOf(d.dataset.key)>=0)d.open=true;
    d.addEventListener('toggle',function(){remember();label()});
  });
  if(all)all.addEventListener('click',function(){
    var on=anyClosed();
    cards.forEach(function(d){if(d.style.display!=='none')d.open=on});
    label();
  });
  label();
  // 開いたままで読み直す。絞り込みは、アドレスの # と保存した値の両方から戻す
  // ドラッグの途中では読み直さない
  function reload(){if(drag){setTimeout(reload,5000)}else{location.reload()}}
  setTimeout(reload,RELOAD_MS);
})();
"""


def render(projects, now):
    today = now.date()
    cards = [c for p in projects for c in p["cards"]]
    parts = [
        '<!doctype html>\n<html lang="ja"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>タスクボード</title><style>%s</style></head><body><main>" % CSS,
        # 「詳細を開く」は、すべてのカードに効く。プロジェクトを選ぶタブとは離して、見出しの行の右端に置く
        '<div class="head"><h1>タスクボード</h1>%s</div>' % (
            '<button id="toggle-all">詳細を開く</button>' if cards else ""),
        '<p class="sub">%s 時点 ・ <span id="n-projects">%d</span> プロジェクト ・ <span id="n-cards">%d</span> 件。'
        'カードを押すと、詳細が開きます。開いたままで、%d 秒ごとに読み直します。%s</p>' % (
            now.strftime("%Y-%m-%d %H:%M"), len(projects), len(cards), RELOAD_SECONDS,
            "タブは、ドラッグで並べ替えられます。「非表示」の枠に入れたプロジェクトは、「すべて」に出ません。"
            if len(projects) > 1 else ""),
    ]
    buttons = []
    if len(projects) > 1:
        # 並び順と非表示は、ブラウザが覚える。ここでは、一覧の順にすべてを表示の側に並べる
        tab = '<span class="tab" role="button" tabindex="0"%s data-project="%s">%s</span>'
        buttons.append(tab % ("", "", "すべて"))
        buttons.append('<span class="tabs" id="tabs-shown">%s</span>' % "".join(
            tab % (' draggable="true"', esc(p["name"]), esc(p["name"])) for p in projects))
    rows = []
    if buttons:
        rows.append('<div class="row">%s</div>' % "".join(buttons))
    if len(projects) > 1:
        # 「非表示」の枠は、タブの次の行に出す
        rows.append('<div class="row"><span class="tabs hidden" id="tabs-hidden">'
                    '<span class="name">非表示</span></span></div>')
    if rows:
        parts.append('<div class="filters">%s</div>' % "".join(rows))
    if not projects:
        parts.append('<p class="empty">タスクボード.md のあるプロジェクトが、まだありません。</p>')
    opened = False
    for key, title, desc in COLUMNS:
        col = sorted((c for c in cards if board_column(c, today) == key), key=sort_key)
        if key == "meet" and not col:
            continue  # 会議のカードがなければ、節ごと出さない
        if key not in TOP_COLUMNS and not opened:
            parts.append('<div class="cols">')
            opened = True
        body = "".join(render_card(c, today) for c in col)
        if key != "meet":
            body += '<p class="empty"%s>なし</p>' % (' style="display:none"' if col else "")
        cls = (" top" if key in TOP_COLUMNS else "") + (" opt" if key == "meet" else "")
        parts.append('<section class="col%s" style="--c:var(--%s)"><h2>%s <span>%d 件</span></h2>'
                     '<p class="desc">%s</p><div class="cards">%s</div></section>' % (
                         cls, key, title, len(col), desc, body))
    script = JS.replace("RELOAD_MS", str(RELOAD_SECONDS * 1000))
    parts.append("</div></main><script>%s</script></body></html>\n" % script)
    return "\n".join(parts)


def build():
    projects = collect()
    text = render(projects, datetime.datetime.now())
    out_dir = os.path.dirname(OUT_FILE)
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, OUT_FILE)
    return projects


def read_hook_input():
    try:
        return json.load(sys.stdin)
    except (ValueError, OSError):
        return {}


def is_stale():
    """ボードを作り直す必要があるか。正本がボードより新しい、またはボードが前の日のもの。"""
    try:
        built = os.path.getmtime(OUT_FILE)
    except OSError:
        return True
    if datetime.date.fromtimestamp(built) != datetime.date.today():
        return True
    try:
        if os.path.getmtime(PROJECTS_FILE) > built:
            return True
    except OSError:
        pass
    for root in read_projects():
        try:
            if os.path.getmtime(os.path.join(root, SOURCE_REL)) > built:
                return True
        except OSError:
            continue
    return False


def hook_edit():
    read_hook_input()
    if not is_stale():
        return
    projects = build()
    msg = "タスクボードを作り直しました(%d プロジェクト、%d 件)。" % (
        len(projects), sum(len(p["cards"]) for p in projects))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}},
                     ensure_ascii=False))


def hook_start():
    data = read_hook_input()
    projects = build()
    cwd = os.path.realpath(data.get("cwd") or os.getcwd())
    today = datetime.date.today()
    for p in projects:
        root = os.path.realpath(p["root"])
        if cwd != root and not cwd.startswith(root + os.sep):
            continue
        if not p["cards"]:
            return
        lines = []
        for c in p["cards"]:
            no = "%d 番" % c["no"] if c["no"] is not None else "番号なし"
            if c["column"] == "meet":
                info = ["日時 " + (c["fields"].get("日時") or "未設定")]
                if is_regular(c):
                    info.append("常設")
                elif c.get("when") is not None and c["when"] < today:
                    info.append("日時を過ぎている。会議が終わっていれば消す")
                info.append("資料 " + ("、".join(c["docs"]) or "なし"))
                lines.append("- %s [%s] %s(%s)" % (no, SECTION_NAMES["meet"], c["title"], "、".join(info)))
                continue
            if c["due"] is None:
                due = "期限なし"
            elif is_late(c, today):
                due = "期限 %s、%d 日超過" % (c["due"].isoformat(), (today - c["due"]).days)
            else:
                due = "期限 %s" % c["due"].isoformat()
            if c["items"]:
                due += "、項目 " + progress_label(c)
            if issue_keys(c):
                due += "、課題 " + "、".join(issue_keys(c))
            lines.append("- %s [%s] %s(%s)" % (no, SECTION_NAMES[c["column"]], c["title"], due))
        msg = ("このプロジェクトのタスクボード(%s)のカードです。利用者が動く・待つことの一覧で、"
               "書き換えの決まりは ~/.claude/skills/00-board/format.md にあります。"
               "作業の中で、返事が来た・片づいた・増えた、に気づいたら書き換えてください。\n%s") % (
                   SOURCE_REL, "\n".join(lines))
        late = [c for c in p["cards"] if is_late(c, today)]
        if late:
            msg += ("\n期限を過ぎたカードが %d 件あります。最初の応答で利用者に伝え、"
                    "どうするか(催促する、期限を延ばす、片づいたので消す)を尋ねてください。") % len(late)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}},
                         ensure_ascii=False))
        return


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        projects = build()
        print("作り直しました: %s(%d プロジェクト、%d 件)" % (
            OUT_FILE, len(projects), sum(len(p["cards"]) for p in projects)))
    elif cmd == "open":
        projects = build()
        subprocess.run(["open", OUT_FILE], check=False)
        today = datetime.date.today()
        cards = [c for p in projects for c in p["cards"]]
        print("開きました: %s(いま対応する %d 件、全体 %d 件)" % (
            OUT_FILE, sum(1 for c in cards if is_now(c, today)), len(cards)))
    elif cmd == "hook-edit":
        hook_edit()
    elif cmd == "hook-start":
        hook_start()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # hook がセッションを止めないようにする
        print("board.py: %s" % e, file=sys.stderr)
        sys.exit(0 if len(sys.argv) > 1 and sys.argv[1].startswith("hook-") else 1)
