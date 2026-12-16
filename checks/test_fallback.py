"""离线故障注入，不连接模拟器。"""
import gzip
import os
import tempfile
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch, call

import numpy as np

from longniang_pcr.ops.device import touch, discover
from longniang_pcr.ops.device.device import Device, DeviceError, GestureInterrupted
from longniang_pcr.ops.human import Human


class Fallback(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LNPCR_RUNTIME=folder))
        self.frame = np.ones((180, 320, 3), np.uint8)
        self.sdk = Mock(width=320, height=180, display_id=0, pinned=True)
        self.sdk.capture.return_value = self.frame
        self.sdk.touch_down.return_value = self.sdk.touch_up.return_value = 0
        self.sdk.touch_down_pinned.return_value = self.sdk.touch_up_pinned.return_value = 0
        self.adb = Mock()
        self.adb.screencap_raw.return_value = self.adb.screencap_png.return_value = self.frame
        self.adb.shell.return_value = "motionevent DOWN MOVE UP"
        self.adb.raw.return_value = (0, b"", b"")
        self.target = SimpleNamespace(adb=self.adb, serial="test", index=0, android="15", game="test")
        self.agent = Mock()
        self.agent.name = "MaaTouch"
        self.start = self.enterContext(patch.object(touch, "Agent", return_value=self.agent))
        self.enterContext(patch.object(discover, "find_target", return_value=self.target))
        self.connect = self.enterContext(patch.object(discover, "open_nemu", return_value=self.sdk))
        self.enterContext(patch("longniang_pcr.ops.device.capture.time.sleep"))

    def open(self):
        dev = Device.open()
        self.addCleanup(dev.close)
        return dev

    def test_global_modes_across_tasks_and_retry(self):
        from longniang_pcr.ops.device.test_mode import FallbackMode
        for cap, inp in [(True,False), (False,True), (True,True), (False,False)]:
            FallbackMode(cap, inp).save()
            for _ in range(2):
                self.connect.reset_mock()
                self.sdk.capture.reset_mock()
                d = self.open()
                d._retry = d.capture.retry_at = d.input.retry_at = 0
                d.screenshot()
                self.assertEqual(d.describe()["screenshot"], "ADB 原始" if cap else "MuMu 接口")
                self.assertEqual(d.describe()["touch"], "MaaTouch" if inp else "MuMu 接口")
                if cap:
                    self.sdk.capture.assert_not_called()
                if cap and inp:
                    self.connect.assert_not_called()
                d.close()

    def test_gui_switches(self):
        import json
        import urllib.request
        from tools import gui
        from longniang_pcr.ops.device.test_mode import FallbackMode
        launcher = gui.Launcher()
        server = gui.Server(launcher)
        server.serve()
        self.addCleanup(server.httpd.server_close)
        self.addCleanup(server.httpd.shutdown)
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def request(path, body=None):
            url = f"http://127.0.0.1:{server.port}/api/{path}?t={server.token}"
            data = json.dumps(body).encode() if body is not None else None
            with client.open(url, data, timeout=3) as response:
                return json.load(response)

        self.assertEqual(request("menu")["fallback"], dict(capture=False, touch=False))
        for cap, inp in [(True,False), (False,True), (True,True), (False,False)]:
            value = dict(capture=cap, touch=inp)
            self.assertTrue(request("fallback", value)["ok"])
            self.assertEqual(gui.Launcher().menu()["fallback"], value)
            self.assertEqual(FallbackMode.load(), FallbackMode(cap, inp))
        with patch.object(launcher, "running", return_value=True):
            self.assertFalse(request("fallback", dict(capture=True, touch=True))["ok"])
        self.assertFalse(request("fallback", dict(capture="false", touch=True))["ok"])
        self.assertEqual(FallbackMode.load(), FallbackMode())

    def test_bundled_agents(self):
        from longniang_pcr.ops.device import agents
        for abi in ("maatouch", "x86_64", "x86", "arm64-v8a", "armeabi-v7a", "armeabi"):
            with self.subTest(abi=abi):
                path = agents.program(abi)
                self.assertEqual(path, agents.AGENTS / abi / "minitouch")

    def test_invalid_agent_falls_back_offline(self):
        from pathlib import Path
        from longniang_pcr.ops.device import agents
        self.connect.return_value = None
        with tempfile.TemporaryDirectory() as temp, patch.object(agents, "AGENTS", Path(temp)):
            path = Path(temp) / "maatouch" / "minitouch"
            path.parent.mkdir()
            path.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                agents.program("maatouch")
            with self.assertRaises(FileNotFoundError):
                agents.program("x86_64")
            self.start.side_effect = lambda adb, size, maa, note: agents.program("maatouch" if maa else "x86_64")
            self.assertIn("MotionEvent", self.open().describe()["touch"])
            self.assertEqual(path.read_bytes(), b"damaged")

    def test_capture_recovers_without_replacing_touch(self):
        d = self.open()
        self.sdk.capture.side_effect = RuntimeError("capture failed")
        d.screenshot()
        self.assertEqual(d.describe()["screenshot"], "ADB 原始")
        self.sdk.capture.side_effect = None
        d.capture.retry_at = 0
        d.screenshot()
        self.assertEqual(d.describe()["screenshot"], "MuMu 接口")
        self.sdk.disconnect.assert_not_called()
        self.start.assert_not_called()

    def test_no_cross_channel_release(self):
        d = self.open()
        self.sdk.touch_down.return_value = -1
        with self.assertRaises(GestureInterrupted):
            d.down(22, 24)
        self.assertEqual(d.release(), [])
        self.agent.send.assert_not_called()

    def test_native_pinned(self):
        d = self.open()
        self.assertEqual(d.describe()["touch"], "MuMu 接口")
        d.press(12, 20, 10, [(5, 15, 30)], Mock(ok=True))
        self.assertEqual(self.sdk.touch_down_pinned.call_args_list, [call(12,20),call(15,30)])
        self.sdk.touch_up_pinned.assert_called_once()
        self.start.assert_not_called()

    def test_missing_sdk_and_reconnect(self):
        self.connect.return_value = None
        d = self.open()
        self.assertEqual(d.describe()["screenshot"], "ADB 原始")
        self.assertEqual(d.describe()["touch"], "MaaTouch")
        self.assertIsNone(d.press(1, 2, 10, [], Mock(ok=True)))
        self.connect.return_value = self.sdk
        d.down(30, 40)
        d._retry = d.capture.retry_at = d.input.retry_at = 0
        d.screenshot()
        d.move(35, 50)
        d.up()
        self.assertEqual(self.agent.send.call_args_list, [call("down",30,40),call("move",35,50),call("up")])
        d.screenshot()
        self.agent.close.assert_called_once()
        self.assertEqual(d.describe()["touch"], "MuMu 接口")

    def test_independent_capture_failures(self):
        d = self.open()
        self.sdk.capture.return_value = np.zeros_like(self.frame)
        d.screenshot()
        self.assertEqual(d.describe()["screenshot"], "ADB 原始")
        self.assertEqual(d.describe()["touch"], "MuMu 接口")
        self.adb.screencap_raw.side_effect = RuntimeError("RAW")
        self.adb.exec_out.return_value = gzip.compress(struct.pack("<III",320,180,1) + bytes([8])*320*180*4)
        d.screenshot()
        self.assertEqual(d.describe()["screenshot"], "ADB gzip")
        self.adb.exec_out.return_value = b"bad"
        d.screenshot()
        self.assertEqual(d.describe()["screenshot"], "ADB PNG")
        self.adb.screencap_png.return_value = self.frame.transpose(1,0,2)
        with self.assertRaises(DeviceError):
            d.screenshot()

    def test_dead_before_action(self):
        self.sdk.has.return_value = False
        mini = Mock()
        mini.name = "MiniTouch"
        self.start.side_effect = [self.agent, mini]
        d = self.open()
        self.agent.alive.return_value = False
        d.down(8, 9)
        d.up()
        self.agent.send.assert_not_called()
        self.assertEqual(mini.send.call_args_list, [call("down",8,9),call("up")])

    def test_motion_only(self):
        self.connect.return_value = None
        self.start.side_effect = OSError("missing")
        d = self.open()
        d.down(8, 9)
        d.move(12, 13)
        d.up()
        self.assertEqual([c.args[0][-1] for c in self.adb.raw.call_args_list],
                         ["input touchscreen motionevent "+s for s in ("DOWN 8 9","MOVE 12 13","UP 12 13")])

    def test_no_partial_swipe(self):
        self.connect.return_value = None
        self.start.side_effect = OSError()
        self.adb.shell.return_value = "tap swipe"
        self.assertFalse(self.open().can_touch)

    def test_no_cross_display(self):
        self.sdk.display_id = 1
        self.sdk.has.return_value = False
        self.assertFalse(self.open().can_touch)
        self.start.assert_not_called()

    def test_move_failure_no_replay(self):
        d = self.open()
        self.sdk.touch_down.side_effect = [0, -1]
        d.down(22, 33)
        with self.assertRaises(GestureInterrupted):
            d.move(25, 37)
        d.up()
        self.sdk.touch_up.assert_called_once()
        self.agent.send.assert_not_called()
        self.assertEqual(d.describe()["touch"], "MaaTouch")

    def test_pinned_failure(self):
        d = self.open()
        self.sdk.touch_down_pinned.return_value = -1
        with self.assertRaises(GestureInterrupted):
            d.press(2,3,10,[],Mock(ok=True))
        self.sdk.touch_up_pinned.assert_called_once()
        self.agent.send.assert_not_called()

    def test_up_failure_stops(self):
        d = self.open()
        self.sdk.touch_up.return_value = -1
        d.down(1, 1)
        with self.assertRaises(DeviceError):
            d.up()
        self.assertFalse(d.can_touch)
        self.assertEqual(d.last_up, [-1, -1])

    def test_human_unchanged(self):
        self.sdk.has.return_value = False
        d = self.open()
        Human(d).tap((40,50,20,20))
        events = [c.args[0] for c in self.agent.send.call_args_list]
        self.assertEqual((events[0], events[-1]), ("down", "up"))

    def test_interrupted_page_not_replayed(self):
        from longniang_pcr.maze.loop import Loop, Page
        from longniang_pcr.ops.runner import Halt
        runner = Mock()
        runner.observe.return_value = runner.look.return_value = SimpleNamespace(
            page="confirm", res=SimpleNamespace(known=True))
        ctx = SimpleNamespace(r=runner, recovery=None, state=SimpleNamespace(stage=0))
        handle = Mock(side_effect=GestureInterrupted("lost"))
        with self.assertRaises(Halt):
            Loop(ctx, {"confirm":Page(handle)}).run()
        handle.assert_called_once()

    def test_drag_failure_releases_before_wait(self):
        d = self.open()
        d.down(40, 50)
        self.sdk.capture.side_effect = RuntimeError("no image")
        self.adb.screencap_raw.side_effect = self.adb.screencap_png.side_effect = OSError()
        with self.assertRaises(GestureInterrupted):
            try:
                d.screenshot()
            finally:
                d.up()
        self.sdk.touch_up.assert_called_once()

    def test_restore_maa_from_motion(self):
        self.connect.return_value = None
        self.start.side_effect = OSError("not ready")
        d = self.open()
        self.start.side_effect = None
        d._retry = d.capture.retry_at = d.input.retry_at = 0
        d.screenshot()
        self.assertEqual(d.describe()["touch"], "MaaTouch")

    def test_orientation(self):
        for rotation, expected in enumerate([(480,270),(810,480),(1440,810),(270,1440)]):
            limits = (1080,1920) if rotation%2 else (1920,1080)
            self.assertEqual(touch.transform(480,270,(1920,1080),limits,rotation), expected)


if __name__ == "__main__":
    unittest.main()
