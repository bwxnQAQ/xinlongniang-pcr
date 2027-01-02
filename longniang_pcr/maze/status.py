"""「现在的状况」：把这一局手里的迷宫遗物照画面重读一遍。

什么时候读（2026-12-02 定的规矩：角色和遗物要实时把握，拿不准的清单不许拿去问判断模块）：
- 接手进行中的一局（包括停下以后再接着打、打输了重开程序再打）：前面拿过什么没看到，一定先读；
- 地图上写的遗物数和自己记的对不上，或者有哪一件当时名字没读出来。
读法：地图左下的「迷宫遗物」→ 一屏一屏往上拖，把名字和遗物名单对上 → 件数和地图上的数一样才算数 →「关闭」。
读不全（件数对不上、有名字认不出）就关掉窗口、等你停手，从头再读一遍，一共最多读 READ_TRIES 遍；还读不全才停下，不带着一份对不上的清单往下打
（2027-01-01 排查包 201710：读到一半有人拖了列表、关了窗口，以前一次没读全就停了）。
名单（角色）不在这里读：每场战斗编队时都会照「队伍编组」重读一遍。
"""
from __future__ import annotations

from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, someone_moving, tap_key
from longniang_pcr.maze.loop import Ctx, Page

SWIPE = ((640.0, 500.0), (640.0, 262.0))     # 往上拖一排（一排卡片高 251）：一次只露出一排新的，不会跳过
MAX_SWIPES = 14                              # 一局最多三十来件遗物 = 十来排
BOTTOM_LOOKS = 2                             # 连着这么多次拖完没有新名字 = 到底了
UNREAD_LOOKS = 3                             # 同一屏上有名字认不出来，最多重看这么多次
READ_TRIES = 3                               # 一遍没读全就从头再读，一共最多读这么多遍


def needed(ctx: Ctx) -> bool:
    """现在要不要去读一遍遗物。"""
    s = ctx.state
    if s.stage < INSIDE or ctx.services.get("status_gave_up"):
        return False
    return not s.relics_trusted()


def open_from_map(ctx: Ctx, seen: Seen) -> bool:
    """在地图上点「迷宫遗物」。返回 True = 这一步用掉了（点了，或者画面变了）。"""
    s = ctx.state
    n = int(ctx.services.get("status_tries", 0))
    why = (f"从头再读一遍，第 {n + 1} 遍" if n else "接手的一局，先看手里有哪些遗物" if s.took_over and not s.relics_seen
           else f"地图上写着 {s.hud.relics} 件遗物、我记的是 {len(s.relics)} 件，重读一遍")
    ctx.services["status_read"] = {"found": [], "swipes": 0, "idle": 0, "unread": 0, "last": [], "dragged": False}
    tap_key(ctx, seen, "map.relics", f"迷宫遗物（{why}）")
    return True


def closed_by_itself(ctx: Ctx, seen: Seen) -> bool:
    """回到了地图，可遗物还没读完、我也没点过「关闭」：窗口是你关的（或者你按了别的）。没读完的不算数，先让手，再从头读。
    返回 True = 这一步先让手，别的不做。窗口根本没打开过（一件都没读到）不算。"""
    job = ctx.services.pop("status_read", None)
    if not job or not job["found"]:
        return False
    _count_try(ctx, seen, f"「现在的状况」读到 {len(job['found'])} 件遗物的时候，窗口自己关了")
    someone_moving(ctx, "「现在的状况」还没读完，窗口自己关了")
    ctx.keep_going()
    return True


def on_status(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    job = ctx.services.get("status_read")
    if job is None:                              # 不是我要看的（手动点开的，或者读完了还没关掉）：关掉
        tap_key(ctx, seen, "status.close", "关闭（「现在的状况」看完了）")
        return
    got = ctx.eyes.status_relics(seen.img)
    if got is None:
        _fail(ctx, seen, "「现在的状况」上的字读不了：读字的组件没装好，遗物清单没法核对", "status_blind")
    if not got and not job["found"] and not job.get("tabbed"):
        job["tabbed"] = True                     # 一件都没读到：也许停在「角色」页签上
        tap_key(ctx, seen, "status.tab_relics", "迷宫遗物页签（这一屏上没看到遗物）", release=False)   # 换页签：本来就还是这一页
        return
    bad = [t for rid, t in got if rid is None]
    if bad:
        job["unread"] += 1
        if job["unread"] <= UNREAD_LOOKS:
            ctx.r.pause(0.6)
            ctx.keep_going()
            return
        _again(ctx, seen, "「现在的状况」里有遗物的名字认不出来：" + "、".join(bad[:4]))
        return
    job["unread"] = 0
    now = [rid for rid, _t in got]
    new = [rid for rid in now if rid not in job["found"]]
    last, job["last"] = job["last"], now
    back = bool(not new and last and now and job["found"].index(now[0]) < job["found"].index(last[0]))     # 往上拖，露出来的却是前面的：列表往回走了
    still = set(now) <= set(last) or set(last) <= set(now)              # 露出来的还是那几件（有一两件这一眼没读到也算）：没动，或者到底了
    job["found"] += new
    want = s.hud.relics
    dragged, job["dragged"] = job["dragged"], False
    job["idle"] = 0 if new or not still else job["idle"] + (1 if dragged else 0)      # 只数真的拖了、列表却没动的那几次
    short = want is not None and len(job["found"]) < want
    done = (want is not None and not short) or job["idle"] >= BOTTOM_LOOKS
    if short and not done and dragged and not new and (still or back):      # 还差着呢，列表却没动 / 往回走了：多半是有人在动。先让手，再看一眼接着拖
        ctx.log.event("relics_reread_idle", back=back, found=len(job["found"]), want=want)
        someone_moving(ctx, "遗物列表往上拖了一下，" + ("它却往回走了" if back else "它没动"))
        ctx.keep_going()
        return
    if not done and job["swipes"] < MAX_SWIPES:
        job["swipes"] += 1
        job["dragged"] = ctx.r.swipe(seen, SWIPE[0], SWIPE[1], f"遗物列表往上拖一排（已经读到 {len(job['found'])} 件"
                                     + (f"，地图上写着 {want} 件）" if want is not None else "）"), duration=0.55, hold_end=0.3) != "changed"
        return
    found = job["found"]
    if want is not None and len(found) != want:
        _again(ctx, seen, f"「现在的状况」里读到 {len(found)} 件遗物，地图上写着 {want} 件，对不上")
        return
    _apply(ctx, found)
    ctx.services.pop("status_read", None)
    ctx.services.pop("status_tries", None)
    tap_key(ctx, seen, "status.close", "关闭（遗物读完了）")


def _count_try(ctx: Ctx, seen: Seen, why: str) -> int:
    """这一遍没读全：记一次；读满 READ_TRIES 遍还不行就停下。"""
    n = ctx.services["status_tries"] = int(ctx.services.get("status_tries", 0)) + 1
    ctx.log.shot(seen.img, "relics_reread_failed", png=True)
    ctx.log.event("relics_reread_failed", n=n, why=why, want=ctx.state.hud.relics)
    if n >= READ_TRIES:
        ctx.services.pop("status_tries", None)
        _fail(ctx, seen, f"{why}（从头读了 {n} 遍都没读全）")
    return n


def _again(ctx: Ctx, seen: Seen, why: str) -> None:
    """这一遍没读全：关掉窗口，回到地图等你停手，再从头读。"""
    n = _count_try(ctx, seen, why)
    ctx.services.pop("status_read", None)
    ctx.services["relics_recount"] = True        # 地图上的遗物数也重新认一次：以前读大了的话，这一次比它小也信（见 map._read_hud）
    ctx.log.say(f"      {why}。先关掉窗口，从头再读一遍（一共最多读 {READ_TRIES} 遍，这是第 {n} 遍没读全）。")
    if tap_key(ctx, seen, "status.close", "关闭（遗物没读全，从头再读）") != "changed":
        someone_moving(ctx, "遗物清单没读全")


def _apply(ctx: Ctx, found: list[int]) -> None:
    s = ctx.state
    table = getattr(ctx.eyes, "relic_table", None) or {}
    before = list(s.relics)
    s.relics = list(found)
    s.tmp.fresh_relics.clear()
    s.relics_seen = True
    s.check_counts()
    name = lambda r: str((table.get(r) or {}).get("名字") or r)   # noqa: E731
    ctx.log.say(f"      照「现在的状况」核对了遗物，这一局手里有 {len(found)} 件：" + "、".join(name(r) for r in found) + "。")
    ctx.log.event("relics_reread", relics=list(found), before=[r if isinstance(r, int) else "?" for r in before])


def _fail(ctx: Ctx, seen: Seen, what: str, tag: str = "status_unread") -> None:
    ctx.services.pop("status_read", None)
    halt(ctx, seen, tag, what + "。遗物清单拿不准就不往下打，停下")


PAGES = {
    # 不限阶段：程序一开始游戏就停在这个窗口上（上次读到一半停下的）也先关掉，回到地图再照常接手。一屏一屏拖着读，同一个页面上要做很多步
    "dlg_status": Page(on_status, same_limit=MAX_SWIPES + 10),
}
