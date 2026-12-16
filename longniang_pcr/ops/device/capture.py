"""截图候选和重试。输入层不需要知道截图方式。"""
from __future__ import annotations

import threading
import time
import zlib
from enum import Enum

import numpy as np

from .adb import Adb, decode_raw_screencap
from .nemu_ipc import NemuError, NemuIpc


class Source(Enum):
    SDK = "MuMu 接口"
    RAW = "ADB 原始"
    GZIP = "ADB gzip"
    PNG = "ADB PNG"


class CaptureError(RuntimeError):
    pass


class Capture:
    def __init__(self, adb: Adb, note):
        self.adb, self.note = adb, note
        self.source: Source | None = None
        self.size = (0, 0)
        self._thread: threading.Thread | None = None
        self.retry_at = 0.0
        self.needs_reconnect = False

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _native(self, sdk: NemuIpc) -> np.ndarray:
        # 超时无法取消 DLL 调用，保留线程引用，禁止再对这个句柄并发截图或断开。
        if self.busy:
            raise NemuError("上一次截图仍未返回")
        result = []

        def read():
            try:
                result.append(sdk.capture())
            except BaseException as exc:
                result.append(exc)

        self._thread = threading.Thread(target=read, daemon=True, name="mumu-capture")
        self._thread.start()
        self._thread.join(5)
        if self.busy:
            raise NemuError("MuMu 截图超时（5 秒）")
        if isinstance(result[0], BaseException):
            raise result[0]
        return result[0]

    def _read(self, source: Source, sdk: NemuIpc | None) -> np.ndarray:
        if source is Source.SDK:
            assert sdk is not None
            return self._native(sdk)
        if source is Source.RAW:
            return self.adb.screencap_raw(timeout=6)
        if source is Source.GZIP:
            decoder = zlib.decompressobj(31)
            raw = decoder.decompress(self.adb.exec_out("screencap | gzip -1", 6), 64 << 20)
            if not decoder.eof:
                raise CaptureError("gzip 数据不完整或过大")
            return decode_raw_screencap(raw)
        return self.adb.screencap_png(timeout=8)

    def _validate(self, img: np.ndarray):
        if (not isinstance(img, np.ndarray) or img.ndim != 3 or img.shape[2] != 3
                or min(img.shape[:2]) <= 100 or not img.any()):
            raise CaptureError("空图或全黑帧")
        size = img.shape[1], img.shape[0]
        if self.size != (0, 0) and self.size != size:
            raise CaptureError(f"画面尺寸变化 {self.size} → {size}")
        self.size = size

    def grab(self, sdk: NemuIpc | None, *, idle: bool, default_display: bool) -> np.ndarray:
        options = list(Source) if default_display else [Source.SDK]
        if not sdk or self.busy:
            options.remove(Source.SDK)
        now = time.monotonic()
        if self.source in options and (not idle or now < self.retry_at):
            options = options[options.index(self.source):]
        errors = []
        for source in options:
            attempts = 3 if idle and source is self.source is Source.SDK else 1
            for attempt in range(attempts):
                try:
                    img = self._read(source, sdk)
                    self._validate(img)
                except Exception as exc:
                    if attempt + 1 < attempts and not self.busy:
                        time.sleep(0.2 * (attempt + 1))
                        continue
                    if source is Source.SDK:
                        self.needs_reconnect = time.monotonic() >= self.retry_at and self.source is not Source.SDK
                    errors.append(f"{source.value}：{exc}")
                    if not idle and self.busy:
                        raise CaptureError(str(exc)) from exc
                    break
                if source is Source.SDK:
                    self.needs_reconnect = False
                if source != self.source:
                    if self.source or errors:
                        self.note(f"截图选用 {source.value}。" + "；".join(errors))
                    self.source = source
                if idle and (now >= self.retry_at or errors):
                    self.retry_at = time.monotonic() + 60
                return img
        self.source = None
        raise CaptureError("；".join(errors) or "非默认显示屏，无法安全切换至 ADB")
