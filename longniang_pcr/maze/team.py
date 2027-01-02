"""子流程：编队换人。「队伍编组」对话框里读名单、问判断模块、点卡，一件事一个函数。

派谁上场只有一条路：问判断模块。名单上认不出的卡不上场；判断模块给几个人就上几个人。
首领战有三个队伍页签：判断模块一次给出编几队、怎么分、谁先上，多出来的页签留空。
认卡片靠卡片左上角的「等级」两个字，所以排序不是「等级」时先换回来。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from longniang_pcr import paths
from longniang_pcr.ops.layout import BOX, IME_OK, LIST_DRAG, LIST_STEP, LIST_TOP, ROW_STEP
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.ui import console
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import BEAT, halt, names, tap_key, tap_wait, took
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx, Page, moved_ahead
from longniang_pcr.maze import exset as EXS
from longniang_pcr.ops import ocr
from longniang_pcr.ops.vision.pages import to_norm

ATTR_TABS = ["fire", "water", "wind", "light", "dark"]
TAB_CN = {"all": "全部", "fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}
COLS = 8                    # 名单一行几张卡
MAX_LIST_SCROLL = 10        # 一个页签最多往下翻几次
MAX_SCROLLS = 80            # 一次编队里名单一共最多翻这么多次
MAX_TAB_TAPS = 30
MAX_CLEARS = 8
MAX_SEEK = 14               # 为了找一张卡最多翻这么多次
CHECK_WAITS = 3             # 点了卡以后对勾要半秒左右才变：认得出那张卡、对勾却没变，最多等这么多眼，再补点一次，还不变才停
GLOW_LOOKS = 8              # 点完卡那张卡上闪一圈光、认不出来：名单没动过就原地等，最多等这么多眼（慢电脑上闪得久）
SORT_TAPS = 3
IME_TAPS = 2
EMPTY_WAITS = 3
WIPE_WAITS = 6              # 翻队伍页签：点了以后最多等这么多眼
UNKNOWN_BACKS = 5           # 不知道这是哪一场、先点「取消」退回「战斗准备」：最多点这么多下（首领战的队伍 3 要点三下），还退不回去就停
START_FAILS = 3             # 点了「战斗开始」还停在编队上（没开打）：最多这么多次，再多就停（2026-12-14 排查包 112058：转了 50 分钟）
BACK_TAPS = 6               # 首领战翻回队伍 1：最多点这么多下
BACK_SETTLE = 1.5           # 点了「回上一队」以后这么久之内画面上还是原来那一队：当成还没翻过去，等一等，不再点
                            # （翻过去了再点一下，在队伍 1 上同一个位置是「取消」）
KEEP_LOOKS = 2              # 「普通战斗不换队」：成员栏数出来不到 5 个人时再看这么多眼（对话框刚弹出来，成员栏可能还没画全）


@dataclass
class Edit:
    """一次编队做到哪了（一个队伍页签一份）。"""
    boss_tab: int
    phase: str = "clear"                         # clear 清空成员栏 → scan 看名单 → apply 点卡 → done
    tabs: list[str] | None = None                # 要看哪几个页签
    ti: int = 0
    pool: list[tuple[str, int, int, int | None]] = field(default_factory=list)   # (页签, 在页签里排第几张, cid, 角色编号)
    selected: set[int] = field(default_factory=set)      # 看名单时已经盖着对勾的卡
    lent: set[int] = field(default_factory=set)          # 借来的角色的卡（右上角蓝色小人 + 转圈箭头）
    busy: set[int] = field(default_factory=set)          # 已经编进别的队伍的卡
    queue: list[tuple[str, int]] = field(default_factory=list)   # 还要点的：("add" / "drop", cid)
    pending: tuple[str, int] | None = None       # 刚点了一下，等对勾变
    tries: int = 0                               # 点完（补点完）以后看了几眼
    same: int = 0                                # 其中认得出那张卡、对勾没变的眼数
    retapped: bool = False                       # 这一下已经补点过了
    tap_at: tuple[int, int] = (0, 0)             # 点的时候名单翻过几次、页签点过几次：之后变了 = 名单动过
    tab_taps: int = 0
    clears: int = 0
    scroll: int = 0                              # 现在这个页签往下翻了几次
    scrolls: int = 0
    seek: int = 0
    seek_at: tuple | None = None
    changed: bool = False                        # 这一队换过人
    equipped: bool = False                       # 换人以后自动装备过了
    full_tabs: set[str] = field(default_factory=set)
    empty_waits: int = 0
    added: int = 0
    keep: str = ""                               # 「普通战斗不换队」：""没看过 / no 照常换队 / scan 看完名单认出是谁再定 / kept 不换
    keep_looks: int = 0
    # ---- 省掉不必要的看名单（2026-12-09 用户要的：不改编队逻辑，能省的编队操作都省）----
    visit: list[str] | None = None               # 这一次真要点开看的页签（None = tabs 全看）；别的页签沿用记下的位置
    reuse: str = ""                              # "" 全看 / layout 沿用上一次编队记下的页签 / boss 首领战沿用队伍 1 看的名单
    layout: dict | None = None                   # 沿用的那一份（state.team_layout）
    fresh: set[int] = field(default_factory=set)         # 上一次编队以后新加入的人（只该出现在重看的页签里）
    syn: int = 0                                 # 沿用的卡还没在这一次看见：先给负数的编号，看见了换成真的（见 _reconcile）
    pending_bar: bool = False                    # 刚点的那一下是点在下面「当前的成员」里（下场）
    doubt: str = ""                              # 上一眼沿用的名单对不上的原因：连着两眼都对不上才退回全看（见 _apply）
    held_units: set[int] = field(default_factory=set)    # 首领战队伍 1 沿用名单时：按记下的算，编在别的队伍里的人（卡上写着「队伍N」）


def _edit(ctx: Ctx, boss_tab: int) -> tuple[Edit, bool]:
    """这一队的编队进度；第二个值：是不是刚新开的（新开时名单上的卡重新编号，调用的人要把画面重新读一遍）。"""
    ed = ctx.services.get("edit")
    if ed is not None and ed.boss_tab == boss_tab:
        return ed, False
    ctx.eyes.team_reset()
    ed = ctx.services["edit"] = Edit(boss_tab, phase="clear" if boss_tab else "scan")
    return ed, True


def reset(ctx: Ctx) -> None:
    """离开「队伍编组」（开打了、回地图了）：下一次进来从头看。"""
    ctx.services.pop("edit", None)
    ctx.services.pop("equip_back", None)
    ctx.services.pop("sort", None)
    ctx.services.pop("ime", None)
    ctx.services.pop("wipe", None)
    ctx.services.pop("wiped", None)
    ctx.services.pop("unit_info", None)
    ctx.services.pop("boss_pool", None)
    ctx.services.pop("boss_from1", None)
    ctx.services.pop("boss_back", None)
    ctx.services.pop("auto_equipped", None)
    ctx.services.pop("auto_dead", None)


# ---------------------------------------------------------------- 队伍编组
def on_team(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    if s.stage < INSIDE:                         # 一开始游戏就停在一局的「队伍编组」上：点「取消」回战斗准备，再从地图接手
        if not (ctx.opts.resume or moved_ahead(ctx)):
            halt(ctx, seen, "running_lap", "游戏停在一局进行中的「队伍编组」上，这一次没点「接着打」，不动它，停下")
        tap_key(ctx, seen, "team.cancel", "取消（接着打进行中的一局：先退出编队，回地图接手）")
        return None
    ctx.services.pop("ready_tap", None)          # 编队窗口出来了：「挑战」点成了（见 battle.on_ready）
    if _back_to_ready(ctx, seen):
        return None
    ts: TeamScreen = ctx.eyes.team(seen.img)
    ctx.keep_going()                             # 在这一页上要点很多下，原地不动由下面各自的上限管
    if ts.ime:
        return _close_ime(ctx, seen)
    if ctx.services.get("wipe") is not None and ts.boss_tab:
        return _wipe(ctx, seen, ts, ctx.services["wipe"])
    eb = ctx.services.get("equip_back")
    if eb is not None and eb.get("dir") and ts.boss_tab and eb.get("fight") is s.fight:
        return _equip_back(ctx, seen, ts, eb)
    _check_start(ctx, seen, ts)
    if ts.boss_tab and not _from_team1(ctx, seen, ts):
        return None
    ed, fresh = _edit(ctx, ts.boss_tab)
    if fresh:
        # 卡的编号刚清零：上面那一眼里的编号还是上一场的，照它记名单的话，后面按新编号找卡会点到别人头上
        # （2026-12-02 真机：第二场起「上场：纺希」点到了厄里斯）。清零以后重新读一遍再用。
        ts = ctx.eyes.team(seen.img)
    if not ed.keep and not _keep_check(ctx, seen, ts, ed):
        return None
    n_teams = _teams_wanted(ctx)
    fill = ts.boss_tab == 0 or n_teams is None or ts.boss_tab <= n_teams
    if ed.phase == "clear" and not _clear_members(ctx, seen, ts, ed, fill):
        return None
    if ed.phase == "scan" and not _scan(ctx, seen, ts, ed):
        return None
    if ed.phase == "plan":
        _plan(ctx, seen, ts, ed)
        return None
    if ed.phase == "apply" and not _apply(ctx, seen, ts, ed):
        return None
    _finish(ctx, seen, ts, ed, fill)
    return None


def _back_to_ready(ctx: Ctx, seen: Seen) -> bool:
    """不知道眼前编的是哪一场：点「取消」退回「战斗准备」，认清楚了再从头编队。返回 True = 这一步点了「取消」。
    - 你自己点「挑战」进来的、接手时就在打、输了点「重新挑战」进来的：没看到是哪一场（以前停下）；
    - 认过这一场以后你动过模拟器：可能已经是另一场了；编到一半的话，记着的「名单翻到哪、谁上了场、哪几队编好了」也不一定还对
      （以前这些只在工具自己离开这一页时才清）。
    首领战停在队伍 2、3 上时，同一个位置是「回上一队」，多点一两下退回队伍 1 再取消。"""
    f = ctx.state.fight
    moved = f is not None and 0 <= f.hands != ctx.hands()
    if f is not None and f.result is not True and f.kind and not moved:
        ctx.services.pop("team_unknown", None)
        return False
    n = ctx.services["team_unknown"] = int(ctx.services.get("team_unknown", 0)) + 1
    if n > UNKNOWN_BACKS:
        halt(ctx, seen, "team_without_battle", "到了「队伍编组」，但说不准这是哪一场战斗；点「取消」想退回「战斗准备」认一下，也退不回去，停下")
    if n == 1:
        ctx.log.say("      " + ("认过这一场以后你动过模拟器" if moved else "没看到这是哪一场战斗") + "：先退回「战斗准备」认一下，再从头编队。")
    ctx.log.event("team_back_to_ready", n=n, moved=moved, known=f is not None)
    reset(ctx)
    ctx.keep_going()
    tap_key(ctx, seen, "team.cancel", "取消（先退回「战斗准备」，认清楚是哪一场再编队）", timeout=3.0, release=False)
    return True


def _check_start(ctx: Ctx, seen: Seen, ts: TeamScreen) -> None:
    """上一步点了「战斗开始」，画面还是队伍编组（没开打）：记一次。首领战接下来从队伍 1 起三队重新核对
    （reset 已经清掉了 boss_from1，见 _from_team1）；连着 START_FAILS 次都没开打就停下，不在这里一直转
    （2026-12-14 排查包 112058：队伍 1 是空的，点「战斗开始」开不了打，工具一直重编队伍 3，转了 50 分钟才因为点击次数到上限停下）。"""
    f = ctx.state.fight
    sp = ctx.services.pop("start_pressed", None)
    if sp is None or sp.get("fight") is not f or sp.get("attempt") != f.attempt or ctx.came_from != "dlg_team":
        return
    sf = ctx.services.get("start_fails")
    n = sf["n"] + 1 if sf is not None and sf.get("fight") is f and sf.get("attempt") == f.attempt else 1
    ctx.services["start_fails"] = {"fight": f, "attempt": f.attempt, "n": n}
    ctx.log.event("start_failed", n=n, boss_tab=ts.boss_tab, members=sum(1 for m in ts.members if m is not None))
    if n >= START_FAILS:
        halt(ctx, seen, "team_start_failed", f"点了 {n} 次「战斗开始」都没开打（每次都把队伍重新核对、编过一遍），停下")
    if ts.boss_tab:
        ctx.log.say(f"      点了「战斗开始」还停在队伍编组上（第 {n} 次）：多半有一队没编好（比如队伍 1 是空的）。从队伍 1 起三队重新核对一遍再开打。")
    else:
        ctx.log.say(f"      点了「战斗开始」还停在队伍编组上（第 {n} 次）：这一队重新核对一遍再开打。")


def _from_team1(ctx: Ctx, seen: Seen, ts: TeamScreen) -> bool:
    """首领战这一次编队要从队伍 1 编起。编队窗口不在队伍 1 上、这一次又还没编过队伍 1（比如点「挑战」的那一下补点落在了刚弹出的窗口上，
    一下翻到了队伍 2——2026-12-14 排查包 112058）：先用左边那个「回上一队」翻回队伍 1，返回 False（这一步只翻页）。
    在队伍 1 上、或者这一次已经从队伍 1 编过来了：返回 True，照常编。"""
    f = ctx.state.fight
    if ts.boss_tab == 1:
        ctx.services["boss_from1"] = f
        ctx.services.pop("boss_back", None)
        return True
    if ctx.services.get("boss_from1") is f:
        return True
    bb = ctx.services.get("boss_back")
    now = time.time()
    if bb is not None and bb.get("tab") == ts.boss_tab and now - bb["at"] < BACK_SETTLE:
        ctx.keep_going()                         # 刚点了「回上一队」，画面还没翻过去：等一等，不再点
        ctx.r.pause(0.3)
        return False
    taps = (bb or {}).get("taps", 0) + 1
    if taps > BACK_TAPS:
        halt(ctx, seen, "team_back_stuck", "首领战的编队窗口不在队伍 1 上，点「回上一队」点了好几次都翻不回去，停下")
    if taps == 1:
        ctx.log.say(f"      首领战的编队窗口停在队伍 {ts.boss_tab} 上，这一次还没编过队伍 1：先翻回队伍 1，从队伍 1 编起"
                    "（三队都要编，队伍 1 空着点「战斗开始」开不了打）。")
        ctx.log.event("team_back_to_1", tab=ts.boss_tab)
    ctx.services["boss_back"] = {"tab": ts.boss_tab, "at": now, "taps": taps}
    ctx.services.pop("edit", None)
    ctx.keep_going()
    ctx.r.tap(seen, BOX["team.cancel"], f"队伍{ts.boss_tab - 1}（从队伍 1 编起：先往回翻）")
    ctx.r.pause(BEAT + 0.3)
    return False


def _teams_wanted(ctx: Ctx) -> int | None:
    """首领战这一次要编几队（问过判断模块以后才知道）。"""
    f = ctx.state.fight
    return len(f.teams) if f.teams else None


def _close_ime(ctx: Ctx, seen: Seen) -> None:
    n = ctx.services["ime"] = ctx.services.get("ime", 0) + 1
    ctx.log.shot(seen.img, "team_ime_open", png=True)
    if n > IME_TAPS:
        raise Halt("队伍编组里弹出了输入法，点「确定」也收不起来，停下", "team_ime")
    ctx.log.say("      名单顶上的搜索框被按到了、弹出了输入法。什么都没输入，点「确定」把它收起来。")
    ctx.r.tap(seen, IME_OK, "确定（收起输入法，搜索框是空的）")
    ctx.r.pause(BEAT + 0.5)


def on_sort(ctx: Ctx, seen: Seen) -> None:
    """「分类」对话框（排序）：工具不再改排序——找卡看卡片本身、认人看头像，按什么排都认得出（2026-12-05 用户定）。
    它开着（不是工具点开的）就点「取消」关掉，什么都不改；关了好几次还在，停下。"""
    st = ctx.services.setdefault("sort", {"closes": 0})
    st["closes"] = st.get("closes", 0) + 1
    if st["closes"] > SORT_TAPS:
        ctx.log.shot(seen.img, "sort_stuck", png=True)
        raise Halt("「分类」对话框点了几次「取消」都关不掉，停下", "sort_stuck")
    ctx.keep_going()
    tap_key(ctx, seen, "sort.cancel", "取消（「分类」对话框不是工具要开的：什么都不改，关掉）")


# ---------------------------------------------------------------- 清空成员栏、看名单
def _wipe(ctx: Ctx, seen: Seen, ts: TeamScreen, w: dict) -> None:
    """首领战：把 origin 后面的队伍一队一队清空（往后翻用右下角的「队伍 N」，清完用它左边那个「队伍 N-1」翻回来），
    回到 origin 那一队以后从头编。只在队伍页签 2、3 上点左边那个按钮——队伍 1 上同一个位置是「取消」。"""
    k = w["origin"]
    if not w["back"]:
        if ts.boss_tab <= k:                     # 刚点了「队伍 k+1」，画面还没翻过去
            w["waits"] += 1
            if w["waits"] > WIPE_WAITS:
                halt(ctx, seen, "team_wipe_stuck", "点了下一队的按钮，队伍页签一直没翻过去，停下")
            ctx.r.pause(0.5)
            return
        w["waits"] = 0
        there = [i for i, m in enumerate(ts.members) if m is not None]
        if there:
            w["clears"] += 1
            if w["clears"] > 3 * MAX_CLEARS:
                halt(ctx, seen, "team_clear_stuck", "成员栏里的人点了好几次都没下去，停下")
            _note_cleared(ctx, ts, there[-1])
            ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（队伍 {ts.boss_tab} 先清空：前面的队伍要用这里的人）", card=True)
            ctx.r.pause(BEAT)
            return
        if ts.boss_tab < 3:
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ts.boss_tab + 1}（接着清空后面的队伍）")
            ctx.r.pause(BEAT + 0.3)
            return
        w["back"] = True
    if ts.boss_tab > k:
        w["waits"] += 1
        if w["waits"] > 2 * WIPE_WAITS:
            halt(ctx, seen, "team_wipe_stuck", "后面的队伍清空了，但翻不回前面那一队，停下")
        if ts.boss_tab >= 2:                     # 左边那个按钮：队伍 2、3 上是「回上一队」，队伍 1 上是「取消」，所以只在 2、3 上点
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{ts.boss_tab - 1}（后面的队伍清空了，回去编队伍 {k}）")
        ctx.r.pause(BEAT + 0.3)
        return
    ctx.services.pop("wipe", None)
    ctx.services["wiped"] = True                 # 这一次编队只清一遍：再碰到点不上来的人就不上了，不来回翻
    ctx.services.pop("edit", None)               # 回来了：卡重新编号、名单重新看（暗着的卡现在亮了，样子变了）
    return


def _clear_members(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> bool:
    """把成员栏里的人都点下去。清完了返回 True。"""
    there = [i for i, m in enumerate(ts.members) if m is not None]
    if there:
        ed.clears += 1
        if ed.clears > MAX_CLEARS:
            halt(ctx, seen, "team_clear_stuck", "成员栏里的人点了好几次都没下去，停下")
        _note_cleared(ctx, ts, there[-1])
        ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（{'这一队重新编' if fill else '这一队留空'}）", card=True)
        ed.changed = True
        ctx.r.pause(BEAT)
        return False
    ed.selected.clear()
    ed.phase = "scan" if fill and not ed.pool else ("plan" if fill else "done")
    return True


def _tap_tab(ctx: Ctx, seen: Seen, ed: Edit, name: str) -> None:
    ed.tab_taps += 1
    if ed.tab_taps > MAX_TAB_TAPS:
        halt(ctx, seen, "team_tab_stuck", "队伍编组上面的页签点了很多次都没切过去，停下")
    if ctx.r.tap(seen, ctx.eyes.tab_box(name, ed.boss_tab > 0), f"名单页签「{TAB_CN.get(name, name)}」") != "changed":
        ed.scroll = ed.seek = 0                  # 换了页签，名单回到最上面
    ctx.r.pause(BEAT)


def _scroll(ctx: Ctx, seen: Seen, ed: Edit, down: bool, dist: float | None = None) -> None:
    """把名单往下翻（或者往上翻回去）。拖完按住一下再抬手，名单不会被甩出去继续滑。"""
    ed.scrolls += 1
    if ed.scrolls > MAX_SCROLLS:
        halt(ctx, seen, "team_scroll_stuck", "队伍编组的名单翻了很多次还没弄完，停下")
    boss = ed.boss_tab > 0
    x, y = LIST_DRAG
    step = min(float(dist if dist is not None else LIST_STEP[boss]), y - LIST_TOP[boss])
    a, b = ((x, y), (x, y - step)) if down else ((x, y - step), (x, y))
    if ctx.r.swipe(seen, a, b, f"名单往{'下' if down else '上'}翻", duration=0.55, hold_end=0.25) != "changed":
        ed.scroll += 1 if down else -1
    ctx.r.pause(BEAT + 0.3)


def _scan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """把名单看全：一屏放得下就只看「全部」，放不下就把五个属性页签各翻到底。看完返回 True。
    2026-12-09（用户要的：不改编队逻辑，能省的编队操作都省）：名单的样子能沿用的就不再全看——
    - 普通战、极难：上一次编队按页签看全过，之后只是来了新人（你没动过模拟器、新来的人都认得出属性、成员栏的人都认得出）：
      只重看新来的人所在的页签，别的页签照记下的位置；队里现在是谁看下面的成员栏。重看的页签对不上（原来的人少了、先后变了、多出没想到的人）就照原来全看。
      （你电脑上那一局的截图：没人加入的页签，前后两次编队卡的先后一张不差。）
    - 首领战：队伍 2、3，和清空后面的队伍以后回来的那一队，用队伍 1 刚看过的名单（谁编在别的队里按工具自己点的算），不再看。"""
    if ed.tabs is None:
        if ed.boss_tab and _boss_reuse(ctx, ed):
            ed.phase = "plan"
            return True
        if ts.tab is None:
            _tap_tab(ctx, seen, ed, "all")
            return False
        ed.tabs = ["all"] if ts.one_screen else list(ATTR_TABS)
        if ed.tabs != ["all"]:
            dirty = _layout_dirty(ctx, ed, ts)
            if dirty is not None:
                ed.visit, ed.reuse = dirty, "layout"
                if dirty and ts.tab != dirty[0] and ts.tab in dirty:      # 已经停在要重看的页签上：先看它，少点一下
                    ed.visit = [ts.tab] + [t for t in dirty if t != ts.tab]
    visit = ed.visit if ed.visit is not None else ed.tabs
    if ed.ti >= len(visit):
        return _scan_done(ctx, ts, ed)
    want = visit[ed.ti]
    if ts.tab != want:
        _tap_tab(ctx, seen, ed, want)
        return False
    known = {cid for tab, _k, cid, _u in ed.pool if tab == want}
    ed.lent |= {c.cid for c in ts.cards if c.borrowed}
    fresh = [c for c in ts.cards if c.cid not in known]
    for j, c in enumerate(fresh):
        ed.pool.append((want, len(known) + j, c.cid, c.unit))
        if c.selected:
            ed.selected.add(c.cid)
        if c.busy:
            ed.busy.add(c.cid)
    # 一个页签里的人要全部看到：看得见的最下面一行是满的，后面就可能还有，往下翻；翻了以后一张新面孔都没有才算到底
    if ts.row_full and (fresh or not known):
        if ed.scroll < MAX_LIST_SCROLL:
            _scroll(ctx, seen, ed, True)
            return False
        ed.full_tabs.add(want)
    ed.ti += 1
    if ed.ti < len(visit):
        _tap_tab(ctx, seen, ed, visit[ed.ti])
        return False
    return _scan_done(ctx, ts, ed)


def _scan_done(ctx: Ctx, ts: TeamScreen, ed: Edit) -> bool:
    """该看的页签都看完了。沿用记下的页签时：拼上没重看的那几个，核对对不对得上；对不上就照原来全看（返回 False，下一眼接着看）。"""
    if ed.reuse == "layout":
        why = _compose(ctx, ed, ts)
        if why:
            _full_scan(ctx, ed, why)
            return False
    ed.phase = "plan"
    return True


# ---------------------------------------------------------------- 沿用记下的名单（不再五个页签全看）
def _member_units(ts: TeamScreen) -> list[int] | None:
    """成员栏里现在是谁（按头像认）：有人的位置都认出来了、没有重复，返回这几个人；认不全返回 None。"""
    mu = list(getattr(ts, "member_units", None) or [])
    if len(mu) != len(ts.members):
        return None
    units = [u for m, u in zip(ts.members, mu) if m is not None]
    if any(u is None for u in units) or len(set(units)) != len(units):
        return None
    return [int(u) for u in units]


def _bar_slot(ts: TeamScreen, unit: int | None) -> int | None:
    """这个人在成员栏第几个位置（认得出、只有一个）；不在、认不出返回 None。"""
    if unit is None:
        return None
    mu = list(getattr(ts, "member_units", None) or [])
    hits = [i for i, (m, u) in enumerate(zip(ts.members, mu)) if m is not None and u == unit]
    return hits[0] if len(hits) == 1 else None


def _layout_dirty(ctx: Ctx, ed: Edit, ts: TeamScreen) -> list[str] | None:
    """上一次编队记下的页签能不能接着用：能用返回要重看的页签（新来的人所在的，可能一个都没有）；不能用返回 None（照原来全看）。"""
    s = ctx.state
    lay = s.team_layout
    if not lay or ed.keep == "scan":
        return None
    held: set[int] = set()
    if ed.boss_tab:
        # 首领战队伍 1（2026-12-09）：首领战的名单和普通战的一样（12-08 你电脑上那一局 #6→#7：普通战和首领战每个页签卡的先后一张不差），
        # 只是一屏一行、别的队伍里的人卡上写着「队伍N」。别的队伍里是谁按这一局首领战开打时记下的算（state.boss_left）；
        # 说不准（接手的局、输了重打、上一次没编完）就照原来全看。
        left = s.boss_left
        if ed.boss_tab != 1 or left is None or s.took_over or s.fight is None or s.fight.attempt:
            return None
        held = {int(u) for k, us in left.items() if int(k) != 1 for u in us}
    if lay.get("hands") != _hands(ctx) or lay.get("unknown") != s.unknown_joins:
        return None                              # 你动过模拟器，或者有认不出的人加入：名单可能变了，全看
    if s.hud.chars is not None and s.hud.chars != len(s.roster) + s.unknown_joins:
        return None                              # 地图上的角色数和记下的名单对不上（有人加入没记上）：全看
    old, now = set(lay.get("units") or []), set(s.roster)
    if not old <= now:
        return None
    tabs: set[str] = set()
    for u in now - old:
        a = ctx.eyes.attr_of(u) if hasattr(ctx.eyes, "attr_of") else None
        if a not in ATTR_TABS:
            return None                          # 新来的人不知道是什么属性：不知道该重看哪个页签
        tabs.add(a)
    units = _member_units(ts)
    if units is None or not set(units) <= now:
        return None                              # 成员栏认不全（或者有名单上没有的人）：看对勾才知道队里是谁，全看
    if not held <= now:
        return None
    ed.layout, ed.fresh, ed.held_units = lay, now - old, held
    return [t for t in ATTR_TABS if t in tabs]


def _compose(ctx: Ctx, ed: Edit, ts: TeamScreen) -> str:
    """重看的页签核对一遍，再把没重看的页签照记下的位置补进名单。对得上返回空串；对不上返回原因（照原来全看）。"""
    lay, fresh = ed.layout or {}, ed.fresh
    tabs = lay.get("tabs") or {}
    for tab in ed.visit or []:
        old = [u for u, _lent in tabs.get(tab, [])]
        new = [u for _t, _k, _c, u in sorted((e for e in ed.pool if e[0] == tab), key=lambda e: e[1])]
        came = {u for u in fresh if ctx.eyes.attr_of(u) == tab}
        if [u for u in new if u not in came] != old:
            return f"「{TAB_CN[tab]}」页签里原来的人和上一次编队时对不上（少了人、先后变了，或者多出没想到的人）"
        if {u for u in new if u in came} != came:
            return f"新加入的人在「{TAB_CN[tab]}」页签里没找全"
    seen_tabs = set(ed.visit or [])
    for tab in ATTR_TABS:
        if tab in seen_tabs:
            continue
        for k, (u, lent) in enumerate(tabs.get(tab, [])):
            ed.syn -= 1
            ed.pool.append((tab, k, ed.syn, u))
            if lent:
                ed.lent.add(ed.syn)
    ed.full_tabs |= set(lay.get("full_tabs") or []) - seen_tabs
    units = _member_units(ts)
    by_unit = {u: c for _t, _k, c, u in ed.pool if u is not None}
    if units is None or any(u not in by_unit for u in units):
        return "下面「当前的成员」里的人认不全"
    picked = {by_unit[u] for u in units}
    if ed.selected - picked:                     # 重看的页签上打了勾的卡，成员栏里却没有：说不清队里是谁
        return "名单上打了勾的人和下面「当前的成员」对不上"
    ed.selected = picked
    if ed.boss_tab:                              # 首领战：重看的页签里谁写着「队伍N」要和记下的一样；没重看的照记下的算
        for _t, _k, c, u in ed.pool:
            if c >= 0:
                if u is None and c in ed.busy:
                    return "重看的页签里有认不出的人编在别的队伍里"
                if u is not None and c not in ed.selected and (c in ed.busy) != (u in ed.held_units):
                    return "有人编没编在别的队伍里，和记下的不一样"
            elif u is not None and u in ed.held_units:
                ed.busy.add(c)
    skipped = [TAB_CN[t] for t in ATTR_TABS if t not in seen_tabs]
    ctx.log.say(f"      名单沿用上一次编队记下的页签：" + (f"只重看了「{'」「'.join(TAB_CN[t] for t in ed.visit)}」（新来的人在这里），" if ed.visit else "没有新来的人，")
                + f"「{'」「'.join(skipped)}」不再点开看；队里现在是谁看下面「当前的成员」。")
    ctx.log.event("team_layout", result="reuse", visit=list(ed.visit or []), skipped=len(skipped), fresh=sorted(fresh))
    return ""


def _full_scan(ctx: Ctx, ed: Edit, why: str) -> None:
    """沿用记下的名单出了岔子：照原来的办法，五个页签全看一遍（已经问过判断模块的不再问，按看到的接着编）。"""
    ctx.log.say(f"      {why}：这一次照原来的办法，五个页签全看一遍。")
    ctx.log.event("team_layout", result="full", why=why, was=ed.reuse)
    if ed.reuse == "layout":
        ctx.state.team_layout = None
    if ed.reuse == "boss" and ctx.services.get("boss_pool"):
        ctx.services["boss_pool"]["cdoubt"] = True           # 后面的队伍也不再沿用
    ed.tabs, ed.visit, ed.reuse, ed.layout, ed.fresh = None, None, "", None, set()     # 和第一次进来一样：放得下一屏只看「全部」，放不下五个页签全看
    ed.ti, ed.scroll, ed.seek, ed.seek_at = 0, 0, 0, None
    ed.pool.clear()
    ed.selected.clear()
    ed.busy.clear()
    ed.lent.clear()
    ed.full_tabs.clear()
    ed.queue.clear()
    ed.pending, ed.pending_bar, ed.doubt = None, False, ""
    # 首领战：原来每一队都是先把成员栏清空再看名单（这一队已经点上去的人，卡上也写着这一队的「队伍N」，看名单时会当成编在别的队伍里）。
    # 退回全看也照这个来：先清空，再看（2026-12-09 真机第 1 局最终首领：没清空就看，点上去的阿拉克涅被当成编在后面的队伍里，又去清了队伍 3）。
    ed.clears = 0
    ed.phase = "clear" if ed.boss_tab else "scan"


def _remember_layout(ctx: Ctx, ed: Edit, unknown: int) -> None:
    """名单按页签看全了（或者沿用拼全了）：记下每个页签里谁在第几张，下一次编队接着用。"""
    if ed.tabs != list(ATTR_TABS):
        return
    tabs = {t: [(u, c in ed.lent) for _t, _k, c, u in sorted((e for e in ed.pool if e[0] == t), key=lambda e: e[1])] for t in ATTR_TABS}
    ctx.state.team_layout = {"tabs": tabs, "units": sorted({u for _t, _k, _c, u in ed.pool if u is not None}), "unknown": unknown,
                             "hands": _hands(ctx), "full_tabs": sorted(ed.full_tabs)}


def _boss_reuse(ctx: Ctx, ed: Edit) -> bool:
    """首领战：这一次编队里队伍 1 刚看过全部名单。之后的队伍（和清空后面的队伍以后回来的那一队）就用那一份：
    卡的位置不变；谁编在别的队伍里 = 前面几队工具点上去的人 + 队伍 1 看名单时就编在后面队伍里、之后没被清下来的人。
    清下来的人是按成员栏的头像认的，认不出过就不沿用（照原来看名单）。"""
    bp = ctx.services.get("boss_pool")
    f = ctx.state.fight
    if not bp or bp.get("fight") is not f or bp.get("doubt") or bp.get("cdoubt"):
        return False
    before: set[int] = set()
    for k, units in bp["placed"].items():
        if k < ed.boss_tab:
            before |= units
    busy = before | (bp["busy0"] - bp["cleared"])
    ed.tabs, ed.reuse = list(bp["tabs"]), "boss"
    ed.selected.clear()
    for tab, k, u, lent in bp["pool"]:
        ed.syn -= 1
        ed.pool.append((tab, k, ed.syn, u))
        if lent:
            ed.lent.add(ed.syn)
        if u is not None and u in busy:
            ed.busy.add(ed.syn)
    ed.full_tabs |= set(bp["full_tabs"])
    ctx.log.say(f"      队伍 {ed.boss_tab}：名单用这一次编队队伍 1 刚看过的（卡的位置不变），不再点开页签看。")
    ctx.log.event("team_layout", result="boss_reuse", tab=ed.boss_tab, busy=sorted(busy))
    return True


def _note_cleared(ctx: Ctx, ts: TeamScreen, i: int) -> None:
    """首领战：成员栏第 i 个人要被点下去了，记下是谁（后面的队伍沿用名单时，按它算谁还编在别的队里）。"""
    bp = ctx.services.get("boss_pool")
    if not bp or bp.get("fight") is not ctx.state.fight:
        return
    mu = list(getattr(ts, "member_units", None) or [])
    u = mu[i] if i < len(mu) else None
    if u is None:
        bp["cdoubt"] = True
    else:
        bp["cleared"].add(int(u))


def _remember_boss(ctx: Ctx, ed: Edit) -> None:
    """首领战队伍 1 看完了名单：记下来给后面的队伍用（见 _boss_reuse）。"""
    held = [u for _t, _k, c, u in ed.pool if c in ed.busy and c not in ed.selected]
    ctx.services["boss_pool"] = {"fight": ctx.state.fight, "tabs": list(ed.tabs), "full_tabs": set(ed.full_tabs),
                                 "pool": [(t, k, u, c in ed.lent) for t, k, c, u in ed.pool],
                                 "busy0": {int(u) for u in held if u is not None}, "doubt": any(u is None for u in held),
                                 "placed": {}, "cleared": set(), "cdoubt": False}


def _note_placed(ctx: Ctx, ed: Edit) -> None:
    """首领战这一队编好了：记下点上去的人（后面的队伍里他们的卡是暗的）。"""
    bp = ctx.services.get("boss_pool")
    if not bp or bp.get("fight") is not ctx.state.fight or not ed.boss_tab:
        return
    by_cid = {c: u for _t, _k, c, u in ed.pool}
    units = {by_cid.get(c) for c in ed.selected - ed.busy}
    if None in units:
        bp["cdoubt"] = bp["pdoubt"] = True
    bp["placed"][ed.boss_tab] = {int(u) for u in units if u is not None}


def _reconcile(ed: Edit, ts: TeamScreen) -> None:
    """沿用来的卡（负数编号）这一眼看见了：换成这一次真的编号（同一个角色在名单上只有一张，按认出的人对）。"""
    if not ed.syn:
        return
    syn = {u: c for _t, _k, c, u in ed.pool if c < 0 and u is not None}
    if not syn:
        return
    used = {c for _t, _k, c, _u in ed.pool if c >= 0}
    for card in ts.cards:
        old = syn.get(card.unit) if card.unit is not None else None
        if old is None or card.cid < 0 or card.cid in used:
            continue
        new = card.cid
        used.add(new)
        del syn[card.unit]
        ed.pool = [(t, k, new if c == old else c, u) for t, k, c, u in ed.pool]
        ed.queue = [(a, new if c == old else c) for a, c in ed.queue]
        for group in (ed.selected, ed.busy, ed.lent):
            if old in group:
                group.discard(old)
                group.add(new)
        if ed.pending is not None and ed.pending[1] == old:
            ed.pending = (ed.pending[0], new)


def _reuse_doubt(ed: Edit, ts: TeamScreen) -> str:
    """沿用的名单和这一眼看到的对不对得上：对得上返回空串，对不上返回原因。
    - 看得见的卡里有名单上没有的人：有人加入了没记上。
    - 属性页签里看得见的几张，先后和记下的不一样：名单的样子变了（比如排序变了）。
    - 首领战：一张卡编在别的队伍里（暗的），和我们算的不一样。
      这一队点上去的卡也写着这一队的「队伍N」（打着勾）：打勾的卡不按「编在别的队伍里」算（2026-12-09 真机：
      队伍 2 点上阿拉克涅以后，她的卡打勾、写着「队伍2」，被当成编在别的队伍里，退回了全看）。刚点过还在等对勾的那张也不比。"""
    if not ed.reuse:
        return ""
    waiting = ed.pending[1] if ed.pending is not None else None
    by_cid = {c: (t, k) for t, k, c, _u in ed.pool}
    units = {u for _t, _k, _c, u in ed.pool if u is not None}
    order = []
    for card in ts.cards:
        if card.unit is not None and card.unit not in units:
            return "名单上看见了没记上的人"
        place = by_cid.get(card.cid)
        if place is None:
            continue
        if ts.tab in ATTR_TABS and place[0] in ATTR_TABS:
            if place[0] != ts.tab:
                return f"「{TAB_CN.get(ts.tab, ts.tab)}」页签里看见了记在别的页签里的人"
            order.append(place[1])
        if ed.boss_tab and card.cid != waiting:
            if card.selected:
                if card.cid in ed.busy:          # 算的是编在别的队伍里，画面上却打着这一队的勾
                    return "有人编没编在别的队伍里，和算的不一样"
            elif card.cid not in ed.selected and bool(card.busy) != (card.cid in ed.busy):
                return "有人编没编在别的队伍里，和算的不一样"
    if order != sorted(order) or len(set(order)) != len(order):
        return f"「{TAB_CN.get(ts.tab, ts.tab)}」页签里卡的先后和记下的不一样"
    return ""


# ---------------------------------------------------------------- 问判断模块
def _plan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> None:
    """名单看全了：记下这一局现在有哪些人，问判断模块派谁（一场战斗的一次尝试只问一次），排出要点哪些卡。"""
    s, f = ctx.state, ctx.state.fight
    # 同一个角色在名单上只有一张，要么是自己的、要么是借来的（2026-12-06 用户说的）；借来的按 NPC 版的练度算。
    # 万一同一个角色认成了两张（不该有），用没见过借来图标的那张
    lent = {u: cid for _tab, _k, cid, u in ed.pool if u is not None and cid in ed.lent}
    own = {u: cid for _tab, _k, cid, u in ed.pool if u is not None and cid not in ed.lent}
    units = {**lent, **own}
    unknown = sum(1 for _tab, _k, _cid, u in ed.pool if u is None)
    if ed.boss_tab <= 1:                         # 名单以这里看到的为准（首领战第 2、3 队的名单和第 1 队是同一份）
        s.roster, s.unknown_joins = sorted(units), unknown
        s.borrowed = sorted(set(lent) - set(own))
        _remember_layout(ctx, ed, unknown)
        if ed.boss_tab == 1 and ed.reuse != "boss":
            _remember_boss(ctx, ed)
        if ed.boss_tab:
            s.boss_left = None                   # 三队要动了：记下的不算数，开打时再记（见 _start_battle）
    if not f.teams and ed.keep == "scan":         # 「普通战斗不换队」：队里是谁先前说不准，看完名单认出来了就不换
        kept = _kept_units(ed, ts)
        if kept:
            _keep(ctx, None, ts, ed, kept, "看名单认出来的")
        else:
            ed.keep = "no"
            ctx.log.say("      勾了「普通战斗不换队」，但名单上认不全队里这 5 个人是谁：这一场照常换队。")
            ctx.log.event("team_keep", result="unknown", selected=len(ed.selected - ed.busy))
    if not f.teams:
        if not s.roster:
            halt(ctx, seen, "team_no_cards", "队伍编组的名单上一个认得出来的角色都没有，停下")
        if not decide(ctx, ed.full_tabs):
            halt(ctx, seen, "team_no_answer", "判断模块没有给出能上场的队，停下")
    if ed.boss_tab and ed.boss_tab > len(f.teams):
        ed.phase = "done"
        return
    team = f.teams[max(ed.boss_tab, 1) - 1]
    want = {units[u] for u in team if u in units}
    lost = [u for u in team if u not in units]
    if lost:
        ctx.log.say(f"      判断模块要的 {names(ctx, lost)} 在名单上找不到，这几个不上。")
        ctx.log.event("team_card_lost", units=lost)
    # 首领战重打时，上一次编的三队还留在各自的页签里。这一队要的人如果还编在后面的队伍里，名单上那张卡是暗的、写着「队伍3」，
    # 怎么点都上不来（2026-12-02 真机：第 2 队要花音，花音还在上一次的第 3 队里，点了两下对勾不变，停下了）。
    # 先翻到后面把那几队清空，再回来从头编这一队。暗着的卡有时认不出是谁，所以「要的人找不到、名单上又有认不出的暗卡」也这么办。
    held = {cid for cid in ed.busy if cid not in ed.selected}
    blocked = sorted(want & held)
    hidden = bool(lost) and any(u is None and cid in held for _tab, _k, cid, u in ed.pool)
    if ed.boss_tab and (blocked or hidden):
        who = names(ctx, [u for u in team if units.get(u) in blocked]) if blocked else names(ctx, lost)
        if ed.boss_tab < 3 and not ctx.services.get("wiped"):
            ctx.log.say(f"      {who} 还编在后面的队伍里（上一次编的），在这一队点不上来：先把后面的队伍清空，再回来编队伍 {ed.boss_tab}。")
            ctx.log.event("team_wipe", tab=ed.boss_tab, blocked=[u for u in team if units.get(u) in blocked], lost=lost)
            ctx.services["wipe"] = {"origin": ed.boss_tab, "back": False, "clears": 0, "waits": 0}
            ctx.services.pop("edit", None)
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ed.boss_tab + 1}（先去把后面的队伍清空）")
            ctx.r.pause(BEAT + 0.3)
            return
        if blocked:
            ctx.log.say(f"      {who} 编在别的队伍里，点不上来，这几个不上。")
            ctx.log.event("team_card_held", units=[u for u in team if units.get(u) in blocked])
            want -= set(blocked)
    members = sum(1 for m in ts.members if m is not None)
    if members != len(ed.selected - ed.busy):    # 成员栏里有名单上没对上的人：全请下去重新上
        ed.phase = "clear"
        ed.selected.clear()
        return
    order = {cid: (ed.tabs.index(tab), k) for tab, k, cid, _u in ed.pool}
    by_place = lambda cid: order[cid]            # noqa: E731  同一个页签、同一屏里的放一起点，少翻
    ed.queue = [("drop", c) for c in sorted(ed.selected - want, key=by_place)] + [("add", c) for c in sorted(want - ed.selected, key=by_place)]
    ed.phase = "apply"


def _forced_teams(ctx: Ctx) -> list[list[int]]:
    """开发用：tools/dev/force_teams.json 里指定的队（[[角色编号 ×5], …]；文件不在、是空列表、发布版里没有 tools/dev 都等于没有）。
    只上这一局名单里有的人；一个都对不上就当没写。"""
    try:
        raw = json.loads((paths.PROJECT_ROOT / "tools" / "dev" / "force_teams.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    have = set(ctx.state.roster)
    teams = [[int(u) for u in t if int(u) in have][:5] for t in raw if isinstance(t, list)]
    return [t for t in teams if t][:3]


def pre_boss(ctx: Ctx) -> None:
    """进入区域 3、区域 5 以后（2026-12-04 你定的节点）：趁道中空闲，后台用现在手上的角色提前把这一层的首领算一遍（完整方法），
    打它的时候直接用算好的，省掉首领判断的时间。每回到地图看一次：名单、遗物、金币变了就换成新局面接着算（上一个局面的好队带过去）。
    区域 3 首领打完了不再算；最终首领只在勾了「使用门票」时算（不用门票不打它，白算）；首领是谁开局没看到就不算。"""
    s = ctx.state
    if ctx.judge is None or s.area not in (3, 5) or s.ended or s.retreat:
        return
    if s.area == 3 and s.wins.get("boss", 0) >= 1:
        return
    if s.area == 5 and not ctx.opts.spend:
        return
    note = ctx.judge.pre_boss(s, single=bool(ctx.opts.boss3) and s.area == 3)
    if note:
        ctx.log.say(f"      {note}")


def pre_marks(ctx: Ctx) -> None:
    """下一格是连结印记格子（2026-12-05 你要的）：趁道中，后台按现在的名单、遗物、金币先把五个属性的随机印记 ×3 都模拟一遍，
    到了「获得道具的机会」直接从给的三个里选，不再当场花判断时间。局面没变就不重复算。"""
    s = ctx.state
    if ctx.judge is None or s.ended or s.retreat or not hasattr(ctx.judge, "pre_marks"):
        return
    note = ctx.judge.pre_marks(s)
    if note:
        ctx.log.say(f"      {note}")


def is_single(ctx: Ctx) -> bool:
    """这一场是不是只要一队的方案（区域 3 首领，勾了「第三层首领一队过不了就重开」）。"""
    s, f = ctx.state, ctx.state.fight
    return f.kind == "boss" and s.area <= 3 and ctx.opts.boss3


def decide(ctx: Ctx, full_tabs: set[str] | None = None) -> bool:
    """问判断模块这一场（这一次打）派谁，记到这一场上。返回 False = 判断模块给不出队（输过的都排除以后凑不出别的了）。"""
    s, f = ctx.state, ctx.state.fight
    forced = _forced_teams(ctx)
    if forced:
        # 只在开发时：tools/dev/force_teams.json 里写了队伍（校准引擎时要拿指定的队去打，好和模拟逐项对），这一次就上它，不问判断模块
        f.teams, f.predicted, f.sims, f.reason = forced, {}, None, "测试指定的队（tools/dev/force_teams.json）"
        ctx.log.say(f"      ！这一场用测试指定的队（tools/dev/force_teams.json），没有问判断模块："
                    + "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(forced)))
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted={}, forced=True)
        return True
    ans = ctx.judge.team(s, single=is_single(ctx))
    if not ans.teams:
        ctx.log.say(f"      判断模块给不出能上场的队：{ans.reason or '没有说理由'}")
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=[], lost=f.lost, reason=ans.reason)
        return False
    f.teams, f.predicted, f.sims, f.reason = [list(t) for t in ans.teams], dict(ans.predicted), ans.sims, ans.reason
    who = "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(f.teams)) if len(f.teams) > 1 else names(ctx, f.teams[0])
    unknown = s.unknown_joins
    lent = len(getattr(s, "borrowed", []) or [])
    ctx.log.say(f"      名单 {len(s.roster)} 人" + (f"（其中 {lent} 个是借来的，按借来的练度算）" if lent else "")
                + (f"（另有 {unknown} 张卡没认出来，不上场）" if unknown else "")
                + f"。这一场（第 {f.attempt + 1} 次打）判断模块（{ans.method}）派：{who}。" + ("（认不出是哪一关，用的是这一层的通用队）" if ans.generic else ""))
    limit = _think_limit(ctx, f.kind)
    took = float(ans.seconds or 0.0)
    over = limit is not None and took > limit
    if limit is not None:
        ctx.services.setdefault("judge_times", []).append(
            {"kind": f.kind, "area": s.area, "seconds": round(took, 2), "limit": limit, "method": ans.method, "attempt": f.attempt})
    timing = f"判断用了 {took:.1f} 秒" + ("" if limit is None else f"（超过了 {limit:g} 秒的时限）" if over else f"（限 {limit:g} 秒）")
    ctx.log.say(f"      预计{'能赢' if ans.predicted.get('赢') else '打不过'}，用时 {ans.predicted.get('用时秒', '？')} 秒；比了 {ans.sims} 组，{timing}。{ans.reason}")
    if ans.spare:
        ctx.log.say(f"      最后 {ans.spare} 队是保险队：判断模块的方案没用到它们，万一真打起来前面没打死，它们接着上。")
    if full_tabs:
        ctx.log.say(f"      注意：「{'、'.join(TAB_CN[t] for t in sorted(full_tabs))}」页签翻了 {MAX_LIST_SCROLL} 屏还没到底，后面可能还有没看到的角色。")
    ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted=f.predicted,
                  sims=ans.sims, generic=ans.generic, roster=len(s.roster), borrowed=lent, unknown=unknown, lost=f.lost, seconds=ans.seconds, spare=ans.spare,
                  method=ans.method, limit=limit, over=over)
    return True


# ---------------------------------------------------------------- 普通战斗不换队（2026-12-06 16:06 用户要的）
def _hands(ctx: Ctx) -> int:
    """你手动操作过模拟器几次：和记队伍那时候不一样了，就说明画面被你动过（见 Ctx.hands）。"""
    return ctx.hands()


def _team_now(ctx: Ctx) -> list[int] | None:
    """单队的「队伍编组」里现在是谁：这一局里工具自己编好的、5 个人、之后你没动过模拟器；说不准返回 None。"""
    s = ctx.state
    if not s.team_now or len(s.team_now) != 5 or s.team_now_hands != _hands(ctx):
        return None
    return list(s.team_now)


def _remember_team(ctx: Ctx, members: int) -> None:
    """单队开打前记下队里是谁：派的人都上了（成员栏的人数对得上）才记，对不上记「不知道」。"""
    s, f = ctx.state, ctx.state.fight
    team = list(f.teams[0]) if f.teams and f.teams[0] else []
    s.team_now = team if team and members == len(team) else None
    s.team_now_hands = _hands(ctx)


def _keep_check(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """勾了「普通战斗不换队」：普通战斗第一次打、成员栏里已经有 5 个人，就不换人。极难、首领战、输过一次的、队里不到 5 个人：照常换队。
    返回 False = 这一眼已经处理了（再看一眼，或者已经点了），调用的人直接返回。"""
    f = ctx.state.fight
    if not (ctx.opts.keep_team and ts.boss_tab == 0 and f.kind == "normal" and f.attempt == 0 and not f.lost and not f.teams):
        ed.keep = "no"
        return True
    members = sum(1 for m in ts.members if m is not None)
    if members < 5 and ed.keep_looks < KEEP_LOOKS:
        ed.keep_looks += 1
        ctx.r.pause(0.4)
        return False
    if members < 5:
        ed.keep = "no"
        ctx.log.say(f"      勾了「普通战斗不换队」，但队伍里只有 {members} 个人：这一场照常换队。")
        ctx.log.event("team_keep", result="short", members=members)
        return True
    known = _team_now(ctx)
    if known is None:
        ed.keep = "scan"
        ctx.log.say("      勾了「普通战斗不换队」，队伍里有 5 个人，但说不准是谁（不是这一局里我编的，或者你动过模拟器）：先看一遍名单认出来再定。")
        return True
    _keep(ctx, seen, ts, ed, known, "上一场编好的队")
    return False


def _kept_units(ed: Edit, ts: TeamScreen) -> list[int] | None:
    """看完名单：盖着对勾的正好 5 张、都认得出是谁，成员栏也是 5 个人，返回这 5 个人；不然 None。"""
    by_cid = {cid: u for _t, _k, cid, u in ed.pool}
    units = [by_cid.get(c) for c in sorted(ed.selected - ed.busy)]
    members = sum(1 for m in ts.members if m is not None)
    if members == 5 and len(units) == 5 and None not in units and len(set(units)) == 5:
        return [int(u) for u in units]
    return None


def _keep(ctx: Ctx, seen: Seen | None, ts: TeamScreen, ed: Edit, units: list[int], how: str) -> None:
    """这一场就用队里现在这 5 个人：记到这一场上（输了算这一队输过的，重打时问判断模块排除它），不问判断模块、不点卡。
    首领战编队时自动装备过特别装备：这一队身上的可能被拿走了，先重新自动装备一次（勾了「编完队自动装备特别装备」才装）。
    seen 不是 None：直接接着走（点特别装备或者「战斗开始」）；是 None（看名单那条路上）：编队的后半段接着走。"""
    s, f = ctx.state, ctx.state.fight
    f.teams, f.predicted, f.sims, f.kept = [list(units)], {}, None, True
    f.reason = f"普通战斗不换队：沿用{how}"
    redo = bool(ctx.opts.equip) and s.ex_moved
    ed.keep, ed.changed = "kept", redo
    ctx.log.say(f"      普通战斗不换队（勾了这一项）：队伍里已经有 5 个人（{names(ctx, units)}，{how}），不问判断模块、不换人，直接开打"
                + ("；首领战编队时自动装备过特别装备，这一队身上的可能被拿走了，先重新自动装备一次" if redo else "") + "。输了再换队。")
    ctx.log.event("team_keep", result="kept", how=how, team=list(units), reequip=redo, area=s.area)
    st = ctx.services.get("keep_stats")
    if isinstance(st, dict):
        st["kept"] = st.get("kept", 0) + 1
    if seen is not None:
        ed.phase = "done"
        _finish(ctx, seen, ts, ed, True)


THINK_KIND = {"normal": "普通战斗", "extreme": "极难战斗", "boss": "首领战"}


def _think_limit(ctx: Ctx, kind: str | None) -> float | None:
    """这一种战斗的判断时限（秒）：选项里的判断时间 / 首领判断时间（run.py 已经照它设给判断模块）。"""
    what = THINK_KIND.get(kind or "")
    if what is None:
        return None
    try:
        return float(ctx.opts.judge_seconds()[what])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 点卡
def _visible(ts: TeamScreen, cid: int) -> ListCard | None:
    return next((c for c in ts.cards if c.cid == cid), None)


def _place(ed: Edit, cid: int) -> tuple[str, int]:
    return next((tab, k) for tab, k, c, _u in ed.pool if c == cid)


def _seek(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, cid: int) -> bool:
    """这张卡现在看不见：看现在看得见的是第几行，往它那一行翻。返回 False = 翻了好多次还是找不到，放弃这张卡。"""
    ed.seek += 1
    if ed.seek > MAX_SEEK:
        return False
    tab, seq = _place(ed, cid)
    boss = ed.boss_tab > 0
    seqs = [k for t, k, c, _u in ed.pool if t == tab and _visible(ts, c) is not None]
    if not seqs:                                 # 一张认识的卡都没看见：往下翻一行试试，再不行放弃
        if ed.seek > 3:
            return False
        _scroll(ctx, seen, ed, True, ROW_STEP[boss])
        return True
    lo, hi, row = min(seqs) // COLS, max(seqs) // COLS, seq // COLS
    down = row > hi
    if not down and lo == 0:                     # 第一行已经看得见了还没找到：不再往上拉（会拉出搜索框）
        return False
    rows = (row - hi) if down else max(1, lo - row)
    at = (tab, down, lo, hi)
    if ed.seek_at == at:                         # 上一下拖完看得见的还是那几行：那一下没拖动，换成只拖一行
        rows = 1
    ed.seek_at = at
    _scroll(ctx, seen, ed, down, max(1, rows) * ROW_STEP[boss])
    return True


def _check_pending(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """刚点的那一下成了没有。成了返回 True；还在等返回 False。
    - 认得出那张卡：看它的对勾。几眼不变补点一次，补点完还不变才停。
    - 点的是下面「当前的成员」里的人（下场）：那个人从成员栏里没了、人数少了一个才算成（2026-12-09 你说的：点成员栏里的人就能下场）。
    - 卡这一眼看不见、成员栏的人都认得出：按成员栏里有没有这个人、人数对不对来算（上场是多了他，下场是没了他）。
    - 认不出那张卡、但下面「当前的成员」那一栏多了（下场是少了）一个人：也算成了。成员栏和我们记的人数对着数，不用点之前那一眼。
      认得出那张卡的时候只看对勾：卡上没变、成员栏却变了，说明点到了别的卡，不能算成。
    - 认不出那张卡：刚点完卡上闪一圈光，盖住头像，慢电脑上闪得久。名单点完以后没翻过，卡就还在原处：原地等，不去翻名单
      （2026-12-05 玩家那台：闪光第三眼还没完，旧的做法去「名单往上翻」，把卡翻出了屏幕，再看一眼没找到就停了，
      停的理由还写成「对勾一直没有变化」）。名单翻过了才按它在第几行翻回去找。"""
    act, cid = ed.pending
    want = act == "add"
    unit = next((u for _t, _k, c, u in ed.pool if c == cid), None)
    members = sum(1 for m in ts.members if m is not None)
    expect = len(ed.selected - ed.busy) + (1 if want else -1)
    bar = _member_units(ts)
    card = _visible(ts, cid)
    if ed.pending_bar:                           # 成员栏这一眼认不全（刚下场的人那里还在动）时，只看人数，和原来看不见卡时一样
        ok = members == expect and (bar is None or unit not in bar)
    elif card is not None:
        ok = card.selected == want
    elif bar is not None and unit is not None:
        ok = (unit in bar) == want and members == expect
    else:
        tab, _k = _place(ed, cid)
        if ts.tab != tab:
            _tap_tab(ctx, seen, ed, tab)
            return False
        ok = members == expect
    if ok:
        ed.pending, ed.tries, ed.same, ed.changed, ed.pending_bar = None, 0, 0, True, False
        (ed.selected.add if want else ed.selected.discard)(cid)
        return True
    ed.tries += 1
    if ed.pending_bar:
        slot = _bar_slot(ts, unit)
        if bar is not None and slot is None and members != expect:      # 成员栏里已经没有他了，人数却不对：说不清，停下
            halt(ctx, seen, "team_tap_no_effect", "点了成员栏里的人下场，成员栏的人数和算的对不上，停下")
        ed.same += 1
        if ed.same <= CHECK_WAITS:
            ctx.r.pause(0.4)
            return False
        if not ed.retapped and slot is not None:
            ed.retapped, ed.tries, ed.same = True, 0, 0
            ctx.r.tap(seen, ts.members[slot], f"再点一次（刚才那一下没下场：成员栏第 {slot + 1} 个）", card=True)
            ctx.log.event("team_retap", act=act, unit=unit, bar=True)
            ctx.r.pause(BEAT)
            return False
        halt(ctx, seen, "team_tap_no_effect", "点了成员栏里的人，一直没下场（补点过一次），停下")
    if card is None:
        if (ed.scrolls, ed.tab_taps) != ed.tap_at:   # 点完以后名单翻过：卡不一定还在屏幕上，翻回它那一行找（翻找有自己的上限）
            tab, _k = _place(ed, cid)
            if ts.tab != tab:
                _tap_tab(ctx, seen, ed, tab)
                return False
            if not _seek(ctx, seen, ts, ed, cid):
                halt(ctx, seen, "team_card_lost", "刚点的那张卡在名单上找不到了，停下")
            return False
        if ed.tries <= GLOW_LOOKS:
            ctx.r.pause(0.5)
            return False
        halt(ctx, seen, "team_card_hidden", f"刚点的那张卡等了 {GLOW_LOOKS} 眼还认不出来，下面「当前的成员」那一栏也没变，停下")
    ed.same += 1
    if ed.same <= CHECK_WAITS:
        ctx.r.pause(0.4)
        return False
    if not ed.retapped:
        ed.retapped, ed.tries, ed.same, ed.tap_at = True, 0, 0, (ed.scrolls, ed.tab_taps)
        ctx.r.tap(seen, card.tap_box, f"再点一次（刚才那一下{'没上场' if want else '没下场'}）", card=True)
        ctx.log.event("team_retap", act=act, unit=unit)
        ctx.r.pause(BEAT)
        return False
    halt(ctx, seen, "team_tap_no_effect", "点了名单里的角色，对勾一直没有变化（补点过一次），停下")
    return False


def _next_item(ed: Edit, ts: TeamScreen) -> None:
    """下一个要点的：同是下场（或者同是上场）的里面，这一眼就点得到的先点——下场的人在成员栏里认得出、上场的卡就在眼前，
    都不用换页签、翻名单（2026-12-09）。先下场、后上场的顺序不变（队里满 5 个人时得先请下去才上得来）。"""
    if not ed.queue:
        return
    act = ed.queue[0][0]
    bar_ok = _member_units(ts) is not None
    for i, (a, c) in enumerate(ed.queue):
        if a != act:
            break
        unit = next((u for _t, _k, cc, u in ed.pool if cc == c), None)
        handy = (bar_ok and _bar_slot(ts, unit) is not None) if a == "drop" else _visible(ts, c) is not None
        if handy:
            if i:
                ed.queue.insert(0, ed.queue.pop(i))
            return


def _apply(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """照排好的顺序一张一张点。全点完返回 True。
    2026-12-09：下场直接点下面「当前的成员」里的那个人（不用去名单里找他的卡）；上场的卡这一眼看得见就在这里点，不先换到它的属性页签。"""
    _reconcile(ed, ts)
    doubt = _reuse_doubt(ed, ts)
    if doubt and doubt != ed.doubt:              # 头一次对不上：可能是刚点完、画面还没变完的那一眼。歇一下再看一眼，还对不上才退回全看
        ed.doubt = doubt
        ctx.log.event("team_layout", result="doubt_once", why=doubt)
        ctx.r.pause(BEAT)
        return False
    if doubt:
        _full_scan(ctx, ed, doubt)
        return False
    ed.doubt = ""
    if ed.pending is not None and not _check_pending(ctx, seen, ts, ed):
        return False
    if not ed.queue:
        ed.phase = "done"
        return True
    _next_item(ed, ts)
    act, cid = ed.queue[0]
    unit = next(u for _t, _k2, c, u in ed.pool if c == cid)
    if act == "drop":
        slot = _bar_slot(ts, unit) if _member_units(ts) is not None else None
        if slot is not None:
            if ctx.r.tap(seen, ts.members[slot], f"下场：{ctx.eyes.names.name(unit)}（点下面「当前的成员」里的这个人）", card=True) != "changed":
                ed.queue.pop(0)
                ed.pending, ed.tries, ed.same, ed.retapped, ed.pending_bar = (act, cid), 0, 0, False, True
                ed.tap_at = (ed.scrolls, ed.tab_taps)
            ctx.r.pause(BEAT)
            return False
    card = _visible(ts, cid)
    if card is None:
        tab, _k = _place(ed, cid)
        if ts.tab != tab:
            _tap_tab(ctx, seen, ed, tab)
            return False
        if not _seek(ctx, seen, ts, ed, cid):
            if ed.reuse:                         # 照记下的位置找不到：名单的样子变了，照原来全看一遍再点（不丢下这个人）
                _full_scan(ctx, ed, f"照记下的位置在名单里找不到{ctx.eyes.names.name(unit)}")
                return False
            ctx.log.shot(seen.img, "team_card_lost", png=True)
            ctx.log.say(f"      名单里找不到刚才看到的那张卡了（{ctx.eyes.names.name(unit)}），这一个不{'上' if act == 'add' else '下'}了，接着弄别的。")
            ctx.log.event("team_card_lost", units=[unit], act=act)
            ed.queue.pop(0)
            ed.seek, ed.seek_at = 0, None
        return False
    if act == "add" and (card.busy or card.selected) and ed.reuse:
        _full_scan(ctx, ed, f"{ctx.eyes.names.name(unit)}的卡{'编在别的队伍里' if card.busy else '已经打了勾'}，和算的不一样")
        return False
    ed.seek, ed.seek_at = 0, None
    first = act == "add" and ed.added == 0       # 上场要「想一想」的只有这一队的第一个人，后面几个是接着点
    if ctx.r.tap(seen, card.tap_box, f"{'上场' if act == 'add' else '下场'}：{ctx.eyes.names.name(unit)}", think=first, card=True) != "changed":
        ed.queue.pop(0)
        ed.pending, ed.tries, ed.same, ed.retapped, ed.tap_at = (act, cid), 0, 0, False, (ed.scrolls, ed.tab_taps)
        ed.pending_bar = False
        ed.added += act == "add"
    ctx.r.pause(BEAT)
    return False


# ---------------------------------------------------------------- 队伍定了
def _finish(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> None:
    """这一队定了：换过人就自动装备一次（勾了的话），然后翻到下一队，或者开打。"""
    f = ctx.state.fight
    members = sum(1 for m in ts.members if m is not None)
    if fill and members == 0:
        ed.empty_waits += 1
        if ed.empty_waits <= EMPTY_WAITS:
            ctx.r.pause(0.5)
            return
        halt(ctx, seen, "team_empty", "队伍编组里一个能上场的角色都没有，停下")
    back = ed.boss_tab > 0 and ctx.opts.equip and (_teams_wanted(ctx) or 0) > 1   # 几队接力：编队 1→2→3，EX 倒着装 3→2→1（后装的会拿走前面队伍身上的 EX，队伍 1 最后装、装备最好）
    if fill and ed.changed and not ed.equipped and ctx.opts.equip and not back:
        why = "首领战编队时动过特别装备" if ed.keep == "kept" else "队伍换过人"
        tap_key(ctx, seen, "team.equip", f"特别装备（{why}，重新自动装备一次）")
        return
    if back and fill and ed.changed and members:
        eb = ctx.services.get("equip_back")
        if eb is None or eb.get("fight") is not f:
            eb = ctx.services["equip_back"] = {"fight": f, "todo": set(), "done": set(), "dir": "", "taps": 0}
        eb["todo"].add(ed.boss_tab)
    if ed.boss_tab == 3:
        _note_placed(ctx, ed)                    # 开打时记下三队各是谁（下一场首领战队伍 1 沿用名单用）
    if 0 < ed.boss_tab < 3:
        _note_placed(ctx, ed)
        if ctx.r.tap(seen, BOX["team.start"], f"队伍{ed.boss_tab + 1}（队伍 {ed.boss_tab}：{f'{members} 人' if fill else '留空'}）") != "changed":
            ctx.services.pop("edit", None)
        ctx.r.pause(BEAT + 0.3)
        return
    eb = ctx.services.get("equip_back")
    if back and eb is not None and eb.get("fight") is f and eb["todo"] - eb["done"]:
        eb["dir"] = "back"
        todo = "、".join(f"队伍 {k}" for k in sorted(eb["todo"], reverse=True))
        ctx.log.say(f"      几队都编好了：EX 倒着装（{todo}），队伍 1 最后装、装备最好；装完翻回队伍 3 开打。")
        ctx.log.event("equip_back", todo=sorted(eb["todo"], reverse=True))
        _equip_back(ctx, seen, ts, eb)
        return
    _start_battle(ctx, seen, ed.boss_tab, members)


def _start_battle(ctx: Ctx, seen: Seen, boss_tab: int, members: int) -> None:
    """点「战斗开始」（首领战在队伍 3 上点）。"""
    f = ctx.state.fight
    if _hold_before_start(ctx, seen):
        return
    if not boss_tab:
        _remember_team(ctx, members)
    else:
        bp = ctx.services.get("boss_pool")
        placed = bp.get("placed", {}) if bp and bp.get("fight") is f else {}
        ok = bool(bp) and not bp.get("pdoubt") and all(k in placed for k in (1, 2, 3))
        ctx.state.boss_left = {k: sorted(placed[k]) for k in (1, 2, 3)} if ok else None
    label = f"战斗开始（首领战，队伍 3：{members} 人）" if boss_tab else f"战斗开始（{members} 人）"
    if ctx.r.tap(seen, BOX["team.start"], label) != "changed":
        f.started = time.time()
        reset(ctx)
        ctx.services["start_pressed"] = {"fight": f, "attempt": f.attempt}    # 下一眼还是队伍编组 = 没开打（见 _check_start）
        ctx.r.wait_leave(seen.page)


EQUIP_BACK_TAPS = 24          # 倒着装 EX 这一段最多点这么多下（装三队 + 来回翻页），再多就停
TAB_SETTLE = 2.0              # 点了翻页以后这么久之内画面上还是原来那一队：当成还没翻过去，等一等，不再点


def _equip_back(ctx: Ctx, seen: Seen, ts: TeamScreen, eb: dict) -> None:
    """几队接力、人都编好以后：从队伍 3 往回逐队自动装备 EX（2026-12-04 你定的：编队按 1 2 3，装备按 3 2 1，保证 1 队装备最好），
    装完翻回队伍 3 点「战斗开始」。只在队伍 2、3 上点左边那个按钮（队伍 1 上那个位置是「取消」）。"""
    tab = ts.boss_tab
    ctx.keep_going()
    if eb.get("expect") is not None and tab != eb["expect"] and time.time() - eb.get("at", 0.0) < TAB_SETTLE:
        ctx.r.pause(0.3)                         # 刚点了翻页，画面还没翻过去
        return
    eb["expect"] = None
    ed = ctx.services.get("edit")
    if eb.get("pending") == tab and ed is not None and ed.boss_tab == tab and ed.equipped:
        eb["done"].add(tab)                      # 这一队装好了（「装备确定」/ 没变化点了「取消」回来）
        eb["pending"] = None
    eb["taps"] += 1
    if eb["taps"] > EQUIP_BACK_TAPS:
        halt(ctx, seen, "equip_back_stuck", "几队接力倒着装 EX，来回点了很多下还没装完，停下")
    if eb["dir"] == "back":
        if tab in eb["todo"] and tab not in eb["done"]:
            if ed is None or ed.boss_tab != tab or eb.get("pending") != tab:
                ctx.services["edit"] = Edit(tab, phase="done", changed=True)
                eb["pending"] = tab
            tap_key(ctx, seen, "team.equip", f"特别装备（队伍 {tab}：EX 倒着装，队伍 1 最后装）")
            return
        if tab >= 2 and any(k < tab and k not in eb["done"] for k in eb["todo"]):
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{tab - 1}（EX 倒着装：回到队伍 {tab - 1}）")
            eb["expect"], eb["at"] = tab - 1, time.time()
            ctx.r.pause(BEAT + 0.3)
            return
        eb["dir"] = "fwd"
        ctx.log.event("equip_back_done", done=sorted(eb["done"], reverse=True))
    if tab < 3:
        ctx.r.tap(seen, BOX["team.start"], f"队伍{tab + 1}（EX 装好了，翻回队伍 3 开打）")
        eb["expect"], eb["at"] = tab + 1, time.time()
        ctx.r.pause(BEAT + 0.3)
        return
    members = sum(1 for m in ts.members if m is not None)
    ctx.services.pop("equip_back", None)
    _start_battle(ctx, seen, tab, members)


def _hold_before_start(ctx: Ctx, seen: Seen) -> bool:
    """测试用（选项 pause = 3，只在测试版起作用）：队伍编好、特别装备也装好了，点「战斗开始」之前等你回答。
    这段时间你（或者 Claude）可以去看 EX 装备、遗物（只看不改），看完让画面回到这个队伍编组，再回答 y；回答 q 就停下。
    每场只等一次；回答以后重新看一眼画面再接着走（画面不是队伍编组就照平常的规矩处理）。"""
    if int(getattr(ctx.opts, "pause", 0) or 0) != 3 or not paths.devmode():
        return False
    f = ctx.state.fight
    if ctx.services.get("start_held") is f:
        return False
    ctx.services["start_held"] = f
    ctx.log.shot(seen.img, "hold_start", png=True)
    ctx.log.event("hold_start")
    ans = console.ask("  测试用：队伍编好了，马上就点「战斗开始」。要看 EX 装备、遗物的话现在去看（只看不改，看完让画面回到这个队伍编组），"
                      "回答 y 接着开打，回答 q 停下：", "y")
    if ans.strip().lower() in ("q", "n", "不", "停"):
        raise Stopped("测试用的「开打前等一等」：你回答了不开打")
    ctx.log.say("      （测试）回答了继续：重新看一眼画面再点「战斗开始」")
    ctx.keep_going()
    return True


# ---------------------------------------------------------------- 特别装备
def on_equip(ctx: Ctx, seen: Seen) -> None:
    """「特别装备设定」：点「自动装备」→ 确认 →「装备确定」。自动装备的结果和现在穿的一样时「装备确定」是灰的，只能点「取消」回去。
    「自动装备」按不下去（点了没反应：队里全是 NPC 练度这类、没有能装的特别装备，2026-12-08 你说的）：点「取消」回队伍编组，不换特别装备，接着开打。
    按不下去时按钮是什么样子手上没有截图，所以按「点了页面没走」来认，不看颜色。"""
    ed = ctx.services.get("edit")
    if not ctx.services.get("auto_equipped"):
        dead = ctx.services.pop("auto_dead", None)
        if dead is not None and dead[0] is ed:      # 同一次编队里刚点过、没反应（别的编队留下的不算）
            ctx.log.say("      「自动装备」点了没反应（按不下去：比如队里全是 NPC 练度、没有能装的特别装备）：点「取消」回队伍编组，这一队不换特别装备。")
            ctx.log.event("equip_auto_dead", tab=ed.boss_tab if ed is not None else None)
            if took(tap_key(ctx, seen, "equip.cancel", "取消（「自动装备」按不下去）")) and ed is not None:
                ed.equipped = True
            return
        ctx.log.shot(seen.img, "ex_before", png=True)   # 自动装备前后各存一张：核对自动装备把哪件装到了谁身上（开发记录「EX 装备自动装备」）
        if tap_key(ctx, seen, "equip.auto", "自动装备") == "stuck":
            ctx.services["auto_dead"] = (ed,)           # 下一眼还是这一页：点「取消」
        return
    ctx.log.shot(seen.img, "ex_after", png=True)
    lit = ctx.eyes.button_lit(seen.img, BOX["equip.ok"])
    key, label = ("equip.ok", "装备确定") if lit else ("equip.cancel", "取消（装备没有变化，「装备确定」是灰的）")
    if tap_key(ctx, seen, key, label) != "changed":
        ctx.services.pop("auto_equipped", None)
        if ed is not None:
            ed.equipped = True
        # 首领战的几队装过：单队那几个人身上的特别装备可能被拿走了；单队自己装过：又是装好的（「普通战斗不换队」沿用那一队时看这个）
        ctx.state.ex_moved = (ed is not None and ed.boss_tab > 0) or ctx.services.get("equip_back") is not None


def on_autoequip(ctx: Ctx, seen: Seen) -> None:
    """「自动特别装备设定」：照玩家在游戏里选好的来（四个优先属性值按什么排、勾不勾那个勾都跟着玩家，2026-12-06 用户定），直接点「确认」。
    每次运行第一次见到时把选的是什么读出来写进记录（只读不改；以前不是四个「稀有度」就停下，玩家选了别的排序就卡住）。"""
    if not ctx.services.get("autoequip_checked"):
        ctx.services["autoequip_checked"] = True
        if ocr.available():
            norm = to_norm(seen.img)
            items = [(str(t), tuple(int(v) for v in b), float(sc)) for t, b, sc in ocr.read_items(norm) if float(sc) >= 0.5]
            got = EXS.autoequip_settings(norm, items)
            ctx.log.say(f"      「自动特别装备设定」照你在游戏里选的来：{EXS.describe_autoequip(got)}。")
            ctx.log.event("autoequip_settings", rows=got["rows"], other=got["other"])
        else:
            ctx.log.say("      「自动特别装备设定」照你在游戏里选的来（读字的组件没装好，没读出选的是什么）。")
    if tap_key(ctx, seen, "autoequip.ok", "确认（自动装备，照你选的设定）") != "changed":
        ctx.services["auto_equipped"] = True


UNIT_INFO_MAX = 6            # 编一次队里「角色详情」最多关这么多次，再弹就停下


def on_unit_info(ctx: Ctx, seen: Seen) -> None:
    """「角色详情」：编队时点名单里的人被游戏当成了长按（2026-12-04 真机：按了 0.15 秒也弹出来过）。
    点「确认」关掉，回到「队伍编组」；那一下没上场，编队那边会看出来再点一次。离开「队伍编组」时计数清零（见 reset）。"""
    n = ctx.services.get("unit_info", 0) + 1
    ctx.services["unit_info"] = n
    ctx.log.event("unit_info_closed", n=n)
    if n > UNIT_INFO_MAX:
        raise Halt(f"编这一次队，「角色详情」已经关了 {UNIT_INFO_MAX} 次还在弹，停下（点名单里的人老被当成长按）", "unit_info")
    tap_key(ctx, seen, "unit_info.ok", "确认（关掉「角色详情」：刚才点人被当成了长按）")


PAGES = {
    "dlg_unit_info": Page(on_unit_info),
    "dlg_team": Page(on_team, same_limit=90),
    "dlg_sort": Page(on_sort, stage=INSIDE, same_limit=6),
    "dlg_equip": Page(on_equip, stage=INSIDE),
    "dlg_autoequip": Page(on_autoequip, stage=INSIDE),
}
