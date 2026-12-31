"""把“找到模拟器并连上”这件事串起来：连接测试和录制工具共用。"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from longniang_pcr.ops.device import mumu, win32
from longniang_pcr.ops.device.adb import Adb
from longniang_pcr.ops.device.nemu_ipc import NemuIpc, call_with_timeout

GAME_HINT = re.compile(r"priconne|princessconnect", re.I)
DEFAULT_GAME = "com.bilibili.priconne"  # 公主连结国服（B 服）
CN_GAME = re.compile(r"bilibili\.priconne", re.I)      # 国服的包：B 服，和各家渠道服
SERVERS = {DEFAULT_GAME: "B 服", DEFAULT_GAME + ".aligames": "九游服", DEFAULT_GAME + ".huawei": "华为服", DEFAULT_GAME + ".mi": "小米服",
           "com.tencent.tmgp.bilibili.priconne": "应用宝服"}


def server_name(pkg: str | None) -> str:
    return SERVERS.get(pkg or "") or (f"渠道服（{pkg}）" if pkg and CN_GAME.search(pkg) else pkg or "没找到公主连结")


@dataclass
class Target:
    install: mumu.MuMuInstall
    cli: Path | None
    adb: Adb
    index: int
    serial: str
    info: dict[str, Any] = field(default_factory=dict)
    all_infos: dict[int, dict[str, Any]] = field(default_factory=dict)
    android: str = ""
    sdk: int = 0
    size: tuple[int, int] = (0, 0)
    density: int = 0
    games: list[str] = field(default_factory=list)
    foreground: str = ""
    picked: str = ""             # 装了好几个公主连结时，这次用哪个（choose_game 定的）
    unclear: str = ""            # 装了好几个、定不下来：为什么、怎么办。Device.open 见到就停下
    choice: dict[str, Any] = field(default_factory=dict)      # 选的依据，写进运行记录

    @property
    def mine(self) -> list[str]:
        """装着的公主连结。有国服的就只看国服的。"""
        return [g for g in self.games if CN_GAME.search(g)] or self.games

    @property
    def game(self) -> str | None:
        if self.picked:
            return self.picked
        return DEFAULT_GAME if DEFAULT_GAME in self.mine else (self.mine[0] if self.mine else None)

    @property
    def main_wnd(self) -> int | None:
        return win32.parse_hwnd(self.info.get("main_wnd"))

    @property
    def render_wnd(self) -> int | None:
        return win32.parse_hwnd(self.info.get("render_wnd"))


class DiscoverError(RuntimeError):
    pass


def _env_root() -> list[str]:
    v = os.environ.get("LNPCR_MUMU_ROOT")
    return [v] if v else []


# 命令行工具和配置文件都问不出端口时试的：MuMu 12 第一个实例是 16384，每多开一个加 32；7555 是老版本；5555 是安卓里面默认的
DEFAULT_PORTS = [16384 + 32 * i for i in range(8)] + [7555, 5555]
_REFUSED = re.compile(r"cannot connect|failed to connect|unable to connect|refused|10061|拒绝", re.I)


def _probe(ins: mumu.MuMuInstall) -> dict[str, Any]:
    """问一个 MuMu 安装的命令行工具：有哪些实例、哪些在运行。问不出来 infos 就是空的。"""
    infos: dict[int, dict[str, Any]] = {}
    cli = None
    raw = []
    for c in ins.cli:
        infos, text = mumu.instance_infos(c)
        raw.append({"cli": str(c), "output": text[:4000]})
        if infos:
            cli = c
            break
    running = {i: v for i, v in infos.items() if mumu.truthy(v.get("is_android_started")) or mumu.truthy(v.get("is_process_started"))}
    return {"ins": ins, "cli": cli, "infos": infos, "running": running, "raw": raw}


def _port_index(port: int) -> int:
    """按端口猜是第几个实例（16384 起每个加 32）；别的端口当成第一个。"""
    return (port - 16384) // 32 if port >= 16384 and (port - 16384) % 32 == 0 and port < 16384 + 32 * 64 else 0


def find_target(rep: Any, extra_roots: list[str] | None = None) -> Target:
    """定位 MuMu → 选实例 → 连 ADB → 读安卓信息。rep 是 Report（负责往屏幕和文件里写）。

    有用户连不上（电脑上找到两个 MuMu 安装，用了第一个，它的命令行工具问不出端口，默认的 16384 / 5555 又都被拒绝）。改成：
    · 不止一个安装：每个都问一遍，用报得出“有实例在运行”的那个，而不是排在第一个的；
    · 命令行工具问不出端口：先看 MuMu 自己配置文件里登记的端口，再试常用的那一串（多开的实例也在里面）；
    · 还是连不上：把试过哪些、各是什么结果说清楚。"""
    installs, clues = mumu.find_installs((extra_roots or []) + _env_root())
    rep.put("mumu_clues", clues)
    rep.put("mumu_installs", [i.to_dict() for i in installs])
    if not installs:
        names = ", ".join(sorted({p["name"] for p in clues.get("processes", []) if p.get("name")})) or "无"
        raise DiscoverError(f"没找到 MuMu 的安装目录（正在运行的相关进程：{names}）")
    usable = [i for i in installs if i.adb]
    if not usable:
        raise DiscoverError(f"在 {installs[0].root} 里没找到 adb.exe")
    if len(installs) > 1:
        rep.warn("找到不止一个 MuMu 安装：" + "；".join(str(i.root) for i in installs) + "。挨个问一遍，用正在运行的那个")
    probes: list[dict[str, Any]] = []
    for i in usable:                                          # 排在前面的是有进程在运行的那个安装：它答得出“在运行”就不用再问别的了
        probes.append(_probe(i))
        if probes[-1]["running"]:
            break
    rep.put("mumu_info_raw", [x for p in probes for x in p["raw"]])
    pick = probes[-1] if probes[-1]["running"] else None
    if pick is None and all(p["infos"] for p in probes):      # 每个安装的命令行工具都答得上话，都说没有实例在运行
        for p in probes:
            for i, v in sorted(p["infos"].items()):
                rep.info(f"实例 {i}：{v.get('name', '')}　未启动　ADB {v.get('adb_host_ip', '-')}:{v.get('adb_port', '-')}")
        raise DiscoverError("模拟器没有在运行。请先打开 MuMu、启动公主连结，再来跑一次")
    if pick is None:                                          # 没有哪个说得出“在运行”：用问不出东西的那个，按端口去试
        pick = next((p for p in probes if not p["infos"]), probes[0])
    ins, cli, infos, running = pick["ins"], pick["cli"], pick["infos"], pick["running"]
    rep.ok(f"MuMu 安装目录：{ins.root}（线索：{'、'.join(dict.fromkeys(ins.sources))}）")
    if ins.version:
        rep.info(f"注册表里登记的版本：{ins.version}")
    if ins.vms:
        rep.info("实例数据文件夹：" + "、".join(ins.vms))
    rep.info(f"adb：{ins.adb[0]}")
    if not ins.cli:
        rep.warn("没找到命令行工具（mumu-cli.exe / MuMuManager.exe），实例信息只能靠猜")
    elif cli is not None:
        rep.info(f"命令行工具：{cli}")
    rep.info("截图接口 DLL：" + ("、".join(str(d.relative_to(ins.root)) for d in ins.dlls) if ins.dlls else "没找到"))
    rep.put("mumu_infos", infos)
    for i, v in sorted(infos.items()):
        state = "运行中" if i in running else "未启动"
        rep.info(f"实例 {i}：{v.get('name', '')}　{state}　ADB {v.get('adb_host_ip', '-')}:{v.get('adb_port', '-')}")

    # ---- 该连哪个端口 ----
    candidates: list[tuple[int, str]] = []
    for i, v in sorted(running.items()):
        if v.get("adb_port"):
            candidates.append((i, f"{v.get('adb_host_ip') or '127.0.0.1'}:{v['adb_port']}"))
    guessed = not candidates
    if guessed:
        ports: dict[int, int] = {}
        for p in [pick] + [q for q in probes if q is not pick]:
            for i, port in mumu.config_ports(p["ins"].root).items():
                ports.setdefault(i, port)
        rep.put("mumu_config_ports", ports)
        candidates = [(i, f"127.0.0.1:{port}") for i, port in sorted(ports.items())]
        have = {sr for _i, sr in candidates}
        candidates += [(_port_index(port), f"127.0.0.1:{port}") for port in DEFAULT_PORTS if f"127.0.0.1:{port}" not in have]
        rep.warn("没从命令行工具拿到 ADB 端口，" + (f"先按 MuMu 配置文件里登记的端口试（{'、'.join(str(v) for _k, v in sorted(ports.items()))}），再" if ports else "改")
                 + "试 MuMu 常用的端口（16384 起、每多开一个加 32，还有 7555 / 5555）")

    # ---- ADB ----
    adb = Adb(ins.adb[0])
    adb.start_server()
    chosen: Target | None = None
    tried = []
    for idx, serial in candidates:
        adb_i = Adb(ins.adb[0], serial)
        msg = adb_i.connect()
        refused = bool(_REFUSED.search(msg or ""))
        st = ""
        if not refused:
            for n in range(4):  # 刚连上时偶尔会先显示 offline，等一下再看
                st = adb_i.state()
                if st.strip() == "device":
                    break
                if n == 1 and "offline" in st:           # 一直是 offline：断开重连一次（只动这一个地址，不碰别的设备）
                    adb_i.text(["disconnect", serial], 10.0, use_serial=False)
                    msg = adb_i.connect()
                time.sleep(1.0)
        tried.append({"index": idx, "serial": serial, "connect": msg, "state": st, "refused": refused})
        if st.strip() != "device":
            if not (guessed and refused):                # 挨个试端口时，“没人在听”的那些最后合起来说一句，不一条条刷屏
                rep.warn(f"ADB 连接 {serial}：{msg or '无输出'}（状态 {st or '未知'}）")
            continue
        rep.ok(f"ADB 已连上 {serial}")
        t = Target(install=ins, cli=cli, adb=adb_i, index=idx, serial=serial, info=infos.get(idx, {}), all_infos=infos)
        _read_android(t)
        if chosen is None or (t.games and not chosen.games):
            chosen = t
        if chosen.games:
            break
    rep.put("adb_tried", tried)
    rep.put("adb_devices", adb.devices())
    if chosen is None:
        dead = [x["serial"].rsplit(":", 1)[-1] for x in tried if x["refused"]]
        odd = [f"{x['serial'].rsplit(':', 1)[-1]}（{(x['state'] or x['connect'] or '没有回应').strip().splitlines()[0][:40]}）" for x in tried if not x["refused"]]
        what = "；".join(x for x in (("端口 " + "、".join(dead) + " 没有东西在听" if dead else ""), ("、".join(odd) if odd else "")) if x)
        no_proc = not clues.get("processes")
        raise DiscoverError(
            f"ADB 连不上模拟器（{what}）。"
            + ("没看到 MuMu 的进程——模拟器是不是没开？" if no_proc else "")
            + "常见原因：① MuMu 没开着，或者刚打开、安卓还没启动完；② 在 MuMu 设置里改了“ADB 调试”以后没有重启模拟器；"
              "③ 别的模拟器、手机助手自带的 adb 在抢，把它们关掉再试"
            + ("；④ 电脑上有不止一个 MuMu（" + "；".join(str(i.root) for i in installs) + "），这次用的是 " + str(ins.root) if len(installs) > 1 else ""))
    return chosen


def _read_android(t: Target) -> None:
    a = t.adb
    t.android = a.getprop("ro.build.version.release")
    try:
        t.sdk = int(a.getprop("ro.build.version.sdk") or 0)
    except ValueError:
        t.sdk = 0
    m = re.findall(r"(\d+)x(\d+)", a.shell("wm size"))
    if m:
        w, h = map(int, m[-1])
        t.size = (w, h)
    m2 = re.findall(r"(\d+)", a.shell("wm density"))
    if m2:
        t.density = int(m2[-1])
    pk = a.shell("pm list packages", 30.0)
    t.games = sorted({ln.split(":", 1)[1].strip() for ln in pk.splitlines() if ln.startswith("package:") and GAME_HINT.search(ln)})
    t.foreground = foreground_app(a)


def front_of(out: str) -> str:
    """从 dumpsys 的「ResumedActivity」那几行里找出整台最前面的应用（包名/Activity）。
    后台保活开着时每个画面各有一行 topResumedActivity，整台的最前面是单独一行「ResumedActivity:」：有这一行就用它。"""
    hits = [(ln.strip().startswith("ResumedActivity"), m.group(1)) for ln in (out or "").splitlines()
            if (m := re.search(r"u\d+\s+([\w.]+/[\w.$]+)", ln))]
    return next((h for whole, h in hits if whole), hits[0][1] if hits else "")


def foreground_app(adb: Adb) -> str:
    """当前在最前面的应用（包名/Activity）。"""
    front = front_of(adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 20.0))
    if front:
        return front
    out = adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'", 20.0)
    m = re.search(r"\s([\w.]+/[\w.$]+)[\s}]", out)
    return m.group(1) if m else ""


def choose_game(t: Target, nemu: NemuIpc | None) -> None:
    """一个模拟器里装了好几个公主连结（B 服、各家渠道服）时，用正在打开的那个（2026-12-31 用户定的）。
    以前只要装着 B 服就永远用 B 服：开着渠道服去扫描，截到的是 MuMu 的桌面（排查包 165024）；B 服也开着的话，操作的就是 B 服的号。
    · 后台保活开着：每个应用各有一个画面，编号大于 0；0 是桌面，没开着的问出来是负数。只开着一个就是它，开着几个用整台最前面的那个。
    · 后台保活关着：只有一个画面，问谁都是 0，最前面的是谁就用谁。
    · 一个都没开着，或者开着几个、最前面的又不是它们：不猜，停下来说清楚——猜错了用的是别的账号，门票也花在那边。"""
    mine, t.picked, t.unclear, t.choice = t.mine, "", "", {}
    if len(mine) <= 1:
        return
    front, where = t.foreground.split("/", 1)[0], {}
    for g in mine if nemu is not None else []:
        try:
            where[g] = nemu.get_display_id(g)
        except Exception as e:  # noqa: BLE001
            where[g] = f"{type(e).__name__}: {e}"
    own = [g for g, v in where.items() if isinstance(v, int) and v > 0]
    if len(own) == 1:
        t.picked = own[0]
    elif front in (own or mine):
        t.picked = front
    else:
        names = "、".join(server_name(g) for g in own or mine)
        t.unclear = (f"这个模拟器里同时开着 {len(own)} 个公主连结（{names}），分不清该用哪个，怕用错账号，先停下。把不用的关掉，只留要用的那个，再开始" if own else
                     f"这个模拟器里装了 {len(mine)} 个公主连结（{names}），现在哪个都没开在最前面，不知道该用哪个。先打开要用的那个，停到该停的画面，再开始")
    t.choice = {"installed": mine, "front": front, "display": where, "picked": t.picked}


# ---------------------------------------------------------------- MuMu 截图接口


def nemu_candidates(t: Target) -> list[tuple[Path, Path]]:
    """(DLL, 传给 nemu_connect 的目录) 的尝试顺序：安卓版本对得上的 DLL 优先。"""
    major = (t.android or "").split(".")[0]

    def rank(p: Path) -> int:
        s = str(p).lower().replace("/", "\\")
        return 0 if major and f"\\{major}.0\\" in s else 1

    res = []
    for dll in sorted(t.install.dlls, key=rank):
        folders = [t.install.root]
        try:
            folders.append(dll.parents[2])
        except IndexError:
            pass
        seen = set()
        for f in folders:
            k = os.path.normcase(str(f))
            if k not in seen:
                seen.add(k)
                res.append((dll, f))
    return res


NEMU_ROUNDS = 3               # 接口连不上：一共试几轮（模拟器刚打开时接口还没准备好，过一会儿就连上了）
NEMU_WAIT = 2.0               # 两轮之间等几秒
NOT_READY = "nemu_connect 返回 0（连接失败）"


def _try_nemu(t: Target, dll: Path, folder: Path, rec: dict[str, Any]) -> NemuIpc | None:
    n = NemuIpc(dll).load()
    if not n.connect(folder, t.index):
        rec["result"] = NOT_READY
        return None
    rec["handle"] = n.handle
    choose_game(t, n)
    if t.game:
        try:
            did = n.get_display_id(t.game)
            rec["display_id_for_game"] = did
            if did is not None and did >= 0:
                n.display_id = did
            n.away = did is not None and did < 0          # 游戏还没开着：开了以后再跟过去（Device._follow_game）
        except Exception as e:  # noqa: BLE001
            rec["display_id_error"] = f"{type(e).__name__}: {e}"
    try:
        call_with_timeout(n.resolution, 10.0)
    except Exception as e:  # noqa: BLE001
        rec["resolution_error"] = f"{type(e).__name__}: {e}"
        if n.display_id == 0:
            raise
        n.display_id = 0
        call_with_timeout(n.resolution, 10.0)
    rec["resolution"] = [n.width, n.height]
    rec["display_id_used"] = n.display_id
    call_with_timeout(n.capture, 10.0)  # 真截一张，确认这条路是通的（卡住也只等 10 秒）
    rec["result"] = "成功"
    return n


def open_nemu(t: Target, rep: Any) -> NemuIpc | None:
    """连上 MuMu 的截图接口。失败返回 None，原因写进日志（nemu_trouble）。"""
    attempts: list[dict[str, Any]] = []
    rep.put("nemu_attempts", attempts)
    todo = nemu_candidates(t)
    for turn in range(NEMU_ROUNDS):
        again = []
        for dll, folder in todo:
            rec: dict[str, Any] = {"dll": str(dll), "folder": str(folder), "index": t.index}
            attempts.append(rec)
            try:
                n = _try_nemu(t, dll, folder, rec)
                if n is not None:
                    return n
                again.append((dll, folder))          # 接口文件是好的，只是没连上：过一会儿再试
            except Exception as e:  # noqa: BLE001
                rec["result"] = f"{type(e).__name__}: {e}"
        todo = again
        if not todo or turn == NEMU_ROUNDS - 1:
            break
        time.sleep(NEMU_WAIT)
    for line in nemu_trouble(t, attempts):
        rep.warn(line)
    return None


def _short(root: Path, path: str) -> str:
    try:
        return str(Path(path).relative_to(root))
    except ValueError:
        return path


def nemu_trouble(t: Target, attempts: list[dict[str, Any]]) -> list[str]:
    """接口没连上时写进日志的几行：MuMu 是什么版本、试了哪个接口文件、各是什么结果、可以怎么办。"""
    root = t.install.root
    who = f"MuMu {t.install.version or '（版本认不出）'}，安卓 {t.android or '？'}，第 {t.index} 个实例，装在 {root}"
    if not attempts:
        return [f"MuMu 自带的截图 / 触摸接口没连上：安装文件夹里没找到接口文件 {mumu.DLL_NAME}（{who}）。把 MuMu 更新到最新版，或者重装一遍再试。"]
    seen: dict[str, int] = {}
    for a in attempts:
        key = f"{_short(root, a['dll'])}（目录参数 {_short(root, a['folder']) if a['folder'] != str(root) else '安装目录'}）：{a.get('result', '没有结果')}"
        seen[key] = seen.get(key, 0) + 1
    out = [f"MuMu 自带的截图 / 触摸接口没连上（{who}）。"]
    out += [f"  试过 {k}" + (f"，{n} 次都这样" if n > 1 else "") for k, n in seen.items()]
    now, old = mumu.stale_instances(t.install.vms, t.index, t.android)
    if old:
        out.append(f"  多半是 MuMu 更新以后留下的旧实例挡着：{root / 'vms'} 里现在用的是「{now}」，另外还有「{'」「'.join(old)}」，也是第 {t.index} 个，"
                   "MuMu 的接口按序号找，会找错。先把 MuMu 整个退出，把旧的那个文件夹挪到别的地方（先别删，里面是旧实例的数据），再打开 MuMu 试。")
    elif any(a.get("result") == NOT_READY for a in attempts):
        out.append("  可以试：① 把 MuMu 整个退出（右下角托盘里也退掉）再打开，等安卓桌面出来以后再开始；② MuMu 更新以后原来的实例可能坏了："
                   "在 MuMu 里新建一个实例、装上游戏，用新的那个；③ 都不行就把 MuMu 更新到最新版或者重装。")
    return out


# ---------------------------------------------------------------- 统一的截图入口


class Grabber:
    """按“MuMu 接口 → ADB 原始 → ADB PNG”的顺序挑一个能用的截图方式。"""

    def __init__(self, t: Target, nemu: NemuIpc | None):
        self.t = t
        self.nemu = nemu
        self.name = ""
        self._fn: Any = None

    def pick(self, rep: Any | None = None) -> bool:
        options = []
        if self.nemu is not None:
            options.append(("MuMu 接口", self.nemu.capture))
        options.append(("ADB 原始", self.t.adb.screencap_raw))
        options.append(("ADB PNG", self.t.adb.screencap_png))
        for name, fn in options:
            try:
                img = fn()
                if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
                    self.name, self._fn = name, fn
                    return True
            except Exception as e:  # noqa: BLE001
                if rep is not None:
                    rep.warn(f"截图方式「{name}」不可用：{type(e).__name__}: {e}")
        return False

    def grab(self) -> np.ndarray:
        return self._fn()


def bench(fn: Any, n: int, warmup: int = 1) -> tuple[list[float], Any]:
    """连续调用 n 次，返回每次耗时（毫秒）和最后一次的结果。"""
    out = None
    for _ in range(warmup):
        out = fn()
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        out = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return times, out


def stats(times: list[float]) -> dict[str, float]:
    if not times:
        return {}
    s = sorted(times)
    return {
        "n": len(s),
        "median": round(s[len(s) // 2], 2),
        "min": round(s[0], 2),
        "max": round(s[-1], 2),
        "p90": round(s[min(len(s) - 1, int(len(s) * 0.9))], 2),
    }
