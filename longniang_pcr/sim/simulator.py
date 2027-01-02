"""模拟接入：判断模块只通过这里问 PCRCalculator。启动和关闭模拟程序、批量发请求、读结果、缓存、读游戏资料。

谁开的谁关：新龙娘pcr 的窗口一打开就在后台开模拟程序（它是「主人」，退出时关掉）；跑迷宫、扫描这些子程序看到它已经开着，
就直接接上去用（不再另开一个，也不关它）。没有窗口、从命令行直接跑的时候，子程序自己开、自己关。
开着的那一个写在运行目录的 sim_server.json 里（端口、进程号、模拟程序的身份、这次加载的数据版本）。

模拟程序没装、起不来、中途退出时不中断：状态变成「没接模拟」并写明原因，判断模块据此退回只用训练数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import paths
from longniang_pcr.account.store import Account
from longniang_pcr.sim import install
from longniang_pcr.sim import request as R
from longniang_pcr.sim import skip as SK
from longniang_pcr.sim.cache import CAP as CACHE_CAP, ResultCache
from longniang_pcr.sim.gamedata import KIND_CN, MODE_CHANGE, SUMMON, GameData, read_db
from longniang_pcr.sim.netwatch import QUIET_LIMIT, NetWatch, StartWatch, explain_stall
from longniang_pcr.sim.server import Server, ServerInfo, find_exe, memory_mb, open_local, port_in_use, read_log
from longniang_pcr.reasons import Told, gist

START_NONE = ("模拟程序启动不了。可能的原因：杀毒软件拦了它、删了它的文件；下载的文件不完整。"
              "怎么办：把 %LOCALAPPDATA%\\xinlongniang-pcr\\pcrcalc 加进杀毒软件的信任区，再重新启动模拟程序；还不行就重新下载它。")
START_EXIT = ("模拟程序中途退出了。可能的原因：内存不够（它自己要好几 GB）；杀毒软件拦了它；下载的文件不完整。"
              "怎么办：关掉占内存的软件，把 %LOCALAPPDATA%\\xinlongniang-pcr\\pcrcalc 加进杀毒软件的信任区，再重新启动模拟程序；还不行就重新下载它。")
START_SLOW = ("模拟程序等了太久还没准备好。可能的原因：电脑正忙、硬盘很慢；网络很慢，第一次要下的数据还没下完。"
              "怎么办：关掉别的占电脑的程序，再重新启动模拟程序；第一次启动的话开着代理（全局 / 系统代理）再试。")
START_BROKE = ("模拟程序加载数据的时候出错了，没法往下走。可能的原因：下载到一半断了；这一版 PCRCalculator 还读不了最新的游戏数据。"
               "怎么办：检查一下网络，再重新启动模拟程序；一直这样就等 PCRCalculator 出新版（新龙娘pcr 会自动同步）。")


def start_failed(alive: bool, plain: str, reason: str, tail: str) -> str:
    """模拟程序没起来：先是给人看的（出了什么事、可能的原因、怎么办），英文的原文放在最后，留着排查用。"""
    head = plain or (START_SLOW if alive else START_EXIT)
    return (head + "\n（下面是它自己的日志，排查用）" + (f"\n它说：{reason}" if reason else "")
            + f"\n日志最后几行（完整的在 logs\\sim_server.log）：\n{tail}")


READY = "在"
PREPARING = "模拟正在准备"
OFF = "没接模拟"
CN_VERSION = re.compile(r"^\d{12}$")              # 国服数据版本就是时间：202611302102 = 2026-11-30 21:02
# 国服出了新数据、PCRCalculator 却读不了（2026-12-15：prod202612111840「Rainbow table not found」，它的反哈希表里没有这一版，
# 模拟程序一启动就退出，谁都开不了模拟）：退回它读得了的上一版国服数据接着用，等 PCRCalculator 出新版再换
CN_UNREADABLE = re.compile(r"反哈希失败|Rainbow table not found|unhash", re.I)
CN_FAILED_VER = re.compile(r"(?:dataVersion=prod|数据库 prod)(\d{12})")
PIN_FILE = "sim_data_pin.json"                     # 退回旧数据的记录（运行目录里）：同一个模拟程序，隔 PIN_RETRY 才再试最新的
PIN_RETRY = 24 * 3600.0                            # 模拟程序换了版本马上再试；没换的话一天试一次（每试一次它要白下一份数据库、多等十几秒）
# 它读不了的那一版，下载下来标成 invalid 留着（每试一次留一份，2026-12-15 真机一份 43 MB）：在新龙娘pcr 自己的运行目录里就清掉
BAD_DOWNLOAD = r"prod{ver}\.db\.download-[0-9A-Za-z]+\.invalid-[0-9A-Za-z]+-[0-9A-Za-z]+\.tmp"
# 这台电脑上一份旧的国服数据都没有（新装的、模拟程序从没开成过）时退回这几版里能退的最新一版：训练数据就是在这几版上训练的，
# PCRCalculator 2.11.1 都读得了；本机没有的话它自己去下（会多等一会儿）。新的写在前面
KNOWN_GOOD_CN = ("202612302145", "202612301359", "202611302102")
DEFAULT_VERSION_DATA = {"useJP": False}           # 只改「用国服数据」这一项，别的（日服角色数据版本、取最新国服数据）用模拟程序自己的默认
MEMO_MAX = 200_000                                # 内存里记多少场结果（再多就清掉重记）
RETRY_WAITS = (3.0, 7.0, 15.0)                    # 模拟程序一时没回答（训练里每半小时左右有一次 WinError 10060）：隔这么久重发，三次都不通才算它出问题
WARM_CHUNK = 16                                   # 热身每批几场（第一次要下载资源时一批要很久，批小一点进度报得勤）
WARM_TRIES = 3                                    # 热身里召唤、变身没看到放出来：最多试几次（每次换一关）
WARM_SEED = 666
SKILL_DONE_FRAMES = 300                           # 技能开始以后战斗又打了这么多帧（5 秒）还没记到结束：也算放出来了
STUCK_AGAIN = "这一场上次在模拟程序里卡住了（60 秒没算完），这次不再算"
WATCHED_TIMEOUT = 6 * 3600.0                      # 热身那种「边等边看」的请求：连接本身的时限（真正决定放弃的是日志很久没动静）
WATCH_EVERY = 1.0                                 # 边等边看：每隔这么久看一眼（停止、日志、模拟程序还在不在）
# 一局里面的模拟请求（不是热身）等久了也看模拟程序自己的日志（2026-12-06 排查包 182357：它在现下热身没用到的战斗资源、连不上日服的服务器，
# 判断模块等它，工具一声不响地停在三选一上 25 分钟）
MIN_LIMIT = 60.0                                  # 一批模拟最少等这么久才算没回答（一场 3 秒，少于 20 场的批也按 60 秒）
SLOW_SAY = 20.0                                   # 一批等了这么久还在现下资源：每隔这么久往运行记录里写一句下到哪了
DL_STALL = 180.0                                  # 现下资源从第一次没下成起，这么久一个也没下好：多半连不上，不等了
DL_MOVING = 150.0                                 # 模拟程序的日志这么久内还有下载的新消息：算它还在下，不按「没回答」的时限算


@dataclass
class SimStatus:
    state: str = OFF
    reason: str = "还没启动"
    port: int = 0
    pid: int | None = None
    ready_seconds: float | None = None
    data_versions: list[str] = field(default_factory=list)
    cn_version: str = ""
    program: str = ""
    owner: bool = False                           # 是不是这个进程开的（是的话退出时要关）
    owner_pid: int = 0                            # 开它的那个进程（新龙娘pcr 的窗口或者单独跑的子程序）
    version: str = ""                             # PCRCalculator 的版本（例 2.11.1；认不出是空的）
    warm: str = ""                                # 热身过的账号数据和游戏数据（一样就不用再热身）
    newest_cn: str = ""                           # 国服最新的数据它读不了、退回了旧的：最新的那一版（空 = 没退）


@dataclass(frozen=True)
class WarmCheck:
    """热身里这一场要看到放出来的技能（召唤、变身）。"""
    who: frozenset                                # 放技能的单位编号（敌人：模型编号和敌人编号都认）
    groups: tuple                                 # 每一组技能里至少放出一个（召唤一组、变身一组）
    name: str                                     # 说给人听的，例「千歌（召唤）」「黄蜂女王（召唤，极难战斗 770421301）」
    unit: int = 0                                 # 玩家角色编号（敌人那一项是 0）
    npc: bool = False                             # 按借来的 NPC 版练度打的那一种
    quest: int = 0                                # 敌人那一项：哪一关


@dataclass
class WarmItem:
    """热身的一场。"""
    battle: R.Battle
    check: WarmCheck | None = None
    tries: int = 0                                # 第几次试（0 起）
    outcome: R.Outcome | None = None


@dataclass
class WarmReport:
    """一次热身里召唤、变身放没放出来，遗物那一场打成了没有。"""
    units: int = 0                                # 要放的角色（这个账号能用的、会召唤或变身的；两种练度各算一个）
    enemies: int = 0                              # 要放的敌人（关卡）
    seen: list = field(default_factory=list)
    missed: list = field(default_factory=list)    # 试了 WARM_TRIES 次都没看到放出来
    unknown: list = field(default_factory=list)   # 模拟程序没给技能记录，看不出来
    relics: int = 0                               # 带着打的有战斗技能的遗物几件（0 = 没打这一场）
    relic_ok: bool = False
    stuck: int = 0                                # 模拟程序自己放弃了几场（一场算了 60 秒还没完）
    battles: int = 0                              # 一共打了几场

    def text(self) -> str:
        """一两句话（写进运行记录、界面的日志）。"""
        parts = []
        if self.units or self.enemies:
            s = f"会召唤、会变身的角色 {self.units} 个（两种练度都会上场的各算一个）和会召唤的敌人 {self.enemies} 关"
            if not self.missed and not self.unknown:
                s += "，召唤、变身都放出来了"
            else:
                s += f"，放出来了 {len(self.seen)} 个"
                if self.missed:
                    more = "等" if len(self.missed) > 6 else ""
                    s += f"；{len(self.missed)} 个试了 {WARM_TRIES} 次都没看到放出来（{'、'.join(self.missed[:6])}{more}，真用到时模拟程序会现下）"
                if self.unknown:
                    s += f"；{len(self.unknown)} 个看不出来（这一版模拟程序没给技能记录）"
            parts.append(s)
        if self.relics:
            parts.append(f"带 {self.relics} 件有战斗技能的遗物打的那一场{'打成了' if self.relic_ok else '没打成'}（让模拟程序读进「迷宫效果用敌人」299900）")
        if self.stuck:
            parts.append(f"有 {self.stuck} 场模拟程序卡住了、60 秒后自己放弃（不影响别的）")
        return "；".join(parts) + ("。" if parts else "")


@dataclass
class _WarmCtx:
    difficulty: int
    plan: list
    first: tuple
    strong: list                                  # 能上场的角色按练度从强到弱（会召唤、变身的角色的队友从这里挑）
    setups: list                                  # 会召唤、变身的角色依次试的关卡
    relics: tuple
    outline: str = ""                             # 一句话：热身打哪几样、各几场


def _bucket(rarity: int) -> int:
    """战斗里的样子按星级分三档（PCRCalculator 的 UnitUtility.GetSkinId：角色编号 + 10 / 30 / 60）。"""
    return 1 if rarity <= 2 else (3 if rarity <= 5 else 6)


def _own_used(account: Account, gd: GameData, u: int) -> bool:
    """这个角色上场时用自己的练度（有，而且不低于 NPC 标准）。"""
    own, npc = account.units.get(u), gd.npc.get(u)
    return own is not None and (npc is None or not R.below_npc(own, npc, gd.units.get(u)))


def _npc_too(account: Account, gd: GameData, u: int) -> bool:
    """自己的练度会上场，名单上借来的那一张（NPC 版）也会上场，而且两种星级档次不一样：战斗里的样子、★6 的 UB 都不一样，两种都要热身。"""
    npc = gd.npc.get(u)
    return npc is not None and _own_used(account, gd, u) and _bucket(account.units[u].rarity) != _bucket(npc.rarity)


def _variants(account: Account, gd: GameData, u: int) -> list[bool]:
    """这个角色上场时会用哪几种练度：False = 自己的，True = 借来的 NPC 版。"""
    if _own_used(account, gd, u):
        return [False, True] if _npc_too(account, gd, u) else [False]
    return [True] if u in gd.npc else []


def _strength(account: Account, gd: GameData, u: int) -> tuple:
    """练度强弱（挑队友用）：上场时用的那一份的星级、等级、品级、专武等级。"""
    try:
        b = R.unit_build(account, gd, u)
    except KeyError:
        return (0, 0, 0, 0, -u)
    return (b.rarity, b.level, b.rank, b.uniqueEqLv, -u)


def _hp(q: Any) -> int:
    return sum(e.hp for e in q.enemies)


def _trigger_quests(gd: GameData, difficulty: int) -> list[int]:
    """会召唤、变身的角色依次试的关：
    1. 这个难度血最厚的那一关（多半是最后一个区域的首领：打不死，只要自己的队撑得住就打满时间，UB 一定放得出来）；
    2. 第 1 区域单个敌人血最厚的那一关（敌人等级低、血厚：自己的队不容易死，也不会一下子打完）；
    3. 第 3 区域血最厚的普通战（五个敌人，中等）。"""
    mine = [q for kind in ("boss", "extreme", "normal") for a in range(1, 6) for q in gd.quests_for(kind, a, difficulty)]
    area1 = [q for q in gd.quests.values() if q.area == 1]
    n3 = gd.quests_for("normal", 3, difficulty) or [q for q in gd.quests.values() if q.kind == "normal"]
    out: list[int] = []
    for pick in (max(mine, key=lambda q: (_hp(q), q.id)) if mine else None,
                 max(area1, key=lambda q: (max(e.hp for e in q.enemies), q.id)) if area1 else None,
                 max(n3, key=lambda q: (_hp(q), q.id)) if n3 else None):
        if pick is not None and pick.id not in out:
            out.append(pick.id)
    return out


def _trigger_battle(u: int, npc: bool, quest: int, strong: list[int], difficulty: int) -> R.Battle:
    """会召唤、变身的角色 + 练度最强的四个队友（撑得久，技能放得出来）。npc：按借来的 NPC 版打。"""
    team = (u,) + tuple(x for x in strong if x != u)[:4]
    return R.Battle(quest, difficulty, team, team, (), 0, WARM_SEED, borrowed=(u,) if npc else ())


def _unit_check(gd: GameData, u: int, npc: bool) -> WarmCheck:
    summon = frozenset(s for t, s in gd.lazy.get(u, ()) if t == SUMMON)
    mode = frozenset(s for t, s in gd.lazy.get(u, ()) if t == MODE_CHANGE)
    what = "、".join(w for w, g in (("召唤", summon), ("变身", mode)) if g)
    name = gd.units[u].name if u in gd.units else str(u)
    return WarmCheck(frozenset({u}), tuple(g for g in (summon, mode) if g), f"{name}（{what}{'，借来的 NPC 版' if npc else ''}）", unit=u, npc=npc)


def _enemy_check(gd: GameData, qid: int) -> WarmCheck | None:
    """这一关的敌人会召唤（召唤出来的在别的关卡里没直接出现过）或者会变身：要看到它放出来。"""
    lz = gd.enemy_lazy.get(qid)
    q = gd.quests.get(qid)
    if not lz or q is None:
        return None
    units = {u for u, _t, _s in lz}
    who = frozenset(units | {e.id for e in q.enemies if e.unit in units})
    summon = frozenset(s for _u, t, s in lz if t == SUMMON)
    mode = frozenset(s for _u, t, s in lz if t == MODE_CHANGE)
    names = "、".join(sorted({e.name for e in q.enemies if e.unit in units}))
    what = "、".join(w for w, g in (("召唤", summon), ("变身", mode)) if g)
    return WarmCheck(who, tuple(g for g in (summon, mode) if g), f"{names}（{what}，{KIND_CN.get(q.kind, q.kind)} {qid}）", quest=qid)


def _skills_seen(o: R.Outcome | None, check: WarmCheck) -> bool | None:
    """这一场里要看的技能放没放出来。None = 模拟程序没给技能记录（看不出来）。
    算放出来：技能开始了，而且记到了结束（这个单位接着放了下一个技能）、或者开始以后战斗又打了 5 秒以上。"""
    if o is None or o.skills is None:
        return None
    for group in check.groups:
        if not any(u in check.who and s in group and a >= 0 and (b >= 0 or o.frames - a >= SKILL_DONE_FRAMES)
                   for u, s, a, b in o.skills):
            return False
    return True


def cn_time_text(version: str) -> str:
    """202611302102 → 2026-11-30 21:02（右上角显示的国服数据更新时间）。"""
    v = str(version)
    return f"{v[0:4]}-{v[4:6]}-{v[6:8]} {v[8:10]}:{v[10:12]}" if CN_VERSION.match(v) else v


def data_key_of(versions: list[str]) -> str:
    """这次加载的几版数据拼成一个键（模拟结果缓存、热身、训练记录都用它认「是不是同一份数据」）。
    2026-12-15：模拟程序日志里几版数据谁先写不固定（同时加载，谁先好谁先写；固定国服版本启动时也会换顺序），
    按出现先后拼，同一份数据会拼出两种键：缓存里明明有却查不到、热身白做一遍。改成固定的顺序：
    日服的（角色、首领）从大到小在前，国服的在后——和以前训练数据里记的写法一样，已有的缓存和训练记录多半还对得上。"""
    vs = [str(v) for v in versions]
    jp = sorted((v for v in vs if not CN_VERSION.match(v)), key=lambda v: (len(v), v), reverse=True)
    cn = sorted((v for v in vs if CN_VERSION.match(v)), key=lambda v: (len(v), v), reverse=True)
    return ",".join(jp + cn)


def default_cache_dir() -> Path:
    """模拟程序的数据缓存（它自己下载的游戏数据和资源）默认放在新龙娘pcr 自己的运行目录里，不和桌面版的混。"""
    return paths.runtime_dir() / "pcrcalc_data"


class Simulator:
    def __init__(self, cfg: dict[str, Any], log: Any = None, cache_path: Path | None = None, snapshot_dir: Path | None = None,
                 server_log: Path | None = None):
        """cache_path / snapshot_dir / server_log：结果缓存、游戏资料快照、模拟程序自己的输出放哪（自测时指到临时文件夹）。"""
        self.cfg = dict(cfg.get("sim") or {})
        self.log = log
        self._snapshot_dir = snapshot_dir or paths.PROJECT_ROOT / "data" / "gamedata"
        self.skip_root = paths.PROJECT_ROOT            # 「模拟不了的人」清单（sim/skip.py）在这下面：热身不打他们（自测时改）
        self._server_log = server_log
        self.status = SimStatus()
        self.server: Server | None = None
        cap_mb = self.cfg.get("cache_mb")                # 模拟结果缓存一共最多多大（MB）；没写就是 2 GB（cache.CAP）
        self.cache = ResultCache(cache_path or paths.runtime_dir() / "sim_cache.sqlite",
                                 cap=int(float(cap_mb) * 1024 * 1024) if cap_mb else CACHE_CAP)
        self._cache_said: set[str] = set()            # 缓存出的错说过哪几种（同一种只说一次）
        self.gamedata: GameData | None = None
        self._lock = threading.Lock()
        self._dl = {"fail_at": 0.0, "said": 0.0}      # 一局里面现下资源：从什么时候起一直下不成（0 = 没有）、上一句进度什么时候说的（几批共用）
        self._tl = threading.local()
        self._memo: dict[str, dict[str, Any]] = {}
        self._fp: dict[int, tuple[Account, str]] = {}
        self.sent = 0                                 # 实际发给模拟程序算了多少场（不算缓存里查到的）
        self.retried = 0                              # 一时没回答、重发以后通了的次数
        self.hits = 0                                 # 缓存里查到的场数
        self.busy_seconds = 0.0                       # 等模拟程序回答一共等了多久
        self.net: NetWatch | None = None              # 最近一次热身时模拟程序下载资源的进度
        self.warm_failed = 0                          # 最近一次热身里，资源没下下来、没打成的场数
        self.warm_report: WarmReport | None = None    # 最近一次热身：召唤、变身放出来了几个，哪些没放出来
        self.stuck_battles = 0                        # 一局里面模拟程序自己放弃了几场（「battle stuck detected」，每场卡 60 秒）
        self._stuck_keys: set[str] = set()            # 卡住过的那几场（缓存键）：同一场再要就不发了，免得再等 60 秒

    # ---------------------------------------------------------------- 启动和关闭
    @property
    def state_file(self) -> Path:
        return paths.runtime_dir() / "sim_server.json"

    def start(self, tick: Callable[[float], None] | None = None, attach_only: bool = False,
              hurry: bool = False, cancel: Callable[[], bool] | None = None) -> bool:
        """接上已经开着的模拟程序，没有就自己开一个（attach_only=True 时不自己开）。成功返回 True；
        不成功时 status 写明原因，游戏资料退回最新的快照。
        hurry、cancel：换新版的时候用。hurry = 原来的还能用，连不上服务器就早点放弃；cancel() 返回 True 就不等了。
        别的进程（新龙娘pcr 的窗口）开的模拟程序还在准备：等它准备好再接上，不另开、不动它。"""
        st = self._read_state()
        if st and int(st.get("owner_pid") or 0) not in (0, os.getpid()) and _pid_alive(int(st["owner_pid"])):
            return self._wait_other(tick)
        if self._attach():
            return True
        if attach_only:
            return self._off("模拟程序没开着", load_snapshot=True)
        info = find_exe(install.server_dir({"sim": self.cfg}))
        if self.cfg.get("command"):                   # 自测用：拿一个假的模拟程序代替
            cmd = [str(x) for x in self.cfg["command"]]
            info = ServerInfo(Path(cmd[-1]).parent, Path(cmd[-1]), "command:" + " ".join(cmd), cmd)
        if info is None:
            return self._off("没找到 PCRCalculator 的模拟程序。可能的原因：还没下载过，或者被杀毒软件删了。怎么办：在界面上点「模拟」那一行重新下载", load_snapshot=True)
        _kill_leftover(self.state_file)
        persistent = str(self.cfg.get("persistent_data_path") or default_cache_dir())
        Path(persistent).mkdir(parents=True, exist_ok=True)
        self._hurry, self._cancel = hurry, cancel
        base_vd = dict(self.cfg.get("version_data") or DEFAULT_VERSION_DATA)
        pin = self._read_pin(info.identity, base_vd)
        newest = ""
        if pin:                                       # 上次最新的国服数据它读不了：直接用上次退回的那一版，不再白等一次
            newest = pin["bad"]
            self._say(f"国服最新数据（{cn_time_text(newest)}）PCRCalculator 还读不了，接着用 {cn_time_text(pin['pin'])} 的数据")
        failed = self._launch(info, persistent, self._pinned(base_vd, pin["pin"]) if pin else base_vd, tick)
        if failed and cancel is not None and cancel():
            return self._off("没等它准备好就停了", load_snapshot=True)
        if failed and not pin and self._may_pin(base_vd):
            bad, back = self._unreadable_cn(), ""
            if bad:
                self._drop_bad_download(persistent, bad)
                back = self._fallback_cn(persistent, bad)
            if bad and back:                         # 最新的国服数据它读不了：退回上一版，这次接着用（不让模拟程序一直开不了）
                self._say(f"国服最新数据（{cn_time_text(bad)}）PCRCalculator 现在还读不了（它的反哈希表里没有这一版，要等 PCRCalculator 出新版），"
                          f"先用 {cn_time_text(back)} 的数据接着跑")
                newest = bad
                failed = self._launch(info, persistent, self._pinned(base_vd, back), tick)
                if failed:                            # 退回的那一版也没开成（比如本机没有、又没下下来）：不记，下次照常先试最新的
                    failed = (f"国服最新数据（{cn_time_text(bad)}）PCRCalculator 现在还读不了，退回 {cn_time_text(back)} 的数据也没开成："
                              "等 PCRCalculator 出新版（新龙娘pcr 会自动同步）。\n" + failed)
                else:
                    self._write_pin(info.identity, bad, back)
            elif bad:
                failed += (f"\n国服最新数据（{cn_time_text(bad)}）PCRCalculator 现在还读不了，这台电脑上也没有它读得了的旧国服数据可以退回："
                           "等 PCRCalculator 出新版（新龙娘pcr 会自动同步）。")
        if failed:
            return self._off(failed, load_snapshot=True)
        version = install.version_of(info.folder)
        versions = self.server.data_versions()
        cn = next((v for v in versions if CN_VERSION.match(v)), "")
        if not cn:                                    # 日志里一版国服数据都没认出来（它又改了日志的写法）：看它的数据文件夹
            cn = self._cn_on_disk(persistent, self.server.version_data)
            versions += [cn] if cn else []
        self.status = SimStatus(READY, "", self.server.port, self.server.proc.pid, self.server.ready_seconds, versions, cn,
                                info.identity, owner=True, owner_pid=os.getpid(), version=version, newest_cn=newest if newest != cn else "")
        self.gamedata = self._load_gamedata(cn, persistent)
        if self.gamedata is None:
            self.stop()
            return self._off("模拟程序开起来了，可国服的数据库没找到。可能的原因：下载到一半断了，或者文件被清理软件删了。"
                             f"怎么办：检查一下网络，再重新启动模拟程序。\n（排查用：没找到 prod{cn}.db，也没有游戏资料快照）", load_snapshot=False)
        self._write_state()
        self._say(f"模拟程序准备好了（{self.server.ready_seconds} 秒，国服数据 {cn_time_text(cn)}）")
        return True

    def _launch(self, info: ServerInfo, persistent: str, version_data: dict[str, Any], tick: Callable[[float], None] | None) -> str:
        """开模拟程序、等它准备好。好了返回空字符串；没好返回原因（模拟程序已经关掉，日志还在）。"""
        try:
            self.server = Server(info, "127.0.0.1", int(self.cfg.get("port") or 18200), self._server_log or paths.logs_dir() / "sim_server.log",
                                 version_data=version_data, persistent_path=persistent)
            self.server.start()
        except OSError as e:
            return START_NONE + f"\n（排查用：{e}）"
        self.status = SimStatus(PREPARING, "第一次要加载数据", self.server.port, self.server.proc.pid, program=info.identity, owner=True,
                                owner_pid=os.getpid(), version=install.version_of(info.folder))
        self._write_state()
        watch = StartWatch(self.server.log_file, hurry=getattr(self, "_hurry", False))
        cancel = getattr(self, "_cancel", None)
        if self.server.wait_ready(float(self.cfg.get("ready_timeout") or 900), tick,
                                  give_up=lambda: watch.give_up() or bool(cancel is not None and cancel())):
            return ""
        alive, plain = self.server.alive(), watch.explain()
        tail, reason = self.server.log_tail(5), self.server.log_reason()
        self._failed_log = self.server.log_file       # 关掉以后还要看它的日志（是不是国服数据读不了）
        self.stop()
        return start_failed(alive, plain or (START_BROKE if alive and watch.give_up() else ""), reason, tail)

    # ---------------------------------------------------------------- 国服最新数据它读不了：退回上一版
    @staticmethod
    def _may_pin(base_vd: dict[str, Any]) -> bool:
        """设置里自己指定了国服数据版本（不取最新的）就不替它退。"""
        return base_vd.get("useLatestProd", True) is not False and not base_vd.get("useJP")

    @staticmethod
    def _pinned(base_vd: dict[str, Any], ver: str) -> dict[str, Any]:
        return {**base_vd, "useLatestProd": False, "BossVersionCN": int(ver)}

    @staticmethod
    def _cn_on_disk(persistent: str, version_data: dict[str, Any] | None) -> str:
        """现在用的是哪一版国服数据：指定了版本就是那一版，没指定就是数据文件夹里最新的那个国服数据库（prod<版本>.db）。都没有返回空。"""
        vd = version_data or {}
        if vd.get("useLatestProd") is False and CN_VERSION.match(str(vd.get("BossVersionCN") or "")):
            return str(vd["BossVersionCN"])
        try:
            return max((m.group(1) for f in Path(persistent).iterdir() if (m := re.fullmatch(r"prod(\d{12})\.db", f.name))), default="")
        except OSError:
            return ""

    def _unreadable_cn(self) -> str:
        """模拟程序的日志里是不是「国服数据库读不了（反哈希失败）」：是就返回读不了的那一版，不是返回空。"""
        log = getattr(self, "_failed_log", None)
        try:
            text = read_log(log) if log is not None else ""
        except OSError:
            return ""
        if not CN_UNREADABLE.search(text):
            return ""
        m = CN_FAILED_VER.search(text)
        return m.group(1) if m else ""

    def _fallback_cn(self, persistent: str, bad: str) -> str:
        """退回哪一版：比读不了的那一版旧的里面最新的——先找它自己缓存里有数据库的（prod<版本>.db），
        再找游戏资料快照有的（它会自己去下那一版），本机都没有就用 KNOWN_GOOD_CN（也比读不了的那一版旧才用）。都不行返回空。"""
        def older(names: list[str], pat: str) -> list[str]:
            return sorted((m.group(1) for n in names if (m := re.fullmatch(pat, n)) and m.group(1) < bad), reverse=True)
        try:
            cached = older([f.name for f in Path(persistent).iterdir()], r"prod(\d{12})\.db")
        except OSError:
            cached = []
        try:
            snaps = older([f.name for f in self._snapshot_dir.iterdir()], r"cn_(\d{12})\.json")
        except OSError:
            snaps = []
        known = [v for v in KNOWN_GOOD_CN if v < bad]
        return (cached or snaps or known or [""])[0]

    def _drop_bad_download(self, persistent: str, bad: str) -> None:
        """它读不了的那一版：下载下来、标成 invalid 留着的那份（BAD_DOWNLOAD）没有用了，每试一次又多一份。
        数据文件夹在新龙娘pcr 自己的运行目录里（默认就是）才清；设置里指到别处（比如桌面版 PCRCalculator 自己的数据文件夹）不动。"""
        try:
            root = Path(persistent).resolve()
            root.relative_to(paths.runtime_dir().resolve())
        except (OSError, ValueError):
            return
        pat = re.compile(BAD_DOWNLOAD.format(ver=re.escape(bad)))
        freed = 0
        try:
            for f in list(root.iterdir()):
                if pat.fullmatch(f.name) and f.is_file():
                    size = f.stat().st_size
                    f.unlink()
                    freed += size
        except OSError:
            pass
        if freed:
            self._say(f"清掉了它读不了的那一版下载下来的数据库（{freed / 1048576:.0f} MB，留着没有用）")

    @property
    def _pin_file(self) -> Path:
        return paths.runtime_dir() / PIN_FILE

    def _read_pin(self, program: str, base_vd: dict[str, Any]) -> dict[str, Any] | None:
        """上次退回旧数据的记录还算数（同一个模拟程序、没过 PIN_RETRY）就返回它；模拟程序换了版本、过了时间：再试一次最新的。"""
        if not self._may_pin(base_vd):
            return None
        try:
            d = json.loads(self._pin_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ok = (isinstance(d, dict) and d.get("program") == program and CN_VERSION.match(str(d.get("pin", "")))
              and CN_VERSION.match(str(d.get("bad", ""))) and time.time() - float(d.get("at") or 0) < PIN_RETRY)
        return d if ok else None

    def _write_pin(self, program: str, bad: str, back: str) -> None:
        try:
            self._pin_file.parent.mkdir(parents=True, exist_ok=True)
            self._pin_file.write_text(json.dumps({"program": program, "bad": bad, "pin": back, "at": time.time(),
                                                  "when": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _read_state(self) -> dict[str, Any] | None:
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _wait_other(self, tick: Callable[[float], None] | None) -> bool:
        """别的进程开的模拟程序：在准备就等，好了就接上；那边没开成就照它写的原因说「没接模拟」。"""
        t0 = time.time()
        limit = float(self.cfg.get("ready_timeout") or 900)
        while time.time() - t0 < limit:
            d = self._read_state() or {}
            if d.get("state") == READY:
                if self._attach():
                    return True
                return self._off("新龙娘pcr 的窗口开着的模拟程序接不上。可能的原因：它刚好退出了，或者电脑太忙没来得及回答。"
                                 "怎么办：等界面上「模拟」那一行变绿再来一次；一直这样就点那一行重新启动它", load_snapshot=True)
            if d.get("state") != PREPARING or not _pid_alive(int(d.get("owner_pid") or 0)):
                return self._off(str(d.get("reason") or "新龙娘pcr 的窗口那边的模拟程序没开成"), load_snapshot=True)
            if tick:
                tick(time.time() - t0)
            time.sleep(0.5)
        return self._off("等新龙娘pcr 的窗口那边的模拟程序准备好，等了太久。可能的原因：它还在下载、热身。"
                         "怎么办：看一眼界面上「模拟」那一行，变绿了再来一次", load_snapshot=True)

    def _attach(self) -> bool:
        """运行目录里记着一个开着的模拟程序、而且它能回答：接上去用。"""
        d = self._read_state()
        if not d or d.get("state") != READY or not d.get("port"):
            return False
        probe = Server.__new__(Server)
        probe.host, probe.port = "127.0.0.1", int(d["port"])
        if not port_in_use(probe.host, probe.port) or not Server.answers(probe):
            return False
        self.server = probe
        probe.proc = None
        self.status = SimStatus(READY, "", int(d["port"]), d.get("pid"), d.get("ready_seconds"), list(d.get("data_versions") or []),
                                str(d.get("cn_version") or ""), str(d.get("program") or ""), owner=False,
                                owner_pid=int(d.get("owner_pid") or 0), version=str(d.get("version") or ""), warm=str(d.get("warm") or ""),
                                newest_cn=str(d.get("newest_cn") or ""))
        persistent = str(self.cfg.get("persistent_data_path") or default_cache_dir())
        self.gamedata = self._load_gamedata(self.status.cn_version, persistent)    # 快照旧了（比如没有 EX 的主属性、词条）就从数据库重读
        if self.gamedata is None:
            return False
        self._say(f"接上了已经开着的模拟程序（端口 {self.status.port}，国服数据 {cn_time_text(self.status.cn_version)}）")
        return True

    def _write_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(asdict(self.status), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def stop(self) -> None:
        """自己开的：关掉；接上去用的：只是不再用它。"""
        owner = self.status.owner
        if self.server is not None and owner:
            self.server.stop()
            try:
                self.state_file.unlink()
            except OSError:
                pass
        self.server = None
        if self.status.state != OFF:
            self.status = SimStatus(OFF, "已关闭")

    def close(self) -> None:
        self.stop()
        self.cache.close()

    @property
    def ready(self) -> bool:
        if self.status.state != READY or self.server is None:
            return False
        return self.server.alive() if self.status.owner else True

    def memory_mb(self) -> int | None:
        return memory_mb(int(self.status.pid)) if self.ready and self.status.pid else None

    def _off(self, reason: str, load_snapshot: bool) -> bool:
        mine = self.status.owner or not self._read_state()
        self.status = SimStatus(OFF, reason, owner_pid=os.getpid())
        if mine:
            self._write_state()                       # 写下原因：接着开的子程序照这个说，不再自己乱开
        if load_snapshot:
            self.gamedata = self._latest_snapshot()
        self._say(f"没接模拟：{reason}")
        return False

    # ---------------------------------------------------------------- 游戏资料
    def snapshot_dir(self) -> Path:
        return self._snapshot_dir

    def _snapshot(self, cn: str) -> GameData | None:
        snap = self.snapshot_dir() / f"cn_{cn}.json"
        if not cn or not snap.is_file():
            return None
        try:
            return GameData.load(snap)
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _load_gamedata(self, cn: str, persistent: str) -> GameData | None:
        """优先读模拟程序这次用的国服数据库，读完存一份快照；读不到就用最新的快照。"""
        got = self._snapshot(cn)
        db = Path(persistent) / f"prod{cn}.db"
        if got is not None and (got.ex_complete() or not (cn and db.is_file())):
            return got                                  # 旧快照里特别装备没有主属性和词条：数据库在就重读一遍
        if cn and db.is_file():
            gd = read_db(db, cn)
            gd.save(self.snapshot_dir() / f"cn_{cn}.json")
            return gd
        return self._latest_snapshot()

    def _latest_snapshot(self) -> GameData | None:
        for snap in sorted(self.snapshot_dir().glob("cn_*.json"), reverse=True):
            try:
                return GameData.load(snap)
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return None

    # ---------------------------------------------------------------- 模拟
    def data_key(self) -> str:
        return data_key_of(self.status.data_versions)

    def account_fp(self, account: Account) -> str:
        """账号数据的指纹（训练数据记着它：账号变了，训练数据算过期）。"""
        return self._account_fp(account)

    def _account_fp(self, account: Account) -> str:
        """记着上一个账号对象的指纹。连那个对象一起记：只按 id() 记的话，旧对象被回收、新读进来的账号碰巧拿到同一个 id，
        就会拿到旧账号的指纹（界面每次重读 account.json 时就可能碰上）。"""
        got = self._fp.get(id(account))
        if got is not None and got[0] is account:
            return got[1]
        fp = hashlib.sha256(account.to_json().encode("utf-8")).hexdigest()[:16]
        self._fp = {id(account): (account, fp)}
        return fp

    def key(self, b: R.Battle, account: Account, hits: bool, skills: bool = False) -> str:
        """一场的缓存键：模拟程序身份 + 游戏数据版本 + 账号数据 + 这一仗。拼出来的请求只由这几样决定。"""
        text = f"{R.REQUEST_FORMAT}|{self.status.program}|{self.data_key()}|{self._account_fp(account)}|{int(hits)}|" \
               f"{b.quest}|{b.difficulty}|{sorted(b.team)}|{sorted(b.owned)}|{sorted(b.relics)}|{b.coins}|{b.seed}"
        lent = sorted(set(b.team) & set(b.borrowed))
        if lent:                                    # 上场的人里有借来的（按 NPC 版算）：和自己的那份算出来的不一样
            text += f"|lent{lent}"
        if skills:                                  # 要了技能记录的（热身用）：结果里多一项，和平常的分开
            text += "|skills"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def run(self, battles: list[R.Battle], account: Account, deadline: float | None = None, chunk: int = 96,
            boss_hp: bool = False, use_cache: bool = True, store: bool = True,
            watch: Callable[[float], None] | None = None, skills: bool = False) -> list[R.Outcome | None]:
        """按顺序模拟一组战斗，返回同样顺序的结果。缓存里有的不算第二遍（use_cache=False 时都重算，体检用）。
        store=False：算出来的不写进缓存（训练用：几百万场，存了也用不上，只会把缓存文件撑大）。
        deadline（time.time() 的值）：到点就不再发新的一批，没算到的位置是 None。
        boss_hp：首领战要算主敌人剩多少血（请求里多要每一下命中的记录）。
        watch：热身用。给了就不按固定时限等回答，而是每秒调用一次 watch(这一批已经等了几秒)，由它决定要不要放弃（抛异常）。
        skills：热身用。请求里多要每次放技能的记录（Outcome.skills），看召唤、变身放没放出来。"""
        if not self.ready:
            raise SimDown(gist(self.status.reason) or "模拟程序没在运行", "no_sim")
        gd = self.gamedata
        keys = [self.key(b, account, boss_hp, skills) for b in battles]
        out: list[R.Outcome | None] = [None] * len(battles)
        missing = []
        for i, k in enumerate(keys):
            got = self._memo.get(k) if use_cache else None
            if got is not None:
                out[i] = R.Outcome.from_dict(got)
            else:
                missing.append(i)
        if missing and use_cache:
            found = self.cache.get_many([keys[i] for i in missing])
            self._cache_news()
            for i in missing:
                if keys[i] in found:
                    self._remember(keys[i], found[keys[i]])
                    out[i] = R.Outcome.from_dict(found[keys[i]])
        for i, o in enumerate(out):
            if o is None and keys[i] in self._stuck_keys:
                out[i] = R.Outcome(False, STUCK_AGAIN)
        todo = [i for i, o in enumerate(out) if o is None]
        self.hits += len(battles) - len(todo)
        self._tl.sent = 0                              # 这一次（这个线程）真发给模拟程序算了几场：判断模块按它量每秒算几场
        for start in range(0, len(todo), chunk):
            if deadline is not None and time.time() >= deadline:
                break
            part = todo[start:start + chunk]
            reqs = [R.build(battles[i], account, gd, hits=boss_hp, skills=skills) for i in part]
            t0 = time.time()
            limit = max(MIN_LIMIT, 3.0 * len(part))
            mine = watch or self._slow_watch(limit, len(part))
            answers = self._post(reqs, timeout=limit, watch=mine)
            stuck = 0
            if watch is None:
                with self._lock:
                    self._dl["fail_at"] = 0.0               # 这一批算完回来了：模拟程序好好的，以前没下成的不再算着
                stuck = self._said_stuck(getattr(mine, "net", None), len(part), time.time() - t0)
            self.busy_seconds += time.time() - t0
            self._tl.sent += len(part)
            fresh = {}
            for i, a in zip(part, answers):
                q = gd.quests[battles[i].quest]
                ids = (q.main.id, q.main.unit) if boss_hp else ()
                o = R.read(a, ids, skills=skills)
                out[i] = o
                if o.ok and store:
                    d = o.to_dict()
                    fresh[keys[i]] = d
                    self._remember(keys[i], d)
            if stuck:                                       # 卡住的是哪几场：这一批里没算成的（多于卡住的场数时，认它放弃时的那句话）
                bad = [i for i in part if out[i] is not None and not out[i].ok]
                hung = bad if len(bad) <= stuck else [i for i in bad if "System.Exception" in out[i].message]
                with self._lock:
                    self._stuck_keys.update(keys[i] for i in hung)
            if fresh:
                self.cache.put_many(fresh)                  # 存不进去（盘满了之类）不再报错：缓存记下原因，这里说一句，接着跑
                self._cache_news()
        return out

    def _cache_news(self) -> None:
        """缓存出了错（盘满了、文件坏了）：往运行记录里说一句，同一种只说一次
        （按哪一种认，不按那句话认：话里有「还剩多少 MB」，盘满时一直在小幅变，按话认会每存一批刷一句）。"""
        err, kind = self.cache.error, self.cache.error_kind
        if err and kind not in self._cache_said:
            self._cache_said.add(kind)
            self._say("! " + err)
            ev = getattr(self.log, "event", None)
            if callable(ev):
                ev("cache_error", error=err)

    def _slow_watch(self, limit: float, n: int) -> Callable[[float], None]:
        """一局里面的模拟请求边等边看。回答得快（一秒以内）就什么也不做；等久了才看模拟程序自己的日志：
        - 在现下战斗资源（第一次用到的角色、敌人，热身没用到的）：照常等，等过 SLOW_SAY 秒起每隔 SLOW_SAY 秒往运行记录写一句下到哪了；
        - 从第一次没下成起 DL_STALL 秒一个也没下好、或者连着好几个文件都放弃了：抛 SimNet，说清楚连不上（以前就这么干等）；
        - 没在下载、等过了原来的时限（limit）：照原来算没回答（抛 TimeoutError，_post 隔一会儿重发同一批）。"""
        net = NetWatch(self.server_log())                   # 从发这一批的时候看起（只是记一下日志现在多长）
        st: dict[str, Any] = {"files": 0, "fails": 0}
        dl = self._dl                                       # 同一个模拟程序上的几批共用：从什么时候起一直下不成、上一句什么时候说的

        def watch(waited: float) -> None:
            now = time.time()
            net.poll()
            fails = net.tries_failed + net.gave_up
            with self._lock:
                if net.files > st["files"]:                 # 又下好了：不算卡住
                    st["files"], dl["fail_at"] = net.files, 0.0
                if fails > st["fails"]:
                    st["fails"] = fails
                    if not dl["fail_at"]:
                        dl["fail_at"] = now
                fail_at = dl["fail_at"]
            why = net.stuck()
            if why:
                raise SimNet(why)
            if fail_at and now - fail_at >= DL_STALL:
                raise SimNet(explain_stall(net.refused, net.cause or net.why, now - fail_at))
            loading = bool(net.files or fails) and net.quiet() < DL_MOVING
            if waited >= limit and not loading:
                raise TimeoutError(f"等了 {waited:.0f} 秒没回答")
            if loading and waited >= SLOW_SAY:
                with self._lock:
                    say = now - dl["said"] >= SLOW_SAY
                    if say:
                        dl["said"] = now
                if say:
                    self._say(f"（模拟程序在现下第一次用到的战斗资源，这一批 {n} 场等了 {waited:.0f} 秒：{net.brief()}）")
        watch.net = net                                     # type: ignore[attr-defined]  —— 这一批算完后 run() 看它有没有卡住的场
        return watch

    def patience(self, limit: float, stop: Callable[[], bool] | None = None) -> Callable[[float], None]:
        """给 run(watch=…) 用：在现下资源就一直等；没在下、过了 limit 秒还没回答，或者 stop() 返回 True，就不等了（抛 SimDown，不再重发）。"""
        look = self._slow_watch(limit, 1)

        def watch(waited: float) -> None:
            if stop is not None and stop():
                raise SimDown("没等它算完就停了", "sim_silent")
            try:
                look(waited)
            except TimeoutError as e:
                raise SimDown(f"等了 {waited:.0f} 秒没回答", "sim_silent") from e
        return watch

    def _said_stuck(self, net: NetWatch | None, n: int, seconds: float) -> int:
        """一批算完回来，模拟程序的日志里有「battle stuck detected」：说一句为什么这一批这么久
        （它给每一场最多 60 秒，过了就当这一场卡住、放弃，接着算别的；2026-12-07 你那一晚第 31 趟有一次判断等了 61.3 秒，就是这个，
        界面上当时什么都没说）。那几场没有结果，判断模块照没算过的处理；同一场以后再要也不发了（见 run）。返回卡住了几场。"""
        if net is None:
            return 0
        net.poll()
        if net.stuck_battles:
            self.stuck_battles += net.stuck_battles
            self._say(f"（这一批 {n} 场里有 {net.stuck_battles} 场模拟程序卡住了：它给每一场最多 60 秒，过了自己放弃那一场，"
                      f"所以这一批等了 {seconds:.0f} 秒；那几场不算结果，以后同样的一场也不再算）")
        return net.stuck_battles

    def sent_last(self) -> int:
        """这个线程上一次 run() 真发给模拟程序算了几场（缓存里查到的不算）。"""
        return int(getattr(self._tl, "sent", 0) or 0)

    # ---------------------------------------------------------------- 热身
    def warm_key(self, account: Account) -> str:
        key = f"{self.status.program}|{self.data_key()}|{self._account_fp(account)}"
        skip = sorted(SK.load(self.skip_root))
        if skip:                                    # 「模拟不了的人」清单变了（有人又模拟得了了）：要重新热身
            key += "|skip" + hashlib.sha256(json.dumps(skip).encode("utf-8")).hexdigest()[:8]
        return key

    def warm_battles(self, account: Account, difficulty: int) -> list[R.Battle]:
        """热身第一轮要打的战斗（没放出来的召唤、变身后面还会换一关再试，不在这里面）。"""
        return [it.battle for it in self.warm_plan(account, difficulty)]

    def warm_plan(self, account: Account, difficulty: int) -> list[WarmItem]:
        """热身要打的战斗，顺序就是打的顺序。目标：第一次热身做完以后，跑的时候模拟程序不用再现下任何资源，不用再开代理
        （2026-12-07 用户：「尽量让玩家在第一次热身完成之后，后续都不用挂代理运行」）。
        PCRCalculator 开打时读上场的角色和敌人；战斗打到一半才读的是召唤物和变身后的样子（技能放出来那一刻才读）。所以：
        1. 账号里的角色和黎明界能借来的角色每五个一队打一场（按上场时的练度：自己的，或者练度不够换成的 NPC 版）；
        2. 自己有、练度也够、但星级档次和 NPC 版不一样的（★6 对 NPC 的 ★3～5 之类），再按借来的 NPC 版打一场：
           战斗里的样子按星级分三档，★6 的 UB 也不一样，编队名单上「借来的」那一张用的就是 NPC 版；
        3. 黎明界的全部关卡各打一场（各个难度的首领都打：换了难度也不用再下），会召唤的敌人那几关要看到它放出召唤；
        4. 会召唤、会变身的角色各打一场（两种练度都会上场的，两种各一场），要看到召唤、变身放出来；
        5. 带着全部有战斗技能的遗物打一场：模拟程序会多加一个看不见的「迷宫效果用敌人」（模型 299900）来放遗物的技能，
           不带遗物就一直读不到它（2026-12-06 排查包 193603：代理断了以后卡在现下它的资源上）。
        召唤、变身放没放出来看模拟程序给的技能记录（请求里 CalcStats 带 16），没看到的换一关再打，最多试 WARM_TRIES 次。"""
        return self._warm_ctx(account, difficulty).plan

    def _warm_ctx(self, account: Account, difficulty: int) -> "_WarmCtx":
        gd = self.gamedata
        skip = set(SK.load(self.skip_root))           # 模拟不了的人不打：一个新角色的资源下不下来，不能把热身（整个工具）卡住
        units = sorted(set(account.units) | {u for u in gd.npc if u in gd.units})
        units = [u for u in units if (u in account.units or u in gd.npc) and u not in skip]
        mine = [q.id for kind in ("normal", "extreme", "boss") for area in range(1, 6) for q in gd.quests_for(kind, area, difficulty)]
        quests = sorted(gd.quests)
        if not units or not quests:
            return _WarmCtx(difficulty, [], (), [], [], (), "没有能上场的角色或关卡")
        end = mine[-1] if mine else quests[-1]
        teams = [tuple(units[i:i + 5]) for i in range(0, len(units), 5)]
        first = teams[0]
        plan = [WarmItem(R.Battle(end, difficulty, t, t, (), 0, WARM_SEED)) for t in teams]
        alt = [u for u in units if _npc_too(account, gd, u)]
        plan += [WarmItem(R.Battle(end, difficulty, t, t, (), 0, WARM_SEED, borrowed=t))
                 for t in (tuple(alt[i:i + 5]) for i in range(0, len(alt), 5))]
        for q in quests:
            plan.append(WarmItem(R.Battle(q, difficulty, first, first, (), 0, WARM_SEED), _enemy_check(gd, q)))
        strong = sorted(units, key=lambda u: _strength(account, gd, u), reverse=True)
        setups = _trigger_quests(gd, difficulty)
        for u in sorted(gd.lazy):
            if u not in units or not setups:
                continue
            for npc in _variants(account, gd, u):
                plan.append(WarmItem(_trigger_battle(u, npc, setups[0], strong, difficulty), _unit_check(gd, u, npc)))
        relics = tuple(gd.skill_relics) or tuple(sorted(gd.relics))
        if relics:
            q = mine[0] if mine else quests[0]
            plan.append(WarmItem(R.Battle(q, difficulty, first, first, relics, 0, WARM_SEED)))
        trig = [it.check for it in plan if it.check is not None and it.check.unit]
        summon = {c.unit for c in trig if any(t == SUMMON for t, _s in gd.lazy.get(c.unit, ()))}
        mode = {c.unit for c in trig if any(t == MODE_CHANGE for t, _s in gd.lazy.get(c.unit, ()))}
        enemy = sum(1 for it in plan if it.check is not None and it.check.quest)
        alt_teams = (len(alt) + 4) // 5
        parts = [f"账号里的角色和能借来的角色每五个一队 {len(teams)} 场"]
        if alt_teams:
            parts.append(f"自己的和借来的 NPC 版星级不同的 {len(alt)} 个角色按 NPC 版再打 {alt_teams} 场")
        parts.append(f"全部关卡（各个难度）{len(quests)} 场")
        if trig:
            parts.append(f"会召唤的角色 {len(summon)} 个、会变身的 {len(mode)} 个各打到放出来（按上场的练度共 {len(trig)} 场）")
        if enemy:
            parts.append(f"会召唤的敌人 {enemy} 关要看到它放出来")
        if relics:
            parts.append(f"带 {len(relics)} 件有战斗技能的遗物打 1 场")
        return _WarmCtx(difficulty, plan, first, strong, setups, relics, "、".join(parts))

    def warm_outline(self, account: Account, difficulty: int) -> str:
        """一句话：热身打哪几样、各几场（运行记录里热身开头那一句）。"""
        return self._warm_ctx(account, difficulty).outline

    def _warm_again(self, ctx: "_WarmCtx", it: WarmItem) -> WarmItem | None:
        """没看到放出来的那一项换一种打法再试（试满 WARM_TRIES 次返回 None）。
        角色：换下一关（ctx.setups 的顺序），队友不变；敌人：第 2 次用最强的五个人（撑得久），第 3 次换一个随机种子。"""
        k = it.tries + 1
        if k >= WARM_TRIES or it.check is None:
            return None
        c, b = it.check, it.battle
        if c.unit:
            if k >= len(ctx.setups):
                return None
            return WarmItem(_trigger_battle(c.unit, c.npc, ctx.setups[k], ctx.strong, ctx.difficulty), c, k)
        team = tuple(ctx.strong[:5]) if k == 1 else ctx.first
        return WarmItem(R.Battle(b.quest, b.difficulty, team, team, (), 0, WARM_SEED + k), c, k)

    def server_log(self) -> Path:
        """模拟程序自己的输出写在哪（接上别人开的那一个时，是同一个运行目录里的 logs/sim_server.log）。"""
        f = getattr(self.server, "log_file", None) if self.server is not None else None
        return Path(f) if f else (self._server_log or paths.logs_dir() / "sim_server.log")

    def warm_up(self, account: Account, difficulty: int, progress: Callable[[int, int], None] | None = None,
                stop: Callable[[], bool] | None = None) -> bool:
        """热身（打哪些见 warm_plan）。已经用同样的账号数据和游戏数据热身过（这一个模拟程序）就跳过。返回 True = 热好了；中途停止返回 False。
        模拟程序退出了、连着好几个资源文件都下不成、很久没有一点动静：抛 SimDown，原因写在里面。

        第一次在这台电脑上用，资源要从日服的服务器现下，网络慢的时候一批要好几分钟（2026-12-04 的排查包：平均 2.3 秒一个文件，
        三百个角色要下一千多个）。所以不按固定时限等：只要模拟程序还在、日志还在动，就一直等，同时每秒调用一次 progress(打完几场, 一共几场)，
        下载的进度在 self.net（NetWatch：下了几个、多大、失败几次），界面和运行记录拿去报。没看到放出来的召唤、变身会换一关再打，
        「一共几场」会跟着变多。下载失败、没打成的那几场，最后再打一遍（第二次一般就下下来了）；还不成的记在 self.warm_failed，
        不挡着开打：真用到那个角色时模拟程序会再下。召唤、变身放没放出来记在 self.warm_report。"""
        if not self.ready:
            return False
        key = self.warm_key(account)
        st = self._read_state() or {}
        if st.get("warm") == key and int(st.get("port") or 0) == self.status.port:
            self.status.warm = key
            return True
        ctx = self._warm_ctx(account, difficulty)
        net = NetWatch(self.server_log())
        report = WarmReport(units=len({(it.check.unit, it.check.npc) for it in ctx.plan if it.check and it.check.unit}),
                            enemies=len({it.check.quest for it in ctx.plan if it.check and it.check.quest}),
                            relics=len(ctx.relics))
        self.net, self.warm_failed, self.warm_report = net, 0, report
        count = {"done": 0, "total": len(ctx.plan)}
        checked = [time.time()]

        def watch(waited: float) -> None:
            if stop is not None and stop():
                raise _Stopped()
            net.poll()
            why = net.stuck()
            if why:
                raise SimDown(why)
            if time.time() - checked[0] >= 10:          # 模拟程序还在不在：十秒看一次
                checked[0] = time.time()
                if (self.status.owner and self.server is not None and not self.server.alive()) or \
                        not port_in_use("127.0.0.1", self.status.port):
                    self.status = SimStatus(OFF, "模拟程序中途退出了")
                    raise SimDown("模拟程序中途退出了（热身的时候）", "sim_gone")
            if net.quiet() >= QUIET_LIMIT:
                raise SimDown(f"模拟程序 {net.quiet() / 60:.0f} 分钟没有一点动静：日志没有新内容，这一批热身（{waited:.0f} 秒）也没算完", "sim_silent")
            if progress:
                progress(count["done"], count["total"])

        ran: list[WarmItem] = []

        def go(items: list[WarmItem]) -> list[WarmItem]:
            """按 WARM_CHUNK 一批打完，结果记在每一项上；返回没打成的（资源没下下来之类）。"""
            ran.extend(items)
            bad = []
            for i in range(0, len(items), WARM_CHUNK):
                if stop is not None and stop():
                    raise _Stopped()
                part = items[i:i + WARM_CHUNK]
                for group, skills in (([it for it in part if it.check is None], False), ([it for it in part if it.check is not None], True)):
                    if not group:
                        continue
                    got = self.run([it.battle for it in group], account, use_cache=False, store=not skills, watch=watch, skills=skills)
                    for it, o in zip(group, got):
                        it.outcome = o
                        if o is None or not o.ok:
                            bad.append(it)
                count["done"] += len(part)
                if progress:
                    progress(count["done"], count["total"])
            return bad

        latest: dict[WarmCheck, WarmItem] = {it.check: it for it in ctx.plan if it.check is not None}
        try:
            failed = go(ctx.plan)
            if failed and net.gave_up:                    # 资源没下下来、没打成的：最后再打一遍（第二次一般就下下来了）
                redo = [WarmItem(it.battle, it.check, it.tries) for it in failed]
                count["total"] += len(redo)
                failed = go(redo)
                for it in redo:
                    if it.check is not None:
                        latest[it.check] = it
            for _ in range(1, WARM_TRIES):              # 没看到放出来的（或者这一场没打成、卡住了）：换一关再打
                again = [x for x in (self._warm_again(ctx, it) for it in latest.values()
                                     if it.outcome is None or not it.outcome.ok or _skills_seen(it.outcome, it.check) is False)
                         if x is not None]
                if not again:
                    break
                count["total"] += len(again)
                go(again)
                for it in again:
                    latest[it.check] = it
        except _Stopped:
            return False
        net.poll()
        for c, it in latest.items():
            seen = _skills_seen(it.outcome, c) if it.outcome is not None and it.outcome.ok else False
            (report.seen if seen else report.unknown if seen is None else report.missed).append(c.name)
        report.relic_ok = any(it.check is None and it.battle.relics and it.outcome is not None and it.outcome.ok for it in ran)
        report.stuck, report.battles = net.stuck_battles, count["total"]
        self.warm_failed = len(failed) if net.gave_up else 0
        self.status.warm = key
        st = self._read_state() or {}
        if int(st.get("port") or 0) == self.status.port:
            st["warm"] = key
            try:
                self.state_file.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return True

    def _remember(self, key: str, d: dict[str, Any]) -> None:
        if len(self._memo) >= MEMO_MAX:
            self._memo.clear()
        self._memo[key] = d

    def _post(self, body: list[dict[str, Any]], timeout: float,
              watch: Callable[[float], None] | None = None) -> list[dict[str, Any]]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        answers: Any = None
        err: Exception | None = None
        for i, wait in enumerate((0.0,) + RETRY_WAITS):
            if wait:                                   # 模拟程序一时没接（WinError 10060 之类）：隔一会儿再发同一批（模拟没有副作用，重发不碍事）
                if (self.status.owner and self.server is not None and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                    break                              # 程序已经不在了：不用再等，交给上面重新开
                time.sleep(wait)
            req = urllib.request.Request(f"http://127.0.0.1:{self.status.port}/simulate", data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                answers = _send(req, timeout) if watch is None else _send_watched(req, watch)
                err = None
                if i:
                    self.retried += 1
                    self._say(f"（模拟程序刚才一时没回答，隔了 {sum(RETRY_WAITS[:i]):.0f} 秒重发，通了）")
                break
            except ValueError as e:                    # 回答不是 JSON：重发也一样
                err = e
                break
            except (urllib.error.URLError, OSError) as e:
                err = e
        if err is not None:
            e = err
            if self.server is None or (self.status.owner and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                self.status = SimStatus(OFF, f"模拟程序中途退出了：{e}")
            raise SimDown(f"模拟程序没回答（{e}）", "sim_gone" if self.status.state == OFF else "sim_silent") from e
        if not isinstance(answers, list) or len(answers) != len(body):
            raise SimDown("模拟程序回答的条数和请求对不上", "bug")
        with self._lock:
            self.sent += len(body)
        return answers

    def _say(self, text: str) -> None:
        if self.log is not None:
            self.log.say(f"  {text}")


def _send(req: urllib.request.Request, timeout: float) -> Any:
    """发一批、等回答（连本机，不走代理）。"""
    with open_local(req, timeout=timeout) as r:
        return json.loads(r.read())


def _send_watched(req: urllib.request.Request, watch: Callable[[float], None]) -> Any:
    """发一批，边等边看：请求放在后台线程里等，这边每秒调用一次 watch(已经等了几秒)，它抛异常就不等了
    （那一批模拟程序还在算，算完的回答没人要，不碍事）。"""
    box: dict[str, Any] = {}
    done = threading.Event()

    def go() -> None:
        try:
            box["answers"] = _send(req, WATCHED_TIMEOUT)
        except BaseException as e:  # noqa: BLE001 —— 原样交给等的那一边
            box["error"] = e
        finally:
            done.set()
    threading.Thread(target=go, name="sim-post", daemon=True).start()
    t0 = time.time()
    while not done.wait(WATCH_EVERY):
        watch(time.time() - t0)
    if "error" in box:
        raise box["error"]
    return box["answers"]


class _Stopped(Exception):
    """热身时点了停止。"""


class SimDown(Told):
    """模拟程序不能用（没启动、退出了、没回答）。"""


class SimNet(SimDown):
    """模拟程序本身没事，是它要现下的战斗资源下不下来（连不上日服的服务器、代理没开）：原因写在里面，照着说给人听。"""


def gamedata_for_tools(cfg: dict[str, Any], log: Any = None) -> GameData | None:
    """只要游戏资料、不用模拟的子程序（扫描角色）：接上开着的模拟程序；没开着就用最新的快照；
    连快照都没有（第一次用）才自己开一次模拟程序把资料读出来，读完关掉。"""
    sim = Simulator(cfg, log)
    try:
        if sim.start(attach_only=True):
            return sim.gamedata
        if sim.gamedata is not None:
            return sim.gamedata
        sim.start()
        return sim.gamedata
    finally:
        sim.close()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259     # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return False


def _kill_leftover(state_file: Path, windows: bool | None = None, run: Callable[..., Any] = subprocess.run) -> None:
    """上一次没关干净留下的模拟程序（只认 PCRCalculatorServer）：关掉，免得占着内存和端口。
    tasklist 的提示（比如「没有运行的任务匹配……」）是按系统语言写的：只按字节找程序名，不当文字解码
    （2026-12-03 按文字解码失败、读回来是空的，启动在这里出错，记录一直删不掉，每次打开都停在「模拟正在准备」）。
    查进程出了任何问题都只是不关它；留下的记录总是删掉。"""
    try:
        d = json.loads(state_file.read_text(encoding="utf-8"))
        pid = int(d.get("pid") or 0) if isinstance(d, dict) else 0
    except (OSError, ValueError, TypeError):
        pid = 0
    try:
        if pid > 0 and (os.name == "nt" if windows is None else windows):
            out = run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                      timeout=10, creationflags=0x08000000).stdout
            if isinstance(out, bytes) and b"PCRCalculatorServer" in out:
                run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10, creationflags=0x08000000)
    except Exception:  # noqa: BLE001 —— 关不掉旧的也照样开新的（端口被占会换一个）
        pass
    finally:
        try:
            state_file.unlink(missing_ok=True)
        except OSError:
            pass
