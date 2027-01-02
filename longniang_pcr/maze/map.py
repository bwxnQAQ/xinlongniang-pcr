"""子流程：地图和走格子。读地图上的数、开局看两只首领、进新区域先看全图排路线、按路线点下一格、移动确认、撤退。

寻路只有一种（route.best_route：整层得分期望最高的路）。勾了的重开选项是路线的硬条件，不满足才撤退重开。
最终首领跟前：没勾「使用门票」就停下交给玩家；勾了看分数线，到了才打。撤退只走「撤退（无报酬）」。
"""
from __future__ import annotations

from longniang_pcr.ui import console
from longniang_pcr.maze import events
from longniang_pcr.maze.survey import Survey, SurveyFailed
from longniang_pcr.ops.layout import BOX
from longniang_pcr.maze import route as RT
from longniang_pcr.maze.route import KIND_NAMES, AreaMap, Need, Route, best_route, row_name, tile_values
from longniang_pcr import paths
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.state import CONFIRMED, INSIDE, Fight, LapResult
from longniang_pcr.ops.vision.routes import EDGE_THR
from longniang_pcr.ops.vision import tiles as TL
from longniang_pcr.maze import status, team
from longniang_pcr.maze.common import halt, tap_key, tap_wait, took
from longniang_pcr.maze.loop import MOVED_WHY, Ctx, Page, moved_ahead, no_line_note, take_over

STILL_WALKING = ("", "map", "dlg_move")     # 上一步还在这几个页面上 = 人物还在往格子上走，内容没弹出来
ARRIVE_WAITS = 4            # 确认移动后最多等这么多轮，格子的内容还没弹出来就当这一格处理完了
IDLE_LIMIT = 6              # 地图上连着这么多次没看到发光的格子就停
GLOW_SEARCHES = 2           # 停之前拖地图去找发光的格子，最多找几回
GLOW_RIGHT, GLOW_LEFT = 4, 6    # 找一回：先一列一列往右拖（看左边，人物一般在左边）几次，再一列一列往左拖几次
ROW_SNAP = 12               # 发光格子的行高和看全图时记的差这么多以内，算同一行
FIX_WAITS = 1               # 眼前的格子和记着的位置对不上：先等这么多轮再看一眼（画面可能还在变），还是一样才改位置
OWN_WAITS = 3               # 发光的只有人物脚下那一格：这一格的内容多半还没完（印记、遗物格拿完东西以后「角色加入」「获得道具」还要再弹），多等几轮
RESURVEYS = 1               # 一个区域里「从这里走不到尽头」时，最多从人物现在的位置重新看几遍全图；还不行就按眼前能走的格子挑
MARKS_WANTED = 2            # 「第一层没有双角色格就重开」：要踩到几个印记格
EXTREMES_WANTED = 2         # 「第四层没有双极难就重开」：要踩到几个极难
BATTLE_KINDS = ("normal", "extreme", "boss")
MOVE_NAMES = {"normal": "战斗格子（普通）", "extreme": "战斗格子（极难）", "mark": "连结印记格子", "relic": "迷宫遗物格子",
              "event": "事件格子", "shop": "商店格子", "boss": "首领格子"}


# ---------------------------------------------------------------- 地图
def on_map(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    if s.stage < CONFIRMED:
        if moved_ahead(ctx):                     # 见过公会选择页、之后你自己选了公会和开局三人
            take_over(ctx, seen, MOVED_WHY.format("地图"))
            return None
        return _found_running_lap(ctx, seen)
    if s.ended:                                  # 已经点了撤退 / 结算：等画面自己走
        r.wait_leave(seen.page, 20.0)
        return None
    if s.rejoin and s.stage >= INSIDE:           # 换日 / 掉线 / 闪退以后走回来了：回到了原来那一局的地图上
        s.rejoin, s.rejoin_taps = False, 0
        if ctx.recovery is not None and ctx.recovery.recovering:
            ctx.recovery.done("地图（原来那一局）")
    if s.stage < INSIDE:                         # 开局三人的对话框弹出来之前，地图会先露一下
        if not r.wait_leave(seen.page, 4.0) and moved_ahead(ctx):      # 等了也没弹：开局三人是你自己选完的
            take_over(ctx, seen, MOVED_WHY.format("地图"))
        return None
    if t.arriving and ctx.came_from not in STILL_WALKING:
        t.arriving = False                       # 这一格的内容已经弹出来处理过了（是从别的页面回到地图的），不用再等
    if t.arriving and not _arrived(ctx, seen):
        return None
    view = ctx.eyes.map_view(seen.img)
    rc = view.reachable
    r.log.event("tiles", area=view.area, reachable=[[x.x, x.ly, x.label] for x in rc], total=len(view.tiles))
    if view.area and view.area != s.area and rc:
        s.enter_area(view.area)
        console.progress(area=s.area)
    if rc:                                       # 有发光的格子 = 这一格的内容处理完了，数字是稳定的
        _read_hud(ctx, seen)
        t.fresh_relics.clear()
        if _drop_leftovers(ctx, seen):
            return None
        if not s.retreat and status.needed(ctx):  # 遗物清单拿不准（接手的一局 / 和地图上的数对不上）：先照「现在的状况」重读
            status.open_from_map(ctx, seen)
            return None
    if rc and t.scout_step < 2 and not s.retreat and _wants_scout(ctx) and _scout(ctx, seen):
        return None
    if rc and not s.retreat:                     # 区域 3、区域 5：趁道中空闲提前算这一层的首领（局面变了换新局面接着算）
        team.pre_boss(ctx)
    if rc and any(x.label == "boss" for x in rc) and s.area == 5 and not s.retreat and s.settled != "fight":
        held = _final_gate(ctx, seen)
        if held is not None:
            return held
    if s.area_map is None and rc and view.area and not s.retreat:
        _survey(ctx, seen, rc)
        ctx.keep_going()
        return None
    if s.retreat:
        _retreat(ctx, seen, bool(rc))
        return None
    if not rc:                                   # 格子内容还没弹出来 / 镜头还在动：等一等
        t.map_idle += 1
        if t.map_idle > IDLE_LIMIT:
            if t.glow_search < GLOW_SEARCHES:        # 多半是地图被拖走了（量拖动量时跟丢、或者有人拖过）：拖地图去找
                t.glow_search += 1
                if _find_glow(ctx, seen):
                    t.map_idle = 0
                    ctx.keep_going()
                    return None
            halt(ctx, seen, "map_no_glow", "地图上一直没看到发光（能走）的格子，停下")
        r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return None
    t.map_idle = 0
    if t.pending_ly is not None and ctx.came_from not in STILL_WALKING and s.area_map is not None:
        _implicit_step(ctx)
    _maybe_pause(ctx, seen)
    if _check_position(ctx, view, rc):
        return None
    tile = _choose_tile(ctx, rc)
    if tile is None:
        return None
    if _next_kind(ctx, tile) == "mark":          # 下一格是连结印记格子：后台先把五个属性的印记算好，到了直接选
        team.pre_marks(ctx)
    r.log.say(f"      能走的格子有 {len(rc)} 个（{'、'.join(x.row_name + ':' + KIND_NAMES.get(x.label, '？') for x in rc)}）"
              + (f"；按路线走{tile.row_name}边，后面是 {s.route.text()}" if s.route and s.route.path else ""))
    t.pending_ly, t.pending_kind = tile.ly, tile.label
    t.pending_fight, t.pending_move = s.fight, None
    if not took(tap_wait(ctx, seen, tile.tap_box, f"第 {len(s.moves) + 1} 格：{tile.row_name}边那格（{KIND_NAMES.get(tile.label, '？')}）", think=True)):
        # 没点成（点之前画面已经变了，或者点了一直没弹确认）：这一格不算「点了」，回到地图时也就不会当成「没弹确认就进去了」记一步
        # （2026-12-07 排查包 185347：印记格拿完印记，地图先露一下、人物脚下那格还亮着，点它之前弹出了「角色加入」；
        #  以前这里还记着「点了这一格」，关掉「角色加入」回到地图就多记了一步，往后差一列，当成「走不到尽头」撤退了）
        t.pending_ly, t.pending_kind = None, None
        t.pending_fight, t.pending_move = None, None
    return None


def _drop_leftovers(ctx: Ctx, seen: Seen) -> bool:
    """回到了地图、这一格的内容都完了：平常是在自己点「退出商店」「关闭」的时候清掉的记录，到这里还在，就是你自己关的。丢掉，不带到后面去
    （2027-01-01 排查包 201710：玩家自己关店走了，工具到下一家店还拿着上一家的货单，来回找这家店没有的东西，把金币花在更新上）。
    返回 True = 这一步先让手（遗物清单读到一半窗口自己关了）。"""
    sv = ctx.services
    v = sv.pop("shop", None)
    if v is not None:
        ctx.log.event("shop_left", area=ctx.state.area, bought=len(v.bought), refreshes=v.refreshes)
        ctx.log.say("      上一家商店不是我关的（你自己离开的）：那家店的货单不要了，下一家重新看。")
    return status.closed_by_itself(ctx, seen)


def _next_kind(ctx: Ctx, tile) -> str | None:
    """要走的这一格是什么格子：发光格子的图标认得出就照它；认不出（只知道是「非战斗」）就照看全图时记下的。"""
    if tile.kind:
        return tile.kind
    s, m = ctx.state, ctx.state.area_map
    if m is None:
        return None
    known = sorted(m.rows.get(s.col + 1, {}))
    near = min(known, key=lambda y: abs(y - tile.ly), default=None)
    return m.kind(s.col + 1, near) if near is not None and abs(near - tile.ly) <= ROW_SNAP else None


def _find_glow(ctx: Ctx, seen: Seen) -> bool:
    """地图上一直没看到发光（能走）的格子：多半是地图被拖走了。一列一列往右拖（看左边，人物一般在左边），
    拖到头还没有就一列一列往左拖。看到发光的格子就停，返回 True（2026-12-04 真机：区域 2 看全图时量错了拖动量，人物被拖出画面）。"""
    r = ctx.r
    rng = r.human.rng
    r.log.say("      地图上一直没看到发光的格子：可能地图被拖走了，一列一列拖着找。")
    cur = seen
    for dist in [-float(TL.COL_DX)] * GLOW_RIGHT + [float(TL.COL_DX)] * GLOW_LEFT:     # 正数 = 往左拖（看右边）
        d = abs(dist)
        sx = rng.uniform(max(d + 90.0, 760.0), 1190.0) if dist > 0 else rng.uniform(90.0, min(1190.0 - d, 520.0))
        sy = rng.uniform(325.0, 480.0)
        res = r.swipe(cur, (sx, sy), (sx - dist, sy + rng.uniform(-20.0, 20.0)), "拖动地图找发光（能走）的格子",
                      duration=max(1.0, d / 400.0), hold_end=0.4)
        if res in ("changed", "manual"):
            return False
        r.pause(0.8)
        cur = r.look()
        if cur.page != "map":
            return False
        if ctx.eyes.map_view(cur.img).reachable:
            r.log.say("      发光的格子回到画面里了，接着走。")
            r.log.event("glow_found", drags=ctx.state.tmp.glow_search)
            return True
    return False


def _maybe_pause(ctx: Ctx, seen: Seen) -> None:
    """测试用的「回到地图就停」（选项 pause，只在测试版起作用）：1、3 = 这次运行打完一场战斗以后、第一次回到地图就停；
    2 = 一到地图就停。停在这里时这一格的内容都处理完了，下一格还没点，接着打（勾「接着打进行中的一局」）从这里继续。
    3 另外在每场「战斗开始」之前等你回答（见 team._hold_before_start）。"""
    want = int(getattr(ctx.opts, "pause", 0) or 0)
    if not want or not paths.devmode():
        return
    fought = int(ctx.services.get("battles_this_run", 0))
    if want in (1, 3) and fought < 1:
        return
    ctx.log.shot(seen.img, "pause_map", png=True)
    raise Stopped(f"测试用的「回到地图就停」：{'这次打了 ' + str(fought) + ' 场，' if fought else ''}停在地图上，下一格还没点")


def _found_running_lap(ctx: Ctx, seen: Seen) -> None:
    """点了「出发」直接到了地图（或者游戏本来就停在地图上）：有一局正在进行中。勾了「接着打进行中的一局」才接手。"""
    s = ctx.state
    if not ctx.opts.resume and not s.rejoin:     # rejoin：自己这一局，确认过公会、还没选完开局三人就被换日 / 掉线打断了
        raise Halt("游戏里有一局正在进行中。这一次没有勾「接着打进行中的一局」，所以不动它，停下", "running_lap")
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    if ctx.opts.resume:
        s.history_unseen = True                  # 中途接手：前面打了几场看不到，到最终首领跟前不估分
        ctx.log.say("      有一局正在进行中，这一次勾了「接着打进行中的一局」，从这里接手：前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
        no_line_note(ctx)
    else:
        ctx.log.say("      走回来以后点「出发」直接回到了原来那一局的地图（被打断时开局三人还没选完，选了谁我没看到）：照接手的一局处理，名单进了队伍编组再认。")
    ctx.log.event("takeover", stage=s.stage)
    ctx.keep_going()


def _arrived(ctx: Ctx, seen: Seen) -> bool:
    """确认移动后人物走过去的那一两秒里地图还露着：什么都不点，等这一格的内容弹出来。返回 True = 不等了。"""
    t = ctx.state.tmp
    t.arrive_wait += 1
    if t.arrive_wait <= ARRIVE_WAITS:
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return False
    ctx.log.say("      走到格子上以后一直没弹出内容，按「这一格已经处理完」继续。")
    ctx.log.event("arrive_timeout", moves=len(ctx.state.moves))
    t.arriving = False
    return True


def _read_hud(ctx: Ctx, seen: Seen) -> None:
    """读地图上的四个数。角色、遗物、宝箱一局里只增不减：读到比上次小的不信。读完和名单、遗物两张清单对一次账。"""
    s = ctx.state
    old = dict(chars=s.hud.chars, relics=s.hud.relics, chests=s.hud.chests, coins=s.hud.coins)
    new = dict(old)
    for k, v in ctx.eyes.hud(seen.img).items():
        recount = k == "relics" and v is not None and ctx.services.pop("relics_recount", False)      # 遗物清单没对上：这个数重新认，比上次小也信
        if v is None or (k != "coins" and new[k] is not None and v < new[k] and not recount):
            continue
        new[k] = v
    if new == old:
        return
    s.hud.chars, s.hud.relics, s.hud.chests, s.hud.coins = new["chars"], new["relics"], new["chests"], new["coins"]
    ctx.log.event("hud", **new, moves=len(s.moves))
    if not s.check_counts():
        # 对不上：人数以地图上的数为准（认不出的人不上场，只影响按人数算的遗物）；遗物少记的那几件判断模块当作没有（偏保守）。
        # 名单本身每场战斗编队时都会照「队伍编组」重读一遍。
        if not s.took_over:
            ctx.log.event("desync", roster=len(s.roster), unknown=s.unknown_joins, relics=len(s.relics), hud=new)
        if s.hud.chars is not None and s.hud.chars >= len(s.roster):
            s.unknown_joins = s.hud.chars - len(s.roster)


# ---------------------------------------------------------------- 开局看首领
def _wants_scout(ctx: Ctx) -> bool:
    """要不要点进度条上的首领图标看首领：新开的一局在区域 1 第一步之前看；接手的一局没看过，在哪个区域接手都补看
    （2026-12-02 真机：接手的一局走到首领跟前，页面上认不出是谁、开局又没看过，只能停下）。"""
    s, t = ctx.state, ctx.state.tmp
    if not s.took_over:
        return s.area == 1 and not s.moves
    if t.scout_step == 0 and s.area > 3:         # 区域 3 的首领已经过去了，只看最终首领
        t.scout_step = 1
    return not s.bosses[t.scout_step]


def _scout(ctx: Ctx, seen: Seen) -> bool:
    """刚到区域 1 的地图：点进度条上的首领图标看这一局的两只首领。返回 True = 这一步点了图标。"""
    t = ctx.state.tmp
    which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
    if t.scout_wait:                             # 上一下点了图标，结果还在地图上：没点开
        t.scout_miss += 1
        t.scout_wait = False
    if not ctx.eyes.boss_icon(seen.img, t.scout_step) or t.scout_miss >= 2:
        ctx.log.say(f"      进度条上没找到{which}的图标（或者点了两次都没打开）：这一局不看首领了，照常走。")
        ctx.log.event("scout_skip", step=t.scout_step, miss=t.scout_miss)
        t.scout_step = 2
        return False
    t.scout_wait = True
    tap_key(ctx, seen, f"map.boss{t.scout_step + 1}", f"进度条上的首领图标（看这一局的{which}是谁）", timeout=4.0)
    ctx.keep_going()
    return True


def on_monster(ctx: Ctx, seen: Seen) -> None:
    """「魔物详情」：开局看首领时读一下名字，然后关掉。"""
    s, t = ctx.state, ctx.state.tmp
    if t.scout_wait and t.scout_step < 2:
        got = ctx.eyes.monster(seen.img)
        which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
        s.bosses[t.scout_step] = got["name"]
        if got["name"]:
            ctx.log.say(f"      这一局的{which}：{got['name']}。")
        else:
            ctx.log.shot(seen.img, "boss_unknown", png=True)
            ctx.log.say(f"      这一局的{which}没认出来（读到的字：{got.get('text') or '没读出来'}），画面已存下来。")
        ctx.log.event("scout", which=t.scout_step, name=got["name"], text=got.get("text", ""))
        t.scout_wait, t.scout_miss = False, 0
        t.scout_step += 1
        if t.scout_step >= 2 and ctx.judge is not None:
            ctx.judge.precompute(s, single=ctx.opts.boss3)
    tap_key(ctx, seen, "monster.close", "关闭（魔物详情）")


# ---------------------------------------------------------------- 路线
def need_for(ctx: Ctx) -> Need:
    """勾了的重开选项给现在这个区域的路线加的硬条件。接手的一局前面走过什么没看到，不加条件。"""
    o, s = ctx.opts, ctx.state
    if s.took_over:
        return Need()
    if s.area == 1 and o.marks1:
        return Need(marks=max(0, MARKS_WANTED - s.area_moves.count("mark")))
    if s.area == 2 and o.shop2:
        return Need(no_shop=True)
    if s.area == 4 and o.ex4:
        return Need(extremes=max(0, EXTREMES_WANTED - s.area_moves.count("extreme")))
    return Need()


def _plan(ctx: Ctx, col: int, starts: list[int]) -> Route:
    s = ctx.state
    values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)
    return best_route(s.area_map, col, starts, EDGE_THR, values, need_for(ctx))


def _accept(ctx: Ctx, route: Route) -> bool:
    """路线能不能走。勾的重开选项不满足 → 撤退重开（你勾的）。从这里走不到尽头（地图没看准、位置记错了）→ 不撤退，补救（_route_lost）。"""
    s = ctx.state
    s.route = route
    if route.ok:
        if route.unsure:
            ctx.log.say("      这张图上有没认出来的格子，分不清勾的重开选项满不满足：不为这个重开。")
        return True
    if route.dead_end:
        _route_lost(ctx)
        return False
    why = f"区域 {s.area}：{route.why}"
    option = _reroll_label(ctx)
    ctx.log.say(f"      {why}" + (f"（勾了「{option}」）" if option else "") + "：撤退重开。")
    ctx.log.event("restart", **events.restart(层=s.area, 列=s.col, 原因=route.why, 选项=option, 第几次重开=ctx.services.get("restarts", 0)))
    s.want_retreat(why, restart=True)
    return False


def _route_lost(ctx: Ctx) -> None:
    """照记下的地图从这里走不到尽头：地图没看准，或者我记的位置不对（重新定位也没定下来）。
    以前这里直接撤退，这一趟就没了（2026-12-07 排查包 184829：位置记错一列，当成「走不到尽头」撤退了）。
    现在不撤退（2026-12-07 你说的「就算出现问题也不要结束，找找补救方法继续」）：先从人物现在的位置往后重新看一遍全图
    （和接手进行中的一局时一样，人物这一列算第 0 列）；重新看过还是走不到尽头，这个区域按眼前能走的格子挑分值最高的走。"""
    s = ctx.state
    if s.resurveys < RESURVEYS:
        s.resurveys += 1
        ctx.log.say(f"      区域 {s.area}：照记下的地图从这里走不到尽头（地图没看准，或者我记的位置不对）。"
                    "不撤退：从人物现在的位置往后重新看一遍全图，再排路线。")
        ctx.log.event("route_lost", area=s.area, col=s.col, then="resurvey")
        s.area_map, s.mid_area, s.route, s.col, s.cur_ly = None, True, None, 0, None
        ctx.keep_going()
        return
    ctx.log.event("route_lost", area=s.area, col=s.col, then="blind")
    _go_blind(ctx, "重新看过一遍全图，从这里还是走不到尽头")


def _reroll_label(ctx: Ctx) -> str:
    key = {1: "marks1", 2: "shop2", 4: "ex4"}.get(ctx.state.area)
    if key is None or not getattr(ctx.opts, key):
        return ""
    return next(sp["label"] for sp in type(ctx.opts).specs() if sp["key"] == key)


def _survey(ctx: Ctx, seen: Seen, rc: list) -> None:
    """进新区域：拖着把整张图看一遍，排路线。看不成（补救过了也不成）不停下：这个区域按眼前能走的格子挑。"""
    s, r = ctx.state, ctx.r
    sv = Survey(r, s.area, EDGE_THR, mid=s.mid_area)
    try:
        m = sv.run(seen)
    except SurveyFailed as e:
        _go_blind(ctx, str(e))
        return
    if m is None:                                # 拖的中途画面变了：回小循环重新看
        return
    s.area_map, s.mid_area = m, False
    r.log.say(f"      区域 {s.area} 一共 {m.last} 列：")
    for line in m.describe(EDGE_THR):
        r.log.say("        " + line)
    route = _plan(ctx, 1, sorted(x.ly for x in rc))
    if _accept(ctx, route):
        r.log.say(f"      路线：{route.text()}（{route.routes} 条走得通的路里得分期望最高的，约 {route.value:.0f} 分）")
        r.log.event("plan", area=s.area, path=[[c, ly] for c, ly in route.path], value=route.value, routes=route.routes, kinds=route.kinds)


def _go_blind(ctx: Ctx, why: str) -> None:
    """看全图没看成：不停下（2026-12-07 你说的「就算出现问题也不要结束，找找补救方法继续」）。
    这个区域按眼前能走的格子一格一格挑（_blind_pick），勾的重开选项这个区域不管；到下个区域照常看全图。"""
    s = ctx.state
    s.area_map, s.mid_area, s.route, s.blind = AreaMap(area=s.area), False, None, True
    ctx.log.say(f"      区域 {s.area} 的全图没看成（{why}）。不停下：这个区域按眼前能走的格子一格一格挑"
                "（按每种格子的分值），勾的重开选项这个区域不管；到下个区域再看全图。")
    ctx.log.event("survey_failed", area=s.area, why=why)


def _blind_pick(ctx: Ctx, rc: list):
    """没有全图时挑下一格：眼前能走的格子里分值最高的（分值和排路线用的一样）；一样高就挑中间那行（往后的路多）。"""
    s = ctx.state
    values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)

    def kind(x) -> str:
        return x.kind or x.label or "unknown"
    for x in rc:
        s.area_map.set_tile(s.col + 1, x.ly, x.kind, True)
    best = max(rc, key=lambda x: (values.get(kind(x), values.get("unknown", 0.0)), -abs(x.ly - 416)))
    ctx.log.say(f"      没有全图：眼前能走的是 {'、'.join(x.row_name + ':' + KIND_NAMES.get(kind(x), '？') for x in rc)}，"
                f"挑分值最高的{best.row_name}边那格（{KIND_NAMES.get(kind(best), '？')}）。")
    ctx.log.event("blind_pick", area=s.area, col=s.col + 1, options=[[x.ly, kind(x)] for x in rc], pick=best.ly)
    return best


def _implicit_step(ctx: Ctx) -> None:
    """上一下点的那一格没弹「移动目标确认」就直接进了内容，现在处理完回到地图了：那一格算走过了。
    接手进行中的一局时会这样——人物本来就站在那一格上、内容还没处理完（2026-12-02 真机：不记这一步，下一列就对不上，当成走不通撤退了）。
    玩家在「移动目标确认」上自己点了确认、把那一格走完了，也是这样（2026-12-09 排查包 215228）。
    这一格是什么：点了它以后才开打的那一场 → 确认框上写的 → 全图记下的。state.fight 还是点之前那一场的话不算：
    那是上一格的（215228：事件格被记成了上一格的普通战，估分多算了一场普通战，实际 50,000 估成 50,200）。"""
    s, t, m = ctx.state, ctx.state.tmp, ctx.state.area_map
    ly, t.pending_ly = t.pending_ly, None
    before, seen_kind = t.pending_fight, t.pending_move
    t.pending_fight, t.pending_move = None, None
    known = sorted(m.rows.get(s.col + 1, {}))
    row = min(known, key=lambda y: abs(y - ly), default=ly)
    fought = s.fight if s.fight is not None and s.fight is not before else None
    on_map = m.kind(s.col + 1, row)
    if fought is not None and fought.kind:
        kind, src = fought.kind, "fight"
    elif seen_kind:
        kind, src = seen_kind, "move"
    else:
        kind, src = on_map or "unknown", "map"
    s.step_on(kind, row)
    what = KIND_NAMES.get(kind, "没认出来的格子")
    if seen_kind is not None:
        ctx.log.say(f"      刚才点的那一格弹了「移动目标确认」、确认不是我点的（我停手的时候走过去了）：这一格（{what}）算走过了。")
    else:
        ctx.log.say(f"      刚才点的那一格没弹「移动目标确认」就进去了（人物本来就站在这一格上）：这一格（{what}）算走过了。")
    ctx.log.event("implicit_step", col=s.col, ly=row, tile=kind, by=src)


def _check_position(ctx: Ctx, view, rc: list) -> bool:
    """选下一格之前核对位置：眼前看到的格子和「照我记的，发光的是第 几 列」对不上两格以上，照看全图记下的地图重新定位。
    返回 True = 这一轮先不点，等一下再看。
    2026-12-07 排查包 184829：确认移动到事件格以后游戏弹「错误代码：4 请求处理异常」，你手动点过去，人物其实没动；
    我却在点确认时就记了这一步，往后一直差一列——把出发点后面那一列当成了下一列，点进了另一格事件；
    回到地图时发光的格子落不到「下一列」的行上，当成「走不到尽头」撤退了。
    改位置之前先等一轮再看一眼（画面可能还在变）。发光的只有人物脚下那一格时多等几轮：那是这一格的内容还没完
    （2026-12-07 排查包 185347：印记格拿完印记，地图先露一下、人物脚下那格还亮着，两三秒后才弹「角色加入」），
    等它弹出来、处理完，回到地图位置就对上了；一直不弹才照眼前的格子改位置。"""
    s, t = ctx.state, ctx.state.tmp
    if ctx.came_from != "map":                   # 中间换过页面（弹了别的东西）：重新数
        t.fix_wait = 0
    m = s.area_map
    if m is None or s.blind or not rc or not m.rows:
        return False
    got = RT.locate(m, TL.columns(view.tiles), float(rc[0].x), s.col + 1, EDGE_THR, dx=float(TL.COL_DX), snap=ROW_SNAP)
    if got is None:
        t.fix_wait = 0
        return False
    # 像是人物脚下那一格还亮着：发光的就是人物站的那一列、只亮一格、就在人物那一行，左边一列没看到人物，那一格的图标也被人物挡着认不出
    own = (got.col == s.col - 1 and len(rc) == 1 and s.cur_ly is not None and abs(rc[0].ly - s.cur_ly) <= ROW_SNAP
           and not got.seen_player and not rc[0].kind)
    if t.fix_wait < (OWN_WAITS if own else FIX_WAITS):
        t.fix_wait += 1
        if t.fix_wait == 1:
            ctx.log.say("      发光的只有人物脚下这一格（这一格的内容可能还没完，后面还要弹「角色加入」「获得道具」这类）：先不点，等它弹出来。" if own
                        else "      眼前能走的格子和我记的位置对不上：先不点，等一下再看一眼（画面可能还在变）。")
            ctx.log.event("position_doubt", area=s.area, col=s.col, own=own, now=got.col, hits=got.hits, misses=got.misses)
        ctx.r.wait_leave("map", 3.0)
        ctx.keep_going()
        return True
    t.fix_wait = 0
    old, d = s.col, got.col - s.col
    undone: list[str] = []
    if d < 0:
        n = min(-d, len(s.area_moves))
        undone = s.area_moves[len(s.area_moves) - n:]
        del s.area_moves[len(s.area_moves) - n:]
        del s.moves[len(s.moves) - n:]
    else:
        s.area_moves.extend(["unknown"] * d)
        s.moves.extend(["unknown"] * d)
    s.col, s.cur_ly, s.route = got.col, got.ly, None
    where = "出发点" if got.col == 0 else f"第 {got.col} 列" + (f"{row_name(got.ly)}边那格" if got.ly is not None else "")
    ctx.log.say(f"      注意：眼前能走的格子和我记的位置对不上（照我记的，发光的该是第 {old + 1} 列，有 {got.misses} 格对不上）。"
                f"照看全图记下的地图重新定位：发光的是第 {got.col + 1} 列（对上了 {got.hits} 格），人物在{where}。"
                + (f"前面记的 {-d} 步其实没走成（{'、'.join(KIND_NAMES.get(k, k) for k in undone)}），不算。" if d < 0
                   else f"中间有 {d} 步我没看到，按没认出的格子记。"))
    ctx.log.event("position_fix", area=s.area, was=old, now=got.col, ly=got.ly, hits=got.hits, misses=got.misses, moves=len(s.moves))
    return False


def _choose_tile(ctx: Ctx, rc: list):
    """按路线选下一格。返回 None = 这一下不点格子（勾的重开选项不满足、安排了撤退重开；或者要重新看一遍全图）。
    全图没看成、重新看过还走不到尽头的区域，按眼前能走的格子挑。"""
    if ctx.state.blind:
        return _blind_pick(ctx, rc)
    s, m = ctx.state, ctx.state.area_map
    known = sorted(m.rows.get(s.col + 1, {}))

    def row_of(tile) -> int:
        near = min(known, key=lambda y: abs(y - tile.ly), default=tile.ly)
        return near if abs(near - tile.ly) <= ROW_SNAP else tile.ly

    by_row = {row_of(x): x for x in rc}
    glow = sorted(by_row)
    if s.col >= 1 and s.cur_ly is not None:
        guess = m.nexts(s.col, s.cur_ly, EDGE_THR)
        if guess != glow:
            ctx.log.say(f"      注意：看全图时判断从这格能去 {'/'.join(row_name(y) for y in guess) or '（无）'}，"
                        f"实际发光的是 {'/'.join(row_name(y) for y in glow)}，以实际为准。")
            ctx.log.event("edge_mismatch", area=s.area, col=s.col, ly=s.cur_ly, guess=guess, glow=glow)
    clash = sum(1 for ly, x in by_row.items() if x.kind and m.kind(s.col + 1, ly) and x.kind != m.kind(s.col + 1, ly))
    for ly, x in by_row.items():                 # 走到跟前看得更清楚：补上这一列的格子类型
        if clash < RT.MISS_TO_DOUBT or not m.kind(s.col + 1, ly):
            m.set_tile(s.col + 1, ly, x.kind, True)   # 两格以上对不上多半是位置不对（重新定位又拿不准）：记下的类型不改，只补没记的
    route = _plan(ctx, s.col + 1, glow)
    if not _accept(ctx, route):
        return _blind_pick(ctx, rc) if s.blind else None
    want = route.row_for(s.col + 1)
    return by_row[want] if want in by_row else min(rc, key=lambda x: abs(x.ly - want))


# ---------------------------------------------------------------- 最终首领跟前、撤退
def _final_score(ctx: Ctx) -> int | None:
    """走到最终首领跟前时估一下分：把它打掉的话最终分数是多少（公式见 score.py，和 V1.14 一样）。"""
    s = ctx.state
    if s.final_score is not None:
        return s.final_score
    if s.history_unseen:                         # 中途接手的：接手以前打了几场普通战、几场极难看不到，估出来只会偏低，干脆不估（2026-12-04 你定的）
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      这一局是中途接手的：接手以前打了几场普通战、几场极难我没看到，不估分。")
            ctx.log.event("final_score", score=None, why="history_unseen", chars=s.hud.chars, relics=s.hud.relics,
                          normal_seen=s.moves.count("normal"), extreme_seen=s.moves.count("extreme"))
        return None
    c, rl = s.hud.chars, s.hud.relics
    n, e = s.moves.count("normal"), s.moves.count("extreme")
    if c is None or rl is None:
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      左下角的角色数 / 遗物数没读出来，这一趟算不了分数。")
        return None
    s.final_score = score_if_cleared(c, rl, n, e)
    ctx.log.say(f"      现在：角色 {c}、遗物 {rl}，普通战 {n} 场、极难 {e} 场" + (f"，金币还剩 {s.hud.coins}" if s.hud.coins is not None else "")
                + f"。把最终首领打掉的话，最终分数是 {s.final_score:,}。")
    ctx.log.event("final_score", score=s.final_score, chars=c, relics=rl, normal=n, extreme=e, coins=s.hud.coins)
    console.progress(score=f"{s.final_score:,}")
    return s.final_score


def _final_gate(ctx: Ctx, seen: Seen) -> LapResult | None:
    """走到最终首领跟前。没勾「使用门票」：停在这里交给玩家。勾了：估分没到分数线 → 撤退重打（不用门票、不算一局）；到了 → 打。"""
    s, o = ctx.state, ctx.opts
    s.at_final = True
    ctx.log.shot(seen.img, "before_final_boss", png=True)
    score = _final_score(ctx)
    if not o.spend and ctx.services.get("soak"):     # 只在开发时的连跑测试：走到这里就算成了，撤退（不用门票）再跑下一局
        s.settled = "soak"
        ctx.log.say("      连跑测试：走到最终首领跟前了" + (f"（把它打掉能得 {score:,} 分）" if score is not None else "") + "，这一局到此为止，撤退。")
        ctx.log.event("settle", decision="soak", score=score, want=o.settle)
        s.want_retreat("连跑测试：走到最终首领跟前，撤退（不用门票）", restart=False)
        return None
    if not o.spend:
        s.settled = "hold"
        ctx.log.event("settle", decision="hold", score=score, want=o.settle)
        why = ("走到最终首领跟前了" + (f"（把它打掉能得 {score:,} 分）" if score is not None else "（中途接手的一局，不估分）" if s.history_unseen else "")
               + "。这一次没有勾「使用门票」，所以停在这里：你自己打掉它就结算；不想要这一局就在地图上点「撤退（无报酬）」")
        return LapResult(ok=True, at_final=True, hold=True, why=why, score=score)
    if o.settle > 0 and score is None and s.history_unseen:
        s.settled = "fight"
        ctx.log.say(f"      这一局是中途接手的，不估分，也不按你定的 {o.settle:,} 分撤退：接着打最终首领。打完游戏会自动结算，用掉 1 张门票（这一次勾了「使用门票」）。")
        ctx.log.event("settle", decision="fight", score=None, want=o.settle, why="history_unseen")
        return None
    if o.settle > 0 and (score is None or score < o.settle):
        s.settled = "redo"
        why = (f"估分 {score:,} 不到你定的 {o.settle:,}" if score is not None else f"分数没算出来，没法和你定的 {o.settle:,} 比") + "，不结算，撤退重打"
        ctx.log.say(f"      {why}。")
        ctx.log.event("settle", decision="redo", score=score, want=o.settle)
        s.want_retreat(why, restart=True)
        return None
    s.settled = "fight"
    ctx.log.say((f"      估分 {score:,}" + (f" 达到你定的 {o.settle:,}" if o.settle > 0 else "") if score is not None
                 else "      中途接手的一局，不估分" if s.history_unseen else "      分数没算出来（你没定分数线）")
                + "：打最终首领。打完游戏会自动结算，用掉 1 张门票（这一次勾了「使用门票」）。")
    ctx.log.event("settle", decision="fight", score=score, want=o.settle)
    return None


def _retreat(ctx: Ctx, seen: Seen, ready: bool) -> None:
    """决定撤退了：等这一格的内容处理完（有发光的格子），点地图上的「撤退（无报酬）」。"""
    t = ctx.state.tmp
    if ready or t.map_idle >= 2:
        tap_key(ctx, seen, "map.retreat", f"撤退（无报酬）——{ctx.state.why}")
        t.map_idle = 0
    else:
        t.map_idle += 1
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()


def on_end(ctx: Ctx, seen: Seen) -> None:
    """「结束确认」。首领战失败后三个按钮的那种只点「撤退（无报酬）」；普通的那种要看到「将返还迷宫通行证」才点确认。"""
    s = ctx.state
    marks = ctx.eyes.end_dialog(seen.img)
    if not s.retreat:                            # 不是工具要撤退，是你自己点开的：不替你点「确认」（点了这一局就没了），点「取消」接着打
        ctx.log.event("end_not_mine", marks=marks)
        if marks["three"]:
            halt(ctx, seen, "end_not_mine", "「结束确认」不是工具点出来的，工具不替你决定要不要撤退，停下")
        tap_key(ctx, seen, "end.cancel", "取消（「结束确认」不是工具点出来的，接着打）")
        return
    if marks["three"]:
        if ctx.r.tap(seen, BOX["end3.retreat"], "撤退（无报酬）——不带报酬、退回通行证") != "changed":
            s.ended = True
    elif marks["refund"]:
        if ctx.r.tap(seen, BOX["end.ok"], "确认（撤退，退回通行证）") != "changed":
            s.ended = True
    else:
        halt(ctx, seen, "end_without_refund", "「结束确认」里没看到「将返还迷宫通行证」这行字，不点确认，停下")
    ctx.r.wait_leave(seen.page)


# ---------------------------------------------------------------- 移动确认
def on_move(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, t = ctx.state, ctx.state.tmp
    kind = ctx.eyes.move_kind(seen.img)
    if kind is None:
        halt(ctx, seen, "move_type_unreadable", "「移动目标确认」里写的格子类型没认出来，停下")
    ctx.log.say(f"      这一格是：{MOVE_NAMES[kind]}")
    ctx.log.event("move_type", tile=kind)
    t.pending_move = kind                        # 确认要是没点成（你在动模拟器、自己点了确认），回到地图补记这一步时用
    if kind == "boss" and s.area == 5 and s.settled != "fight":      # 地图上没认出下一格是首领、到了确认框才知道
        held = _final_gate(ctx, seen) if not s.settled else None
        if s.settled != "fight":
            tap_key(ctx, seen, "move.cancel", "取消（这一次不打最终首领）")
            return held
    if kind == "mark":                           # 地图上没认准、到了确认框才知道是印记格：这时也来得及先算（局面没变就不重复算）
        team.pre_marks(ctx)
    if ctx.r.tap(seen, BOX["move.ok"], f"确认（移动到{MOVE_NAMES[kind]}）") == "changed":
        return None
    s.step_on(kind, t.pending_ly)
    prev = s.fight
    s.fight = Fight(kind=kind, hands=ctx.hands()) if kind in BATTLE_KINDS else None
    if s.fight is not None and prev is not None and prev.result is False and prev.kind == kind:
        s.fight.lost, s.fight.attempt = prev.lost, prev.attempt      # 上一次输了但败北被免除、又走回这一格：输过的队接着排除
    if s.area_map is not None and s.cur_ly is not None and kind in BATTLE_KINDS:
        s.area_map.set_tile(s.col, s.cur_ly, kind, True)
    t.arriving, t.arrive_wait, t.pending_ly = True, 0, None
    t.pending_fight, t.pending_move = None, None
    ctx.r.wait_leave(seen.page)
    return None


PAGES = {
    "map": Page(on_map, same_limit=12),
    "dlg_move": Page(on_move, stage=INSIDE),
    "dlg_monster": Page(on_monster, stage=INSIDE),
    "dlg_end": Page(on_end, stage=INSIDE),
}
