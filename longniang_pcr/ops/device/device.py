"""设备层：对上只暴露“截图”和“按下 / 移动 / 抬起”。

实测后定的路线：MuMu 自带接口截图（约 10 毫秒）+ MuMu 自带接口触摸（坐标就是屏幕坐标，
事件格式和鼠标点击一致）；ADB 截图只作兜底。没有 MuMu 接口就不发触摸——`adb input` 那种
“按下和抬起同时完成”的点法特征太明显，宁可不点。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Protocol

import numpy as np

from longniang_pcr.ops.device import discover
from longniang_pcr.ops.device.nemu_ipc import NemuError, call_with_timeout
from longniang_pcr.reasons import Told


UP_TRIES = 2                 # 抬手最多发几次（第一次没成功就补发）
CAPTURE_TIMEOUT = 5.0        # MuMu 接口截一张图最多等这么久
BACK_TO_MUMU_S = 60.0        # 截图退到 ADB 以后，隔这么久试一次 MuMu 接口，好了就换回来（ADB 截图慢）
FOLLOW_S = 120.0             # 重新启动游戏以后，这么久之内盯着它换没换画面（Device._follow_game）
FOLLOW_EVERY = 1.0           # 隔这么久问一次


class DeviceError(Told, RuntimeError):
    """模拟器那边出的错。DeviceError(出了什么事, 标签)：可能的原因和怎么办照标签去 reasons.py 里找。"""


class GameUnclear(DeviceError):
    """模拟器连得上，但里面装了好几个公主连结，定不下来用哪个。"""


class DeviceLike(Protocol):
    size: tuple[int, int]

    def screenshot(self) -> np.ndarray: ...
    def down(self, x: int, y: int) -> None: ...
    def move(self, x: int, y: int) -> None: ...
    def up(self) -> None: ...


class _Quiet:
    """discover 里的函数需要一个“报告”对象；正式运行时不需要那么啰嗦。"""

    def __init__(self, log: Any | None = None):
        self.log = log
        self.data: dict[str, Any] = {}

    def _w(self, text: str) -> None:
        if self.log is not None:
            self.log.say(text)

    def say(self, text: str = "") -> None: self._w(text)
    def head(self, text: str) -> None: pass
    def info(self, text: str) -> None: pass
    def ok(self, text: str) -> None: pass
    def warn(self, text: str) -> None: self._w("  ! " + text)
    def bad(self, text: str) -> None: self._w("  × " + text)
    def put(self, key: str, value: Any) -> None: self.data[key] = value


class Device:
    def __init__(self, target: discover.Target, nemu: Any | None, grabber: discover.Grabber):
        self.target = target
        self.nemu = nemu
        self.grabber = grabber
        self.size: tuple[int, int] = (0, 0)
        self._pressed = False
        self._fail = 0
        self.last_down: Any = None                 # 最近一次按下，接口的返回值（0 = 成功）
        self.last_up: list[Any] = []               # 最近一次抬手，每次发送的返回值；发了两次说明第一次没成功、补发过
        self.up_failed = 0                         # 补发以后还是没成功的次数
        self.notes: list[str] = []                 # 截图方式换了这类要告诉你的事，运行器看完一眼就写进日志（drain_notes）
        self._cap_thread: threading.Thread | None = None   # 最近一次 MuMu 接口截图的线程（超时了还卡在接口里的话就不再往里塞）
        self._adb_since: float | None = None       # 截图从什么时候起退到了 ADB（None = 没退）
        self._adb_tried = 0.0                      # 上次试着换回 MuMu 接口的时间
        self.nemu_log: list[dict[str, Any]] = []   # MuMu 接口没连上时，每一次试的结果
        self._away = bool(getattr(nemu, "away", False))    # 不知道游戏在哪个画面上（_follow_game）
        self._follow_until = 0.0                   # 刚重新启动过游戏：到这个时间为止盯着它换没换画面
        self._follow_at = 0.0                      # 下一次最早什么时候问

    # ---- 连接 ----
    @classmethod
    def open(cls, log: Any | None = None) -> "Device":
        rep = _Quiet(log)
        try:
            t = discover.find_target(rep)
        except discover.DiscoverError as e:
            raise DeviceError(str(e), why=e.why, fix=e.fix) from e
        nemu = discover.open_nemu(t, rep)
        if nemu is None:
            discover.choose_game(t, None)
        if t.unclear:                                    # 装了好几个公主连结，定不下来用哪个
            if log is not None:
                log.event("game_unclear", **t.choice)
            if nemu is not None:
                nemu.disconnect()
            raise GameUnclear(t.unclear)
        grab = discover.Grabber(t, nemu)
        if not grab.pick(rep):
            raise DeviceError("截不到模拟器的画面（MuMu 接口和 ADB 都试过了）", "no_picture")
        dev = cls(t, nemu, grab)
        dev.nemu_log = list(rep.data.get("nemu_attempts") or []) if nemu is None else []
        img = dev.screenshot()
        dev.size = (img.shape[1], img.shape[0])
        return dev

    @property
    def can_touch(self) -> bool:
        return self.nemu is not None

    def describe(self) -> dict[str, Any]:
        d = {"serial": self.target.serial, "index": self.target.index, "android": self.target.android,
             "size": list(self.size), "screenshot": self.grabber.name,
             "touch": "MuMu 接口" if self.can_touch else "无", "game": self.target.game,
             "server": discover.server_name(self.target.game), "display": getattr(self.nemu, "display_id", None),
             "mumu": getattr(getattr(self.target, "install", None), "version", "") or ""}
        if self.nemu_log:
            d["nemu_log"] = self.nemu_log
        if self.target.choice:
            d["choice"] = self.target.choice
        return d

    def hello(self) -> list[str]:
        """连上以后写进运行记录的话：连的是哪台、怎么截图和点、操作的是哪个服。"""
        d = self.describe()
        out = [f"  已连接 {d['serial']}（{d['size'][0]}×{d['size'][1]}），截图：{d['screenshot']}，触摸：{d['touch']}，游戏：{d['server']}"]
        if d.get("choice"):
            mine = d["choice"]["installed"]
            out.append(f"  这个模拟器里装了 {len(mine)} 个公主连结（{'、'.join(map(discover.server_name, mine))}），这次操作的是正在打开的{d['server']}。")
        return out

    # ---- 游戏在哪个画面上 ----
    def _follow_game(self) -> None:
        """MuMu 开着后台保活时，每个应用各有一个画面，编号各不相同；游戏关掉再开，编号会换（MuMu 接口的说明：应用重新启动以后要重新问一次）。
        不知道游戏在哪、或者刚重新启动过它：隔一秒问一次，换了就跟过去。保活关着时只有一个画面，问到的总是 0，什么都不变。"""
        now = time.time()
        if self.nemu is None or not self.target.game or now < self._follow_at or not (self._away or now < self._follow_until):
            return
        if self._cap_thread is not None and self._cap_thread.is_alive():      # 接口还卡着，别往里塞
            return
        self._follow_at = now + FOLLOW_EVERY
        try:
            did = self.nemu.get_display_id(self.target.game)
        except Exception:  # noqa: BLE001
            self._follow_at = time.time() + BACK_TO_MUMU_S
            return
        if did is None:                                  # 这一版接口问不了
            self._away = False
        if did is None or did < 0 or (did == 0 and self.nemu.display_id > 0):      # 还没开起来（0 是桌面）
            return
        self._away = False
        if did != self.nemu.display_id:
            self.nemu.show(did)
            try:
                self.size = call_with_timeout(self.nemu.resolution, CAPTURE_TIMEOUT)
            except Exception:  # noqa: BLE001 —— 读不到就照原来的，截图那边会再试
                pass
            self._adb_tried = 0.0                        # 退到 ADB 了的话，马上换回来试
            self.notes.append(f"游戏换到了 MuMu 的另一个画面（编号 {did}），跟过去。")

    # ---- 截图 ----
    def screenshot(self) -> np.ndarray:
        """截一张图。MuMu 接口连着三次截不到（超过 5 秒没返回、截出来是空的）：当场换成 ADB 截图接着走
        （以前要连着失败两回才换，第一回失败运行就结束了——2026-12-08 排查包 155723）。
        退到 ADB 以后每过一分钟试一次 MuMu 接口，好了就换回来。ADB 也截不到才抛 DeviceError（运行器那边还会等一会儿再试，见 Runner.look）。"""
        self._follow_game()
        self._back_to_mumu()
        img, last = self._tries(3)
        if img is not None:
            return img
        if self.grabber.name == "MuMu 接口" and self._to_adb(last):
            img, again = self._tries(2)
            if img is not None:
                return img
            last = again or last
        raise DeviceError(f"截图失败（{type(last).__name__}: {last}）", "picture_lost")

    def drain_notes(self) -> list[str]:
        out, self.notes = self.notes, []
        return out

    def _tries(self, n: int) -> tuple[np.ndarray | None, Exception | None]:
        last: Exception | None = None
        for attempt in range(n):
            try:
                if self.grabber.name == "MuMu 接口":
                    img = self._timed(self.grabber.grab, CAPTURE_TIMEOUT)
                else:
                    img = self.grabber.grab()
                if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
                    self._fail = 0
                    return img, None
                last = DeviceError("截图是空的")
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(0.2 * (attempt + 1))
        self._fail += 1
        return None, last

    def _timed(self, fn: Any, timeout: float) -> Any:
        """同 call_with_timeout，但记着那个线程：上一次截图超时了、还卡在 MuMu 接口里没回来，就不再往里塞
        （塞进去也是卡着，卡住的线程越积越多）。"""
        th = self._cap_thread
        if th is not None and th.is_alive():
            raise NemuError("上一次截图还卡在 MuMu 接口里没回来")
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = fn()
            except BaseException as e:  # noqa: BLE001
                box["error"] = e

        th = threading.Thread(target=run, daemon=True, name="mumu-capture")
        self._cap_thread = th
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise NemuError(f"调用超过 {timeout:.0f} 秒没有返回")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _to_adb(self, why: Exception | None) -> bool:
        """MuMu 接口截不到：换成 ADB 截图（ADB 原始 → ADB PNG）。"""
        self.grabber.nemu = None
        if not self.grabber.pick(None):
            return False
        self._adb_since = self._adb_tried = time.time()
        self._away = True                                # 也可能是游戏关了、它的画面没了：重新开起来以后跟过去
        self.notes.append(f"MuMu 接口截图连着 3 次没成（{type(why).__name__}: {why}），换成 ADB 截图（{self.grabber.name}，慢一些）接着走；"
                          f"每过 {BACK_TO_MUMU_S:.0f} 秒试一次 MuMu 接口，好了就换回来。")
        return True

    def _back_to_mumu(self) -> None:
        """退到 ADB 以后，每过一分钟试一次 MuMu 接口（上一次没卡在里面才试），截得到就换回来。"""
        if self._adb_since is None or self.nemu is None or self.grabber.name == "MuMu 接口":
            return
        if time.time() - self._adb_tried < BACK_TO_MUMU_S:
            return
        self._adb_tried = time.time()
        try:
            img = self._timed(self.nemu.capture, CAPTURE_TIMEOUT)
        except Exception:  # noqa: BLE001
            return
        if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
            self.grabber.nemu = self.nemu
            self.grabber.name, self.grabber._fn = "MuMu 接口", self.nemu.capture
            self.notes.append(f"MuMu 接口又能截图了（用 ADB 截了 {time.time() - self._adb_since:.0f} 秒），换回来。")
            self._adb_since = None

    # ---- 触摸 ----
    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        w, h = self.size
        return int(min(max(round(x), 1), w - 2)), int(min(max(round(y), 1), h - 2))

    def down(self, x: float, y: float) -> None:
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸", "no_touch")
        xi, yi = self._clamp(x, y)
        self.last_down = self.nemu.touch_down(xi, yi)
        self._pressed = True

    def move(self, x: float, y: float) -> None:
        if self.nemu is None or not self._pressed:
            return
        xi, yi = self._clamp(x, y)
        self.nemu.touch_down(xi, yi)                      # 按住时再发一次 touch_down 就是移动（实测）

    def up(self) -> None:
        """抬手。接口说没成功（返回值不是 0，或者调用出错）就补发一次；每次发送的结果记在 last_up 里，运行器会写进日志。
        抬手没送进游戏时，游戏会把这一下当成长按（弹出角色详情、拖动名单）。"""
        codes: list[Any] = []
        if self.nemu is not None and self._pressed:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] == 0:
                    break
            if codes[-1] != 0:
                self.up_failed += 1
        self._pressed = False
        self.last_up = codes

    def release(self) -> list[Any]:
        """补一次抬手，不管工具这边记的是不是已经抬起来了。
        2026-12-08 排查包 132931：点宫子的「选择」，接口回的是抬手成功（0），游戏里那个按钮却一直按着、按的地方一直闪光，31 秒后还是那样——
        抬手没送进游戏。这时补一次：游戏里还按着，这一下就松开（松在原来按的地方，等于把那一下点完）；没按着，这一下什么也不做。"""
        codes: list[Any] = []
        if self.nemu is not None:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] == 0:
                    break
        self._pressed = False
        return codes

    def _send_up(self) -> Any:
        try:
            return int(self.nemu.touch_up())
        except Exception as e:  # noqa: BLE001 —— 记下来由 up() 补发，不在这里中断
            return f"{type(e).__name__}: {e}"

    def press(self, x: float, y: float, ms: float, moves: list[tuple[float, float, float]], waiter: Any) -> float | None:
        """一整下点击：按下 → 按计划挪几下（moves：[(按下后第几毫秒, x, y)]）→ 按满 ms 毫秒抬手。
        按下到抬手这一段一直拿着 GIL（触摸函数用 PyDLL 绑的那一份、等待用 waiter.until），别的线程插不进来，抬手不会被拖晚。
        返回实际按住的毫秒数；这台电脑用不了这种办法（触摸接口没绑上 PyDLL、计时器用不了）返回 None，由调用方照原来的办法点。
        调用方负责：进来之前把线程切换间隔调大、先 flush（见 human.Human.tap）。"""
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸", "no_touch")
        if not getattr(self.nemu, "pinned", False) or waiter is None or not getattr(waiter, "ok", False):
            return None
        xi, yi = self._clamp(x, y)
        pts = [(float(t),) + self._clamp(mx, my) for t, mx, my in moves]
        down, up_codes = self.nemu.touch_down_pinned, []
        self._pressed = True
        t0 = time.perf_counter()
        try:
            self.last_down = down(xi, yi)
            t0 = time.perf_counter()
            for t, mx, my in pts:
                waiter.until(t0 + t / 1000.0)
                down(mx, my)                          # 按住时再发一次 touch_down 就是移动
            waiter.until(t0 + ms / 1000.0)
        finally:
            for _ in range(UP_TRIES):                 # 抬手：没成功就补发（同 up()）
                try:
                    up_codes.append(int(self.nemu.touch_up_pinned()))
                except Exception as e:  # noqa: BLE001
                    up_codes.append(f"{type(e).__name__}: {e}")
                if up_codes[-1] == 0:
                    break
            held = (time.perf_counter() - t0) * 1000.0
            if up_codes[-1] != 0:
                self.up_failed += 1
            self._pressed = False
            self.last_up = up_codes
        return held

    # ---- 游戏还在不在前台（闪退恢复用）：只问系统“现在最前面是哪个应用”、启动游戏，不碰游戏本身 ----
    def foreground(self) -> str | None:
        """现在在最前面的应用的包名（用 ADB 问安卓系统）。问不到返回 None。
        后台保活开着、游戏在它自己的画面上：就当它在最前面（MuMu 里切去看别的应用、别的服，不影响它）。"""
        game = self.target.game
        if self.nemu is not None and game and self.nemu.display_id > 0:
            try:
                if (self.nemu.get_display_id(game) or -1) > 0:
                    return game
            except Exception:  # noqa: BLE001
                pass
        try:
            out = self.target.adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 8.0)
        except Exception:  # noqa: BLE001
            return None
        return discover.front_of(out).split("/", 1)[0] or None

    def launch_game(self, restart: bool = False) -> bool:
        """启动游戏（和在桌面上点一下图标一样）。restart = 先把它彻底关掉再开（卡死时用）。发出去了返回 True。"""
        pkg = self.target.game
        if not pkg:
            return False
        try:
            if restart:
                self.target.adb.shell(f"am force-stop {pkg}", 10.0)
                time.sleep(1.0)
            self.target.adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", 15.0)
            self._follow_until = time.time() + FOLLOW_S
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        try:
            self.up()
        finally:
            if self.nemu is not None:
                try:
                    self.nemu.disconnect()
                except Exception:  # noqa: BLE001
                    pass
