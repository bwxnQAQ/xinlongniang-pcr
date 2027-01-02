"""小循环：看一眼 → 认出是哪个页面 → 交给那个页面的处理器做一步 → 再看。

流程不预设下一步该到哪，只看当前画面是什么，所以中途被打断（玩家自己点了几下、换日、掉线）以后能接着走。
这里不认识任何具体的页面：页面归哪个子流程管，由各子流程模块的 PAGES 表登记（见 table.py）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Halt, Runner, Seen
from longniang_pcr.maze.state import CONFIRMED, DEPARTED, INSIDE, LapResult, RunState

SAME_DEFAULT = 3            # 同一个页面上做了这么多步画面都没变就停（多半按钮是灰的，或者点的位置不对）


@dataclass
class Ctx:
    """处理器拿到的全部东西：运行器、这一局的状态、选项、设置，和后面阶段接进来的判断模块。"""
    r: Runner
    state: RunState
    opts: RunOptions
    cfg: dict[str, Any]
    judge: Any = None                            # 判断模块（judge.Judge）：编队、选人、选遗物只问它
    eyes: Any = None                             # 从画面上读东西（maze.eyes.Eyes）
    recovery: Any = None                         # 挂机恢复（afk.Recovery）；None = 没开「换日 / 掉线后自己走回迷宫」
    services: dict[str, Any] = field(default_factory=dict)     # 公会成绩这类一次运行只开一份的东西
    stage_hands: int = 0                         # 这一局走到现在这个阶段的时候，你已经动过模拟器几次（见 hands、moved_ahead）
    fresh: bool = False                          # 处理器说「这一步画面没变是正常的」（比如在名单里翻页）：这一轮不计入原地不动
    came_from: str = ""                          # 上一步处理的是哪个页面（"" = 这一局的第一步）

    @property
    def log(self) -> Any:
        return self.r.log

    def keep_going(self) -> None:
        self.fresh = True

    def hands(self) -> int:
        """你手动操作过模拟器几次（工具停手让你的、请你手动点过去的都算）。比某一刻记下的多了 = 从那以后画面被你动过，
        工具记着的「做到哪了」不一定还对。"""
        h = getattr(self.r, "hands", None)
        return len(getattr(h, "waits", None) or []) + len(getattr(self.r, "hand_asks", None) or [])


Handler = Callable[[Ctx, Seen], "LapResult | None"]


@dataclass(frozen=True)
class Page:
    """一个页面的登记：谁处理、一局走到哪一步以后才许碰它、原地最多做几步。"""
    handle: Handler
    stage: int = 0
    same_limit: int = SAME_DEFAULT


def mark_rejoin(ctx: Ctx) -> None:
    """挂机恢复开始往回走了（换日、连接出错、退回标题画面、闪退重启，哪种原因都一样），而这一局已经出发、还没结束：
    记下「正在走回这一局」——主页、冒险页才许点，回到迷宫首页点「出发」接着打，通行证张数不比（换日会多发一张）。
    以前只有「日期变更」那个页面记这一笔：一局打到一半掉线、闪退回到标题画面，走到主页就当成“没想到会到这里”停下了（2026-12-04 查出来的）。"""
    rec, s = ctx.recovery, ctx.state
    if rec is None or not getattr(rec, "recovering", False) or s.rejoin or s.ended or s.stage < DEPARTED:
        return
    s.rejoin, s.pass_unsure = True, True
    ctx.log.event("rejoin", stage=s.stage, why=getattr(rec, "why", ""))


def moved_ahead(ctx: Ctx) -> bool:
    """这一局是工具自己出发的、还没进到局里，这个阶段里你动过模拟器：画面跑到后面去了是正常的，可以照接手的一局从那里接着打
    （2027-01-01 排查包 201710：选开局三人时玩家自己选完人、打赢了第一场，工具回来看到「WIN!」，以前直接停下）。
    还没点「出发」、点了「出发」没见过公会选择页的不算：那可能是原来就有的一局，没勾「接着打进行中的一局」不许动。"""
    s = ctx.state
    mine = s.stage >= CONFIRMED or (s.stage >= DEPARTED and bool(ctx.services.get("guild_seen")))
    return mine and s.stage < INSIDE and ctx.hands() > ctx.stage_hands


MOVED_WHY = ("你自己操作过模拟器，画面已经走到我记着的进度后面去了（现在是「{}」）：不停下，照接手的一局从这里接着打。"
             "前面走过的格子我没看到，区域按地图上的数字来，遗物和名单重新看。")


def take_over(ctx: Ctx, seen: Seen, why: str) -> None:
    """勾了「接着打进行中的一局」、一开始画面就停在一局里面（地图、战斗结果、奖励这些页面）：从这里接手。
    前面走过的格子、手里的遗物和名单都没看到：区域按地图上的数字来，遗物照「现在的状况」重读，名单进了队伍编组再认，通行证不比。"""
    s = ctx.state
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    s.history_unseen = True
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    ctx.log.say(f"      {why}")
    no_line_note(ctx)
    ctx.log.event("takeover", stage=s.stage, page=seen.page)
    ctx.keep_going()


def no_line_note(ctx: Ctx) -> None:
    """接手的一局、勾了「使用门票」又定了分数线：说一句这一局不看分数线（照 12-04 你定的不估分、直接打；2026-12-09 你定开始时再弹窗说清楚）。"""
    o = ctx.opts
    line = int(getattr(o, "settle", 0) or 0)
    if getattr(o, "spend", False) and line > 0:
        ctx.log.say(f"      这一局是接手的：不估分，走到最终首领跟前直接打、结算，你定的 {line:,} 分这一局不管用（之后新开的局照常按它判断）。")


class Loop:
    def __init__(self, ctx: Ctx, pages: dict[str, Page]):
        self.ctx, self.pages = ctx, pages

    def run(self) -> LapResult:
        ctx, r = self.ctx, self.ctx.r
        t0, last, same = time.time(), "", 0
        ctx.came_from = prev = ""
        stage_was: int | None = None
        while True:
            stage, hands = ctx.state.stage, ctx.hands()
            if stage != stage_was:                   # 刚进到一个新的阶段：从这里数起，你动过几次（要在看下一眼之前记，看的时候可能正在让手）
                stage_was, ctx.stage_hands = stage, hands
            seen = r.observe()
            mark_rejoin(ctx)
            entry = self.pages.get(seen.page)
            if (entry is not None and ctx.state.stage < CONFIRMED <= entry.stage and getattr(ctx.opts, "resume", False)
                    and not ctx.state.rejoin):                # 接着打：上次在战斗结果、奖励这些页面上停的（2026-12-04 真机：停止键按在战斗中）
                take_over(ctx, seen, f"有一局正在进行中，画面停在「{seen.res.name}」上；这一次勾了「接着打进行中的一局」，从这里接手："
                                     "前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
            elif entry is not None and ctx.state.stage < entry.stage and entry.stage >= CONFIRMED and moved_ahead(ctx):
                take_over(ctx, seen, MOVED_WHY.format(seen.res.name))
            if entry is None or ctx.state.stage < entry.stage:
                r.log.shot(seen.img, f"unexpected_{seen.page}", png=True)
                r.log.event("halt", why="unexpected", page=seen.page, stage=ctx.state.stage)
                raise Halt(f"这一步没想到会出现「{seen.res.name}」，停下", "unexpected")
            same = same + 1 if seen.page == last else 1
            last = seen.page
            if same > entry.same_limit:
                r.log.shot(seen.img, f"stuck_{seen.page}", png=True)
                r.log.event("halt", why="same_page", page=seen.page, steps=same - 1)
                raise Halt(f"在「{seen.res.name}」上做了 {same - 1} 步画面都没变，停下", "same_page")
            ctx.fresh = False
            ctx.came_from, prev = prev, seen.page
            result = entry.handle(ctx, seen)
            if ctx.fresh:
                last, same = "", 0
            if result is not None:
                result.seconds = round(time.time() - t0, 1)
                result.state = ctx.state.snapshot()
                r.log.event("lap_end", ok=result.ok, cleared=result.cleared, at_final=result.at_final, restart=result.restart,
                            hold=result.hold, why=result.why, seconds=result.seconds)
                return result
