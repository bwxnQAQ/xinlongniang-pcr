"""界面后台里管模拟程序的那一块：窗口一打开就在后台把 PCRCalculator 的模拟程序开起来（第一次要加载数据），
准备好了先热身；窗口关掉时关掉它。跑迷宫、扫描这些功能的子程序直接接上这一个用（见 longniang_pcr/sim/simulator.py）。

还管：首次设置时下载模拟程序（下载前在界面上写明来源、大小、许可证，同意要你自己点）、本地导入（连不上 GitHub、手里已经有包的，
把包放进程序文件夹里的「导入」再点「开始导入」，2026-12-06 用户要的）、换成你自己装好的那一份、
每次打开界面查一次有没有新版：有就自动换（2026-12-05 用户定，不再弹窗问）——后台下新版 → 体检 → 通过了才换过去，旧版留着，不行就退回去（见 _sync）。
新版的许可证和你同意过的那一份不一样、或者用的是你自己装的那一份时不自动换，照以前那样弹窗问。
界面上：开发版有「模拟和账号」那一栏；正式版没有那一栏，只有状态下面「模拟」那一行——下载、同步、重启都是点那一行。
"""
from __future__ import annotations

import os
import threading
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import config, paths, reasons
from longniang_pcr.account import profiles
from longniang_pcr.account.store import Account
from longniang_pcr.sim import cache as CA
from longniang_pcr.sim import install
from longniang_pcr import sizes as SZ
from longniang_pcr.sim.server import find_exe
from longniang_pcr.sim.gamedata import update_mark
from longniang_pcr.sim.netwatch import jp_reachable
from longniang_pcr.sim.simulator import OFF, PREPARING, READY, SimDown, Simulator, cn_time_text

class NotInstalled(Exception):
    """装模拟程序没成：原因已经写成给人看的话了。"""


class Cancelled(Exception):
    """换新版换到一半，点了「先不换」。"""


FETCHING = ("download", "sync", "import")       # 在下载 / 换新版 / 导入模拟程序：这段时间功能都不能开、不能重启它
NO_JP = "换它要连日服的服务器，现在连不上，开着代理再打开一次就会换"
HUNG_MAX = 8                                   # 刚换上的新版，第一次热身里有这么多场不是因为在下资源、就是算不完（一场要等满 60 秒）：这一版有毛病，退回去
FAIL_SHARE = 0.1                               # 刚换上的新版，第一次热身里这么多成的战斗它说算不了（不是没下载成）：也退回去


def install_trouble(e: BaseException, local: bool) -> str:
    """下载、取出的时候出的错：说给人听的一句话。local = 本地导入的那个包。"""
    if isinstance(e, zipfile.BadZipFile) or "没有 server 文件夹" in str(e):
        what = "「导入」里的那个包不对" if local else "下载下来的包不对"
        return reasons.of_error(what, e, ("没下载完整；下的是源码包（Source code），不是名字以「win-x64.zip」结尾的那个",
                                          "重新下载名字以「win-x64.zip」结尾的那个，不用解压，放进「导入」再点一次" if local else "再点一次「下载」"))
    if "被叫停了" in str(e):
        return "下载被停下了（关了窗口、或者又点了别的）。要装就再点一次"
    return reasons.of_error("下载、取出 PCRCalculator 的时候出错了", e, None if local else reasons.of_network(e))


class SimKeeper:
    def __init__(self, root: Path, note: Callable[[str], None] = print, busy: Callable[[], bool] = lambda: False,
                 cfg_loader: Callable[[], dict] = config.load, jp_check: Callable[[], bool | None] = jp_reachable):
        self.root, self._say, self.busy, self.cfg_loader, self.jp_check = Path(root), note, busy, cfg_loader, jp_check
        self.idle_every = 5.0                      # 等没有功能在跑的时候，隔这么久看一次
        self.sim: Simulator | None = None
        self.lock = threading.RLock()
        self.phase = "还没启动"                    # 给界面看的一句话
        self.state = OFF
        self.reason = ""
        self.missing = False                       # 还没有 PCRCalculator 的模拟程序（首次设置要下载）
        self.waited = 0.0
        self.warm = (0, 0)                         # 热身 已做 / 一共
        self.warm_net = ""                         # 热身时下载资源的进度（一句话，没下过东西是空串）
        self.warm_error = ""                       # 界面这边的热身没做完：为什么（做完了、或者跑迷宫那边热好了，就不提）
        self._warm_seen: tuple = ()                # 共用记录里热身好了没有：(状态文件和账号文件的修改时间, 端口) → 结果，一秒看好几次，不用每次都算
        self.job = ""                              # 正在做的事：start / warm / download / sync / import
        self.download = {"done": 0, "total": 0}
        self.update: dict[str, Any] = {}
        self.auto = "pending"                      # 有新版时自动同步吗：pending 还没定，别的见 auto_sync 的返回
        self.getting: dict[str, Any] = {}          # 在后台下的新版：{"version", "done", "total"}（原来的照常用）；没在下是空的
        self.hold = ""                             # 有新版、这次先不换：为什么
        self.trial = False                         # 正在热身的是刚换上的新版，第一次热身还没做完过（这时候也能点「先不换」）
        self._cancel = threading.Event()           # 换新版换到一半，点了「先不换」
        self._drop = threading.Event()             # 后台在下新版，你又自己导入了一份：后台的不下了
        self.last_error = ""
        self._stop_warm = threading.Event()
        self._closing = threading.Event()
        self._disk: dict[str, Any] = {}            # 模拟结果缓存多大、那个盘还剩多少（一分钟看一次，见 disk）
        self._disk_at = 0.0

    def note(self, text: str) -> None:
        """说给界面听，同时记进 logs/模拟安装.log。"""
        self._say(text)
        self.log(text)

    def log(self, text: str) -> None:
        """模拟程序的启动、下载、取出、体检、热身，每一步和出错的原因记在 logs/模拟安装.log（排查「第一次装没成」这类问题；
        超过 300 KB 换一个新文件，旧的留一份）。只记不说的细节也走这里。"""
        try:
            f = self.root / "logs" / "模拟安装.log"
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.is_file() and f.stat().st_size > 300_000:
                f.replace(f.with_name("模拟安装.旧.log"))
            with open(f, "a", encoding="utf-8") as out:
                out.write(time.strftime("%m-%d %H:%M:%S ") + str(text).strip() + "\n")
        except OSError:
            pass

    # ---------------------------------------------------------------- 启动、热身、关闭
    def start_async(self) -> None:
        threading.Thread(target=self._start, name="sim-start", daemon=True).start()
        threading.Thread(target=self._check_update, name="sim-update", daemon=True).start()

    def _start(self) -> None:
        with self.lock:
            if self.job:
                return
            self.job = "start"
        bad = "启动到一半断了"
        try:
            bad = self._start_now()
        finally:
            with self.lock:
                if self.job == "start":
                    self.job = ""
        if not bad:
            self.warm_async()
        elif not self.missing and not self._closing.is_set():
            self._go_back("起不来：" + bad)

    def _start_now(self) -> str:
        """把现在该用的那一份开起来。准备好了返回空串；没开成返回一句话（出了什么事），细的写在 self.reason。"""
        try:
            cfg = self.cfg_loader()
            where = install.server_dir(cfg)
            if not where or find_exe(where) is None:
                back = install.recover(cfg)          # 记录丢了、可装好过的那一份还完整：接着用它，不叫人重新下载
                if back:
                    self.note(f"  装好的记录对不上了（{where or '没有记录'}），接着用装好过、体检通过过的 {back['tag']}：{back['server_dir']}")
                    where = back["server_dir"]
                else:
                    why, lines = install.why_missing(cfg)
                    self.log("  找不到模拟程序：" + why)
                    for line in lines:
                        self.log("    " + line)
                    self.missing = True
                    self.state, self.phase = OFF, "没接模拟：" + why
                    self.reason = why
                    return why
            self.missing = False
            self.state, self.phase, self.reason = PREPARING, "模拟正在准备", ""
            sim = Simulator(cfg, None)
            t0 = time.time()

            def tick(w: float) -> None:
                self.waited = w
            ok = sim.start(tick=tick, cancel=self._closing.is_set)
            self.waited = time.time() - t0
            with self.lock:
                if not self._closing.is_set():
                    self.sim = sim
            if self._closing.is_set():           # 正在启动的时候窗口关了
                sim.close()
                self.state, self.phase = OFF, "已关闭"
                return "窗口关了"
            if not ok:
                self.state, self.phase, self.reason = OFF, "没接模拟", sim.status.reason
                self.note(f"  没接模拟：{sim.status.reason}")
                return reasons.gist(sim.status.reason) or "没说为什么"
            self.state, self.phase = READY, "在"
            self.note(f"  模拟程序准备好了：PCRCalculator {sim.status.version or '（版本认不出）'}，国服数据 {cn_time_text(sim.status.cn_version)}，"
                      f"加载用了 {sim.status.ready_seconds} 秒。")
            return ""
        except Exception as e:  # noqa: BLE001 —— 启动出错：写明原因（界面上能看到），不要一直停在「正在准备」
            self.state, self.phase = OFF, "没接模拟"
            self.reason = self.last_error = reasons.of_error("模拟程序启动出错", e)
            self.note("  ! " + self.reason)
            try:
                (paths.logs_dir() / "模拟启动出错.log").write_text(time.strftime("%Y-%m-%d %H:%M:%S\n") + traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            return reasons.gist(self.reason)

    def account(self) -> Account | None:
        try:
            return Account.load(profiles.active_path(self.root))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def warm_async(self) -> None:
        """有账号数据才热身（热身要用账号里的角色）。"""
        with self.lock:
            sim = self.sim
            if sim is None or not sim.ready or self.job:
                return
            acc = self.account()
            if acc is None or not acc.units:
                return
            self.job = "warm"
        self._stop_warm.clear()
        threading.Thread(target=self._warm, args=(sim, acc), name="sim-warm", daemon=True).start()

    def _warm(self, sim: Simulator, acc: Account) -> None:
        self.warm_error, self.warm_net = "", ""
        logged = [time.time(), 0]
        trial, bad = 0, ""                               # 刚换上的新版（第几次开始热身；0 = 不是）：热身做完才算它能用，没做完就出了问题退回原来的那一版

        def halted() -> bool:
            return self._stop_warm.is_set() or self._closing.is_set()

        def give_up() -> str:                             # 新版的第一次热身要不要半路放弃：为什么；不用返回空串
            if not trial:
                return ""
            if self._cancel.is_set():
                return "热身到一半，你点了先不换"
            n = sim.net.hung if sim.net is not None else 0
            return f"热身里有 {n} 场战斗一直算不完" if n >= HUNG_MAX else ""
        try:
            trial = install.trial_begin()
            self._cancel.clear()
            self.trial = trial > 0
            if trial > install.TRIALS:
                bad = f"开始热身 {install.TRIALS} 次都没做完"
                return
            difficulty = int((self.cfg_loader().get("maze") or {}).get("difficulty", 5) or 5)
            t0 = time.time()

            def prog(done: int, total: int) -> None:
                self.warm = (done, total)
                net = sim.net
                if net is not None and net.files:
                    self.warm_net = f"已下载资源 {net.files} 个（{SZ.mb(net.bytes)} MB）"
                    if time.time() - logged[0] >= 60 and net.files != logged[1]:      # 模拟安装.log 里一分钟记一笔下载进度（排查用）
                        logged[:] = [time.time(), net.files]
                        self.log(f"  热身 {done}/{total} 场，{net.brief()}")
            ok = sim.warm_up(acc, difficulty, progress=prog, stop=lambda: halted() or bool(give_up()))
            if not ok:
                bad = give_up()
            if ok:
                got = f"，这一次下载了 {sim.net.files} 个资源文件（{SZ.mb(sim.net.bytes)} MB）" if sim.net is not None and sim.net.files else ""
                self.note(f"  模拟程序热身好了（{time.time() - t0:.0f} 秒{got}）。")
                if sim.warm_report is not None and sim.warm_report.text():
                    self.note(f"  热身：{sim.warm_report.text()}")
                if sim.warm_failed:
                    self.note(f"  ! 热身里有 {sim.warm_failed} 场没打成：{reasons.of_warm(sim.net.why if sim.net else '')}不挡着用，真用到时模拟程序会再下。")
                if trial:
                    bad = self._cannot(sim)
                    if not bad:
                        install.prove()
            if sim.cache.error:                    # 模拟结果存不进缓存（盘满了之类）：热身照样做完，说一句为什么、怎么办
                self.note("  ! " + sim.cache.error)
        except SimDown as e:                       # 模拟程序退出了、资源连着下不成、很久没动静：原因写在界面「模拟」那一行
            if not halted():                       # 换新版、关窗口时把它关掉的：不是出了问题
                bad = "热身没做完：" + reasons.gist(e)
                self.warm_error = reasons.first(e)
                self.last_error = f"热身没做完：{e}"
                self.note("  ! " + self.last_error)
                for line in reasons.lines(e):
                    self.note("    " + line)
        except Exception as e:  # noqa: BLE001 —— 热身出错不影响别的：记一笔
            bad = "热身出错"
            self.warm_error = reasons.of_exception(e)[0]
            self.last_error = reasons.of_error("热身出错", e)
            self.note("  ! " + self.last_error)
        finally:
            back = bool(trial and bad and not halted())
            self.trial = False
            if back:
                self.state = PREPARING             # 先挡住功能：马上要换回原来的那一版
            with self.lock:
                if self.job == "warm":
                    self.job = ""
            if back and not self._go_back(bad):
                self.state = READY

    @staticmethod
    def _cannot(sim: Simulator) -> str:
        """热身做完了，是不是有很多场它算不了（接口、数据对不上，这一版用不了）。没下下来的、等资源等满 60 秒的不算它的错。"""
        net, rep = sim.net, sim.warm_report
        if net is None or rep is None or not rep.battles or net.gave_up:
            return ""
        n = sim.warm_failed - (net.stuck_battles - net.hung)
        return f"热身的 {rep.battles} 场战斗里有 {n} 场它算不了" if n > max(5.0, rep.battles * FAIL_SHARE) else ""

    def stop(self) -> None:
        self._closing.set()
        self._stop_warm.set()
        with self.lock:
            sim, self.sim = self.sim, None
        if sim is not None:
            sim.close()
        self.state, self.phase = OFF, "已关闭"

    def restart(self) -> tuple[bool, str]:
        if self.busy():
            return False, "有功能在运行，先等它结束"
        if self.job in FETCHING:
            return False, "正在下载 / 导入，等它弄完"
        self._stop_warm.set()
        for _ in range(100):
            if self.job not in ("warm",):
                break
            time.sleep(0.1)
        with self.lock:
            sim, self.sim = self.sim, None
        if sim is not None:
            sim.close()
        self._closing.clear()
        self.start_async()
        return True, ""

    # ---------------------------------------------------------------- 换文件夹、下载、同步
    def use_folder(self, folder: str) -> tuple[bool, str]:
        folder = folder.strip().strip('"')
        if not folder:
            config.save_patch({"sim": {"server_dir": ""}})
            return self.restart()
        info = find_exe(folder)
        if info is None:
            return False, "这个文件夹里（和它下面的 server 里）没找到 PCRCalculatorServer.exe"
        config.save_patch({"sim": {"server_dir": str(info.folder)}})
        ok, msg = self.restart()
        return ok, msg or f"换成了：{info.folder}"

    def _known(self) -> "install.Release | None":
        """这一次打开界面已经查到的新版（不用再问一次 GitHub：国内时通时不通，下好了却因为又问不到换不了就白下了）。没有返回 None。"""
        d = (self.update or {}).get("release") or {}
        if not (self.update or {}).get("newer") or not d.get("tag"):
            return None
        return install.Release(**{k: v for k, v in d.items() if k in install.Release.__dataclass_fields__})

    def release(self) -> dict[str, Any]:
        """下载前给界面看的：最新版的版本、大小、来源、许可证（原文从 GitHub 取，取不到就只给链接）。"""
        try:
            rel = self._known() or install.latest_release()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": reasons.of_error("查不到 PCRCalculator 的发布页", e, reasons.of_network(e))}
        return {"ok": True, "tag": rel.tag, "version": rel.version, "asset": rel.asset_name, "size_mb": SZ.mb(rel.size, 1),
                "url": rel.asset_url, "source": install.SOURCE_URL, "license_name": install.LICENSE_NAME,
                "license_url": install.LICENSE_URL.format(tag=rel.tag), "license": install.fetch_license(rel.tag)[:20000],
                "ready": install.extracted(rel) is not None}

    def _close_sim(self) -> None:
        self._stop_warm.set()
        with self.lock:
            sim, self.sim = self.sim, None
        if sim is not None:
            sim.close()

    # ---- 本地导入（2026-12-06 用户要的）----
    def import_info(self) -> dict[str, Any]:
        """「本地导入」那几步要用的：「导入」文件夹在哪、去哪下载包、现在知道的最新版叫什么、许可证。不联网（最新版用上次查到的）。"""
        rel = (self.update or {}).get("release") or install.check_memo().get("release") or {}
        tag = str(rel.get("tag") or "")
        found = install.find_local(install.import_dir(self.root))
        return {"ok": True, "dir": str(install.import_dir(self.root)), "page": install.SOURCE_URL + "/releases",
                "asset": str(rel.get("asset_name") or ""), "size_mb": SZ.mb(int(rel.get("size") or 0)) if rel.get("size") else 0,
                "license_name": install.LICENSE_NAME, "license_url": install.LICENSE_URL.format(tag=tag) if tag else install.SOURCE_URL,
                "found": found.path.name if found is not None else ""}

    def open_import(self) -> tuple[bool, str]:
        """建好「导入」文件夹，在资源管理器里打开它。"""
        d = install.import_dir(self.root)
        try:
            d.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(d))                     # noqa: S606 —— 只是打开一个文件夹给你放东西
                return True, ""
        except OSError as e:
            return False, f"打不开「导入」文件夹：{e}（它在 {d}）"
        return True, f"「导入」文件夹在：{d}"

    def import_local(self) -> tuple[bool, str]:
        """「导入」里找到 PCRCalculator 的包就开始导入（后台做：取出、体检、通过了才换过去）。"""
        if self.busy():
            return False, "有功能在运行，先等它结束"
        local = install.find_local(install.import_dir(self.root))
        if local is None:
            return False, ("「导入」文件夹里没找到 PCRCalculator 的包。要放的是 PCRCalculator 发布页上名字以「win-x64.zip」结尾的压缩包"
                           "（不用解压），或者把它解压出来的整个文件夹放进去。源码包（Source code）不行。\n\n「导入」文件夹在："
                           + str(install.import_dir(self.root)))
        with self.lock:
            if self.job in FETCHING:
                return False, "已经在下载 / 导入了"
            self._drop.set()
            self.job = "import"
        threading.Thread(target=self._install, args=(local,), name="sim-import", daemon=True).start()
        return True, f"找到了 {local.path.name}（PCRCalculator {local.release.version}），开始导入。"

    def install_latest(self, sync: bool = False) -> tuple[bool, str]:
        """sync=False：首次下载（还没有模拟程序，或者重新下载），弄完以前什么都做不了。sync=True：你点的「换到新版」（见 _sync），下载的时候原来的照常用。"""
        if self.busy():
            return False, "有功能在运行，先等它结束"
        with self.lock:
            if self.job in FETCHING or self.getting:
                return False, "已经在下载 / 导入了"
            if sync:
                self.getting = {"version": "", "done": 0, "total": 0}
            else:
                self.job = "download"
        threading.Thread(target=self._sync if sync else self._install, name="sim-install", daemon=True).start()
        return True, ""

    def _install(self, local: "install.Local | None" = None) -> None:
        """装模拟程序：local 是 None 就从官方发布页下载；给了就用「导入」里找到的那个包。取出来以后体检、通过了才换过去，两种一样。"""
        old_dir = install.server_dir(self.cfg_loader())
        self._cancel.clear()
        try:
            if local is not None:
                rel = local.release
                self.phase = f"正在导入 PCRCalculator {rel.version}"
                self.note(f"  本地导入 PCRCalculator {rel.version}：{local.path}（{'压缩包' if local.kind == 'zip' else '文件夹'}）")
                lic = install.local_license(local) or (install.fetch_license(rel.tag) if rel.tag.startswith("v") else "")
                self._close_sim()                         # 导入的可能就是正在用的那一版：先关掉它再换文件
                self.phase = "正在取出模拟程序"
                folder = install.install_local(local, lic)
                self.log(f"  取出来了：{folder}")
                self.note("  导入好以后，「导入」里的那个包可以删掉（新龙娘pcr 不动它）。")
            else:
                rel = self._known() or install.latest_release()
                self.phase = f"正在下载 PCRCalculator {rel.version}"
                folder = self._fetch(rel, self.download)
            self._try_out(rel, folder, old_dir, "正在体检新版")
        except Exception as e:  # noqa: BLE001 —— 下载、体检失败：继续用原来的
            self._not_installed(e, old_dir, local is not None)
        finally:
            self._job_done()

    def _job_done(self) -> None:
        """装、换弄完了（成没成都一样）：把现在该用的那一份开起来。窗口正在关的时候不再开。"""
        with self.lock:
            self.job = ""
            self.download = {"done": 0, "total": 0}
        if not self._closing.is_set():
            self.start_async()

    def _fetch(self, rel: "install.Release", seen: dict[str, Any]) -> Path:
        """下载这一版、取出 server 文件夹。seen：下了多少写在这里（界面看它）。上次下好、取出来了的直接用，不再下载一遍。"""
        folder = install.extracted(rel)
        if folder is not None:
            self.note(f"  PCRCalculator {rel.version} 上次已经下载、取出来了，直接用：{folder}")
            return folder
        self.note(f"  下载 PCRCalculator {rel.version}：{rel.asset_url}（{SZ.mb(rel.size)} MB）")
        lic = install.fetch_license(rel.tag)

        def prog(done: int, total: int) -> None:
            seen.update(done=done, total=total)
        t0 = time.time()
        zp = install.download(rel, prog, stop=lambda: self._closing.is_set() or self._drop.is_set())
        self.log(f"  下载完了：{SZ.mb(zp.stat().st_size)} MB，{time.time() - t0:.0f} 秒")
        if self.job == "download":
            self.phase = "正在取出模拟程序"
        folder = install.extract_server(zp, rel, lic)
        self.log(f"  取出来了：{folder}")
        try:
            zp.unlink()
        except OSError:
            pass
        return folder

    def _try_out(self, rel: "install.Release", folder: Path, old_dir: str, doing: str, hurry: bool = False) -> None:
        """把取出来的那一份开起来、试算一场（体检），通过了才换过去；没通过抛 NotInstalled。
        doing：界面上写的「正在……」。hurry：换新版的时候用——原来的还能用，连不上服务器就早点放弃，点了「先不换」马上停。"""
        def stop() -> bool:
            return self._closing.is_set() or self._cancel.is_set()
        if not install.has_rainbow(folder):              # 包里哪儿都没有：从官方仓库同一个版本里下这一个文件
            self.phase = "正在补上模拟程序要用的对照表"
            self.note("  " + install.ensure_rainbow(folder, rel.tag, lambda d, t: self.download.update(done=d, total=t)) + "。")
        self.phase = doing
        self._close_sim()                        # 同一时间只开一个模拟程序（各要好几 GB 内存）
        cfg = self.cfg_loader()
        cfg["sim"] = dict(cfg.get("sim") or {}, server_dir=str(folder))
        test = Simulator(cfg, None)
        t0 = time.time()
        self.log("  新版启动（第一次要自己下载游戏数据，会久一点）……")

        def tick(waited: float) -> None:
            self.phase = f"{doing}（{waited:.0f} 秒）"
        try:
            if not test.start(tick=tick, hurry=hurry, cancel=stop):
                raise Cancelled() if stop() else NotInstalled(f"新版起不来：{test.status.reason}")
            self.log(f"  新版起来了：{time.time() - t0:.0f} 秒，数据版本 {'、'.join(test.status.data_versions) or '（没认出来）'}")
            self.phase = f"{doing}（试算）"
            result = install.health_check(test, rel.tag, stop=stop)
        finally:
            test.close()
        if stop():
            raise Cancelled()
        if not result["ok"]:
            raise NotInstalled(f"新版体检没通过：{result['message']}。可能的原因：下载的文件不完整；这一版改了接口，新龙娘pcr 还没跟上。"
                               "怎么办：再点一次试试；还是这样就先用原来的版本，等新龙娘pcr 更新，点「导出排查包」发过来更快")
        install.set_current(rel.tag, folder, prev=install.fallback(old_dir))
        if (self.cfg_loader().get("sim") or {}).get("server_dir"):
            config.save_patch({"sim": {"server_dir": ""}})      # 以后用下载的这一份（你自己装的那一份不动）
        same = bool(old_dir) and Path(old_dir) == Path(folder)          # 装的是同一版（重新下载 / 导入）：原来那一份已经换掉了，不是「留着」
        self.note(f"  PCRCalculator {rel.version} 装好了：{result['message']}。"
                  + ("原来同一版的那一份换成了这一份。" if same else f"旧版留着：{old_dir or '（没有）'}"))
        if not install.on_trial():                # 没有可退的那一份（第一次装）：不用试用
            install.sync_done()
        self.update, self.hold = {}, ""

    def _not_installed(self, e: BaseException, old_dir: str, local: bool) -> str:
        """没装成：说清楚为什么。返回一句话（出了什么事），给「模拟」那一行用。"""
        self.last_error = str(e) if isinstance(e, NotInstalled) else install_trouble(e, local)
        head, _sep, rest = self.last_error.partition("\n")        # 第一行是给人看的；后面几行是英文原文，排查用
        self.note(f"  × 没装成：{head}" + ("" if head.endswith(("。", "）")) else "。") + ("继续用原来那一份。" if old_dir else ""))
        if rest:
            self.note(rest)
        return reasons.gist(head)

    # ---- 换到新版（2027-01-02 重做：PCRCalculator 一出正式的新版，所有玩家的工具都会自己换，先保证不会卡住）----
    # 以前是一打开界面就停掉模拟程序、下载、启动新版，弄完以前什么都做不了；GitHub 慢、连不上日服的人，每次打开都要白等一遍，和卡死了一样。现在：
    # ① 在后台下载，原来的照常用；下到一半断了、关掉了，下次接着下。
    # ② 下好的时候原来的还在启动、热身（反正也做不了别的）就接着换；不是的话留到下次打开界面再换，不打断你。
    # ③ 换之前先看连不连得上日服（新版第一次启动要从那边下数据），连不上这次就不换。
    # ④ 换的时候、换上以后第一次热身的时候，点「模拟」那一行可以先不换；没换成记下来，隔一天、三天再自动试，三次都不成就不再自动试（想换可以自己点）。
    # ⑤ 换过去以后第一次热身没做完就出了问题，自动退回原来的那一版（见 _go_back）。
    def _sync(self, now: bool = True) -> str:
        """换到新版。now=True 是你自己点的；False 是打开界面时自动的（见上面 ②）。
        返回 switched 换好了 / ready 下好了、还没换 / hold 连不上日服、这次不换 / failed 没成 / stopped 点了先不换、或者窗口关了。"""
        self._cancel.clear()
        self._drop.clear()
        try:
            rel = self._known() or install.latest_release()
            folder, had = install.extracted(rel), True
            if folder is None:
                had = False
                self.getting = {"version": rel.version, "done": 0, "total": rel.size}
                folder = self._fetch(rel, self.getting)
            if self.busy() or not (now or had or self.job in ("start", "warm")):
                self.note(f"  PCRCalculator {rel.version} 下好了，下次打开界面的时候换上；想早点换，没有功能在运行的时候点「模拟」那一行。")
                return "ready"
            if self.jp_check() is False:
                self.hold = NO_JP
                self.note(f"  PCRCalculator {rel.version} 下好了，这次先不换：{NO_JP}。原来的照常用。")
                return "hold"
        except Exception as e:  # noqa: BLE001 —— 下载没成：原来的照常用，下次打开界面接着下
            if self._closing.is_set() or self._drop.is_set():
                return "stopped"
            self.hold = "没下载成，下次打开接着下"
            self.last_error = install_trouble(e, False)
            self.note(f"  ! PCRCalculator 新版没下载成，原来的照常用，下次打开界面接着下。{reasons.first(self.last_error)}")
            return "failed"
        finally:
            self.getting = {}
        while True:                                    # 原来的那一份正在启动：等它启动完再关（启动到一半关掉，它的数据文件可能只写了一半）
            with self.lock:
                if self._closing.is_set() or self._drop.is_set():
                    return "stopped"
                if self.busy():                        # 等的时候开始跑功能了：不打断，下次再换
                    return "ready"
                if self.job not in ("start", *FETCHING):
                    doing = f"正在换新版 {rel.version}"        # 界面上那一行很窄，写短一点
                    self.job, self.phase = "sync", doing
                    break
            time.sleep(self.idle_every)
        old_dir = ""
        try:
            old_dir = install.server_dir(self.cfg_loader())
            install.sync_begin(rel.tag)
            self._try_out(rel, folder, old_dir, doing, hurry=True)
            return "switched"
        except Cancelled:
            if not self._closing.is_set():
                self.hold = "你点了先不换"
                install.sync_failed(rel.tag, self.hold)
                self.note(f"  先不换 PCRCalculator {rel.version}，接着用原来那一份。想换的时候点「模拟」那一行。")
            return "stopped"
        except Exception as e:  # noqa: BLE001 —— 起不来、体检没过：继续用原来的，隔一阵再自动试
            self.hold = "上次没换成：" + self._not_installed(e, old_dir, False)
            install.sync_failed(rel.tag, self.hold)
            return "failed"
        finally:
            self._job_done()

    def cancel_sync(self) -> tuple[bool, str]:
        """正在换新版（或者换上了、第一次热身还没做完），点了「先不换」：停掉新版，用回原来的。"""
        if self.job != "sync" and not (self.job == "warm" and self.trial):
            return False, "现在没有在换新版"
        self._cancel.set()
        return True, ""

    def _go_back(self, why: str) -> bool:
        """刚换上的新版、第一次热身还没做完就出了问题：退回原来的那一版，记下来，重新启动。没有可退的返回 False。"""
        got = install.roll_back()
        if not got:
            return False
        bad, back = got["bad"].lstrip("vV"), got["tag"].lstrip("vV") or "原来那一版"
        self.hold = f"换上以后{why}，退回了 {back}"
        self.warm_error = ""
        self.state, self.phase = PREPARING, "模拟正在准备"
        install.sync_failed(got["bad"], self.hold)
        self.note(f"  ! PCRCalculator {bad} 换上以后{why}，退回 {back} 接着用。过一阵会再试；想早点再试就点「模拟」那一行。")
        self._close_sim()
        self.start_async()
        return True

    def auto_sync(self, wait: float = 90.0) -> str:
        """打开界面时，PCRCalculator 有新版本就自动换（确定新龙娘pcr 自己不用更新以后调；换的规矩见 _sync 上面）。
        先等「查新版」那一下回来。返回 on 换好了 / ready 下好了、下次打开换 / hold 这次先不换（为什么在 self.hold） / ask 要你自己点（见 auto_why） / 空串 没有新版。"""
        t0 = time.time()
        while not self.update and time.time() - t0 < wait and not self._closing.is_set():
            time.sleep(0.5)
        u = self.update or {}
        if not u.get("newer") or self.missing:
            self.auto = ""
            return ""
        self.hold = install.sync_hold(str((u.get("release") or {}).get("tag") or ""))
        if self.hold:
            self.auto = "hold"
            self.log(f"  PCRCalculator 有新版本 {u.get('latest')}，还不到再试的时候：{self.hold}")
            return "hold"
        why = self.auto_why(u)
        if why:
            self.auto = "ask"
            self.log(f"  PCRCalculator 有新版本 {u.get('latest')}，不自动同步：{why}")
            return "ask"
        with self.lock:
            if self.job in FETCHING or self.getting:          # 你已经自己点了下载、导入、换新版
                self.auto = "on"
                return "on"
            self.getting = {"version": str(u.get("latest") or ""), "done": 0, "total": 0}
        self.auto = "on"
        self.note(f"  PCRCalculator 有新版本 {u.get('latest')}（现在是 {u.get('have') or '？'}）：自动换。下载的时候原来的照常用；"
                  "新版能启动、试算一场没问题才换过去，旧版留着。")
        self.auto = {"switched": "on", "ready": "ready"}.get(self._sync(now=False), "hold")
        return self.auto

    def auto_why(self, u: dict[str, Any]) -> str:
        """为什么这次不自动同步（空串 = 可以）。设置里关了自动更新；用的是你自己装的那一份；
        新版的许可证读不到、或者和装着的这一份旁边存的（你同意过的）不一样——同意许可证要你自己点。"""
        cfg = self.cfg_loader()
        if cfg.get("update_auto") is False:
            return "设置里关了自动更新（\"update_auto\": false）"
        if (cfg.get("sim") or {}).get("server_dir"):
            return "用的是你自己装的 PCRCalculator（设置里的「模拟程序在哪」）"
        rel = u.get("release") or {}
        tag = str(rel.get("tag") or "")
        here = Path(install.server_dir(cfg) or ".").parent / "LICENSE.txt"
        try:
            mine = here.read_text(encoding="utf-8")
        except OSError:
            return "装着的这一份旁边没有许可证原文，比不了新版的许可证变没变"
        theirs = install.fetch_license(tag) if tag else ""
        if not theirs:
            return "读不到新版的许可证"
        if " ".join(mine.split()) != " ".join(theirs.split()):
            return "新版的许可证和你同意过的那一份不一样，要你自己看过、点同意"
        return ""

    def _check_update(self) -> None:
        """每次打开界面都去 GitHub 查一次有没有新版（2026-12-02 用户定；以前是每天最多一次）。有新版就自动同步（见 auto_sync）。"""
        try:
            self.update = install.check_update(self.cfg_loader(), force=True)
        except Exception as e:  # noqa: BLE001
            self.update = {"error": str(e)}

    # ---------------------------------------------------------------- 能不能开功能
    def blocked(self) -> str:
        """功能现在能不能开（2026-12-02 用户定：没有模拟程序时任何功能都不能用；热身的时候不能操作）。
        能开返回空串；不能开返回说给人听的原因。准备、下载、热身都算「还没好」。"""
        if self.job == "sync":
            return "正在换上 PCRCalculator 的新版，换好、热完身才能用；不想等，点「模拟」那一行可以先不换"
        if self.job in FETCHING:
            return "正在" + ("导入" if self.job == "import" else "下载") + " PCRCalculator 的模拟程序，弄完才能用"
        if self.missing:
            return "还没有 PCRCalculator 的模拟程序，先下载才能用"
        if self.job == "start" or self.state == PREPARING:
            return "模拟程序正在准备，准备好、热完身才能用"
        if self.job == "warm":
            return ("PCRCalculator 的新版换上了，正在第一次热身，热完才能用；不想等，点「模拟」那一行可以先不换" if self.trial else
                    "模拟程序正在热身，热完才能用")
        if self.state != READY:
            return "模拟程序没接上，重新启动它才能用"
        return ""

    # ---------------------------------------------------------------- 给界面的
    def cn_mark(self) -> dict[str, str] | None:
        """现在用的国服数据的记号（版本 + 品级装备的指纹，见 gamedata.update_mark）；模拟程序还没准备好是 None。"""
        sim = self.sim
        return update_mark(sim.gamedata) if sim is not None else None

    def brief(self) -> dict[str, Any]:
        """每次刷新都带上的那几样：状态、一句话、国服数据时间。"""
        sim, get = self.sim, dict(self.getting)
        st = sim.status if sim is not None else None
        text = self.phase
        if self.job == "start" or self.state == PREPARING:
            text = f"模拟正在准备（{self.waited:.0f} 秒）"
        elif self.job == "warm":
            text = f"正在热身 {self.warm[0]}/{self.warm[1]} 场" + (f" · {self.warm_net}" if self.warm_net else "")
        elif self.job in FETCHING:
            d = self.download
            text = self.phase + (f"（{SZ.mb(d['done'])}/{SZ.mb(d['total'])} MB）" if d["total"] else "")
        elif self.state == READY and st is not None:
            text = f"在：PCRCalculator {st.version or '？'}，" + ("国服新数据它还读不了、先用旧的，" if st.newest_cn else "") + self.warm_text(sim)
        note = ""
        if st is not None and st.newest_cn and self.state == READY:     # 国服最新数据它读不了、退回了旧的（悬停「模拟」那一行看得到）
            note = (f"国服最新数据（{cn_time_text(st.newest_cn)}）PCRCalculator 现在还读不了（它的反哈希表里没有这一版），"
                    f"先用 {cn_time_text(st.cn_version)} 的数据；等 PCRCalculator 出新版，同步以后就会用上新数据。")
        dk = self.disk()
        cap = sim.cache.cap if sim is not None else CA.CAP
        disk = CA.disk_text(dk, cap) if dk else ""
        low = f"{dk.get('drive', '')}只剩 {SZ.human(dk['free'])}" if dk.get("low") and dk.get("free") is not None else ""
        return {"state": self.state, "text": text, "reason": self.reason or note, "job": self.job, "missing": self.missing, "auto": self.auto,
                "disk": disk, "low": low,
                "blocked": self.blocked(), "waited": round(self.waited), "warm": list(self.warm),
                "checked": bool(self.update), "have": self.update.get("have", ""),
                "cn": cn_time_text(st.cn_version) if st is not None and st.cn_version else "",
                "newer": bool(self.update.get("newer")), "latest": self.update.get("latest", ""), "hold": self.hold, "trial": self.trial,
                "getting": [SZ.mb(get["done"]), SZ.mb(get["total"])] if get else None}

    def disk(self) -> dict[str, Any]:
        """模拟结果缓存多大、那个盘还剩多少（2026-12-27，「攒着」第 13 条）。界面一秒刷新好几次，这里一分钟才真去看一次。"""
        now = time.time()
        if now - self._disk_at >= 60.0 or not self._disk:
            self._disk_at = now
            try:
                self._disk = CA.disk_report(paths.runtime_dir() / "sim_cache.sqlite")
            except Exception:  # noqa: BLE001 —— 看不了就不显示
                self._disk = {}
        return self._disk

    def warm_text(self, sim: Simulator) -> str:
        """「模拟」那一行热身那半句。热身记录是共用的：界面这边没热完（比如超时了），点开始以后跑迷宫的程序会自己热，
        热好了记在运行目录的 sim_server.json 里——这里也看那一份（2026-12-04：以前只看界面自己那次，跑了几个小时还写「还没热身」）。"""
        if self.shared_warm(sim):
            return "热身好了"
        if self.warm_error:
            return f"热身没做完（{self.warm_error[:60]}），点开始时会接着热"
        if not profiles.active_path(self.root).is_file():
            return "还没热身（扫描过角色、有了账号数据才热身）"
        return "还没热身（点开始时会先热身）"

    def shared_warm(self, sim: Simulator) -> bool:
        """这个模拟程序是不是已经按现在的账号数据热身过（界面自己热的，或者跑迷宫的程序热的）。"""
        acc_file = profiles.active_path(self.root)
        try:
            stamp = (sim.state_file.stat().st_mtime_ns if sim.state_file.is_file() else 0,
                     acc_file.stat().st_mtime_ns if acc_file.is_file() else 0, sim.status.port, acc_file.name)
        except OSError:
            return bool(sim.status.warm)
        if self._warm_seen and self._warm_seen[0] == stamp:
            return self._warm_seen[1]
        d = sim._read_state() or {}
        shared = str(d.get("warm") or "") if int(d.get("port") or 0) == sim.status.port else ""
        acc = self.account()
        want = sim.warm_key(acc) if acc is not None and acc.units else ""
        ok = bool(want) and want in (shared, sim.status.warm)
        if ok and not sim.status.warm:
            sim.status.warm = want
        if ok:
            self.warm_error = ""
        self._warm_seen = (stamp, ok)
        return ok

    def info(self) -> dict[str, Any]:
        cfg = self.cfg_loader()
        where = install.server_dir(cfg)
        sim = self.sim
        acc = self.account()
        mem = sim.memory_mb() if sim is not None else None
        return dict(self.brief(), folder=where, own=bool((cfg.get("sim") or {}).get("server_dir")),
                    version=install.version_of(where), installed=bool(install.current()), memory_mb=mem,
                    update=self.update, error=self.last_error, cache_dir=str((cfg.get("sim") or {}).get("persistent_data_path") or
                                                                         paths.runtime_dir() / "pcrcalc_data"),
                    account={"units": len(acc.units), "source": acc.source, "updated": acc.updated, "alpha": len(acc.alpha_nodes)}
                    if acc is not None else None,
                    source=install.SOURCE_URL, license_name=install.LICENSE_NAME)
