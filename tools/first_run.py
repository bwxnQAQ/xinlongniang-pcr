"""首次设置：第一次用的时候做一遍。照龙娘pcr V1.14 的 first_run.py 做的（2026-12-02 用户定：并进首次设置）。

  [1/5] 运行环境：项目放在带中文的文件夹里读写图片行不行、读字的组件在不在
  [2/5] MuMu：连得上、分辨率 1920×1080、截得到图、触摸接口能用；顺便看认不认得现在的画面、整张图找字读不读得回字
  [3/5] 挂机要用的：运行期间不让电脑睡眠、右下角的通知
  [4/5] 游戏里要你自己改的一项设置：黎明界迷宫的「角色加入动画」设成「不播放」（工具不去碰游戏的设置）
  [5/5] 扫描角色和练度（问一句再扫）

PCRCalculator 的模拟程序不在这里下：界面一打开就会问（首次下载），它准备好了这一项才点得了（扫描要用它的国服数据）。
前四步不点游戏。做完在 data/learned/first_run.json 记一笔，界面上就不再显示这一项（「恢复初始状态」会把这一笔也清掉）。
命令行：python tools/first_run.py [--skip 不做，只记一笔「已经弄好了」] [--no-scan 不问要不要扫描]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, reasons  # noqa: E402
from longniang_pcr.ops import afk as AFK, imgio, ocr  # noqa: E402
from longniang_pcr.ops.device.device import Device, DeviceError, GameUnclear  # noqa: E402
from longniang_pcr.ops.vision.pages import PageBook, to_norm  # noqa: E402
from longniang_pcr.ui import console, notify as NT  # noqa: E402
from longniang_pcr.ui.runlog import RunLog  # noqa: E402

WANT_SIZE = (1920, 1080)
FLAG = Path("data") / "learned" / "first_run.json"
# 游戏里要玩家自己改的一项设置（工具不去碰游戏的设置）
JOIN_ANIM_TIP = ("游戏里有一项设置请你自己改一下（只用改一次，游戏会记住）：",
                 "  黎明界迷宫的「角色加入动画」设成「不播放」——进到迷宫的地图以后，点右上角的「菜单」→「设定」→ 选「不播放」→「关闭」。",
                 "  开着的话每加入一名角色都要多播一段动画，既慢，那段画面工具也不一定认得出来。")


def flag_path(root: Path | None = None) -> Path:
    return (root or paths.PROJECT_ROOT) / FLAG


def done(root: Path | None = None) -> bool:
    """做过首次设置（或者点过「不用了」）没有。"""
    try:
        return bool(json.loads(flag_path(root).read_text(encoding="utf-8")).get("done"))
    except Exception:  # noqa: BLE001
        return False


def mark_done(checks: dict[str, Any], how: str = "ran", root: Path | None = None) -> None:
    p = flag_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"done": True, "when": time.strftime("%Y-%m-%d %H:%M:%S"), "how": how, "checks": checks},
                            ensure_ascii=False, indent=1), encoding="utf-8")


def _why(say: Any, tag: str) -> None:
    """接在一条「×」下面：可能的原因、怎么办（reasons.py 里那个标签的）。"""
    for line in reasons.lines(reasons.Told("", tag)):
        say("        " + line)


def check_env(say: Any, work: Path) -> dict[str, Any]:
    """① 运行环境：项目放在带中文的文件夹里读写图片行不行、读字的组件在不在。"""
    out: dict[str, Any] = {}
    try:
        f = work / "中文路径测试.png"
        img = np.full((40, 60, 3), 200, np.uint8)
        imgio.imwrite(f, img)
        back = imgio.imread(f)
        out["path"] = back is not None and back.shape == img.shape
    except Exception as e:  # noqa: BLE001
        out["path"], out["path_err"] = False, f"{type(e).__name__}: {e}"
    say("      " + ("✓ 项目文件夹（路径里有中文）读写图片正常。" if out["path"] else "× 在项目文件夹里读写图片出错了。"))
    if not out["path"]:
        say("        可能的原因：文件夹的路径太长、有特殊符号；杀毒软件不让写；硬盘满了。")
        say("        怎么办：把整个文件夹挪到路径短一点、没有特殊符号的地方，加进杀毒软件的信任区，再试一次。")
        say(f"        （排查用：{out.get('path_err', '读回来的图不对')}）")
    out["ocr"] = ocr.available()
    old = ocr.old_reader() if out["ocr"] else []
    if old:                                      # 能用，可是旧版的：字库里没有几个角色名字里的字
        out["ocr_old"] = ocr.missing_chars()
        for line in old:
            say("      " + line)
        return out
    say("      " + ("✓ 读字的组件（OCR）可用。" if out["ocr"] else "× 读字的组件没装好：认不了角色和敌人的名字。"))
    if not out["ocr"]:
        _why(say, "no_ocr")
        say(f"        （排查用：{ocr.why_missing()}）")
    return out


def check_device(say: Any, log: RunLog) -> tuple[dict[str, Any], Any]:
    """② MuMu：连得上、分辨率对、截得到图、点得了。返回（结果, 截到的图）。"""
    out: dict[str, Any] = {"connected": False}
    try:
        dev = Device.open(log)
    except GameUnclear as e:
        say(f"      × {e}。")
        return out, None
    except DeviceError as e:
        say(f"      × 连不上模拟器：{e}。")
        for line in reasons.lines(e):
            say("        " + line)
        say("        弄好以后再点一次「开始首次设置」。MuMu 的设置里要开着「ADB 调试 / 开发者选项里的 USB 调试」。")
        return out, None
    img = None
    try:
        out["connected"] = True
        info = dev.describe()
        w, h = dev.size
        out.update(size=[w, h], screenshot=info.get("screenshot"), touch=info.get("touch"))
        say(f"      ✓ 连上了：{info.get('serial')}，截图用{info.get('screenshot')}，触摸用{info.get('touch')}，游戏是{info.get('server')}。")
        out["size_ok"] = (w, h) == WANT_SIZE
        say("      " + (f"✓ 分辨率 {w}×{h}。" if out["size_ok"] else
                        f"× 分辨率是 {w}×{h}，要 {WANT_SIZE[0]}×{WANT_SIZE[1]}：MuMu 右上角菜单 → 设置中心 → 显示 → 选 1920×1080（平板版 / 自定义都行），重启模拟器。"))
        img = dev.screenshot()
        out["shot_ok"] = img is not None and float(np.asarray(img).std()) > 2.0
        say("      " + ("✓ 截得到画面。" if out["shot_ok"] else "× 截到的画面是一片纯色：模拟器是不是最小化了、或者还在启动？把它打开放着再试。"))
        out["touch_ok"] = bool(getattr(dev, "can_touch", False))
        say("      " + ("✓ 触摸接口可用。" if out["touch_ok"] else "× 没有能用的触摸接口：工具点不了游戏。"))
        if not out["touch_ok"]:
            _why(say, "no_touch")
        if out["shot_ok"]:
            log.shot(img, "first_run", png=True)
    finally:
        dev.close()
    return out, img


def check_reading(say: Any, img: Any) -> dict[str, Any]:
    """②（续）认不认得出现在的画面、整张图找字读不读得回字（挂机时自己走回迷宫、读战利品的名字靠它）。只是告诉你一声，不算不通过。"""
    out: dict[str, Any] = {}
    if img is None:
        return out
    try:
        res = PageBook(paths.PROJECT_ROOT / "assets" / "pages").recognize(img)
        out["page"] = res.page if res.known else None
        say("      " + (f"✓ 现在的画面认得：{res.name}。" if res.known else "· 现在的画面不是黎明界迷宫里的页面（没关系，只是告诉你一声）。"))
    except Exception as e:  # noqa: BLE001
        out["page_err"] = f"{type(e).__name__}: {e}"
    if ocr.available():
        items = ocr.read_items_or_none(to_norm(img))
        note = ocr.items_problem()
        out["items"], out["items_note"] = (len(items) if items is not None else None), note
        if items:
            say(f"      ✓ 整张图找字：读到 {len(items)} 段（比如「{items[0][0][:12]}」）。")
        elif note:
            say("      × 整张图找字没读成。走格子、打战斗不受影响；挂机时「换日 / 掉线以后自己走回迷宫」和「读战利品清单上的名字」会受影响。")
            _why(say, "no_ocr")
            say(f"        （排查用：{note}）")
        else:
            say("      · 整张图找字：这个画面上一段字都没读到（画面上本来没字的话是正常的）。")
    return out


def check_afk(say: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """③ 挂机要用的：运行期间不让电脑睡眠、右下角的通知。"""
    out: dict[str, Any] = {}
    out["keep_awake"] = AFK.keep_awake(True)
    AFK.keep_awake(False)
    say("      " + ("✓ 运行期间不让电脑自己睡眠：管用（屏幕照样可以关）。" if out["keep_awake"] else
                    "× 不让电脑睡眠在这台电脑上不管用（可能是电源设置由管理员或者别的软件管着）：挂机前自己把 Windows 的「睡眠」改成「从不」。"))
    out["toast"] = NT.toast("新龙娘pcr · 首次设置", "这是一条测试通知：看到它，说明跑完 / 停下的时候你能收到。") if bool(cfg.get("notify", True)) else None
    say("      " + ("· 通知在设置里关着（notify: false），没有发。" if out["toast"] is None else
                    "✓ 右下角发了一条测试通知。没看到的话，多半是 Windows 的「请勿打扰」开着——不影响别的，只是跑完没有提醒。" if out["toast"] else
                    "× 通知没发出去（可能是 Windows 的通知关着：设置 → 系统 → 通知）。不影响别的，只是跑完没有提醒。"))
    return out


def passed(checks: dict[str, Any]) -> bool:
    """前三步过没过：中文路径、连得上、分辨率、截得到图、点得了。读字和通知只提醒，不算不过。"""
    d = checks.get("device") or {}
    return bool((checks.get("env") or {}).get("path") and d.get("connected") and d.get("size_ok") and d.get("shot_ok") and d.get("touch_ok"))


def main() -> int:
    console.setup()
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", action="store_true", help="不做，只记一笔「已经弄好了」，界面上不再显示这一项")
    ap.add_argument("--no-scan", action="store_true", help="不问要不要扫描角色")
    args = ap.parse_args()
    if args.skip:
        mark_done({}, "skipped")
        print("\n  好，记下了：首次设置不再显示。以后想做一遍：python tools/first_run.py。")
        return 0
    cfg = config.load()
    log = RunLog("first_run")
    say = log.say
    checks: dict[str, Any] = {}
    say("")
    say("  首次设置：看一遍运行环境、MuMu、挂机要用的几样行不行，提醒你改游戏里的一项设置，最后扫描一次角色和练度。前四步不点游戏，一分钟左右。")
    say("")
    say("  [1/5] 运行环境")
    checks["env"] = check_env(say, log.dir)
    say("  [2/5] MuMu（要开着，游戏开不开都行）")
    checks["device"], img = check_device(say, log)
    checks["reading"] = check_reading(say, img)
    say("  [3/5] 挂机要用的")
    checks["afk"] = check_afk(say, cfg)
    good = passed(checks)
    log.event("first_run", ok=good, **checks)
    say("")
    if not good:
        say("  ! 上面带 × 的要先弄好（每一条后面写了怎么改），弄好以后再点一次「开始首次设置」。这一次先不记「做完了」。")
        say(f"  记录在：{log.dir}")
        log.close()
        return 1
    say("  ✓ 前三步都行。" + ("" if checks["env"].get("ocr") else "（读字的组件没装好那一条，建议先处理。）"))
    say("")
    say("  [4/5] 游戏里的设置")
    for line in JOIN_ANIM_TIP:
        say("  " + line)
    say("")
    say("  [5/5] 扫描角色和练度：把账号里的角色和练度读一遍，写成账号数据（模拟要靠它；三百多个角色大约半个小时，中途可以停，下次接着扫）。")
    say("        星级、专武一个个读；技能等级按角色等级算，装备每个品级看第一个角色的、同品级的都按它算。")
    say("        以后抽到新角色、练了角色，在「扫描角色和练度」那一栏点「完整扫描」再来一次（有好几个游戏账号的，在那一栏建好几个练度）。")
    if not args.no_scan:
        if console.yes("  现在扫描吗？要先把游戏停在「角色」列表（角色一览），或者某个角色的强化页。", True):
            log.close()
            mark_done(checks)                        # 前四步已经过了：先记上，扫描中途停了也不用从头来
            import scan as SC

            code = SC.main()
            print("\n  首次设置做完了。" + ("" if code == 0 else "扫描没做完：之后在「扫描角色和练度」那一栏点「继续扫描」，从停下的地方接着扫。"), flush=True)
            return 0
        say("  好，这一次不扫。之后把游戏停到「角色」列表，在「扫描角色和练度」那一栏点「完整扫描」。")
    mark_done(checks)
    say("  首次设置做完了，界面上不再显示这一项。")
    say(f"  记录在：{log.dir}")
    log.close()
    return 0


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)
