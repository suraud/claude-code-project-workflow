#!/usr/bin/env python3
"""タスクボードのカードの「最後の動き」を書く。カードを別の列へ移す。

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
ほかのカードの move・to と、全部のカードを書く keys は断る。続けて実行する board-check.py も、そのカードの課題だけを確かめる。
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


def add_keys(lines, start, end):
    """「課題」の行に、足りない課題キーを足す。足したキーを返す。「課題」の行がないカードは、触らない。"""
    idx = next((i for i in range(start, end) if lines[i].startswith("  - 課題:")), None)
    if idx is None:
        return []
    have = KEY_RE.findall(lines[idx])
    miss = [k for k in used_keys(lines[start:end]) if k not in have]
    if miss:
        lines[idx] = lines[idx].rstrip() + "、" + "、".join(miss)
    return miss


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
        ins = next((i for i in range(start + 1, end) if re.match(r"\s+- \[", lines[i])), end)
        lines.insert(ins, new)
        end += 1
    else:
        lines[idx] = new
    added = add_keys(lines, start, end)
    to_history(no, old, note, history)
    board.write_text("\n".join(lines), encoding="utf-8")
    print("カード %s 番の「最後の動き」を書いた: %s %s" % (no, stamp, text.strip()))
    if old:
        print("前の動きは、経緯(%s)の %s 番の節に移した" % (history.name, no))
    if added:
        print("「課題」の行に足した: " + "、".join(added))
    return 0


SECTIONS = {"やる": "やる", "待ち": "回答待ち", "手が空いたら": "手が空いたら"}


def to(no, where, board):
    """カードを、別の列(節)の先頭へ移す。

    列を移すために、タスクボードの全体を、その場で書いたスクリプトで読んで書き戻すと、ロックを取らないので、
    2 つのペインが同時に書いたときに片方の書き換えが消える。カードの中身(行)は変えない。
    移す先は、見出しに SECTIONS の語がある節。同じ節にあれば、何もしない。
    """
    lines = board.read_text(encoding="utf-8").split("\n")
    start, end = card_span(lines, no)
    if start is None:
        print("カード %s 番が、タスクボードにない" % no)
        return 1
    word = SECTIONS[where]
    head = next((i for i, l in enumerate(lines) if l.startswith("## ") and word in l), None)
    if head is None:
        print("タスクボードに、「%s」の節がない" % word)
        return 1
    now_head = max(i for i, l in enumerate(lines[:start]) if l.startswith("## "))
    if now_head == head:
        print("カード %s 番は、もう「%s」にある(何もしていない)" % (no, lines[head][3:].strip()))
        return 0
    block = lines[start:end]
    while block and block[-1] == "":
        block.pop()
    del lines[start:start + len(block)]          # 後ろの空行は、節の区切りとして残す
    if lines[start - 1] == "" and start < len(lines) and lines[start] == "":
        del lines[start]                          # 空行が 2 つ続いたら、1 つにする
    head = next(i for i, l in enumerate(lines) if l.startswith("## ") and word in l)
    at = head + 1
    if at < len(lines) and lines[at] == "":
        at += 1
    else:
        lines.insert(at, "")
        at += 1
    lines[at:at] = block
    board.write_text("\n".join(lines), encoding="utf-8")
    print("カード %s 番を、「%s」の先頭へ移した" % (no, lines[head][3:].strip()))
    return 0


def keys(board):
    lines = board.read_text(encoding="utf-8").split("\n")
    out = []
    for l in list(lines):
        m = re.match(r"- #(\d+) ", l)
        if not m:
            continue
        start, end = card_span(lines, m.group(1))
        added = add_keys(lines, start, end)
        if added:
            out.append("%s 番: %s" % (m.group(1), "、".join(added)))
    if out:
        board.write_text("\n".join(lines), encoding="utf-8")
        print("「課題」の行に足した\n- " + "\n- ".join(out))
    else:
        print("足す課題キーはない")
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
    sub.add_parser("keys")
    for sp in sub.choices.values():
        sp.add_argument("--board", default=str(BOARD))
        sp.add_argument("--history", default=str(HISTORY))
    a = ap.parse_args()
    only = (os.environ.get("BOARD_CARD") or "").strip().lstrip("#")
    if only and (a.cmd not in ("move", "to") or a.no.lstrip("#") != only):
        print("このペインは、カード %s 番の担当。ほかのカードは書き換えない(気づいたことは、利用者への報告に書く。直すのはメインのセッション)" % only)
        return 2
    if a.cmd == "move":
        with locked():
            rc = move(a.no.lstrip("#"), a.text, a.note, Path(a.board), Path(a.history))
        if rc == 0 and not a.no_check and Path(a.board) == BOARD and common.backlog_on():
            # 「最後の動き」のあとに Backlog を確かめ忘れるのを、なくす(担当者・期限日のずれを、その場で拾う)
            print("\n--- board-check.py --force(出力は全部読む)---", flush=True)
            subprocess.run([sys.executable, str(common.SCRIPTS / "board-check.py"), "--force"])
        return rc
    if a.cmd == "to":
        with locked():
            return to(a.no.lstrip("#"), a.where, Path(a.board))
    with locked():
        return keys(Path(a.board))


if __name__ == "__main__":
    sys.exit(main())
