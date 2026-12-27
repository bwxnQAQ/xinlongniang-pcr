"""子流程：三选一。战斗后的招募、遗物、连结印记——选哪个只问判断模块，这里只管读候选、点、当场记账。

候选读不出来的那几项判断模块估不了；能问的候选不到两个时选第 1 项（记成「默认」）。
"""
from __future__ import annotations

import json
from typing import Any

from longniang_pcr.judge.answers import Choice
from longniang_pcr.maze import events
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

BUTTON_WAITS = 6            # 页面刚出来时「选择」按钮还在飞进来：最多等这么多轮
CARD_WAITS = 4              # 卡片、图标还没到位：最多等这么多轮
SETTLE_PX = 3.0             # 三个「选择」按钮上下差这么多以内（1280×720 的像素）算卡片停稳了
SETTLE_WAITS = 8            # 卡片还没停稳（或者按钮还不到三个）：最多等这么多轮，每轮 0.25 秒；等够了照现在的读（每个三选一页面重新数）
COLUMNS = (271.0, 641.0, 1011.0)    # 三选一三个「选择」按钮中心的 x（1280×720；2026-12-08、12-15 的截图上量的，间距 370 = 选项的间距）
COLUMN_TOL = 60.0                   # 按钮中心离那一列这么近以内算那一列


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


def _choose_box(btns: list, index: int) -> tuple[int, Any, str]:
    """判断模块选的第 index 张卡，点哪个「选择」：(第几张, 框, 说明)。

    2026-12-27（「攒着」第 15 条）：按钮按位置对上是第几列。以前按认出来的顺序数，有闪光扫过的那个按钮这一眼认不出来，
    少一个就数错——12-15 判断模块选第 3 件（★2），点成了第 2 件；12-08 中间那个没认出来时，选第 2 个会点到第 3 个。
    那一列的按钮没认出来：照同一行别的按钮的高度、这一列的位置点，说明里写一句。按钮对不上这三列（不是平常的三选一、或者自测里假的按钮）照老办法数。"""
    try:
        cols: list[Any] = [None] * len(COLUMNS)
        for b in btns:
            cx = float(b[0]) + float(b[2]) / 2
            i = min(range(len(COLUMNS)), key=lambda k: abs(COLUMNS[k] - cx))
            if abs(COLUMNS[i] - cx) > COLUMN_TOL:
                raise ValueError("按钮不在三列上")
            if cols[i] is None:
                cols[i] = b
        ref = next(b for b in cols if b is not None)
    except (TypeError, ValueError, IndexError, StopIteration):
        pick = min(index, len(btns) - 1)
        return pick, btns[pick], ""
    pick = max(0, min(int(index), len(COLUMNS) - 1))
    if cols[pick] is not None:
        return pick, cols[pick], ""
    w, h = float(ref[2]), float(ref[3])
    box = (COLUMNS[pick] - w / 2, float(ref[1]), w, h)
    return pick, box, f"第 {pick + 1} 个的「选择」按钮这一眼没认出来（可能正好有闪光扫过），照第 {pick + 1} 列的位置点"


def _say_column(ctx: Ctx, kind: str, pick: int, note: str, found: int) -> None:
    if note:
        ctx.log.say(f"      {note}。")
        ctx.log.event("choose_by_column", 种类=kind, 选=pick, 认出=found)


def _not_ready(ctx: Ctx) -> bool:
    """候选一个都没读出来：可能卡片还在飞进来。等一下再看（返回 True）；等够了就照现在读到的来。"""
    t = ctx.state.tmp
    if t.choice_tries >= CARD_WAITS:
        return False
    t.choice_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.5)
    return True


AGAIN = "上一下点了「选择」没成，照刚才选的再点一次（不重新判断）"


def _key(options: list[Any]) -> str:
    return json.dumps(options, ensure_ascii=False, sort_keys=True, default=str)


def _again(ctx: Ctx, kind: str, options: list[Any]) -> Choice | None:
    """上一下点「选择」页面一直没走（补发抬手也没走）：同一道题再见到时照上次选的再点，不重新判断
    （2026-12-08 排查包 132931：重新判断花了 17 秒，前两项只差 0.001 分，换成了另一个人）。"""
    last = ctx.state.tmp.stuck_pick
    if last is not None and last[0] == kind and last[1] == _key(options):
        return Choice(last[2], reason=AGAIN, seconds=0.0)
    return None


def _after(ctx: Ctx, kind: str, options: list[Any], pick: int, res: str) -> bool:
    """点完「选择」以后：点成了返回 True（调用的地方接着记账）。
    页面一直没走（"stuck"）：先不记账（以前点完就记进名单，第二次判断时把没选上的人当成已经有了），记下选的第几个，下一眼照它再点。"""
    t = ctx.state.tmp
    t.settle_tries = 0                               # 「等卡片停稳」每个三选一页面重新数（V1.10 写的是换页就清，以前漏了：一局里用完 8 轮就不再等）
    if res == "stuck":
        t.stuck_pick = (kind, _key(options), pick)
        ctx.log.say(f"      这一下没点成（补发抬手以后页面还在）：先不记账，下一眼还点第 {pick + 1} 个，不重新判断。")
        ctx.log.event("choice_stuck", 种类=kind, 选=pick)
        return False
    t.stuck_pick = None
    t.choice_tries = 0
    return res != "changed"


def _record(ctx: Ctx, kind: str, options: list[Any], pick: int, ch: Any) -> None:
    ctx.log.event("choice", **events.choice(种类=kind, 层=ctx.state.area, 候选=options, 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))


def on_recruit(ctx: Ctx, seen: Seen) -> None:
    """角色加入奖励：三张卡各是谁，问判断模块招哪个。"""
    s = ctx.state
    btns = _buttons(ctx, seen, "角色加入奖励")
    if btns is None or not _settled(ctx, btns):
        return
    seats = ctx.eyes.recruits(seen.img)
    if all(seat.unit is None for seat in seats) and _not_ready(ctx):
        return
    cands = [seat.unit for seat in seats]
    ch = _again(ctx, "选人", cands) or ctx.judge.pick_unit(s, cands)
    pick, box, note = _choose_box(btns, ch.index)
    show = "、".join(ctx.eyes.names.name(u) if u is not None else "（没认出来）" for u in cands)
    who = ctx.eyes.names.name(cands[pick]) if pick < len(cands) and cands[pick] is not None else "没认出来的那个"
    ctx.log.say(f"      招募三选一：{show}。{ch.by}选第 {pick + 1} 个（{who}）。{ch.reason}")
    _record(ctx, "选人", cands, pick, ch)
    _say_column(ctx, "选人", pick, note, len(btns))
    res = tap_wait(ctx, seen, box, f"选择第 {pick + 1} 个（{who}）", think=True)
    if _after(ctx, "选人", cands, pick, res) and pick < len(cands) and cands[pick] is not None:
        s.join(cands[pick])                      # 点成了才记进名单（认得出来的）；认不出来的等「角色加入」对话框再认一次


def on_item(ctx: Ctx, seen: Seen) -> None:
    """获得道具的机会：连结印记或者迷宫遗物，三选一。"""
    s = ctx.state
    btns = _buttons(ctx, seen, "获得道具的机会")
    if btns is None or not _settled(ctx, btns):
        return
    marks = ctx.eyes.marks(seen.img)
    if any(m is not None for m in marks):
        ch = _again(ctx, "印记", marks) or ctx.judge.pick_mark(s, marks)
        pick, box, note = _choose_box(btns, ch.index)
        what = marks[pick] if pick < len(marks) and marks[pick] else "没认出来的那个"
        ctx.log.say(f"      印记三选一：{'、'.join(m or '（没认出来）' for m in marks)}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
        chosen = (ch.ranking[0] if ch.ranking else {}).get("选谁") if ch.by == "判断模块" else None
        if chosen:
            ctx.log.say(f"      这个印记要自己选人的话，判断模块说选：{chosen}。")
        _record(ctx, "印记", marks, pick, ch)
        _say_column(ctx, "印记", pick, note, len(btns))
        _after(ctx, "印记", marks, pick, tap_wait(ctx, seen, box, f"选择第 {pick + 1} 个（{what}）", think=True))
        return
    relics = ctx.eyes.relics(seen.img)
    if all(r is None for r in relics) and _not_ready(ctx):
        return
    if any(not isinstance(r, int) for r in relics):          # 有名字没读出来的：读到过什么字、当时的画面都留下，好查
        ctx.log.event("relic_unread", reads=getattr(ctx.eyes, "relic_reads", None), relics=[r if not isinstance(r, int) else "ok" for r in relics])
        if not ctx.services.get("relic_unread_shot"):
            ctx.services["relic_unread_shot"] = True
            ctx.log.shot(seen.img, "relic_unread", png=True)
    ch = _again(ctx, "选遗物", relics)
    if ch is not None:
        pass
    elif getattr(ctx.opts, "high_star", False):            # 「选遗物奖励只选高星」：判断模块只在最高星的几件里挑
        ch = ctx.judge.pick_relic(s, relics, stars=getattr(ctx.eyes, "relic_stars", None), high_star=True)
    else:
        ch = ctx.judge.pick_relic(s, relics)
    pick, box, note = _choose_box(btns, ch.index)
    show = "、".join(relic_text(ctx, r) for r in relics)
    what = relic_text(ctx, relics[pick]) if pick < len(relics) else "？"
    ctx.log.say(f"      遗物三选一：{show}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
    _record(ctx, "选遗物", relics, pick, ch)
    _say_column(ctx, "选遗物", pick, note, len(btns))
    res = tap_wait(ctx, seen, box, f"选择第 {pick + 1} 个（{what}）", think=True)
    if _after(ctx, "选遗物", relics, pick, res) and pick < len(relics) and relics[pick] is not None:
        s.gain_relic(relics[pick])               # 点成了当场记下；连系列都没认出来的记不了，之后地图上的遗物数会对不上、照少一件算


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
