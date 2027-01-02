"""热身时看着模拟程序自己的日志（logs/sim_server.log）新写出来的部分。

第一次用到一个角色、一个敌人，PCRCalculator 要从日服的服务器（prd-priconne-redive.akamaized.net）把它的战斗资源下下来，
下过的存在电脑上，以后不用再下。它在日志里自己会写这几句（这里只读、只数，不碰它的下载）：

  file a/xxx.unity3d downloaded from http://… in 1234ms, bytes=56789          下好了一个文件
  download attempt 1/3 failed for http://… after 2004ms, retrying in 500ms: HttpRequestException: …   一次没下成（它自己会再试）
  file a/xxx.unity3d download failed from http://… after 8024ms, …: System.Net.Http.HttpRequestException: …   试了三次都没成，放弃了

拿来做三件事：界面和运行记录上报「已经下了多少」；连着好几个文件都放弃了（中间一个都没下成）就停下来把原因说清楚；
日志很久一行新的都没有才算模拟程序卡住了（下载慢不算卡住）。

（2026-12-04 20:38 的排查包：那台电脑设了代理 127.0.0.1:12334，代理软件没开的那一段，每个文件都是「由于目标计算机积极拒绝，
无法连接」，热身每一场都失败；代理开了以后 15 分钟下了 405 个、137 MB，平均 2.3 秒一个。热身每批只等 96 秒，就这么断了。）
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import sizes as SZ

GOT = re.compile(r"file (\S+) downloaded from \S+ in (\d+)ms, bytes=(\d+)")
GAVE_UP = re.compile(r"file (\S+) download failed from ")
TRY_FAILED = re.compile(r"download attempt \d+/\d+ failed for ")
LOADING = re.compile(r"\bdownloading from |\bdownloaded from |download failed from|\bdownload attempt \d")      # 在下资源：开始下、下好、没下成
HUNG_QUIET = 75.0              # 一场最多 60 秒，多留一点
STUCK = re.compile(r"battle stuck detected")      # 一场战斗算了 60 秒还没完：模拟程序自己放弃这一场（PCRCalculatorServer/ThreadController.cs）
ADDR = re.compile(r"\((\[[0-9A-Fa-f:]+\]|\d{1,3}(?:\.\d{1,3}){3}|localhost):(\d{1,5})\)")
URL = re.compile(r"\s*(?:for |from )?https?://\S+")
REFUSED = ("积极拒绝", "actively refused", "Connection refused", "(10061)")
LOCAL = ("127.", "localhost", "[::1]")
CANCELED = re.compile(r"cancel+ed|已取消", re.I)   # 「The operation was canceled.」= 等太久它自己取消了：真正的原因看前一次（2026-12-06 排查包 182357）
GIVE_UP_STREAK = 5             # 连着这么多个文件都放弃了、中间一个都没下成：再等也是白等
QUIET_LIMIT = 300.0            # 日志这么久一行新的都没有、这一批也没算完：算它卡住了（再大的文件也不会这么久不出声）
READ_MAX = 4_000_000           # 一次最多读这么多（日志写得再快，下一次接着读）


def _text(raw: bytes) -> str:
    """模拟程序按系统的代码页写：中文 Windows 上是 GBK，别处是 UTF-8。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def reason_of(line: str) -> str:
    """失败那一行里的原因：最后一个「Exception: 」后面那句，去掉网址，太长截短。"""
    i = line.rfind("Exception: ")
    t = line[i + len("Exception: "):] if i >= 0 else line
    return URL.sub("", t).strip()[:120]


def explain(refused: str, why: str, n: int) -> str:
    """连着 n 个文件都没下成：说给人听的原因和怎么办（开头一句最要紧，界面上那一行只放得下开头）。"""
    if refused.startswith(LOCAL):
        return (f"代理 {refused} 连不上，战斗资源下载不了。模拟程序从日服的服务器下资源走的是这台电脑设的代理 {refused}，"
                f"连着 {n} 个文件都被拒绝（{why}）：多半是加速器或梯子这类代理软件没开，或者开过又关了，Windows 的代理设置还留着。"
                "把代理软件打开，或者在 Windows「设置 → 网络和 Internet → 代理」里把代理关掉，再点一次开始（已经下好的不用再下）。")
    return (f"战斗资源连着 {n} 个文件下载失败（最后一次：{why or '没说原因'}）。模拟程序要从日服的服务器"
            "（prd-priconne-redive.akamaized.net）下资源，检查一下网络（需要的话开着代理），再点一次开始（已经下好的不用再下）。")


def explain_stall(refused: str, why: str, seconds: float) -> str:
    """一局里面（不是热身）模拟程序现下战斗资源，从第一次没下成起一直一个也没下好：说给人听的原因和怎么办
    （2026-12-06 排查包 182357：连日服的服务器第 1 次 42 秒没连上、第 2 次 120 秒被取消，工具一声不响地停在三选一上 25 分钟）。"""
    what = "模拟程序要现下第一次用到的战斗资源（热身时没用到的，比如战斗打到一半才召唤出来的单位）"
    again = "再点「接着打」接着这一局（已经下好的不用再下）。"
    if refused.startswith(LOCAL):
        return (f"代理 {refused} 连不上，战斗资源下载不了：{what}，走的是这台电脑设的代理 {refused}，{seconds:.0f} 秒一个也没下成"
                f"（{why}）。多半是加速器或梯子这类代理软件没开，或者开过又关了：把代理软件打开，"
                f"或者在 Windows「设置 → 网络和 Internet → 代理」里把代理关掉，{again}")
    return (f"连不上日服的服务器，战斗资源下载不了：{what}，从日服的服务器（prd-priconne-redive.akamaized.net）"
            f"{seconds:.0f} 秒一个也没下成（最近一次：{why or '没说原因'}）。检查一下网络（需要的话开着代理），{again}")


# ---------------------------------------------------------------- 模拟程序启动的时候
# 第一次启动（和它换了日服数据版本以后的第一次），PCRCalculator 要从日服的服务器下资源清单和日服的数据库（约 25 MB）、从国服的服务器下国服的数据，再往下才能用。连不上时它自己写：
#   download attempt 1/3 failed for http://prd-priconne-redive.akamaized.net/dl/…/manifest_assetmanifest after 120006ms, retrying in 500ms: TaskCanceledException: …
# 每次等 120 秒、最多试 3 次，然后要么自己退出（2026-12-07 15:40），要么加载断了、程序还开着（2026-12-31 20:09，以前工具干等满 15 分钟）。
TRY_LINE = re.compile(r"download attempt (\d+)/(\d+) failed for (https?://([^/\s:]+)\S*)")
LOAD_BROKE = re.compile(r"\bat PCRCaculator\.MainManager\.LoadAsync\(|LoadAsync 执行失败")      # 加载那一步自己抛了错（正常的第一次启动，日志里也有别的堆栈，可没有这两种）
NO_CN = re.compile(r"请求异常[:：]")      # 它问国服「现在是哪一版数据」没问到（两个版本都这么写）
BROKE_QUIET = 10.0             # 有一个文件试满了次数、或者加载断了以后，日志这么久没有新的一行：不会再往下走了
HURRY_QUIET = 30.0             # 换新版的时候（原来的还能用）：最后一句是有个文件没下成、之后这么久没动静，就先不换了，不陪它等满三次（每次 120 秒）
JP_HOST, CN_HOST = "akamaized.net", "bilibili"
JP_PROBE = "http://prd-priconne-redive.akamaized.net/"      # 看通不通用的：只问一声，不下东西


class StartWatch:
    """模拟程序启动、加载数据的时候看着它的日志：下载没成的记下来；已经不会再往下走了（同一个文件试满了次数、加载断了）就叫等的人别等了。
    还在往下下的（只是慢）不算。hurry：换新版的时候用，原来的还能用，不值得陪它等满（见 HURRY_QUIET）。"""

    def __init__(self, path: Path | str, clock: Callable[[], float] = time.time, hurry: bool = False):
        self.path, self.clock, self.hurry = Path(path), clock, hurry
        self.size, self.last = -1, clock()
        self.tries: dict[str, int] = {}           # 网址 → 没下成几次
        self.full = False                         # 有一个文件试满了次数
        self.broke = False                        # 加载断了
        self.failing = False                      # 最后一句就是「有个文件没下成」（后面又有别的动静就不算）
        self.no_cn = False                        # 没问到国服现在是哪一版数据
        self.host = self.why = self.cause = self.refused = ""

    def read(self) -> "StartWatch":
        """从头读一遍（启动时的日志很短）。"""
        try:
            raw = self.path.read_bytes()
        except OSError:
            return self
        if len(raw) == self.size:
            return self
        self.size, self.last = len(raw), self.clock()
        self.tries, self.full, self.broke, self.no_cn, self.failing = {}, False, False, False, False
        self.host = self.why = self.cause = self.refused = ""
        for line in _text(raw).splitlines():
            m = TRY_LINE.search(line)
            if line.strip():
                self.failing = bool(m)
            if m:
                n, of, url, host = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
                self.tries[url] = self.tries.get(url, 0) + 1
                self.full = self.full or n >= of or self.tries[url] >= of
                self.host, self.why = host, reason_of(line)
                if not CANCELED.search(self.why):
                    self.cause = self.why
                a = ADDR.search(line)
                if a and any(w in line for w in REFUSED):
                    self.refused = f"{a.group(1)}:{a.group(2)}"
            elif GOT.search(line):
                self.tries, self.full = {}, False          # 又下成了一个：刚才那几次不算
            elif LOAD_BROKE.search(line):
                self.broke = True
            elif NO_CN.search(line):
                self.no_cn = True
        return self

    def give_up(self) -> bool:
        """再等也没用了：同一个文件试满了次数、或者加载断了，日志也不动了。
        日志还在动就接着等（以前下好过的人，日服那两份清单是从缓存里读的，不会走到这里；看过 13 份真的启动日志）。"""
        self.read()
        quiet = self.clock() - self.last
        return ((self.full or self.broke) and quiet >= BROKE_QUIET) or (self.hurry and self.failing and quiet >= HURRY_QUIET)

    def explain(self) -> str:
        """起不来是因为连不上哪一边的服务器：说给人听的原因和怎么办；看不出是网络的事返回空串。"""
        self.read()
        n = max(self.tries.values(), default=0)
        if not n and self.no_cn:
            return ("连不上国服的服务器：PCRCalculator 启动时要先问国服现在是哪一版数据，没问到。可能的原因：网络断了；开着的代理连不上国服；国服正在维护。"
                    "怎么办：检查一下网络，开着代理的话换个节点、或者先关掉代理，再点一次。")
        if not n:
            return ""
        jp = JP_HOST in self.host
        who = "日服的服务器" if jp else "国服的服务器" if CN_HOST in self.host else f"服务器 {self.host}"
        what = ("PCRCalculator 第一次启动要从日服的服务器下资源清单和数据库（约 25 MB）" if jp else
                "PCRCalculator 启动时要下国服的游戏数据" if CN_HOST in self.host else "PCRCalculator 启动时要下载数据")
        again = "再点一次（已经下好的不用再下）"
        if self.refused.startswith(LOCAL):
            return (f"代理 {self.refused} 连不上，{who}的数据下不下来：{what}，走的是这台电脑设的代理 {self.refused}，被拒绝了 {n} 次。"
                    "可能的原因：加速器、梯子这类代理软件没开，或者开过又关了，Windows 的代理设置还留着。"
                    f"怎么办：把代理软件打开，或者在 Windows「设置 → 网络和 Internet → 代理」里把代理关掉，{again}。")
        if jp:
            return (f"连不上日服的服务器：{what}，试了 {n} 次都没下成。可能的原因：没开代理，或者代理没有管到这个程序（国内一般直接连不上）。"
                    f"怎么办：开着代理（全局 / 系统代理），{again}；一直开到第一次热身做完。")
        return (f"连不上{who}：{what}，试了 {n} 次都没下成。可能的原因：网络断了；开着的代理连不上它。"
                f"怎么办：检查一下网络，开着代理的话换个节点、或者先关掉代理，{again}。")


def _pac() -> bool:
    """Windows 里设了「自动代理脚本」（PAC）没有：Python 看不懂它，PCRCalculator（.NET）看得懂。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            return bool(winreg.QueryValueEx(k, "AutoConfigURL")[0])
    except (ImportError, OSError):
        return False


def jp_reachable(timeout: float = 10.0, url: str = JP_PROBE, pac: Callable[[], bool] = _pac) -> bool | None:
    """现在连不连得上日服的下载服务器（只问一声，不下东西）。走的代理和 PCRCalculator 一样：环境变量里的，没有就用 Windows 设置里的。
    True 连得上；False 连不上；None 说不准（设了自动代理脚本、或者 SOCKS 代理，这两种 Python 不会用，只有 PCRCalculator 自己试了才知道）。"""
    import urllib.error
    import urllib.request

    if str(urllib.request.getproxies().get("http") or "").startswith("socks"):
        return None
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "xinlongniang-pcr"})
        with urllib.request.build_opener().open(req, timeout=timeout):      # noqa: S310  不用 urlopen：它记着第一次用的时候的代理设置
            return True
    except urllib.error.HTTPError as e:
        if e.code not in (407, 502, 503, 504):                  # 服务器回话了（404 之类也算）；这几个是代理说它连不过去
            return True
    except (OSError, ValueError):
        pass
    return None if pac() else False


class NetWatch:
    def __init__(self, path: Path | str | None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.clock = clock
        self.pos = self._size()                   # 从现在的末尾开始读：以前写的不算这一次
        self.rest = b""                           # 还没写完的半行
        self.files = 0                            # 下好的文件
        self.bytes = 0
        self.tries_failed = 0                     # 一次没下成（它会自己再试）
        self.gave_up = 0                          # 三次都没成、放弃了的文件
        self.streak = 0                           # 连着放弃了几个（中间一个都没下成）
        self.why = ""                             # 最近一次失败的原因
        self.cause = ""                           # 最近一次说得出原因的失败（「操作已取消」这种只是等太久了，不算）
        self.refused = ""                         # 最近一次「拒绝连接」的地址（例 127.0.0.1:12334）
        self.stuck_battles = 0                    # 模拟程序自己放弃了几场（一场算了 60 秒还没完）
        self.hung = 0                             # 其中不是在等资源的：放弃它之前的 HUNG_QUIET 秒里没有一个文件在下（网速慢的时候，一场等资源就能等满 60 秒）
        self._moved = clock() - HUNG_QUIET        # 最近一次有文件开始下、下好、没下成的时候
        self.last = clock()                       # 日志最近一次有新内容的时候

    def _size(self) -> int:
        try:
            return self.path.stat().st_size if self.path is not None else 0
        except OSError:
            return 0

    def poll(self) -> int:
        """读新写出来的部分，返回读到几行。文件变短了（模拟程序重启、换了一份新日志）就从头读新的。"""
        if self.path is None:
            return 0
        size = self._size()
        if size < self.pos:
            self.pos, self.rest = 0, b""
        if size == self.pos:
            return 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read(min(size - self.pos, READ_MAX))
        except OSError:
            return 0
        self.pos += len(chunk)
        if chunk:
            self.last = self.clock()
        lines = (self.rest + chunk).split(b"\n")
        self.rest = lines.pop()[-100_000:]
        for raw in lines:
            self._line(_text(raw).strip())
        return len(lines)

    def _line(self, line: str) -> None:
        if STUCK.search(line):
            self.stuck_battles += 1
            self.hung += self.clock() - self._moved >= HUNG_QUIET
            return
        if LOADING.search(line):
            self._moved = self.clock()
        m = GOT.search(line)
        if m:
            self.files += 1
            self.bytes += int(m.group(3))
            self.streak = 0
        elif GAVE_UP.search(line):
            self.gave_up += 1
            self.streak += 1
            self._failed(line)
        elif TRY_FAILED.search(line):
            self.tries_failed += 1
            self._failed(line)

    def _failed(self, line: str) -> None:
        self.why = reason_of(line)
        if not CANCELED.search(self.why):
            self.cause = self.why
        m = ADDR.search(line)
        if m and any(w in line for w in REFUSED):
            self.refused = f"{m.group(1)}:{m.group(2)}"

    def stuck(self) -> str:
        """连着好几个文件都没下成：返回说给人听的原因；没事返回空串。"""
        return explain(self.refused, self.why, self.streak) if self.streak >= GIVE_UP_STREAK else ""

    def quiet(self) -> float:
        """日志多久没有新内容了（秒）。"""
        return self.clock() - self.last

    def summary(self) -> dict[str, Any]:
        return {"files": self.files, "mb": float(SZ.mb(self.bytes, 1)), "tries_failed": self.tries_failed,
                "gave_up": self.gave_up, "why": self.why}

    def brief(self) -> str:
        """一句话：下了多少、失败了几次（没下过东西是空串）。"""
        if not self.files and not self.tries_failed:
            return ""
        out = f"下载战斗资源 {self.files} 个（{SZ.mb(self.bytes)} MB）"
        if self.tries_failed:
            out += f"，失败重试 {self.tries_failed} 次（最近一次说得出原因的：{self.cause or self.why}）"
        return out
