"""子流程：三选一。战斗后的招募、遗物、连结印记——选哪个只问判断模块，这里只管读候选、点、当场记账。

候选读不出来的那几项判断模块估不了；能问的候选不到两个时选第 1 项（记成「默认」）。
"""
from __future__ import annotations

from typing import Any

from longniang_pcr.maze import events
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

BUTTON_WAITS = 6            # 页面刚出来时「选择」按钮还在飞进来：最多等这么多轮
CARD_WAITS = 4              # 卡片、图标还没到位：最多等这么多轮
SETTLE_PX = 3.0             # 三个「选择」按钮上下差这么多以内（1280×720 的像素）算卡片停稳了
SETTLE_WAITS = 8            # 卡片还没停稳（或者按钮还不到三个）：最多等这么多轮，每轮 0.25 秒；等够了照现在的读


def _buttons(ctx: Ctx, seen: Seen, what: str) -> list | None:
    """页面上的「选择」按钮。还没出来就等一等（返回 None）；等了几轮都没有就停。"""
    t = ctx.state.tmp
    btns = ctx.eyes.choose_buttons(seen.img)
    if btns:
        return btns
    t.choice_tries += 1
    if t.choice_tries > BUTTON_WAITS:
        halt(ctx, seen, "choice_no_button", f"「{what}」页面上没找到「选择」按钮，停下")
    ctx.keep_going()
    ctx.r.pause(0.6)
    return None


def _settled(ctx: Ctx, btns: list) -> bool:
    """三张卡停稳了再读（2026-12-06 排查包 183019：三张卡一张接一张滑上来，第 3 张最后到——读的时候它还低一截，
    名字一个字也没读到（两次招募、一次遗物、一次印记）；还有一次第 2 张的星星数成了 2 颗，跟读对了的名字「抗铁护甲」（★1）对不上，
    名字也就不要了）。名字、星星都按停稳以后的位置读，三个「选择」按钮跟着卡片走：不在一条线上、或者还不到三个，就等一下再看。"""
    t = ctx.state.tmp
    if t.settle_tries >= SETTLE_WAITS:
        return True
    try:
        ys = [float(b[1]) + float(b[3]) / 2 for b in btns]
    except (TypeError, ValueError, IndexError):
        return True                                  # 不是框（自测里假的按钮）：不管
    if len(ys) >= 3 and max(ys) - min(ys) <= SETTLE_PX:
        return True
    t.settle_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.25)
    return False


def _not_ready(ctx: Ctx) -> bool:
    """候选一个都没读出来：可能卡片还在飞进来。等一下再看（返回 True）；等够了就照现在读到的来。"""
    t = ctx.state.tmp
    if t.choice_tries >= CARD_WAITS:
        return False
    t.choice_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.5)
    return True


def _record(ctx: Ctx, kind: str, options: list[Any], pick: int, ch: Any) -> None:
    ctx.log.event("choice", **events.choice(种类=kind, 层=ctx.state.area, 候选=options, 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))


def on_recruit(ctx: Ctx, seen: Seen) -> None:
    """角色加入奖励：三张卡各是谁，问判断模块招哪个。"""
    s, t = ctx.state, ctx.state.tmp
    btns = _buttons(ctx, seen, "角色加入奖励")
    if btns is None or not _settled(ctx, btns):
        return
    seats = ctx.eyes.recruits(seen.img)
    if all(seat.unit is None for seat in seats) and _not_ready(ctx):
        return
    cands = [seat.unit for seat in seats]
    ch = ctx.judge.pick_unit(s, cands)
    pick = min(ch.index, len(btns) - 1)
    show = "、".join(ctx.eyes.names.name(u) if u is not None else "（没认出来）" for u in cands)
    who = ctx.eyes.names.name(cands[pick]) if pick < len(cands) and cands[pick] is not None else "没认出来的那个"
    ctx.log.say(f"      招募三选一：{show}。{ch.by}选第 {pick + 1} 个（{who}）。{ch.reason}")
    _record(ctx, "选人", cands, pick, ch)
    if tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{who}）", think=True) != "changed":
        t.choice_tries = 0
        if pick < len(cands) and cands[pick] is not None:
            s.join(cands[pick])                  # 认得出来的当场记进名单；认不出来的等「角色加入」对话框再认一次


def on_item(ctx: Ctx, seen: Seen) -> None:
    """获得道具的机会：连结印记或者迷宫遗物，三选一。"""
    s, t = ctx.state, ctx.state.tmp
    btns = _buttons(ctx, seen, "获得道具的机会")
    if btns is None or not _settled(ctx, btns):
        return
    marks = ctx.eyes.marks(seen.img)
    if any(m is not None for m in marks):
        ch = ctx.judge.pick_mark(s, marks)
        pick = min(ch.index, len(btns) - 1)
        what = marks[pick] if pick < len(marks) and marks[pick] else "没认出来的那个"
        ctx.log.say(f"      印记三选一：{'、'.join(m or '（没认出来）' for m in marks)}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
        chosen = (ch.ranking[0] if ch.ranking else {}).get("选谁") if ch.by == "判断模块" else None
        if chosen:
            ctx.log.say(f"      这个印记要自己选人的话，判断模块说选：{chosen}。")
        _record(ctx, "印记", marks, pick, ch)
        if tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{what}）", think=True) != "changed":
            t.choice_tries = 0
        return
    relics = ctx.eyes.relics(seen.img)
    if all(r is None for r in relics) and _not_ready(ctx):
        return
    if any(not isinstance(r, int) for r in relics):          # 有名字没读出来的：读到过什么字、当时的画面都留下，好查
        ctx.log.event("relic_unread", reads=getattr(ctx.eyes, "relic_reads", None), relics=[r if not isinstance(r, int) else "ok" for r in relics])
        if not ctx.services.get("relic_unread_shot"):
            ctx.services["relic_unread_shot"] = True
            ctx.log.shot(seen.img, "relic_unread", png=True)
    if getattr(ctx.opts, "high_star", False):              # 「选遗物奖励只选高星」：判断模块只在最高星的几件里挑
        ch = ctx.judge.pick_relic(s, relics, stars=getattr(ctx.eyes, "relic_stars", None), high_star=True)
    else:
        ch = ctx.judge.pick_relic(s, relics)
    pick = min(ch.index, len(btns) - 1)
    show = "、".join(relic_text(ctx, r) for r in relics)
    what = relic_text(ctx, relics[pick]) if pick < len(relics) else "？"
    ctx.log.say(f"      遗物三选一：{show}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
    _record(ctx, "选遗物", relics, pick, ch)
    if tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{what}）", think=True) != "changed":
        t.choice_tries = 0
        if pick < len(relics) and relics[pick] is not None:
            s.gain_relic(relics[pick])           # 当场记下；连系列都没认出来的记不了，之后地图上的遗物数会对不上、照少一件算


def relic_text(ctx: Ctx, relic: Any) -> str:
    """一件遗物给人看的写法。"""
    if relic is None:
        return "（没认出来）"
    if isinstance(relic, dict):
        return f"{relic.get('系列', '？')}系列 {relic.get('标记', '？')} 标记（名字没读出来）"
    row = ctx.eyes.relic_table.get(relic) if isinstance(getattr(ctx.eyes, "relic_table", None), dict) else None
    return str(row["名字"]) if row else f"遗物 {relic}"


PAGES = {
    "recruit_pick": Page(on_recruit, stage=INSIDE, same_limit=4),
    "relic_pick": Page(on_item, stage=INSIDE, same_limit=4),
}
