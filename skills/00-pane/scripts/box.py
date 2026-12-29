"""メイン・連絡係・担当のペインの間の知らせを、箱(ファイル)にためる部品。pane.py と pane_hook.py が使う。

知らせは、利用者が運ばない。送る側は `pane.py tell <宛先> '<文>'` を実行し、ここが、宛先ごとの箱に 1 行足す。
  - 箱が正本。入力欄には、本文を送らない。受け取る側が作業中でも、順に処理される。連絡係を開き直しても、未読から続く
  - 連絡係には、決まった 1 行(WAKE)を入力欄に入れて起こす。連絡係は `pane.py inbox` で読む。
    止まるときに未読が残っていれば、hook が続けさせる
  - 担当のペインとメインには、hook が渡す(発言のとき。担当のペインは、道具のあとも)。入力欄には触らない
  - 担当のペインが動く必要がある知らせ(種類 act)だけは、止まっているペインを、決まった 1 行で起こす(poke)。
    本文は、その回の発言の hook が渡す
  - メインは、連絡係が残した「判断が要る件」(種類 ask)が届いたときだけ、同じ 1 行で起こす(wake_main)。
    ほかの知らせでは、起こさない
  - 届いたときに起こせなければ(担当のペインの act、メインの ask)、裏の見張り(nudge)が、起こせるようになるまで確かめる
  - 担当のペインに、届いていない act があるあいだ、そのペインに、未読の数の印(@board_unread)を付ける(mark_card)。
    hook が未読を渡したら、外す。枠に出すのは、枠の書式(pane-border-format)の側で、#{@board_unread} を読んで出す。
    枠の題名(pane_title)は、Claude Code が書き換えるので、使わない

入力欄に文字を入れる前に確かめること(poke): ペインが止まっている、利用者がそのペインを見ていない、入力欄がある。
入力欄が空かどうかは、画面からは見分けにくい(薄い字の案内が出る)ので、決まった 1 行を打ってから読み直し、
入力欄がその 1 行だけなら Enter を送る。違えば(書きかけがあった)、打った分だけを消して、起こさない
(知らせは箱に残り、次の発言のときに hook が渡す)。Enter の直前に、利用者が見ていないことを、もう一度確かめる。
打つ前に、ペインに時刻の印(@poke_at)を付ける。印が新しいペインは、だれかが打ったばかりなので、少し待ってから、
止まっているかを読み直す。印を付けたあとに読み直して、ほかの印に替わっていたら、打たない(同じ印を使う、ほかの道具の
poke と、同時に打つ・続けて 2 回起こすのを防ぐ)。

置き場所: プロジェクトの .claude/pane-box/(git に入れない)
  <宛先>.jsonl  宛先ごとの箱(宛先は、liaison、main、カードの番号)
  log.jsonl     全部の知らせ(メインが見回りで読む)
  state.json    次の番号、宛先ごとの読んだ行の数、連絡係を起こした時刻
"""
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import common

DIR = common.STATE_DIR / "pane-box"
LIAISON, MAIN = common.LIAISON, "main"
HEAD = common.NOTE_HEAD
WAKE = HEAD + "知らせが届いた(利用者の入力ではない)"
TEXT_MAX = 1000   # 知らせ 1 件の長さ(字)
REWAKE = 120      # 連絡係を起こしてから、この秒数が過ぎても未読が残っていたら、もう一度起こす
STALE = 300       # 連絡係の未読が、この秒数より古ければ、メインに知らせる
BLOCK_MAX = 3     # 連絡係が止まるときに、続けて差し戻す回数の上限(読まないまま回り続けないように)
POKED = "@poke_at"       # 入力欄に打とうとした時刻の印(ペインのオプション。値は秒)。ほかの道具の poke も、同じ名前を使う
POKE_GAP = 5             # 印が、この秒数より新しいペインは、過ぎるまで待ってから、状態を読み直す(起こされた回が始まるのを待つ)
CLAIM_WAIT = 0.15        # 印を付けてから、読み直すまでの秒数(同時に付けた、ほかの道具の印が見えるのを待つ)
MAIN_MARK = "@board_main"  # メインのペインの印(値は、プロジェクトのフォルダ)。メインの発言の hook が付ける
UNREAD = "@board_unread"   # 担当のペインに、届いていない知らせ(act)の数を出す印(ペインのオプション)。枠の書式が読む
NUDGE_EVERY = 20         # 見張りが、相手(メイン、担当のペイン)を起こせるかを確かめる間隔(秒)
NUDGE_MAX = 8 * 3600     # 見張りが動く長さの上限(秒)。過ぎたら終わる(件は箱に残り、相手の次の発言で渡る)
NUDGE_POKES = 2          # 見張りが、ひとつの相手を起こす回数の上限(起こしても読まれないときに、起こし続けないように)
DRAFT_WAIT = 300         # 書きかけで起こせなかったあと、入力欄が変わらなければ、この秒数は打ち直さない
ACT, FYI, ASK, DONE, JUDGE = "act", "fyi", "ask", "done", "judge"
# act: ペインが動く必要がある / fyi: 何もしなくてよい / ask: 判断が要る件(メインあて) / done: 連絡係がやったこと(メインあて) / judge: 判断だけのペインの知らせ(メインあて。hook が入れる)
NAMES = {"連絡係": LIAISON, "liaison": LIAISON, "メイン": MAIN, "main": MAIN}
CTRL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def me():
    """このセッションの宛先の名前。連絡係、カードの番号(担当のペイン)、どちらでもなければメイン。"""
    if common.is_liaison():
        return LIAISON
    return (os.environ.get("BOARD_CARD") or "").strip().lstrip("#") or MAIN


def address(arg):
    """命令に書かれた宛先を、箱の名前にする。連絡係、メイン、カードの番号。ほかは None。"""
    arg = (arg or "").strip()
    if arg in NAMES:
        return NAMES[arg]
    no = arg.lstrip("#")
    return no if no.isdigit() else None


def label(who):
    return {LIAISON: "連絡係", MAIN: "メイン"}.get(who, "カード %s 番のペイン" % who)


def clean(text):
    """知らせの文から、制御文字と改行を除き、長さを切る(hook の文に、1 行で入るように)。
    hook の見出し(【00-pane: …】)に見える書き出しは、かっこを替える(知らせの文が、hook の文に化けないように)。"""
    text = " ".join(CTRL.sub(" ", str(text or "")).split()).replace("【00-pane", "[00-pane")
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX] + "…(切った)"


@contextlib.contextmanager
def locked(name="lock"):
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / name, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _state():
    try:
        d = json.loads((DIR / "state.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d):
    (DIR / "state.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def rows(who):
    out = []
    try:
        for l in open(DIR / ("%s.jsonl" % who), encoding="utf-8"):
            try:
                out.append(json.loads(l))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def _unread(who, st):
    return rows(who)[int((st.get("seen") or {}).get(who, 0)):]


def put(to, text, kind=ACT, frm=None):
    """宛先の箱に、知らせを 1 行足す。足した行を返す。"""
    with locked():
        st = _state()
        n = int(st.get("next", 1))
        st["next"] = n + 1
        row = {"id": n, "t": time.time(), "from": frm or me(), "to": to, "kind": kind, "text": clean(text)}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        for name in ("%s.jsonl" % to, "log.jsonl"):
            with open(DIR / name, "a", encoding="utf-8") as f:
                f.write(line)
        _save(st)
    return row


def peek(who):
    """宛先の未読(読んだことにしない)。"""
    with locked():
        return _unread(who, _state())


def take(who):
    """宛先の未読を取り出し、読んだことにする。"""
    with locked():
        st = _state()
        new = _unread(who, st)
        if new or who == LIAISON:
            st.setdefault("seen", {})[who] = len(rows(who))
            if who == LIAISON:
                st["blocks"] = 0
            _save(st)
    return new


def line(r):
    """知らせ 1 件を、1 行の文にする。"""
    return "[%s %sから] %s" % (time.strftime("%H:%M", time.localtime(r.get("t", 0))), label(str(r.get("from"))), r.get("text", ""))


OTHER_NO = re.compile(r"(?:#|(?<![\d.]))(\d{1,4})\s*番(?!目)|#(\d{1,4})\b")   # 知らせの文の、カードの番号(「71 番」「#71」)
SENT_HOURS = 12   # ペインの始まりが分からないときに、さかのぼって見る長さ(時間)


def iso_epoch(iso):
    """やり取りの控えの時刻("2026-01-02T03:04:05")を、秒にする。読めなければ 0。"""
    try:
        return time.mktime(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return 0.0


def board_nos(board=None):
    """タスクボードにあるカードの番号。読めなければ、空。"""
    try:
        return set(re.findall(r"^- #(\d+) ", Path(board or common.BOARD).read_text(encoding="utf-8"), re.M))
    except OSError:
        return set()


def sent_about(card, since=0.0, board=None):
    """担当のペイン(card)が、連絡係に送った知らせのうち、文に、ほかのカードの番号が出ているもの。

    {ほかのカードの番号: [知らせの行, …]}(番号の順)。since(秒)より前の知らせは、数えない(前に開いていたペインの分を
    拾わないため。0 のときは、SENT_HOURS 時間前から)。ほかのカードは、タスクボードにある番号だけ(「2 番目」や、
    項目の番号を、カードと読まないため)。仕組みへの気づきだけを送った知らせは、入らない。
    """
    card, known = str(card), board_nos(board)
    since = since or (time.time() - SENT_HOURS * 3600)
    out = {}
    for r in rows(LIAISON):
        if str(r.get("from")) != card or float(r.get("t", 0) or 0) < since:
            continue
        for a, b in OTHER_NO.findall(str(r.get("text", ""))):
            n = a or b
            if n != card and n in known and r not in out.setdefault(n, []):
                out[n].append(r)
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def liaison_stop():
    """連絡係が止まるとき。未読が残っていれば、続けさせる文を返す。なければ、起こした印を消して None。"""
    with locked():
        st = _state()
        n = len(_unread(LIAISON, st))
        blocks = int(st.get("blocks", 0)) + 1 if n else 0
        if not n or blocks > BLOCK_MAX:
            st.pop("wake", None)  # 次の知らせで、また起こす
            st["blocks"] = 0
            _save(st)
            return None
        st["blocks"] = blocks
        _save(st)
    return ("【00-pane: 箱に、未読の知らせが %d 件ある】止まる前に、`%s/pane.py inbox` で読み、1 件ずつ処理する。" % (n, common.CMD))


def liaison_stale():
    """連絡係の未読のうち、いちばん古いものが届いてからの秒数。STALE より新しい・未読がないときは 0。"""
    new = peek(LIAISON)
    age = time.time() - new[0].get("t", time.time()) if new else 0
    return int(age) if age >= STALE else 0


# ---- tmux ----

def tmux(*args):
    """(終了コード, 出力)。試しのとき(HOOK_GATE_PANES がある)は、tmux を呼ばない。"""
    if os.environ.get("HOOK_GATE_PANES") is not None:
        return 1, ""
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    except Exception:
        return 1, ""
    return r.returncode, r.stdout.rstrip("\n")


def liaison_pane():
    """このプロジェクトの連絡係のペインの番号。開いていなければ None。試しのときは、環境変数 HOOK_GATE_LIAISON で替える。"""
    fake = os.environ.get("HOOK_GATE_LIAISON")
    if fake is not None:
        return fake.strip() or None
    rc, out = tmux("list-panes", "-a", "-F", "#{@board_role}\t#{pane_id}\t#{pane_dead}\t#{@board_root}")
    root = os.path.realpath(str(common.ROOT))
    for l in out.splitlines() if rc == 0 else []:
        r = l.split("\t")
        if len(r) == 4 and r[0] == LIAISON and r[2] != "1" and r[3] and os.path.realpath(r[3]) == root:
            return r[1]
    return None


def liaison_waiting():
    """連絡係が、許可や選択の画面で止まっているか(ペインの印 @claude_state が waiting)。

    印は、30-tmux の skill の hook が付ける。許可に答えると、道具の実行のときに working に戻る。返事のあとの待機の通知では、
    waiting にならない。連絡係が開いていない、印がない、読めないときは False。
    試しのときは、環境変数 HOOK_GATE_LIAISON_STATE で替える。
    """
    pane = liaison_pane()
    if not pane:
        return False
    fake = os.environ.get("HOOK_GATE_LIAISON_STATE")
    if fake is not None:
        return fake.strip() == "waiting"
    rc, out = tmux("display-message", "-p", "-t", pane, "#{@claude_state}")
    return rc == 0 and out.strip() == "waiting"


def card_pane(no):
    """カード no の担当のペインの番号。開いていなければ None。"""
    return next((p[1] for p in common.card_panes() if p[0] == no and not p[3]), None)


def acts(no):
    """カード no の担当のペインあての、動く必要がある知らせ(act)の未読。起こさずに渡す知らせ(fyi)は、数えない。"""
    return [r for r in peek(no) if r.get("kind") == ACT]


def mark_card(no, pane=None):
    """担当のペインの印(UNREAD)を、箱の未読(act)の数に合わせる。未読がなければ、外す。(未読の数)。
    pane を渡さなければ、カードの番号から探す。ペインがなければ、何もしない。"""
    pane = pane or card_pane(no)
    n = len(acts(no))
    if not re.fullmatch(r"%\d+", str(pane or "")):
        return n
    if n:
        tmux("set-option", "-p", "-t", pane, UNREAD, str(n))
    else:
        tmux("set-option", "-p", "-u", "-t", pane, UNREAD)
    return n


def card_waits():
    """届いていない act がある、開いている担当のペイン。{カードの番号: ペイン}。見張り(nudge)が起こす相手。"""
    return {p[0]: p[1] for p in common.card_panes() if not p[3] and acts(p[0])}


def set_turn(state, main=False):
    """このペインが作業中(working)か、止まっている(done)かを、ペインの印 @board_turn に書く。
    pane.py が開いたペイン(担当のペイン、連絡係)と、メイン(main=True。hook が渡す)だけ。
    poke が、止まっているペインを見分けるのに使う。"""
    pane = os.environ.get("TMUX_PANE")
    if pane and (main or os.environ.get("BOARD_CARD") or common.is_liaison()):
        tmux("set-option", "-p", "-t", pane, "@board_turn", state)


RULE = "─" * 10


def _width(s):
    """表示幅(全角は 2 桁、ほかは 1 桁。「─」と「…」も 1 桁)。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _is_top(line, bottom):
    """入力欄の上の線か。全部が線の行か、題名の入った線。

    Claude Code は、入力欄の上の線に、セッションの題名を右寄せで入れる(「─ 題名 ─」)。題名が長いと、先頭の「─」は
    1 本や 0 本(行が空白で始まる)になるので、先頭の本数では決めない。題名の入った線は、行末が「 ─」で、表示幅が、
    入力欄の下の線(bottom。題名は入らない)と同じ行(Claude Code 2.1.358 の、幅 40〜120 の画面で確かめた)。
    """
    if line.strip().startswith(RULE):
        return True
    t = line.rstrip()
    return t.endswith(" ─") and _width(t) == _width(bottom.rstrip())


def parse_input(screen):
    """ペインの画面の文字から、入力欄の文字を読む。入力欄(罫線の行にはさまれた、❯ で始まる行)がなければ None。

    上の線には、題名が入ることがある(_is_top)。選ぶ画面(許可、質問、モデルの選択など)には、入力欄がない。そのときは None
    (選ぶ行の ❯ は、字下げされている。前の発言の ❯ は、上の行が線でない)。
    """
    lines = [l for l in (screen or "").splitlines() if l.strip()]
    idx = [i for i, l in enumerate(lines) if l.startswith("❯")]
    if not idx:
        return None
    i = idx[-1]
    rest = lines[i + 1:]
    end = next((k for k, l in enumerate(rest) if l.strip().startswith(RULE)), None)
    if i == 0 or end is None or not _is_top(lines[i - 1], rest[end]):
        return None
    return "".join(x.replace("\u00a0", " ").strip() for x in [lines[i][1:]] + rest[:end])


def input_text(pane):
    rc, out = tmux("capture-pane", "-p", "-J", "-t", pane)
    return parse_input(out) if rc == 0 else None


NO_INPUT = "入力欄を読めなかった"   # 確かめたのは、読めなかったことだけ(選ぶ画面が出ているかは、見ていない)
WATCHED = "利用者が、そのペインを見ている"
DRAFT = "入力欄に、書きかけがある"
CLASH = "ほかの道具が、同時に起こそうとした"


def _pane_state(pane):
    """ペインの印と、見られているか。[@board_turn, @claude_state, pane_active, window_active, session_attached, @poke_at]。
    読めなければ None。"""
    rc, out = tmux("display-message", "-p", "-t", pane,
                   "#{@board_turn}\t#{@claude_state}\t#{pane_active}\t#{window_active}\t#{session_attached}\t#{%s}" % POKED)
    return (out.split("\t") + [""] * 6)[:6] if rc == 0 else None


def _watched(r):
    return r[2] == "1" and r[3] == "1" and r[4] not in ("", "0")


def _settle(r):
    """ペインの時刻の印が新しければ(だれかが、打ったばかり)、POKE_GAP 秒が過ぎるまで待つ。(待ったか)。"""
    try:
        left = POKE_GAP - (time.time() - float(r[5]))
    except ValueError:
        return False
    if not 0 < left <= POKE_GAP:
        return False
    time.sleep(left)
    return True


def poke(pane, check_focus=True, wait=0.5):
    """止まっているペインの入力欄に、決まった 1 行(WAKE)を入れて、起こす。(起こしたか, 起こさなかった理由)。

    本文は送らない(その回の発言の hook が、箱の未読を渡す)。2 つのセッションが同時に打たないように、ロックの中でやる。
    ほかの道具の poke とは、ペインの時刻の印(POKED)で分ける。
    """
    if not re.fullmatch(r"%\d+", str(pane or "")):
        return False, "ペインが見つからない"  # 宛先が空だと、tmux が、いま見ているペインを選ぶ。そこには打たない
    with locked("poke.lock"):
        r = _pane_state(pane)
        if r is not None and _settle(r):  # だれかが打ったばかり。起こされた回が始まっていれば、下で「作業中」と読める
            r = _pane_state(pane)
        if r is None:
            return False, "ペインの状態を読めなかった"
        turn = r[0] or ("done" if r[1] in ("done", "idle") else "")  # idle(待機中)も、止まっている
        if turn != "done":
            return False, "作業中か、止まっているかが分からない"
        if check_focus and _watched(r):
            return False, WATCHED
        if input_text(pane) is None:
            return False, NO_INPUT
        mine = "%d.%05d" % (time.time(), os.getpid() % 100000)   # 時刻と、このプロセスの番号(読み直して、自分の印かを見分ける)
        tmux("set-option", "-p", "-t", pane, POKED, mine)
        time.sleep(CLAIM_WAIT if wait else 0)
        r = _pane_state(pane)
        if r is None or r[5] not in ("", mine):  # あとから、ほかの道具が印を付けた。打つのは、そちらに任せる
            return False, CLASH
        tmux("send-keys", "-t", pane, "-l", WAKE)
        time.sleep(wait)
        if input_text(pane) != WAKE:
            tmux("send-keys", "-t", pane, "-N", str(len(WAKE)), "BSpace")  # 打った分だけを消す(書きかけは残す)
            return False, DRAFT
        if check_focus:  # 打っているあいだに、利用者がこのペインに来ていたら、送らない(利用者の打ち始めと混ざらないように)
            r = _pane_state(pane)
            if r is None or _watched(r):
                tmux("send-keys", "-t", pane, "-N", str(len(WAKE)), "BSpace")
                return False, WATCHED
        tmux("send-keys", "-t", pane, "Enter")
        return True, ""


def wake_liaison():
    """連絡係を起こす。(起こした・もう起きているか, 起こさなかった理由)。

    起こした印があるあいだは、打たない(連絡係は、止まるときに未読を見て、自分で続ける)。
    印は、連絡係が未読なしで止まったときに消える。
    """
    pane = liaison_pane()
    if not pane:
        return False, "連絡係が開いていない"
    with locked():
        w = _state().get("wake", 0)
    if w and time.time() - w < REWAKE:
        return True, ""
    ok, why = poke(pane, check_focus=False)
    if ok:
        with locked():
            st = _state()
            st["wake"] = time.time()
            _save(st)
        return True, ""
    # 作業中なら、止まるときに hook が未読を見て続けさせるので、起こさなくてよい
    return (True, "") if why.startswith("作業中") else (False, why)


# ---- メインを起こす(連絡係が残した「判断が要る件」が届いたとき) ----

def main_pane():
    """このプロジェクトのメインのペインの番号(印 MAIN_MARK が、このプロジェクトのフォルダのペイン)。なければ None。
    いまの作業フォルダが、このプロジェクトの外のペインは、読まない(メインが終わったあとに、ほかのプロジェクトで使われているペインを、
    起こさないため)。試しのときは、環境変数 HOOK_GATE_MAIN で替える。"""
    fake = os.environ.get("HOOK_GATE_MAIN")
    if fake is not None:
        return fake.strip() or None
    rc, out = tmux("list-panes", "-a", "-F", "#{%s}\t#{pane_id}\t#{pane_dead}\t#{pane_current_path}" % MAIN_MARK)
    root = os.path.realpath(str(common.ROOT))
    for l in out.splitlines() if rc == 0 else []:
        r = l.split("\t")
        if len(r) != 4 or not r[0] or r[2] == "1" or os.path.realpath(r[0]) != root:
            continue
        cwd = os.path.realpath(r[3]) if r[3] else ""
        if cwd == root or cwd.startswith(root + os.sep):
            return r[1]
    return None


def mark_main(on=True):
    """このペイン(環境変数 TMUX_PANE)に、メインの印を付ける・外す。付けるときは、同じプロジェクトの、ほかのペインの印を外す
    (メインは 1 つ。あとから付けたほう)。メインの発言の hook が呼ぶ。"""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return
    if not on:
        tmux("set-option", "-p", "-u", "-t", pane, MAIN_MARK)
        return
    old = main_pane()
    if old == pane:
        return
    if old:
        tmux("set-option", "-p", "-u", "-t", old, MAIN_MARK)
    tmux("set-option", "-p", "-t", pane, MAIN_MARK, str(common.ROOT))


def asks():
    """メインあての「判断が要る件」の未読。"""
    return [r for r in peek(MAIN) if r.get("kind") == ASK]


def wake_main():
    """止まっているメインを、決まった 1 行で起こす。(起こしたか, 起こさなかった理由)。件は、その回の発言の hook が渡す。"""
    pane = main_pane()
    if not pane:
        return False, "メインのペインが見つからない"
    return poke(pane)


def nudge_start():
    """相手(メイン、担当のペイン)を起こせるようになるまで確かめる見張り(pane.py nudge)を、切り離して始める。(始めたか)。
    もう動いていれば、あとから始めたほうが、すぐに終わる。試しのときは、始めない。"""
    if os.environ.get("HOOK_GATE_PANES") is not None:
        return False
    try:
        subprocess.Popen([sys.executable, str(Path(__file__).with_name("pane.py")), "nudge"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, cwd=str(common.ROOT), env=dict(os.environ, BOARD_ROOT=str(common.ROOT)))
        return True
    except Exception:
        return False


def nudge(every=NUDGE_EVERY, limit=NUDGE_MAX, sleep=time.sleep):
    """見張り。届いていない件(メインあての「判断が要る件」、担当のペインあての act)が残っているあいだ、every 秒おきに、
    相手を起こせるかを確かめる。終わった理由を返す。

    終わるのは、未読がなくなった(相手が読んだ。利用者がそのペインで話して渡った場合も)、起こせる相手がいなくなった
    (メインのペインがなくなった、どの相手も NUDGE_POKES 回起こした)、limit 秒が過ぎた、もう別の見張りが動いている、のどれか。
    担当のペインは、開いているものだけが相手(閉じたペインの件は、箱に残る)。起こす条件は、poke のとおり。
    書きかけで起こせなかったあとは、入力欄が変わるか、DRAFT_WAIT 秒たつまで、打ち直さない(書きかけに、何度も打って消さない)。
    起こした回数と、書きかけの控えは、相手ごとに持ち、その相手の未読がなくなったら捨てる(次の件は、数え直す)。
    """
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / "nudge.lock", "a") as f:
        for i in range(5):  # 終わりかけの見張りと重なったときのために、少し待つ
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if i == 4:
                    return "もう、別の見張りが動いている"
                sleep(1)
        start, pokes, draft = time.time(), {}, {}
        while time.time() - start < limit:
            todo = dict(card_waits())
            if asks():
                todo[MAIN] = main_pane()
            if not todo:
                return "未読がなくなった"
            for gone in [w for w in list(pokes) + list(draft) if w not in todo]:
                pokes.pop(gone, None)
                draft.pop(gone, None)
            live = {w: p for w, p in todo.items() if p and pokes.get(w, 0) < NUDGE_POKES}
            if not live:
                if any(todo.values()):
                    return "%d 回起こしたが、読まれなかった" % NUDGE_POKES
                return "メインのペインがなくなった"
            for who, pane in live.items():
                before, d = input_text(pane), draft.get(who)
                if d and before == d[0] and time.time() - d[1] < DRAFT_WAIT:
                    continue
                ok, why = poke(pane)
                pokes[who] = pokes.get(who, 0) + (1 if ok else 0)
                if why == DRAFT:
                    draft[who] = (before, time.time())
                else:
                    draft.pop(who, None)
            sleep(every)
        return "上限の時間が過ぎた"


TAB = "連絡係"


def mark_tab():
    """連絡係のタブの名前に、メインあての「判断が要る件」の未読の数を出す(なければ、名前だけ)。
    連絡係のペインが、タブにひとつだけのときに限る(メインのウィンドウの区画にいるときなど、ほかのペインと同じタブなら、
    名前を変えない)。(名前を変えたか)。"""
    pane = liaison_pane()
    if not pane:
        return False
    rc, out = tmux("display-message", "-p", "-t", pane, "#{window_panes}")
    if rc != 0 or out.strip() != "1":
        return False
    n = sum(1 for r in peek(MAIN) if r.get("kind") == ASK)
    tmux("rename-window", "-t", pane, TAB + (" ⚑%d" % n if n else ""))
    return True
