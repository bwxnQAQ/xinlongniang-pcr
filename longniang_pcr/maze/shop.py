"""子流程：商店。每一批货先从上到下看全，再按期望买（shopplan.py：每一步比「买哪几件、买完离店还是更新」哪样期望分最高），
买一件 / 更新一批 / 关闭，每次只做一步。

「购买确认」先核对再点：花的是阿尔法金币、持有数和买完剩的数读得出来、差额正好是商品上的价格；对不上就「取消」。
「更新确认」同样：花的是阿尔法金币、要花多少读得出来而且不超过上限。买到的遗物当场记进这一局的遗物清单。

点了「购买确认」上的「确认」以后，游戏常常先回到商店页转一会儿「数据连接中」，过一两秒才弹「购买完毕」（2026-12-06 排查包：
网络慢一点就这样）。这时候看到商店页，那一件是「在路上」：等「购买完毕」；商店页上的金币要是已经少了正好那个价，就当场记成买到了。
以前把这种当成「点了购买没买成」，买到的不记、失败数满 4 次就离店（第三层、最后一个区域都因为这个早早走了，金币没花完）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from longniang_pcr.maze import events, shopplan
from longniang_pcr.ops import rules
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision import shop as SH
from longniang_pcr.maze.common import BEAT, tap_key, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

SHOP_DRAG = ((434.0, 520.0), (434.0, 330.0))     # 把商品列表往上拖一截：从哪到哪
MAX_SWIPES = 24
MAX_MISSES = 4
BLUR_WAITS = 6
BOUGHT_WAITS = 12                                # 点过确认、还没见到「购买完毕」时，商店页上最多等这么多眼（每眼隔半秒多）
SETTLE_WAITS = 4                                 # 照金币记上以后，再等「购买完毕」这么多眼（等不来就接着买，它多半不弹了）
HUNT_MAX = 6                                     # 打算买的那件这一眼里没有：最多拖这么多下去找，找不到就不买它了


@dataclass
class Visit:
    """逛这一家店逛到哪了。"""
    refreshes: int = 0
    bought: list[list] = field(default_factory=list)
    skip: set[tuple] = field(default_factory=set)        # 核对金额没对上的商品，这家店里不再买
    pending: dict[str, Any] | None = None                # 刚点了「购买」的那一件
    refresh_wait: bool = False                           # 刚点了「更新」
    no_refresh: bool = False
    blur: int = 0
    swipes: int = 0
    misses: int = 0
    closing: bool = False
    hands: int = -1                                      # 看这家店的时候你动过模拟器几次：又动过，货单就不一定还对（见 _recheck）
    coins: int | None = None
    spent: int = 0
    said: bool = False
    need_top: bool = True                                # 刚进来 / 刚更新完：先确认列表停在最上面
    top_tries: int = 0
    bottom: bool = False
    drag_from: list[int] | None = None
    settle: int = 0                                      # 照金币记上了一件、「购买完毕」还没弹：再等几眼，别急着点下一件（点到一半它弹出来）
    catalog: list[list[list]] | None = None              # 这一批货，一排一排从上往下（先看全了再买：买哪几件要看整批）
    complete: bool = False                               # 这一批货看到底了
    batch_bought: list[tuple] = field(default_factory=list)   # 这一批里买到的（种类、星数、价格）
    missing: set[tuple] = field(default_factory=set)     # 这一批里打算买、拖来拖去也没找到的（不再找它）
    hunt: int = 0
    planner: Any = None                                  # shopplan.Planner：进店算一次
    plan_said: bool = False


def _visit(ctx: Ctx) -> Visit:
    v = ctx.services.get("shop")
    if v is None:
        v = ctx.services["shop"] = Visit()
    return v


def _recheck(ctx: Ctx, v: Visit) -> None:
    """逛到一半你动过模拟器：可能是你买走了几件、更新过，也可能已经换了一家店。记着的货单不要了，从最上面重新看；
    打算买到一半的那一件也不算了（2026-12-31 以前只在工具自己点「更新」「退出商店」时才换货单，见 map._drop_leftovers）。"""
    n = ctx.hands()
    was, v.hands = v.hands, n
    if was < 0 or was == n:
        return
    v.said, v.refresh_wait, v.pending, v.settle, v.closing = False, False, None, 0, False
    v.need_top, v.top_tries, v.bottom, v.drag_from, v.blur, v.misses = True, 0, False, None, 0, 0
    v.catalog, v.complete, v.batch_bought, v.missing, v.hunt, v.plan_said = None, False, [], set(), 0, False
    v.swipes = 0
    ctx.log.say("      逛店逛到一半你动过模拟器：货可能变了，从最上面重新看一遍再算。")
    ctx.log.event("shop_recheck", area=ctx.state.area, bought=len(v.bought), refreshes=v.refreshes)


def _note(v: Visit) -> str:
    n_relic = sum(1 for b in v.bought if b[0] == "relic")
    n_char = len(v.bought) - n_relic
    parts = ([f"遗物 {n_relic} 个"] if n_relic else []) + ([f"随机印记 {n_char} 个（多 {n_char} 名角色）"] if n_char else [])
    return (("买了 " + "、".join(parts)) if parts else "什么都没买") + (f"，更新 {v.refreshes} 次" if v.refreshes else "") \
        + f"，一共花了 {v.spent:,} 金币" + (f"，还剩 {v.coins:,}" if v.coins is not None else "")


def _close(ctx: Ctx, seen: Seen, why: str) -> None:
    v = _visit(ctx)
    if not v.closing:
        v.closing = True
        ctx.log.say(f"      这家商店：{_note(v)}。（{why}）")
        ctx.log.event("shop_done", area=ctx.state.area, bought=v.bought, refreshes=v.refreshes, spent=v.spent, coins=v.coins,
                      skipped=[list(k) for k in v.skip], why=why)
    tap_key(ctx, seen, "shop.close", "关闭（商店逛完了）")


def _record(ctx: Ctx, v: Visit, pend: dict[str, Any], how: str = "") -> None:
    """买到了一件：记进这家店买的、花的钱、这一局的遗物清单。同一件只记一次（pend["done"]）。"""
    s = ctx.state
    pend["done"] = True
    kind, stars, series, _role, price, _state = pend["item"]
    v.bought.append(pend["item"][:5])
    v.batch_bought.append((kind, stars if kind == "relic" else 0, price))
    v.spent += price
    v.coins = pend.get("left", v.coins)
    s.hud.coins = v.coins
    if kind == "relic" and series:               # 买到的遗物当场记下（名字没读，记系列和标记数）；印记招来的人等「角色加入」再认
        s.gain_relic({"系列": CD.SERIES_CN[series], "标记": max(1, stars)})
    ctx.log.event("choice", **events.choice(种类="商店", 层=s.area, 候选=[pend["text"]], 选=0, 谁定的="规则", 模拟=None,
                                            理由=pend.get("why", ""), 耗时=0.0))
    ctx.log.event("shop_buy", item=pend["item"][:5], left=pend.get("left"), n=len(v.bought), how=how)


def _rows(view: Any) -> list[list[list]]:
    """这一眼里看得到价格的几排，每排从左到右。"""
    rows: list[list[list]] = [[] for _ in view.rows]
    for it in sorted(view.items, key=lambda i: (i.row, i.col)):
        if 0 <= it.row < len(rows):
            rows[it.row].append(it.as_list())
    return [r for r in rows if r]


def _merge(catalog: list[list[list]] | None, rows: list[list[list]]) -> list[list[list]]:
    """把这一眼的几排接到已经看过的后面：上一眼最后几排和这一眼开头几排（按价格、能不能买比——种类有时读不出来）对得上的是同一排，
    只接后面新露出来的；同一排里上一眼没认出来的种类、星数用这一眼的补上。"""
    if not catalog:
        return [list(map(list, r)) for r in rows]
    sig = lambda row: tuple((it[4], it[5]) for it in row)            # noqa: E731
    k = next((k for k in range(min(len(catalog), len(rows)), 0, -1)
              if [sig(r) for r in catalog[-k:]] == [sig(r) for r in rows[:k]]), 0)
    for i in range(k):
        old, new = catalog[len(catalog) - k + i], rows[i]
        for j in range(min(len(old), len(new))):
            if (old[j][0] is None and new[j][0] is not None) or (old[j][0] == "relic" and not old[j][1] and new[j][1]):
                old[j] = list(new[j])
    return catalog + [list(map(list, r)) for r in rows[k:]]


def _remaining(v: Visit) -> list[list]:
    """这一批货里还没买的：看全时记下的，减掉这一批买到的。"""
    left = [list(x) for row in (v.catalog or []) for x in row]
    for kind, stars, price in v.batch_bought:
        for x in left:
            if x[0] == kind and (x[1] if kind == "relic" else 0) == stars and x[4] == price and x[5] in ("buy", "poor"):
                x[5] = "sold"
                break
    return left


def _key(g: shopplan.Goods) -> tuple:
    return (g.kind, g.stars, g.price)


def _matches(it: Any, g: shopplan.Goods) -> bool:
    return it.state == "buy" and it.kind == g.kind and (it.stars if it.kind == "relic" else 0) == g.stars and it.price == g.price


def _summary(rest: list[list]) -> str:
    n: dict[str, int] = {}
    for kind, stars, _se, _ro, _price, state in rest:
        if state not in ("buy", "poor"):
            continue
        name = (f"{'★' * stars}遗物" if stars else "遗物") if kind == "relic" else {"random": "随机印记", "choose": "选择印记"}.get(kind or "", "认不出的")
        n[name] = n.get(name, 0) + 1
    return "、".join(f"{k}×{c}" if c > 1 else k for k, c in n.items()) or "没有能买的"


def on_shop(ctx: Ctx, seen: Seen) -> None:
    s, r = ctx.state, ctx.r
    cfg = ctx.cfg["maze"]["shop"]
    if not cfg.get("buy", True):
        tap_key(ctx, seen, "shop.close", "关闭（设置里关了商店购买，不买东西）")
        return
    v = _visit(ctx)
    _recheck(ctx, v)
    if v.closing:
        tap_key(ctx, seen, "shop.close", "关闭（商店逛完了）")
        return
    ctx.keep_going()                             # 在这一页上要做很多步，原地不动由下面各自的上限管
    pend = v.pending
    if pend is not None and pend.get("confirmed") and not pend.get("done"):
        # 「确认」点过了还没见到「购买完毕」：游戏多半在转「数据连接中」，这一件在路上，不算没买成
        now = ctx.eyes.shop(seen.img).coins
        if now is not None and pend.get("left") is not None and now == pend["left"]:
            _record(ctx, pend=pend, v=v, how="金币对上了（「购买完毕」还没出来）")
            v.pending, v.settle = None, SETTLE_WAITS
            r.pause(0.5)                         # 「购买完毕」可能马上就弹：先别点别的，下一眼再说
            return
        pend["waits"] = pend.get("waits", 0) + 1
        if pend["waits"] <= BOUGHT_WAITS:
            r.pause(0.5)
            return
        ctx.log.say(f"      点了「确认」买 {pend['text']}，等了一会儿既没弹「购买完毕」、金币也没少（还是 {now}）：当它没买成。")
        ctx.log.event("shop_buy_lost", item=pend["item"][:5], coins=now, left=pend.get("left"))
        v.misses += 1
        v.pending = None
    elif pend is not None:
        if not pend.get("done"):                 # 点了「购买」却没买成（对话框没弹出来，或者取消了）
            v.misses += 1
        v.pending = None
    if v.settle > 0:
        v.settle -= 1
        r.pause(0.5)
        return
    v.refresh_wait = False
    view = ctx.eyes.shop(seen.img)
    r.pause(0.25)                                # 列表拖完会回弹、买完东西会重新排：隔一小会儿再看一眼，两眼一样才动手
    again = ctx.eyes.shop(r.look().img)
    steady = again.rows == view.rows and [it.as_list() for it in again.items] == [it.as_list() for it in view.items]
    if not steady or not view.rows or any(it.state == "unknown" or (it.state != "sold" and it.price is None) for it in view.items):
        v.blur += 1
        if v.blur <= BLUR_WAITS:
            r.pause(0.4)
            return
        ctx.log.shot(seen.img, "shop_unreadable", png=True)
        _close(ctx, seen, "商品看不清，不买了")
        return
    v.blur = 0
    if view.coins is not None:
        v.coins = view.coins
        s.hud.coins = view.coins
    # 商品是一排一排的，一眼最多看全两排的价格：从最上面往下扫，这一眼里有要买的就买，没有就往下拖一截；拖到底还没有才考虑更新 / 离开
    if v.need_top:
        if (len(view.rows) == 1 and abs(view.rows[0] - SH.ROW_TOP) <= 4) or v.top_tries >= 3:
            v.need_top = False
        else:
            v.top_tries += 1
            v.swipes += 1
            r.swipe(seen, SHOP_DRAG[1], (SHOP_DRAG[0][0], SHOP_DRAG[0][1] + 70.0), "把商品列表拖回最上面", duration=0.5, hold_end=0.3)
            r.pause(BEAT + 0.3)
            return
    if v.drag_from is not None:                  # 上一步往下拖过：画面一点没动，说明已经到底了
        v.bottom = v.bottom or view.rows == v.drag_from
        v.drag_from = None
    at_bottom = v.bottom or view.rows[-1] >= SH.ROW_BOTTOM - 14
    items = [it.as_list() for it in view.items]
    if not v.said:
        v.said = True
        ctx.log.say("      商店里看到：" + "、".join(it.text + ("" if it.state == "buy" else f"（{SH.STATE_CN[it.state]}）") for it in view.items)
                    + (f"；手里有 {view.coins:,} 金币" if view.coins is not None else "；金币数没读出来"))
        ctx.log.event("shop", area=s.area, items=items, coins=view.coins, refresh=view.refresh, rows=view.rows)
    if len(v.bought) >= shopplan.MAX_BUYS or v.misses >= MAX_MISSES:
        _close(ctx, seen, "买的件数到上限了" if len(v.bought) >= shopplan.MAX_BUYS else "点了几次「购买」都没买成，不买了")
        return
    seen_f = shopplan.price_factor(items)        # 这家店的价是平常的几倍（公会效果，一局里不变）；这一眼算不出来就沿用这一局前面算出来的
    known_f = ctx.services.get("shop_factor")
    if seen_f != 1.0 or known_f is None:
        if seen_f != 1.0 and (known_f is None or abs(seen_f - known_f) > 0.02):
            ctx.log.say(f"      这家商店{'打折' if seen_f < 1.0 else '比平常贵'}：价是平常的 {seen_f * 100:.0f}%。按实际的价算期望。")
        known_f = ctx.services["shop_factor"] = seen_f
    if not v.complete:                           # 这一批货先从上到下看全：买哪几件要看整批（下面一排要是有更划算的，钱得留给它）
        v.catalog = _merge(v.catalog, _rows(view))
        if not at_bottom and v.swipes < MAX_SWIPES:
            v.swipes += 1
            v.drag_from, v.said = list(view.rows), False
            r.swipe(seen, SHOP_DRAG[0], SHOP_DRAG[1], "把商品列表往上拖（先把这一批货看全）", duration=0.5, hold_end=0.3)
            r.pause(BEAT + 0.3)
            return
        v.complete, v.plan_said, v.hunt = True, False, 0
    coins = view.coins if view.coins is not None else v.coins
    if coins is None:
        v.blur += 1
        if v.blur <= BLUR_WAITS:
            r.pause(0.4)
            return
        _close(ctx, seen, "金币数读不出来，不知道买得起什么，不买了")
        return
    rest = _remaining(v)
    goods = [g for g in shopplan.goods_of(rest, tuple(v.skip)) if _key(g) not in v.missing]
    trap = shopplan.is_trap(rest)
    pl = v.planner
    if pl is None or pl.n <= coins // shopplan.STEP or pl.f != known_f or pl.trap != trap:
        pl = v.planner = shopplan.Planner(coins, known_f, area=s.area or 3, trap=trap)     # 区域没认出来：当成中间的区域（不当最后一个，免得把钱花光）
    ch = pl.decide(goods, coins, v.refreshes, bool(view.refresh and not v.no_refresh))
    if not v.plan_said:
        v.plan_said = True
        ctx.log.say(f"      这一批货：{_summary(rest)}；手里 {coins:,} 金币，更新过 {v.refreshes} 次。{ch.why}。")
        ctx.log.event("shop_plan", area=s.area, rest=rest, coins=coins, refreshes=v.refreshes, factor=known_f, act=ch.act,
                      plan=[[g.kind, g.stars, g.price, n] for g, n in ch.plan], value=round(ch.value, 1))
    if ch.act == "buy" and ch.goods is not None:
        cand = [it for it in view.items if _matches(it, ch.goods) and tuple(it.as_list()[:5]) not in v.skip]
        if cand:
            it, v.hunt = cand[0], 0
            v.pending = {"item": it.as_list(), "text": it.text, "coins": view.coins, "tries": 0, "why": ch.why}
            if tap_wait(ctx, seen, it.box, f"购买（{it.text} 金币，{ch.why}）") == "changed":
                v.pending = None                 # 画面先变了（比如「购买完毕」这时候才弹），这一下没点：不算没买成
            return
        if v.hunt >= HUNT_MAX:                   # 看全时记下了它，拖来拖去却找不到（多半是读错了一眼）：这一批里不买它了，重新算
            v.missing.add(_key(ch.goods))
            v.plan_said = False
            ctx.log.say(f"      打算买的{ch.goods.label()}（{ch.goods.price}）拖了 {HUNT_MAX} 下也没找到，这一批不买它了，重新算。")
            return
        v.hunt += 1
        v.swipes += 1
        v.said = False
        at_top = bool(view.rows) and abs(view.rows[0] - SH.ROW_TOP) <= 4
        if at_top:
            r.swipe(seen, SHOP_DRAG[0], SHOP_DRAG[1], f"把商品列表往上拖（找要买的{ch.goods.label()}）", duration=0.5, hold_end=0.3)
        else:
            r.swipe(seen, SHOP_DRAG[1], (SHOP_DRAG[0][0], SHOP_DRAG[0][1] + 70.0), f"把商品列表往下拖（往回找要买的{ch.goods.label()}）",
                    duration=0.5, hold_end=0.3)
        r.pause(BEAT + 0.3)
    elif ch.act == "refresh":
        v.refresh_wait = True
        tap_key(ctx, seen, "shop.refresh", f"更新商品（{ch.why}）")
    else:
        _close(ctx, seen, ch.why)


def on_buy(ctx: Ctx, seen: Seen) -> None:
    """购买确认：核对过了才点「确认」，对不上就「取消」。"""
    v: Visit | None = ctx.services.get("shop")
    pend = v.pending if v else None
    if v is None or pend is None or pend.get("done"):
        ctx.log.shot(seen.img, "buy_unexpected", png=True)
        tap_key(ctx, seen, "buy.cancel", "取消（这个「购买确认」不是工具点出来的）")
        return
    price = pend["item"][4]
    d = ctx.eyes.buy_dialog(seen.img)
    have, left = d.get("have"), d.get("left")
    ok = bool(d.get("alpha")) and rules.purchase_ok(price, have, left) and (pend["coins"] is None or pend["coins"] == have)
    if ok:
        what = pend["text"].rsplit(" ", 1)[0]
        if ctx.r.tap(seen, BOX["buy.ok"], f"确认（花 {price:,} {rules.SHOP_COIN}买 {what}，买完剩 {left:,}）") != "changed":
            pend["confirmed"], pend["left"] = True, left
            ctx.r.wait_leave(seen.page)
        return
    pend["tries"] += 1
    if pend["tries"] <= 4:                       # 数字上可能正盖着点击的光效：等一下再读
        ctx.keep_going()
        ctx.r.pause(0.4)
        return
    ctx.log.shot(seen.img, "buy_mismatch", png=True)
    ctx.log.say(f"      「购买确认」上的数对不上（商品上的价格 {price}，这里读到 持有 {have} → 剩 {left}"
                + ("" if d.get("alpha") else f"，也没看到花的是{rules.SHOP_COIN}") + "），这件不买。")
    ctx.log.event("shop_buy_cancel", item=pend["item"], have=have, left=left, coins=pend["coins"], alpha=bool(d.get("alpha")))
    v.skip.add(tuple(pend["item"][:5]))
    pend["done"] = True                          # 这一件到此为止（不算「没买成」）
    tap_key(ctx, seen, "buy.cancel", "取消（金额对不上）")


def on_bought(ctx: Ctx, seen: Seen) -> None:
    v: Visit | None = ctx.services.get("shop")
    pend = v.pending if v else None
    if v is not None and pend is not None and pend.get("confirmed") and not pend.get("done"):
        _record(ctx, v, pend)                    # 照金币已经记过的（pend 清掉了）这里只点确认
    if v is not None:
        v.settle = 0
    tap_key(ctx, seen, "bought.ok", "确认（购买完毕）")


def on_refresh(ctx: Ctx, seen: Seen) -> None:
    """更新确认：核对花的是阿尔法金币、要花多少读得出来而且不超过上限，才点「确认」。"""
    v: Visit | None = ctx.services.get("shop")
    if v is None or not v.refresh_wait:
        ctx.log.shot(seen.img, "refresh_unexpected", png=True)
        tap_key(ctx, seen, "refresh.cancel", "取消（这个「更新确认」不是工具点出来的）")
        return
    limit = int(ctx.cfg["maze"]["shop"].get("refresh_max", 600))
    d = ctx.eyes.refresh_dialog(seen.img)
    cost, have = d.get("cost"), d.get("have")
    ok = bool(d.get("alpha")) and cost is not None and have is not None and 0 < cost <= limit and have >= cost
    if ok:
        if ctx.r.tap(seen, BOX["refresh.ok"], f"确认（花 {cost} {rules.SHOP_COIN}更新商品，手里有 {have:,}）") != "changed":
            v.refreshes += 1
            v.spent += cost
            v.coins = have - cost
            v.said, v.refresh_wait = False, False
            v.need_top, v.top_tries, v.bottom, v.drag_from = True, 0, False, None
            v.catalog, v.complete, v.batch_bought, v.missing, v.hunt, v.plan_said = None, False, [], set(), 0, False
            ctx.log.event("shop_refresh", cost=cost, have=have, n=v.refreshes)
            ctx.r.wait_leave(seen.page)
        return
    v.blur += 1
    if v.blur <= 4:
        ctx.keep_going()
        ctx.r.pause(0.4)
        return
    v.blur = 0
    v.no_refresh, v.refresh_wait = True, False
    ctx.log.shot(seen.img, "refresh_mismatch", png=True)
    ctx.log.say(f"      「更新确认」上读到要花 {cost}、手里有 {have}：读不出来或者超过上限（{limit}），这家商店不更新了。")
    ctx.log.event("shop_refresh_cancel", cost=cost, have=have)
    tap_key(ctx, seen, "refresh.cancel", "取消（不更新）")


def on_exit(ctx: Ctx, seen: Seen) -> None:
    """商店确认（要离开商店吗）：确认。这一家逛完了，下一家重新开始记。"""
    if tap_key(ctx, seen, "shop_exit.ok", "确认（退出商店）") != "changed":
        ctx.services.pop("shop", None)


PAGES = {
    "dlg_shop": Page(on_shop, stage=INSIDE, same_limit=8),
    "dlg_buy": Page(on_buy, stage=INSIDE, same_limit=6),
    "dlg_bought": Page(on_bought, stage=INSIDE),
    "dlg_refresh": Page(on_refresh, stage=INSIDE, same_limit=6),
    "dlg_shop_exit": Page(on_exit, stage=INSIDE),
}
