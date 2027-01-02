"""扫描角色和练度 · 翻页签：一个角色的页签（才能开花、专用装备，完整扫描再加技能强化、装备），和账号级的「公主骑士强化」四页。
2026-12-06 起扫描只看才能开花、专用装备两页（快速扫描，用户定）：技能等级按角色等级算，装备每个品级只看第一个角色的（见 scan.py）。

只做「点页签 / 拖技能名单 / 点对话框里的属性页签和关闭」这几种动作；带「强化」「装备」「扭蛋」的按钮一个都不碰。
页签和对话框里的东西都是先读到字、位置也对，才点那几个字（scanread.find_text），不按死坐标点：
「大师技能」页上「强化详情」的位置，换到「职能精通」页就是「一键强化」，按坐标点会点错。
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

import cv2

from longniang_pcr.ops import ocr
from longniang_pcr.account import alpha as AL
from longniang_pcr.account import exscan as EXS
from longniang_pcr.account import scanread as R
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.vision.pages import to_norm

UNIT_TABS = ("star", "ue", "skill", "equip")      # 一个角色要看的页签
# 从哪个页签开始就按哪个顺序走：都从现在这一页开始（不多点），都停在带名字横条的页签上（「装备」「技能强化」有横条，
# 能开六星的角色的「才能开花」、「专用装备」没有）——点 ▶ 换到下一个角色时还是这个页签，马上就能认人，不用先换一页
# （2026-12-04：以前一去一回地走，一半的角色停在「才能开花」上，★6 的角色要多点一下「装备」才认得出）。
TAB_ORDER = {
    "equip": ("equip", "star", "ue", "skill"),
    "skill": ("skill", "ue", "star", "equip"),
    "star": ("star", "ue", "skill", "equip"),
    "ue": ("ue", "star", "equip", "skill"),
}
# 角色页签上读字用不上的三块（1280×720）：顶上一条（标题、玛那、显示切换）、左边一列（★变更、辉光球、好感度剧情）、底下导航栏。
# 读字之前涂成底色：每页要认的字少三成多（读回来的字的位置不变）。各页签要的字都在这三块外面（tests/test_scan.py 对着录下来的字核过）。
UNIT_BLANK = ((0, 0, 1280, 72), (0, 0, 120, 720), (0, 660, 1280, 60))
SKILL_KEYS = ("UB", "技能1", "技能2", "EX")
SKILL_DRAG = ((930, 540), (930, 240))             # 技能名单往下翻一屏（真机上试过）
KNIGHT_TABS = {"level": "属性等级", "tree": "属性技能", "master": "大师技能", "role": "职能精通"}
SAFE_TEXT = set(R.TABS.values()) | set(KNIGHT_TABS.values()) | set(R.KNIGHT_ELEMENTS) | {"强化详情", "关闭", "强化", "角色",
                                                                                     "冒险", "黎明界迷宫", "阿尔法强化",
                                                                                     "任务", "上一页", "下一页", "主菜单", "道具",
                                                                                     "特别装备", "筛选中", "筛选", "重置筛选", "★5"}
TREE_DOWN = ((690, 600), (690, 330))              # 属性技能树往下看（图往上走）：在左、中两列节点中间拖
TREE_UP = ((690, 300), (690, 600))                # 往上看
TREE_SWIPES = 40                                  # 一页最多拖这么多下
EX_FILTER_Y = (90, 130)                           # 特别装备列表左上「筛选中 / 筛选」按钮那一行
EX_FILTER_X = 200                                 # 那一行最左边的按钮（字的中心在这以左）就是筛选按钮：有的游戏上写的是当前的筛选条件「全部」
EX_SORT_WORDS = ("稀有度", "降序", "升序", "持有数")  # 同一行右边那几个排序的按钮，不是筛选
EX_ROWS = 3                                       # 列表里完整看得见的行数
EX_MAX = 600                                      # ★5 特别装备最多读这么多件（防止一直读下去）
EX_BACK = 4                                       # 拖过头了最多往回拖这么多下
EX_DRAG_MOVE = 272                                # 特别装备列表拖一下（按住再抬手）平常挪这么多像素（2026-12-04 真机量了三次都是 272～274）
LOOKS = 5                                         # 点了以后最多看这么多次，等页面换过来
TUTORIAL_WAIT = 300                               # 游戏在讲解（账号第一次碰到某个功能）：最多等玩家点完这么多秒
# 快速扫描（2026-12-06 起扫描都这样）：只看才能开花、专用装备两页，从现在这一页开始，看完停在另一页上——点 ▶ 换角色时还是那一页，
# 下一个角色就从它开始，每个角色只点一次页签。专用装备页、★6 角色的才能开花页没有名字横条：主流程照左下角的头像认人，
# 才能开花页上的全名（每个角色都会读到）再核对一遍。要看装备的角色（这个品级的第一个）最后再点一下「装备」。
FAST_ORDER = {"star": ("star", "ue"), "ue": ("ue", "star")}


def blank_unused(norm: np.ndarray) -> np.ndarray:
    """角色页签：把读字用不上的三块涂成这张图的底色（取中位数，涂完的边上没有很硬的分界）。返回新的一张，原图不动。"""
    out = norm.copy()
    fill = np.median(norm[::8, ::8].reshape(-1, norm.shape[2]), axis=0).astype(norm.dtype)
    for x, y, w, h in UNIT_BLANK:
        out[y:y + h, x:x + w] = fill
    return out


def nav_between(items: list[R.Item], left: str = "角色", right: str = "剧情") -> tuple[float, float, float, float] | None:
    """最下面那排导航里，left 和 right 中间那一个按钮的位置（它自己的字没读出来时用）。两边的字都读到、隔得也对才给。"""
    a, b = R.find_text(items, left, y0=660), R.find_text(items, right, y0=660)
    if a is None or b is None:
        return None
    xa, xb = a[1][0] + a[1][2] / 2, b[1][0] + b[1][2] / 2
    if not 240 <= xb - xa <= 380:                          # 1280×720 上相邻两个按钮隔 153 左右
        return None
    return ((xa + xb) / 2 - 24, (a[1][1] + b[1][1]) / 2 + 2, 48.0, 22.0)


class Pages:
    """hands：扫描主流程给的三样——shot() 截图、tap(box, label) 点一下（1280×720 坐标）、swipe(a, b, label) 拖一下、sleep(秒)。"""

    def __init__(self, shot: Any, tap: Any, swipe: Any, sleep: Any, log: Any):
        self.shot, self.tap, self.swipe, self.sleep, self.log = shot, tap, swipe, sleep, log
        self.views: dict[str, tuple] = {}
        self.looks = 0                                    # 一共整页读了几次字、用了多少毫秒（扫描记录里每个角色记一笔，查哪台电脑慢在哪）
        self.ocr_ms = 0.0
        self.last: tuple | None = None                    # 最近看的一眼（读不下去时把它存下来查）

    # ---- 看一眼 ----
    def look(self, unit_page: bool = False) -> tuple[np.ndarray, np.ndarray, list[R.Item]]:
        """截一张图、整页读字。unit_page：角色的四个页签——先把用不上的三块涂掉再读（见 UNIT_BLANK）。"""
        img = self.shot()
        norm = to_norm(img)
        src = blank_unused(norm) if unit_page else norm
        t0 = time.perf_counter()
        items = R.clean(ocr.read_items(src))
        self.ocr_ms += (time.perf_counter() - t0) * 1000.0
        self.looks += 1
        said = R.tutorial(norm, items)
        if said:                                          # 游戏在讲解：等玩家点完再看
            self.wait_tutorial(img, said)
            return self.look(unit_page)
        self.last = (img, norm, items)
        return self.last

    def wait_tutorial(self, img: np.ndarray, said: str) -> None:
        """游戏在讲解（可可萝的对话框，账号第一次碰到某个功能时游戏出的，例：「下面请让我对才能开花进行说明。」）。
        扫描不替玩家点讲解（有的讲解要点强化之类的按钮）：存下画面、说一声，等玩家自己在游戏里点完，点完了接着来；
        等了 TUTORIAL_WAIT 秒还在就停下。"""
        self.log.shot(img, "scan_tutorial", png=True)
        self.log.event("scan_tutorial", said=said)
        self.log.say(f"  游戏在讲解：「{said[:40]}」——这个账号第一次碰到这个功能时游戏会出讲解。"
                     f"请在游戏里把讲解点完，点完扫描会自己接着来（最多等 {TUTORIAL_WAIT // 60} 分钟）。")
        end = time.time() + TUTORIAL_WAIT
        while time.time() < end:
            self.sleep(2.0)
            img = self.shot()
            norm = to_norm(img)
            if not R.tutorial_like(norm) or not R.tutorial(norm, R.clean(ocr.read_items(norm))):
                self.log.say("  讲解点完了，接着扫。")
                self.sleep(1.0)
                return
        self.log.shot(img, "scan_stop", png=True)
        raise Halt(f"游戏的讲解等了 {TUTORIAL_WAIT // 60} 分钟还在，停下", "tutorial")

    def tap_text(self, item: R.Item, label: str) -> None:
        """点读到的那几个字。只许点 SAFE_TEXT 里的字。"""
        if item[0] not in SAFE_TEXT:
            raise Halt(f"扫描不许点「{item[0]}」", "scan_bug")
        x, y, w, h = item[1]
        self.tap((x + w * 0.2, y + h * 0.2, w * 0.6, h * 0.6), label)

    # ---- 一个角色 ----
    def open_tab(self, tab: str, cur: tuple) -> tuple | None:
        """把右边面板换到 tab。换不过去返回 None（这一页签这一次不读）。"""
        for attempt in range(LOOKS):
            if R.which_tab(cur[2], cur[1]) == tab:
                return cur
            if attempt in (0, 3):
                it = R.find_text(cur[2], R.TABS[tab], x0=R.PANEL_X, y1=118)
                if it is not None:
                    self.tap_text(it, f"页签「{R.TABS[tab]}」")
                else:
                    self.tap(R.TAB_BOX[tab], f"页签「{R.TABS[tab]}」")
            self.sleep(0.45)
            cur = self.look(unit_page=True)
        return None

    def unit(self, fast: bool = False, equip: bool = False) -> dict[str, Any]:
        """把现在这个角色的页签读一遍。读不到的项不在结果里（或者是 None）。
        fast：快速扫描，只看才能开花、专用装备（见 FAST_ORDER）；equip：再看「装备」（这个品级第一个角色，同品级的都按它算）。"""
        cur = self.look(unit_page=True)
        now = R.which_tab(cur[2], cur[1]) or ""
        if not fast:
            order = TAB_ORDER.get(now, TAB_ORDER["equip"])
        elif equip and now == "equip":                  # 已经停在「装备」上：先读它，再去另外两页
            order = ("equip", "star", "ue")
        else:
            order = FAST_ORDER.get(now, FAST_ORDER["star"]) + (("equip",) if equip else ())
        out: dict[str, Any] = {"header": R.header(cur[2]), "missed": [], "tried": order}
        self.views = {}                                   # 这个角色每个页签读的时候的画面和读到的字（主流程挑着留样本）
        for tab in order:
            got = self.open_tab(tab, cur)
            if got is None:
                out["missed"].append(tab)
                continue
            cur = got
            _img, norm, items = cur
            for k, v in R.header(items).items():          # 好感度这些数哪一页都有：前面没读出来的，这一页补上
                if out["header"].get(k) in (None, ""):
                    out["header"][k] = v
            if tab == "star":
                out.update(R.star_tab(items), stars=R.count_big_stars(norm))
            elif tab == "ue":
                out["ue"] = R.ue_tab(items, norm, _img)   # 等级没读出来时：看底下的按钮 / 图标定没装，或者把「等级370」单独裁下来再读
                out["ue2"] = R.ue2_level(norm, items)
            elif tab == "equip":
                out["equip"] = R.equip_slots(norm)
            elif tab == "skill":
                skills, cur = self._skills(cur)
                out["skills"] = skills
            self.views[tab] = (cur[0], cur[2])
        return out

    def _skills(self, cur: tuple) -> tuple[dict[str, int], tuple]:
        skills = R.skill_tab(cur[2])
        for _ in range(3):
            if all(k in skills for k in SKILL_KEYS):
                break
            down = "UB" in skills                          # 看得见「连结爆发」= 在最上面，缺的在下面
            a, b = SKILL_DRAG if down else SKILL_DRAG[::-1]
            self.swipe(a, b, "技能名单往" + ("下" if down else "上") + "翻")
            self.sleep(0.6)
            cur = self.look(unit_page=True)
            if R.which_tab(cur[2], cur[1]) != "skill":     # 拖完不在技能页了（不该发生）：不读了
                break
            for k, v in R.skill_tab(cur[2]).items():
                skills.setdefault(k, v)
        return skills, cur

    # ---- 账号：公主骑士强化 ----
    def _goto(self, want: str, cur: tuple, text: str, **where: int) -> tuple | None:
        """点 text（要在 where 这个范围里读到），等页面变成 want。"""
        for attempt in range(LOOKS):
            if R.knight_page(cur[2]) == want:
                return cur
            if attempt in (0, 3):
                it = R.find_text(cur[2], text, **where)
                if it is None:
                    self.sleep(0.5)
                    cur = self.look()
                    continue
                self.tap_text(it, f"「{text}」")
            self.sleep(0.7)
            cur = self.look()
        return cur if R.knight_page(cur[2]) == want else None

    def knight(self) -> dict[str, Any] | None:
        """从「角色强化」页进「公主骑士强化」，把四页读一遍，再回「角色」。进不去返回 None。
        结果：{"属性等级": {...} / None, "属性技能": {"page", "pages", "full"} / None, "强化详情": {属性: {项目: 数}}, "职能精通": {...} / None}。"""
        cur = self.look()
        if R.knight_page(cur[2]) is None:                 # 已经在公主骑士强化里（底下的「强化」是亮着的，读字常读不出来）就不用点
            nav = spot = None
            for _ in range(LOOKS):                        # 没读到先多看几眼；一直没读到就照「角色」「剧情」中间的位置点（2027-01-01 一位玩家：旧版读字组件漏读这两个字）
                nav = R.find_text(cur[2], "强化", y0=660)
                spot = None if nav is not None else nav_between(cur[2])
                if nav is not None:
                    break
                self.sleep(0.5)
                cur = self.look()
            if nav is None and spot is None:
                self.log.say("  ! 底下那一排里没读到「强化」，公主骑士强化这一次不读。可能的原因：游戏没停在某个角色的强化页；有弹窗、公告盖着底下那一排。"
                             "怎么办：把挡着的关掉、停在某个角色的强化页，再点「继续扫描」或者「公主骑士强化」。")
                return None
            if nav is not None:
                self.tap_text(nav, "底下的「强化」（公主骑士强化）")
            else:
                self.log.event("scan_nav_guess", box=[round(v) for v in spot])
                self.tap(spot, "底下「角色」和「剧情」中间的「强化」（字没读出来，照位置点）")
            for _ in range(LOOKS + 2):
                self.sleep(0.8)
                cur = self.look()
                if R.knight_page(cur[2]) is not None:
                    break
            else:
                self.log.say("  点了「强化」没进到公主骑士强化，这一次不读。")
                return None
        out: dict[str, Any] = {"属性等级": None, "属性技能": None, "强化详情": {}, "职能精通": None}
        got = self._goto("level", cur, KNIGHT_TABS["level"], y1=118)
        if got is not None:
            cur = got
            out["属性等级"] = R.knight_levels(cur[2])
        got = self._goto("tree", cur, KNIGHT_TABS["tree"], y1=118)
        if got is not None:
            cur = got
            out["属性技能"] = R.knight_tree(cur[2])
            out["属性技能树"], cur = self._tree(cur)
        masters = None                                    # 大师技能页上写着的「强化数:112/126」（2026-12-30 新客户端才有）
        got = self._goto("master", cur, KNIGHT_TABS["master"], y1=118)
        if got is not None:
            cur = got
            masters = R.knight_masters(cur[2])
            cur = self._details(cur, out["强化详情"])
            masters = masters or R.knight_masters(cur[2])
        got = self._goto("role", cur, KNIGHT_TABS["role"], y1=118)
        if got is not None:
            cur = got
            out["职能精通"] = R.knight_role(cur[2])
            out["职能精通各槽"], cur = self._roles(cur)
        if masters is not None:
            out["大师技能个数"] = masters[0]
            self.log.event("scan_masters", done=masters[0], total=masters[1])
        else:                                             # 没有那一行（以前的客户端）/ 没读出来：去「任务」里读
            out["大师技能个数"], cur = self._missions(cur)
        back = None
        for _ in range(LOOKS):                            # 刚从「强化任务」返回时画面还在换：多看几眼再找底下的「角色」
            back = R.find_text(cur[2], "角色", y0=660)
            if back is not None:
                break
            self.sleep(0.6)
            cur = self.look()
        if back is not None:
            self.tap_text(back, "底下的「角色」（回角色列表）")
            self.sleep(1.0)
        return out

    def _still(self, a: np.ndarray, b: np.ndarray) -> bool:
        """两张图里属性技能树那一块一样（拖了没动：到头了）。"""
        pa = cv2.cvtColor(a[150:640, 380:1250], cv2.COLOR_BGR2GRAY).astype(np.int16)
        pb = cv2.cvtColor(b[150:640, 380:1250], cv2.COLOR_BGR2GRAY).astype(np.int16)
        return float(np.abs(pa - pb).mean()) < 3.0

    def _tree(self, cur: tuple) -> tuple[dict[str, Any] | None, tuple]:
        """属性技能树：翻到最后一页，先拖到最上面，再一下一下往下拖到底，读每一屏看得见的节点等级「a/b」。
        只拖图、点「上一页 / 下一页」，节点、「一键强化」「前往强化地点」一概不碰。
        一页一百多个节点，读字时常有几个标签这一屏没读出来，所以这里只看「有没有没点满的」，点了哪些节点按「强化详情」对账。"""
        page = R.tree_page(cur[2])
        if page is None:
            return None, cur
        for _ in range(8):                                # 翻到最后一页
            page = R.tree_page(cur[2]) or page
            if page[0] >= page[1]:
                break
            nxt = R.find_text(cur[2], "下一页", x0=380, y0=120, y1=640)
            if nxt is not None:
                self.tap_text(nxt, "「下一页」（属性技能）")
            else:
                self.swipe(*TREE_UP, "属性技能树往上看（找「下一页」）", steady=True)
            self.sleep(0.8)
            cur = self.look()
        page = R.tree_page(cur[2]) or page
        for _ in range(TREE_SWIPES):                      # 拖到最上面
            before = cur[1]
            self.swipe(*TREE_UP, "属性技能树往上看", steady=True)
            self.sleep(0.6)
            cur = self.look()
            if self._still(before, cur[1]):
                break
        seen = partial = frames = 0
        labels: list[tuple[int, int]] = []
        for _ in range(TREE_SWIPES):                      # 一屏一屏往下看
            got = R.tree_labels(cur[2])
            frames += 1
            seen += len(got)
            for a, b, _x, _y in got:
                if a < b:
                    partial += 1
                    labels.append((a, b))
            if R.find_text(cur[2], "上一页", x0=380, y0=120, y1=640) is not None:
                break
            before = cur[1]
            self.swipe(*TREE_DOWN, "属性技能树往下看", steady=True)
            self.sleep(0.6)
            cur = self.look()
            if self._still(before, cur[1]):
                break
        out = {"page": page[0], "pages": page[1], "frames": frames, "labels": seen, "partial": partial, "partial_labels": labels[:20]}
        self.log.event("scan_tree", **out)
        return out, cur

    def _roles(self, cur: tuple) -> tuple[dict[str, list] | None, tuple]:
        """职能精通：八个职能一个一个点开，每个职能的四个槽一个一个点，读右边写的等级、亮了几颗星（强化阶段）、
        有没有写「该精通的强化阶段已达到最高」。只点上面那排职能页签和四个槽（点槽只是看说明）；
        「批量强化」「全职能一键强化」「精通扭蛋」「强化设定」一概不碰。"""
        out: dict[str, list] = {}
        for name, x in zip(R.ROLE_NAMES, R.ROLE_TABS):
            for _attempt in range(3):
                if R.role_name(cur[2]) == name:
                    break
                self.tap((x - 14, R.ROLE_TAB_Y - 14, 28, 28), f"职能精通的「{name}」页签")
                self.sleep(0.8)
                cur = self.look()
            if R.role_name(cur[2]) != name:
                self.log.say(f"  职能精通：点了三次还没换到「{name}」，这个职能这一次不读。")
                continue
            slots: list = []
            for k, (sx, sy) in enumerate(R.ROLE_SLOTS):
                info = None
                for _attempt in range(3):
                    self.tap((sx - 16, sy - 16, 32, 32), f"职能精通「{name}」第 {k + 1} 个槽（只看说明）")
                    self.sleep(0.7)
                    cur = self.look()
                    info = R.role_panel(cur[2])
                    if info is not None and info["职能"] == name:
                        break
                    info = None
                if info is None:
                    slots.append(None)
                    continue
                stars = R.role_stars(cur[1])
                stage = R.ROLE_STAGE_MAX if info["满"] else stars      # 写着「强化阶段已达到最高」就是最高阶段；没写就数亮了几颗星
                if info["满"] and stars != R.ROLE_STAGE_MAX:
                    self.log.event("scan_role_stars_odd", role=name, slot=k + 1, stars=stars)
                slots.append({"等级": info["等级"], "强化": stage, "星": stars, "名字": info["名字"], "满": info["满"]})
            out[name] = slots
        self.log.event("scan_roles", read=out)
        return (out or None), cur

    def _missions(self, cur: tuple) -> tuple[int | None, tuple]:
        """公主骑士强化右上角的「任务」→「强化任务」：读「大师技能」那一条的「情况 a/b」（a = 现在点了几个大师技能节点），
        再点左上角返回。只点「任务」和返回箭头；「挑战」「全部收取」一概不碰。"""
        it = R.find_text(cur[2], "任务", x0=980, y1=90)
        if it is None:
            self.log.say("  右上角没读到「任务」，大师技能点了几个这一次按「强化详情」对账。")
            return None, cur
        self.tap_text(it, "右上角的「任务」（看大师技能点了几个）")
        got = None
        for _ in range(LOOKS + 1):
            self.sleep(0.8)
            cur = self.look()
            if R.missions_page(cur[2]):
                got = R.knight_missions(cur[2])
                if got is not None:
                    break
        for _ in range(LOOKS):
            if not R.missions_page(cur[2]):
                break
            self.tap(self.BACK_BOX, "左上角返回（回公主骑士强化）")
            self.sleep(1.0)
            cur = self.look()
        self.log.event("scan_missions", masters=got)
        return got, cur

    # ---- 仓库里的 ★5 特别装备 ----
    def _wait(self, test: Any, tries: int = LOOKS + 2, gap: float = 0.8) -> tuple:
        cur = self.look()
        for _ in range(tries):
            if test(cur):
                return cur
            self.sleep(gap)
            cur = self.look()
        return cur

    def ex5(self, gd: Any) -> dict[str, Any]:
        """主菜单 → 道具 → 特别装备：筛成只看 ★5，一格一格点开读右边的名字、主属性、副属性（词条和档次），往下拖到底。
        只点导航栏、「道具」、页签、「筛选」和筛选框里的「重置筛选」「★5」「确认」、列表里的格子；
        右边的「分解」「卸下」「强化」「上限解锁」「装备」、右上角的「一键分解」、锁（保护）一概不碰。
        返回 {"items": [ExRead…], "why": 读不下去的原因（读完了是空的）}。"""
        out: dict[str, Any] = {"items": [], "why": "", "rows": 0}
        names = EXS.star5_names(gd)
        cur = self.look()
        if any("特别装备筛选" in t for t, _b, _s in cur[2]):     # 一开始就开着筛选框（2026-12-06 排查包 184520）：先「取消」关掉，照常走
            self._cancel_filter(cur)
            cur = self.look()
        in_items = any(t.replace(" ", "") == "道具一览" for t, b, _s in cur[2] if b[1] < 90)
        menu_item = lambda c: R.find_text(c[2], "道具", x0=300, x1=900, y0=110, y1=230)     # noqa: E731
        ex_tab = lambda c: R.find_text(c[2], "特别装备", y1=90)                             # noqa: E731
        if not in_items:
            if menu_item(cur) is None:                    # 已经在主菜单 / 道具一览里就不用点（底下亮着的那一项读字常读不出来）
                cur = self._tap_until(cur, lambda c: R.find_text(c[2], "主菜单", y0=660), "底下的「主菜单」", menu_item)
                if menu_item(cur) is None:
                    out["why"] = "点了底下的「主菜单」，没看到主菜单里的「道具」"
                    return out
            cur = self._tap_until(cur, menu_item, "主菜单里的「道具」", ex_tab)
        if ex_tab(cur) is None:
            out["why"] = "道具一览上面没读到「特别装备」页签"
            return out
        self.tap_text(ex_tab(cur), "页签「特别装备」")   # 每次都点（已经在这一页也不碍事）：筛选按钮按位置认，别的页签左上要是也有按钮会认错
        self.sleep(0.8)
        cur = self._wait(lambda c: self._filter_button(c[2]))
        btn = self._filter_button(cur[2])
        if btn is None:
            out["why"] = "特别装备列表左上没读到「筛选」"
            return out
        x, y, w, h = btn[1]                            # 按位置点（按钮上写的是当前的筛选条件，不一定是「筛选」两个字）
        self.tap((x + w * 0.2, y + h * 0.2, w * 0.6, h * 0.6), f"列表左上的筛选按钮（写着「{btn[0]}」；只看 ★5）")
        cur = self._wait(lambda c: any("特别装备筛选" in t for t, _b, _s in c[2]))
        if not any("特别装备筛选" in t for t, _b, _s in cur[2]):
            out["why"] = "点了「筛选」没出来筛选框"
            self._cancel_filter(cur)                   # 出来的是别的框：「取消」关掉，别留在画面上
            return out
        reset = R.find_text(cur[2], "重置筛选", x0=900, y1=160)
        if reset is not None:
            self.tap_text(reset, "筛选框里的「重置筛选」")
            self.sleep(0.8)
            cur = self.look()
        star = next((i for i in cur[2] if i[0].replace(" ", "") in ("★5", "*5", "☆5") and 1000 <= i[1][0] <= 1220 and 240 <= i[1][1] <= 320), None)
        if star is None:
            out["why"] = "筛选框里没读到「★5」"
            self._cancel_filter(cur)
            return out
        x, y, w, h = star[1]
        self.tap((x - 20, y, w + 40, h), "筛选框里的「★5」")
        self.sleep(0.8)
        cur = self.look()
        ok = R.find_text(cur[2], "确认", x0=640, x1=900, y0=600, y1=680)
        if ok is None or not any("特别装备筛选" in t for t, _b, _s in cur[2]):
            out["why"] = "筛选框里没读到「确认」"
            self._cancel_filter(cur)
            return out
        x, y, w, h = ok[1]
        self.tap((x + w * 0.2, y + h * 0.2, w * 0.6, h * 0.6), "筛选框里的「确认」（只看 ★5）")
        cur = self._wait(lambda c: not any("特别装备筛选" in t for t, _b, _s in c[2]))
        self.sleep(0.6)
        cur = self.look()
        offset = 0.0                                   # 列表一共往上挪了多少（1280×720 的像素）
        done_rows = 0                                  # 前这么多行读完了
        x0, y0, x1, y1 = EXS.LIST
        for _round in range(EX_MAX // 5 + 5):
            row = done_rows
            while True:                                # 现在完整看得见的、还没读的行
                cy = EXS.ROW0 + row * EXS.ROW_PITCH - offset
                if cy - EXS.CELL / 2 < y0 - 4:
                    row += 1
                    continue
                if cy + EXS.CELL / 2 > y1 + 4:
                    break
                for c, cx in enumerate(EXS.COLS):
                    box = (cx - EXS.CELL / 4, cy - EXS.CELL / 4, EXS.CELL / 2, EXS.CELL / 2)
                    if not EXS.cell_filled(cur[1], box):
                        out["rows"] = row + (1 if c else 0)
                        self.log.event("scan_ex5_end", row=row, col=c, read=len(out["items"]))
                        return out
                    for _again in range(3):                # 弹出「道具详情」（被当成长按）：关掉，再点一次这一格
                        self.tap(box, f"★5 特别装备第 {row + 1} 行第 {c + 1} 个")
                        self.sleep(0.6)
                        cur = self.look()
                        shut = self.close_item_detail(cur)
                        if shut is None:
                            break
                        cur = shut
                    got = EXS.parse_panel(cur[2], gd, names)
                    if got.id is None:                     # 名字对不上 ★5（还没刷新出来，或者读字错了）：再看一次
                        self.sleep(0.5)
                        cur = self.look()
                        got = EXS.parse_panel(cur[2], gd, names)
                    out["items"].append(got)
                    self.log.event("scan_ex5_item", row=row, col=c, id=got.id, name=got.name, subs=got.subs, main=got.main, why=got.why)
                    if len(out["items"]) >= EX_MAX:
                        out["why"] = f"读了 {EX_MAX} 件还没到底，停下"
                        return out
                row += 1
                done_rows = row
            before = cur[1]
            a, b = EXS.DRAG
            for _again in range(3):
                self.swipe(a, b, "★5 特别装备列表往下翻", steady=True)
                self.sleep(0.8)
                cur = self.look()
                shut = self.close_item_detail(cur)         # 拖的那一下也可能被当成长按：关掉，没挪动就再拖一次
                cur = shut or cur
                moved = _shift(before, cur[1])
                if moved is None:                          # 对不上：多半是画面还在动 / 有闪光，再看一眼
                    self.sleep(0.6)
                    cur = self.look()
                    moved = _shift(before, cur[1])
                if shut is None or moved is None or moved >= 20:
                    break
            self.log.event("scan_ex5_drag", moved=moved, offset=offset, done_rows=done_rows)
            if moved is None:                              # 拖过头了：前后两张图没有一行重叠（2027-01-01 一位玩家：平常挪 272，那一下挪了五百多）
                self.log.shot(before, "ex5_drag_before", png=True)
                self.log.shot(cur[1], "ex5_drag_after", png=True)
                cur, moved = self._drag_back(before, cur)
                if moved is None:
                    out["why"] = ("往下拖了以后对不上挪了多少，往回拖了几次也没对上，停下（已经读到的照样写）。"
                                  "可能的原因：扫描的时候有人动了模拟器；电脑太卡，拖一下挪了好几屏。怎么办：别动模拟器，再扫一次「特别装备」")
                    return out
                offset += moved                            # 可能是往回多拖了（负的）：不是到底，接着往下拖
                continue
            if moved < 20:
                out["rows"] = done_rows
                return out
            offset += moved
        out["why"] = "读的行数到上限了"
        return out

    def _drag_back(self, before: np.ndarray, cur: tuple) -> tuple[tuple, float | None]:
        """特别装备列表拖过头了：往回拖，拖到和拖之前那一张对得上为止。返回（现在这一眼, 一共挪了多少；负数 = 回过了头）；对不上是 None。"""
        a, b = EXS.DRAG
        for n in range(EX_BACK):
            self.swipe(b, a, "★5 特别装备列表拖过头了，往回拖", steady=True)
            self.sleep(0.8)
            cur = self.look()
            cur = self.close_item_detail(cur) or cur
            moved = _shift(before, cur[1])
            if moved is None:
                back = _shift(cur[1], before)              # 回过了头：现在这一眼在拖之前的上面
                moved = -back if back is not None else None
            self.log.event("scan_ex5_back", n=n + 1, moved=moved)
            if moved is not None:
                self.log.say("  ★5 特别装备列表拖过头了，往回拖了一点，接上了。", detail=True)
                return cur, moved
        return cur, None

    def close_item_detail(self, cur: tuple) -> tuple | None:
        """「道具详情」窗口开着就点它的「关闭」，返回关掉以后的一眼；没有这个窗口返回 None。
        这是长按图标看详情的窗口：点一下只按不到 0.1 秒，可模拟器那一刻卡住了，游戏就当成长按（2026-12-31 真机：读到第 116 件时弹了出来，
        后面全读不成，连阿尔法强化也没去成）。右边那一栏里也写着「道具详情」，所以还要看标题的位置和底下的「关闭」。"""
        shut = None
        for _ in range(3):
            if not any(t == "道具详情" and 540 <= b[0] <= 700 and b[1] <= 90 for t, b, _s in cur[2]):
                break
            btn = R.find_text(cur[2], "关闭", x0=540, x1=740, y0=590, y1=690)
            if btn is None:
                break
            self.log.event("scan_item_detail")
            self.tap_text(btn, "「道具详情」窗口的「关闭」（刚才那一下被游戏当成了长按）")
            self.sleep(0.8)
            shut = cur = self.look()
        return shut

    def _tap_until(self, cur: tuple, find: Any, label: str, done: Any, tries: int = 3) -> tuple:
        """点 find 找到的那几个字，等到 done 看得见；画面还在换、这一下没点上，就再点（最多 tries 次）。返回最后看到的画面。"""
        for _ in range(tries):
            if done(cur) is not None:
                return cur
            it = find(cur)
            if it is None:
                self.sleep(0.8)
                cur = self.look()
                continue
            self.tap_text(it, label)
            cur = self._wait(lambda c: done(c) is not None)
        return cur

    def _filter_button(self, items: list[R.Item]) -> R.Item | None:
        """特别装备列表左上的筛选按钮：写着「筛选」「筛选中」的；或者那一行最左边的按钮，写的是当前的筛选条件
        （2026-12-06 排查包 184520：那位玩家的游戏上写的是「全部」，以前只认「筛选」两个字，★5 特别装备三次都没读成）。"""
        row = [i for i in items if EX_FILTER_Y[0] <= i[1][1] + i[1][3] / 2 <= EX_FILTER_Y[1]]
        named = next((i for i in row if i[0].replace(" ", "") in ("筛选中", "筛选") and i[1][0] < 320), None)
        if named is not None:
            return named
        return next((i for i in sorted(row, key=lambda i: i[1][0]) if i[1][0] + i[1][2] / 2 < EX_FILTER_X
                     and i[0].replace(" ", "") not in EX_SORT_WORDS), None)

    def _cancel_filter(self, cur: tuple) -> None:
        no = R.find_text(cur[2], "取消", x0=380, x1=640, y0=600, y1=680)
        if no is not None:
            x, y, w, h = no[1]
            self.tap((x + w * 0.2, y + h * 0.2, w * 0.6, h * 0.6), "筛选框里的「取消」")
            self.sleep(0.8)

    def _details(self, cur: tuple, into: dict[str, dict[str, float]]) -> tuple:
        """在「大师技能」页上点开「强化详情」，五个属性各读一页，关掉。"""
        got = self._goto("detail", cur, "强化详情", x1=260, y0=480, y1=530)
        if got is None:
            return cur
        cur = got
        for el in R.KNIGHT_ELEMENTS:
            now, rows = R.knight_detail(cur[2])
            if now != el:
                tab = R.find_text(cur[2], el, x0=330, y0=90, x1=960, y1=130)
                if tab is None:
                    continue
                self.tap_text(tab, f"强化详情里的「{el}」")
                for _ in range(LOOKS):
                    self.sleep(0.5)
                    cur = self.look()
                    now, rows = R.knight_detail(cur[2])
                    if now == el:
                        break
            if now == el and rows:
                into[el] = rows
        for _ in range(LOOKS):
            if R.knight_page(cur[2]) != "detail":
                break
            close = R.find_text(cur[2], "关闭", y0=590, y1=650)
            if close is not None:
                self.tap_text(close, "关闭（强化详情）")
            self.sleep(0.7)
            cur = self.look()
        return cur

    # ---- 黎明界的阿尔法强化 ----
    ALPHA_DRAG = ((900, 430), (540, 430))       # 往左拖一下（看右边）；在两行节点中间拖，不碰节点
    BACK_BOX = (18, 18, 44, 40)                 # 左上角的返回箭头

    def _alpha_page(self, items: list[R.Item]) -> bool:
        return any(t == "阿尔法强化" and b[0] < 300 and b[1] < 80 for t, b, _s in items) and not any(t == "出发" for t, _b, _s in items)

    def alpha(self) -> AL.AlphaRead:
        """从底下有导航栏的页面走到「冒险 → 黎明界迷宫 → 阿尔法强化」，从最左拖到最右，每屏截一张，读出解锁了的节点；
        读完点左上角返回（停在迷宫首页）。只点导航栏「冒险」、「黎明界迷宫」、「阿尔法强化」和返回箭头，
        「批量解锁」「前往可解锁地点」和节点本身都不碰。走不到返回 nodes=None（沿用上一份）。"""
        cur = self.look()
        cur = self.close_item_detail(cur) or cur          # 前一项停下时留着的窗口会挡住底下的导航栏
        if not self._alpha_page(cur[2]):
            steps = (("冒险", dict(y0=660), "导航栏「冒险」"), ("黎明界迷宫", dict(y0=400, y1=660), "冒险页的「黎明界迷宫」"),
                     ("阿尔法强化", dict(x0=900, y0=100, y1=500), "迷宫首页的「阿尔法强化」"))
            start = next((k for k in (2, 1) if R.find_text(cur[2], steps[k][0], **steps[k][1]) is not None), 0)
            for text, where, label in steps[start:]:
                it = None
                for _ in range(LOOKS + 3):
                    it = R.find_text(cur[2], text, **where)
                    if it is not None:
                        break
                    self.sleep(0.7)
                    cur = self.look()
                if it is None:
                    self.log.say(f"  去阿尔法强化的路上没找到「{text}」，这一次不读阿尔法强化（沿用上一份）。")
                    return AL.AlphaRead(None, f"没找到「{text}」")
                self.tap_text(it, label)
                self.sleep(1.2)
                cur = self.look()
            for _ in range(LOOKS + 3):
                if self._alpha_page(cur[2]):
                    break
                self.sleep(0.7)
                cur = self.look()
            else:
                self.log.say("  没进到「阿尔法强化」那一页，这一次不读（沿用上一份）。")
                return AL.AlphaRead(None, "没进到阿尔法强化页")
        a, b = self.ALPHA_DRAG
        for _ in range(6):                      # 先拖回最左边
            if (AL.offset(cur[1]) or 0) <= 2 and AL.offset(cur[1]) is not None:
                break
            self.swipe(b, a, "往右拖回阿尔法强化的最左边")
            self.sleep(0.8)
            cur = self.look()
        frames = [cur[1]]
        last = AL.offset(cur[1])
        same = 0
        for _ in range(14):
            if last is not None and last >= AL.END - 5:
                break
            self.swipe(a, b, "往左拖阿尔法强化的图")
            self.sleep(0.8)
            cur = self.look()
            frames.append(cur[1])
            o = AL.offset(cur[1])
            same = same + 1 if (o is not None and last is not None and abs(o - last) < 3) else 0
            last = o
            if same >= 2:
                break
        res = AL.read(frames)
        if res.nodes is None:                   # 没读成：拖的这几屏存下来，导出排查包就能看到是哪里不对（2026-12-06：以前一张都不存）
            for k, f in enumerate(frames):
                self.log.shot(f, f"alpha_fail_{k}")
        self.tap(self.BACK_BOX, "左上角返回（迷宫首页）")
        self.sleep(1.0)
        return res


def _shift(before: np.ndarray, after: np.ndarray) -> float | None:
    """特别装备列表往下拖了一下：内容往上挪了多少像素（1280×720）。拿拖之前列表靠下那一条去拖之后的图里找（最多挪 350 像素左右）；
    找不到像的返回 None。"""
    x0, y0, x1, y1 = EXS.LIST
    band = y1 - 125                                    # 拖之前列表靠下的那一条（高 120）：往上挪得多也还在列表里
    ga = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY).astype(np.int16)
    gb = cv2.cvtColor(after, cv2.COLOR_BGR2GRAY).astype(np.int16)
    tpl = ga[band:band + 120, x0 + 10:x1 - 10]
    rows = []
    for s in range(0, 421, 2):
        yy = band - s
        if yy < y0 - 10:
            break
        rows.append((float(np.abs(gb[yy:yy + 120, x0 + 10:x1 - 10] - tpl).mean()), s))
    if not rows:
        return None
    best, best_s = min(rows)
    # 一样的装备常常一排一排挨着，挪一行和挪两行看着都像（真机：挪两行 19、挪一行 23）：先看「拖这一下平常挪的那么多」附近
    near = [(d, s) for d, s in rows if abs(s - EX_DRAG_MOVE) <= 60]
    if near:
        d_near, s_near = min(near)
        if d_near <= best + 4.0 and d_near <= 30.0:
            return float(s_near)
    other = min((d for d, s in rows if abs(s - best_s) > 8), default=None)
    # ★5 的边框和图标有闪光动画，拖前拖后同一块也差十几：不看绝对差多少，看它是不是明显比别的位置像（2026-12-04 真机：对的位置 19、别处最像 37）
    if best > 30.0 or (other is not None and best > 0.7 * other):
        return None
    return float(best_s)
