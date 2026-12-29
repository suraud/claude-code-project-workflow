#!/usr/bin/env python3
"""決まった並びの、空いている区画に出すペイン(ダミー)。layout.py が開く。入力は受け付けず、絵を出して待つ。

使い方:
  dummy.py <card|liaison>            ペインの中で、絵を出し続ける(tmux がペインを閉じるまで)
  dummy.py <card|liaison> --once <桁数> <行数> [--art <絵>] [--t <秒>]
                                     1 枚だけ出して終わる(試しと、見本を作るとき)

出す絵は、プロジェクトの設定(.claude/00-pane.json)の dummy で決める。なければ sign。
  sign   札だけ(真ん中に「Zzz」。その下に、何の区画か)。動かない
  stars  星空。ゆっくり瞬く
  rain   文字の雨。動く
  work   Claude Code の出力のような、作りものの文字が、処理中のように流れ続ける(札も、下の行も出さない)。
         連絡係の区画には出さない(札を出す)
  画像のファイルか、画像の入ったフォルダのパス(プロジェクトのフォルダから見たパスでもよい)
         その画像を、区画いっぱいに出す。フォルダのときは、区画ごとに別の画像を選ぶ。
         画像の読み込みには、macOS の sips か、ImageMagick(magick、convert)を使う。どちらもなければ、札を出す
"""
import collections
import os
import random
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

SIGN = "Zzz"   # 札の真ん中に出す文字
LABEL = {"card": ("空き", "担当のペインが、ここに開く"), "liaison": ("連絡係", "開いていない")}   # 何の区画か(絵の下に出す)
ARTS = ("sign", "stars", "rain", "work")
IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".webp")
RESET = "\x1b[0m"
GLYPHS = "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜｦﾝ0123456789"


def fg(r, g, b):
    return "\x1b[38;2;%d;%d;%dm" % (r, g, b)


def bg(r, g, b):
    return "\x1b[48;2;%d;%d;%dm" % (r, g, b)


def width(s):
    """文字列の、画面での幅(全角は 2 桁)。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def clip(s, w):
    """幅 w に入るように、後ろを切る。"""
    out, n = "", 0
    for c in s:
        k = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if n + k > w:
            break
        out, n = out + c, n + k
    return out


def center(s, w):
    s = clip(s, w)
    left = (w - width(s)) // 2
    return left, s


def sign_lines(kind, w, h):
    """札。[(行, 左の桁, 文, 色)]。区画が小さいときは、1 行だけ。"""
    head, sub = SIGN, (LABEL[kind][1] if kind == "card" else "%sは、%s" % LABEL[kind])
    dim, soft = fg(88, 91, 112), fg(127, 132, 156)
    box = width(head) + 6
    mid = h // 2
    if w < box + 2 or h < 7:
        left, s = center(head, w)
        return [(mid, left, s, soft)]
    x = (w - box) // 2
    out = [(mid - 2, x, "╭" + "─" * (box - 2) + "╮", dim),
           (mid - 1, x, "│" + " " * 2 + head + " " * 2 + "│", soft),
           (mid, x, "╰" + "─" * (box - 2) + "╯", dim)]
    left, s = center(sub, w)
    return out + [(mid + 2, left, s, dim)]


def overlay(rows, items, w):
    """rows(行ごとの、[1 桁ぶんの文] のリスト)に、文を重ねる。全角の文字は、2 桁を使う。"""
    for y, x, s, color in items:
        if not 0 <= y < len(rows):
            continue
        for c in s:
            k = 2 if unicodedata.east_asian_width(c) in "WF" else 1
            if x + k > w:
                break
            rows[y][x] = RESET + color + c
            if k == 2:
                rows[y][x + 1] = ""
            x += k
    return rows


def blank(w, h):
    return [[RESET + " "] * w for _ in range(h)]


def art_sign(kind, w, h, t, st):
    return overlay(blank(w, h), sign_lines(kind, w, h), w)


def art_stars(kind, w, h, t, st):
    """星空。星の場所は、区画ごとに決まる。明るさが、ゆっくり変わる。"""
    if st.get("size") != (w, h):
        rnd = random.Random(st.get("seed", 0))
        st["size"] = (w, h)
        st["stars"] = [(rnd.randrange(h), rnd.randrange(w), rnd.choice("··..✦+*"), rnd.random() * 6.28, 0.2 + rnd.random() * 0.6,
                        rnd.choice(((205, 214, 244), (180, 190, 254), (137, 180, 250), (249, 226, 175))))
                       for _ in range(max(6, w * h // 28))]
    import math
    rows = blank(w, h)
    for y, x, ch, phase, speed, (r, g, b) in st["stars"]:
        k = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(phase + t * speed))
        rows[y][x] = RESET + fg(int(r * k), int(g * k), int(b * k)) + ch
    head, sub = LABEL[kind]
    left, s = center("%s ─ %s" % (head, sub), w)
    return overlay(rows, [(h - 2 if h > 4 else h - 1, left, s, fg(108, 112, 134))], w)


def art_rain(kind, w, h, t, st):
    """文字の雨。列ごとに、文字が上から落ちる。"""
    if st.get("size") != (w, h):
        rnd = st["rnd"] = random.Random(st.get("seed", 0))
        st["size"], st["t"] = (w, h), t
        st["cols"] = [{"y": rnd.uniform(-h, h), "v": rnd.uniform(4, 14), "len": rnd.randrange(4, max(6, h * 2 // 3)),
                       "on": rnd.random() < 0.6} for _ in range(w)]
        st["cells"] = [[rnd.choice(GLYPHS) for _ in range(w)] for _ in range(h)]
    rnd, dt = st["rnd"], max(0.0, min(1.0, t - st["t"]))
    st["t"] = t
    rows = blank(w, h)
    for x, c in enumerate(st["cols"]):
        c["y"] += c["v"] * dt
        if c["y"] - c["len"] > h:
            c.update(y=rnd.uniform(-h / 2, 0), v=rnd.uniform(4, 14), len=rnd.randrange(4, max(6, h * 2 // 3)), on=rnd.random() < 0.6)
        if not c["on"]:
            continue
        head = int(c["y"])
        for y in range(max(0, head - c["len"]), min(h, head + 1)):
            if rnd.random() < 0.03:
                st["cells"][y][x] = rnd.choice(GLYPHS)
            d = head - y
            if d == 0:
                color = fg(200, 255, 200)
            else:
                k = 1.0 - d / float(c["len"])
                color = fg(int(10 + 47 * k), int(60 + 195 * k), int(10 + 10 * k))
            rows[y][x] = RESET + color + st["cells"][y][x]
    head, sub = LABEL[kind]
    text = " %s ─ %s " % (head, sub)
    left, s = center(text, w)
    y = h - 2 if h > 4 else h - 1
    for i in range(max(0, left), min(w, left + width(s))):
        rows[y][i] = RESET + " "
    return overlay(rows, [(y, left, s, fg(57, 255, 20))], w)


# ---- 絵 work: Claude Code の出力のような、作りものの流れ(流す文字は、全部、作りもの) ----
W_TICK = 0.04   # 流れを進める間隔の秒
W_BASE, W_DIM, W_FAINT = fg(100, 112, 132), fg(66, 76, 94), fg(44, 52, 66)   # 文字の色は、暗め(背景に下げる)
W_ORANGE, W_GREEN, W_RED, W_YEL = fg(170, 104, 62), fg(72, 130, 100), fg(142, 76, 86), fg(134, 120, 72)
W_FILES = ["src/layout/grid.ts", "src/layout/pane.ts", "src/layout/split.ts", "src/render/frame.ts", "src/render/border.ts",
           "src/store/cards.ts", "src/theme/colors.ts", "src/input/keys.ts", "tests/grid.test.ts", "tests/pane.test.ts",
           "tests/frame.test.ts", "docs/design.md"]
W_TESTS = [f for f in W_FILES if f.startswith("tests/")]
W_PATS = ["splitWidth", "MIN_ROWS", "drawBorder", "visible\\(", "margin", "TODO"]
W_DIFFS = [("const w = cols / n", "const w = Math.floor(cols / n)", "const rest = cols - w * n"),
           ("if (rows < 2) return", "if (rows < MIN_ROWS) return []", 'log.debug("too small", rows)'),
           ("return panes.map(draw)", "return panes.filter(visible).map(draw)", "const visible = (p) => p.w > 0 && p.h > 0"),
           ("let x = 0", "let x = margin", "const margin = opts.margin ?? 1"),
           ("border.draw(x, y)", "border.draw(x, y, style)", "const style = theme.border(p.role)")]
W_FOUND = ["並びの計算は splitWidth に集まっていました。幅が奇数のとき、余りの 1 ますが右端に寄ります。",
           "境目の線は、区画の幅に入れずに数えています。ここが、ずれの元のようです。試しで押さえてから直します。",
           "同じ形の関数が 3 つありました。呼び出しているのは 2 か所だけなので、1 つにまとめられます。",
           "色の決まりは colors.ts の 1 か所だけです。区画の役割ごとに、地と線の色を返しています。"]
W_FIXED = ["試しが 1 件落ちました。境目の線を数に入れていなかったのが原因です。直します。",
           "落ちたのは、幅が奇数のときの分け方です。余りを、最後の区画に足す形に直します。"]
W_PASSED = ["直しました。試しは、全部通っています。", "通りました。型の検査も流しておきます。"]
W_EXPLAIN = [("変えた所は 3 つです。", ["余りの 1 ますを、最後の区画に足すようにした", "境目の線を、幅の計算に入れた",
                                "幅が 2 ます未満の区画は、描かないようにした"]),
             ("次の順で進めます。", ["いまの動きを、試しで押さえる", "分け方の計算を直す", "描く側を、新しい計算に合わせる",
                              "型の検査と、試しを全部流す"]),
             ("確かめたことは 2 つです。", ["幅が奇数でも、区画の合計が画面の幅と合う", "区画が 1 つのときも、線が欠けない"])]
W_TODOS = ["並びの計算を読む", "試しを足す", "境目のずれを直す", "描く側を合わせる", "型の検査を通す", "記録を書く"]
W_TASKS = ["並びの計算を調べる", "試しの抜けを探す", "色の決まりを調べる", "境目の描き方を調べる"]
W_ASKS = ["境目の計算を見直して", "幅が奇数のときも、そろうようにして", "試しを足して、全部流して", "同じ形の関数をまとめて"]
W_VERBS = ["Computing", "Pondering", "Wrangling", "Simmering", "Percolating", "Churning", "Tinkering", "Brewing"]
W_SPIN = "✻✽✶✳✢·✢✳✶✽"


def wrap(text, w):
    """文を、幅 w ごとの行に分ける。"""
    out, cur, used = [], "", 0
    for c in text:
        k = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if used + k > w:
            out.append(cur)
            cur, used = "", 0
        cur, used = cur + c, used + k
    return out + [cur]


class Work:
    """流れの台本。場面(調べる、直して試す、説明を書く、計画、手分け、長い処理)が、順不同で一巡りずつ続く。

    場面は、(待つ秒, 操作, 行) を順に出す。操作は add(行を足す)、set(最後の行を書き換える)、pop(最後の行を消す)、
    wait(何もしない)。行は、[(色, 文)] の並び。待つ秒は、場面の速さ(tempo)を掛ける。負の値は、掛けない(本当の秒)。
    """

    def __init__(self, seed):
        self.rnd = random.Random(seed)
        self.lines = collections.deque(maxlen=300)
        self.gen = self.script()
        self.now, self.next_at, self.t0 = 0.0, 0.3, 0.0
        self.tok, self.rate, self.tempo, self.verb, self.done, self.w = 0.0, 30.0, 1.0, W_VERBS[0], 1, 80
        self.key, self.grid = None, None

    # -- 行の部品
    @staticmethod
    def head(name, arg):
        return [(W_ORANGE, "⏺ "), (W_BASE, name), (W_DIM, "(%s)" % arg)]

    @staticmethod
    def res(i, segs):
        return [(W_DIM, "  ⎿  " if i == 0 else "     ")] + segs

    def say(self, text):
        """文が、数文字のかたまりで出る。かたまりの間は、たいてい短く、ときどき詰まる。"""
        rnd = self.rnd
        self.rate = 90.0
        for li, ln in enumerate(wrap(text, max(20, self.w - 8))):
            pos, op = 0, "add"
            while pos < len(ln):
                pos += rnd.randint(1, 5)
                yield (rnd.choice([0.02, 0.02, 0.03, 0.03, 0.04, 0.05, 0.05, 0.22]), op,
                       [(W_ORANGE, "⏺ ") if li == 0 else (W_BASE, "  "), (W_BASE, ln[:pos])])
                op = "set"
        self.rate = 30.0
        yield 0.25, "add", []

    def think(self, lo, hi):
        yield 0.1, "add", [(W_FAINT, "∴ Thinking…")]
        yield self.rnd.uniform(lo, hi), "pop", None

    def diff(self, f):
        rnd = self.rnd
        old, new, new2 = rnd.choice(W_DIFFS)
        ln = rnd.randint(20, 300)
        yield 0.3, "add", self.head("Update", f)
        yield rnd.uniform(0.3, 0.9), "add", self.res(0, [(W_DIM, "Updated %s with 2 additions and 1 removal" % f)])
        yield 0.04, "add", [(W_FAINT, "     %4d " % ln), (W_RED, "- " + old)]
        yield 0.04, "add", [(W_FAINT, "     %4d " % ln), (W_GREEN, "+ " + new)]
        yield 0.04, "add", [(W_FAINT, "     %4d " % (ln + 1)), (W_GREEN, "+ " + new2)]
        yield 0.2, "add", []

    def running(self, secs):
        """Running… の秒が、1 秒ずつ進む(場面の速さによらず、本当の 1 秒)。"""
        yield 0.3, "add", self.res(0, [(W_DIM, "Running…")])
        for t in range(1, secs + 1):
            yield -1.0, "set", self.res(0, [(W_DIM, "Running… (%ds)" % t)])

    def test(self, fail):
        rnd = self.rnd
        yield 0.3, "add", self.head("Bash", "npm test -- %s" % rnd.choice(["grid", "pane", "frame", "layout"]))
        yield from self.running(rnd.randint(2, 5))
        n, op = 0, "set"
        for i, t in enumerate(rnd.sample(W_TESTS, 3)):
            m = rnd.randint(4, 18)
            n += m
            bad = fail and i == 1
            yield 0.05, op, self.res(i, [(W_RED, "FAIL ") if bad else (W_GREEN, "PASS "),
                                         (W_DIM, "%s (%d tests, %d ms)" % (t, m, rnd.randint(8, 240)))])
            op = "add"
            if bad:
                yield 0.04, "add", [(W_DIM, "       ● splits odd width evenly")]
                yield 0.04, "add", [(W_DIM, "         Expected: "), (W_GREEN, "[27, 27, 27]"), (W_DIM, "  Received: "), (W_RED, "[26, 27, 27]")]
        yield (0.05, "add", [(W_DIM, "     Tests: ")] + ([(W_RED, "1 failed"), (W_DIM, ", ")] if fail else [])
               + [(W_GREEN, "%d passed" % (n - (1 if fail else 0))), (W_DIM, ", %d total" % n)])
        yield 0.3, "add", []

    # -- 場面
    def scene_read(self):      # 調べる: Read と Search が、まとまって速く出る
        rnd = self.rnd
        self.tempo = rnd.choice([0.3, 0.4, 0.6])
        for _ in range(rnd.randint(3, 7)):
            if rnd.random() < 0.65:
                yield 0.15, "add", self.head("Read", rnd.choice(W_FILES))
                yield rnd.uniform(0.2, 1.2), "add", self.res(0, [(W_DIM, "Read %d lines" % rnd.randint(40, 420))])
            else:
                yield 0.15, "add", self.head("Search", 'pattern: "%s", path: "src"' % rnd.choice(W_PATS))
                yield rnd.uniform(0.4, 1.6), "add", self.res(0, [(W_DIM, "Found %d files" % rnd.randint(2, 9))])
            yield 0.1, "add", []
        self.tempo = 1.0
        yield from self.think(1.5, 4.0)
        yield from self.say(rnd.choice(W_FOUND))

    def scene_fix(self):       # 直して試す: 差分 → 試しが落ちる → 直す → 通る
        rnd = self.rnd
        self.tempo = rnd.choice([0.7, 1.0, 1.3])
        yield from self.diff(rnd.choice(W_FILES[:8]))
        fail = rnd.random() < 0.6
        yield from self.test(fail)
        if fail:
            yield from self.think(1.2, 3.5)
            yield from self.say(rnd.choice(W_FIXED))
            yield from self.diff(rnd.choice(W_FILES[:8]))
            yield from self.test(False)
        yield from self.say(rnd.choice(W_PASSED))

    def scene_explain(self):   # 説明を書く: 文が、少しずつ出る
        rnd = self.rnd
        self.tempo = rnd.choice([0.8, 1.0])
        yield from self.think(2.0, 5.0)
        lead, items = rnd.choice(W_EXPLAIN)
        yield from self.say(lead)
        self.rate = 90.0
        for it in items:
            pos, op, s = 0, "add", "- " + it
            while pos < len(s):
                pos += rnd.randint(2, 6)
                yield rnd.choice([0.02, 0.03, 0.03, 0.05, 0.18]), op, [(W_BASE, "  " + s[:pos])]
                op = "set"
        self.rate = 30.0
        yield 0.3, "add", []

    def scene_plan(self):      # 計画: やることの一覧が進む
        self.tempo = 1.0
        yield 0.4, "add", self.head("Update Todos", "")[:2]
        d = self.done
        for i, t in enumerate(W_TODOS):
            yield 0.03, "add", self.res(i, [(W_GREEN, "☒ ") if i < d else (W_DIM, "☐ "), (W_FAINT if i < d else W_BASE, t)])
        self.done = d % len(W_TODOS) + 1
        yield 0.3, "add", []

    def scene_tasks(self):     # 手分け: Task が、道具の数を増やしながら進む
        rnd = self.rnd
        self.tempo = 1.0
        for name in rnd.sample(W_TASKS, rnd.randint(1, 2)):
            yield 0.3, "add", self.head("Task", name)
            yield 0.4, "add", self.res(0, [(W_DIM, "Initializing…")])
            n, tok = 0, 0.0
            for _ in range(rnd.randint(5, 14)):
                n += 1
                tok += rnd.uniform(0.6, 3.5)
                yield (rnd.choice([0.15, 0.25, 0.4, 0.4, 0.8, 1.6]), "set",
                       self.res(0, [(W_DIM, "%s(%s)" % (rnd.choice(["Read", "Search", "Read", "Bash"]), rnd.choice(W_FILES))),
                                    (W_FAINT, "  +%d tool uses · %.1fk tokens" % (n, tok))]))
            yield 0.3, "set", self.res(0, [(W_DIM, "Done (%d tool uses · %.1fk tokens · %ds)" % (n, tok, rnd.randint(8, 70)))])
            yield 0.2, "add", []
        yield from self.say(rnd.choice(W_FOUND))

    def scene_long(self):      # 長い処理: Running… の秒が進み、結果が一気に出る
        rnd = self.rnd
        self.tempo = 1.0
        c = rnd.choice(["build", "typecheck", "lint"])
        yield 0.3, "add", self.head("Bash", "npm run %s" % c)
        yield from self.running(rnd.randint(4, 9))
        if c == "build":
            for i, n in enumerate(["app", "vendor", "theme"]):
                yield (0.03, "set" if i == 0 else "add",
                       self.res(i, [(W_DIM, "dist/%-7s %3d.%d kB" % (n + ".js", rnd.randint(12, 180), rnd.randint(0, 9)))]))
            yield 0.03, "add", [(W_DIM, "     built in %d.%02ds" % (rnd.randint(4, 9), rnd.randint(0, 99)))]
            yield 0.03, "add", [(W_FAINT, "     … +%d lines (ctrl+o to expand)" % rnd.randint(6, 40))]
        elif c == "typecheck":
            yield 0.03, "set", self.res(0, [(W_DIM, "Found 0 errors in %d files." % rnd.randint(30, 60))])
        else:
            yield 0.03, "set", self.res(0, [(W_YEL, "warning"), (W_DIM, "  unused import  %s:%d" % (rnd.choice(W_FILES[:8]), rnd.randint(1, 40)))])
            yield 0.03, "add", [(W_DIM, "     ✖ 1 problem (0 errors, 1 warning)")]
        yield 0.3, "add", []

    def script(self):
        rnd = self.rnd
        scenes = [self.scene_read, self.scene_fix, self.scene_explain, self.scene_plan, self.scene_tasks, self.scene_long]
        order, n = [], 0
        while True:
            if n % rnd.randint(3, 5) == 0:      # 何場面かごとに、頼まれごとが入って、秒が 0 に戻る
                yield 0.6, "add", [(W_FAINT, "> "), (W_DIM, rnd.choice(W_ASKS))]
                yield 0.2, "add", []
                self.t0, self.tok = self.now, 0.0
            n += 1
            if not order:
                order = rnd.sample(scenes, len(scenes))
            self.verb = rnd.choice(W_VERBS)
            yield from order.pop(0)()
            self.tempo = 1.0
            yield rnd.choice([0.5, 0.8, 1.5, 2.5, 4.0, 6.0]), "wait", None      # 場面の間(下の処理中の行だけが回る)

    # -- 進める・描く
    def tick(self, now, w):
        """台本を、時刻 now(始めてからの秒)まで進める。"""
        dt, self.now, self.w = max(0.0, now - self.now), now, w
        k = 0
        while now >= self.next_at and k < 40:
            d, op, line = next(self.gen)
            k += 1
            if op == "add":
                self.lines.append(line)
            elif op == "set" and self.lines:
                self.lines[-1] = line
            elif op == "pop" and self.lines:
                self.lines.pop()
            self.next_at = max(self.next_at, now - 0.5) + (-d if d < 0 else d * self.tempo)
        self.tok += dt * self.rate * self.rnd.uniform(0.5, 1.5)

    def draw(self, w, h):
        """いまの画面。中身が前と同じなら、前と同じリストを返す(呼ぶ側が、書き直しを省ける)。"""
        e = int(self.now - self.t0)
        status = [(W_ORANGE, "%s %s… " % (W_SPIN[int(self.now * 7) % len(W_SPIN)], self.verb)),
                  (W_DIM, "(%s · ↓ %.1fk tokens · esc to interrupt)" % ("%dm %02ds" % (e // 60, e % 60) if e >= 60 else "%ds" % e, self.tok / 1000))]
        body = max(0, h - 4)                    # 流れる行の数。その下に、空の行、処理中の行、空の行が 2 つ
        tail = list(self.lines)[-body:] if body else []
        key = (w, h, status, tail)
        if key == self.key:
            return self.grid
        rows = blank(w, h)
        for y, segs in list(enumerate([[]] * (body - len(tail)) + tail)) + [(max(0, min(h - 1, h - 3)), status)]:
            x = 1                               # 左に 1 桁あける。右も 1 桁あける
            for color, text in segs:
                first = True
                for c in text:
                    n = 2 if unicodedata.east_asian_width(c) in "WF" else 1
                    if x + n > w - 1:
                        break
                    rows[y][x] = (RESET + color if first else "") + c   # 色は、かたまりの先頭にだけ付ける(書く量を減らす)
                    if n == 2:
                        rows[y][x + 1] = ""
                    x, first = x + n, False
                else:
                    continue
                break
        self.key, self.grid = key, rows
        return rows


def art_work(kind, w, h, t, st):
    """Claude Code の出力のような流れ。札も、下の行も出さない。連絡係の区画には出さない(札を出す)。"""
    if kind != "card":
        return art_sign(kind, w, h, t, st)
    wk = st.get("work")
    if wk is None:
        wk = st["work"] = Work("%s %s" % (st.get("seed", 0), st.get("salt", "")))
    while t - wk.now > W_TICK * 1.5 and (st.get("sim") or t - wk.now < 1.0):   # 間があいた分は、W_TICK ずつ進める(長く止まっていたときは、飛ばす)
        wk.tick(wk.now + W_TICK, w)
    wk.tick(t, w)
    return wk.draw(w, h)


def _run(args):
    try:
        return subprocess.run(args, capture_output=True, timeout=20)
    except Exception:
        return None


def _bmp(data):
    """BMP(24 か 32 ビット、圧縮なし)を読む。(幅, 高さ, [行ごとの (r, g, b)])。読めなければ None。"""
    if data[:2] != b"BM" or len(data) < 54:
        return None
    off, = struct.unpack_from("<I", data, 10)
    w, h = struct.unpack_from("<ii", data, 18)
    bpp, comp = struct.unpack_from("<HI", data, 28)
    if bpp not in (24, 32) or comp not in (0, 3) or w <= 0 or h == 0:
        return None
    step, line = bpp // 8, (w * bpp + 31) // 32 * 4
    rows = []
    for y in range(abs(h)):
        base = off + line * y
        if base + w * step > len(data):
            return None
        rows.append([(data[base + x * step + 2], data[base + x * step + 1], data[base + x * step]) for x in range(w)])
    if h > 0:   # 高さが正なら、下の行から並んでいる
        rows.reverse()
    return w, abs(h), rows


def load_image(path, pw, ph):
    """画像を、幅 pw × 高さ ph の画素にする(はみ出す分は、中央を残して切る)。[行ごとの (r, g, b)]。読めなければ None。"""
    path = str(path)
    if shutil.which("sips"):
        r = _run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", path])
        m = re.findall(r"pixel(?:Width|Height): (\d+)", r.stdout.decode("utf-8", "replace")) if r and r.returncode == 0 else []
        if len(m) == 2 and int(m[0]) and int(m[1]):
            iw, ih = int(m[0]), int(m[1])
            k = max(pw / float(iw), ph / float(ih))
            nw, nh = max(pw, int(round(iw * k))), max(ph, int(round(ih * k)))
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "a.bmp")
                r = _run(["sips", "-s", "format", "bmp", "-z", str(nh), str(nw), path, "--out", out])
                got = _bmp(Path(out).read_bytes()) if r and r.returncode == 0 and os.path.exists(out) else None
            if got and got[0] >= pw and got[1] >= ph:
                x0, y0 = (got[0] - pw) // 2, (got[1] - ph) // 2
                return [row[x0:x0 + pw] for row in got[2][y0:y0 + ph]]
    for tool in ("magick", "convert"):
        if shutil.which(tool):
            geo = "%dx%d" % (pw, ph)
            r = _run([tool, path + "[0]", "-resize", geo + "^", "-gravity", "center", "-extent", geo, "-depth", "8", "rgb:-"])
            if r and r.returncode == 0 and len(r.stdout) == pw * ph * 3:
                d = r.stdout
                return [[(d[(y * pw + x) * 3], d[(y * pw + x) * 3 + 1], d[(y * pw + x) * 3 + 2]) for x in range(pw)] for y in range(ph)]
    return None


def pick_image(src, seed):
    """設定の値(ファイルか、フォルダ)から、画像のファイルを選ぶ。フォルダのときは、区画ごとに別の画像。"""
    p = Path(str(src)).expanduser()
    p = p if p.is_absolute() else common.ROOT / p
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGES and not f.name.startswith("."))
        return files[seed % len(files)] if files else None
    return p if p.is_file() else None


def art_image(kind, w, h, t, st):
    """画像。1 桁に、上下 2 つの画素を出す(上半分の四角の文字に、文字の色と背景の色を付ける)。読めなければ、札。"""
    if st.get("size") != (w, h):
        st["size"], st["rows"] = (w, h), None
        f = pick_image(st.get("src") or "", st.get("seed", 0))
        px = load_image(f, w, h * 2) if f else None
        if px:
            rows = []
            for y in range(h):
                top, low = px[y * 2], px[y * 2 + 1]
                rows.append([RESET + fg(*top[x]) + bg(*low[x]) + "▀" for x in range(w)])
            st["rows"] = rows
    if not st["rows"]:
        return art_sign(kind, w, h, t, st)
    rows = [list(r) for r in st["rows"]]
    head, sub = LABEL[kind]
    left, s = center(" %s ─ %s " % (head, sub), w)
    return overlay(rows, [(h - 1, left, s, bg(17, 17, 27) + fg(166, 173, 200))], w)


def choose(value, kind="card"):
    """設定の dummy の値から、(絵を描く関数, 画像の出どころ, 1 枚ごとの間隔の秒)を決める。"""
    v = "sign" if value in (None, "", True, False) else str(value)
    if v == "work":
        return (art_work, None, W_TICK) if kind == "card" else (art_sign, None, None)
    if v == "stars":
        return art_stars, None, 1.0
    if v == "rain":
        return art_rain, None, 0.18
    if v == "sign":
        return art_sign, None, None
    return art_image, v, None


def render(rows):
    """行ごとの桁のリストを、画面に書く 1 つの文にする(左上から書く。最後の行のあとで改行しない)。"""
    return "\x1b[H" + "\r\n".join("".join(r) + RESET for r in rows)


def render_diff(rows, prev):
    """前に書いた行(prev。行ごとの文)と違う行だけを書く文と、いまの行ごとの文。prev が None なら、全部の行を書く。"""
    cur = ["".join(r) for r in rows]
    if prev is None or len(prev) != len(cur):
        return render(rows), cur
    return "".join("\x1b[%d;1H%s%s" % (y + 1, s, RESET) for y, s in enumerate(cur) if s != prev[y]), cur


def seed_of():
    m = re.search(r"\d+", os.environ.get("TMUX_PANE") or "")
    return int(m.group()) if m else 0


def main():
    args = sys.argv[1:]
    kind = args[0] if args and args[0] in LABEL else "card"
    value = common.config().get("dummy")
    if "--art" in args:
        value = args[args.index("--art") + 1]
    draw, src, every = choose(value, kind)
    st = {"seed": seed_of(), "src": src}
    if "--once" in args:
        i = args.index("--once")
        w, h = int(args[i + 1]), int(args[i + 2])
        t = float(args[args.index("--t") + 1]) if "--t" in args else 0.0
        st["sim"] = True   # 動く絵は、始めから t 秒までを、たどってから出す
        sys.stdout.write(render(draw(kind, w, h, t, st)) + "\n")
        return 0
    signal.signal(signal.SIGINT, signal.SIG_IGN)   # Ctrl-C では閉じない(区画が欠けないように。閉じるのは tmux)
    fd, old = None, None
    try:
        import termios
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ECHO | termios.ICANON)   # 押したキーを、画面に出さない
        termios.tcsetattr(fd, termios.TCSANOW, new)
    except Exception:
        fd = None
    out = sys.stdout
    out.write("\x1b[?25l\x1b[?7l\x1b[2J")   # カーソルを隠す、折り返さない、消す
    last, start = None, time.time()
    st["salt"] = start     # 動く絵の順番を、開くたびに変える
    shown, lines = None, None   # 前に書いた絵(同じリストなら、書かない)と、その行ごとの文(違う行だけを書く)
    try:
        while True:
            size = shutil.get_terminal_size((80, 24))
            w, h = size.columns, size.lines
            if every or (w, h) != last:
                if (w, h) != last:
                    out.write("\x1b[2J")
                    shown, lines = None, None
                last = (w, h)
                try:
                    rows = draw(kind, w, h, time.time() - start, st)
                except Exception:
                    rows, shown = art_sign(kind, w, h, 0, {}), None
                if rows is not shown:
                    text, lines = render_diff(rows, lines)
                    shown = rows
                    if text:
                        out.write(text)
                        out.flush()
            try:
                ready = select.select([sys.stdin], [], [], every or 1.0)[0] if fd is not None else time.sleep(every or 1.0)
                if ready:
                    if not os.read(fd, 4096):   # 入力が閉じた(ペインが閉じられた)
                        return 0
            except (OSError, ValueError):
                time.sleep(every or 1.0)
    finally:
        try:
            out.write(RESET + "\x1b[?7h\x1b[?25h")
            out.flush()
            if old is not None:
                import termios
                termios.tcsetattr(fd, termios.TCSANOW, old)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
