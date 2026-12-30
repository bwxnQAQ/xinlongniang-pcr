"""扫描角色和练度 · 怎么读画面（纯计算，不点、不截图）。

每一页都是「整屏读字」的结果（[(字, (x, y, 宽, 高), 把握)]，坐标是 1280×720）再按位置和关键字挑出要的数；
只有装备的强化星数、才能开花的星星是数颜色。位置都是 2026-12-02 在真机截图上量的（tests/data/scan 里留着那几页读到的字）。
读不出来的一律返回 None：调用的人沿用上一份 Box 里的，不猜。
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np

Item = tuple[str, tuple[int, int, int, int], float]

MIN_SCORE = 0.5
TABS = {"equip": "装备", "level": "等级强化", "skill": "技能强化", "star": "才能开花", "ue": "专用装备", "ex": "特别装备"}
TAB_ON_SAT, TAB_OFF_SAT = 60, 30                # 页签那一排：开着的那个底色是蓝的（饱和度真机 87～107），别的浅灰（10～14）
EQUIP_TAB_WORDS = ("一键装备", "品级提升", "品级加成")   # 装备页签左边才有的字：没穿满时是「一键装备」，六格穿满了按钮变「品级提升」
TAB_BOX = {"equip": (645, 86, 60, 30), "level": (733, 86, 85, 30), "skill": (836, 86, 86, 30), "star": (942, 86, 86, 30),
           "ue": (1047, 86, 86, 30), "ex": (1152, 86, 86, 30)}       # 右边那一排页签（点中间）
PANEL_X = 620                                    # 右边面板从这里开始
EQUIP_SLOTS = ((175, 185), (487, 185), (127, 305), (535, 305), (175, 420), (487, 420))     # 六个装备格的中心：左上、右上、左中、右中、左下、右下（Box 里 1–6 号位）
EQUIP_STAR_LEFT, EQUIP_STAR_STEP = -43, 12.2     # 强化星星那一排：最左边那颗的左沿（相对格子中心）、一颗多宽
UE2_SLOT = (432, 151)                            # 专用装备页：有两把专武时，专武 2 的图标中心
UE_TWO_LABEL_X = 260                             # 专武 1 图标下面的「等级370」：两把专武时在 x≈200，只有一把时在正中间（x≈300）
EQUIP_GREY = 40                                  # 格子中间的平均饱和度低于这个 = 没有装备（「？」未开放 / 没穿）
UE_ICON = (888, 212, 90, 76)                     # 专用装备页右边那个大图标的中间一块（x、y、宽、高；避开底下「等级370」那一条）
UE_GREY = 40                                     # 这一块的平均饱和度低于这个 = 图标是灰的 = 还没装专武（2026-12-06 用户说的）。真机彩色图标：混沌魔法书约 99、夏日骑士之剑约 67
UE_ON_BUTTONS = ("一键强化", "解锁上限", "强化")   # 装了专武的页面底下才有的按钮（真机三张都是）；没出 / 没装的页面底下是「获取方法」「装备」
UE_OFF_WORDS = ("辉光球",)                       # 「可使用专用装备辉光球。」：专武做出来了、还没装（2026-12-06 排查包 114909 两张真机截图）
UE_LABEL_BOX = (884, 297, 108, 28)               # 右边大图标下半截「等级370」那一条（白边深灰字，直接压在图标的画上）。真机 1080p 量的：
                                                 # 字的笔画在 x 899～989、y 301～323，靠右对齐；图标外框右边在 x≈995、底边在 y≈326，框线不能裁进来（会读成「370|」）
UE_SMALL_LABEL = {"one": (304, 176, 75, 22), "two": (204, 176, 75, 22)}     # 左上小图标上的「等级370」（白底板上）：只有一把专武（字的笔画在 x 308～377，
                                                 # 图标框在 381）/ 有两把时专武 1（x 208～276）；都是 y 180～196。真机 1080p 截图按列数深色像素量的
UE_SMALL_ITEM = (180, 330, 165, 205)             # 整屏读字里，左上小图标那条「等级370」的左上角落在这个范围（x0, x1, y0, y1）
UE_LABEL_LEAD = 2                                # 单独裁下来读时，票最多的数要比第二多出这么多票才收（模拟 666 次：读错 0、没读出 1.5%）
UE_LABEL_ANCHORS = "等级級"                        # 读出来的字里得有「等」「级」之一，后面紧跟着数字，才算读到了等级（画上的花纹常读出一两个数字来）
UE_CAP_BOX = (1058, 150, 160, 34)                # 右上角「强化Lv上限 370」那一条（整屏读字没读出上限时单独裁下来读）
UE_TOP_TEXT = "已强化至强化等级上限"               # 「此专用装备1已强化至强化等级上限。」：等级 = 强化上限
UE_FRAME_ROWS = (112, 198)                       # 左上专武图标的竖边在这几行之间
UE_FRAME_X = {"one": ((277, 289), (374, 386)), "two": ((178, 189), (471, 487))}   # 图标左右两条竖边的位置：一把专武在正中、两把并排
UE_FRAME_EDGE = 150                              # 竖边那一列横向的亮度变化（Sobel 平均）到这个才算有边（真机：有边 370～640，没有 22～80）
STAR_ROW = (170, 428, 310, 40)                   # 才能开花页：人物脚下那一排大星星（x、y、宽、高；六星角色那种排法从 180 开始）
PINK_STAR = 250                                  # 第六星的格子里粉红的像素到这个数算亮着（真机截图上 497；旁边的地面是 0）
STAR_STEP = 49.5                                 # 一颗大星星占多宽（真机截图上 5 颗一共 247 像素）
KNIGHT_ELEMENTS = ("火", "水", "风", "光", "暗")
DETAIL_LABELS = ("HP", "物理攻击力", "物理防御力", "魔法攻击力", "魔法防御力", "物理暴击", "魔法暴击", "技能值上升", "物理暴击伤害", "魔法暴击伤害")


def clean(items: list[Any]) -> list[Item]:
    """读字的结果 / 样本文件里存的 → 统一成 [(字, (x, y, 宽, 高), 把握)]，把握太低的不要。"""
    out: list[Item] = []
    for it in items or []:
        if isinstance(it, dict):
            text, box, score = it.get("text", ""), it.get("box") or (0, 0, 0, 0), float(it.get("score", 1.0))
        else:
            text, box, score = it[0], it[1], float(it[2]) if len(it) > 2 else 1.0
        text = str(text).strip()
        if text and score >= MIN_SCORE:
            out.append((text, tuple(int(v) for v in box), score))
    return out


def _int(text: str) -> int | None:
    digits = re.sub(r"[,，\s]", "", text)
    return int(digits) if digits.isdigit() else None


def _same_row(a: Item, b: Item, tol: int = 14) -> bool:
    return abs((a[1][1] + a[1][3] / 2) - (b[1][1] + b[1][3] / 2)) <= tol


def number_after(items: list[Item], label: str, x0: int, x1: int, y0: int = 0, y1: int = 720) -> int | None:
    """「label」那一行上、x0–x1 之间的那个整数。label 要一字不差；有好几个时取第一个找得到数的。"""
    for lab in items:
        if lab[0] != label or not (y0 <= lab[1][1] <= y1):
            continue
        for it in items:
            if it is not lab and x0 <= it[1][0] <= x1 and _same_row(lab, it):
                v = _int(it[0])
                if v is not None:
                    return v
    return None


# ---------------------------------------------------------------- 角色强化页：哪个页签都有的那几样
def header(items: list[Item]) -> dict[str, Any]:
    """左下角那一栏的好感度、品级、等级、战力，和名字横条上的本名。"""
    base = next((t for t, (x, y, _w, _h), _s in items if 200 <= x <= 480 and 88 <= y <= 110 and not t.startswith("品级")), "")
    return {"base": base,
            "love": number_after(items, "好感度", 300, 420, 480, 560),
            "rank": number_after(items, "品级", 415, 600, 480, 560),        # 2026-12-30 新客户端：数字在 x≈434（以前在 x≈545）
            "level": number_after(items, "等级", 300, 420, 530, 600),
            "power": number_after(items, "战力", 270, 420, 560, 640)}


def selected_tab(norm: np.ndarray | None) -> str | None:
    """看颜色认右边面板开的是哪个页签：开着的那个底色是蓝的，别的是浅灰。拿不准（盖着东西、画面暗）返回 None。"""
    import cv2

    if norm is None or norm.ndim != 3 or norm.shape[:2] != (720, 1280):
        return None
    sat = {}
    for k, (x, y, w, h) in TAB_BOX.items():
        sat[k] = float(cv2.cvtColor(np.ascontiguousarray(norm[y + 4:y + h - 4, x + 4:x + w - 4]), cv2.COLOR_BGR2HSV)[..., 1].mean())
    best = max(sat, key=sat.get)
    return best if sat[best] >= TAB_ON_SAT and all(v <= TAB_OFF_SAT for k, v in sat.items() if k != best) else None


def which_tab(items: list[Item], norm: np.ndarray | None = None) -> str | None:
    """现在右边面板开的是哪个页签（看面板里特有的字；字认不出时给了 norm 再看页签那一排哪个是蓝的）。认不出返回 None。
    2026-12-06：装备页签以前只认「一键装备」，六格都穿满的角色这个按钮变成「品级提升」，认不出来、装备一直没读成（品级 38 的一串角色）。"""
    text = " ".join(t for t, (x, y, _w, _h), _s in items if x >= PANEL_X - 30 and 130 <= y <= 640)
    left = " ".join(t for t, (x, _y, _w, _h), _s in items if x < PANEL_X - 30)
    if "记忆碎片" in text:
        return "star"
    if "强化Lv上限" in text.replace(" ", "") or "专用装备" in text:
        return "ue"
    if "消耗玛那" in text:
        return "skill"
    if "未装备特别装备" in text or ("通常" in text and "团队战" in text):
        return "ex"
    if any(w in left for w in EQUIP_TAB_WORDS):
        return "equip"
    return selected_tab(norm)


# ---------------------------------------------------------------- 才能开花
def star_tab(items: list[Item]) -> dict[str, Any]:
    """{"name": 全名（带版本，读不到是空串）, "max": 是不是写着已经开花到最高星, "unlock6": 是不是六星解放的配置界面}。
    unlock6（2026-12-06 排查包 184520，纺希、伊莉亚这些）：能开六星、还没开的角色，这一页是六星解放的配置界面——人物站在中间、
    周围三个放材料的格子，底下「一键配置」，右边「配置奖励」「配置」，人物脚下没有那排星星（一颗也数不出来）。
    要先到五星才会出现这个界面，所以就是五星。普通的才能开花页上没有「配置」两个字；「一键配置」常读成「健配置」，只认「配置」。"""
    name = ""
    for t, (x, y, _w, _h), _s in items:
        m = re.match(r"(.+?)的(?:纯净)?记忆碎片$", t)       # 能开六星的角色这一页写的是「××的纯净记忆碎片」
        if m and x >= PANEL_X and y <= 220:
            name = m.group(1)
            break
    text = "".join(t for t, (x, _y, _w, _h), _s in items if x >= PANEL_X)
    unlock6 = any("配置" in t for t, _b, _s in items)
    return {"name": name, "max": "最高" in text and "级" in text and "才能开花至" in text, "unlock6": unlock6}


def count_big_stars(norm: np.ndarray) -> int:
    """才能开花页人物脚下那一排亮着的大星星有几颗。黄的按从最左到最右盖了多宽来数；
    能开到六星的角色是另一种排法：五颗黄的后面跟一颗粉红的（第六星），粉红的那颗亮着就再加一。"""
    x, y, w, h = STAR_ROW
    p = norm[y:y + h, x:x + w].astype(np.int16)
    yellow = (p[..., 2] > 200) & (p[..., 1] > 150) & (p[..., 0] < 130) & (p[..., 2] - p[..., 0] > 90)
    xs = np.where(yellow.sum(axis=0) >= 6)[0]
    if not len(xs):
        return 0
    n = int(round(float(xs.max() - xs.min() + 1) / STAR_STEP))
    x6 = x + int(xs.max()) + 3
    q = norm[y:y + h, x6:x6 + 50].astype(np.int16)
    pink = (q[..., 2] > 235) & (q[..., 1] > 120) & (q[..., 1] < 190) & (q[..., 0] > 195) & (q[..., 2] - q[..., 1] > 60)
    return n + (1 if int(pink.sum()) >= PINK_STAR else 0)


# ---------------------------------------------------------------- 专用装备
# 专用装备页上写着这些字 = 这个角色现在没有专武（国服还没出 / 还没做出来 / 没装上）→ 等级记 0。
# 「此专用装备1预定今后登场。」是真机上见到的（2026-12-02，国服还没有专武的角色）；其余几个是照游戏里的说法预备的。
UE_NONE_WORDS = ("今后登场", "未装备", "未解放", "没有专用装备", "未持有", "尚未")


def ue_icon_grey(norm: np.ndarray | None) -> bool | None:
    """专用装备页右边那个大图标是不是灰的。灰的 = 这个角色还没装专武；装了的，图标底下「等级370」那个位置写着它的等级。
    图不对（没给、尺寸不对）返回 None。"""
    import cv2

    x, y, w, h = UE_ICON
    if norm is None or norm.ndim != 3 or norm.shape[0] < y + h or norm.shape[1] < x + w:
        return None
    hsv = cv2.cvtColor(np.ascontiguousarray(norm[y:y + h, x:x + w]), cv2.COLOR_BGR2HSV)
    return float(hsv[..., 1].mean()) < UE_GREY


# ---------------------------------------------------------------- 游戏的讲解对话框
# 2026-12-06 一位玩家：账号第一次碰到「才能开花」时游戏出了讲解（可可萝：「这个角色好像可以进行才能开花了。下面请让我对才能开花进行说明。」），
# 一大块白框盖在角色强化页底下，名字横条认不出来，扫描停了。讲解要玩家自己点（有的讲解要点强化之类的按钮，扫描不替他点）。
TUTORIAL_BOX = (260, 575, 780, 70)        # 对话框里面一块（1280×720）：讲解时几乎全是白的（那张真机截图 0.80）；角色强化页上真机 35 张最多 0.48
TUTORIAL_WHITE = 0.65                     # 白的比例到这个才可能是讲解，再看字
TUTORIAL_LINES = (215, 345, 560, 650)     # 讲解的那几行字：左边在 x 215～345、中心 y 在 560～650（说话人的名牌在它们上面一点）


def tutorial_like(norm: np.ndarray | None) -> bool:
    """画面底下是不是一大块白框（像游戏的讲解对话框）。只看颜色，很快：每张截图都可以先看它，像了再读字核对（tutorial）。"""
    import cv2

    x, y, w, h = TUTORIAL_BOX
    if norm is None or norm.ndim != 3 or norm.shape[0] < y + h or norm.shape[1] < x + w:
        return False
    hsv = cv2.cvtColor(np.ascontiguousarray(norm[y:y + h, x:x + w]), cv2.COLOR_BGR2HSV)
    return float(((hsv[..., 2] >= 225) & (hsv[..., 1] <= 40)).mean()) >= TUTORIAL_WHITE


def tutorial(norm: np.ndarray | None, items: list[Item]) -> str:
    """画面上是游戏的讲解对话框的话，返回框里写的话（不是返回空串）：底下一大块白框，框里左边有一两行字。"""
    if not tutorial_like(norm):
        return ""
    x0, x1, y0, y1 = TUTORIAL_LINES
    lines = sorted((it for it in items if x0 <= it[1][0] <= x1 and y0 <= it[1][1] + it[1][3] / 2 <= y1 and len(it[0]) >= 6),
                   key=lambda it: it[1][1])
    return "".join(it[0] for it in lines)


def says_max(text: str) -> bool:
    """「等级MAX」（2026-12-30 新客户端：专武强化到上限时图标上不再写「等级370」，改写「等级MAX」）。
    「等」「级」之一后面跟着的字里没有数字、M A X 三个字母认出两个以上就算（X 常读成 x、×，A 读成 4 的不算——有数字就不认）。"""
    flat = re.sub(r"[\s.,。·:：]", "", text or "").upper()
    at = max(flat.rfind(c) for c in UE_LABEL_ANCHORS)
    tail = flat[at + 1:] if at >= 0 else ""
    return 2 <= len(tail) <= 4 and not re.search(r"\d", tail) and len(set(tail) & set("MAX×")) >= 2


def ue_cap(items: list[Item]) -> int | None:
    """右上角「强化Lv上限 370」里的 370；整屏读字里没有返回 None。"""
    for t, (x, y, _w, _h), _s in items:
        m = re.search(r"Lv上限(\d{1,3})$", t.replace(" ", ""), re.I)
        if m and x >= PANEL_X and y <= 220 and 1 <= int(m.group(1)) <= 400:
            return int(m.group(1))
    return None


def ue_cap_label(img: np.ndarray | None) -> int | None:
    """把右上角「强化Lv上限 370」那一条单独裁下来读（整屏读字没读出来时）。要读到「限」，后面全是数字。"""
    from longniang_pcr.ops import ocr

    if img is None or not ocr.available():
        return None
    for zoom in (2.0, 3.0):
        m = re.search(r"限(\d{1,3})$", re.sub(r"[\s.,。·:：]", "", ocr.read_region(img, UE_CAP_BOX, zoom=zoom) or ""))
        if m and 1 <= int(m.group(1)) <= 400:
            return int(m.group(1))
    return None


def ue_tab(items: list[Item], norm: np.ndarray | None = None, img: np.ndarray | None = None) -> dict[str, Any]:
    """{"name": 专武名, "level": 等级（没读到 None）, "cap": 强化上限, "none": 这一页写着没有 / 没装}。
    等级没读出来时：页面上写着「今后登场」这类字，或者图标是灰的（给了 norm 才看），都算没装（none，等级记 0，带 "grey" 的是看图标定的）；
    底下是「获取方法」「装备」两个按钮、写着「可使用专用装备辉光球」的，是专武做出来了还没装（"off"，2026-12-06 排查包 114909：
    右边的大图标是彩色的预览、左上的小图标才是灰的，以前当成「没读出来」）。
    底下有「强化」这几个按钮的是装了专武的页面，图标再淡也不算没装（颜色淡的专武图标不会被当成灰的）；
    这种页面上整屏读字没读出「等级370」（字压在图标的画上，有的图标会把字搅乱），给了 img 就把那一条单独裁下来、去掉画再读（"label"）。
    2026-12-30 新客户端：强化到上限的写「等级MAX」，等级就是右上角「强化Lv上限」后面的数。"""
    panel = [it for it in items if it[1][0] >= PANEL_X and 130 <= it[1][1] <= 640]
    out: dict[str, Any] = {"name": "", "level": None, "cap": None, "none": False}
    text = "".join(t for t, _b, _s in panel)
    big_max = any(says_max(t) and y <= 330 for t, (_x, y, _w, _h), _s in panel)
    top = big_max or small_says_max(items) or UE_TOP_TEXT in text.replace(" ", "")      # 图标上写着「等级MAX」，或者底下写着已经强化到上限
    if top:
        out["cap"] = ue_cap(items) or ue_cap_label(img)
    for t, (x, y, _w, _h), _s in panel:
        flat = t.replace(" ", "")
        m = re.match(r"强化Lv上限(\d+)$", flat)
        if m:
            out["cap"] = int(m.group(1))
            continue
        m = re.match(r"等级(\d+)$", flat)
        if m and y <= 330 and out["level"] is None:
            out["level"] = int(m.group(1))
            continue
        if y <= 180 and x <= 1000 and not out["name"] and not flat.startswith("强化"):
            out["name"] = t
    if out["level"] is None:                     # 「等级」和数字读成了两段：同一行、紧挨在右边的那个整数
        for lab in panel:
            if lab[0].replace(" ", "") != "等级" or lab[1][1] > 330:
                continue
            v = next((_int(it[0]) for it in panel if it is not lab and _same_row(lab, it, 12)
                      and 0 <= it[1][0] - (lab[1][0] + lab[1][2]) <= 40 and _int(it[0]) is not None), None)
            if v is not None and 0 <= v <= 400:
                out["level"] = v
                break
    if out["level"] is not None and out["cap"] is not None and out["level"] > out["cap"]:
        out["level"] = None                      # 比强化上限还高：读错了（多半是图标的画混进了数字），重读
    if out["level"] is None and big_max:
        out["level"] = out["cap"]                # 「等级MAX」= 强化上限（上限也没读出来就还是 None）
    small_lv = _small_item_level(items, out["cap"])
    tried = False
    if out["level"] is None and small_lv is not None:
        out["level"], out["label"] = small_lv, "左上小图标·整屏读字"      # 大图标那条没读出来，小图标那条（白底板上）读出来了
    elif out["level"] is not None and small_lv is not None and small_lv != out["level"]:
        # 整屏读字两处读得不一样（多半是大图标的画把字搅乱了）：两条都单独裁下来重读；还定不下来就记没读出来
        out["conflict"] = [out["level"], small_lv]
        got = ue_level_label(img, norm, out["cap"]) if img is not None else None
        tried = True
        out["level"] = None
        if got is not None:
            out["level"], out["label"] = got
    if out["level"] is None and top and out["cap"] is not None:
        out["level"], out["label"] = out["cap"], "写着已经强化到上限"
    out["none"] = out["level"] is None and any(k in text for k in UE_NONE_WORDS)
    bottom = {it[0].replace(" ", "") for it in panel if 530 <= it[1][1] <= 600}
    on = bool(bottom & set(UE_ON_BUTTONS))
    off = not on and (("获取方法" in bottom and "装备" in bottom) or any(w in text for w in UE_OFF_WORDS))
    if out["level"] is None and not out["none"] and off:
        out["none"], out["off"] = True, True
    if out["level"] is None and not out["none"] and not on and ue_icon_grey(norm):
        out["none"], out["grey"] = True, True
    if out["level"] is None and not out["none"] and img is not None and not tried:
        got = ue_level_label(img, norm, out["cap"])
        if got is not None:
            out["level"], out["label"] = got
    return out


def ue_layout(norm: np.ndarray | None) -> str | None:
    """左上角专武图标的排法：「one」一把（图标在正中）、「two」两把（并排，左边专武 1、右边专武 2）；看不出来 None。
    看的是图标框左右那两条竖边在哪（真机六张：竖边那一列横向亮度变化 370～640，背景 22～80），不靠读字——
    以前靠读专武 1 小图标上的「等级370」认两把，这几个字读不出来就把专武 2 当成没有。"""
    import cv2

    if norm is None or norm.ndim != 3 or norm.shape[:2] != (720, 1280):
        return None
    g = cv2.cvtColor(np.ascontiguousarray(norm[UE_FRAME_ROWS[0]:UE_FRAME_ROWS[1], 140:540]), cv2.COLOR_BGR2GRAY).astype(np.float32)
    col = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=0)
    edge = lambda a, b: float(col[a - 140:b - 140].max())        # noqa: E731
    (l2, r2), (l1, r1) = UE_FRAME_X["two"], UE_FRAME_X["one"]
    if edge(*l2) >= UE_FRAME_EDGE and edge(*r2) >= UE_FRAME_EDGE:
        return "two"
    if edge(*l1) >= UE_FRAME_EDGE and edge(*r1) >= UE_FRAME_EDGE and edge(*l2) < UE_FRAME_EDGE * 0.6 and edge(*r2) < UE_FRAME_EDGE * 0.6:
        return "one"
    return None


def label_level(text: str, cap: int | None = None) -> int | None:
    """单独裁下来读的「等级370」→ 370。要读到「等」或「级」（「等级」前面多读出一两个乱字不要紧，两个字读错一个也不要紧），
    它后面到末尾得全是数字（「370|」「37Z0」这种不认，换下一种读法）；要在 1～强化上限（没读到上限按 400）之间。
    只有数字没有「等级」的不认：没装专武的图标上，画里的花纹会读出「2」「3」这种数。「等级MAX」就是强化上限。"""
    if says_max(text):
        return cap
    flat = re.sub(r"[\s.,。·:：]", "", text or "")
    at = max(flat.rfind(c) for c in UE_LABEL_ANCHORS)
    if at < 0:
        return None
    m = re.fullmatch(r"(\d{1,3})", flat[at + 1:])
    if not m:
        return None
    v = int(m.group(1))
    return v if 1 <= v <= (cap or 400) else None


def _label_row_ok(row: dict[str, Any]) -> bool:
    """单独裁下来的那一条里，找到的一行字像不像「等级370」：靠右对齐、够宽（两个汉字加至少一个数字）、高度占这一条的一半以上、
    笔画够密（真机 32 次：0.19～0.28；没装专武的图标上画的描边 0.04～0.07）、有三块以上一行高的笔画（真机 4～6 块，画的描边 0～1 块）。"""
    x0, y0, x1, y1 = row["box"]
    h, w = row["shape"]
    th = y1 - y0
    return (th >= 0.45 * h and (x1 - x0) >= 2.2 * th and x1 >= 0.86 * w
            and row.get("dens", 1.0) >= 0.12 and row.get("glyphs", 9) >= 3)


def _label_votes(img: np.ndarray, box: tuple[int, int, int, int], cap: int | None, votes: dict[int, int],
                 stop: int | None = None) -> bool:
    """这一条「等级370」的几种读法各读一遍，读到的数记进 votes（{等级: 几种读法读成它}）；有一个数够了 stop 票、
    别的数一票都没有，就不往下读了。这一条上没有像「等级370」的一行字（没装专武、画太花）一种都不读，返回 False。"""
    from longniang_pcr.ops import ocr

    rows = ocr.line_images(ocr.cut(img, box), "halo")
    if not rows or not _label_row_ok(rows[0]):
        return False
    for _how, text in ocr.label_reads(img, box, ink="halo", need_rows=True):
        v = label_level(text, cap)
        if v is not None:
            votes[v] = votes.get(v, 0) + 1
            if stop and votes[v] >= stop and len(votes) == 1:
                break
    return True


def ue_level_label(img: np.ndarray, norm: np.ndarray | None = None, cap: int | None = None) -> tuple[int, str] | None:
    """把「等级370」单独裁下来读：右边大图标上的那条（字压在画上，去掉画再读）和左上小图标上的那条（有两把专武时是专武 1 那个），
    每条几种读法都读一遍，票合起来：最多的那个数至少两票、而且比第二多出 UE_LABEL_LEAD 票才收——
    说得不一样就宁可记「没读出来」，不记一个错的数。（真机截图上两处各有读不好的时候：大图标的字被画搅过，小图标的字小；
    模拟里大图标三种读法一致也错过一次——所以一处读成什么都不单独算数。这一步只在整屏读字没读出、或者两处读得不一样时才走，多读几下不费事。）
    用 ocr.label_reads（ink="halo"）：只留挨着白边的深灰笔画、按一行字放大，几种读法轮着来。返回（等级, 怎么定的）。"""
    big: dict[int, int] = {}
    _label_votes(img, UE_LABEL_BOX, cap, big)
    votes = dict(big)
    layout = ue_layout(norm)
    if layout in UE_SMALL_LABEL:
        _label_votes(img, UE_SMALL_LABEL[layout], cap, votes)
    if not votes:
        return None
    ranked = sorted(votes.values(), reverse=True)
    v = max(votes, key=lambda k: votes[k])
    if ranked[0] < 2 or (len(ranked) > 1 and ranked[0] - ranked[1] < UE_LABEL_LEAD):
        return None
    where = "右边大图标和左上小图标对上了" if big.get(v) and votes[v] > big[v] else ("右边大图标" if big.get(v) else "左上小图标")
    return v, f"{where}（{votes[v]} 种读法一致）"


def small_says_max(items: list[Item]) -> bool:
    """左上小图标上写的是不是「等级MAX」。"""
    x0, x1, y0, y1 = UE_SMALL_ITEM
    return any(says_max(t) and x0 <= x <= x1 and y0 <= y <= y1 for t, (x, y, _w, _h), _s in items)


def _small_item_level(items: list[Item], cap: int | None = None) -> int | None:
    """整屏读字里左上小图标那条「等级370」读成了多少（读不到 None）；「等级MAX」就是强化上限。"""
    x0, x1, y0, y1 = UE_SMALL_ITEM
    if cap is not None and small_says_max(items):
        return cap
    for t, (x, y, _w, _h), _s in items:
        m = re.match(r"等级(\d{1,3})$", t.replace(" ", ""))
        if m and x0 <= x <= x1 and y0 <= y <= y1:
            v = int(m.group(1))
            if 1 <= v <= (cap or 400):
                return v
    return None


# ---------------------------------------------------------------- 技能强化
def skill_tab(items: list[Item]) -> dict[str, int]:
    """这一屏上看得见的技能等级：{"UB" / "技能1" / "技能2" / "EX": 等级}。
    每个技能一块：右上角写着是哪一种（连结爆发 / 技能 / 固有技能），下面一行「等级  371」。「技能」第几个按从上到下数；
    名单往下拖过以后第一块可能是技能 2——所以只有这一屏上同时看得见「连结爆发」那一块时，「技能」才编号。"""
    panel = [it for it in items if it[1][0] >= PANEL_X and 130 <= it[1][1] <= 640]
    blocks: list[tuple[int, str, int]] = []
    for lab in panel:
        if lab[0] != "等级" or not (740 <= lab[1][0] <= 810):
            continue
        val = next((_int(it[0]) for it in panel if 950 <= it[1][0] <= 1070 and _same_row(lab, it, 10) and _int(it[0]) is not None), None)
        kind = next((it[0] for it in sorted(panel, key=lambda i: -i[1][1])
                     if it[1][0] >= 1060 and 18 <= lab[1][1] - it[1][1] <= 60 and it[0] in ("连结爆发", "技能", "固有技能")), None)
        if val is not None and kind:
            blocks.append((lab[1][1], kind, val))
    blocks.sort()
    out: dict[str, int] = {}
    has_ub = any(k == "连结爆发" for _y, k, _v in blocks)
    n = 0
    for _y, kind, val in blocks:
        if kind == "连结爆发":
            out.setdefault("UB", val)
        elif kind == "固有技能":
            out.setdefault("EX", val)
        elif has_ub:
            n += 1
            if n <= 2:
                out[f"技能{n}"] = val
    return out


# ---------------------------------------------------------------- 装备
def _slot_stars(norm: np.ndarray, cx: int, cy: int) -> int | None:
    """一个图标格子底下那排小星星亮了几颗（0–5）；格子中间几乎没有颜色（「？」未开放 / 没穿 / 没有）返回 None。
    星星从图标左下角排起、一颗挨一颗：从最左边那颗往右数连着的黄色有多宽（图标右下角有的还带个黄色的小花，不能算进去）。"""
    import cv2

    core = cv2.cvtColor(np.ascontiguousarray(norm[cy - 30:cy + 20, cx - 30:cx + 30]), cv2.COLOR_BGR2HSV)
    if float(core[..., 1].mean()) < EQUIP_GREY:
        return None
    band = norm[cy + 28:cy + 48, cx - 48:cx + 48].astype(np.int16)
    yellow = (band[..., 2] > 190) & (band[..., 1] > 140) & (band[..., 0] < 140) & (band[..., 2] - band[..., 0] > 80)
    cols = yellow.sum(axis=0) >= 3
    start = 48 + EQUIP_STAR_LEFT
    if not cols[start - 3:start + 8].any():
        return 0
    end, gap = start, 0
    for x in range(start, len(cols)):
        if cols[x]:
            end, gap = x, 0
        else:
            gap += 1
            if gap > 4:
                break
    return max(0, min(5, int(round((end - start + 1) / EQUIP_STAR_STEP))))


def equip_slots(norm: np.ndarray) -> list[int | None]:
    """装备页六个格子：穿着的是强化星数（0–5），没有装备（「？」未开放 / 没穿）是 None。"""
    return [_slot_stars(norm, cx, cy) for cx, cy in EQUIP_SLOTS]


def ue2_level(norm: np.ndarray, items: list[Item]) -> int | None:
    """专用装备页：专武 2 的等级（图标底下的星数，0–5）；没有专武 2（左上只有一个图标）返回 None，有那个格子但是灰的返回 -1。
    有两把专武的角色，左上角是并排两个图标：专武 1 在左（下面写着「等级370」，x≈200），专武 2 在右。只有一把时图标在正中间。
    两把还是一把先看图（ue_layout：图标框的竖边在哪），看不出来才照以前看专武 1 小图标上读没读到「等级370」。"""
    layout = ue_layout(norm)
    two = layout == "two" if layout is not None else \
        any(re.match(r"等级\d+$", t.replace(" ", "")) and x <= UE_TWO_LABEL_X and 150 <= y <= 200 for t, (x, y, _w, _h), _s in items)
    if not two:
        return None
    got = _slot_stars(norm, *UE2_SLOT)
    return -1 if got is None else got


# ---------------------------------------------------------------- 公主骑士强化
def knight_page(items: list[Item]) -> str | None:
    """「公主骑士强化」现在开的是哪个页签：level / tree / master / role / detail（强化详情对话框）。不是这个页面返回 None。"""
    text = " ".join(t for t, _b, _s in items)
    if "公主骑士强化" not in text and "公主骑士" not in text:
        return None
    if "的强化详情" in text:
        return "detail"
    if "精通扭蛋" in text or "批量强化" in text or re.search(r"Lv\d", text):      # 「职能精通」四个字每一页的页签上都有，不能拿它认
        return "role"
    if re.search(r"\d+/1000", text) or "属性攻击力" in text:
        return "level"
    if "强化数" in text or knight_masters(items) is not None:     # 2026-12-30 新客户端：大师技能页右上角多了一行「强化数:112/126」
        return "master"
    if re.search(r"(?<!\d)\d/\d(?!\d)", text):
        return "tree"
    return "master"


def knight_masters(items: list[Item]) -> tuple[int, int] | None:
    """「大师技能」页右上角的「强化数:112/126」（2026-12-30 新客户端才有）：（点了几个, 一共几个）。没有这一行返回 None。
    和属性技能树上的「5/5」「6/6」不会混：那些斜杠后面只有一位数；属性等级页的「1000/1000」也不会（斜杠后面四位）。"""
    for t, (x, y, _w, _h), _s in items:
        m = re.search(r"(?<!\d)(\d{1,3})/(\d{2,3})$", t.replace(" ", ""))
        if m and x >= 800 and 130 <= y <= 250 and int(m.group(1)) <= int(m.group(2)):
            return int(m.group(1)), int(m.group(2))
    return None


def knight_levels(items: list[Item]) -> dict[str, int] | None:
    """属性等级那一页：五个「1000/1000」从左到右是火水风光暗。读不全返回 None。"""
    got = sorted((x, int(m.group(1))) for t, (x, y, _w, _h), _s in items
                 if 200 <= y <= 290 and (m := re.match(r"(\d{1,4})/\d{3,4}$", t.replace(" ", ""))))
    if len(got) != 5:
        return None
    return {e: lv for e, (_x, lv) in zip(KNIGHT_ELEMENTS, got)}


def knight_tree(items: list[Item]) -> dict[str, Any] | None:
    """属性技能那一页：{"page": 现在第几页, "pages": 一共几页, "full": 看得见的节点是不是都满级}。读不到页码返回 None。"""
    page = next(((int(m.group(1)), int(m.group(2))) for t, (x, y, _w, _h), _s in items
                 if x <= 520 and y >= 540 and (m := re.match(r"(\d)/(\d)$", t.replace(" ", "")))), None)
    if page is None:
        return None
    nodes = [(int(m.group(1)), int(m.group(2))) for t, (x, y, _w, _h), _s in items
             if not (x <= 520 and y >= 540) and (m := re.match(r"(\d)/(\d)$", t.replace(" ", "")))]
    return {"page": page[0], "pages": page[1], "full": bool(nodes) and all(a == b for a, b in nodes)}


def knight_detail(items: list[Item]) -> tuple[str | None, dict[str, float]]:
    """「强化详情」对话框：（这一页是哪个属性, {项目: 数}）。「40%提升」→ 40，「2提升」→ 2，「20000提升」→ 20000。"""
    element = next((m.group(1) for t, _b, _s in items if (m := re.match(r"([火水风光暗])属性的强化详情", t))), None)
    rows: dict[str, float] = {}
    for lab in items:
        if lab[0] not in DETAIL_LABELS:
            continue
        for it in items:
            m = re.match(r"([\d.]+)%?提升$", it[0].replace(" ", ""))
            if m and it[1][0] > lab[1][0] + 200 and _same_row(lab, it, 12):
                rows[lab[0]] = float(m.group(1))
                break
    return element, rows


def knight_role(items: list[Item]) -> dict[str, int] | None:
    """职能精通那一页（当前选中的那个职能）：{"槽位等级": 四个槽里最低的等级, "强化": 写着已经到最高就是 5，否则 0}。"""
    levels = [int(m.group(1)) for t, _b, _s in items if (m := re.match(r"Lv(\d)$", t.replace(" ", "")))]
    if not levels:
        return None
    text = "".join(t for t, _b, _s in items)
    return {"槽位等级": min(levels), "强化": 5 if "强化阶段已达到最高" in text else 0}


ROLE_NAMES = ("攻击型", "破防型", "增益型", "减益型", "强化型", "治疗型", "坦克型", "干扰型")   # 职能精通上面那一排页签的顺序 = 职能编号 1～8
ROLE_TABS = (449, 553, 658, 762, 867, 970, 1075, 1179)    # 职能精通那一排职能页签的中心 x（y 都是 ROLE_TAB_Y）；2026-12-04 真机量的
ROLE_TAB_Y = 172
ROLE_SLOTS = ((506, 333), (650, 333), (506, 466), (650, 466))   # 四个槽的中心：左上、右上、左下、右下 = 槽 1～4
ROLE_STARS = (820, 309, 16, 17)                          # 右边大图标底下那排星：第一颗的左上角、一颗多宽、多高（五颗挨着）
ROLE_STAGE_MAX = 5                                       # 职能精通一个槽的强化阶段最高 5（五颗星）


def missions_page(items: list[Item]) -> bool:
    """「强化任务」（公主骑士强化右上角的「任务」点进去）。"""
    return any(t.replace(" ", "") == "强化任务" and b[1] < 80 for t, b, _s in items)


def knight_missions(items: list[Item]) -> int | None:
    """「强化任务」上「大师技能」那一条的「情况 a/b」→ a：现在点了几个大师技能节点（2026-12-04 用户说的读法）。
    好几条大师技能任务都看得见时取最大的；一条都没读到返回 None。"""
    best = None
    for tag in items:
        if tag[0].replace(" ", "") != "大师技能":
            continue
        tx, ty = tag[1][0], tag[1][1]
        for t, (x, y, _w, _h), _s in items:
            m = re.match(r"^(\d{1,4})/(\d{1,4})$", t.replace(" ", ""))
            if m and ty + 15 <= y <= ty + 80 and tx - 60 <= x <= tx + 320 and int(m.group(1)) <= int(m.group(2)):
                best = int(m.group(1)) if best is None else max(best, int(m.group(1)))
    return best


def role_name(items: list[Item]) -> str | None:
    """职能精通：现在显示的是哪个职能（左边那块上面写的「攻击型」这些字）。"""
    for t, (x, y, _w, _h), _s in items:
        s = t.replace(" ", "")
        if s in ROLE_NAMES and 480 <= x <= 680 and 190 <= y <= 260:
            return s
    return None


def role_panel(items: list[Item]) -> dict[str, Any] | None:
    """职能精通右边的说明（点中的那个槽）：{"职能", "名字", "等级", "满"}。「满」= 写着「该精通的强化阶段已达到最高」。"""
    heads = [it for it in items if it[1][0] >= 860 and it[1][1] <= 250 and re.search(r"[【\[]", it[0])]
    for head in heads:                                   # 标题有时被读成两段（「【攻击型】普通攻击强化」+「LV5」）：同一行的拼起来再认
        row = sorted((it for it in items if it[1][0] >= head[1][0] - 5 and abs(it[1][1] - head[1][1]) <= 12), key=lambda it: it[1][0])
        text = "".join(it[0] for it in row).replace(" ", "")
        m = re.search(r"[【\[]([^】\]]+)[】\]](.+?)[Ll][Vv]\.?(\d)", text)
        if m:
            return {"职能": m.group(1), "名字": m.group(2), "等级": int(m.group(3)),
                    "满": any("强化阶段已达到最高" in s for s, _b, _c in items)}
    return None


def role_stars(norm: np.ndarray) -> int:
    """右边大图标底下亮了几颗星（强化阶段 0～5）：金色的星算亮。"""
    x0, y0, w, h = ROLE_STARS
    lit = 0
    for i in range(5):
        cell = norm[y0:y0 + h, x0 + i * w:x0 + (i + 1) * w].astype(np.int16)
        if cell.size == 0:
            break
        b, g, r = cell[:, :, 0], cell[:, :, 1], cell[:, :, 2]
        gold = (r > 200) & (g > 150) & (b < 120) & (r - b > 100)
        if float(gold.mean()) > 0.18:
            lit += 1
    return lit


def tree_page(items: list[Item]) -> tuple[int, int] | None:
    """属性技能左下角的页码「5/6」→ (5, 6)。"""
    for t, (x, y, _w, _h), _s in items:
        m = re.match(r"^(\d)/(\d)$", t.replace(" ", ""))
        if m and x <= 520 and y >= 540:
            return int(m.group(1)), int(m.group(2))
    return None


def tree_labels(items: list[Item]) -> list[tuple[int, int, int, int]]:
    """属性技能树上看得见的节点等级「a/b」：[(a, b, x, y)]。读歪了的（a 比 b 大、b 不在 1～5）不要。"""
    out = []
    for t, (x, y, w, h), _s in items:
        if x <= 520 and y >= 540:                          # 左下角的页码
            continue
        m = re.match(r"^(\d)/(\d)$", t.replace(" ", ""))
        if m and 380 <= x <= 1250 and 120 <= y <= 640:
            a, b = int(m.group(1)), int(m.group(2))
            if 1 <= b <= 5 and a <= b:
                out.append((a, b, x + w // 2, y + h // 2))
    return out


def find_text(items: list[Item], text: str, x0: int = 0, y0: int = 0, x1: int = 1280, y1: int = 720) -> Item | None:
    """一字不差写着 text、左上角落在这个范围里的那一条（点页签、点「强化详情」都靠它：读到了字才点，不按死坐标点）。"""
    return next((it for it in items if it[0] == text and x0 <= it[1][0] <= x1 and y0 <= it[1][1] <= y1), None)
