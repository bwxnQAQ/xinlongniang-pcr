"""扫描角色和练度：到「角色强化」页一个一个往后翻，读出账号里有哪些角色和各自的练度，最后读账号的公主骑士强化，
写成账号数据（PCRCalculator 的字段，写进选中的练度：data/account*.json，见 profiles.py；怎么转见 convert.py）。

走法（和 V1.14 的「读角色」一样）：角色一览 → 点第一张卡 → 「角色强化」页 → 读完点右边的 ▶ 换下一个角色，一直点到又回到第一个为止。
每个角色：横条上的本名、左下角的头像、等级、品级、好感度；带页签的扫描（full）再翻右边的页签——
才能开花（带版本的全名、星级）、专用装备（专武 1 等级）；完整扫描（--full）再加技能强化（UB、技能 1、技能 2、EX 的等级）、装备（六个格子的强化星数）。
快速扫描（fast，2026-12-06 用户定：扫描都换成这个）：技能等级按角色等级写；装备每个品级只看第一个角色的，同品级的都按它写。
这样每个角色只点一次页签，三百个角色约省二十多分钟（照 12-05 一位玩家的扫描记录量的）。专用装备页、★6 角色的才能开花页上没有名字横条，
停在这两页上换过来的角色照左下角的头像认，才能开花页上的全名再核对。
转完一圈以后（account）进底下的「强化」，读公主骑士强化四页，再回「角色」。怎么读每一页见 scanread.py，怎么翻见 scanpages.py。

**只点这几样**：列表里的第一张卡、右边的 ▶、页签、技能名单上拖一下、强化详情和它里面的属性页签、关闭、底下的「强化」「角色」。
品级提升、自动强化、一键装备、一键强化、★变更这类按钮一律不碰；页签和对话框都是先读到字才点那几个字，不按死坐标点。

认人：才能开花页上写着带版本的全名，读到了按全名认；读不到再认左下角的头像，头像不认识再用横条上的本名
（本名只有一个版本、或者职能和属性能分出是哪个版本才算）。名单和编号出自游戏资料（国服数据库里玩家能拥有的角色）。

专武 2 的等级读它图标底下的星数（有两把专武的角色，专用装备页左上并排两个图标）。
角色读完以后：公主骑士强化（scanpages.Pages.knight）、仓库里的 ★5 特别装备（Pages.ex5）、黎明界的阿尔法强化（Pages.alpha）。

继续扫描（2026-12-06 用户要的）：走的时候记下「这一圈从谁开始、按顺序走过谁、现在停在谁」（walked），每认出 / 读完一个角色交给
on_progress 存起来（account/progress.py）。下一次给回 resume：游戏上还是停下的那个角色，就从他接着往后翻，翻到上一次的第一个
就算转完一圈（中间那一段上一次读过了，按上一次读到的算）；不是那个角色，就从现在这个角色开始转一整圈，读过的认一下就翻过去。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from longniang_pcr.ops import ocr
from longniang_pcr.account import alpha as AL
from longniang_pcr.account import scanread as R
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.names import NameBook, norm_text
from longniang_pcr.ops.runner import Halt
from longniang_pcr.account.scanpages import SKILL_KEYS, Pages, blank_unused
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision.pages import NORM_H, NORM_W, PageBook, to_norm

TITLE_BOX = (76, 14, 180, 48)            # 左上角的页面标题（「角色一览」/「角色强化」）
BANNER_Y = (100, 128)                    # 名字横条里面的上下范围
BANNER_MID = 331                         # 横条左右居中在这
ICON = (98, 568, 0.76)                   # 左下角方头像：中心 x、y，相对黎明界名单卡片的缩放
RIBBON_BOX = (36, 505, 80, 70)           # 头像左上角可能盖着「同步强化可能」的带子：看这一块的左上三角有多少是橙的
NEXT_BOX = (1238, 344, 26, 32)           # 右边的 ▶
FIRST_CARD = (110, 160, 230, 70)         # 列表里第一张卡的中间一块
LOVE_BOX = (300, 518, 92, 28)            # 左下角那一栏：好感度后面的数
LEVEL_BOX = (300, 556, 92, 28)           # 等级后面的数
RANK_BOX = (424, 519, 46, 24)            # 红色小条「品级 39」里的数（2026-12-30 新客户端：小条短了，数字在 x 434～461）
RANK_BOX_OLD = (538, 519, 44, 24)        # 以前的客户端：数字在 x 545 左右（新的那格读不出数才看这里）
LIMITS = {"level": (1, 400), "rank": (1, 60), "love": (0, 12)}
MAX_CHARS = 600
UNREAD_RUN = 6                           # 连续这么多个角色都认不出来：不是个别的问题，停下
SAME_FACE = 0.9
DETAIL_KEYS = ("level", "rank", "love", "power", "rarity", "ue1", "ue2", "skills", "equip")     # 续扫时从上一次沿用的几项
SAMPLES = {"first": 8, "grey": 4}        # 每种样本截图最多留几张（没写的两张）


# ---------------------------------------------------------------- 名单（出自游戏资料）
@dataclass
class Unit:
    uid: int
    name: str
    cn: bool = True                          # 国服数据里有没有这个角色（名单出自国服数据库，都是 True）
    ue1: bool = False
    ue2: bool = False
    six: bool = False

    @property
    def base(self) -> str:
        return norm_text(re.sub(r"（.*?）$", "", self.name))


def load_units(gd: Any) -> dict[int, Unit]:
    """全部玩家能拥有的角色（游戏资料里 playable 的）。"""
    return {u.id: Unit(u.id, u.name, True, u.ue1, u.ue2, u.six) for u in gd.units.values() if u.playable}


# ---------------------------------------------------------------- 认人
def has_ribbon(norm: np.ndarray) -> bool:
    """左下角的头像上盖没盖「同步强化可能」的橙色带子（2027-01-01 那位玩家有 109 个角色盖着；盖着的 ≥0.51，没盖的 ≤0.007）。"""
    import cv2

    x, y, w, h = RIBBON_BOX
    p = cv2.cvtColor(np.ascontiguousarray(norm[y:y + h, x:x + w]), cv2.COLOR_BGR2HSV)
    rows, cols = np.mgrid[0:h, 0:w]
    tri = rows / h + cols / w < 0.9
    return float(((p[..., 0] < 14) & (p[..., 1] > 150) & (p[..., 2] > 200) & tri).sum()) / float(tri.sum()) > 0.25


def identify(units: dict[int, Unit], faces: FaceBook, base: str, fp: np.ndarray | None, role: str | None, attr: str | None,
             ribbon: bool = False) -> tuple[int | None, str]:
    """这一页是哪个角色：(编号或 None, 怎么认的)。base：横条上读到的本名（可能是空的）；ribbon：头像左上角盖着带子（见 has_ribbon）。"""
    uid, _score = (faces.identify(fp, role, attr, **({"ribbon": True} if ribbon else {}))) if fp is not None else (None, 0.0)
    if uid is not None and uid in units and (not base or units[uid].base == base):
        return uid, "头像"
    same = [u for u in units.values() if base and u.base == base]
    if len(same) == 1:
        return same[0].uid, "名字"
    known = [u for u in same if u.uid in faces.faces and faces.faces[u.uid].get("role") == role and faces.faces[u.uid].get("attr") == attr]
    if len(known) == 1 and role and attr:
        return known[0].uid, "名字加职能属性"
    return None, f"本名「{base}」有 {len(same)} 个版本，头像又不认识" if same else ("名字没读出来，头像也不认识" if not base else f"名单里没有「{base}」")


def read_number(img: np.ndarray, box: tuple[int, int, int, int], what: str) -> int | None:
    """读一小块里的数。读不出来、或者数不在这一项可能的范围里，返回 None。"""
    if not ocr.available():
        return None
    for zoom in (2.0, 3.0):
        digits = re.sub(r"\D", "", ocr.read_region(img, box, zoom=zoom) or "")
        if digits:
            lo, hi = LIMITS[what]
            n = int(digits)
            if lo <= n <= hi:
                return n
    return None


def banner_extent(norm: np.ndarray) -> tuple[int, int] | None:
    """名字的蓝色横条从哪到哪（x0, x1）。横条不在（被对话框盖住、变暗、不是这一页）返回 None。横条的宽度跟着名字长短变。"""
    band = norm[BANNER_Y[0]:BANNER_Y[1]].astype(np.int16)
    b, r = band[..., 0], band[..., 2]
    on = ((r < 125) & (b > 140) & (b - r > 70)).mean(axis=0) >= 0.12
    if not on[BANNER_MID - 30:BANNER_MID + 30].any():
        return None
    xs = np.where(on)[0]
    x0 = x1 = int(xs[np.abs(xs - BANNER_MID).argmin()])
    while True:                                   # 从中间往两边长，字盖住的窄缝（8 像素以内）跨过去
        left = xs[(xs < x0) & (xs >= x0 - 9)]
        right = xs[(xs > x1) & (xs <= x1 + 9)]
        if not len(left) and not len(right):
            break
        x0 = int(left.min()) if len(left) else x0
        x1 = int(right.max()) if len(right) else x1
    if x1 - x0 < 120 or not (x0 <= BANNER_MID <= x1) or abs((x0 + x1) / 2 - BANNER_MID) > 25:
        return None
    return x0, x1


# ---------------------------------------------------------------- 一页一页翻
@dataclass
class Seen:
    """扫到的一个角色。"""
    uid: int | None
    text: str = ""                           # 横条上读到的字
    how: str = ""
    level: int | None = None
    rank: int | None = None
    love: int | None = None
    power: int | None = None
    rarity: int | None = None                # 星级（才能开花页）
    ue1: int | None = None                   # 专武 1 的等级；0 = 页面上写着没有 / 没装
    ue2: int | None = None                   # 专武 2 的等级（0–5）；-1 = 有那个格子但没有；None = 没读 / 这个角色没有专武 2
    skills: dict[str, int] = field(default_factory=dict)       # UB / 技能1 / 技能2 / EX
    equip: list[int | None] | None = None    # 六个装备格的强化星数，None = 没穿 / 未开放
    missed: list[str] = field(default_factory=list)            # 没换过去、没读成的页签
    sure: bool = False                       # 单个角色练度：品级和六格装备连着两次读到一样（要写给所有角色的，必须是这样才写）


@dataclass
class ScanResult:
    done: bool = False                       # 转完一圈回到第一个了（没转完的不拿来写账号数据）
    seen: list[Seen] = field(default_factory=list)
    taps: int = 0
    seconds: float = 0.0
    equip_ref: dict[int, tuple[str, list[int | None]]] = field(default_factory=dict)   # 快速扫描：品级 → (看了谁的装备, 六个格子)
    knight: dict[str, Any] | None = None     # 公主骑士强化四页读到的（scanpages.Pages.knight）；没读是 None
    alpha: Any = None                        # 阿尔法强化（alpha.AlphaRead）；没读是 None
    ex5: dict[str, Any] | None = None        # 仓库里的 ★5 特别装备（scanpages.Pages.ex5 的结果）；没读是 None

    @property
    def unknown(self) -> list[Seen]:
        return [s for s in self.seen if s.uid is None]


AGAIN_LOOKS = 5                                  # 单个角色练度：品级和装备最多再看这么多眼，连着两次一样就算数
WHERE_ONE = "请在游戏里点「角色」，点进要扫描的那个角色，停在右边有「装备」「才能开花」这些页签的页面，再点一次「单个角色练度」"
EQUIP_TRIES = 3                                  # 快速扫描：同一个品级连着这么多个角色的装备页签都没打开，这个品级就不再去开了


class Scan:
    fast = False                                 # 快速扫描（见 __init__）；自测里用 __new__ 做出来的没有调 __init__，照不快的算
    ref_now = False                              # 快速扫描：这个角色的装备成了这个品级的标准（记录里写一句）
    started = arc = False                        # 「继续扫描」用的几样（见 __init__）；__new__ 做出来的照「从头扫、不记进度」算
    single = False                               # 只读游戏上停着的这一个角色（见 one）：不点列表、不点 ▶
    resume: dict[str, Any] | None = None
    on_progress: Any = None
    walked: dict[str, Any] | None = None

    def __init__(self, dev: Any, book: PageBook, human: Any, log: Any, stop: Any, faces: FaceBook, units: dict[int, Unit],
                 max_chars: int = MAX_CHARS, full: bool = False, account: bool = False,
                 cache: dict[int, dict[str, Any]] | None = None, on_progress: Any = None, gd: Any = None, fast: bool = False,
                 resume: dict[str, Any] | None = None):
        """full：每个角色再翻页签（才能开花、专用装备、技能强化、装备四个）；fast（和 full 一起给）：只翻才能开花、专用装备，
        技能等级按角色等级写，装备每个品级只看第一个角色、同品级的都按它写；account：最后读公主骑士强化的四页。
        cache：上一次中途停下之前已经读过页签的角色 {编号: 读到的}，再碰到就不重翻页签（这一次读的也记进去）；
        resume：上一次走过的那一段 {first, order, at}（见 account/progress.py）——这一次要是从 at 那个角色接着走，走到 first 就算转完一圈；
        on_progress(Scan)：认出一个角色、读完一个角色都叫一次（「继续扫描」的进度就在这时候记下来）。"""
        self.cache, self.on_progress, self.resume = dict(cache or {}), on_progress, resume
        self.walked: dict[str, Any] = {"first": None, "order": [], "at": None}   # 这一圈：从谁开始的、按顺序走过谁、现在在谁
        self.started = False                     # 这一次认出过角色没有
        self.equip_fails: dict[int, int] = {}
        self.arc = False                         # 这一次是接着上一次那一段往后走的（从上一次停下的那个角色开始）
        self.dev, self.book, self.human, self.log, self.stop, self.faces, self.units = dev, book, human, log, stop, faces, units
        self.full, self.account = full, account
        self.fast = fast and full
        self.gd = gd                                     # 游戏资料：读 ★5 特别装备时认名字、对词条用（没给就不读特别装备）
        self.pages = Pages(self._shot, self._tap_any, self._swipe, stop.sleep, log)
        self.sampled: dict[str, int] = {}
        self.by_name = {norm_text(u.name): uid for uid, u in units.items()}
        bases = sorted({u.base for u in units.values()})
        self.bases = NameBook(dict(enumerate(bases)))
        self.max_chars = max_chars
        self.out = ScanResult()
        self.text = ""                           # 最近一次横条上读到的字
        self.shots, self.shot_ms = 0, 0.0         # 截了几张图、一共用了多少毫秒（扫描记录里每个角色记一笔）

    # ---- 小动作：这一趟只会点两个地方 ----
    def _shot(self) -> np.ndarray:
        self.stop.check()
        t0 = time.perf_counter()
        img = self.dev.screenshot()
        self.shot_ms += (time.perf_counter() - t0) * 1000.0
        self.shots += 1
        self.log.keep(img)
        return img

    def _tap(self, box: tuple[float, float, float, float], label: str) -> None:
        if box not in (FIRST_CARD, NEXT_BOX):
            raise Halt("扫描只许点列表里的第一张卡和右边的 ▶", "scan_bug")
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        rec = self.human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label, card=box == FIRST_CARD)
        self.out.taps += 1
        held = getattr(rec, "held_ms", None)
        self.log.event("tap", label=label, box=list(box), **({"held_ms": round(held, 1)} if isinstance(held, (int, float)) else {}))

    def _tap_any(self, box: tuple[float, float, float, float], label: str) -> None:
        """页签、对话框里的字：位置是 scanpages 读到字以后给的（它只许点那几样），这里只管点。"""
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        rec = self.human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label)
        self.out.taps += 1
        held = getattr(rec, "held_ms", None)
        self.log.event("tap", label=label, box=[round(v) for v in box], **({"held_ms": round(held, 1)} if isinstance(held, (int, float)) else {}))

    def _swipe(self, a: tuple[float, float], b: tuple[float, float], label: str, steady: bool = False) -> None:
        """steady：拖到头按住一会儿再抬手，画面不会被“甩”出去接着滑（要量挪了多少的那几种拖动用：特别装备列表、属性技能树）。"""
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        self.human.swipe((a[0] * sx, a[1] * sy), (b[0] * sx, b[1] * sy), duration=0.45, hold_end=0.35 if steady else None)
        self.out.taps += 1
        self.log.event("swipe", label=label, start=list(a), end=list(b))

    def _title(self, img: np.ndarray) -> str:
        for _how, text in ocr.label_reads(img, TITLE_BOX, ink=None):
            if "览" in text or "强化" in text:
                return text
        return ""

    def _halt(self, img: np.ndarray, what: str, tag: str, fix: str = "") -> None:
        self.log.shot(img, "scan_stop", png=True)
        raise Halt(what, tag, fix=fix)

    def _read(self, img: np.ndarray, norm: np.ndarray, extent: tuple[int, int]) -> tuple[str, dict | None]:
        """横条上的本名（读不出来是空串）和左下角的头像。"""
        box = (extent[0] + 6, BANNER_Y[0], extent[1] - extent[0] - 12, BANNER_Y[1] - BANNER_Y[0])
        got = self.bases.read(img, box, ink="white")
        base = self.bases.units.get(got["unit"], "") if got["unit"] is not None else ""
        self.text = base or got.get("guess", "")
        return base, CD.locate_card(self.book, norm, *ICON)

    # ---- 主流程 ----
    def run(self) -> ScanResult:
        """一个一个往后翻读角色（walk），转完一圈了再读公主骑士强化、★5 特别装备、阿尔法强化（account=True 的时候）。
        tools/scan.py 不用这个：它走完先写角色，再一项一项读、读成一项写一项（见那边），这里留给自测和只读不写的场合。"""
        out = self.walk()
        if out.done and self.account:
            t0 = time.time()
            out.knight = self.read_knight()
            out.ex5 = self.read_ex5()
            out.alpha = self.read_alpha()
            out.seconds = round(out.seconds + time.time() - t0, 1)
        return out

    def walk(self) -> ScanResult:
        """在「角色强化」页一个一个往后翻（只点列表里的第一张卡和右边的 ▶），转完一圈回到第一个就算读完（done）。"""
        t0 = time.time()
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好，读不了名字和等级" + ocr.why_text(), "no_ocr")
        out = self.out
        entered = tapped_first = False
        first = prev = None
        last: tuple[str, np.ndarray] | None = None
        bad = stuck = noname = unread_run = switched = 0
        while True:
            img = self._shot()
            norm = to_norm(img)
            if R.tutorial_like(norm):            # 底下一大块白框：游戏在讲解？读字核对，是的话等玩家点完（见 Pages.wait_tutorial）
                said = R.tutorial(norm, R.clean(ocr.read_items(norm)))
                if said:
                    self.pages.wait_tutorial(img, said)
                    last = None
                    continue
            extent = banner_extent(norm)
            plain, icon = False, None            # plain：快速扫描停在没有名字横条的页上（专用装备页、★6 角色的才能开花页），照头像认人
            if extent is None:                   # 不是「角色强化」页（或者被什么盖住了）：只有还没进去、而且在列表上，才点第一张卡
                title = self._title(img)
                if "览" in title and self.single:
                    self._halt(img, "现在是「角色」列表，没停在某个角色上，停下", "scan_list", fix=WHERE_ONE)
                if "览" in title and not entered and not tapped_first:
                    self.log.say("  现在是：角色一览。点第一张卡进去。")
                    self._tap(FIRST_CARD, "列表里的第一张角色卡")
                    self.stop.sleep(1.2)
                    tapped_first, bad = True, 0
                    continue
                if self.fast and (entered or "强化" in title) and "览" not in title:
                    icon = CD.locate_card(self.book, norm, *ICON)
                    plain = icon is not None and icon["fp"] is not None
            if extent is None and not plain:
                if (entered or "强化" in title) and self.full and not self.fast and switched < 2 and R.which_tab(R.clean(ocr.read_items(blank_unused(norm)))) in ("star", "ue"):
                    # 有两种页面上没有名字横条：能开六星的角色的才能开花页（那里是三个记忆碎片的格子）、专用装备页（那里是专武的图标）。
                    # 换到「装备」页签（一定有横条）再认人
                    self._tap_any(R.TAB_BOX["equip"], "页签「装备」（这一页没有名字横条，换一页认人）")
                    switched += 1
                    self.stop.sleep(0.7)
                    continue
                bad += 1
                if bad <= 6:
                    self.stop.sleep(0.5)
                    continue
                if self.single:
                    self._halt(img, "没看到角色的强化页面，停下（画面已存下来）", "scan_elsewhere", fix=WHERE_ONE)
                if "览" in title and entered:
                    self._halt(img, "读到一半回到了角色列表，停下", "scan_moved")
                self._halt(img, "名字的横条找不到了，停下（画面已存下来）", "scan_elsewhere")
            entered, switched = True, 0
            if plain:
                base, self.text = "", ""
            else:
                base, icon = self._read(img, norm, extent)
            if icon is None or icon["fp"] is None:
                bad += 1
                if bad <= 4:
                    self.stop.sleep(0.4)
                    continue
                self._halt(img, "「角色强化」页上左下角的头像没找到，停下（画面已存下来）", "scan_icon")
            fp = icon["fp"]
            if not base and not plain and noname < 3:       # 名字没读出来：多半是换角色的过渡还没完，等一下再读几次
                noname += 1
                last = None
                self.stop.sleep(0.35)
                continue
            if last is None or last[0] != base or CD.same_card(last[1], fp) < SAME_FACE:      # 同一个名字、同一张头像连着读到两次才算数
                last = (base, fp)
                self.stop.sleep(0.25)
                continue
            bad = noname = 0
            if prev is not None and CD.same_card(prev, fp) >= SAME_FACE:        # ▶ 点了但还是这个角色
                stuck += 1
                if stuck >= 3 and len(out.seen) <= 1:
                    self.log.say("  点了几次 ▶ 都还是同一个角色：名单只有这些，结束。")
                    out.done = True
                    break
                if stuck >= 3:                   # 名单转到底会回到第一个；读了好几个以后 ▶ 点不动，是有东西挡住了（讲解、弹窗……）：不当成读完
                    self._halt(img, f"读到第 {len(out.seen)} 个以后，点了几次 ▶ 都还是同一个角色，停下（画面已存下来），这一次不写账号数据", "scan_same")
            else:
                stuck = 0
                if first is not None and CD.same_card(first, fp) >= SAME_FACE:
                    self.log.say("  又回到了第一个角色：全部读完。")
                    out.done = True
                    break
                if self.arc and out.seen and identify(self.units, self.faces, base, fp, icon["role"], icon["attr"], has_ribbon(norm))[0] == self.walked["first"]:
                    self._join_arc()             # 接着上一次往后走，走到了上一次的第一个：中间那一段上一次读过了，转完一圈
                    out.done = True
                    break
                unread_run = self._note(img, base, icon, unread_run)
                if self.single:                  # 只读这一个：不往后翻
                    out.done = True
                    break
                if first is None:
                    first = fp
                if len(out.seen) >= self.max_chars:
                    self.log.say(f"  已经读了 {len(out.seen)} 个，到上限了，结束。")
                    break
            prev = fp
            self._tap(NEXT_BOX, "▶ 下一个角色")
            last = None
            self.stop.sleep(0.6)
        self.faces.save()
        out.seconds = round(time.time() - t0, 1)
        self.log.event("scan_done", done=out.done, count=len(out.seen), unknown=len(out.unknown), taps=out.taps, seconds=out.seconds)
        return out

    def one(self) -> Seen:
        """「单个角色练度」（2027-01-02 用户要的）：只读游戏上现在停着的这一个角色，四个页签一项一项读；不点列表、不点 ▶。
        读完回「装备」页再看几眼：品级和六格装备可能要写给所有角色，连着两次读到一样才算数（图标还在加载的时候会少读一格）。"""
        self.single = True
        self.walk()
        s = self.out.seen[-1]
        if s.uid is not None:
            self._again(s)
        return s

    def _again(self, s: Seen) -> None:
        cur = self.pages.open_tab("equip", self.pages.look(unit_page=True))
        if cur is None:
            self.log.event("scan_again", why="装备页签没打开")
            return
        img, norm, _items = cur
        reads: list[tuple[int | None, list[int | None]]] = []
        for _ in range(AGAIN_LOOKS):
            got = (read_number(img, RANK_BOX, "rank") or read_number(img, RANK_BOX_OLD, "rank"), R.equip_slots(norm))
            reads.append(got)
            if got[0] is not None and len(reads) >= 2 and reads[-2] == got:
                s.rank, s.equip, s.sure = got[0], list(got[1]), True
                break
            self.stop.sleep(0.4)
            img = self._shot()
            norm = to_norm(img)
        self.log.event("scan_again", reads=[[r, e] for r, e in reads], sure=s.sure)

    def read_ex5(self) -> dict[str, Any] | None:
        """再去「主菜单 → 道具 → 特别装备」读仓库里全部 ★5 特别装备（2026-12-04 用户定：只读仓库里的 ★5，角色身上装着的也在仓库里）。"""
        if self.gd is None:
            return None
        self.log.say("  再去「道具 → 特别装备」读仓库里全部 ★5 特别装备（筛成只看 ★5，一件一件点开看名字和副属性；"
                     "分解、卸下、强化、上限解锁、装备、一键分解、锁都不碰）。")
        res = self.pages.ex5(self.gd)
        items = res["items"]
        ok = [x for x in items if x.id is not None]
        bad = [x for x in items if x.id is None]
        self.log.say(f"  特别装备：点开了 {len(items)} 件，认出 {len(ok)} 件 ★5"
                     + (f"，{len(bad)} 件名字对不上（{'、'.join(x.name or '？' for x in bad[:5])}）" if bad else "")
                     + (f"；{res['why']}" if res["why"] else "") + "。")
        top = []
        if res["why"] and self.pages.last is not None:      # 读不下去：把当时那一眼存下来，上面那一截读到的字也记下（排查包里看是什么画面）
            self.log.shot(self.pages.last[0], "scan_ex5_fail", png=True)
            top = [t for t, b, _s in self.pages.last[2] if b[1] < 200][:40]
        self.log.event("scan_ex5", read=len(items), ok=len(ok), bad=len(bad), why=res["why"], rows=res.get("rows"), **({"top": top} if top else {}))
        return res

    def run_ex5(self) -> ScanResult:
        """只读仓库里的 ★5 特别装备（游戏停在底下有导航栏的页面）。试这一段的时候用。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好" + ocr.why_text(), "no_ocr")
        t0 = time.time()
        self.out.ex5 = self.read_ex5()
        self.out.seconds = round(time.time() - t0, 1)
        return self.out

    def read_alpha(self) -> Any:
        """再去黎明界看「阿尔法强化」（只拖图、看滚动条和节点的颜色，不点节点和「批量解锁」）。"""
        self.log.say("  再去黎明界看「阿尔法强化」解锁了哪些节点（只拖图看颜色，节点和「批量解锁」都不点）。")
        res = self.pages.alpha()
        self.log.event("scan_alpha", **AL.summary(res))
        if res.nodes is None:
            self.log.say(f"  阿尔法强化没读出来：{res.why}。沿用上一份。")
        else:
            self.log.say(f"  阿尔法强化：读到 {len(res.nodes)}/{len(AL.LAYOUT)} 个节点解锁了。")
        return res

    def run_alpha(self) -> ScanResult:
        """只读阿尔法强化（游戏停在底下有导航栏的页面，或者已经在迷宫首页 / 阿尔法强化页）。试这一段的时候用。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好" + ocr.why_text(), "no_ocr")
        t0 = time.time()
        self.out.alpha = self.read_alpha()
        self.out.seconds = round(time.time() - t0, 1)
        return self.out

    def read_knight(self) -> dict[str, Any] | None:
        """进底下的「强化」读账号的公主骑士强化四页（只翻页签、看强化详情，不点任何强化）。进不去返回 None。"""
        self.log.say("  再看账号的「公主骑士强化」（只翻页签、看强化详情，不点任何强化）。")
        got = self.pages.knight()
        self.log.event("scan_knight", read=got)
        return got

    def run_account(self) -> ScanResult:
        """只读账号的公主骑士强化（游戏要停在某个角色的「角色强化」页）。试这一段的时候用。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好" + ocr.why_text(), "no_ocr")
        t0 = time.time()
        self.out.knight = self.read_knight()
        self.out.seconds = round(time.time() - t0, 1)
        return self.out

    def _note(self, img: np.ndarray, base: str, icon: dict, unread_run: int) -> int:
        """记下这一页的角色。返回连续认不出来的个数。"""
        out = self.out
        ribbon = has_ribbon(to_norm(img))
        uid, how = identify(self.units, self.faces, base, icon["fp"], icon["role"], icon["attr"], ribbon)
        self._at(uid)
        s = Seen(uid, self.text, how, read_number(img, LEVEL_BOX, "level"),
                 read_number(img, RANK_BOX, "rank") or read_number(img, RANK_BOX_OLD, "rank"), read_number(img, LOVE_BOX, "love"))
        t0, looks0, ocr0, shots0, shot0 = time.perf_counter(), self.pages.looks, self.pages.ocr_ms, self.shots, self.shot_ms
        old = self.cache.get(uid) if uid is not None else None
        self.ref_now = False
        if old is not None and not read_whole(old, self.units[uid]):
            old = None                           # 上一次这个角色有哪一项没读出来：这一次重翻一遍，不沿用
        if self.full and old is not None:        # 上一次停下之前读过这个角色的页签了：不重翻，沿用
            for key in DETAIL_KEYS:
                if old.get(key) is not None:
                    setattr(s, key, old[key])
            s.missed = ["页签沿用上一次读的"]
        elif self.full:
            uid, how = self._details(s, uid, how)
        out.seen.append(s)
        self._passed(s)
        n = len(out.seen)
        if uid is not None:
            if how != "头像" and not ribbon:     # 靠名字认出来的：把这张头像记进头像库，黎明界里就认得了（盖着带子的不记：黎明界里没有带子）
                self.faces.learn(uid, icon["fp"], icon["role"], icon["attr"])
            name = self.units[uid].name
            more = ""
            if self.full:
                q = lambda v: "？" if v is None else v      # noqa: E731
                eq = "".join("·" if e is None else str(e) for e in s.equip) if s.equip else "？"
                sk = "/".join(str(s.skills.get(k, "？")) for k in ("UB", "技能1", "技能2", "EX"))
                tail = "" if not s.missed else "　（页签沿用上一次读的）" if old is not None else f"　（{'、'.join(s.missed)}页签没打开，{'、'.join(s.missed)}没读到）"
                ue = "没装" if s.ue1 == 0 else f"{q(s.ue1)}" + ("" if s.ue2 is None else f"+{'无' if s.ue2 < 0 else s.ue2}")
                if self.fast:                    # 技能按等级、装备按同品级第一个角色的：只在看了装备的那个角色后面写一句
                    more = f"　★{q(s.rarity)}　专武 {ue}" + (f"　装备 {eq}（品级 {s.rank} 的装备都按这个算）" if self.ref_now else "") + tail
                else:
                    more = f"　★{q(s.rarity)}　专武 {ue}　技能 {sk}　装备 {eq}{tail}"
            head = "读到了：" if self.single else f"[{n:3d}] "
            self.log.say(f"  {head}{name}　等级 {s.level or '？'}　品级 {s.rank or '？'}　好感 {'？' if s.love is None else s.love}{more}")
            unread_run = 0
        else:
            self.log.say(("  " if self.single else f"  [{n:3d}] ") + f"没认出来：{how}")
            unread_run += 1
            if len(out.unknown) <= 5:
                self.log.shot(img, f"scan_unknown_{n}", png=True)
            if unread_run >= UNREAD_RUN:
                self._halt(img, f"连续 {UNREAD_RUN} 个角色都没认出来，不像是个别的问题，停下", "scan_unread")
        self.log.event("scan_unit", n=n, unit=uid, how=how, text=s.text, level=s.level, rank=s.rank, love=s.love,
                       role=icon["role"], attr=icon["attr"], power=s.power, rarity=s.rarity, ue1=s.ue1, ue2=s.ue2, skills=s.skills, equip=s.equip,
                       missed=s.missed, **({"equip_ref": self.ref_now} if self.fast else {}), **({"ribbon": True} if ribbon else {}),
                       # 读页签这一段用了多久、整页读字几次共多少毫秒、截图几张共多少毫秒（查哪台电脑慢在哪）
                       secs=round(time.perf_counter() - t0, 2), looks=self.pages.looks - looks0, ocr_ms=round(self.pages.ocr_ms - ocr0),
                       shots=self.shots - shots0, shot_ms=round(self.shot_ms - shot0))
        return unread_run

    # ---- 走过的那一段：「继续扫描」用 ----
    def _at(self, uid: int | None) -> None:
        """认出了游戏上现在这个角色（还没读页签）：记下「停在谁」——这时候停下，下次从他接着来。
        这一次认出的第一个角色要是正好是上一次停下的那个（at），就接着上一次那一段往后走，走到上一次的第一个（first）就算转完一圈；
        不是的话（换过角色、回过列表）这一次从他开始重新算一圈——读过的角色照样不重翻页签，只是要走一整圈。"""
        if not self.started:
            self.started = True
            r = self.resume or {}
            self.arc = uid is not None and r.get("first") is not None and uid == r.get("at")
            if self.arc:
                self.walked = {"first": r["first"], "order": [u for u in r.get("order") or [] if u != uid], "at": uid}
                self.log.say(f"  从上一次停下的那个角色接着往后扫：上一次读了 {len(self.walked['order'])} 个，走到上一次的第一个就算转完一圈。")
            else:
                self.walked = {"first": uid, "order": [], "at": uid}
                if self.resume and self.resume.get("at") is not None:
                    self.log.say("  游戏上不是上一次停下的那个角色：从这个角色开始转一整圈（读过的角色不重翻页签，认一下就往后翻）。")
        self.walked["at"] = uid
        self._tell()

    def _passed(self, s: Seen) -> None:
        """一个角色读完了：记进这一圈走过的、记进读过的（下次再碰到不重翻页签）。"""
        if len(self.out.seen) == 1 and s.uid != self.walked["at"]:      # 第一个角色读了才能开花页上的全名，认成了别人
            if self.arc:
                self.arc = False
                self.walked["order"] = []
            self.walked["first"] = s.uid
        if s.uid is not None:
            if s.uid not in self.walked["order"]:
                self.walked["order"].append(s.uid)
            if self.full and not (s.missed and s.missed[0] == "页签沿用上一次读的"):
                self.cache[s.uid] = {k: getattr(s, k) for k in DETAIL_KEYS}
        self.walked["at"] = s.uid
        self._tell()

    def _tell(self) -> None:
        if self.on_progress is not None:
            self.on_progress(self)

    def _join_arc(self) -> None:
        """接上上一次读过的那一段：上一次走过、这一次没走到的角色，按上一次读到的算进这一次。"""
        have = {s.uid for s in self.out.seen if s.uid is not None}
        added = 0
        for uid in self.walked["order"]:
            d = self.cache.get(uid)
            if uid in have or d is None:
                continue
            self.out.seen.append(Seen(uid, "", "上一次读的", d.get("level"), d.get("rank"), d.get("love"), d.get("power"), d.get("rarity"),
                                      d.get("ue1"), d.get("ue2"), dict(d.get("skills") or {}), d.get("equip"), ["页签沿用上一次读的"]))
            have.add(uid)
            added += 1
        self.log.say(f"  走到了上一次的第一个角色：上一次停下之前读的 {added} 个接上，一共 {len(self.out.seen)} 个，全部读完。")
        self.log.event("scan_join", added=added, total=len(self.out.seen))

    def _details(self, s: Seen, uid: int | None, how: str) -> tuple[int | None, str]:
        """把这个角色的页签读一遍，记到 s 上。才能开花页上写着带版本的全名：读到了就按全名认人（比头像准）。
        快速扫描：只读才能开花、专用装备；这个品级还没看过装备的（第一个）再读「装备」，同品级的以后都按它写；技能等级按角色等级写。"""
        ref = self.out.equip_ref.get(s.rank) if self.fast and s.rank is not None else None
        fails = self.__dict__.setdefault("equip_fails", {})        # 快速扫描：每个品级装备页签连着没打开几次
        tries = fails.get(s.rank, 0) if self.fast else 0
        d = self.pages.unit(fast=True, equip=ref is None and tries < EQUIP_TRIES) if self.fast else self.pages.unit()
        h = d.get("header") or {}
        for key in ("level", "rank", "love"):
            lo, hi = LIMITS[key]
            v = h.get(key)
            if getattr(s, key) is None and v is not None and lo <= v <= hi:
                setattr(s, key, v)
        s.power, s.missed = h.get("power"), [R.TABS[t] for t in d.get("missed", [])]
        full = self.by_name.get(norm_text(d.get("name") or ""))
        if full is not None and full != uid:
            uid, how = full, "全名"
            s.uid, s.how = uid, how
        unit = self.units.get(uid) if uid is not None else None
        if "stars" in d:                         # 数得出星星就按数的；数不出来、但写着「已开花至最高」的按这个角色的上限；
            top = 6 if (unit is not None and unit.six) else 5     # 是六星解放的配置界面（能开六星、还没开）的是五星
            s.rarity = d["stars"] if 1 <= d["stars"] <= 6 else (top if d.get("max") else 5 if d.get("unlock6") else None)
        ue = d.get("ue")
        if ue is not None:
            s.ue1 = ue["level"] if ue["level"] is not None and 0 <= ue["level"] <= 400 else (0 if ue["none"] else None)
        if d.get("ue2") is not None:
            s.ue2 = d["ue2"]
        elif unit is not None and unit.ue2 and s.ue1 is not None:
            s.ue2 = -1                           # 游戏资料里这个角色有专武 2，可页面上只有一个图标：还没做出来，记成没有
        if self.fast:
            s.skills = {k: s.level for k in SKILL_KEYS} if s.level is not None else {}
            if ref is not None:
                s.equip = list(ref[1])
            else:
                s.equip = d.get("equip")
                if s.equip is not None and s.rank is not None and s.rank not in self.out.equip_ref:   # 这个品级第一个看了装备的：同品级的以后都按它写
                    self.out.equip_ref[s.rank] = (unit.name if unit is not None else (s.text or "？"), list(s.equip))
                    self.ref_now = True
                elif s.equip is None and s.rank is not None and "equip" in d.get("tried", ()):
                    fails[s.rank] = fails.get(s.rank, 0) + 1
                    if fails[s.rank] == EQUIP_TRIES:
                        self.log.say(f"  品级 {s.rank} 的角色连着 {EQUIP_TRIES} 个装备页签都没打开：这个品级后面的角色不再去开，装备按没读到算（画面存了）。")
        else:
            s.skills = {k: v for k, v in (d.get("skills") or {}).items() if 1 <= v <= 400}
            s.equip = d.get("equip")
        self._samples(s, unit, d)
        return uid, how

    def _samples(self, s: Seen, unit: Unit | None, d: dict[str, Any]) -> None:
        """留样本：头两个角色的四个页签各留一张；以后碰到还没有样本的情况（有专武 2 的角色、没开花到顶的、技能没读全的、
        有没穿的装备格）各留两张。画面和当时读到的字都存，下一版照着它们把没做的几项补上。
        专武页没读出等级的分三种各留各的：写着「今后登场」的（noue）、看图标定成没装的（grey，留四张，核对灰不灰用）、
        什么也没定下来的（unread）。以前三种共用两张：前面的角色专武多半还没出，两张全给了「今后登场」，后两种一张也没留下。"""
        why = []
        if len(self.out.seen) < 2:
            why = [("first", t) for t in ("star", "ue", "skill", "equip")]
        if unit is not None and unit.ue2:
            why.append(("ue2", "ue"))
        if "stars" in d and not d.get("max"):
            why.append(("notmax", "star"))
        ue = d.get("ue")
        if ue is not None and ue["level"] is None:
            why.append(("grey" if ue.get("grey") else "off" if ue.get("off") else "noue" if ue["none"] else "unread", "ue"))
        if ue is not None and ue.get("label"):
            why.append(("uelabel", "ue"))                # 整屏没读出等级、单独裁下来读出来的：留两张核对读得对不对
        if unit is not None and unit.ue2 and s.ue2 is not None and s.ue2 < 0:
            why.append(("ue2none", "ue"))                # 游戏资料里有专武 2、记成了没有：留两张核对是真没做还是没认出来
        if len(s.skills) < 4:
            why.append(("skills", "skill"))
        if s.equip and any(e is None for e in (s.equip[1], s.equip[3], s.equip[5])):
            why.append(("bare", "equip"))
        for tag, tab in why:
            view = self.pages.views.get(tab)
            if view is None or self.sampled.get(tag, 0) >= SAMPLES.get(tag, 2):
                continue
            self.sampled[tag] = self.sampled.get(tag, 0) + 1
            name = self.log.shot(view[0], f"scan_sample_{tag}_{tab}", png=True)
            self.log.event("scan_sample", why=tag, tab=tab, unit=s.uid, shot=name, items=[[t, list(b)] for t, b, _sc in view[1]])


def read_whole(old: dict[str, Any], unit: Unit) -> bool:
    """续扫时上一次读到的这个角色能不能直接沿用：星级、专武、四个技能、装备都读出来了才算（有专武 2 的角色还要读到专武 2）。
    有一项是空的就重翻一遍——多花十秒，比把没读到的当成读到了强。"""
    if any(old.get(k) is None for k in ("rarity", "ue1", "equip")) or len(old.get("skills") or {}) < 4:
        return False
    return not unit.ue2 or old.get("ue2") is not None
