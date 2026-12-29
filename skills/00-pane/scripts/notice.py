#!/usr/bin/env python3
"""メインの掲示板(返事待ち、待っているもの、片づいたこと)。`pane.py board` と、メインの発言の hook が呼ぶ。

メインの報告は、ターミナルで上へ流れる。利用者が、何に答えていないかを、流れない所で見られるようにする。
  - 中身は、メインだけが、命令で書き換える(担当のペインと連絡係は、書かない)。載せる返事待ちは、メインが利用者に聞いて、
    まだ答えをもらっていない問い。
  - 控え(STATE)が正本。読むためのファイル(VIEW)は、書き換えるたびに作り直す(手で直さない)。
  - 書き換えるたびに、メインのペインに印 ASK(枠に出す 1 行。返事待ちがなければ、外す)、メインのウィンドウに印 FILE
    (読むためのファイルの場所)を付け直す。枠に出すのと、キーで重ねて出すのは、tmux の設定の側(印を読むだけ)。
  - 使うのは、設定(.claude/00-pane.json)の "board" が true のプロジェクトだけ。
  - 片づいたことは、今日の分だけを残す(前の日の分は、書き換えるときに消える)。返事待ちの番号は、答えが出るまで変わらず、
    消えた番号は、その日は使い回さない(片づいたことの行の番号と、取り違えないため)。
"""
import json
import os
import re
import unicodedata
from datetime import datetime

import box
import common

STATE = box.DIR / "main-board.json"   # 正本(命令だけが書く)
VIEW = box.DIR / "main-board.md"      # 読むためのファイル(キーで重ねて出すのは、これ)
ASK = "@board_ask"        # メインのペインの印。枠に出す 1 行(「返事待ち 3 件: … ・ … ・ ほか 1 件」)。枠の書式が読む
FILE = "@board_notice"    # メインのウィンドウの印。VIEW の場所。キーの割り当てが読む
TEXT_MAX = 200            # 1 件の長さ(字)
ITEM_MAX = 24             # 枠に出す件名の長さ(字)
NOTE_ITEM_MAX = 40        # hook がメインに渡す件名の長さ(字)
NOTE_ITEMS = 8            # hook がメインに渡す件の数(それより多い分は「ほか N 件」)
WIDTH = 80                # 枠に出す 1 行の幅(桁)。ペインの幅を読めないとき
WIDTH_MIN = 24            # これより狭いときは、件数だけを出す
CHROME = 18               # 枠の行のうち、状態の札・札の端・余白に取っておく桁(tmux の設定の側の、札の形に合わせた値)


def on(cfg=None):
    """このプロジェクトで、掲示板を使うか(設定の "board" が true)。"""
    return (common.config() if cfg is None else cfg).get("board") is True


def _load():
    try:
        d = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d = d if isinstance(d, dict) else {}
    for k in ("asks", "waits", "done"):
        d[k] = [r for r in d.get(k) or [] if isinstance(r, dict) and r.get("text")] if isinstance(d.get(k), list) else []
    return d


def _day(iso):
    return str(iso or "")[:10]


def _roll(d, now):
    """日が変わっていたら、前の日の「片づいたこと」を消す。返事待ちも待っているものもなければ、番号を 1 から振り直す。"""
    today = now.strftime("%Y-%m-%d")
    d["done"] = [r for r in d["done"] if _day(r.get("at")) == today]
    if d.get("day") != today:
        d["day"] = today
        if not d["asks"]:
            d["next"] = 1
        if not d["waits"]:
            d["wnext"] = 1
    return d


def _next(d, key, rows):
    n = max([int(d.get(key) or 1)] + [int(r.get("no") or 0) + 1 for r in rows])
    d[key] = n + 1
    return n


def _text(text):
    t = box.clean(text)
    return t if len(t) <= TEXT_MAX else t[:TEXT_MAX] + "…"


def _when(iso, short=False):
    try:
        t = datetime.fromisoformat(str(iso))
    except ValueError:
        return ""
    return t.strftime("%H:%M") if short else "%d/%d %s" % (t.month, t.day, t.strftime("%H:%M"))


def render(d, now=None):
    """読むためのファイルの中身。"""
    now = now or datetime.now()
    out = ["メインの掲示板(%s)  更新 %s" % (common.ROOT.name, _when(now.isoformat())), "",
           "■ 返事待ち(%d 件)" % len(d["asks"])]
    out += ["  %s. %s(%s に聞いた)" % (r.get("no"), r["text"], _when(r.get("at"))) for r in d["asks"]] or ["  (ない)"]
    out += ["", "■ 待っているもの"]
    out += ["  - %s(%s から)" % (r["text"], _when(r.get("at"))) for r in d["waits"]] or ["  (ない)"]
    out += ["", "■ 片づいたこと(今日)"]
    out += ["  - %s %s" % (_when(r.get("at"), short=True), r["text"]) for r in reversed(d["done"])] or ["  (ない)"]
    return "\n".join(out) + "\n"


def cells(s):
    """文字の幅(桁)。全角と、幅のあいまいな文字は、2 桁に数える(長めに見積もって、枠からはみ出さないように)。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WFA" else 1 for c in s)


def _cut(s, n):
    return s if len(s) <= n else s[:n] + "…"


def line(d, width=WIDTH):
    """枠に出す 1 行。返事待ちがなければ、空。幅に入るだけ件名を並べ、入りきらない分は「ほか N 件」。
    # は、tmux が書式の印に読むので、全角に替える。
    文の形(先頭が「返事待ち N 件」。件名があるときは、そのあとに「: 」と件名)は、tmux の設定の側が、札を分けるのに
    読んでいる。変えるときは、先に、tmux の設定を持つ側と合わせる。"""
    asks = d["asks"]
    if not asks:
        return ""
    head = "返事待ち %d 件" % len(asks)
    names = [_cut(r["text"], ITEM_MAX).replace("#", "＃") for r in asks]
    shown = []
    for i, name in enumerate(names):
        rest = len(names) - i - 1
        tail = " ・ ほか %d 件" % rest if rest else ""
        if cells(head + ": " + " ・ ".join(shown + [name]) + tail) > width:
            break
        shown.append(name)
    if not shown or width < WIDTH_MIN:
        return head
    rest = len(names) - len(shown)
    return head + ": " + " ・ ".join(shown) + (" ・ ほか %d 件" % rest if rest else "")


def _pane():
    """メインのペイン。命令も hook も、メインのセッションが実行するので、まず、いまのペイン。"""
    pane = os.environ.get("TMUX_PANE") or box.main_pane()
    return pane if re.fullmatch(r"%\d+", str(pane or "")) else None


def _width(pane):
    rc, out = box.tmux("display-message", "-p", "-t", pane, "#{pane_width}\t#{pane_title}")
    r = out.split("\t", 1) if rc == 0 else []
    if len(r) != 2 or not r[0].isdigit():
        return WIDTH
    return max(int(r[0]) - cells(r[1]) - CHROME, 0)


def mark(d=None):
    """メインのペインとウィンドウの印を、控えに合わせる。使わない設定のプロジェクトでは、外す。(枠に出す 1 行)。"""
    pane = _pane()
    if not pane:
        return ""
    if not on():
        box.tmux("set-option", "-p", "-u", "-t", pane, ASK)
        box.tmux("set-option", "-w", "-u", "-t", pane, FILE)
        return ""
    d = _load() if d is None else d
    text = line(d, _width(pane))
    if text:
        box.tmux("set-option", "-p", "-t", pane, ASK, text)
    else:
        box.tmux("set-option", "-p", "-u", "-t", pane, ASK)
    if VIEW.exists():
        box.tmux("set-option", "-w", "-t", pane, FILE, str(VIEW))
    else:
        box.tmux("set-option", "-w", "-u", "-t", pane, FILE)
    return text


def _write(d, now):
    box.DIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    VIEW.write_text(render(d, now), encoding="utf-8")
    mark(d)


def change(what, arg="", said="", now=None):
    """掲示板を書き換える。(できたか, 利用者ではなく、メインに見せる 1 行)。

    what: ask(返事待ちに足す)、answered(答えが出た返事待ちを消し、片づいたことに 1 行残す)、
    wait(待っているものに足す)、unwait(待っているものから消す)、done(片づいたことに 1 行足す)。
    """
    now = now or datetime.now()
    at = now.isoformat(timespec="minutes")
    with box.locked("board-lock"):
        d = _roll(_load(), now)
        if what in ("ask", "wait", "done"):
            text = _text(arg)
            if not text:
                return False, "文がない(何も書いていない)"
            if what == "done":
                d["done"].append({"text": text, "at": at})
                msg = "片づいたことに足した: " + text
            else:
                rows, key = (d["asks"], "next") if what == "ask" else (d["waits"], "wnext")
                if any(r["text"] == text for r in rows):
                    return False, "同じ文が、もうある(足していない): " + text
                no = _next(d, key, rows)
                rows.append({"no": no, "text": text, "at": at})
                msg = ("返事待ちの %d 番に足した: " if what == "ask" else "待っているものの %d 番に足した: ") % no + text
        elif what in ("answered", "unwait"):
            rows = d["asks"] if what == "answered" else d["waits"]
            no = str(arg).strip().lstrip("#wW")
            hit = next((r for r in rows if str(r.get("no")) == no), None)
            if not hit:
                return False, "%s番は、%sにない(何も消していない)" % (no + " " if no else "その", "返事待ち" if what == "answered" else "待っているもの")
            rows.remove(hit)
            if what == "answered":
                d["done"].append({"text": "「%s. %s」→ %s" % (hit["no"], hit["text"], _text(said) or "答えをもらった"), "at": at})
                msg = "返事待ちの %s 番を消し、片づいたことに 1 行残した: %s" % (hit["no"], hit["text"])
            else:
                msg = "待っているものの %s 番を消した: %s" % (hit["no"], hit["text"])
        else:
            return False, "分からない命令: " + str(what)
        _write(d, now)
    return True, msg


def summary(d=None):
    """メインに見せる、いまの掲示板(番号つき)。"""
    d = _load() if d is None else d
    out = ["返事待ち(%d 件。枠の行に出る)" % len(d["asks"])]
    out += ["  %s. %s(%s に聞いた)" % (r.get("no"), r["text"], _when(r.get("at"))) for r in d["asks"]]
    out += ["待っているもの(%d 件)" % len(d["waits"])]
    out += ["  %s. %s(%s から)" % (r.get("no"), r["text"], _when(r.get("at"))) for r in d["waits"]]
    out += ["片づいたこと(今日。%d 件)" % len(d["done"])]
    out += ["  - %s %s" % (_when(r.get("at"), short=True), r["text"]) for r in reversed(d["done"])]
    return "\n".join(out)


def hook_note():
    """メインの発言のたびに渡す 1 行(使わない設定のプロジェクトでは、空)。印も、控えに合わせ直す
    (メインのペインが替わったあと、tmux を立ち上げ直したあとも、枠に出るように)。"""
    if not on():
        return ""
    d = _load()
    try:
        mark(d)
    except Exception:
        pass
    cmd = common.CMD + "/pane.py board"
    how = ("この回に、利用者に聞いて止まるなら、止まる前に `%s ask '<問いの件名>'` で足す(1 問 1 件。同じ問いを 2 度足さない)。"
           "待っているもの・片づいたことの足し方と、全体は、`%s` で見られる。\n" % (cmd, cmd))
    asks = d["asks"]
    if not asks:
        return "【00-pane: 掲示板の返事待ち】ない。" + how
    shown = ["%s) %s" % (r.get("no"), _cut(r["text"], NOTE_ITEM_MAX)) for r in asks[:NOTE_ITEMS]]
    more = " ほか %d 件" % (len(asks) - NOTE_ITEMS) if len(asks) > NOTE_ITEMS else ""
    return ("【00-pane: 掲示板の返事待ち(%d 件。メインのペインの枠の行に出ている)】%s%s。"
            "この発言が、どれかへの答えなら、返事を書く前に `%s answered <番号> '<答えを 1 句で>'` で消す(答えていない件は、残す)。"
            % (len(asks), " ".join(shown), more, cmd) + how)


USAGE = ("使い方: pane.py board(いまの掲示板を出す) / board ask '<問いの件名>' / board answered <番号> ['<答えを 1 句で>'] / "
         "board wait '<待っているもの>' / board unwait <番号> / board done '<片づいたこと>'")


def command(what, args):
    """`pane.py board` の中身。メインだけが使う(呼ぶ側が、担当のペインと連絡係を断る)。"""
    if not on():
        mark()   # 設定を切ったあとに、印が残らないように
        print("このプロジェクトでは、メインの掲示板を使っていない(.claude/00-pane.json の \"board\" を true にすると、使える)")
        return 2
    if not what:
        mark()
        print(summary())
        print("読むためのファイル: %s" % VIEW)
        return 0
    need = {"ask": (1, 1), "wait": (1, 1), "done": (1, 1), "unwait": (1, 1), "answered": (1, 2)}[what]
    if not need[0] <= len(args) <= need[1]:
        print(USAGE)
        return 2
    ok, msg = change(what, args[0], args[1] if len(args) > 1 else "")
    print(msg)
    if ok:
        print(summary())
    return 0 if ok else 1
