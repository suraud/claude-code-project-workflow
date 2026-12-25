"""00-pane のスクリプトが共通で使う部品: プロジェクトの場所、設定、状態の置き場、プロジェクトだけの点検の読み込み。

スクリプトは skill のフォルダにあり、どのプロジェクトからも同じものを呼ぶ。どのプロジェクトのタスクボードを
読み書きするかは、次の順で決める。
  1. 環境変数 BOARD_ROOT があれば、そのフォルダ(担当のペインには、pane.py open が付ける)
  2. 環境変数 CLAUDE_PROJECT_DIR(hook には、Claude Code が付ける)か、なければ、いまのフォルダから上へたどって、
     docs/00_前提/タスクボード.md があるフォルダ

プロジェクトごとの値は、プロジェクトの .claude/00-pane.json に書く(なくてもよい。書き方は SKILL.md)。
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
CMD = "~/.claude/skills/00-pane/scripts"   # 文に書く、命令の場所
DOC = "~/.claude/skills/00-pane/pane.md"   # 進め方の文書
BOARD_REL = Path("docs/00_前提/タスクボード.md")
HISTORY_REL = Path("docs/00_前提/タスクボード_経緯.md")
FIRST_HEAD = "このペインは、タスクボードのカード"  # pane.py が渡す最初の指示の書き出し(hook が、利用者の発言と見分ける)
DOING = "対応中"   # 担当のペインが開いているカードを置く節の、見出しの語(pane.py open が移し、close が戻す)
BACK = "戻る先"    # 「対応中」のカードが持つ行の名前。値は、もとの節の名前
NOTE_HEAD = "【連絡】"  # メイン・連絡係・スクリプトが、ペインの入力欄に入れる文の書き出し(hook が、利用者の発言と見分ける)
LIAISON_HEAD = "このペインは、連絡係"  # pane.py が連絡係に渡す最初の指示の書き出し
LIAISON = "liaison"  # 連絡係の印(環境変数 BOARD_ROLE と、ペインの印 @board_role の値)


def is_liaison():
    """このセッションが、連絡係か(pane.py liaison open が、環境変数 BOARD_ROLE を付けて起動する)。"""
    return (os.environ.get("BOARD_ROLE") or "").strip() == LIAISON


def find_root():
    v = os.environ.get("BOARD_ROOT")
    if v:  # 担当のペインと、試し。ここと決めて、ほかは探さない
        return Path(v)
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()
    for p in (start, *start.parents):
        if (p / BOARD_REL).exists():
            return p
    return start


ROOT = find_root()
BOARD = ROOT / BOARD_REL
HISTORY = ROOT / HISTORY_REL
# 状態の置き場。試しのときは、環境変数 HOOK_GATE_STATE で替える(本物の控えを汚さないため)
STATE_DIR = Path(os.environ.get("HOOK_GATE_STATE") or ROOT / ".claude")
CHECK_STATE = ROOT / ".claude" / "board-check.json"   # board-check.py の状態。card.py とのロックにも使う


def config():
    """プロジェクトの設定(.claude/00-pane.json)。なければ、読めなければ、空。"""
    try:
        d = json.loads((ROOT / ".claude" / "00-pane.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


# ---- 判断だけのペイン(pane.py open --judge)の控え。{番号: {"t": 開いた時刻, "point": 判断する点, "sent": メインに知らせたか}} ----
JUDGE_FILE = STATE_DIR / "pane-judge.json"
JUDGE_WORD = "閉じてよい"   # 判断だけのペインが、判断を済ませたときに、返事に書く語(hook が、メインに届ける)


def judges():
    try:
        d = json.loads(JUDGE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def judge_get(no):
    """カード no 番のペインが、判断だけのペインなら、その控え。そうでなければ None。"""
    v = judges().get(str(no))
    return v if isinstance(v, dict) else None


def judge_put(no, **kw):
    """控えを書く(あれば、値を足す)。kw がなければ、控えを消す(ふつうのペインに戻す)。消したか・書いたかを返す。"""
    d = judges()
    if kw:
        d[str(no)] = dict(d.get(str(no)) or {}, **kw)
    elif d.pop(str(no), None) is None:
        return False
    JUDGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = JUDGE_FILE.with_name(JUDGE_FILE.name + ".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, JUDGE_FILE)
    return True


def judge_on(cfg=None):
    """このプロジェクトが、「判断だけのペインは、メインが聞かずに開き、報告を受けたら閉じる」形を選んでいるか(設定の judge)。"""
    return (config() if cfg is None else cfg).get("judge") is True


def backlog_on():
    """Backlog の API を使えるか(環境変数 BACKLOG_BASE_URL、BACKLOG_API_KEY)。"""
    return bool(os.environ.get("BACKLOG_BASE_URL") and os.environ.get("BACKLOG_API_KEY"))


PANE_FORMAT = "#{@board_card}\t#{pane_id}\t#{pane_current_command}\t#{pane_dead}\t#{@board_root}\t#{pane_current_path}"


def pick_panes(text, root=None):
    """tmux の一覧(PANE_FORMAT の行)から、このプロジェクトのカードのペインを選ぶ。[(カードの番号, ペインの番号, プログラム, 終わっているか)]。

    どのプロジェクトのペインかは、ペインの印 @board_root(pane.py open が付ける)で見分ける。別のプロジェクトにも、
    同じ番号のカードがあるため。@board_root のないペイン(印を付ける前の版が開いたもの)は、ペインのいまのフォルダが、
    このプロジェクトの中なら、このプロジェクトのペインと数える。
    """
    root = os.path.realpath(str(root or ROOT))
    out = []
    for line in text.splitlines():
        r = line.split("\t")
        if len(r) != 6 or not r[0]:
            continue
        mark, cwd = r[4], os.path.realpath(r[5]) if r[5] else ""
        mine = os.path.realpath(mark) == root if mark else (cwd == root or cwd.startswith(root + os.sep))
        if mine:
            out.append((r[0], r[1], r[2], r[3] == "1"))
    return out


def card_panes():
    """このプロジェクトの、カードのペイン。tmux が使えなければ、空。"""
    try:
        r = subprocess.run(["tmux", "list-panes", "-a", "-F", PANE_FORMAT], capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    return pick_panes(r.stdout) if r.returncode == 0 else []


def open_cards():
    """担当のペインが開いているカードの番号。試しのときは、環境変数 HOOK_GATE_PANES(「59,63」の形。空でもよい)で替える。"""
    fake = os.environ.get("HOOK_GATE_PANES")
    if fake is not None:
        return {x.strip() for x in fake.split(",") if x.strip()}
    return {p[0] for p in card_panes()}


def open_cards_sure():
    """open_cards と同じ。ただし、tmux の一覧を読めなかったときは None を返す。

    ペインが「ない」のか、「分からない」のかを分ける。分からないときに「ない」と読むと、「対応中」のカードを、
    ペインが開いているのに、全部もとの節へ戻してしまう。tmux のサーバーが動いていないときは、ペインは「ない」。
    """
    fake = os.environ.get("HOOK_GATE_PANES")
    if fake is not None:
        return {x.strip() for x in fake.split(",") if x.strip()}
    try:
        r = subprocess.run(["tmux", "list-panes", "-a", "-F", PANE_FORMAT], capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    if r.returncode == 0:
        return {p[0] for p in pick_panes(r.stdout)}
    err = r.stderr or ""
    if "no server running" in err or ("error connecting to" in err and "No such file or directory" in err):
        return set()
    return None


def back_map(text):
    """「対応中」の節にあるカードの、戻る先の節の名前。{番号: 名前}。「戻る先」の行がなければ、空の文字。

    節を見る所(今日の案、今日・明日の会議)は、「対応中」のカードを、戻る先の節のカードとして扱う。
    """
    out, doing, cur = {}, False, None
    for line in text.splitlines():
        if line.startswith("## "):
            doing, cur = DOING in line, None
            continue
        if not doing:
            continue
        if line.startswith("- #"):
            cur = line[3:].split(" ", 1)[0]
            if cur.isdigit():
                out[cur] = ""
            else:
                cur = None
        elif cur and line.startswith("  - %s:" % BACK):
            out[cur] = line.split(":", 1)[1].strip()
    return out


_LOCAL = []
ERRORS = []  # プロジェクトだけの点検の、読み込み・実行の失敗(「何が」「なぜ」の組)。hook は、終わるときに記録に残す


def _failed(what, why):
    ERRORS.append((what, why))
    print("00-pane: %s: %s" % (what, why), file=sys.stderr)


def local():
    """プロジェクトだけの点検のモジュール(あれば)。なければ None。

    既定の場所は、プロジェクトの scripts/pane_local.py。設定の "local" で替えられる。
    プロジェクトのフォルダの外を指すパス(絶対パス、`../`、外へ出るリンク)は、読み込まない。
    どの関数を置けるかは、SKILL.md の「プロジェクトだけの点検」にある。
    """
    if _LOCAL:
        return _LOCAL[0]
    mod = None
    try:
        root = ROOT.resolve()
        path = (root / str(config().get("local") or "scripts/pane_local.py")).resolve()
        if root not in path.parents:
            _failed("プロジェクトだけの点検を読み込まない", "設定の local が、プロジェクトのフォルダの外を指している")
        elif path.is_file():
            if str(path.parent) not in sys.path:
                # skill の scripts のすぐ後ろに入れる。先頭に入れると、プロジェクトの同じ名前のファイル(card.py など)が、
                # skill の部品の代わりに読み込まれる。点検のファイルが、隣のファイルを読み込むのは、いままでどおりできる
                here = str(SCRIPTS)
                if here not in sys.path:
                    sys.path.insert(0, here)
                sys.path.insert(sys.path.index(here) + 1, str(path.parent))
            spec = importlib.util.spec_from_file_location("pane_local", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
    except Exception as e:
        _failed("プロジェクトだけの点検を読み込めなかった", "%s: %s" % (type(e).__name__, e))
        mod = None
    _LOCAL.append(mod)
    return mod


def call_local(name, *args, default=None):
    """プロジェクトだけの点検の関数を呼ぶ。関数がない、失敗したときは default を返す。"""
    fn = getattr(local(), name, None) if local() else None
    if not callable(fn):
        return default
    try:
        got = fn(*args)
    except Exception as e:
        _failed("プロジェクトだけの点検(%s)が失敗した" % name, "%s: %s" % (type(e).__name__, e))
        return default
    return default if got is None else got
