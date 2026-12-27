"""设备会话。仅在这里管理共享的 MuMu 句柄和显示屏。"""
from __future__ import annotations

import time
from typing import Any, Protocol

import numpy as np

from . import discover
from .capture import Capture, CaptureError
from .input import DeviceError, GestureInterrupted, Input
from .test_mode import FallbackMode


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
    def __init__(self, target: discover.Target):
        self.target = target
        self.mode = FallbackMode.load()
        self._log = None
        self.notes: list[str] = []
        self.capture = Capture(target.adb, self._note)
        self.input = Input(target.adb, self._note)
        self.nemu = None
        self._closed = False
        self._refresh = False
        self._retry = 0.0

    def _note(self, text: str):
        if self._log is None:
            self.notes.append(text)
        else:
            self._log.say(f"      {text}")
            self._log.event("device_note", note=text)

    def drain_notes(self) -> list[str]:
        out, self.notes = self.notes, []
        return out

    @classmethod
    def open(cls, log: Any | None = None) -> "Device":
        rep = _Quiet(log)
        try:
            target = discover.find_target(rep)
        except discover.DiscoverError as e:
            raise DeviceError(str(e)) from e
        dev = cls(target)
        if log is not None and hasattr(log, "event"):
            dev._log = log
        if dev.mode.capture or dev.mode.touch:
            skipped = "、".join(name for name, on in (("原生截图", dev.mode.capture), ("原生触控", dev.mode.touch)) if on)
            rep.warn(f"MuMu 降级测试已启用，跳过{skipped}，对所有任务有效，直到取消勾选。")
        try:
            dev.screenshot()
            return dev
        except BaseException:
            dev.close()
            raise
        finally:
            for note in dev.drain_notes():
                rep.say(note)

    @property
    def size(self):
        return self.capture.size

    @property
    def can_touch(self) -> bool:
        return self.input.channel is not None

    @property
    def last_down(self):
        return self.input.last_down

    @property
    def last_up(self):
        return self.input.last_up

    @property
    def up_failed(self):
        return self.input.up_failed

    def describe(self) -> dict[str, Any]:
        return {"serial": self.target.serial, "index": self.target.index, "android": self.target.android,
                "size": list(self.size), "screenshot": self.capture.source.value if self.capture.source else "无",
                "test_capture": self.mode.capture, "test_touch": self.mode.touch,
                "touch": self.input.channel.value if self.can_touch else "无", "game": self.target.game}

    def _connect(self):
        rep = _Quiet()
        if self.nemu:
            self.nemu.disconnect()
        self.nemu = discover.open_nemu(self.target, rep)
        if not self.nemu:
            attempts = rep.data.get("nemu_attempts") or []
            self._note("MuMu SDK 不可用：" + (attempts[-1]["result"] if attempts else "未找到 DLL"))
        self.capture.needs_reconnect = False
        self._retry = time.monotonic() + 60
        self._refresh = False
        self.capture.retry_at = self.input.retry_at = 0

    def screenshot(self) -> np.ndarray:
        if self._closed:
            raise DeviceError("设备已关闭")
        idle = not self.input.pressed
        if idle and not self.capture.busy and not (self.mode.capture and self.mode.touch):
            retry = time.monotonic() >= self._retry
            stale = self.nemu and self.capture.needs_reconnect and not self.mode.capture
            if self._refresh or (retry and (not self.nemu or stale)):
                self._connect()
        default_display = not self.nemu or self.nemu.display_id == 0
        try:
            img = self.capture.grab(None if self.mode.capture else self.nemu, idle=idle, default_display=default_display)
        except CaptureError as exc:
            if not idle:
                raise GestureInterrupted(f"拖动中截图失败：{exc}") from exc
            raise DeviceError(f"截图失败：{exc}") from exc
        if idle:
            sdk = None if self.mode.touch or self.capture.busy else self.nemu
            self.input.update(sdk, self.size, default_display)
        return img

    def down(self, x: float, y: float) -> None:
        self.input.down(x, y)

    def move(self, x: float, y: float) -> None:
        self.input.move(x, y)

    def up(self) -> None:
        self.input.up()

    def release(self):
        return self.input.release()

    def press(self, x, y, ms, moves, waiter):
        return self.input.press(x, y, ms, moves, waiter)

    # ---- 游戏还在不在前台（闪退恢复用）：只问系统“现在最前面是哪个应用”、启动游戏，不碰游戏本身 ----
    def foreground(self) -> str | None:
        """现在在最前面的应用的包名（用 ADB 问安卓系统）。问不到返回 None。"""
        import re
        try:
            out = self.target.adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 8.0)
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r"\s([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/", out or "")
        return m.group(1) if m else None

    def launch_game(self, restart: bool = False) -> bool:
        """启动游戏（和在桌面上点一下图标一样）。restart = 先把它彻底关掉再开（卡死时用）。发出去了返回 True。"""
        pkg = self.target.game
        if not pkg:
            return False
        try:
            if restart:
                self.target.adb.shell(f"am force-stop {pkg}", 10.0)
                time.sleep(1.0)
            self._refresh = True
            self.target.adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", 15.0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.input.close()
        finally:
            if self.nemu and not self.capture.busy:
                self.nemu.disconnect()
