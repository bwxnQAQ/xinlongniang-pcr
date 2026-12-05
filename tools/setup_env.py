"""装依赖：新龙娘pcr.exe 第一次准备运行环境、或者发现依赖不全时，用运行环境里的 python 跑这个。只用标准库（依赖还没装的时候也能跑）。

要装的：numpy、opencv-python（看图）、psutil（找 MuMu）、rapidocr + onnxruntime（读字）。
都装进 %LOCALAPPDATA%\\longniang-pcr\\venv，不动电脑上别的 Python。装好以后在 %LOCALAPPDATA%\\xinlongniang-pcr\\deps_ok.json
记一笔（要装的清单），exe 看到这一笔、而且清单没变，就直接打开界面，不再检查。

命令行：python tools/setup_env.py          检查，缺什么装什么
        python tools/setup_env.py --check  只检查（全了返回 0，缺了返回 1），不装
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

# （import 时的名字, pip 里的名字）。改了这张表，deps_ok.json 里记的就对不上了，exe 会重新跑一遍这个脚本。
NEEDED = [("numpy", "numpy"), ("cv2", "opencv-python"), ("psutil", "psutil"), ("onnxruntime", "onnxruntime"), ("rapidocr", "rapidocr")]
MARK = "deps_ok.json"


def app_dir() -> Path:
    """新龙娘pcr 自己的运行目录（记「依赖装好了」那一笔的地方）。"""
    base = os.environ.get("LNPCR_RUNTIME") or os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")), "xinlongniang-pcr")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:  # noqa: BLE001
        return False


def missing() -> list[str]:
    importlib.invalidate_caches()
    return [pkg for mod, pkg in NEEDED if not has(mod)]


def pip_install(pkgs: list[str]) -> tuple[bool, str]:
    """有 uv 用 uv 装（快），没有用 pip。都走 Windows 设置里的代理（pip / uv 自己会读环境变量里的代理）。
    装的时候它说的话照样一行一行显示（也就记进了 setup.log），同时留下最后几十行，装不上时看是什么原因。返回 (装成了没有, 最后那几十行)。"""
    uv = os.environ.get("LNPCR_UV") or ""
    if uv and os.path.exists(uv):
        cmd = [uv, "pip", "install", "--python", sys.executable] + pkgs
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"] + pkgs
    tail: deque[str] = deque(maxlen=60)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="", flush=True)
            tail.append(line)
        return proc.wait() == 0, "".join(tail)
    except OSError as e:
        print(f"   安装命令没能运行：{e}", flush=True)
        return False, str(e)


def in_venv() -> bool:
    """是不是在独立的运行环境（venv）里。新龙娘pcr.exe 用 %LOCALAPPDATA%\\longniang-pcr\\venv 里的 python 跑这个脚本，正常都是。"""
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def venv_dir() -> Path:
    """运行环境的文件夹：新龙娘pcr.exe 建在 %LOCALAPPDATA%\\longniang-pcr\\venv（tools/launcher 的 mkPaths）。
    只照这个固定的位置说，不从这次用的 Python 往上推——推错了会叫人删掉不该删的文件夹。"""
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")) / "longniang-pcr" / "venv"


def where_text() -> list[str]:
    """排查用（装不上时记进 setup.log）：这次用的是哪个 Python、装到哪、是不是独立的运行环境，和会影响它的几个环境变量。"""
    out = [f"   这次用的 Python：{sys.executable}（{sys.version.split()[0]}）",
           f"   装到：{sys.prefix}" + ("（独立的运行环境）" if in_venv() else f"（不是独立的运行环境，就是 {getattr(sys, 'base_prefix', '')} 本身）")]
    for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "UV_PYTHON", "UV_SYSTEM_PYTHON"):
        if os.environ.get(k):
            out.append(f"   环境变量 {k} = {os.environ[k]}")
    return out


# uv 说「这个 Python 是 uv 自己管的、不许往里装」（2026-12-06 一位玩家遇到的）：照理装进的是运行环境（venv），它却被当成了 uv 管的那份 Python 本身。
MANAGED = ("externally managed", "managed by uv")


def write_mark() -> None:
    d = {"needed": [pkg for _mod, pkg in NEEDED], "python": sys.executable, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        (app_dir() / MARK).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        print(f"   （没记上「依赖装好了」：{e}。下次打开还会再检查一遍，不影响用）")


def ensure() -> bool:
    need = missing()
    if not need:
        write_mark()
        return True
    print(f" [3/3] 安装依赖：{'、'.join(need)}（需要联网，几分钟）", flush=True)
    _ok, said = pip_install(need)
    still = missing()
    if still:
        print("")
        print(f" 这些依赖没装上：{'、'.join(still)}")
        if any(k in said for k in MANAGED):
            print(" 不是网络问题：安装工具（uv）说要装进去的那个 Python 是它自己管的那一份、不许改——")
            print(" 照理应该装进新龙娘pcr 的运行环境（venv），可这一次用的 Python 没被当成运行环境。")
            print(f" 把这个文件夹删掉：{venv_dir()}")
            print(" 再双击一次“新龙娘pcr.exe”，会重新准备运行环境再装（要联网，几分钟）。这个文件夹和龙娘pcr 共用，删了以后两个工具下次打开都会自己重新准备。")
        else:
            print(" 多半是网络问题（连不上 PyPI）。检查网络（需要的话开着代理）以后，再双击一次“新龙娘pcr.exe”就会接着装。")
        print(" 排查用：")
        for line in where_text():
            print(line)
        return False
    write_mark()
    print(" 依赖装好了。")
    return True


def main(argv: list[str]) -> int:
    if "--check" in argv:
        need = missing()
        print("缺：" + "、".join(need) if need else "依赖都在。")
        return 1 if need else 0
    ok = ensure()
    if not ok and not os.environ.get("LNPCR_NO_PAUSE"):     # 新龙娘pcr.exe 叫的时候由它等（进度窗口里是等人关窗口），这里不等
        try:
            input(" 按回车关闭这个窗口……")
        except EOFError:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
