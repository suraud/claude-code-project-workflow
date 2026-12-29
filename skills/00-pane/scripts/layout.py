#!/usr/bin/env python3
"""メインのウィンドウの、決まった並び(5 つの区画)。pane.py と pane_hook.py が使う。

  ┌───────────────────────────┬──────┐
  │ メイン(幅の 5 分の 4)        │ 連絡係 │  上の段: 高さの 3 割
  ├───────────┬───────────┬───┴──────┤
  │ 担当 1     │ 担当 2     │ 担当 3    │  下の段: 高さの 7 割。幅は等分
  └───────────┴───────────┴──────────┘

- 連絡係の幅は、幅の 5 分の 1(下の段を 5 つに分けたときの、右端の区画と同じ幅。下の段が 5 つのときに、
  縦の線がそろう。3 つ・4 つのときは、そろわない)

- 区画は、いつも 5 つ。連絡係や担当のペインがない区画には、ダミーのペイン(dummy.py)を置く。
  ペインを開くときは、ダミーの区画の中身を入れ替える(tmux の respawn-pane)。閉じるときは、ダミーに戻す。
  区画そのものは作り直さないので、開いても閉じても、ほかのペインの場所と大きさは変わらない
- 下の段は、ふだんは 3 つ。3 つとも担当のペインが入っているときに、もう 1 つ開くと、右端に区画を足して、
  4 等分にする。5 つ目も同じで、5 等分にする(ROW_MAX まで)。そのうちの 1 つを閉じると、区画を 1 つ減らして、
  等分に直す(3 つまで戻る)。それより多いときは、pane.py が、新しいタブに開く
- 区画の印は、ペインのオプション @board_slot(liaison か row)、@board_root(プロジェクトのフォルダ)、
  @board_dummy(ダミーのときだけ 1)。メインのペインは、このスクリプトを実行したペイン(環境変数 TMUX_PANE)
- 利用者が tmux で区画を直接閉じたときは、次に pane.py を使うときか、メインの次の発言のときに(hook が)、ダミーを足す
- 大きさは、桁数と行数で指定する(割合で指定すると、ウィンドウがズーム中のときに、ずれるため)。
  ズーム中は、ズームを解かずに区画を作る。大きさの直し(resize-pane)は、ズームを解くので、ズーム中は、
  「ズームを解く、大きさを直す、ズームを戻す」を、1 回の tmux の呼び出しにまとめる(tmux は、命令の並びを
  全部こなしてから画面を描くので、ズームを解いた画面は出ない)
- 区画の位置と大きさは、ウィンドウの並びの記録(window_layout)から読む。tmux は、ズーム中のペインの
  pane_left を 0、pane_width をウィンドウの幅で返すので、そちらを読むと、ズーム中に並び順と幅を取り違える
- 大きさを直すのは、区画の数が変わったときと、pane.py layout のときだけ。どの数で直したかを、ウィンドウの
  オプション @board_fixed に控える(利用者が手で変えた大きさを、発言のたびに戻さないため)
- 並びを作る・確かめるたびに、メインのペインに地の色を付ける(paint_main。設定の main_style で替える・切る)
- 設定に card_style、dummy_style があれば、下の段の担当のペインと、空きの区画(ダミー)に、地の色を付ける
  (repaint。並びを作る・確かめるたびに、設定と違う区画だけを直す。設定になければ、色を付けない)
- メインのウィンドウに、この並びにないペインがあるときと、ウィンドウが小さいときは、並びを作らない
  (pane.py は、いままでの開き方で開く)。設定(.claude/00-pane.json)の layout を false にすると、並びを使わない
"""
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

ROW = 3            # 下の段の区画の数(ふだん)。空きには、ダミーを置く
ROW_MAX = 5        # 下の段の区画の数の上限。担当のペインがこれより多いときは、新しいタブに開く
BOTTOM = 70        # 下の段の高さ(ウィンドウの高さに対する割合)
MIN_CELL = 20      # 区画の幅がこれより狭くなるウィンドウでは、並びを作らない
MIN_LINES = 5      # 段の高さがこれより低くなるウィンドウでは、並びを作らない
SLOT_L, SLOT_R = "liaison", "row"
TITLE = {SLOT_L: "連絡係(開いていない)", SLOT_R: "Zzz"}   # ダミーの区画の名前(枠に出る題名)
KIND = {SLOT_L: "liaison", SLOT_R: "card"}   # dummy.py に渡す種類
KEEP = ("@board_slot", "@board_root")        # 区画をダミーに戻すときに、残す印
# 連絡係の色(背景、文字、枠の線)。設定の liaison_style で替える。false で、色を付けない
STYLE = {"bg": "#020a02", "fg": "#39ff14", "border": "#39ff14"}
STYLE_OPTS = ("window-style", "window-active-style", "pane-border-style", "pane-active-border-style")
TITLE_OPT = "@pane_title_style"             # 枠の上の題名の色(ペインの印。30-tmux の skill の枠の書式が読む)
HIDE_OPT = "@claude_hide_done"              # 「応答完了」の印を出さない(ペインの印。30-tmux の skill の書式が読む)
# メインのペインの地の色。設定の main_style で替える。false で、色を付けない
MAIN_STYLE = {"bg": "#3d0b4a"}
MAIN_OPTS = ("window-style", "window-active-style")
MAIN_MARK = "@board_main_style"             # メインのペインに、このスクリプトが付けた地の色の控え
# 下の段の担当のペインと、空きの区画(ダミー)の地の色。設定の card_style、dummy_style にあるときだけ付ける
BG_OPTS = ("window-style", "window-active-style")
BG_MARK = "@board_bg"                       # 担当のペインと空きの区画に、このスクリプトが付けた地の色の控え
COLOR = re.compile(r"^(#[0-9a-fA-F]{6}|colou?r\d{1,3}|[a-z]+)$")
FMT = "\t".join("#{%s}" % x for x in (
    "pane_id", "@board_slot", "@board_dummy", "@board_root", "pane_left", "pane_top",
    "pane_width", "pane_height", "pane_dead", "@board_card", "@board_role", "pane_active", BG_MARK, "@claude_state"))
FIELDS = 14
# window_layout の、ペインの 1 つ分(幅x高さ,左,上,ペインの番号)。区画をまとめる枠(後ろが [ か {)には、合わない
CELL = re.compile(r"(\d+)x(\d+),(\d+),(\d+),(\d+)(?=[,\]}]|$)")


def tmux(*args):
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    except Exception as e:
        return 1, "%s: %s" % (type(e).__name__, e)
    # 行の終わりのタブは、残す(空の印が続く行の、欄の数が変わらないように)
    return r.returncode, (r.stdout if r.returncode == 0 else r.stderr).strip("\n")


def me():
    """メインのペイン(このスクリプトを実行したペイン)。tmux の外では None。"""
    return (os.environ.get("TMUX_PANE") or "").strip() or None if os.environ.get("TMUX") else None


def on(cfg=None):
    """決まった並びを使うか。tmux の外と、設定の layout が false のときは、使わない。"""
    cfg = common.config() if cfg is None else cfg
    return cfg.get("layout", True) is not False and bool(me())


def sizes(w, h, n=ROW):
    """ウィンドウの桁数と行数から、区画の大きさを出す(n は、下の段の区画の数)。小さすぎるときは None。

    cell: 下の段の区画の幅(右端を除く)。last: 右端の区画の幅。bottom: 下の段の高さ。
    liaison: 連絡係の幅(下の段を ROW_MAX に分けたときの、右端の区画と同じ幅。幅のおよそ 5 分の 1。
    下の段が ROW_MAX のときに、縦の線がそろう。狭いウィンドウでも、MIN_CELL より狭くしない)。
    区画のあいだの線が 1 桁・1 行を使う。
    """
    cell = (w - (n - 1)) // n
    last = w - (n - 1) * (cell + 1)
    bottom = h * BOTTOM // 100
    if cell < MIN_CELL or bottom < MIN_LINES or h - bottom - 1 < MIN_LINES:
        return None
    liaison = max(MIN_CELL, w - (ROW_MAX - 1) * ((w - (ROW_MAX - 1)) // ROW_MAX + 1))
    return {"cell": cell, "last": last, "bottom": bottom, "liaison": liaison}


def _cwd():
    return str(common.ROOT).replace("#", "##")  # tmux が -c の値を書式として読むため


def dummy_cmd(slot):
    """ダミーのペインで実行する命令(シェルに渡す 1 つの文)。"""
    run = ["env", "BOARD_ROOT=%s" % common.ROOT, sys.executable or "python3", str(common.SCRIPTS / "dummy.py"), KIND[slot]]
    return " ".join(shlex.quote(x) for x in run)


def cells(lay):
    """window_layout から、ペインごとの位置と大きさを読む。{ペインの番号: (左, 上, 幅, 高さ)}。

    ズーム中も、ズームを解いたときの並びが入っている(pane_left などは、ズーム中のペインだけ、画面いっぱいの値になる)。
    """
    return {"%" + m.group(5): (int(m.group(3)), int(m.group(4)), int(m.group(1)), int(m.group(2)))
            for m in CELL.finditer(lay or "")}


def scan(main=None):
    """メインのウィンドウを読む。読めなければ None。

    返すもの: main(メインのペイン)、win、w、h、zoomed、fixed(大きさを直したときの、下の段の区画の数)、
    active(フォーカスのあるペイン。ズーム中なら、ズームしているペイン)、liaison(連絡係の区画。なければ None)、
    row(下の段の区画。左から)、other(この並びにないペイン)。区画は、id、dummy、left、width、card、role、
    bg(このスクリプトが付けた地の色の控え)、idle(待機中か)などを持つ。left、top、width、height は、
    ズームを解いたときの値(cells)。
    """
    main = main or me()
    if not main:
        return None
    rc, out = tmux("display-message", "-p", "-t", main,
                   "#{window_id}\t#{window_width}\t#{window_height}\t#{window_zoomed_flag}\t#{@board_fixed}\t#{window_layout}")
    r = out.split("\t")
    if rc != 0 or len(r) != 6 or not r[1].isdigit() or not r[2].isdigit():
        return None
    geo = cells(r[5])
    v = {"main": main, "win": r[0], "w": int(r[1]), "h": int(r[2]), "zoomed": r[3] == "1", "fixed": r[4],
         "active": None, "liaison": None, "row": [], "other": []}
    rc, out = tmux("list-panes", "-t", v["win"], "-F", FMT)
    if rc != 0:
        return None
    root = os.path.realpath(str(common.ROOT))
    for line in out.splitlines():
        r = line.split("\t")
        if len(r) != FIELDS:
            continue
        if r[11] == "1":
            v["active"] = r[0]
        if r[0] == main:
            continue
        left, top, width, height = geo.get(r[0]) or (int(r[4] or 0), int(r[5] or 0), int(r[6] or 0), int(r[7] or 0))
        p = {"id": r[0], "slot": r[1], "dummy": r[2] == "1", "mine": bool(r[3]) and os.path.realpath(r[3]) == root,
             "left": left, "top": top, "width": width, "height": height,
             "dead": r[8] == "1", "card": r[9], "role": r[10], "bg": r[12], "idle": r[13] == "idle"}
        if p["mine"] and p["slot"] == SLOT_L and not v["liaison"]:
            v["liaison"] = p
        elif p["mine"] and p["slot"] == SLOT_R:
            v["row"].append(p)
        else:
            v["other"].append(p)
    v["row"].sort(key=lambda p: p["left"])
    return v


def _mark_dummy(pane, slot):
    tmux("set-option", "-p", "-t", pane, "@board_slot", slot)
    tmux("set-option", "-p", "-t", pane, "@board_root", str(common.ROOT))
    tmux("set-option", "-p", "-t", pane, "@board_dummy", "1")
    tmux("select-pane", "-t", pane, "-T", TITLE[slot])  # -T は、題名を付けるだけ(フォーカスは動かない)
    paint_bg(pane, bg_style("dummy_style"), "")         # 作ったばかりか、色と印を外したあとなので、控えは空


def _new(target, how, size, slot, zoomed):
    """target のペインを分けて、ダミーの区画を作る。(ペインの番号)。作れなければ None。"""
    z = ["-Z"] if zoomed else []
    rc, out = tmux("split-window", "-d", *z, *how, "-l", str(size), "-t", target, "-c", _cwd(), "-P", "-F", "#{pane_id}", dummy_cmd(slot))
    if rc != 0 or not out.startswith("%"):
        return None
    _mark_dummy(out, slot)
    return out


def fix(v):
    """区画の大きさを、決まった大きさに直す(下の段は、いまの区画の数で等分)。(直せる状態だったか)。

    もう決まった大きさなら、何も動かさない。ズーム中は、resize-pane がズームを解くので、「ズームを解く、
    大きさを直す、ズームを戻す」を、1 回の tmux の呼び出しにまとめる(解いた画面を、出さないため)。
    """
    sz = sizes(v["w"], v["h"], len(v["row"]) or ROW)
    if not sz or not v["liaison"] or len(v["row"]) < ROW or (v["zoomed"] and not v["active"]):
        return False
    want = [sz["cell"]] * (len(v["row"]) - 1) + [sz["last"]]
    if ([p["width"] for p in v["row"]] == want and v["liaison"]["width"] == sz["liaison"]
            and all(p["height"] == sz["bottom"] for p in v["row"])):
        return True
    steps = [["resize-pane", "-t", v["row"][0]["id"], "-y", str(sz["bottom"])],
             ["resize-pane", "-t", v["liaison"]["id"], "-x", str(sz["liaison"])]]
    steps += [["resize-pane", "-t", p["id"], "-x", str(sz["cell"])] for p in v["row"][:-1]]
    if not v["zoomed"]:
        for step in steps:
            tmux(*step)
        return True
    zoom = ["resize-pane", "-Z", "-t", v["active"]]   # ズーム中のペインは、フォーカスのあるペイン
    args = []
    for step in [zoom] + steps + [zoom]:
        args += ([";"] if args else []) + step
    tmux(*args)
    # 途中の命令が失敗すると、tmux は残りを実行しない。ズームが解けたままなら、戻す
    if tmux("display-message", "-p", "-t", v["win"], "#{window_zoomed_flag}") == (0, "0"):
        tmux(*zoom)
    return True


def settle(v, force=False):
    """区画の数が、前に大きさを直したときと違えば、大きさを直す(force なら、いつも)。(scan の結果)。

    直せなかったときは、控えを空にして、次の機会に直す。
    """
    n = str(len(v["row"]))
    if not force and v["fixed"] == n:
        return v
    done = fix(v)
    if done or v["fixed"]:
        tmux("set-option", "-w", "-t", v["win"], "@board_fixed", n if done else "")
    return (scan() or v) if done else v


def ensure(say=None, create=True):
    """並びを作る。欠けた区画には、ダミーを足す。(scan の結果)。並びにできないときは None(say に、理由を渡す)。

    create が False のときは、並びがまだないウィンドウには、何もしない(hook が、勝手に並びを作らないため)。
    """
    say = say or (lambda s: None)
    v = scan()
    if v is None:
        say("決まった並びにしなかった: tmux のウィンドウを読めなかった")
        return None
    if not create and not v["liaison"] and not v["row"]:
        return None
    sz = sizes(v["w"], v["h"])
    if not sz:
        say("決まった並びにしなかった: ウィンドウが小さい(%d 桁 × %d 行)" % (v["w"], v["h"]))
        return None
    if v["other"]:
        say("決まった並びにしなかった: メインのウィンドウに、並びにないペインがある(%s)。"
            "並べ直すには %s/pane.py layout" % ("、".join(p["id"] for p in v["other"]), common.CMD))
        return None
    for p in [v["liaison"]] + v["row"]:
        if p and p["dead"]:   # 中身が終わって、残っている区画は、ダミーに戻す
            release(p["id"], p["slot"])
    made = 0
    if not v["liaison"]:
        made += 1 if _new(v["main"], ["-h"], sz["liaison"], SLOT_L, v["zoomed"]) else 0
    if not v["row"]:
        prev = _new(v["main"], ["-v", "-f"], sz["bottom"], SLOT_R, v["zoomed"])
        made += 1 if prev else 0
        for i in range(1, ROW):
            prev = prev and _new(prev, ["-h"], v["w"] - i * (sz["cell"] + 1), SLOT_R, v["zoomed"])
            made += 1 if prev else 0
    else:
        row = v["row"]
        while len(row) < ROW:   # 直接閉じられた区画。となりが広がっているので、いちばん広い区画を分ける
            wide = max(row, key=lambda p: p["width"])
            size = wide["width"] - sz["cell"] - 1
            if size < MIN_CELL // 2:   # となりが広がっていない(区画が 4 つ以上のときに、閉じられた)。半分に分けて、あとで等分に直す
                size = wide["width"] // 2
            if size < 1 or not _new(wide["id"], ["-h"], size, SLOT_R, v["zoomed"]):
                break
            made += 1
            row = (scan() or {"row": row + [None] * ROW})["row"]
    v = settle(scan() or v, force=bool(made))
    if not v["liaison"] or len(v["row"]) < ROW:
        say("決まった並びの区画を、作りきれなかった(ウィンドウに、場所が足りない)")
    if not os.environ.get("BOARD_CARD") and not common.is_liaison():
        paint_main(v["main"], main_style())
        repaint(v)
    return v


def keep():
    """メインの発言のときに、hook が呼ぶ。並びがもうあるウィンドウで、欠けた区画にダミーを足す。"""
    if not on():
        return None
    return ensure(create=False)


def free(v):
    """下の段の、いちばん左の空き(ダミー)の区画。なければ None。"""
    return next((p for p in v["row"] if p["dummy"] and not p["dead"]), None) if v else None


def grow(v):
    """下の段がいっぱいのときに、右端に区画(ダミー)を 1 つ足して、等分に直す。(scan の結果)。足せなければ None。"""
    if not v or free(v) or not ROW <= len(v["row"]) < ROW_MAX or not sizes(v["w"], v["h"], len(v["row"]) + 1):
        return None
    last = v["row"][-1]
    if not _new(last["id"], ["-h"], max(1, last["width"] // 2), SLOT_R, v["zoomed"]):
        return None
    return settle(scan() or v, force=True)


def leave(pane):
    """区画のペインを閉じる。(閉じたか)。区画のペインでなければ None(呼ぶ側が、ふつうに閉じる)。

    下の段の区画が 3 つより多いときは、区画ごと閉じて、残りを等分に直す。そうでなければ、区画を残して、ダミーに戻す。
    tmux は、ペインを閉じるとズームを解くので、ズーム中だったら、大きさを直したあとに、ズームを戻す。
    """
    v = scan() if me() else None
    slot = slot_of(pane, v) if v else None
    if not slot:
        return None
    if slot != SLOT_R or len(v["row"]) <= ROW:
        return release(pane, slot)
    zoomed = v["active"] if v["zoomed"] and v["active"] != pane else None
    if tmux("kill-pane", "-t", pane)[0] != 0:
        return False
    v = scan()
    if v:
        settle(v, force=True)
        if zoomed and not v["zoomed"]:
            tmux("resize-pane", "-Z", "-t", zoomed)
    return True


def slot_of(pane, v=None):
    """ペインが、メインのウィンドウの区画なら、その種類(liaison か row)。そうでなければ None。"""
    v = v or (scan() if on() else None)
    if not v:
        return None
    for p in [v["liaison"]] + v["row"]:
        if p and p["id"] == pane:
            return p["slot"]
    return None


def take(pane, run, title):
    """ダミーの区画の中身を、run(命令と引数)に入れ替える。区画の場所と大きさは、変わらない。"""
    rc, _ = tmux("respawn-pane", "-k", "-t", pane, "-c", _cwd(), " ".join(shlex.quote(x) for x in run))
    if rc != 0:
        return False
    tmux("set-option", "-p", "-u", "-t", pane, "@board_dummy")
    for opt in BG_OPTS + (BG_MARK,):   # 空きの区画の地の色を外す(入れた中身の色は、呼ぶ側が付ける)
        tmux("set-option", "-p", "-u", "-t", pane, opt)
    tmux("select-pane", "-t", pane, "-T", title.replace("#", "##"))
    return True


def release(pane, slot):
    """区画の中身を、ダミーに戻す。前の中身が付けた印(@ で始まるペインのオプション)と、色を外す。"""
    rc, _ = tmux("respawn-pane", "-k", "-t", pane, "-c", _cwd(), dummy_cmd(slot))
    if rc != 0:
        return False
    rc, out = tmux("show-options", "-p", "-t", pane)
    for line in out.splitlines() if rc == 0 else []:
        name = line.split(" ", 1)[0]
        if name.startswith("@") and name not in KEEP:
            tmux("set-option", "-p", "-u", "-t", pane, name)
    for opt in STYLE_OPTS:
        tmux("set-option", "-p", "-u", "-t", pane, opt)
    _mark_dummy(pane, slot)
    return True


def style(cfg=None):
    """連絡係の色。設定の liaison_style が false なら None。{"bg", "fg", "border"} があれば、その色に替える。"""
    s = (common.config() if cfg is None else cfg).get("liaison_style", True)
    if s is False:
        return None
    out = dict(STYLE)
    for k in out if isinstance(s, dict) else ():
        if isinstance(s.get(k), str) and COLOR.match(s[k]):
            out[k] = s[k]
    return out


def paint(pane, st):
    """連絡係のペインに、色を付ける(背景、文字、枠の線、枠の上の題名)。st が None なら、何もしない。

    題名の色は、ペインの印 TITLE_OPT に書く(枠の線と同じ色)。枠の書式(pane-border-format)がこの印を読む環境
    (30-tmux の skill の設定)でだけ、題名がその色で出る。読まない環境では、何も変わらない。
    印は、区画をダミーに戻すとき(release)に、ほかの印と一緒に外れる。
    """
    if not st or not pane:
        return False
    both = "bg=%s,fg=%s" % (st["bg"], st["fg"])
    for opt, val in zip(STYLE_OPTS, (both, both, "fg=" + st["border"], "fg=" + st["border"])):
        tmux("set-option", "-p", "-t", pane, opt, val)
    tmux("set-option", "-p", "-t", pane, TITLE_OPT, "fg=" + st["border"])
    return True


def quiet(pane):
    """連絡係のペインに、「応答完了」の印を出さない印を付ける(色ではないので、色を付けない設定でも付ける)。

    書式がこの印を読む環境(30-tmux の skill の設定)でだけ、効く。入力待ちなど、ほかの印は出る。
    印は、区画をダミーに戻すとき(release)に、ほかの印と一緒に外れる。
    """
    if not pane:
        return False
    return tmux("set-option", "-p", "-t", pane, HIDE_OPT, "on")[0] == 0


def main_style(cfg=None):
    """メインのペインの地の色。設定の main_style が false なら None。{"bg"} があれば、その色に替える。"""
    s = (common.config() if cfg is None else cfg).get("main_style", True)
    if s is False:
        return None
    out = dict(MAIN_STYLE)
    if isinstance(s, dict) and isinstance(s.get("bg"), str) and COLOR.match(s["bg"]):
        out["bg"] = s["bg"]
    return out


def paint_main(pane, st):
    """メインのペインに、地の色を付ける(文字の色と枠の線は、変えない)。付けた・外したら True。

    st が None(色を付けない設定)のときは、前にこのスクリプトが付けた色を外す。
    ペインが待機中(@claude_state が idle)のあいだは、触らない(30-tmux の skill が、待機中だけ地の色を替えていて、
    終わったときに、覚えておいた前の色に戻すため)。
    """
    if not pane:
        return False
    rc, out = tmux("display-message", "-p", "-t", pane, "#{@claude_state}\t#{%s}" % MAIN_MARK)
    if rc != 0:
        return False
    state, _, mark = out.partition("\t")
    if state == "idle":
        return False
    if not st:
        if not mark:
            return False
        for opt in MAIN_OPTS + (MAIN_MARK,):
            tmux("set-option", "-p", "-u", "-t", pane, opt)
        return True
    val = "bg=" + st["bg"]
    rc, cur = tmux("show-options", "-p", "-v", "-t", pane, MAIN_OPTS[0])
    if mark == val and rc == 0 and cur.strip() == val:
        return False
    for opt in MAIN_OPTS:
        tmux("set-option", "-p", "-t", pane, opt, val)
    tmux("set-option", "-p", "-t", pane, MAIN_MARK, val)
    return True


def bg_style(key, cfg=None):
    """担当のペイン(card_style)か、空きの区画(dummy_style)の地の色。設定に {"bg": 色} がなければ None(色を付けない)。"""
    s = (common.config() if cfg is None else cfg).get(key)
    if isinstance(s, dict) and isinstance(s.get("bg"), str) and COLOR.match(s["bg"]):
        return {"bg": s["bg"]}
    return None


def paint_bg(pane, st, mark):
    """区画に、地の色を付ける(文字の色と枠の線は、変えない)。付けた・外したら True。

    mark は、いまの控え(BG_MARK の値。付けていなければ、空)。控えが st と同じなら、何もしない。
    st が None(設定に色がない)のときは、前にこのスクリプトが付けた色を外す。
    """
    want = "bg=" + st["bg"] if st else ""
    if not pane or (mark or "") == want:
        return False
    for opt in BG_OPTS + (BG_MARK,):
        if want:
            tmux("set-option", "-p", "-t", pane, opt, want)
        else:
            tmux("set-option", "-p", "-u", "-t", pane, opt)
    return True


def repaint(v, cfg=None):
    """空きの区画と、下の段の担当のペインの地の色を、設定(dummy_style、card_style)に合わせる。

    控えが設定と違う区画だけを直すので、設定をあとから書いても・消しても、次に並びを確かめるときに効く。
    待機中(@claude_state が idle)の区画は、触らない(30-tmux の skill が、待機中だけ地の色を替えていて、
    終わったときに、覚えておいた前の色に戻すため)。連絡係のペインの色は、paint が付ける(ここでは触らない)。
    """
    cfg = common.config() if cfg is None else cfg
    styles = {True: bg_style("dummy_style", cfg), False: bg_style("card_style", cfg)}
    for p in [v["liaison"]] + v["row"] if v else []:
        if not p or p["dead"] or p["idle"] or not (p["dummy"] or (p["slot"] == SLOT_R and p["card"])):
            continue
        st = styles[p["dummy"]]
        if paint_bg(p["id"], st, p["bg"]):
            p["bg"] = "bg=" + st["bg"] if st else ""


def _swap(src, dummy, slot, zoomed):
    """別の場所にあるペイン(src)を、ダミーの区画と入れ替える。入れ替わったダミーは、閉じる。"""
    z = ["-Z"] if zoomed else []
    rc, _ = tmux("swap-pane", "-d", *z, "-s", src, "-t", dummy)
    if rc != 0:
        return False
    tmux("set-option", "-p", "-t", src, "@board_slot", slot)
    tmux("set-option", "-p", "-t", src, "@board_root", str(common.ROOT))
    tmux("kill-pane", "-t", dummy)
    return True


def adopt(say=None, liaison=None, cards=None):
    """並びを作り、別の場所で開いている連絡係と担当のペインを、区画に入れる(pane.py layout)。(scan の結果)か None。

    liaison は、連絡係のペインの番号。cards は、担当のペイン [(カードの番号, ペインの番号)](開いた順)。
    メインのウィンドウにある、このプロジェクトのペインは、いちど別のタブに出してから、区画に入れる。
    下の段に入りきらない担当のペインは、いまの場所に残す。
    """
    say = say or (lambda s: None)
    v = scan()
    if v is None:
        say("決まった並びにしなかった: tmux のウィンドウを読めなかった")
        return None
    zoomed_pane = v["active"] if v["zoomed"] else None
    ours = {liaison} | {p for _, p in cards or []}
    for p in v["other"]:
        if p["id"] in ours and not p["dead"]:
            tmux("break-pane", "-d", "-s", p["id"])
    v = ensure(say)
    if v is None:
        return None
    if liaison and v["liaison"] and v["liaison"]["dummy"] and liaison != v["liaison"]["id"]:
        if _swap(liaison, v["liaison"]["id"], SLOT_L, v["zoomed"]):
            say("連絡係(%s)を、メインの右に入れた" % liaison)
    left = []
    for no, pane in cards or []:
        v = scan() or v
        if slot_of(pane, v):
            continue
        d = free(v) or free(grow(v))
        if d and _swap(pane, d["id"], SLOT_R, v["zoomed"]):
            say("カード %s 番のペイン(%s)を、下の段に入れた" % (no, pane))
        else:
            left.append(no)
    if left:
        say("下の段がいっぱいなので、いまの場所に残した: カード %s 番" % "、".join(left))
    v = scan() or v
    rc, out = tmux("list-panes", "-a", "-F", "#{pane_id}\t#{@board_dummy}\t#{@board_root}\t#{window_id}")
    root = os.path.realpath(str(common.ROOT))
    for line in out.splitlines() if rc == 0 else []:   # ほかのウィンドウに残った、このプロジェクトのダミーは、閉じる
        r = line.split("\t")
        if len(r) == 4 and r[1] == "1" and r[2] and os.path.realpath(r[2]) == root and r[3] != v["win"]:
            tmux("kill-pane", "-t", r[0])
    v = settle(scan() or v, force=True)
    if zoomed_pane and not v["zoomed"]:   # 並べ直しで解けたズームを、戻す
        tmux("resize-pane", "-Z", "-t", zoomed_pane)
        v = scan() or v
    repaint(v)   # 区画に入れた担当のペインに、地の色を付ける
    return v


def describe(v):
    """並びを、1 行で。"""
    def name(p):
        if not p or p["dummy"]:
            return "空き"
        return "カード %s 番" % p["card"] if p["card"] else ("連絡係" if p["role"] == common.LIAISON else p["id"])
    row = " | ".join(name(p) for p in v["row"]) or "なし"
    return "並び: 上の段は、メイン | %s。下の段は、%s" % ("連絡係" if v["liaison"] and not v["liaison"]["dummy"] else "連絡係の空き", row)
