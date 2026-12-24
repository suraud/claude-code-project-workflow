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
    ("doing", "対応中"),
    ("wait", "回答待ち"),
    ("do", "やる"),
    ("ask", "質問"),
    ("later", "手が空いたら"),
    ("meet", "会議"),
]
# ボードの区画。最初の「対応中」は、正本の「対応中」の節のカード(00-pane が、担当のペインを開いているあいだ置く)。
# カードがあるときだけ出す。期限が今日までのカードも、ここに出す。
# 次の「いま対応する」には、期限が今日までのカードが、節に関係なく集まる。
# 「会議の準備」は、その下の段に置き、カードがあるときだけ出す。残りは、下の段に列として並べる
COLUMNS = [
    ("doing", "対応中", "ペインを開いて進めているもの"),
    ("now", "いま対応する", "期限が今日まで、または過ぎたもの"),
    ("meet", "会議の準備", "会議ごとの最新の資料。日時の近い順"),
    ("do", "自分の番", "自分がやる・決める"),
    ("ask", "質問に答える", "Claude からの質問"),
    ("wait", "相手の番", "相手の回答待ち"),
    ("later", "手が空いたら", "急がないもの"),
]
ORIGIN_LABEL = {"wait": "相手の番 → 催促する", "do": "自分の番", "ask": "質問に答える", "later": "手が空いたら"}
# 「対応中」のカードに出す、もとの節(「戻る先」の行)の印
BACK_LABEL = {"wait": "相手の番", "do": "自分の番", "ask": "質問に答える", "later": "手が空いたら", "meet": "会議"}
SECTION_NAMES = {"wait": "相手の回答待ち", "do": "自分がやる・決める", "ask": "Claude からの質問", "later": "手が空いたら",
                 "meet": "会議の準備"}
FIELD_ORDER = ["戻る先", "相手", "課題", "課題の期限日", "場所", "期限", "最後の動き", "次にやること", "メモ", "日時", "資料", "常設"]
# 1〜2 文で書く行。これより長いと、書き換えたときに hook が知らせる(字数は目安)
SHORT_FIELDS = ("次にやること", "最後の動き", "メモ")
LONG_CHARS = 120
# 「会議の準備」のカードの「日時」。日付がなくても、「毎週木曜」のように曜日があれば、次の開催日を計算する
WEEKLY_RE = re.compile(r"毎週\s*([月火水木金土日])")
# ファイルの先頭(最初の節より前)に書く「課題のリンク: URL の頭」。この後ろに課題キーをつなげて、リンクにする
ISSUE_BASE_RE = re.compile(r"^課題のリンク[::]\s*(https?://\S+)\s*$")
DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
# 項目の行: 字下げした「- [ ] 文」「- [x] 文」。文の中の「(期限: 2026-01-15)」が、その項目の期限になる
ITEM_RE = re.compile(r"^\[([ xX])\]\s+(.+)$")
ITEM_DUE_RE = re.compile(r"\s*[((]期限[::]\s*(\d{4}-\d{1,2}-\d{1,2})\s*[))]")
URL_RE = re.compile(r"https?://[^\s<>\"'）)」]+")
# 項目の文の頭: 「3. [545] 待ち: 文」。番号、課題の番号、「待ち:」(相手の番)は、どれも省ける
ITEM_HEAD_RE = re.compile(r"^(?:(\d+)[.．]\s*)?(?:\[([^\]]+)\]\s*)?(待ち\s*[::]\s*)?(.*)$", re.S)
# 「課題の期限日」の行の終わりの、確かめた日時の注記
CHECKED_RE = re.compile(r"[((]([^()()]*)[))]\s*$")
SHORT_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)")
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
                if due:
                    text = ITEM_DUE_RE.sub("", text).strip()
                head = ITEM_HEAD_RE.match(text)
                card["items"].append({
                    "done": item.group(1) != " ",
                    "num": head.group(1),
                    "tag": head.group(2),
                    "wait": bool(head.group(3)),
                    "text": head.group(4).strip(),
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
        # 「対応中」の節のカードは、もとの節(「戻る先」の行)のカードとして扱い、対応中の印を持たせる。
        # 期限、会議の日時、並び順は、もとの節の決まりのまま。「戻る先」が読めなければ、「やる」とみなす
        c["doing"] = c["column"] == "doing"
        if c["doing"]:
            back = c["fields"].get("戻る先") or ""
            c["column"] = next((key for key, word in SECTIONS if key != "doing" and word in back), "do")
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


def issue_url(card, key):
    if URL_RE.fullmatch(key):
        return key
    if card.get("issue_base"):
        return card["issue_base"] + key
    return None


def find_issue(card, tag):
    """項目や「課題の期限日」に書かれた番号(545 など)から、カードの課題キーを探す。"""
    for key in issue_keys(card):
        if key == tag or key.endswith("-" + tag) or key.rstrip("/").endswith("/" + tag):
            return key
    return None


def near_date(month, day, today):
    """年のない日付(12/16)を、今日にいちばん近い年の日付にする。"""
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            d = datetime.date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    return best


def issue_dues(card, today):
    """「課題の期限日」の行を、課題ごとに分ける。書き方は「545 12/16 担当、680 2026-12-18 担当(確かめた日時)」。"""
    raw = (card["fields"].get("課題の期限日") or "").strip()
    if not raw:
        return [], ""
    checked = ""
    m = CHECKED_RE.search(raw)
    if m:
        checked, raw = m.group(1).strip(), raw[:m.start()].strip()
    out = []
    for part in re.split(r"[、,,]", raw):
        part = part.strip()
        if not part:
            continue
        tag, _, rest = part.partition(" ")
        rest = rest.strip()
        day = find_date(rest)
        if day is not None:
            rest = DATE_RE.sub("", rest, count=1).strip()
        else:
            m = SHORT_DATE_RE.search(rest)
            if m:
                day = near_date(int(m.group(1)), int(m.group(2)), today)
                rest = (rest[:m.start()] + rest[m.end():]).strip()
        out.append({"tag": tag, "key": find_issue(card, tag), "day": day, "rest": rest,
                    "done": "完了" in rest})
    return out, checked


def open_items(card):
    return [i for i in card["items"] if not i["done"]]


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
            rest = open_items(c)
            own = [i for i in rest if not i["wait"]]
            # カードの期限は、利用者が次に動く日。「期限」の行と、済んでいない自分の項目の期限のうち、いちばん近い日。
            # 待ちの項目の期限(催促する日)は、自分の項目が残っていないときだけ数える
            dues = [find_date(c["fields"].get("期限"))]
            dues += [i["due"] for i in (own or rest)]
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


def is_late(card, today):
    return card["due"] is not None and card["due"] < today


def is_now(card, today):
    return card["due"] is not None and card["due"] <= today


def board_column(card, today):
    if card.get("doing"):
        return "doing"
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
    """項目の残り。「やること 5 件 ・ 待ち 3 件」。"""
    if not card["items"]:
        return ""
    rest = open_items(card)
    if not rest:
        return "項目はすべて済み"
    wait = sum(1 for i in rest if i["wait"])
    parts = []
    if len(rest) - wait:
        parts.append("やること %d 件" % (len(rest) - wait))
    if wait:
        parts.append("待ち %d 件" % wait)
    return " ・ ".join(parts)


def rich(text):
    """文を HTML にする。URL はリンクに、`…` は等幅にする。"""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", linkify(text))


def short_key(key):
    """課題キーを、どの課題管理のプロジェクトのものかが分かる短い形にする。ALL_PROJ_SYS-2535 は ALL-2535。短いキーは、そのまま。"""
    key = key.rstrip("/").rsplit("/", 1)[-1]
    m = re.match(r"^(.+)-(\d+)$", key)
    if not m or len(key) <= 12:
        return key
    return "%s-%s" % (re.split(r"[_-]", m.group(1))[0], m.group(2))


def issue_label(card, tag):
    key = find_issue(card, tag)
    return short_key(key) if key else tag


def issue_chip(card, tag):
    key = find_issue(card, tag)
    url = issue_url(card, key) if key else None
    if url:
        return '<a class="chip" href="%s" target="_blank" rel="noopener" title="%s">%s</a>' % (
            esc(url), esc(key), esc(short_key(key)))
    return '<span class="chip">%s</span>' % esc(short_key(key) if key else tag)


def render_item(card, item, today):
    text = "☑ " if item["done"] else "☐ "
    if item["num"]:
        text += '<span class="num">%s.</span> ' % esc(item["num"])
    if item["tag"]:
        text += issue_chip(card, item["tag"]) + " "
    if item["wait"]:
        text += '<span class="waiting">待ち</span> '
    text += rich(item["text"])
    due = item["due"]
    if due is not None and not item["done"]:
        late = " late" if due <= today else ""
        text += ' <span class="due%s">%d/%d(%s)まで</span>' % (late, due.month, due.day, WEEKDAYS[due.weekday()])
    cls = " done" if item["done"] else " wait" if item["wait"] else ""
    return '<span class="item%s">%s</span>' % (cls, text)


def render_issue_dues(card, today):
    """課題ごとの期限日を、札にして並べる。今日まで・過ぎたものは赤くする。「課題の期限日」の行がなければ、課題キーだけを並べる。"""
    dues, checked = issue_dues(card, today)
    if not dues:
        keys = issue_links(card)
        return '<div class="idues">%s</div>' % " ".join(keys) if keys else ""
    chips = []
    for d in dues:
        late = d["day"] is not None and d["day"] <= today and not d["done"]
        body = issue_chip(card, d["tag"])
        if d["day"] is not None:
            body += " %d/%d(%s)" % (d["day"].month, d["day"].day, WEEKDAYS[d["day"].weekday()])
        if d["rest"]:
            body += " " + esc(d["rest"])
        chips.append('<span class="idue%s%s">%s</span>' % (" late" if late else "", " done" if d["done"] else "", body))
    note = '<span class="checked">%s</span>' % esc(checked) if checked else ""
    return '<div class="idues">%s%s</div>' % ("".join(chips), note)


def issue_alert(card, today):
    """一覧に出す知らせ。期限日が今日まで・過ぎた課題を、赤で出す。"""
    dues, _ = issue_dues(card, today)
    late = [d for d in dues if d["day"] is not None and d["day"] <= today and not d["done"]]
    if not late:
        return ""
    return '<span class="due late">課題の期限日: %s</span>' % "、".join(
        "%s は %d/%d" % (esc(issue_label(card, d["tag"])), d["day"].month, d["day"].day) for d in late)


def moved_label(card, today):
    raw = card["fields"].get("最後の動き")
    if not raw:
        return ""
    moved = card["moved"]
    ago = ""
    if moved is not None:
        days = (today - moved).days
        ago = "(今日)" if days == 0 else "(%d 日前)" % days if days > 0 else ""
    return "%s %s" % (rich(raw), ago)


def card_key(card):
    return "%s#%s" % (card["project"], card["no"] if card["no"] is not None else card["title"])


def card_no(card):
    return '<span class="no">%d 番</span>' % card["no"] if card["no"] is not None else ""


def render_row(card, today, mirror=False):
    """左の一覧の 1 行。件名、期限、残りの項目の数、次にやること。押すと、右に詳細が出る。

    mirror は、「対応中」の会議のカードを、「会議の準備」の一覧にも出すときの 2 つ目の行(件数と矢印キーでは数えない)。
    """
    f = card["fields"]
    lines = []
    if card["column"] == "meet":
        lines.append(meeting_label(card, today))
    else:
        meta = []
        if is_now(card, today) and not card.get("doing"):  # 「対応中」のカードは、もとの節の印を、件名の上に出す
            meta.append('<span class="origin">%s</span>' % esc(ORIGIN_LABEL[card["column"]]))
        meta.append(due_label(card, today))
        progress = progress_label(card)
        if progress:
            meta.append(esc(progress))
        lines.append(" ・ ".join(meta))
    alert = issue_alert(card, today)
    if alert:
        lines.append(alert)
    if f.get("次にやること"):
        lines.append('<span class="rnext">%s</span>' % esc(f["次にやること"]))
    # 資料は、詳細を出さなくても押せるように、一覧にも出す
    lines.extend(doc_link(card, d) for d in card["docs"])
    # 課題の番号も、一覧に出す。押すと、課題が開く
    keys = issue_keys(card)
    if keys:
        lines.append('<span class="rkeys">%s</span>' % " ".join(issue_chip(card, k) for k in keys))
    tag = '<span class="tag">常設</span>' if card["column"] == "meet" and is_regular(card) else ""
    if card.get("doing"):
        tag += '<span class="tag">%s</span>' % ("対応中" if mirror else esc(BACK_LABEL[card["column"]]))
    return ('<div class="row%s" role="button" tabindex="0" data-key="%s" data-project="%s"%s>'
            '<span class="rhead"><span class="proj">%s</span>%s%s</span><b>%s</b>%s</div>') % (
                " is-late" if is_late(card, today) else "", esc(card_key(card)), esc(card["project"]),
                ' data-mirror="1"' if mirror else "",
                esc(card["project"]), card_no(card), tag, esc(card["title"]),
                "".join('<span class="rline">%s</span>' % l for l in lines))


def block(label, body, cls=""):
    if not body:
        return ""
    return '<section class="blk%s"><h3>%s</h3>%s</section>' % (" " + cls if cls else "", esc(label), body)


def render_pane(card, today):
    """右の詳細。上から、次にやること、済んでいない項目、課題、背景(相手、最後の動き、場所、メモ)、済んだ項目。"""
    f = card["fields"]
    meet = card["column"] == "meet"
    meta = [meeting_label(card, today) if meet else due_label(card, today)]
    if card.get("doing"):
        meta.append(esc("対応中(戻る先: %s)" % SECTION_NAMES[card["column"]]))
    elif not meet:
        meta.append(esc(ORIGIN_LABEL[card["column"]] if is_now(card, today) else SECTION_NAMES[card["column"]]))
    progress = progress_label(card)
    if progress:
        meta.append(esc(progress))
    head = '<header><span class="proj">%s</span>%s%s<h2>%s</h2><p class="pmeta">%s</p></header>' % (
        esc(card["project"]), card_no(card),
        '<span class="tag">常設</span>' if meet and is_regular(card) else "",
        linkify(card["title"]), " ・ ".join(meta))
    parts = [head]
    if card["docs"]:
        parts.append('<div class="docs">%s</div>' % "".join(doc_link(card, d) for d in card["docs"]))
    if f.get("次にやること"):
        parts.append(block("次にやること", '<p class="next">%s</p>' % rich(f["次にやること"])))
    rest = open_items(card)
    if rest:
        parts.append(block("項目", '<div class="items">%s</div>' % "".join(render_item(card, i, today) for i in rest)))
    parts.append(block("課題", render_issue_dues(card, today)))
    rows = []
    for name in ("相手", "最後の動き", "場所", "メモ"):
        if f.get(name):
            value = moved_label(card, today) if name == "最後の動き" else rich(f[name])
            rows.append("<dt>%s</dt><dd>%s</dd>" % (name, value))
    rows.extend("<dt></dt><dd>%s</dd>" % rich(n) for n in card["notes"])
    if rows:
        parts.append(block("背景", "<dl>%s</dl>" % "".join(rows), "quiet"))
    done = [i for i in card["items"] if i["done"]]
    if done:
        parts.append('<details class="done"><summary>済んだ項目 %d 件</summary><div class="items">%s</div></details>' % (
            len(done), "".join(render_item(card, i, today) for i in done)))
    return '<article class="pane" data-key="%s">%s</article>' % (esc(card_key(card)), "".join(p for p in parts if p))


def sort_key(card):
    # 期限のあるものを期限の早い順に、期限のないものはそのあとに、書かれた順で並べる
    day = card.get("when") if card["column"] == "meet" else card["due"]
    return (0, day.toordinal()) if day else (1, 0)


CSS = """
:root{--bg:#f6f8fa;--card:#fff;--fg:#1f2328;--sub:#57606a;--line:#d0d7de;--sel:#ddf4ff;--doing:#bf3989;--now:#c0392b;--wait:#b8641a;--do:#0969da;--ask:#8250df;--later:#57606a;--meet:#1a7f37;--late:#c0392b;--latebg:#fdecea}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#161b22;--fg:#e6edf3;--sub:#9da7b3;--line:#30363d;--sel:#10294a;--doing:#e275ad;--now:#e0675a;--wait:#e09a4f;--do:#4493f8;--ask:#a371f7;--later:#9da7b3;--meet:#3fb950;--late:#e0675a;--latebg:#3a1d1a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,"Hiragino Sans","Noto Sans JP",sans-serif;font-size:14px;line-height:1.6}
main{max-width:1440px;margin:0 auto;padding:16px 16px 48px}
h1{font-size:1.3em;margin:0}
a{color:var(--do)}
.sub{color:var(--sub);font-size:.85em;margin:2px 0 10px}
.empty{color:var(--sub);font-size:.9em}
/* プロジェクトのタブ */
.filters{margin:0 0 14px}
.filters .row-tabs{display:flex;gap:6px;align-items:flex-start;margin:0 0 6px}
.filters .tab{flex:none;font:inherit;font-size:.9em;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:3px 12px;cursor:pointer;user-select:none;-webkit-user-select:none;white-space:nowrap}
.filters .tab.on{background:var(--do);border-color:var(--do);color:#fff}
.filters .tab[draggable=true]{cursor:grab}
.filters .tab.moving{opacity:.4}
.tabs{display:flex;flex-wrap:wrap;gap:6px;align-items:center;min-width:24px;min-height:30px}
#tabs-shown{flex:1}
.tabs.hidden{flex:1;border:1px dashed var(--line);border-radius:8px;padding:2px 10px}
.tabs.hidden .name{color:var(--sub);font-size:.85em}
.tabs.hidden .tab:not(.on){opacity:.6}
.filters.dragging .tabs.hidden{border-color:var(--do);background:var(--card)}
/* 左に一覧、右に詳細 */
.app{display:grid;grid-template-columns:minmax(300px,400px) minmax(0,1fr);gap:20px;align-items:start}
.group{margin:0 0 18px}
.group h2{font-size:.95em;margin:0 0 6px;padding-bottom:4px;border-bottom:3px solid var(--c)}
.group h2 span{color:var(--sub);font-weight:400;font-size:.9em}
.row{display:block;background:var(--card);border:1px solid var(--line);border-left:4px solid var(--c);border-radius:6px;padding:6px 10px;margin-bottom:6px;cursor:pointer;overflow-wrap:anywhere}
.row:hover{border-color:var(--c)}
.row.on{background:var(--sel);border-color:var(--c);box-shadow:0 0 0 1px var(--c)}
.row.is-late{border-left-color:var(--late)}
.row b{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.rhead{display:block;line-height:1.3}
.rline{display:block;color:var(--sub);font-size:.86em}
.rnext{display:block;color:var(--fg);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rnext::before{content:"→ ";color:var(--sub)}
.rkeys{display:block;margin-top:2px}
.rkeys .chip{margin-right:2px;background:var(--card)}
body.one .row .proj{display:none}
body.one .row .no{margin-left:0}
.proj{display:inline-block;font-size:.76em;color:var(--sub);border:1px solid var(--line);border-radius:4px;padding:0 6px}
.no{display:inline-block;font-size:.76em;font-weight:700;color:var(--c);border:1px solid var(--c);border-radius:4px;padding:0 6px;margin-left:6px}
.tag{display:inline-block;font-size:.76em;color:var(--sub);border:1px solid var(--line);border-radius:999px;padding:0 8px;margin-left:6px}
.due{font-weight:700;color:var(--c)}
.due.late,.origin{font-weight:700;color:var(--late)}
.doc{font-weight:700;color:var(--fg)}
.doc.nodoc{font-weight:400;color:var(--sub)}
.issue{white-space:nowrap}
/* 詳細 */
.detail{position:sticky;top:12px;max-height:calc(100vh - 24px);overflow:auto;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:18px 24px 24px;min-height:200px}
.pane{max-width:64em;font-size:15px;overflow-wrap:anywhere}
.pane header{margin-bottom:14px;padding-bottom:10px;border-bottom:1px solid var(--line)}
.pane .no{color:var(--do);border-color:var(--do)}
.pane h2{font-size:1.25em;line-height:1.4;margin:6px 0 2px}
.pmeta{margin:0;color:var(--sub);font-size:.9em}
.pmeta .due{color:var(--do)}
.pmeta .due.late{color:var(--late)}
.docs{margin:0 0 14px}
.docs .doc{display:block}
.blk{margin:0 0 18px}
.blk h3{font-size:.8em;font-weight:400;color:var(--sub);margin:0 0 4px;letter-spacing:.04em}
.next{margin:0;font-size:1.08em;font-weight:700;line-height:1.6}
.item{display:block;padding:3px 0 3px 1.5em;text-indent:-1.5em}
.item.wait{color:var(--sub)}
.item.done{text-decoration:line-through;opacity:.6}
.item .num{color:var(--sub)}
.item .due{font-weight:400;white-space:nowrap;color:var(--sub);font-size:.9em}
.item .due.late{font-weight:700;color:var(--late)}
.waiting{display:inline-block;text-indent:0;font-size:.8em;color:var(--wait);border:1px solid var(--wait);border-radius:4px;padding:0 5px}
.chip{display:inline-block;text-indent:0;font-size:.8em;border:1px solid var(--line);border-radius:4px;padding:0 5px;white-space:nowrap;text-decoration:none}
.idue{display:inline-block;border:1px solid var(--line);border-radius:6px;padding:1px 8px;margin:0 8px 6px 0;font-size:.92em}
.idue.late{border-color:var(--late);color:var(--late);font-weight:700}
.idue.done{opacity:.6}
.idue .chip{border:0;padding:0;font-weight:700;font-size:1em}
.checked{display:block;font-size:.8em;color:var(--sub)}
.quiet{font-size:.9em;color:var(--sub)}
.quiet dl{display:grid;grid-template-columns:6em minmax(0,1fr);gap:4px 10px;margin:0}
.quiet dt{white-space:nowrap}
.quiet dd{margin:0}
.done{font-size:.9em;color:var(--sub)}
.done summary{cursor:pointer}
code{font-family:ui-monospace,Menlo,monospace;font-size:.9em;background:var(--bg);border-radius:3px;padding:0 3px}
#panes{display:none}
/* 狭い画面では 1 列にし、詳細は、選んだ行のすぐ下に出す */
@media (max-width:860px){
  .app{display:block}
  .detail{display:none}
  .list .pane{background:var(--card);border:1px solid var(--do);border-radius:6px;padding:12px 14px;margin:0 0 10px}
}
"""

JS = """
(function(){
  var K={project:'board-project',order:'board-order',hidden:'board-hidden',sel:'board-selected'};
  function get(k){try{return localStorage.getItem(k)||''}catch(e){return ''}}
  function set(k,v){try{localStorage.setItem(k,v)}catch(e){}}
  function list(k){try{var v=JSON.parse(get(k)||'[]');return Array.isArray(v)?v:[]}catch(e){return []}}
  var bar=document.querySelector('.filters');
  var shown=document.getElementById('tabs-shown'),hid=document.getElementById('tabs-hidden');
  var tabs=document.querySelectorAll('.filters .tab');
  var rows=[].slice.call(document.querySelectorAll('.row'));
  var detail=document.getElementById('detail'),store=document.getElementById('panes'),hint=document.getElementById('hint');
  var panes={};document.querySelectorAll('.pane').forEach(function(p){panes[p.dataset.key]=p});
  var narrow=window.matchMedia('(max-width:860px)');
  var cur='',sel='',drag=null;
  function names(box){var a=[];if(box)box.querySelectorAll('.tab').forEach(function(b){a.push(b.dataset.project)});return a}
  function visible(r){return r.style.display!=='none'}
  function rowOf(key){for(var i=0;i<rows.length;i++)if(rows[i].dataset.key===key)return rows[i];return null}
  // タブの並び順と、非表示にしたプロジェクトは、ブラウザが覚える
  if(shown&&hid){
    var byName={},order=list(K.order),gone=list(K.hidden);
    shown.querySelectorAll('.tab').forEach(function(b){byName[b.dataset.project]=b});
    var seq=order.filter(function(n){return byName[n]});
    Object.keys(byName).forEach(function(n){if(seq.indexOf(n)<0)seq.push(n)});
    seq.forEach(function(n){(gone.indexOf(n)>=0?hid:shown).appendChild(byName[n])});
  }
  // 選んだカードの詳細を出す。広い画面では右の欄に、狭い画面では行のすぐ下に出す
  function show(key){
    document.querySelectorAll('.pane.on').forEach(function(p){p.classList.remove('on');store.appendChild(p)});
    var row=rowOf(key),p=panes[key];
    rows.forEach(function(r){r.classList.toggle('on',!!row&&r.dataset.key===key)});
    sel=row&&p?key:'';
    if(hint)hint.style.display=sel?'none':'';
    if(!sel)return;
    p.classList.add('on');
    if(narrow.matches)row.parentNode.insertBefore(p,row.nextSibling);else detail.appendChild(p);
  }
  function pickRow(key){show(key);set(K.sel,key);if(!narrow.matches)detail.scrollTop=0}
  // プロジェクトで絞る。「すべて」には、非表示のプロジェクトを出さない
  function apply(name){
    cur=name;
    var gone={};names(hid).forEach(function(n){gone[n]=1});
    tabs.forEach(function(b){b.classList.toggle('on',b.dataset.project===name)});
    document.body.classList.toggle('one',!!name);
    var total=0;
    rows.forEach(function(r){
      var p=r.dataset.project;
      if(!gone[p]&&!r.dataset.mirror)total++;
      r.style.display=(name?p===name:!gone[p])?'':'none';
    });
    var np=document.getElementById('n-projects'),nc=document.getElementById('n-cards');
    if(np&&shown)np.textContent=names(shown).length;
    if(nc)nc.textContent=total;
    document.querySelectorAll('.group').forEach(function(g){
      var n=0;g.querySelectorAll('.row').forEach(function(r){if(visible(r))n++});
      g.querySelector('h2 span').textContent=n+' 件';
      g.style.display=n?'':'none';
    });
    var keep=rowOf(sel||get(K.sel)),first=null;
    rows.forEach(function(r){if(!first&&visible(r))first=r});
    show(keep&&visible(keep)?keep.dataset.key:(first?first.dataset.key:''));
  }
  function pickTab(name){
    set(K.project,name);
    try{history.replaceState(null,'',name?'#'+encodeURIComponent(name):location.pathname)}catch(e){}
    apply(name);
  }
  tabs.forEach(function(b){
    b.addEventListener('click',function(){pickTab(b.dataset.project)});
    b.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();pickTab(b.dataset.project)}});
  });
  rows.forEach(function(r){
    r.addEventListener('click',function(e){if(e.target.closest('a'))return;pickRow(r.dataset.key)});
    r.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();pickRow(r.dataset.key)}});
  });
  // 上下の矢印キーで、前後のカードに移る
  document.addEventListener('keydown',function(e){
    if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    var v=rows.filter(function(r){return visible(r)&&!r.dataset.mirror}),i=v.indexOf(rowOf(sel));
    var next=v[i+(e.key==='ArrowDown'?1:-1)];
    if(!next)return;
    e.preventDefault();
    pickRow(next.dataset.key);
    next.scrollIntoView({block:'nearest'});
  });
  narrow.addEventListener('change',function(){show(sel)});
  // タブをドラッグして並べ替える。「非表示」の枠に落とすと隠れ、枠から出すと戻る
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
    tabs.forEach(function(b){
      if(!b.draggable)return;
      b.addEventListener('dragstart',function(e){
        drag=b;b.classList.add('moving');bar.classList.add('dragging');
        try{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',b.dataset.project)}catch(x){}
      });
      b.addEventListener('dragend',function(){
        drag=null;b.classList.remove('moving');bar.classList.remove('dragging');
        set(K.order,JSON.stringify(names(shown).concat(names(hid))));
        set(K.hidden,JSON.stringify(names(hid)));
        apply(cur);
      });
    });
  }
  var want='';
  try{want=decodeURIComponent(location.hash.slice(1))}catch(e){}
  if(!want)want=get(K.project);
  var known=false;tabs.forEach(function(b){if(b.dataset.project===want)known=true});
  apply(known?want:'');
  // 開いたままで読み直す。絞り込みと、選んだカードは、保存した値から戻す。ドラッグの途中では読み直さない
  function reload(){if(drag){setTimeout(reload,5000)}else{location.reload()}}
  setTimeout(reload,RELOAD_MS);
})();
"""


def render(projects, now):
    today = now.date()
    cards = [c for p in projects for c in p["cards"]]
    many = len(projects) > 1
    parts = [
        '<!doctype html>\n<html lang="ja"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>タスクボード</title><style>%s</style></head><body><main>" % CSS,
        "<h1>タスクボード</h1>",
        '<p class="sub">%s 時点 ・ <span id="n-projects">%d</span> プロジェクト ・ <span id="n-cards">%d</span> 件。'
        '左の一覧から選ぶと、右に詳細が出ます(上下の矢印キーでも移れます)。開いたままで、%d 秒ごとに読み直します。%s</p>' % (
            now.strftime("%Y-%m-%d %H:%M"), len(projects), len(cards), RELOAD_SECONDS,
            "タブは、ドラッグで並べ替えられます。「非表示」の枠に入れたプロジェクトは、「すべて」に出ません。" if many else ""),
    ]
    if many:
        # 並び順と非表示は、ブラウザが覚える。ここでは、一覧の順にすべてを表示の側に並べる
        tab = '<span class="tab" role="button" tabindex="0"%s data-project="%s">%s</span>'
        parts.append('<div class="filters"><div class="row-tabs">%s<span class="tabs" id="tabs-shown">%s</span></div>'
                     '<div class="row-tabs"><span class="tabs hidden" id="tabs-hidden"><span class="name">非表示</span></span></div></div>' % (
                         tab % ("", "", "すべて"),
                         "".join(tab % (' draggable="true"', esc(p["name"]), esc(p["name"])) for p in projects)))
    if not projects:
        parts.append('<p class="empty">タスクボード.md のあるプロジェクトが、まだありません。</p>')
    groups = []
    for key, title, desc in COLUMNS:
        # 「対応中」の会議のカードは、「会議の準備」の一覧にも残す(会議の一覧から、今日の会議が抜けないように)
        mirror = lambda c: key == "meet" and c.get("doing") and c["column"] == "meet"
        col = sorted((c for c in cards if board_column(c, today) == key or mirror(c)), key=sort_key)
        if not col:
            continue
        groups.append('<section class="group" style="--c:var(--%s)"><h2 title="%s">%s <span>%d 件</span></h2>%s</section>' % (
            key, esc(desc), title, len(col), "".join(render_row(c, today, mirror(c)) for c in col)))
    parts.append('<div class="app"><div class="list">%s</div>'
                 '<div class="detail" id="detail"><p class="empty" id="hint">カードが、まだありません。</p></div></div>' % "".join(groups))
    parts.append('<div id="panes">%s</div>' % "".join(render_pane(c, today) for c in cards))
    script = JS.replace("RELOAD_MS", str(RELOAD_SECONDS * 1000))
    parts.append("</main><script>%s</script></body></html>\n" % script)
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


def long_fields(project):
    """1〜2 文で書く行が長いカードを、「54 番の「最後の動き」(150 字)」の形で返す。"""
    out = []
    for c in project["cards"]:
        for name in SHORT_FIELDS:
            n = len(c["fields"].get(name) or "")
            if n > LONG_CHARS:
                out.append("%sの「%s」(%d 字)" % (
                    "%d 番" % c["no"] if c["no"] is not None else c["title"], name, n))
    return out


def hook_edit():
    data = read_hook_input()
    if not is_stale():
        return
    projects = build()
    msg = "タスクボードを作り直しました(%d プロジェクト、%d 件)。" % (
        len(projects), sum(len(p["cards"]) for p in projects))
    cwd = os.path.realpath(data.get("cwd") or os.getcwd())
    for p in projects:
        root = os.path.realpath(p["root"])
        if cwd == root or cwd.startswith(root + os.sep):
            found = long_fields(p)
            if found:
                msg += ("長い行があります: %s。カードは利用者が読むメモです。1〜2 文に直し(「最後の動き」は直近の 1 件だけ)、"
                        "経緯は記録のファイルに書いて「場所」で指してください。") % "、".join(found)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}},
                     ensure_ascii=False))


def section_label(card):
    """セッションの最初の一覧に出す、節の名前。「対応中」のカードは、戻る先の節も出す。"""
    name = SECTION_NAMES[card["column"]]
    return "対応中。戻る先: %s" % name if card.get("doing") else name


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
                lines.append("- %s [%s] %s(%s)" % (no, section_label(c), c["title"], "、".join(info)))
                continue
            if c["due"] is None:
                due = "期限なし"
            elif is_late(c, today):
                due = "期限 %s、%d 日超過" % (c["due"].isoformat(), (today - c["due"]).days)
            else:
                due = "期限 %s" % c["due"].isoformat()
            if c["items"]:
                due += "、" + progress_label(c)
            if issue_keys(c):
                due += "、課題 " + "、".join(issue_keys(c))
            lines.append("- %s [%s] %s(%s)" % (no, section_label(c), c["title"], due))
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
