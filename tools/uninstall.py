"""卸载：把新龙娘pcr 在这台电脑上留下的东西全删掉（2026-12-28 用户要的「加个一键卸载 删除所有东西」）。

删四处（删之前在界面上列出每一处在哪、多大，确认以后才删；删了找不回来）：
  1. 程序文件夹：只删工具自己带的、用的时候生成的（OWN_* 那几张表）。玩家自己放进去的文件一个不碰，那样文件夹也留着；
     有人直接解压在桌面或者盘的根目录，不能把别人的东西一起删了。
  2. %LOCALAPPDATA%\\xinlongniang-pcr：下载的 PCRCalculator 和游戏资源、模拟结果缓存、界面的设置。
  3. %LOCALAPPDATA%\\longniang-pcr：Python 运行环境（以前和龙娘pcr 共用；2026-12-30 用户定：不用考虑还在用龙娘pcr 的情况，它已经关闭下载了）。
  4. %TEMP%\\.net\\PCRCalculatorServer：模拟程序每次启动解开的临时文件。
不动的：游戏、模拟器、玩家自己装的 PCRCalculator（设置里指到别处的）、.android 里的 adb 密钥。
文件夹被挪到别的盘、原处只留一个目录联接的：连那边的内容一起删，再删联接。
开发用的那一份（有自测、开发记录、训练代码）不给卸：删了找不回来。

正在用的程序删不了自己，所以分两步：
  · 界面上确认以后，后台另起一个没有窗口的 Python 跑这个文件（--go），界面自己退出；
  · 它等界面、模拟程序、界面窗口的浏览器都退了再删 1、2、4，删完弹一个窗口说删了什么、什么没删成；
  · 它自己就跑在 3 里面，3 留到最后：点了「确定」它退出，由系统自带的 cmd 把 3 删掉，没删干净就打开那个文件夹。
只用 Python 自带的库（psutil 有就用）。

命令行：python tools/uninstall.py        列出来、问一遍再删
"""
from __future__ import annotations

import fnmatch
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
NAME = "新龙娘pcr"
APP = "xinlongniang-pcr"
ENV = "longniang-pcr"
NET = Path(".net") / "PCRCalculatorServer"
UI_BROWSER = "ui-browser"                          # 运行目录里：界面窗口用的那一份浏览器设置（tools/gui.py 的 browser_profile）

# ---- 程序文件夹里哪些是工具自己的 ----（少写了一样，自测 test_uninstall.py 会说）
OWN_TREES = ("longniang_pcr", "tools/gui_page", "tools/launcher", "tools/__pycache__", "assets/pages", "data/learned", "data/gamedata",
             "data/train", "logs/laps", "logs/runs", "logs/输出", "logs/scan_progress", "logs/测试版")          # 整个文件夹都是
OWN_FILES = ("新龙娘pcr.exe", "新龙娘pcr.exe.*",
             *(f"tools/{n}.py" for n in ("export_report", "features", "first_run", "gui", "gui_sim", "maze", "reset", "scan", "setup_env",
                                         "uninstall", "update")),
             "assets/logo_256.png", "data/account*.json", "data/account*.json.tmp", "data/enemies.json", "data/events.json", "data/faces.json",
             "config/settings.json", "config/settings.json.tmp", "logs/battles.jsonl", "logs/summary.txt", "logs/soak.json", "logs/gui_url.txt",
             "logs/sim_server*.log", "logs/窗口*.log", "logs/模拟*.log", "logs/模拟*.json", "排查包/新龙娘pcr_排查包_*.zip")
OWN_IF_SAYS = {"readme.md": "新龙娘pcr", "使用说明.md": "新龙娘pcr", ".gitignore": "排查包/"}    # 名字太普通：里面写着这几个字才算
IMPORTS = ("导入", "pcrcalculator*")                # 「导入」里玩家放的 PCRCalculator 的包：是给工具用的，一起删；别的不碰
OWN_TOPS = ("tools", "assets", "data", "config", "logs", "排查包", "导入")       # 工具建的文件夹：里面空了就去掉

ROUNDS, ROUND_WAIT = 12, 1.5                       # 删不掉（刚退出的程序还占着）：隔这么久再试，一共试几轮
TELL_MAX = 180.0                                   # 最后那个提示窗口最多开这么久，没人点也接着删运行环境
EXIT_WAIT = 30.0                                   # 等界面、模拟程序、浏览器自己退出，最多这么久，再不退就结束掉
NO_PSUTIL_WAIT = 10.0                              # 看不了有哪些程序在跑（psutil 没装上）：干等这么久
MB_ICON_INFO, MB_TOP = 0x40, 0x40000 | 0x10000     # 弹窗：信息图标；放在最前面


# ---------------------------------------------------------------- 文件
def is_link(p: Path) -> bool:
    """符号链接、目录联接（mklink /J）。"""
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == 0xA0000003


def children(d: Path) -> list[Path]:
    try:
        with os.scandir(d) as it:
            return sorted(Path(e.path) for e in it)
    except OSError:
        return []


def walk(p: Path) -> Iterator[Path]:
    """里面的每个文件（链接本身算一个，不跟着走进去）。"""
    if p.is_dir() and not is_link(p):
        for c in children(p):
            yield from walk(c)
    elif os.path.lexists(p):
        yield p


def size_of(paths: list[Path]) -> int:
    n = 0
    for f in paths:
        try:
            n += os.lstat(f).st_size
        except OSError:
            pass
    return n


def _unlink(p: Path) -> None:
    try:
        os.unlink(p)
    except PermissionError:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)            # 只读的文件：去掉只读再删
        os.unlink(p)


def remove(p: Path) -> list[Path]:
    """删掉一个文件 / 整个文件夹（里面的链接只删链接本身）。返回没删掉的。"""
    if not os.path.lexists(p):
        return []
    try:
        if is_link(p):
            try:
                os.unlink(p)
            except OSError:
                os.rmdir(p)
            return []
        if not p.is_dir():
            _unlink(p)
            return []
    except OSError:
        return [p]
    left: list[Path] = []
    for c in children(p):
        left += remove(c)
    if not left:
        try:
            os.rmdir(p)
        except OSError:
            left.append(p)
    return left


def rmdir_empty(d: Path) -> None:
    """空的才删（从里往外）。"""
    if not d.is_dir() or is_link(d):
        return
    for c in children(d):
        rmdir_empty(c)
    try:
        os.rmdir(d)
    except OSError:
        pass


def human(size: int) -> str:
    """按 1024 算，和 Windows 资源管理器一样（longniang_pcr/sizes.py 同样的写法；这个脚本不导入那个包）。"""
    kb, mb, gb = 1024, 1024 ** 2, 1024 ** 3
    return f"{size / gb:.1f} GB" if size >= gb else f"{size / mb:.1f} MB" if size >= 100 * kb else f"{size / kb:.0f} KB"


# ---------------------------------------------------------------- 要删哪几处
@dataclass
class Place:
    key: str                                       # program / runtime / env / temp
    title: str
    path: Path
    note: str = ""
    size: int = 0
    keep: list[Path] = field(default_factory=list)  # 程序文件夹里不是工具的文件：留着


def is_dev_copy(root: Path) -> bool:
    return any((Path(root) / p).exists() for p in ("tests", "开发记录.md", "longniang_pcr/train"))


def split_program(root: Path) -> tuple[list[Path], list[Path]]:
    """程序文件夹里的文件分两堆：(工具自己的, 别人的)。"""
    root = real(root)
    ours, others = [], []
    trees = tuple(t.lower() + "/" for t in OWN_TREES)
    globs = tuple(g.lower() for g in OWN_FILES)
    for f in walk(root):
        rel = f.relative_to(root).as_posix().lower()
        parts = rel.split("/")
        if rel in OWN_IF_SAYS:
            try:
                own = OWN_IF_SAYS[rel] in f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                own = False
        elif parts[0] == IMPORTS[0]:
            own = len(parts) > 1 and fnmatch.fnmatchcase(parts[1], IMPORTS[1])
        else:
            own = rel.startswith(trees) or any(fnmatch.fnmatchcase(rel, g) and g.count("/") == rel.count("/") for g in globs)
        (ours if own else others).append(f)
    return ours, others


def folders(environ: dict[str, str] | None = None) -> dict[str, Path]:
    e = os.environ if environ is None else environ
    base = Path(e.get("LOCALAPPDATA") or str(Path.home() / ".cache"))
    return {"runtime": Path(e.get("LNPCR_RUNTIME") or base / APP), "env": base / ENV, "temp": Path(e.get("LNPCR_TEMP") or tempfile.gettempdir()) / NET}


def refuse(root: Path) -> str:
    """不能卸的原因；能卸返回空。"""
    root = Path(root)
    if not (root / "tools" / "gui.py").is_file() or not (root / "longniang_pcr" / "__init__.py").is_file():
        return f"{root} 看着不像新龙娘pcr 的文件夹（里面没有 tools/gui.py）。可能的原因：文件被挪走了、没解压全。怎么办：打开这个文件夹看一眼，确定里面都是新龙娘pcr 的东西，再手动删掉。"
    if is_dev_copy(root):
        return "这一份是开发用的（里面有自测、开发记录和训练的代码），删了找不回来，不能卸载。"
    return ""


def plan(root: Path, environ: dict[str, str] | None = None) -> list[Place]:
    """现在有哪几处要删。"""
    root = Path(root)
    where = folders(environ)
    ours, others = split_program(root)
    out = [Place("program", "程序", root, "账号数据、成绩、运行记录都在里面", size_of(ours), others)]
    rt = where["runtime"]
    if os.path.lexists(rt) and (rt.name.lower() == APP or (rt / "deps_ok.json").is_file()):
        out.append(Place("runtime", "运行目录", rt, "PCRCalculator、模拟结果的缓存、界面的设置", size_of(list(walk(real(rt))))))
    if os.path.lexists(where["temp"]):
        out.append(Place("temp", "模拟程序的临时文件", where["temp"], "", size_of(list(walk(where["temp"])))))
    if os.path.lexists(where["env"]):
        out.append(Place("env", "Python 运行环境", where["env"], "", size_of(list(walk(real(where["env"]))))))
    return out


def real(p: Path) -> Path:
    """目录联接 / 链接：它指到的地方；不是链接就是它自己。"""
    try:
        return p.resolve() if is_link(p) else p
    except OSError:
        return p


def names(files: list[Path], root: Path, n: int = 4) -> str:
    tops = list(dict.fromkeys(f.relative_to(root).parts[0] for f in files))
    return "、".join(tops[:n]) + ("……" if len(tops) > n else "")


def report(root: Path, environ: dict[str, str] | None = None) -> dict[str, Any]:
    """界面上那个确认框要的：能不能卸、每一处在哪、多大。"""
    why = refuse(root)
    if why:
        return {"ok": False, "why": why}
    ps = plan(root, environ)
    lines = ["卸载会把新龙娘pcr 在这台电脑上的东西全删掉，删了找不回来：", ""]
    for p in ps:
        lines.append(f"· {p.title}（{human(p.size)}）{'：' + p.note if p.note else ''}")
        lines.append(f"{p.path}" + (f"（在 {real(p.path)}）" if is_link(p.path) else ""))       # 前面不留空格：路径长，折行时会多出一行空的
    lines += ["", f"一共 {human(sum(p.size for p in ps))}。游戏、模拟器、你自己装的 PCRCalculator 都不动。"]
    kept = ps[0].keep
    if kept:
        lines += ["", f"程序文件夹里有 {len(kept)} 个不是工具的文件，留着不删：{names(kept, real(Path(root)))}"]
    lines += ["", "开始以后这个窗口会关掉，在后台删；删完弹一个窗口告诉你。"]
    return {"ok": True, "why": "", "text": "\n".join(lines),
            "places": [{"key": p.key, "title": p.title, "path": str(p.path), "size": p.size, "keep": len(p.keep)} for p in ps]}


# ---------------------------------------------------------------- 第二步：等都退了再删
def _procs() -> Any:
    try:
        import psutil
        return psutil
    except Exception:  # noqa: BLE001 —— 没装上：只靠多试几轮
        return None


def ours_running(root: Path, rt: Path, ps: Any = None) -> list[Any]:
    """工具自己开的、还占着要删的文件的程序：模拟程序（exe 在运行目录里）、界面窗口的浏览器（命令行里带着我们那一份设置的位置）、
    界面和各项功能的 Python（命令行里是程序文件夹里的脚本）。正在删的这一个（命令行里有 --go）不算。"""
    ps = ps or _procs()
    if ps is None:
        return []
    inside = [str(x).lower().rstrip("\\/") + os.sep for x in {rt, real(rt)}]
    marks = [m + UI_BROWSER for m in inside] + [str(Path(root) / "tools").lower() + os.sep, str(Path(root) / "新龙娘pcr.exe").lower()]
    out = []
    for p in ps.process_iter(["pid", "exe", "cmdline"]):
        try:
            exe, cmd = str(p.info.get("exe") or "").lower(), " ".join(p.info.get("cmdline") or []).lower()
            if p.info["pid"] == os.getpid() or "uninstall.py --go" in cmd:
                continue
            if any(exe.startswith(d) for d in inside) or any(m in cmd or m == exe for m in marks):
                out.append(p)
        except Exception:  # noqa: BLE001 —— 刚退出的、看不了的：跳过
            continue
    return out


def wait_and_stop(root: Path, rt: Path, wait: float = EXIT_WAIT, ps: Any = None, sleep: Callable[[float], None] = time.sleep) -> int:
    """先等它们自己退（界面会先把模拟程序关好），等久了还在的才结束掉。返回结束了几个。"""
    if ps is None and _procs() is None:
        sleep(NO_PSUTIL_WAIT)
        return 0
    t = 0.0
    while t < wait:
        if not ours_running(root, rt, ps):
            return 0
        sleep(0.5)
        t += 0.5
    n = 0
    for p in ours_running(root, rt, ps):
        try:
            p.kill()
            n += 1
        except Exception:  # noqa: BLE001
            pass
    sleep(1.0)
    return n


def wipe_program(root: Path) -> tuple[list[Path], list[Path]]:
    """删程序文件夹里工具自己的文件，再把空了的文件夹去掉。返回 (没删掉的, 留着的别人的文件)。"""
    ours, others = split_program(root)
    left: list[Path] = []
    for f in ours:
        left += remove(f)
    base = real(root)
    for d in [base / t for t in OWN_TREES] + [d for d in children(base / IMPORTS[0]) if fnmatch.fnmatchcase(d.name.lower(), IMPORTS[1])]:
        rmdir_empty(d)
    for t in OWN_TOPS:                             # 里面还有别人的东西就删不掉，留着
        try:
            os.rmdir(base / t)
        except OSError:
            pass
    try:
        os.rmdir(base)                             # 空了才删得掉
        if base != root and is_link(root):
            remove(root)
        if root.parent.name.lower() == root.name.lower():
            os.rmdir(root.parent)                  # 右键「全部解压缩」会套两层同名的文件夹：外面那层也空了就一起去掉
    except OSError:
        pass
    return left, others


def wipe_place(p: Path) -> list[Path]:
    """整个文件夹都删；是目录联接的，先删那边的内容，再删联接。"""
    there = real(p)
    left = remove(there)
    if there != p and not left:
        left += remove(p)
    return left


def again(job: Callable[[], list[Path]], rounds: int = ROUNDS, sleep: Callable[[float], None] = time.sleep) -> list[Path]:
    """删；还有没删掉的（刚退出的程序还占着）就等一会儿再试。"""
    left: list[Path] = []
    for i in range(rounds):
        left = job()
        if not left:
            break
        if i < rounds - 1:
            sleep(ROUND_WAIT)
    return left


def tell(text: str) -> None:
    """弹一个窗口（在最前面），等玩家点「确定」；没人点的话过 TELL_MAX 秒自己关（后面还有运行环境要删，不能一直等）。不是 Windows 就打印出来。"""
    try:
        import ctypes

        user32, title, style = ctypes.windll.user32, f"{NAME} · 卸载", MB_ICON_INFO | MB_TOP     # type: ignore[attr-defined]
        try:
            user32.MessageBoxTimeoutW(0, text, title, style, 0, int(TELL_MAX * 1000))
        except AttributeError:                       # 系统没有带限时的那一个
            user32.MessageBoxW(0, text, title, style)
    except Exception:  # noqa: BLE001
        print(text)


def env_command(env: Path) -> tuple[str, dict[str, str]]:
    """最后删运行环境的那条命令（自己跑在里面，删不了自己）：等这个 Python 退了再删，没删干净就打开那个文件夹。
    位置放在环境变量里、用 !名字! 取（/v:on），不拼进命令，免得路径里的字符被 cmd 当成别的意思。"""
    there = real(env)
    line = ('for /l %i in (1,1,30) do @if exist "!LNPCR_DEL!" (rmdir /s /q "!LNPCR_DEL!" 2>nul & if exist "!LNPCR_DEL!" ping -n 2 127.0.0.1 >nul)'
            ' & if not exist "!LNPCR_DEL!" rmdir "!LNPCR_LINK!" 2>nul'
            ' & if exist "!LNPCR_DEL!" start "" explorer.exe "!LNPCR_DEL!"')
    return f'cmd.exe /d /v:on /s /c "{line}"', {"LNPCR_DEL": str(there), "LNPCR_LINK": str(env)}


def _hidden() -> dict[str, Any]:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), "close_fds": True,
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


def go(job: dict[str, Any], show: Callable[[str], None] = tell, popen: Any = subprocess.Popen, ps: Any = None,
       sleep: Callable[[float], None] = time.sleep) -> int:
    """真的删。job：{root, runtime, env, temp}，各在哪。"""
    root, rt, env, temp = (Path(job[k]) for k in ("root", "runtime", "env", "temp"))
    why = refuse(root)
    if why:
        show("没有卸载，什么都没动。\n\n" + why)
        return 1
    todo = plan(root, {"LOCALAPPDATA": str(env.parent), "LNPCR_RUNTIME": str(rt), "LNPCR_TEMP": str(temp.parent.parent)})
    wait_and_stop(root, rt, ps=ps, sleep=sleep)
    done, stuck, kept = [], [], []
    for p in todo:
        if p.key == "env":
            continue
        if p.key == "program":
            others: list[Path] = []
            base = real(root)

            def once() -> list[Path]:
                nonlocal others
                left_now, others = wipe_program(root)
                return left_now
            left = again(once, sleep=sleep)
            if others:
                kept.append(f"{root}\n   里面 {len(others)} 个不是工具的文件：{names(others, base)}")
        else:
            left = again(lambda p=p: wipe_place(p.path), sleep=sleep)
        if left:
            stuck.append(f"{p.title}：{p.path}\n   还剩 {len(left)} 个，比如 {left[0].name}")
        else:
            done.append(f"{p.title}（{human(p.size)}）")
    e = next((p for p in todo if p.key == "env"), None)
    lines = ["新龙娘pcr 卸载好了。" if not stuck else "新龙娘pcr 卸载了，有几样没删成。"]
    if done:
        lines += ["", "删掉了："] + [f" · {x}" for x in done]
    if stuck:
        lines += ["", "没删成（正被别的程序开着）。重启电脑以后手动删掉就行："] + [f" · {x}" for x in stuck]
    if kept:
        lines += ["", "留着没动："] + [f" · {x}" for x in kept]
    if e is not None:
        lines += ["", f"点「确定」以后（没人点就过 3 分钟）删最后一样：Python 运行环境（{human(e.size)}），要几秒到十几秒。没删干净的话会自动打开那个文件夹，手动删掉就行。"]
    show("\n".join(lines))
    if e is not None:
        cmd, extra = env_command(e.path)
        popen(cmd, cwd=tempfile.gettempdir(), env=dict(os.environ, **extra), **_hidden())      # noqa: S603
    return 1 if stuck else 0


def start(root: Path, python: str = sys.executable, popen: Any = subprocess.Popen, environ: dict[str, str] | None = None) -> tuple[bool, str]:
    """另起一个没有窗口的 Python 去删（界面接着就退出）。返回（起来了没有, 没起来的原因）。"""
    why = refuse(root)
    if why:
        return False, why
    where = folders(environ)
    job = {"root": str(root), **{k: str(v) for k, v in where.items()}}
    exe = Path(python)
    if exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}      # 不往要删的文件夹里写 .pyc（PYTHONPYCACHEPREFIX 指着那里）
    try:                                           # -I -B：只用自带的库和装好的包，不写 .pyc；工作目录放在外面，不占着程序文件夹
        popen([str(exe), "-I", "-B", str(Path(root) / "tools" / "uninstall.py"), "--go", json.dumps(job, ensure_ascii=True)],
              cwd=tempfile.gettempdir(), env=env, **_hidden())      # noqa: S603
    except OSError as e:
        return False, (f"没能开始卸载。可能的原因：运行环境里的 Python 被杀毒软件删了、拦了。怎么办：关掉新龙娘pcr，手动删掉程序文件夹和 "
                       f"%LOCALAPPDATA%\\xinlongniang-pcr、%LOCALAPPDATA%\\longniang-pcr 这两个文件夹。（原文：{e}）")
    return True, ""


def main(argv: list[str]) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 —— 没有窗口的 Python（pythonw）没有输出
            pass
    if len(argv) == 2 and argv[0] == "--go":
        try:
            return go(json.loads(argv[1]))
        except Exception as e:  # noqa: BLE001 —— 没有窗口，出错要说出来
            tell("卸载到一半出错了。\n\n可能的原因：有程序正占着里面的文件，或者杀毒软件拦了。\n"
                 "怎么办：再打开一次新龙娘pcr 点「卸载」；打不开的话手动删掉程序文件夹和\n"
                 f"%LOCALAPPDATA%\\xinlongniang-pcr、%LOCALAPPDATA%\\longniang-pcr 这两个文件夹。\n\n（排查用：{type(e).__name__}: {e}）")
            return 1
    r = report(ROOT)
    if not r["ok"]:
        print("  × " + r["why"])
        return 1
    print("\n" + r["text"] + "\n")
    try:
        if input("  确定卸载吗？ [y/N] ").strip().lower() not in ("y", "yes", "是", "确定"):
            print("  没有卸载，什么都没动。")
            return 0
    except (EOFError, KeyboardInterrupt):
        print("  没有卸载，什么都没动。")
        return 0
    ok, why = start(ROOT)
    print("  开始了，删完会弹一个窗口。这个窗口可以关了。" if ok else "  × " + why)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
