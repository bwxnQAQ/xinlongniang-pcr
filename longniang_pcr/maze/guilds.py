"""公会：国服现在十个公会都能选，不再只认慈乐之音。

- 名字和认它用的关键字在 GUILDS 里（公会选择页上「王宫骑士团」下面还有一行（NIGHTMARE），「美食殿」有的地方写「美食殿堂」，所以按关键字认）；
- 「刷分」= 不指定公会，让工具挑：默认咲恋救济院（用户定的），等每个打过的公会都攒了几局成绩以后，改挑平均估分最高的那个；
- 每局走到最终首领跟前时算的“打掉最终首领能得多少分”、用了多久，按公会记在 data/learned/guilds.json。
  记录全部留着，「统计」算全部结算了的局；「刷分」挑公会只看每个公会最近 RECENT 局（2026-12-11 用户定；以前每个公会只留 60 局，
  新的一局挤掉最老的一局，统计里的局数会越打越少）。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

# (标准名, 认它用的关键字——公会选择页上读到的字里有其中一个就算)
GUILDS: list[tuple[str, tuple[str, ...]]] = [
    ("咲恋救济院", ("咲恋救济院", "救济院", "咲恋")),
    ("王宫骑士团", ("王宫骑士团", "骑士团", "NIGHTMARE")),
    ("美食殿堂", ("美食殿",)),
    ("拉比林斯", ("拉比林斯", "拉比林")),
    ("破晓之星", ("破晓之星", "破晓")),
    ("慈乐之音", ("慈乐之音", "慈乐")),
    ("恶魔伪王国军", ("恶魔伪王国军", "伪王国军", "伪王国")),
    ("伊丽莎白牧场", ("伊丽莎白牧场", "伊丽莎白", "牧场")),
    ("墨丘利财团", ("墨丘利财团", "墨丘利", "财团")),
    ("暮光流星群", ("暮光流星群", "流星群", "暮光")),
]
NAMES = [n for n, _k in GUILDS]
SCORE = "刷分"                  # 界面和设置里的特殊选项：让工具自己挑分最高的公会
SCORE_DEFAULT = "咲恋救济院"
MARKS = {"慈乐之音": "guild_cile"}      # 有名字模板的公会（没有读字的组件时也认得出）
MIN_RUNS = 3
RECENT = 60                     # 「刷分」挑公会只看每个公会最近这么多局（记录本身不删）


def canon(name: Any) -> str | None:
    """你写的名字 → 标准名（“美食殿”“救济院”“王宫骑士团（NIGHTMARE）”都认）。认不出返回 None。"""
    t = str(name or "").replace(" ", "").replace("（", "(").upper()
    if not t:
        return None
    for std, keys in GUILDS:
        if t == std.upper() or any(k.upper() in t for k in keys) or (len(t) >= 2 and t in std.upper()):
            return std
    return None


def keys_of(name: str) -> tuple[str, ...]:
    for std, keys in GUILDS:
        if std == name:
            return keys
    return (name,) if name else ()


def matches(name: str, text: str) -> bool:
    """公会选择页上读到的这一块字是不是这个公会的名字。"""
    t = text.replace(" ", "").replace("　", "").upper()
    return any(k.upper() in t for k in keys_of(name))


def mark_of(name: str) -> str:
    return MARKS.get(name, "")


class GuildBook:
    """各公会的成绩（data/learned/guilds.json）。

    2026-12-27（「攒着」第 11 条剩下的一半）：以前是直接覆盖写，写到一半程序被关掉、断电，文件就坏了，下次读不出来当没有记录，
    再一存就拿空的盖掉（统计几乎清零）。现在：
    - 先写到 guilds.json.tmp（写完落盘），再整个换过去：写到一半断了，原来的文件还是好的；
    - 读出来不是正常的内容（坏了）：把坏文件改名另存（guilds.坏了-年月日-时分秒.json）再从头记，以后存的时候不会把它盖掉；
    - 文件在、但这次没读成（被别的程序占着之类）：不当没有记录。存的时候先再读一次，把这次新记的接在后面；还读不成就先不存，
      绝不拿空的盖掉原来的。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.runs: dict[str, list[dict[str, Any]]] = {}
        self.unread = False                            # 文件在、但没读成（见上）
        self.moved: Path | None = None                 # 坏文件另存到了哪
        self._new: list[tuple[str, dict[str, Any]]] = []   # 这次新记的局（没读成时存之前要接到原来的后面）
        if self.path is not None and self.path.exists():
            try:
                got = self._read()
            except ValueError:
                self._set_aside()
                got = {}
            if got is None:
                self.unread = True
            else:
                self.runs = got

    def _read(self) -> dict[str, list[dict[str, Any]]] | None:
        """读文件：读不成（被占着之类，隔一会儿试 3 次）返回 None；读出来不是正常的内容抛 ValueError。"""
        assert self.path is not None
        for i in range(3):
            try:
                text = self.path.read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                return {}
            except OSError:
                if i == 2:
                    return None
                time.sleep(0.2)
        d = json.loads(text)
        runs = d.get("runs") if isinstance(d, dict) else None
        if not isinstance(runs, dict):
            raise ValueError("不是各公会成绩的格式")
        return {str(g): [r for r in rs if isinstance(r, dict)] for g, rs in runs.items() if isinstance(rs, list)}

    def _set_aside(self) -> None:
        """文件坏了：改名另存一份再从头记（空文件里没有东西，不用留，留在原处等下次存的时候换掉）。"""
        assert self.path is not None
        try:
            if self.path.stat().st_size > 0:
                dst = self.path.with_name(f"{self.path.stem}.坏了-{time.strftime('%Y%m%d-%H%M%S')}{self.path.suffix}")
                os.replace(self.path, dst)
                self.moved = dst
        except OSError:
            pass

    def record(self, guild: str, score: int | None, minutes: float | None = None, result: str = "") -> None:
        """记一局。result："final" 走到最终首领跟前（撤退）/ "cleared" 打通 / 其他（没走完的不算进平均分）。"""
        if not guild:
            return
        rs = self.runs.setdefault(guild, [])
        r = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "score": int(score) if score else None,
             "minutes": round(float(minutes), 1) if minutes else None, "result": result}
        rs.append(r)
        self._new.append((guild, r))

    def save(self) -> None:
        if self.path is None:
            return
        if self.unread:                                # 一开始没读成：再读一次，把这次新记的接到后面；还读不成就先不存
            try:
                got = self._read()
            except ValueError:
                self._set_aside()
                got = {}
            if got is None:
                return
            for g, r in self._new:
                got.setdefault(g, []).append(r)
            self.runs, self.unread = got, False
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps({"runs": self.runs}, ensure_ascii=False, indent=1))
                f.flush()
                os.fsync(f.fileno())
            for i in range(3):                         # 换的那一下正好有人在读（Windows 上会被拒）：隔一会儿再试
                try:
                    os.replace(tmp, self.path)
                    break
                except OSError:
                    if i == 2:
                        raise
                    time.sleep(0.2)
        except OSError:
            pass

    def scored(self, guild: str) -> list[int]:
        """最近 RECENT 局里算过分的局（走到最终首领跟前算的“打掉它能得多少分”：结算了的、停在跟前的、没到分撤退的都算）——「刷分」挑公会用这个。
        和以前每个公会只留 60 局时算的一样：更早的局留着给「统计」，不进刷分的平均。"""
        return [int(r["score"]) for r in self.runs.get(guild, [])[-RECENT:] if r.get("score") and r.get("result") in ("final", "cleared")]

    def settled(self, guild: str) -> list[dict[str, Any]]:
        """结算了的局（打掉最终首领、结算了，记了分的），全部记录里的——「统计」那一栏只算这些，撤退的、停在最终首领跟前的不算（2026-12-09 你定的）。"""
        return [r for r in self.runs.get(guild, []) if r.get("result") == "cleared" and r.get("score")]

    def avg(self, guild: str) -> tuple[float, int]:
        s = self.scored(guild)
        return (sum(s) / len(s), len(s)) if s else (0.0, 0)

    def pick_for_score(self, default: str = SCORE_DEFAULT, min_runs: int = MIN_RUNS) -> tuple[str, str]:
        """「刷分」这一局打哪个公会：默认的那个还没攒够 min_runs 局就先打它；攒够了以后，别的公会里有攒够局数、平均分更高的就换过去。"""
        d_avg, d_n = self.avg(default)
        if d_n < min_runs:
            return default, f"刷分默认用「{default}」（它才记过 {d_n} 局成绩，先攒够 {min_runs} 局）"
        best, best_avg, best_n = default, d_avg, d_n
        for g in self.runs:
            a, n = self.avg(g)
            if n >= min_runs and a > best_avg:
                best, best_avg, best_n = g, a, n
        if best == default:
            return default, f"「{default}」平均估分 {d_avg:,.0f}（{d_n} 局），记过成绩的公会里它最高"
        return best, f"「{best}」平均估分 {best_avg:,.0f}（{best_n} 局），比默认的「{default}」{d_avg:,.0f} 高"

    def table(self) -> list[dict[str, Any]]:
        """「统计」那一栏，每个打过的公会一行：结算了的局数、平均分、最高分、一局平均用时——撤退的、停在最终首领跟前的不算（2026-12-09 你定的）。
        分数是走到最终首领跟前算的“打掉它以后的最终分数”。算全部记录（不像「刷分」只看最近 RECENT 局）。按平均分从高到低。"""
        out = []
        for g, rs in self.runs.items():
            done = self.settled(g)
            s = [int(r["score"]) for r in done]
            mins = [float(r["minutes"]) for r in done if r.get("minutes")]
            out.append({"guild": g, "runs": len(rs), "scored": len(s), "avg": round(sum(s) / len(s)) if s else None, "best": max(s) if s else None,
                        "minutes": round(sum(mins) / len(mins), 1) if mins else None})
        return sorted(out, key=lambda r: -(r["avg"] or 0))

    def lines(self) -> list[str]:
        rows = [r for r in self.table() if r["scored"]]
        if not rows:
            return []
        return ["  各公会结算了的局（撤退的、停在最终首领跟前的不算）：" + "；".join(
            f"{r['guild']} 平均 {r['avg']:,}、最高 {r['best']:,}（{r['scored']} 局" + (f"，一局约 {r['minutes']:.0f} 分钟" if r["minutes"] else "") + "）" for r in rows) + "。"]
