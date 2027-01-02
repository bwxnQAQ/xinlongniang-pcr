"""扫描到一半停下时记下的进度：「继续扫描」从这里接着来（2026-12-06 用户要的：出问题停下以后可以继续扫描）。

每个练度一份：logs/scan_progress/<练度的文件名>.json（练度见 account/profiles.py）。24 小时以内的才接着用：隔太久练度可能变了。
记的东西：
  plan       还没做完的几项，按顺序：units（角色练度：在「角色强化」页一个一个往后翻）、knight（公主骑士强化）、
             ex5（仓库里的 ★5 特别装备）、alpha（阿尔法强化）。做完一项划掉一项，全划掉了这一份就删了。
  units      已经读过的角色 {编号: 读到的}（再碰到就不重翻页签）
  walk       走过的那一段：first 这一圈从哪个角色开始的、order 按顺序走过的角色、at 停下时游戏上是哪个角色。
             下次从 at 那个角色接着往后走，走到 first 就算转完一圈（中间那一段上一次读过了）。
  equip_ref  快速扫描：每个品级看了谁的装备（同品级的都按它写）
角色练度那一项（units）做完时账号数据就先写了，后面三项读成一项改一项；所以后面哪一项出问题停下，角色练度也不会白扫。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

VALID_HOURS = 24.0
STAGES = ("units", "knight", "ex5", "alpha")
NAMES = {"units": "角色练度", "knight": "公主骑士强化", "ex5": "★5 特别装备", "alpha": "阿尔法强化"}
KINDS = {"full": "完整扫描", "units": "只扫角色练度"}


class Progress:
    def __init__(self, path: Path, data: dict[str, Any]):
        self.path, self.data = path, data

    @classmethod
    def new(cls, path: Path, kind: str, plan: list[str], fast: bool = True) -> "Progress":
        """新的一次扫描。还没写文件：第一个角色读完时才写（停得太早就不碰上一次留下的）。"""
        now = time.time()
        return cls(path, {"v": 1, "kind": kind, "fast": bool(fast), "started": now, "when": now, "plan": [s for s in STAGES if s in plan],
                          "units": {}, "walk": {"first": None, "order": [], "at": None}, "equip_ref": {}, "stop": ""})

    @classmethod
    def load(cls, path: Path, hours: float = VALID_HOURS) -> "Progress | None":
        """读进度：没有、坏了、过期了、全做完了都是 None。"""
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(d.get("when", 0)) > hours * 3600:
                return None
            d["plan"] = [s for s in STAGES if s in (d.get("plan") or [])]
            if not d["plan"]:
                return None
            d["units"] = {int(k): v for k, v in (d.get("units") or {}).items() if isinstance(v, dict)}
            w = d.get("walk") or {}
            d["walk"] = {"first": w.get("first"), "order": [int(u) for u in w.get("order") or []], "at": w.get("at")}
            d["equip_ref"] = {int(k): (str(v[0]), list(v[1])) for k, v in (d.get("equip_ref") or {}).items()
                              if isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[1], list)}
            d.setdefault("kind", "full")
            d.setdefault("fast", True)
            d.setdefault("stop", "")
            return cls(path, d)
        except (OSError, ValueError, TypeError, AttributeError, IndexError):
            return None

    # ---- 读 ----
    @property
    def plan(self) -> list[str]:
        return self.data["plan"]

    @property
    def units(self) -> dict[int, dict]:
        return self.data["units"]

    @property
    def walk(self) -> dict[str, Any]:
        return self.data["walk"]

    def left(self) -> str:
        return "、".join(NAMES[s] for s in self.plan)

    def describe(self) -> str:
        """给人看的一句：停在哪儿了。"""
        if "units" in self.plan:
            n = len(self.walk.get("order") or [])
            return f"角色读了 {n} 个，还没转完一圈" + ("" if self.plan == ["units"] else f"；后面还有{'、'.join(NAMES[s] for s in self.plan[1:])}")
        return f"角色练度已经写好了，还差：{self.left()}"

    # ---- 写 ----
    def save(self, touch: bool = True) -> None:
        """touch=False：只改里面的东西，不当成又扫了一次（24 小时还从上一次扫的时候算）。"""
        if touch:
            self.data["when"] = time.time()
        d = dict(self.data)
        d["units"] = {str(k): v for k, v in self.units.items()}
        d["equip_ref"] = {str(k): [v[0], list(v[1])] for k, v in (self.data.get("equip_ref") or {}).items()}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def renew(self, uid: int, read: dict[str, Any]) -> None:
        """「单个角色练度」重读了一个角色：扫到一半的那一次里记着他的旧数，换成新读的（不然「继续扫描」做完会把旧的写回去）。"""
        if "units" in self.plan and uid in self.units:
            self.units[uid] = dict(read)
            self.save(touch=False)

    def finish(self, stage: str) -> None:
        """这一项做完了：划掉。角色练度划掉以后，读过的角色、走过的那一段都不用记了。全做完了删掉这一份。"""
        if stage in self.plan:
            self.plan.remove(stage)
        if stage == "units":
            self.data["units"], self.data["walk"], self.data["equip_ref"] = {}, {"first": None, "order": [], "at": None}, {}
        if self.plan:
            self.save()
        else:
            self.drop()

    def drop(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def info(path: Path, hours: float = VALID_HOURS) -> dict[str, Any] | None:
    """界面要显示的：这个练度有没有扫到一半停下的（有的话停在哪儿、什么时候）。"""
    p = Progress.load(path, hours)
    if p is None:
        return None
    return {"kind": KINDS.get(p.data["kind"], ""), "plan": list(p.plan), "left": p.left(), "text": p.describe(),
            "when": time.strftime("%m-%d %H:%M", time.localtime(float(p.data["when"]))), "stop": str(p.data.get("stop") or "")[:200]}
