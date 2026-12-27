"""单指输入后端。仅在原生触控不可用时启动设备端程序。"""
from __future__ import annotations

import re
import subprocess
import threading
import uuid

from .agents import program
from .adb import Adb, AdbError
from .nemu_ipc import call_with_timeout


def checked(adb: Adb, *args: str, timeout: float = 10) -> str:
    code, out, err = adb.raw(list(args), timeout)
    msg = (out + err).decode("utf-8", "replace").strip()
    if code or re.search(r"(?i)exception|error:|permission denied|unknown command", msg):
        raise AdbError(f"{args[0]} 返回 {code}：{msg[:200]}")
    return msg


def orientation(adb: Adb) -> int:
    info = checked(adb, "shell", "dumpsys input | grep -E 'SurfaceOrientation|Viewport .*displayId=0,'")
    match = re.search(r"displayId=0,.*orientation=([0-3])", info) or re.search(r"SurfaceOrientation:\s*([0-3])", info)
    if not match:
        raise AdbError("无法确认默认屏方向")
    return int(match[1])


def transform(x, y, size, limits, rotation):
    w, h = size
    u, v = x / w, y / h
    a, b = ((u, v), (1-v, u), (1-u, 1-v), (v, 1-u))[rotation]
    return int(a * limits[0]), int(b * limits[1])


class Motion:
    name = "ADB MotionEvent（较慢）"

    def __init__(self, adb: Adb):
        self.adb = adb
        self.xy = None
        help_text = adb.shell("input 2>&1", 6).lower()
        if not all(k in help_text for k in ("motionevent", "down", "move", "up")):
            raise AdbError("缺少逐点 MotionEvent，单独 tap/swipe 无法执行拖动中观察")

    def send(self, action, x=0, y=0):
        if action == "up":
            if self.xy is None:
                return
            x, y = self.xy
        else:
            self.xy = x, y
        checked(self.adb, "shell", f"input touchscreen motionevent {action.upper()} {x} {y}", timeout=3)

    def alive(self):
        return True

    def close(self):
        pass


class Agent:
    def __init__(self, adb: Adb, size: tuple[int, int], maa: bool, note):
        self.adb, self.size, self.note = adb, size, note
        self.name = "MaaTouch" if maa else "MiniTouch"
        self.rotation = 0 if maa else orientation(adb)
        abi = "maatouch" if maa else adb.getprop("ro.product.cpu.abi")
        if not maa and abi not in ("x86_64", "x86", "arm64-v8a", "armeabi-v7a", "armeabi"):
            raise AdbError(f"未知 ABI {abi!r}")
        path = program(abi)
        self.remote = "/data/local/tmp/lnpcr_" + uuid.uuid4().hex
        self.proc = None
        try:
            checked(adb, "push", str(path), self.remote)
            checked(adb, "shell", "chmod", "500", self.remote)
            cmd = (f"export CLASSPATH={self.remote}; exec app_process /data/local/tmp com.shxyke.MaaTouch.App"
                   if maa else f"exec {self.remote} -i")
            self.proc = subprocess.Popen([adb.path, "-s", adb.serial, "shell", cmd],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, bufsize=0)
            self.limits, self.pressure = call_with_timeout(self._hello, 8)
            w, h = size[::-1] if self.rotation % 2 else size
            a, b = self.limits
            if abs(a * h / (b * w) - 1) > .02 or (maa and (abs(a-w)>1 or abs(b-h)>1)):
                raise AdbError(f"触控范围 {a}×{b} 与画面 {size}、方向 {self.rotation} 不匹配")
            threading.Thread(target=self._drain, args=(self.proc.stdout,), daemon=True).start()
            if not self.alive():
                raise AdbError("握手后服务已退出")
        except BaseException:
            self.close()
            raise

    def _hello(self):
        buf = bytearray()
        stream = self.proc.stdout
        while len(buf) < 8192:
            line = stream.readline(1024)
            if not line:
                break
            buf.extend(line)
            m = re.fullmatch(rb"\^ (\d+) (\d+) (\d+) (\d+)", line.strip())
            if m:
                n, x, y, pressure = map(int, m.groups())
                if min(n, x, y) > 0:
                    return (x, y), pressure
        raise AdbError(f"握手失败 {buf[:160].decode(errors='replace')}")

    @staticmethod
    def _drain(stream):
        try:
            while stream.read(4096):
                pass
        except (OSError, ValueError):
            pass

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def send(self, action, x=0, y=0):
        if not self.alive():
            raise AdbError("服务退出")
        command = "u 0"
        if action != "up":
            x, y = transform(x, y, self.size, self.limits, self.rotation)
            command = f"{action[0]} 0 {x} {y} {self.pressure}"
        data = (command + "\nc\n").encode("ascii")
        if self.proc.stdin.write(data) != len(data) or not self.alive():
            raise AdbError("触控服务写入失败")

    def close(self):
        p, self.proc = self.proc, None
        if p:
            try:
                p.stdin.close()
                p.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                p.kill()
                p.wait()
            finally:
                p.stdout.close()
        if self.remote:
            try:
                checked(self.adb, "shell", "rm", "-f", self.remote, timeout=4)
            except Exception as e:
                self.note(f"{self.name} 临时文件清理失败 {self.remote}：{e}")
            self.remote = None
