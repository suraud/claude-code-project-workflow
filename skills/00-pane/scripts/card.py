#!/usr/bin/env python3
"""タスクボードのカードの「最後の動き」を書く。カードを別の列へ移す。カードに項目を足す。

使い方:
  card.py move <番号> '<動きを 1〜2 文で>' [--note '<経緯に残す細部>'] [--no-check]
      - 「最後の動き」を、いまの時刻(スクリプトが入れる)と、渡した文に書き換える。文は 1〜2 文にし、細部は --note に書く
        (長い文の知らせは、00-board の hook が出す。ここでは、同じことを 2 回出さない)
      - 前の「最後の動き」を、docs/00_前提/タスクボード_経緯.md の、そのカードの節の先頭に移す
        (--note があれば、その細部も 1 行で足す。コメントの ID、原文、決めた理由など)
      - 文と項目に出てくる課題キーで、「課題」の行にないものを足す(「課題」の行がないカードは、触らない)
      - Backlog の API を使えるとき(環境変数 BACKLOG_BASE_URL、BACKLOG_API_KEY)は、続けて board-check.py --force を
        実行し、Backlog と見比べる(出力は全部読む。省くのは --no-check)
  card.py to <番号> <やる|待ち|手が空いたら>
      - カードを、別の列(「自分がやる・決める」「相手の回答待ち」「手が空いたら」)の先頭へ移す。カードの中身は変えない
      - 「対応中」の節のカード(担当のペインが開いている)は、節を動かさず、「戻る先」の行を書き換える

「対応中」の節: 担当のペインが開いているカードを置く節。pane.py open が移し、close が戻す(このファイルの enter、leave、sync)。
手では移さない。もとの節の名前は、カードの「戻る先」の行に持つ。戻すときは、戻る先が「やる」か「回答待ち」なら、
その時点の項目で決める(済んでいない先頭の項目が「待ち:」なら「回答待ち」、そうでなければ「やる」)。ほかは、戻る先の節。
  card.py add <番号> '<項目の文>'
      - カードの項目の終わりに、済んでいない項目を 1 つ足す(番号は、いまの項目のいちばん大きい番号の次。
        いまの項目に番号がなければ、番号を付けない)。いまある項目は、変えない
      - 項目を足すために、タスクボードの全体を、その場で書いたスクリプトで読んで書き戻さない(ロックを取らないため)
  card.py keys
      - 全部のカードで、項目・次にやること・最後の動きに出てくる課題キーを「課題」の行に足す

手で書かない理由: 時刻を手で書くと、見込みの時刻(先の時刻)が入ることがある。hook は、この時刻と、課題を確かめた
時刻を比べるので、判定が狂う。時刻、経緯への移し、課題キーは、決まった作業なので、スクリプトがやる。
手で「最後の動き」を書き換えようとすると、pane_hook.py が道具の手前で止める。

同時に実行したとき: タスクボードと経緯は、全体を読んで全体を書き戻す。2 つのセッション(カードごとのペインなど)が
同時に書くと、あとに書いた側が、先に書いた側の書き換えを消す。読んでから書き終えるまでを、board-check.py と同じロック
(.claude/board-check.json)の中でやる。ロックは、board-check.py を続けて実行する前に外す(board-check.py が自分で取るため)。
試しのときは、環境変数 CARD_LOCK で替えられる。

カードの担当のペイン(環境変数 BOARD_CARD=番号。pane.py が付けて起動する)では、そのカードだけを書ける。
ほかのカードの move・to・add と、全部のカードを書く keys は断る。続けて実行する board-check.py も、そのカードの課題だけを確かめる。

連絡係(環境変数 BOARD_ROLE=liaison。pane.py liaison open が付けて起動する)では、担当のペインが開いていないカードだけを書ける
(開いているカードは、そのペインが直す)。使えるのは move・to・add。続けての board-check.py は実行しない
(一度出したコメントは次から出ないので、連絡係が読むと、メインが見落とす)。
"""
import argparse
import contextlib
import fcntl
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

BOARD, HISTORY = common.BOARD, common.HISTORY
LOCK = Path(os.environ.get("CARD_LOCK") or common.CHECK_STATE)  # board-check.py の状態と同じファイル
KEY_RE = re.compile(r"\b[A-Z][A-Z0-9_]*_[A-Z0-9_]*-\d+\b")
REF_BEFORE = re.compile(r"(前例|参考|事例|型|見本|雛形|例)\s*[:：]?\s*$")


@contextlib.contextmanager
def locked(path=None):
    """ほかのセッションの card.py・board-check.py が書き終えるまで待ち、抜けるまでほかを待たせる。中身は読み書きしない。"""
    path = Path(path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield  # ファイルを閉じると、ロックも外れる


def card_span(lines, no):
    """カード no の、見出しの行の番号と、次のカード(か節)の行の番号。"""
    start = next((i for i, l in enumerate(lines) if re.match(r"- #%s " % re.escape(no), l)), None)
    if start is None:
        return None, None
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"- #\d+ ", lines[i]) or lines[i].startswith("## ")), len(lines))
    return start, end


def used_keys(card_lines):
    """次にやること・最後の動き・済んでいない項目に出てくる課題キー(前例などの参照は除く)。"""
    used = []
    for l in card_lines:
        if not (l.startswith("  - 次にやること:") or l.startswith("  - 最後の動き:") or re.match(r"\s+- \[ \]", l)):
            continue
        for m in KEY_RE.finditer(l):
            if not REF_BEFORE.search(l[:m.start()]) and m.group(0) not in used:
                used.append(m.group(0))
    return used


def other_keys(lines, start, end):
    """ほかのカード(start〜end の外)の「課題」の行にある課題キー。{課題キー: [カードの番号]}。"""
    found, number = {}, None
    for i, l in enumerate(lines):
        m = re.match(r"- #(\d+) ", l)
        if m:
            number = m.group(1)
        elif l.startswith("## "):
            number = None
        elif l.startswith("  - 課題:") and number and not start <= i < end:
            for k in KEY_RE.findall(l):
                if number not in found.setdefault(k, []):
                    found[k].append(number)
    return found


def add_keys(lines, start, end, skipped=None):
    """「課題」の行に、足りない課題キーを足す。足したキーを返す。「課題」の行がないカードは、触らない。

    ほかのカードの「課題」の行にある課題キーは、足さない(skipped に、「課題キー(カード N 番)」の形で入れる)。
    ほかのカードの課題に触れただけの文で、課題を持つカードが増えないようにするため(足すと、このカードのペインにも、
    その課題のコメントが出る)。わざと複数のカードで持つ課題は、手で「課題」の行に書く(手で書いたものは、消さない)。
    """
    idx = next((i for i in range(start, end) if lines[i].startswith("  - 課題:")), None)
    if idx is None:
        return []
    have = KEY_RE.findall(lines[idx])
    theirs = other_keys(lines, start, end)
    miss = [k for k in used_keys(lines[start:end]) if k not in have]
    if skipped is not None:
        skipped += ["%s(カード %s 番)" % (k, "・".join(theirs[k])) for k in miss if k in theirs]
    miss = [k for k in miss if k not in theirs]
    if miss:
        lines[idx] = lines[idx].rstrip() + "、" + "、".join(miss)
    return miss


def skipped_note(skipped):
    """ほかのカードの課題なので、「課題」の行に足さなかったことを知らせる 1 行。"""
    return ("「課題」の行に足していない: %s。ほかのカードが持っている課題のため"
            "(このカードでも、その課題の返事を見るなら、手で「課題」の行に足す)" % "、".join(skipped))


def to_history(no, old, note, history):
    """前の動き(と細部)を、経緯のファイルの、そのカードの節の先頭に足す。節がなければ、末尾に作る。"""
    text = history.read_text(encoding="utf-8") if history.exists() else "# タスクボードの経緯\n"
    lines = text.split("\n")
    add = []
    if note:
        add.append("- %s 細部: %s" % (datetime.now().strftime("%Y-%m-%d %H:%M"), note))
    if old and old not in text:
        add.append("- " + old)
    if not add:
        return
    head = next((i for i, l in enumerate(lines) if l.startswith("### ") and re.search(r"(?<!\d)%s 番" % re.escape(no), l)), None)
    if head is None:
        lines = lines + ["", "### %s 番" % no, ""] + add + [""]
    else:
        at = head + 1
        if at < len(lines) and lines[at].strip() == "":
            at += 1
        lines[at:at] = add
    history.write_text("\n".join(lines), encoding="utf-8")


def move(no, text, note, board, history, now=None):
    lines = board.read_text(encoding="utf-8").split("\n")
    start, end = card_span(lines, no)
    if start is None:
        print("カード %s 番が、タスクボードにない" % no)
        return 1
    idx = next((i for i in range(start, end) if lines[i].startswith("  - 最後の動き:")), None)
    old = lines[idx].split("最後の動き:", 1)[1].strip() if idx is not None else ""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    new = "  - 最後の動き: %s %s" % (stamp, text.strip())
    if idx is None:
        last = max((i for i in range(start, end) if lines[i].strip()), default=start)  # 後ろの空行は、次のカード(か節)との区切りとして残す
        ins = next((i for i in range(start + 1, end) if re.match(r"\s+- \[", lines[i])), last + 1)
        lines.insert(ins, new)
        end += 1
    else:
        lines[idx] = new
    skipped = []
    added = add_keys(lines, start, end, skipped)
    to_history(no, old, note, history)
    board.write_text("\n".join(lines), encoding="utf-8")
    print("カード %s 番の「最後の動き」を書いた: %s %s" % (no, stamp, text.strip()))
    if old:
        print("前の動きは、経緯(%s)の %s 番の節に移した" % (history.name, no))
    if added:
        print("「課題」の行に足した: " + "、".join(added))
    if skipped:
        print(skipped_note(skipped))
    return 0


SECTIONS = {"やる": "やる", "待ち": "回答待ち", "手が空いたら": "手が空いたら"}
DOING, BACK = common.DOING, common.BACK
WAIT_ITEM = re.compile(r"\d+\.\s*(\[[^\]]*\]\s*)?待ち")  # 済んでいない先頭の項目が「待ち:」か(hook の、列と項目の点検と同じ見方)


def head_of(lines, start):
    """行 start のカードがある節の、見出しの行の番号。節の外なら None。"""
    return max((i for i, l in enumerate(lines[:start]) if l.startswith("## ")), default=None)


def find_head(lines, word):
    """見出しに word がある節の、見出しの行の番号。なければ None。"""
    return next((i for i, l in enumerate(lines) if l.startswith("## ") and word in l), None) if word else None


def shift(lines, start, end, word, block=None):
    """カード(行 start〜end)を、見出しに word がある節の先頭へ移す。block を渡すと、その行に差し替えて移す。"""
    old = lines[start:end]
    while old and old[-1] == "":
        old.pop()
    del lines[start:start + len(old)]            # 後ろの空行は、節の区切りとして残す
    if lines[start - 1] == "" and start < len(lines) and lines[start] == "":
        del lines[start]                          # 空行が 2 つ続いたら、1 つにする
    head = find_head(lines, word)
    at = head + 1
    if at < len(lines) and lines[at] == "":
        at += 1
    else:
        lines.insert(at, "")
        at += 1
    block = old if block is None else block
    lines[at:at] = block
    after = at + len(block)
    if after >= len(lines) or lines[after].startswith("## "):
        lines.insert(after, "")                   # 空だった節に入れたときも、次の節(かファイルの終わり)との間に、空行を残す
    return head


def to(no, where, board):
    """カードを、別の列(節)の先頭へ移す。

    列を移すために、タスクボードの全体を、その場で書いたスクリプトで読んで書き戻すと、ロックを取らないので、
    2 つのペインが同時に書いたときに片方の書き換えが消える。カードの中身(行)は変えない。
    移す先は、見出しに SECTIONS の語がある節。同じ節にあれば、何もしない。
    「対応中」の節のカード(担当のペインが開いている)は、節を動かさず、「戻る先」の行を書き換える。
    """
    lines = board.read_text(encoding="utf-8").split("\n")
    start, end = card_span(lines, no)
    if start is None:
        print("カード %s 番が、タスクボードにない" % no)
        return 1
    word = SECTIONS[where]
    head = find_head(lines, word)
    if head is None:
        print("タスクボードに、「%s」の節がない" % word)
        return 1
    now_head = head_of(lines, start)
    name = lines[head][3:].strip()
    if now_head is not None and DOING in lines[now_head]:
        new = "  - %s: %s" % (BACK, name)
        idx = next((i for i in range(start + 1, end) if lines[i].startswith("  - %s:" % BACK)), None)
        if idx is None:
            lines.insert(start + 1, new)
        elif lines[idx] == new:
            print("カード %s 番の戻る先は、もう「%s」(何もしていない)" % (no, name))
            return 0
        else:
            lines[idx] = new
        board.write_text("\n".join(lines), encoding="utf-8")
        print("カード %s 番は「%s」の節にある(担当のペインが開いている)。節は動かさず、戻る先を「%s」にした" % (no, DOING, name))
        return 0
    if now_head == head:
        print("カード %s 番は、もう「%s」にある(何もしていない)" % (no, name))
        return 0
    head = shift(lines, start, end, word)
    board.write_text("\n".join(lines), encoding="utf-8")
    print("カード %s 番を、「%s」の先頭へ移した" % (no, lines[head][3:].strip()))
    return 0


def doing_cards(lines):
    """「対応中」の節にあるカードの番号。"""
    return set(common.back_map("\n".join(lines)))


def enter(lines, no):
    """カードを「対応中」の節の先頭へ移し、もとの節の名前を「戻る先」の行に書く。lines を書き換え、したことの文を返す。

    カードがない、もう「対応中」にある、節の外にあるときは、何もせず None を返す。「対応中」の節がなければ、
    最初の節の前に作る。
    """
    start, end = card_span(lines, no)
    if start is None:
        return None
    now_head = head_of(lines, start)
    if now_head is None or DOING in lines[now_head]:
        return None
    name = lines[now_head][3:].strip()
    block = lines[start:end]
    while block and block[-1] == "":
        block.pop()
    block = [block[0], "  - %s: %s" % (BACK, name)] + [l for l in block[1:] if not l.startswith("  - %s:" % BACK)]
    if find_head(lines, DOING) is None:
        first = next(i for i, l in enumerate(lines) if l.startswith("## "))
        lines[first:first] = ["## " + DOING, "", ""]
        start, end = start + 3, end + 3
    shift(lines, start, end, DOING, block)
    return "カード %s 番を、「%s」から「%s」へ移した(担当のペインが開いている)" % (no, name, DOING)


def leave(lines, no):
    """「対応中」の節のカードを、戻る先の節の先頭へ戻し、「戻る先」の行を消す。lines を書き換え、したことの文を返す。

    戻る先が「やる」か「回答待ち」なら、いまの項目で決める(済んでいない先頭の項目が「待ち:」なら「回答待ち」、
    そうでなければ「やる」。済んでいない項目がなければ、戻る先のまま)。ほかは、戻る先の節。
    戻る先の節が見つからなければ、「やる」の節へ戻す。それもなければ、動かさない。
    「対応中」にないカードは、何もせず None を返す。
    """
    start, end = card_span(lines, no)
    if start is None:
        return None
    now_head = head_of(lines, start)
    if now_head is None or DOING not in lines[now_head]:
        return None
    block = lines[start:end]
    while block and block[-1] == "":
        block.pop()
    name = next((l.split(":", 1)[1].strip() for l in block[1:] if l.startswith("  - %s:" % BACK)), "")
    word = name
    if "やる" in name or "回答待ち" in name or not name:
        first = next((m.group(1) for m in (re.match(r"\s+- \[ \] (.*)", l) for l in block) if m), None)
        word = ("回答待ち" if WAIT_ITEM.match(first) else "やる") if first is not None else ("回答待ち" if "回答待ち" in name else "やる")
    if find_head(lines, word) is None or DOING in lines[find_head(lines, word)]:
        word = "やる"
    head = find_head(lines, word)
    if head is None or DOING in lines[head]:
        return "カード %s 番を、「%s」から戻せなかった(戻る先「%s」の節も、「やる」の節もない)" % (no, DOING, name)
    block = [l for i, l in enumerate(block) if i == 0 or not l.startswith("  - %s:" % BACK)]
    head = shift(lines, start, end, word, block)
    return "カード %s 番を、「%s」から「%s」へ戻した(担当のペインが閉じた)" % (no, DOING, lines[head][3:].strip())


def sync(board, open_nos):
    """担当のペインが開いているカードを「対応中」の節に、開いていないカードを戻る先の節に、合わせる。したことの文の一覧を返す。

    何度実行しても、同じ結果になる。合っていれば、ファイルを書かない。ロックは、呼ぶ側が取る。
    pane.py の open と close、メインの発言のたびの hook(利用者が tmux でペインを直接閉じた分を戻す)が呼ぶ。
    """
    lines = board.read_text(encoding="utf-8").split("\n")
    doing = doing_cards(lines)
    num = lambda x: int(x) if x.isdigit() else 0
    out = [enter(lines, no) for no in sorted(set(open_nos) - doing, key=num)]
    out += [leave(lines, no) for no in sorted(doing - set(open_nos), key=num)]
    out = [x for x in out if x]
    if out:
        board.write_text("\n".join(lines), encoding="utf-8")
    return out


ITEM = re.compile(r"\s+- \[[ x]\] ")
ITEM_NO = re.compile(r"\s+- \[[ x]\] (\d+)\.")


def add_item(no, text, board):
    """カードの項目の終わりに、済んでいない項目を 1 つ足す。いまある項目は、変えない。"""
    text = " ".join(str(text or "").split())
    if not text:
        print("項目の文がない")
        return 1
    lines = board.read_text(encoding="utf-8").split("\n")
    start, end = card_span(lines, no)
    if start is None:
        print("カード %s 番が、タスクボードにない" % no)
        return 1
    items = [i for i in range(start + 1, end) if ITEM.match(lines[i])]
    nums = [int(m.group(1)) for m in (ITEM_NO.match(lines[i]) for i in items) if m]
    last = max((i for i in range(start, end) if lines[i].strip()), default=start)
    at = (items[-1] if items else last) + 1
    head = "%d. " % (max(nums) + 1) if nums else ("" if items else "1. ")
    lines.insert(at, "  - [ ] " + head + text)
    skipped = []
    added = add_keys(lines, start, end + 1, skipped)
    board.write_text("\n".join(lines), encoding="utf-8")
    print("カード %s 番に、項目を足した: %s%s" % (no, head, text))
    if added:
        print("「課題」の行に足した: " + "、".join(added))
    if skipped:
        print(skipped_note(skipped))
    return 0


def keys(board):
    lines = board.read_text(encoding="utf-8").split("\n")
    out, skips = [], []
    for l in list(lines):
        m = re.match(r"- #(\d+) ", l)
        if not m:
            continue
        start, end = card_span(lines, m.group(1))
        skipped = []
        added = add_keys(lines, start, end, skipped)
        if added:
            out.append("%s 番: %s" % (m.group(1), "、".join(added)))
        if skipped:
            skips.append("%s 番: %s" % (m.group(1), "、".join(skipped)))
    if out:
        board.write_text("\n".join(lines), encoding="utf-8")
        print("「課題」の行に足した\n- " + "\n- ".join(out))
    else:
        print("足す課題キーはない")
    if skips:
        print("ほかのカードが持っている課題なので、足していない(そのカードでも返事を見るなら、手で「課題」の行に足す)\n- " + "\n- ".join(skips))
    return 0


def main():
    ap = argparse.ArgumentParser(description="タスクボードのカードの「最後の動き」を書く")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mv = sub.add_parser("move")
    mv.add_argument("no")
    mv.add_argument("text")
    mv.add_argument("--note", default="")
    mv.add_argument("--no-check", action="store_true", help="board-check.py を続けて実行しない")
    tp = sub.add_parser("to", help="カードを、別の列の先頭へ移す")
    tp.add_argument("no")
    tp.add_argument("where", choices=sorted(SECTIONS))
    ad = sub.add_parser("add", help="カードに、済んでいない項目を 1 つ足す")
    ad.add_argument("no")
    ad.add_argument("text")
    sub.add_parser("keys")
    for sp in sub.choices.values():
        sp.add_argument("--board", default=str(BOARD))
        sp.add_argument("--history", default=str(HISTORY))
    a = ap.parse_args()
    only = (os.environ.get("BOARD_CARD") or "").strip().lstrip("#")
    if only and (a.cmd not in ("move", "to", "add") or a.no.lstrip("#") != only):
        print("このペインは、カード %s 番の担当。ほかのカードは書き換えない(気づいたことは、`%s/pane.py tell 連絡係 '<気づいたこと>'` で送る。"
              "連絡係が開いていないと出たら、利用者への報告に、「メインへ:」で始まる 1 行で書く)" % (only, common.CMD))
        return 2
    liaison = common.is_liaison()
    if liaison and a.cmd not in ("move", "to", "add"):
        print("連絡係が使えるのは、move・to・add だけ")
        return 2
    if liaison and a.no.lstrip("#") in common.open_cards():
        print("カード %s 番は、担当のペインが開いている。連絡係は書き換えない(そのペインに `%s/pane.py tell %s '<知らせ>'` で知らせる)"
              % (a.no.lstrip("#"), common.CMD, a.no.lstrip("#")))
        return 2
    if a.cmd == "move":
        with locked():
            rc = move(a.no.lstrip("#"), a.text, a.note, Path(a.board), Path(a.history))
        if rc == 0 and not a.no_check and not liaison and Path(a.board) == BOARD and common.backlog_on():
            # 「最後の動き」のあとに Backlog を確かめ忘れるのを、なくす(担当者・期限日のずれを、その場で拾う)
            print("\n--- board-check.py --force(出力は全部読む)---", flush=True)
            subprocess.run([sys.executable, str(common.SCRIPTS / "board-check.py"), "--force"])
        return rc
    if a.cmd == "to":
        with locked():
            return to(a.no.lstrip("#"), a.where, Path(a.board))
    if a.cmd == "add":
        with locked():
            return add_item(a.no.lstrip("#"), a.text, Path(a.board))
    with locked():
        return keys(Path(a.board))


if __name__ == "__main__":
    sys.exit(main())
