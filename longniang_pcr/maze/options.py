"""「黎明界迷宫」的选项：只在这里定义一次。界面、命令行、程序内部用同一个名字，默认值也只有这一份。

加一个选项 = 在 RunOptions 里加一个字段；界面的表单、命令行参数、存上次的选择都从字段的说明里生成。
重开选项默认都不勾（用户定的：「不合意就重开」一律由玩家自己开）。
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

from longniang_pcr.maze import guilds
from longniang_pcr.ops import perf as PF

LAPS_MAX = 50
# 「更多选项」分三类（2026-12-07 02:07 用户定）：基础选项 → 性能选项 → 凹分选项（凹分选项 = 选遗物奖励只选高星 + 四个重开）
BASIC = "basic"              # 基础选项：编完队自动装备特别装备、换日 / 掉线后自己走回迷宫
PERF = "perf"                # 性能选项：性能档位、判断时间（2026-12-04 用户要的）、普通战斗不换队、四个后台提前算的开关
PICK = "pick"                # 凹分选项里的：选遗物奖励只选高星（2026-12-04 15:50 用户定）
REROLL = "reroll"            # 凹分选项里的：「不合意就重开」那一组
BG_SUFFIX = "（提升占用但提速并使准确度上升）"     # 四个后台提前算的开关后面都写这一句（2026-12-07 用户定，默认都不勾）


def _opt(default: Any, label: str, kind: str, remember: bool = True, lo: int = 0, hi: int = 0, note: str = "",
         group: str = "main", choices: tuple[str, ...] = (), extra: dict[str, Any] | None = None) -> Any:
    meta = {"label": label, "kind": kind, "remember": remember, "lo": lo, "hi": hi, "note": note, "group": group,
            "choices": list(choices), **(extra or {})}
    if isinstance(default, list):
        return field(default_factory=lambda: [list(x) for x in default], metadata=meta)
    return field(default=default, metadata=meta)


@dataclass
class RunOptions:
    queue: list = _opt([[guilds.SCORE, 1]], "公会排队", "queue",
                       note="每行一个公会和局数，打完一行再打下一行；成功打完才算一局。「刷分」= 让工具自己挑公会")
    spend: bool = _opt(False, "使用门票（不勾选则停在最终首领前）", "bool", remember=False)
    settle: int = _opt(0, "到多少分才结算（0 = 不看分数）", "int", lo=0, hi=99999)
    resume: bool = _opt(False, "接着打进行中的一局", "bool", remember=False)
    equip: bool = _opt(False, "编完队自动装备特别装备", "bool", group=BASIC)
    recover: bool = _opt(False, "换日 / 掉线后自己走回迷宫", "bool", group=BASIC)
    perf: str = _opt(PF.DEFAULT, "性能档位", "choice", choices=PF.LEVELS, group=PERF, extra={"equiv": dict(PF.EQUIV)},
                     note="模拟程序能用多少 CPU：高 = 全部线程（原来的样子）；中 = 一半线程、优先级调低；低 = 八分之一线程、优先级调低，开着基本不影响用电脑。"
                          "档位低了同样的判断时间算得少，想算得一样细就把判断时间放长（见下面那一行）；"
                          "另外每道选择题最少要算两百来场，低档只给 5 秒的话算不完，会用到 10 秒上下。跑完不改回，选了哪档就一直是哪档")
    think: int = _opt(5, "判断时间（秒）", "int", lo=2, hi=120, group=PERF,
                      note="普通战斗、极难战斗、开局三人、选遗物 / 选人 / 印记 / 事件：每次最多想这么久（按九成收手）")
    boss_think: int = _opt(30, "首领判断时间（秒）", "int", lo=5, hi=600, group=PERF,
                           note="首领战（区域 3 首领、最终首领）每次最多想这么久（按九成收手）")
    # 2026-12-06 16:06 用户要的；12-07 02:07 挪进性能选项，02:08 括号改成「分数变低但提速」
    keep_team: bool = _opt(False, "普通战斗不换队（分数变低但提速）", "bool", group=PERF,
                           note="普通战斗第一次打的时候，队伍编组里已经有 5 个人就不换人：不问判断模块、不点卡、不重新装特别装备，直接点「战斗开始」。"
                                "队伍是前面那一场留下的，不一定适合这一场，所以分数会低一些。输了照常换队重打（这一队算输过的，不再上）。"
                                "极难、首领战照常换队；队里不到 5 个人也照常换队")
    # 判断模块在后台提前算的四种，各一个开关（2026-12-07 02:07 用户定：放在性能选项里，默认都不勾）。不勾的那种就不算，到了再当场判断
    bg_retry: bool = _opt(False, "战斗时跑正常判断" + BG_SUFFIX, "bool", group=PERF,
                          note="每场战斗一开打，判断模块在后台用完整方法把这一场再找一遍队（正在打的、输过的都排除）。万一输了，重打直接用它的结果，"
                               "不用再当场判断，队也找得更好。每场都打赢就用不上。战斗的时候多占 CPU")
    bg_boss: bool = _opt(False, "提前算首领" + BG_SUFFIX, "bool", group=PERF,
                         note="进入区域 3、区域 5 以后，趁道中空闲用完整方法提前算这一层的首领（最终首领只在勾了「使用门票」时算）；"
                              "来了人、拿了遗物就换成新的局面接着算。打首领时局面对得上就直接用算好的方案，对不上也拿它找到的好队当起点")
    bg_marks: bool = _opt(False, "提前算印记" + BG_SUFFIX, "bool", group=PERF,
                          note="下一格是连结印记格时，后台先把五个属性的随机印记 ×3 都量一遍，到了印记页面从量好的里挑（没算完的到了页面接着量）")
    bg_quests: bool = _opt(False, "提前算关卡" + BG_SUFFIX, "bool", group=PERF,
                           note="每次角色加入、看完两只首领、极难或首领战打赢以后，后台先用快速判断算这一层普通战斗的通用队、接下来的首领、"
                                "这一层的极难，到了编队接着用。名单大了以后每次要算 1 分钟左右，四个里最占 CPU")
    high_star: bool = _opt(False, "选遗物奖励只选高星", "bool", group=PICK,
                           note="遗物三选一只在星数最高的几件里挑（挑哪件还是判断模块定）：高星的拿走了，商店更新出来的低星遗物更多，买起来更划算")
    marks1: bool = _opt(False, "第一层没有双角色格就重开", "bool", note="区域 1 第 2、4 列的两个印记格踩不全就重开", group=REROLL)
    shop2: bool = _opt(False, "第二层不能既绕开商店又经过极难就重开", "bool", note="区域 2 没有一条既不过商店、又经过极难的路就重开", group=REROLL)
    boss3: bool = _opt(False, "第三层首领一队过不了就重开", "bool", note="区域 3 首领只用一队，打满次数不过就重开", group=REROLL)
    ex4: bool = _opt(False, "第四层没有双极难就重开", "bool", note="区域 4 的两个极难没法都走到就重开", group=REROLL)
    pause: int = _opt(0, "测试用：回到地图就停（1 = 这次打完一场以后；2 = 一到地图就停；3 = 同 1，另外每场开打前等你回答 y）", "int",
                      remember=False, lo=0, hi=3,
                      group="dev", note="只在测试版起作用（有 tools\\dev 文件夹）；界面不画这一项，测试时从接口传")

    # ---- 从字段说明里生成的各种写法 ----
    @classmethod
    def specs(cls) -> list[dict[str, Any]]:
        """每个选项一条 {key, label, kind, default, remember, lo, hi, note}：界面的表单照它画。"""
        blank = cls()
        return [dict(f.metadata, key=f.name, default=getattr(blank, f.name)) for f in fields(cls)]

    def any_reroll(self) -> bool:
        return any(getattr(self, k) for k in REROLL_KEYS)

    def reroll_fields(self) -> list[Any]:
        """四个重开选项的字段（界面和开工前的说明照它列）。"""
        return [f for f in fields(self) if f.name in REROLL_KEYS]

    def laps(self) -> int:
        return sum(n for _g, n in self.queue)

    def background_jobs(self) -> dict[str, bool]:
        """判断模块后台提前算的四种各开不开（设置里 judge.jobs 的写法，见 judge.JOBS）。"""
        return {job: bool(getattr(self, key)) for key, job in BG_KEYS.items()}

    def background_names(self) -> list[tuple[str, bool]]:
        """四个后台提前算的开关：(不带括号的名字, 勾没勾)，开工前的说明照它列。"""
        return [(f.metadata["label"].replace(BG_SUFFIX, ""), bool(getattr(self, f.name))) for f in fields(self) if f.name in BG_KEYS]

    def judge_seconds(self) -> dict[str, float]:
        """判断模块每类题的时限（覆盖设置里的 judge.seconds）：首领战用「首领判断时间」，别的都用「判断时间」。"""
        out = {k: float(self.think) for k in THINK_KINDS}
        out["首领战"] = float(self.boss_think)
        return out

    def to_dict(self, remembered_only: bool = False) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self) if f.metadata["remember"] or not remembered_only}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RunOptions":
        """从界面或存下来的选择读。不认识的键不要；值不对的用默认值。"""
        out = cls()
        for f in fields(cls):
            if f.name in (data or {}):
                setattr(out, f.name, _clean(f, data[f.name], getattr(out, f.name)))
        return out

    def to_args(self) -> list[str]:
        """→ 命令行参数（界面启动子进程时用）。和默认值一样的不写。"""
        blank, out = type(self)(), []
        for f in fields(self):
            v = getattr(self, f.name)
            if v == getattr(blank, f.name):
                continue
            if f.metadata["kind"] == "bool":
                out.append(f"--{f.name}")
            elif f.metadata["kind"] == "queue":
                out += [f"--{f.name}", queue_text(v)]
            else:
                out += [f"--{f.name}", str(v)]
        return out

    @classmethod
    def from_args(cls, argv: list[str]) -> tuple["RunOptions", list[str]]:
        """命令行参数 → (选项, 没用上的参数)。"""
        data, rest, i = {}, [], 0
        by_name = {f.name: f for f in fields(cls)}
        while i < len(argv):
            name = argv[i][2:] if argv[i].startswith("--") else ""
            f = by_name.get(name)
            if f is None:
                rest.append(argv[i])
                i += 1
            elif f.metadata["kind"] == "bool":
                data[name] = True
                i += 1
            else:
                data[name] = argv[i + 1] if i + 1 < len(argv) else ""
                i += 2
        return cls.from_dict(data), rest


def queue_text(queue: list) -> str:
    return ",".join(f"{g}:{n}" for g, n in queue)


def parse_queue(value: Any) -> list[list]:
    """排队表：[["咲恋救济院", 3], ["刷分", 5]]，或者写成 "咲恋救济院:3,刷分:5"。认不出的公会、不是正数的局数那一行不要。"""
    rows = value
    if isinstance(value, str):
        rows = [part.replace("：", ":").split(":") for part in value.replace("，", ",").split(",") if part.strip()]
    out: list[list] = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        name = str(row[0]).strip()
        guild = guilds.SCORE if name == guilds.SCORE else guilds.canon(name)
        try:
            n = int(row[1]) if len(row) > 1 else 1
        except (TypeError, ValueError):
            continue
        if guild and n > 0:
            out.append([guild, min(n, LAPS_MAX)])
    return out


def _clean(f: Any, value: Any, default: Any) -> Any:
    kind, meta = f.metadata["kind"], f.metadata
    if kind == "bool":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        try:
            return min(max(int(value), meta["lo"]), meta["hi"])
        except (TypeError, ValueError):
            return default
    if kind == "queue":
        return parse_queue(value) or default
    if kind == "choice":
        v = str(value).strip()
        return v if v in meta["choices"] else default
    return value


REROLL_KEYS = tuple(f.name for f in fields(RunOptions) if f.metadata["group"] == REROLL)
BG_KEYS = {"bg_retry": "retry", "bg_boss": "boss", "bg_marks": "marks", "bg_quests": "quests"}     # 选项 → 判断模块里那一种（judge.JOBS）
THINK_KINDS = ("开局", "普通战斗", "极难战斗", "选遗物", "选人", "印记", "事件")     # 「判断时间」管的这几类（首领战另算）
