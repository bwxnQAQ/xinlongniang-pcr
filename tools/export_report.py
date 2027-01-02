"""导出排查包：出了问题的时候点一下，把排查要用的东西打成一个 zip，放在项目文件夹的「排查包」里。只读文件，不碰游戏。

装进去的：最近几局的记录（log.txt、events.jsonl）和截图——停下、拿不准时另存的那几张（PNG）先装，再装最近一局的最后几十张；
每场战斗的记录（logs/battles.jsonl 的最后一段）、设置、公会成绩、账号数据（扫描生成的），模拟程序自己的输出（最后一段），
还有一页环境信息（系统、Python、组件版本、模拟程序的版本和状态）。
不装的：头像库这类大文件；截图超过上限（默认 40 MB）就不再往里放。
注意：截图是游戏画面，上面看得到角色和玩家名字；环境信息里有项目文件夹的路径（带电脑的用户名）。发给别人之前知道一下。
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, reasons  # noqa: E402
from longniang_pcr.ui import console, runlog
from longniang_pcr import sizes as SZ  # noqa: E402

LAPS = 3                    # 装最近几局
LAST_SHOTS = 40             # 最近一局：最后这么多张截图都装
MAX_MB = 40.0               # 截图一共最多这么大（记录文件不算，它们压得很小）
STOP_PER_GROUP = 2          # 同一次停下连着存的一串（几乎一样）：只装头尾两张
SMALL_MB = 3.0              # data/learned 里比这个大的文件不装（头像库）
BATTLES_TAIL = 400_000      # battles.jsonl 只装最后这么多字节
OUT_DIR = "排查包"
SAMPLE_TAG = "_scan_sample_"                         # 扫描时留的样本截图（每张是不同的画面）
SAMPLE_ORDER = ("grey", "unread", "noue", "ue2", "notmax", "skills", "bare", "first")   # 样本按这个先后装：越靠前越要紧


def shots_of(lap: Path) -> list[Path]:
    return sorted((lap / "shots").glob("*.*")) if (lap / "shots").is_dir() else []


def stop_shots(lap: Path) -> list[Path]:
    """这一局里「为什么停下」的截图：停下、拿不准时另存的都是 PNG。连着存的一串（序号挨着）只留头尾，省地方。
    扫描留的样本也是 PNG，可每张是不同的画面，不算在这里（见 sample_shots）。"""
    out: list[Path] = []
    group: list[Path] = []
    last_no = None
    for p in shots_of(lap):
        if p.suffix.lower() != ".png" or SAMPLE_TAG in p.name:
            continue
        head = p.name.split("_", 1)[0]
        no = int(head) if head.isdigit() else None
        if group and not (no is not None and last_no is not None and no == last_no + 1):
            out.extend(group if len(group) <= STOP_PER_GROUP else [group[0], group[-1]])
            group = []
        group.append(p)
        last_no = no
    out.extend(group if len(group) <= STOP_PER_GROUP else [group[0], group[-1]])
    return out


def sample_shots(lap: Path) -> list[Path]:
    """扫描留的样本截图，全都要（一次扫描最多二十来张），按 SAMPLE_ORDER 排。
    以前当成「停下」的一串只装头尾：2026-12-05 一次扫描留了 14 张样本，排查包里只有第 1 张和第 14 张。"""
    def rank(p: Path) -> int:
        tag = p.name.split(SAMPLE_TAG, 1)[1].rsplit("_", 1)[0]
        return SAMPLE_ORDER.index(tag) if tag in SAMPLE_ORDER else len(SAMPLE_ORDER)
    return sorted((p for p in shots_of(lap) if SAMPLE_TAG in p.name), key=lambda p: (rank(p), p.name))


def ordered_shots(laps_newest_first: list[Path]) -> list[tuple[Path, Path]]:
    """要装的截图，按要紧的程度排好（额度从前往后给）：先是每一局里「为什么停下」的（最新的一局在前），再是最近一局的最后几十张，
    最后是扫描留的样本（最新的一局在前）。"""
    out: list[tuple[Path, Path]] = []
    seen: set[Path] = set()

    def take(lap: Path, shots: list[Path]) -> None:
        for p in shots:
            if p not in seen:
                seen.add(p)
                out.append((lap, p))

    for lap in laps_newest_first:
        take(lap, list(reversed(stop_shots(lap))))               # 离结束越近的越先装
    if laps_newest_first:
        take(laps_newest_first[0], list(reversed(shots_of(laps_newest_first[0])[-LAST_SHOTS:])))
    for lap in laps_newest_first:
        take(lap, sample_shots(lap))
    return out


def env_info(root: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "system": platform.platform(), "python": sys.version.split()[0],
                            "python_exe": sys.executable,         # 用的是不是工具自己装的那个 Python（双击 exe 打开的话在 longniang-pcr\\venv 里面）
                            "project": str(root), "path_has_non_ascii": not paths.is_ascii(root)}
    try:
        import longniang_pcr

        info["version"] = str(getattr(longniang_pcr, "__version__", ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib import metadata

        for pkg in ("numpy", "opencv-python", "opencv-python-headless", "rapidocr", "rapidocr-onnxruntime", "onnxruntime"):
            try:
                info.setdefault("packages", {})[pkg] = metadata.version(pkg)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    try:                                             # 模拟程序在哪、什么版本、现在什么状态
        from longniang_pcr.sim import install

        cfg = config.load()
        where = install.server_dir(cfg)
        state = {}
        try:
            state = json.loads((paths.runtime_dir() / "sim_server.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        info["sim"] = {"server_dir": where, "version": install.version_of(where), "state": state.get("state", ""),
                       "reason": state.get("reason", ""), "cn_version": state.get("cn_version", "")}
        info["sim"]["files"] = install.describe()         # 装好的记录和 versions 里每一份现在什么样（模拟程序「没了」时看少的是哪样）
    except Exception:  # noqa: BLE001
        pass
    try:                                             # MuMu 装在哪、哪一版、有哪些实例和接口文件（2026-12-30：有人更新 MuMu 以后连不上接口）
        from longniang_pcr.ops.device import mumu

        installs, _clues = mumu.find_installs()
        info["mumu"] = [{"root": str(i.root), "version": i.version, "from": sorted(set(i.sources)), "vms": i.vms,
                         "dlls": [str(d.relative_to(i.root)) for d in i.dlls], "cli": [str(c.relative_to(i.root)) for c in i.cli]} for i in installs]
    except Exception:  # noqa: BLE001
        pass
    try:                                             # 模拟结果缓存多大、缓存和项目所在的盘还剩多少（2026-12-27：有玩家 C 盘被缓存吃掉几十 G、盘满了开不了局）
        from longniang_pcr.sim import cache as CA

        info["cache"] = CA.disk_report(paths.runtime_dir() / "sim_cache.sqlite")
        info["project_disk"] = {"drive": CA.drive_name(root), "free": CA.free_bytes(root)}
    except Exception:  # noqa: BLE001
        pass
    try:                                             # 代码有没有被动过：记最新改动的那个文件和时间
        files = [p for d in ("longniang_pcr", "tools") for p in (root / d).rglob("*.py") if "dev" not in p.parts]
        newest = max(files, key=lambda p: p.stat().st_mtime)
        info["code"] = {"files": len(files), "newest": str(newest.relative_to(root)),
                        "newest_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(newest.stat().st_mtime))}
    except Exception:  # noqa: BLE001
        pass
    return info


def build(root: Path | None = None, out: Path | None = None, laps: int = LAPS, max_mb: float = MAX_MB,
          say: Callable[[str], None] = print) -> Path:
    """打包，返回 zip 的路径。"""
    root = Path(root or paths.PROJECT_ROOT)
    out_dir = Path(out or root / OUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"新龙娘pcr_排查包_{time.strftime('%Y%m%d-%H%M%S')}.zip"
    budget = max_mb * 1024 * 1024
    used, skipped, counts = 0.0, 0, {"laps": 0, "shots": 0}
    lap_dirs = runlog.lap_dirs(runlog.project_laps(root))[-laps:] if laps > 0 else []
    newest_first = list(reversed(lap_dirs))
    big: list[str] = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        def add(p: Path, arc: str) -> None:
            try:
                z.write(p, arc)
            except OSError:
                pass

        for lap in newest_first:
            counts["laps"] += 1
            for name in ("log.txt", "events.jsonl"):
                if (lap / name).is_file():
                    add(lap / name, f"laps/{lap.name}/{name}")
        for lap, shot in ordered_shots(newest_first):
            try:
                size = shot.stat().st_size
            except OSError:
                continue
            if used + size > budget:
                skipped += 1
                continue
            add(shot, f"laps/{lap.name}/shots/{shot.name}")
            used += size
            counts["shots"] += 1
        for name in ("sim_server.log", "sim_server.1.log", "sim_server.2.log", "模拟安装.log", "窗口.log"):
            f = root / "logs" / name
            if f.is_file():
                try:
                    z.writestr(name, f.read_bytes()[-BATTLES_TAIL:])
                except OSError:
                    pass
        battles = root / "logs" / "battles.jsonl"
        if battles.is_file():
            try:
                data = battles.read_bytes()[-BATTLES_TAIL:]
                z.writestr("battles.jsonl", data[data.find(b"\n") + 1:] if len(data) == BATTLES_TAIL else data)
            except OSError:
                pass
        for rel in ("config/settings.json", "logs/soak.json"):
            if (root / rel).is_file():
                add(root / rel, rel)
        for f in sorted((root / "data").glob("account*.json")) if (root / "data").is_dir() else []:     # 每个练度的账号数据和练度名单（上一份不装）
            if f.is_file() and ".上一份" not in f.name:
                add(f, f"data/{f.name}")
        for f in sorted((root / "logs" / "scan_progress").glob("*.json")) if (root / "logs" / "scan_progress").is_dir() else []:
            add(f, f"scan_progress/{f.name}")              # 扫到一半停下的进度（继续扫描用）
        learned = root / "data" / "learned"
        for p in sorted(learned.glob("*.json")) if learned.is_dir() else []:
            if p.stat().st_size <= SMALL_MB * 1024 * 1024:
                add(p, f"learned/{p.name}")
            else:
                big.append(f"{p.name}（{SZ.mb(p.stat().st_size, 1)} MB，没装）")
        info = env_info(root)
        info.update(laps=[lap.name for lap in lap_dirs], shots=counts["shots"], shots_skipped=skipped, big_files=big)
        z.writestr("环境信息.json", json.dumps(info, ensure_ascii=False, indent=1))
    say(f"    装了最近 {counts['laps']} 局的记录、{counts['shots']} 张截图" + (f"（另有 {skipped} 张因为超过 {max_mb:g} MB 没装）" if skipped else "")
        + "，还有战斗记录、设置、公会成绩和环境信息。")
    return target


def main() -> int:
    console.setup()
    print("")
    print("  导出排查包：把最近几局的记录、关键截图、设置和环境信息打成一个 zip。只读文件，不碰游戏。")
    try:
        target = build()
    except Exception as e:  # noqa: BLE001
        print("  × " + reasons.of_error("没打成", e))
        return 1
    print(f"  ✓ 打好了：{target}（{SZ.mb(target.stat().st_size, 1)} MB）")
    print("  提醒：里面有游戏截图（看得到角色和玩家名字）和项目文件夹的路径，发给别人之前知道一下。")
    try:
        os.startfile(str(target.parent))             # noqa: S606  打开那个文件夹，方便拿文件（只在 Windows 上有）
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)
