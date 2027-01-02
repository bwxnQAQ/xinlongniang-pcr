"""认头像：卡片上的头像 → 角色编号。编号和名字跟判断模块的数据库走，认出谁就能直接拿编号去问。

头像库 data/faces.json 按编号存每个角色的几张指纹：seen 是黎明界里、扫描时见过并且对上了名字的，icon 是从角色头像原图（资料站）算出来的。
两份：data/faces.json 随工具带，每次国服更新由开发时的 tools/update_faces.py 补上新角色的原图；data/learned/faces.json 是这台电脑上边用边学的。
读的时候两份合起来（2026-12-31 用户定的）：随工具带的原图为准；自己学到的照样留着，游戏更新了、工具还没更新时当保险。
国服比日服晚一年，国服还没出的角色也提前收着原图：玩家电脑上的国服数据库里还没有她就先不认（limit），数据库一更新自己启用，不用等工具出新版。
指纹的算法在 vision/cards.py 的 fingerprint。宁可不认，不要认错：相似度不到 SAME、或者卡片上的职能 / 属性和记的对不上，都当不认识。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np

VERSION = 1
SAME = 0.85                  # 相似度到这个数算同一张头像（录制里同一个角色 ≥0.93，不同角色 ≤0.80）
MAX_SEEN = 8                 # 一个角色最多存几张见过的指纹（换过头像的几种样子、大小头像之间的细微差别）
FP_SHAPE = (16, 17, 3)


def encode(fp: np.ndarray) -> str:
    return base64.b64encode(np.clip(np.round(fp * 127 * 8), -127, 127).astype(np.int8).tobytes()).decode("ascii")


def decode(text: str) -> np.ndarray | None:
    try:
        a = np.frombuffer(base64.b64decode(text), dtype=np.int8).astype(np.float32).reshape(FP_SHAPE)
    except ValueError:
        return None
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-3 else None


# 角色强化页左下角的头像上会斜着盖一条「同步强化可能」的橙色带子，正好压在左上角（2027-01-01 一位玩家：本人只有 0.74～0.9，过不了 SAME）。
# 盖着的时候把这个角抹掉再比：19 张真机截图本人最低 0.991，第二像的最高 0.815
CORNER = 0.75                # (行+0.5)/16 + (列+0.5)/17 小于它的格子不看（剩 71%）
SAME_CORNER = 0.9            # 抹掉角以后到这个数算同一张头像
_rows, _cols = np.mgrid[0:FP_SHAPE[0], 0:FP_SHAPE[1]]
_KEEP = (((_rows + 0.5) / FP_SHAPE[0] + (_cols + 0.5) / FP_SHAPE[1]) >= CORNER).astype(np.float32)[..., None]


def cut_corner(fps: np.ndarray) -> np.ndarray:
    """一摞指纹（最后三维是 16×17×3）抹掉左上角，剩下的重新去掉平均、归一。"""
    x = np.asarray(fps, np.float32) * _KEEP
    x = x - x.sum(axis=(-3, -2), keepdims=True) / float(_KEEP.sum()) * _KEEP
    n = np.sqrt((x * x).sum(axis=(-3, -2, -1), keepdims=True))
    return x / np.maximum(n, 1e-6)


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float((a * b).sum())


class FaceBook:
    def __init__(self, path: Path | None = None, seed: Path | None = None):
        """path：读写的那一份（边打边学的存这里）。seed：随工具带的那一份；path 还不在时整个用它，在的时候合进来（_refresh）。"""
        self.path = Path(path) if path else None
        self.faces: dict[int, dict[str, Any]] = {}      # 编号 → {"seen": [指纹], "icon": [指纹], "role": …, "attr": …}
        self.hidden: set[int] = set()                   # 提前收着、先不认的人（limit）
        self.dirty = False
        shipped = seed is not None and Path(seed).is_file()
        if self.path is not None and self.path.is_file():
            self._load(self.path)
            if shipped:
                self._refresh(FaceBook(None, seed=seed).faces)
        elif shipped:
            self._load(Path(seed))

    def _load(self, path: Path) -> None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return                                       # 文件坏了：当成空的头像库，认不出的卡不上场
        for key, e in (raw.get("faces") or {}).items():
            fps = {k: [fp for fp in (decode(t) for t in e.get(k) or []) if fp is not None] for k in ("seen", "icon")}
            if fps["seen"] or fps["icon"]:
                self.faces[int(key)] = dict(fps, role=e.get("role"), attr=e.get("attr"))

    def _refresh(self, shipped: dict[int, dict[str, Any]]) -> None:
        """把随工具带的那一份合进自己学到的这一份。以前自己这份在就只读自己的：工具更新带来的新头像，老玩家一个也拿不到（2026-12-31 查出来的）。
        - 原图、职能、属性以随工具带的为准；自己没有的人整个加进来。
        - 自己学到的头像留着。学错了人的去掉：某张明明是另一个角色的原图（新角色的名字名单里还没有、读成了名字只差一个字的别人，就会记错）。
        每次读的时候现合，不用记合过没有。"""
        art = [(u, f.ravel()) for u, e in shipped.items() for f in e["icon"]]
        if art:
            owner, mat = np.array([u for u, _f in art]), np.stack([f for _u, f in art]).T
            for unit, e in self.faces.items():
                if e["seen"]:
                    s = np.stack([f.ravel() for f in e["seen"]]) @ mat                 # 每一张学到的 × 每一张原图
                    own, other = (np.where(owner == unit, s, -1.0).max(axis=1), np.where(owner == unit, -1.0, s).max(axis=1))
                    good = [f for f, a, b in zip(e["seen"], own, other) if not (b >= SAME and b > a)]
                    if len(good) < len(e["seen"]):                                     # 记错过的：职能、属性也是照别人的卡记的，一起不要
                        e.update(seen=good, role=None, attr=None)
        for unit, new in shipped.items():
            e = self.faces.setdefault(unit, {"seen": [], "icon": [], "role": None, "attr": None})
            e["seen"], e["icon"] = e["seen"] or list(new["seen"]), list(new["icon"]) or e["icon"]
            e["role"], e["attr"] = new.get("role") or e.get("role"), new.get("attr") or e.get("attr")
        for unit in [u for u, e in self.faces.items() if not e["seen"] and not e["icon"]]:      # 只学到过认错的头像
            del self.faces[unit]

    def limit(self, units: Iterable[int]) -> None:
        """只认这些人：这台电脑的国服数据库里有的。别的（提前收着的、国服还没出的）先不认，免得把谁认成一个国服不存在的角色。
        比的时候他们照样参加：游戏里已经出了、数据库还没跟上的那几天，最像的是新来的人就当不认识，不会错认成长得像的老角色。"""
        self.hidden = set(self.faces) - {int(u) for u in units}

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        out = {str(u): {"seen": [encode(f) for f in e["seen"]], "icon": [encode(f) for f in e["icon"]],
                        "role": e.get("role"), "attr": e.get("attr")} for u, e in sorted(self.faces.items())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": VERSION, "faces": out}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        self.dirty = False

    def best(self, fp: np.ndarray | None) -> tuple[int | None, float, float]:
        """最像的是谁：(编号, 相似度, 第二像的另一个角色的相似度)。先收着的人也在里面。"""
        top: tuple[int | None, float] = (None, 0.0)
        second = 0.0
        if fp is None:
            return None, 0.0, 0.0
        for unit, e in self.faces.items():
            s = max((similarity(fp, f) for f in e["seen"] + e["icon"]), default=0.0)
            if s > top[1]:
                second, top = top[1], (unit, s)
            elif s > second:
                second = s
        return top[0], top[1], second

    def best_cut(self, fp: np.ndarray | None) -> tuple[int | None, float, float]:
        """同 best，左上角不看（头像上盖着带子，见 CORNER）。只和原图比：自己学到的里面有盖着带子的样子，抹掉角以后也不比原图准。"""
        rows = [(u, f) for u, e in self.faces.items() for f in (e["icon"] or e["seen"])]
        if fp is None or not rows:
            return None, 0.0, 0.0
        s = (cut_corner(np.stack([f for _u, f in rows])) * cut_corner(fp)).sum(axis=(1, 2, 3))
        who = np.array([u for u, _f in rows])
        i = int(s.argmax())
        other = s[who != who[i]]
        return int(who[i]), float(s[i]), float(other.max()) if len(other) else 0.0

    def identify(self, fp: np.ndarray | None, role: str | None = None, attr: str | None = None, ribbon: bool = False) -> tuple[int | None, float]:
        """这张头像是谁（角色编号）。给了卡片上认出的职能 / 属性时再核对一遍：和记的对不上就当不认识。
        ribbon：头像左上角盖着「同步强化可能」的带子，那个角不看。"""
        unit, score, _second = self.best_cut(fp) if ribbon else self.best(fp)
        if unit is None or score < (SAME_CORNER if ribbon else SAME) or unit in self.hidden:
            return None, score
        e = self.faces[unit]
        if (role and e.get("role") and role != e["role"]) or (attr and e.get("attr") and attr != e["attr"]):
            return None, score
        return unit, score

    def learn(self, unit: int, fp: np.ndarray | None, role: str | None = None, attr: str | None = None) -> None:
        """游戏里见到这张头像、并且对上了名字（比如「角色加入」上读到的）：记下来。已经有很像的就不重复记。"""
        if fp is None:
            return
        e = self.faces.setdefault(int(unit), {"seen": [], "icon": [], "role": None, "attr": None})
        if role and not e.get("role"):
            e["role"], self.dirty = role, True
        if attr and not e.get("attr"):
            e["attr"], self.dirty = attr, True
        if any(similarity(fp, f) >= 0.97 for f in e["seen"]):
            return
        e["seen"].append(fp)
        del e["seen"][:-MAX_SEEN]
        self.dirty = True

    def set_icons(self, unit: int, fps: list[np.ndarray], role: str | None = None, attr: str | None = None) -> None:
        """从头像原图算出来的指纹（整套换掉）。"""
        e = self.faces.setdefault(int(unit), {"seen": [], "icon": [], "role": role, "attr": attr})
        e["icon"] = [f for f in fps if f is not None]
        e["role"], e["attr"] = e.get("role") or role, e.get("attr") or attr
        self.dirty = True

    def known(self) -> set[int]:
        """认得出的人（先收着的不算）。"""
        return set(self.faces) - self.hidden
