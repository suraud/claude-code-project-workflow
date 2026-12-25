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
  画像のファイルか、画像の入ったフォルダのパス(プロジェクトのフォルダから見たパスでもよい)
         その画像を、区画いっぱいに出す。フォルダのときは、区画ごとに別の画像を選ぶ。
         画像の読み込みには、macOS の sips か、ImageMagick(magick、convert)を使う。どちらもなければ、札を出す
"""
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
ARTS = ("sign", "stars", "rain")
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


def choose(value):
    """設定の dummy の値から、(絵を描く関数, 画像の出どころ, 1 枚ごとの間隔の秒)を決める。"""
    v = "sign" if value in (None, "", True, False) else str(value)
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


def seed_of():
    m = re.search(r"\d+", os.environ.get("TMUX_PANE") or "")
    return int(m.group()) if m else 0


def main():
    args = sys.argv[1:]
    kind = args[0] if args and args[0] in LABEL else "card"
    value = common.config().get("dummy")
    if "--art" in args:
        value = args[args.index("--art") + 1]
    draw, src, every = choose(value)
    st = {"seed": seed_of(), "src": src}
    if "--once" in args:
        i = args.index("--once")
        w, h = int(args[i + 1]), int(args[i + 2])
        t = float(args[args.index("--t") + 1]) if "--t" in args else 0.0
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
    try:
        while True:
            size = shutil.get_terminal_size((80, 24))
            w, h = size.columns, size.lines
            if every or (w, h) != last:
                if (w, h) != last:
                    out.write("\x1b[2J")
                last = (w, h)
                try:
                    out.write(render(draw(kind, w, h, time.time() - start, st)))
                except Exception:
                    out.write(render(art_sign(kind, w, h, 0, {})))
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
