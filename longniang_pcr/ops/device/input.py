"""触控选择及单次手势的生命周期。一次按下到抬起始终使用同一个后端。"""
from __future__ import annotations

import time
from enum import Enum
from typing import Any

from . import touch
from .adb import Adb
from .nemu_ipc import NemuIpc


class DeviceError(RuntimeError):
    pass


class GestureInterrupted(DeviceError):
    """动作可能已送达，禁止跨通道重放。"""


class Channel(Enum):
    SDK = "MuMu 接口"
    MAA = "MaaTouch"
    MINI = "MiniTouch"
    ADB = "ADB MotionEvent（较慢）"


class Input:
    def __init__(self, adb: Adb, note):
        self.adb, self.note = adb, note
        self.sdk: NemuIpc | None = None
        self.channel: Channel | None = None
        self.agent: touch.Agent | touch.Motion | None = None
        self.size = (0, 0)
        self.default_display = True
        self.pressed = False
        self.last_down, self.last_up, self.up_failed = None, [], 0
        self.retry_at = 0.0
        self.blocked = False
        self._last_channel = None

    def _choose(self, candidates):
        if self.pressed:
            raise DeviceError("按下期间不能切换触控通道")
        for key in candidates:
            agent = None
            try:
                if key is Channel.SDK:
                    if not self.sdk:
                        continue
                elif not self.default_display:
                    self.note("非默认显示屏，暂停备用输入")
                    return
                elif key is Channel.ADB:
                    agent = touch.Motion(self.adb)
                else:
                    agent = touch.Agent(self.adb, self.size, key is Channel.MAA, self.note)
            except Exception as exc:
                self.note(f"{key.value} 不可用：{exc}")
                continue
            if self.agent:
                self.agent.close()
            self.agent, self.channel = agent, key
            self.note(f"触控选用 {key.value}")
            return

    def update(self, sdk: NemuIpc | None, size: tuple[int, int], default_display: bool):
        """在两次手势之间检查 SDK 能力。探测更高优先级失败时保留当前服务。"""
        if self.pressed or self.blocked:
            return
        self.size, self.default_display = size, default_display
        self.sdk = (sdk if sdk and (sdk.width, sdk.height) == size
                    and sdk.has("nemu_input_event_touch_down") and sdk.has("nemu_input_event_touch_up")
                    else None)
        if self.channel is Channel.SDK and not self.sdk:
            self.close()
        elif self.agent and not default_display:
            self.close()
        if not self.channel or time.monotonic() >= self.retry_at:
            choices = list(Channel)
            if self.channel:
                choices = choices[:choices.index(self.channel)]
            self._choose(choices)
            self.retry_at = time.monotonic() + 60

    def _degrade(self, reason):
        old = self.channel
        self.note(f"{old.value} 触控异常：{reason}")
        self.close()
        choices = list(Channel)
        self._choose(choices[choices.index(old) + 1:])
        self.retry_at = time.monotonic() + 60

    def _ready(self):
        if self.pressed:
            raise DeviceError("已有触点")
        if self.agent and not self.agent.alive():
            self._degrade("服务已退出")
        if not self.channel:
            raise DeviceError("没有可用的逐点触控通道")

    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        w, h = self.size
        return int(min(max(round(x), 1), w - 2)), int(min(max(round(y), 1), h - 2))

    def _point(self, action, x, y):
        try:
            x, y = self._clamp(x, y)
            if self.agent:
                self.agent.send(action, x, y)
                code = 0
            else:
                code = self.sdk.touch_down(x, y)  # MuMu 在按住时重复按下即移动
            if action == "down":
                self.last_down = code
            if code != 0:
                raise DeviceError(f"{action} 返回 {code}")
        except Exception as exc:
            self._finish(error=exc)

    def down(self, x: float, y: float) -> None:
        self._ready()
        self.pressed = True
        self._point("down", x, y)

    def move(self, x: float, y: float) -> None:
        if self.pressed:
            self._point("move", x, y)

    def _finish(self, pinned=False, error=None):
        codes = []
        for _ in range(2):
            try:
                if self.agent:
                    self.agent.send("up")
                    code = 0
                else:
                    code = self.sdk.touch_up_pinned() if pinned else self.sdk.touch_up()
                codes.append(code)
                if code == 0:
                    break
            except Exception as exc:
                codes.append(str(exc))
        self.pressed = False
        self.last_up = codes
        self._last_channel = self.channel
        if codes[-1] != 0:
            self.up_failed += 1
            self.blocked = True
            self.close()
            raise DeviceError(f"无法确认抬手，停止操作。{codes}")
        if error is not None:
            self._degrade(error)
            if self.channel:
                raise GestureInterrupted(f"{error}，已切换到 {self.channel.value}，未重放动作") from error
            raise DeviceError(f"{error}，无可用后备触控") from error

    def up(self) -> None:
        if self.pressed:
            self._finish()

    def release(self):
        if not self.channel or self.channel is not self._last_channel:
            return []
        self._finish()
        return self.last_up

    def close(self):
        try:
            self.up()
        finally:
            if self.agent:
                self.agent.close()
            self.agent = self.channel = None

    def press(self, x: float, y: float, ms: float, moves: list[tuple[float, float, float]], waiter: Any) -> float | None:
        """一整下点击：按下 → 按计划挪几下（moves：[(按下后第几毫秒, x, y)]）→ 按满 ms 毫秒抬手。
        按下到抬手这一段一直拿着 GIL（触摸函数用 PyDLL 绑的那一份、等待用 waiter.until），别的线程插不进来，抬手不会被拖晚。
        返回实际按住的毫秒数；这台电脑用不了这种办法（触摸接口没绑上 PyDLL、计时器用不了）返回 None，由调用方照原来的办法点。
        调用方负责：进来之前把线程切换间隔调大、先 flush（见 human.Human.tap）。"""
        self._ready()
        if self.agent:
            return None
        if not getattr(self.sdk, "pinned", False) or waiter is None or not getattr(waiter, "ok", False):
            return None
        xi, yi = self._clamp(x, y)
        pts = [(float(t),) + self._clamp(mx, my) for t, mx, my in moves]
        down = self.sdk.touch_down_pinned
        error = None
        self.pressed = True
        t0 = time.perf_counter()
        try:
            self.last_down = down(xi, yi)
            if self.last_down != 0:
                raise DeviceError(f"按下返回 {self.last_down}")
            t0 = time.perf_counter()
            for t, mx, my in pts:
                waiter.until(t0 + t / 1000.0)
                if down(mx, my) != 0:
                    raise DeviceError("短按移动失败")
            waiter.until(t0 + ms / 1000.0)
        except Exception as exc:
            error = exc
        finally:
            self._finish(pinned=True, error=error)
        return (time.perf_counter() - t0) * 1000.0
