"""功能清单：界面上有哪些功能、各自跑哪个脚本。功能用名字，不用数字编号；只在这里定义一次。

测试用的那一栏不在这里：它的清单在 tools/dev/test_items.py。正式版不带 tools/dev 这个文件夹，那一栏就自然没有了。
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from longniang_pcr.maze.options import RunOptions  # noqa: E402

TEST_ITEMS = Path("tools") / "dev" / "test_items.py"


@dataclass(frozen=True)
class Feature:
    key: str                         # 名字：界面、命令行、日志里都用它
    title: str                       # 按钮上的字
    desc: str                        # 一句说明
    script: str                      # 跑哪个脚本（相对项目文件夹）
    args: tuple[str, ...] = ()
    group: str = "other"             # main（最上面那一栏）/ scan（「扫描角色和练度」）/ other（「其他」）/ test（「测试」）/ hidden（不出按钮，界面自己调）
    confirm: str = ""                # 点之前要玩家确认的话；空着 = 不问
    sim: bool = True                 # 要不要模拟程序：要的话模拟程序没准备好（没下载、在准备、在热身、没接上）时不能开
    anytime: bool = False            # 模拟程序什么样都能开（没下载、在下载、在准备、在热身）：导出排查包——模拟程序出问题时正要用它


MAZE = Feature("maze", "黎明界迷宫", "照排队表一局一局打；不勾「使用门票」只打一局，走到最终首领跟前停下",
               "tools/maze.py", group="main")
# 「扫描角色和练度」那一栏（2026-12-06 用户定：单独一栏，放在「统计」上面；完整扫描、继续扫描、各项单独扫）。
# 写进那一栏上面选中的练度（多账号一个账号一份，见 longniang_pcr/account/profiles.py）。说明是按钮上悬停时出的提示
SCANS: list[Feature] = [
    Feature("scan", "完整扫描", "从头扫四项：角色练度、公主骑士强化、★5 特别装备、阿尔法强化（三百个角色大约半小时）。"
            "游戏先停在「角色」列表或者某个角色的强化页", "tools/scan.py", group="scan"),
    Feature("scan_continue", "继续扫描", "上一次扫到一半停下了：从停下的地方接着扫，读过的不重读、写好的不重写", "tools/scan.py",
            args=("--continue",), group="scan"),
    Feature("scan_units", "角色练度", "只扫角色练度（等级、品级、好感度、星级、专武；技能按等级、装备按同品级），别的三项不动。"
            "游戏先停在「角色」列表或者某个角色的强化页", "tools/scan.py", args=("--units",), group="scan"),
    # 2027-01-02 用户要的：只扫停着的这一个角色。每次国服更新以后第一次点，页面先弹窗（停在哪、品级和装备要不要用于所有角色），
    # 选「用于所有角色」跑的是下面那一项（它自己没有按钮）；之后再点直接扫、只更新这一个（见 gui.Launcher.one_ask、app.js 的 oneKey）
    Feature("scan_one", "单个角色练度", "只扫游戏上停着的这一个角色（等级、品级、好感度、星级、专武、四个技能、六格装备都读），别的角色不动。"
            "游戏先停在这个角色的强化页。每次国服更新以后第一次点会问：要不要把它的品级和装备用于所有角色", "tools/scan.py",
            args=("--one",), group="scan"),
    Feature("scan_one_all", "单个角色练度（品级和装备用于所有角色）", "扫游戏上停着的这一个角色，再把它的品级和六格装备用于账号里所有角色", "tools/scan.py",
            args=("--one", "--for-all"), group="scan"),
    Feature("scan_knight", "公主骑士强化", "只读公主骑士强化（属性等级、属性技能、大师技能、职能精通），别的不动。游戏先停在某个角色的强化页",
            "tools/scan.py", args=("--knight",), group="scan"),
    Feature("scan_ex5", "特别装备", "只读仓库里的 ★5 特别装备，别的不动。游戏先停在底下有导航栏的页面", "tools/scan.py", args=("--ex5",), group="scan"),
    Feature("scan_alpha", "阿尔法强化", "只读黎明界的阿尔法强化，别的不动。游戏先停在底下有导航栏的页面", "tools/scan.py", args=("--alpha",),
            group="scan"),
]
OTHERS: list[Feature] = [                       # 「其他」那一栏只有按钮，不带说明
    Feature("export", "导出排查包", "", "tools/export_report.py", sim=False, anytime=True),   # 2026-12-06：没下载模拟程序时也要能导
    Feature("reset", "恢复初始状态", "", "tools/reset.py", sim=False,
            confirm="恢复初始状态会删掉这台电脑上工具自己存的东西：界面记住的选择、运行记录和截图、边打边学的头像、扫描写的账号数据（所有练度）、公会成绩。\n\n"
                    "游戏、模拟器、PCRCalculator 和这个项目的代码都不动。删了就找不回来，确定吗？"),
    # 2026-12-28 用户要的：一键卸载。页面上点了先列出要删哪几处、多大（/api/uninstall），确认以后界面退出、由另一个 Python 去删，
    # 不当成普通功能跑（gui.Launcher.start 不收它）
    Feature("uninstall", "卸载", "", "tools/uninstall.py", sim=False, anytime=True),
]
UNINSTALL = OTHERS[-1]


# 首次设置：没有做过的时候界面最上面出一栏「首次设置」，在那里点（照 V1.14；2026-12-02 用户定并进 V1.14 的几项检查）
FIRST = Feature("first_run", "首次设置", "运行环境、MuMu、挂机要用的几样、游戏里要改的一项设置，最后扫描一次角色和练度", "tools/first_run.py",
                group="hidden")
# 新龙娘pcr 自己的更新：没有按钮（2026-12-02 用户定：不要手动检查更新），打开界面时查到新版本弹窗，你点「更新」才跑
UPDATE = Feature("update", "更新新龙娘pcr", "下载新版本、检查、换上，换好了界面自己重新打开", "tools/update.py", args=("--yes",),
                 group="hidden", sim=False)


def test_items(root: Path = ROOT) -> list[Feature]:
    """测试那一栏的清单（只有开发用的文件夹在的时候才有）。"""
    path = root / TEST_ITEMS
    if not path.is_file():
        return []
    spec = importlib.util.spec_from_file_location("lnpcr_test_items", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod                 # 数据类要按模块名查回自己所在的模块
    spec.loader.exec_module(mod)
    return [Feature(group="test", **item) for item in mod.ITEMS]


def all_features(root: Path = ROOT) -> dict[str, Feature]:
    """现在能用的功能：脚本文件在的才算。"""
    feats = [MAZE] + SCANS + OTHERS + [FIRST, UPDATE] + test_items(root)
    return {f.key: f for f in feats if (root / f.script).is_file()}


def command(feature: Feature, opts: RunOptions | None, python: str, root: Path = ROOT) -> list[str]:
    """启动这项功能的命令行。只有「黎明界迷宫」带选项。"""
    cmd = [python, str(root / feature.script), *feature.args]
    if feature.key == MAZE.key and opts is not None:
        cmd += opts.to_args()
    return cmd
