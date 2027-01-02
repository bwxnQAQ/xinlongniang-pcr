"""一局的状态：只放在这一个数据类里，各个子流程都读写它，不各自留开关。

名单和遗物两张清单按判断模块的编号记；每次有角色或遗物加入就当场记，回到地图时拿地图上的角色数、遗物数对一次账。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from longniang_pcr.maze.route import AreaMap, Route

# 一局走到哪一步了（页面的处理器按这个把关：没出发过的局里的页面不碰）
OUTSIDE, DEPARTED, CONFIRMED, INSIDE = 0, 1, 2, 3
BATTLE_KINDS = ("normal", "extreme", "boss")


@dataclass
class Hud:
    """地图上的四个数。读不出来是 None；前三个一局里只增不减。"""
    chars: int | None = None
    relics: int | None = None
    chests: int | None = None
    coins: int | None = None


@dataclass
class Fight:
    """正在打的这一场（从走上战斗格到回地图）。"""
    kind: str = ""                               # normal / extreme / boss
    enemy: str | None = None                     # 认出来的敌人名字
    quest: int | None = None                     # 对上的关卡编号（认不出敌人 = None，问这一层的通用队）
    attempt: int = 0                             # 第几次打（0 = 第一次）
    teams: list[list[int]] = field(default_factory=list)       # 这一次上的队，按出场顺序
    lost: list[list[int]] = field(default_factory=list)        # 这一场前几次输过的队（不再上）
    predicted: dict[str, Any] = field(default_factory=dict)    # 判断模块预计的输赢、用时、打掉比例
    sims: int | None = None                      # 判断模块这一题比了多少组
    reason: str = ""                             # 判断模块给的一句理由
    started: float = 0.0                         # 战斗开始的时刻（现实时间）
    game_seconds: float | None = None            # 游戏计时器走了多少秒
    enemy_read: bool = False                     # 「战斗准备」上认过敌人了
    enemy_tries: int = 0
    result: bool | None = None                   # 最近一次打的结果（True 赢）；None = 还没打完
    logged: bool = False                         # 最近一次的战斗记录写过了
    waived: bool = False                         # 输了但败北被遗物免除（失败页面上只有「下一步」）
    said_defeat: bool = False                    # 失败页面上该说的话说过了
    hp: int | None = None                        # 这一次打的时候最后读到敌人还剩多少血（战斗画面顶上那行数；没有 / 没读到 None）
    hp_top: int | None = None                    # 敌人的总血量（读到过一次就记着，后面的读数拿它核对）
    hands: int = -1                              # 认这一场的时候你动过模拟器几次：之后又动过，眼前的就不一定还是这一场（见 battle.on_ready）；-1 = 没记
    kept: bool = False                           # 这一次没换队，用的是前面留下的那一队（勾了「普通战斗不换队」）


@dataclass
class Scratch:
    """做到一半的小事：只在一两步之间有用，回到地图、换了页面就清掉。放在这里而不是散在各个子流程里。"""
    opening: list[int] | None = None             # 开局三人：判断模块选的三个编号
    scout_step: int = 0                          # 开局看首领：看到第几只了（2 = 看完了）
    scout_wait: bool = False                     # 刚点了进度条上的首领图标
    scout_miss: int = 0
    arriving: bool = False                       # 确认移动后人物正在走过去
    arrive_wait: int = 0
    map_idle: int = 0                            # 地图上连着几次没看到发光的格子
    glow_search: int = 0                         # 一直没看到发光的格子、拖地图去找过几次
    pending_ly: int | None = None                # 正要走上去的那一格在哪一行
    pending_kind: str | None = None              # 地图上看那一格是什么（normal / extreme / boss / None = 非战斗或没认出来）
    pending_fight: Any = None                    # 点那一格的时候 state.fight 是哪一场（之后开打的是新的一场；还是这一场 = 没开打）
    pending_move: str | None = None              # 点那一格以后「移动目标确认」上写的类型（确认没点成时补记这一步用）
    fix_wait: int = 0                            # 眼前的格子和记着的位置对不上：先等了几轮再看（画面可能还在变）
    join_tries: int = 0                          # 「角色加入」上名字还没显示全，等了几次
    join_done: bool = False                      # 这一个「角色加入」已经记过了
    join_found: dict[int, Any] = field(default_factory=dict)    # 这一个「角色加入」读到的行：{从上往下第几行: Joined}（人多要往上拖着读）
    join_offset: float = 0.0                     # 列表往上拖过多少像素（量出来的）
    join_ref: float = 0.0                        # 刚往上拖过：拖之前最下面那一整行小头像的中心 y（拖之前那一眼的画面放在 ctx.services["join_prev"]）
    join_swipes: int = 0                         # 往上拖了几次
    choice_tries: int = 0                        # 三选一页面上的字还没显示全，等了几次
    settle_tries: int = 0                        # 三选一的卡片还在往上滑（「选择」按钮不在一条线上），等了几次
    stuck_pick: tuple[str, str, int] | None = None   # 三选一点了「选择」页面一直没走：(哪种题, 候选, 选的第几个)，同一道题再见到照它再点
    guild_swipes: int = 0                        # 公会选择页：朝一个方向拖了几次
    guild_dir: int = -1
    guild_turns: int = 0
    guild_nudges: int = 0
    guild_blank: int = 0
    guild_view: dict[str, float] | None = None
    win_wait: int = 0                            # WIN! 上「下一步」还没出来，等了几轮
    fresh_relics: list[dict[str, Any]] = field(default_factory=list)     # 刚得到、名字没读出来的遗物（回到地图就不再等名字了）
    items_read: bool = False                     # 这一个「获得道具」对话框上的字读过了
    score_said: bool = False                     # 「算不了分数」说过了
    effect_said: float = 0.0


@dataclass
class RunState:
    # ---- 这一局是谁、走到哪了 ----
    lap: int = 0
    guild: str = ""
    stage: int = OUTSIDE
    took_over: bool = False                      # 接手的进行中的一局（前面走过什么没看到）
    history_unseen: bool = False                 # 中途接手（勾了「接着打」）：接手以前走过的格子、打过几场普通 / 极难没看到，不估分
    mid_area: bool = False                       # 接手以后第一次看全图：是从这个区域的中途开始看的
    area: int = 1
    col: int = 0                                 # 站在这个区域的第几列（0 = 还没走）
    cur_ly: int | None = None                    # 站在哪一行
    moves: list[str] = field(default_factory=list)             # 走过的格子种类，按顺序
    area_moves: list[str] = field(default_factory=list)        # 这个区域里走过的格子种类
    tmp: Scratch = field(default_factory=Scratch)
    bosses: list[str | None] = field(default_factory=lambda: [None, None])   # 开局读到的区域 3 首领、最终首领
    # ---- 两张清单 ----
    roster: list[int] = field(default_factory=list)            # 已加入的角色编号
    unknown_joins: int = 0                       # 加入了但没认出来的角色有几个
    borrowed: list[int] = field(default_factory=list)          # 名单里只有借来的那一张的角色（公会借的，按 NPC 版的练度算）
    relics: list[Any] = field(default_factory=list)            # 已有遗物：编号；名字没读出来的记 {"系列": …, "标记": …}
    hud: Hud = field(default_factory=Hud)
    synced: bool = True                          # 两张清单和地图上的数对得上
    relics_seen: bool = False                    # 这一局的遗物清单照「现在的状况」核对过（接手的一局一定要核对过才许问判断模块）
    # ---- 地图和路线 ----
    area_map: AreaMap | None = None
    route: Route | None = None
    blind: bool = False                          # 这个区域的全图没看成（拖动量不出挪了多少……）：按眼前能走的格子挑，到下个区域再看全图
    resurveys: int = 0                           # 这个区域里因为「走不到尽头」从人物现在的位置重新看了几遍全图
    # ---- 战斗 ----
    fight: Fight | None = None
    # 单队的「队伍编组」（普通、极难战斗用的那一队）里现在编着谁：这一局里工具自己编好、开打前记下的（「普通战斗不换队」用）。
    # 首领战的三队游戏另外存，编首领战不动它（2026-12-06 排查包 145533：打完区域 3 首领，下一场的队里还是首领战之前那一场的人）。None = 不知道
    team_now: list[int] | None = None
    team_now_hands: int = -1                     # 记 team_now 的时候你手动操作过模拟器几次：之后又动过，就不当真（可能动过队伍）
    # 「队伍编组」名单按属性页签看全的那一次记下的样子（2026-12-09 用户要的「编队能省的操作都省」）：
    # {"tabs": {页签: [(角色编号或 None, 借来的), …按名单上的先后]}, "units": [...], "unknown": 认不出的张数, "hands": 那时手动操作过几次, "full_tabs": [...]}
    # 下一次编队名单没少人、你没动过模拟器、新加入的人都认得出属性：只重看新来的人所在的页签，别的页签照这里的位置找。None = 没有（或者不能用了）
    team_layout: dict | None = None
    # 首领战的三队里各是谁：这一局最近一次首领战开打时工具自己编好的 {队伍号: [角色编号]}（2026-12-09）。
    # 新的一局三队都是空的（12-09 真机第 1 局：上一局最终首领编满了三队，这一局区域首领进去三队都空着）。
    # 首领战队伍 1 沿用 team_layout 时，按它算别的队伍里有谁（卡上写着「队伍N」）。None = 说不准（编到一半、成员认不全）
    boss_left: dict | None = field(default_factory=dict)
    ex_moved: bool = False                       # 首领战编队时自动装备过特别装备（「选择其他角色装备中的特别装备」会把单队那几个人身上的拿走）
    wins: dict[str, int] = field(default_factory=lambda: {k: 0 for k in BATTLE_KINDS})
    losses: int = 0
    # ---- 怎么结束的 ----
    retreat: bool = False                        # 决定撤退：回到地图就点「撤退（无报酬）」
    restart: bool = False                        # 撤退以后重开一局
    why: str = ""                                # 为什么撤退 / 停下
    ended: bool = False                          # 已经点过撤退或结算
    at_final: bool = False                       # 走到最终首领跟前了
    cleared: bool = False                        # 打完最终首领、结算了
    passes_before: int | None = None             # 出发前的通行证张数
    pass_unsure: bool = False                    # 换过日 / 中途接手：通行证张数不比了
    settled: str = ""                            # 最终首领跟前怎么定的：hold 停下等玩家 / redo 分不够撤退重打 / fight 打
    rejoin: bool = False                         # 换日、掉线以后正在走回这一局
    rejoin_taps: int = 0
    final_score: int | None = None               # 走到最终首领跟前时算的「打掉它能得多少分」

    # ---- 名单和遗物 ----
    def join(self, unit: int | None) -> None:
        """有角色加入。认不出来的（None）只记数，不进名单。"""
        if unit is None:
            self.unknown_joins += 1
        elif unit not in self.roster:
            self.roster.append(unit)

    def gain_relic(self, relic: Any) -> None:
        """得到一件遗物：编号，或者名字没读出来时的 {"系列": …, "标记": …}。"""
        self.relics.append(relic)
        if isinstance(relic, dict):
            self.tmp.fresh_relics.append(relic)

    def name_relic(self, relic: int, series: str | None = None, marks: int | None = None) -> bool:
        """对话框上读到了一件遗物的名字。已经记过的不重复记；刚才没读出名字、只记了系列和标记数的那一件就是它 → 换成编号；
        都不是 → 新得的一件。返回 True = 清单变了。"""
        if relic in self.relics:
            return False
        for d in self.tmp.fresh_relics:
            if (series is None or d.get("系列") == series) and (marks is None or int(d.get("标记") or 0) == int(marks)):
                self.tmp.fresh_relics.remove(d)
                self.relics[next(i for i, r in enumerate(self.relics) if r is d)] = relic
                return True
        self.relics.append(relic)
        return True

    def relics_trusted(self) -> bool:
        """遗物清单能不能拿去问判断模块：每一件都有编号、件数和地图上的数一样；接手的一局还得照「现在的状况」核对过。"""
        if any(not isinstance(r, int) for r in self.relics):
            return False
        if self.took_over and not self.relics_seen:
            return False
        return self.hud.relics is None or self.hud.relics == len(self.relics)

    def check_counts(self) -> bool:
        """拿地图上的角色数、遗物数对账。对不上（或者没读出来）返回 False：流程要把名单和遗物重读一遍。"""
        chars_ok = self.hud.chars is not None and self.hud.chars == len(self.roster) + self.unknown_joins
        relics_ok = self.hud.relics is not None and self.hud.relics == len(self.relics)
        self.synced = chars_ok and relics_ok
        return self.synced

    def joined_count(self) -> int:
        """加入人数（公主魅惑、缚誓玫瑰按它算）：以地图上的数为准，没读出来用名单的。"""
        return self.hud.chars if self.hud.chars is not None else len(self.roster) + self.unknown_joins

    # ---- 走到哪了 ----
    def enter_area(self, area: int) -> None:
        self.area, self.col, self.cur_ly, self.area_map, self.route = area, 0, None, None, None
        self.area_moves, self.blind, self.resurveys = [], False, 0

    def step_on(self, kind: str, ly: int | None) -> None:
        """走上了一格。"""
        self.moves.append(kind)
        self.area_moves.append(kind)
        self.col += 1
        self.cur_ly = ly

    def want_retreat(self, why: str, restart: bool) -> None:
        self.retreat, self.why, self.restart = True, why, restart

    def snapshot(self) -> dict[str, Any]:
        """写进日志用：现在的状态（地图和路线只留摘要）。"""
        out = asdict(self)
        out["area_map"] = None if self.area_map is None else {"area": self.area_map.area, "cols": self.area_map.last}
        out["route"] = None if self.route is None else {"path": self.route.path, "value": self.route.value, "ok": self.route.ok}
        return out


@dataclass
class LapResult:
    """一局怎么结束的（外圈按它决定重开、接着打下一局还是停下）。"""
    ok: bool = True                              # 没出岔子（通行证对得上）
    cleared: bool = False
    at_final: bool = False
    restart: bool = False
    hold: bool = False                           # 停在最终首领跟前等玩家（没勾「使用门票」）
    why: str = ""
    pass_note: str = ""
    seconds: float = 0.0
    score: int | None = None
    state: dict[str, Any] = field(default_factory=dict)
