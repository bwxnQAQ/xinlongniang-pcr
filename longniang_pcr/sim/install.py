"""PCRCalculator 的模拟程序：首次设置时下载、检查有没有新版、同步到新版、体检。

- 下载：从它在 GitHub 的官方发布页（cc004/PCRCalculator）下 Windows 完整包（约 142 MB），只取出里面的 server 文件夹，
  放进新龙娘pcr 自己的运行目录（%LOCALAPPDATA%\\xinlongniang-pcr\\pcrcalc\\versions\\<版本>）。下载前界面上写明来源、大小、
  它的许可证和源码地址，你同意了才下。下来的程序原样使用，不改、不重新打包。
- 检查新版：只认正式发布的（GitHub 上标成预发布的不算）。
- 同步：在后台下到新文件夹（不耽误用原来的），跑一遍体检，通过了才换过去；旧版留着，不通过就继续用旧版，这一版过一阵再试（见 sync_failed）。
  换过去以后第一次热身还没做完就出了问题（起不来、中途退出、卡住），自动退回旧版（见 roll_back）。
- 体检：一组固定的战斗请求，看接口还能不能用、返回的字段还在不在、结果和上一版比变没变（变了不算故障，说明它的算法或数据更新了）。
- 本地导入（2026-12-06）：连不上 GitHub、手里已经有包的，把同一个 Windows 完整包（或者解压出来的文件夹）放进程序文件夹里的「导入」，
  取出、体检、通过了才用，和下载的一样；包从哪来写在「来源.txt」里。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import paths
from longniang_pcr import sizes as SZ

REPO = "cc004/PCRCalculator"
SOURCE_URL = f"https://github.com/{REPO}"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
# 它同时出两条线：国服的 2.x 和日服的 3.x（2026-12-31 的 v3.0.1，发布标题写的是「v3.0.1-jp」，标签和包名里没有 jp，里面没有国服的数据）。
# 日服那条线的版本号比国服的大，哪天它出了正式版，照「最新的正式版」换过去就用不了了
JP_LINE = re.compile(r"(?:^|[-_ .])jp(?:$|[-_ .])|日服", re.I)
LICENSE_URL = SOURCE_URL + "/blob/{tag}/LICENSE"
LICENSE_RAW = f"https://raw.githubusercontent.com/{REPO}" + "/{tag}/LICENSE"
# 模拟程序第一次自己下载游戏数据库时，要用这张对照表把表名还原（「反哈希」）。它只在启动目录下的这个位置找；
# 官方 Windows 包里的 server 文件夹没带它（2026-12-04 内测包从零启动时查到：Rainbow table not found）。
RAINBOW_REL = Path("Data") / "StreamingAssets" / "Datas" / "rainbow.json"
RAINBOW_RAW = f"https://raw.githubusercontent.com/{REPO}" + "/{tag}/Assets/StreamingAssets/Datas/rainbow.json"
RAINBOW_MIN = 1 << 20          # 正常的有二十几 MB；小于这个的当成不对
LICENSE_NAME = "MZQ Noncommercial and Source-Sharing License 1.0"
ASSET = re.compile(r"win-x64\.zip$", re.I)
CHECK_EVERY = 24 * 3600
UA = {"User-Agent": "xinlongniang-pcr", "Accept": "application/vnd.github+json"}


@dataclass
class Release:
    tag: str
    asset_name: str
    asset_url: str
    size: int
    published: str = ""
    sha256: str = ""            # GitHub 给的校验值（没给是空的）：下完对一遍，接着下的那种尤其要对

    @property
    def version(self) -> str:
        return self.tag.lstrip("vV")


def home() -> Path:
    p = paths.runtime_dir() / "pcrcalc"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read(path: Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, d: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _jot(path: Path, d: dict[str, Any]) -> bool:
    """记一笔；记不下来（硬盘满了、文件被占着）就算了，不能因为这个卡在半路。"""
    try:
        _write(path, d)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- 本机装了哪一份
def current() -> dict[str, Any]:
    """首次设置下载的、正在用的那一份：{"tag", "server_dir"}；没有就是空的。"""
    d = _read(home() / "current.json")
    return d if d.get("server_dir") and Path(d["server_dir"]).is_dir() else {}


def set_current(tag: str, server_dir: Path, prev: dict[str, Any] | None = None) -> None:
    """以后用这一份。prev：换新版时原来用的那一份 {"tag", "server_dir"}——新版第一次热身做完以前出了问题，就退回它（见 prove、roll_back）。"""
    d = {"tag": tag, "server_dir": str(server_dir), "since": time.strftime("%Y-%m-%d %H:%M:%S")}
    if prev and prev.get("server_dir") and Path(prev["server_dir"]) != Path(server_dir):
        d.update(prev={"tag": str(prev.get("tag") or ""), "server_dir": str(prev["server_dir"])}, proven=False)
    _write(home() / "current.json", d)


def fallback(old_dir: str) -> dict[str, str] | None:
    """换新版的时候，不行了退回哪一份：现在用的那一份；它自己也还没热身做完过（换上又碰到更新的版本），就用它记着的上一份。"""
    if not old_dir:
        return None
    if on_trial():
        return dict(current()["prev"])
    v = version_of(old_dir)
    return {"tag": "v" + v if v else "", "server_dir": str(old_dir)}


def on_trial() -> bool:
    """正在用的是刚换上的新版，第一次热身还没做完过，旧的那一份也还在。"""
    from longniang_pcr.sim.server import find_exe
    d = current()
    p = d.get("prev") or {}
    return d.get("proven") is False and bool(p.get("server_dir")) and find_exe(p["server_dir"]) is not None


TRIALS = 3                      # 换上以后热身开始过这么多次、一次也没做完（每次都关了窗口，或者电脑死机、重启了）：也退回去


def trial_begin() -> int:
    """刚换上的新版又要开始热身了：返回这是第几次（不在试用期返回 0）。先记下再热身：热到一半电脑死机了，下次打开也数得到。"""
    if not on_trial():
        return 0
    d = current()
    d["warmups"] = int(d.get("warmups") or 0) + 1
    _jot(home() / "current.json", d)
    return d["warmups"]


def prove() -> None:
    """刚换上的新版热身做完了：能用，以后出问题不再往回退。"""
    d = current()
    if d.get("proven") is False:
        _jot(home() / "current.json", dict(d, proven=True))
    sync_done()


def roll_back() -> dict[str, str]:
    """刚换上的新版不行：退回原来的那一份。返回 {"bad": 不行的版本, "tag", "server_dir": 退回的}；没有可退的、或者记不下来，返回空的。"""
    if not on_trial():
        return {}
    d = current()
    p = d["prev"]
    try:
        set_current(p["tag"], Path(p["server_dir"]))
    except OSError:
        return {}
    return {"bad": str(d.get("tag") or ""), "tag": p["tag"], "server_dir": p["server_dir"]}


# ---------------------------------------------------------------- 换某一版没换成：记下来，别每次打开都再试一遍
# 每试一次要关掉原来的、等新版启动（连不上日服的话要等上几分钟），这段时间什么都做不了。玩家每次打开都来一遍，就和卡死了一样（2027-01-02 用户要的）
SYNC_FILE = "sync.json"
SYNC_WAITS = (24 * 3600.0, 72 * 3600.0)        # 第 1、2 次没换成以后隔多久再自动试；第 3 次起不再自动试（新龙娘pcr 更新了、或者它又出了新版再说）


def _sync_note(tag: str, why: str, more: int) -> None:
    from longniang_pcr import __version__
    d = _read(home() / SYNC_FILE)
    n = int(d.get("n") or 0) if d.get("tag") == tag and d.get("tool") == __version__ else 0
    _jot(home() / SYNC_FILE, {"tag": tag, "tool": __version__, "n": max(1, n + more), "why": why, "at": time.time(),
                              "when": time.strftime("%Y-%m-%d %H:%M:%S")})


def sync_begin(tag: str) -> None:
    """要开始换这一版了（关掉原来的之前记）：换到一半窗口关了、电脑死机了，下次打开也不会马上又来一遍。换成、第一次热身也做完了才擦掉（见 prove）。"""
    _sync_note(tag, "上次换到一半停了", 1)


def sync_failed(tag: str, why: str) -> None:
    """这一次没换成（或者换上又退回来了）：为什么。"""
    _sync_note(tag, why, 0)


def sync_hold(tag: str, now: float | None = None) -> str:
    """这一版上次没换成、还没到再自动试的时候：返回上次为什么没换成；可以试返回空串。"""
    from longniang_pcr import __version__
    d = _read(home() / SYNC_FILE)
    if d.get("tag") != tag or d.get("tool") != __version__:
        return ""
    n, at = int(d.get("n") or 0), float(d.get("at") or 0)
    wait = SYNC_WAITS[n - 1] if 1 <= n <= len(SYNC_WAITS) else float("inf")
    return str(d.get("why") or "上次没换成") if 0 <= (time.time() if now is None else now) - at < wait else ""


def sync_done() -> None:
    try:
        (home() / SYNC_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def server_dir(cfg: dict[str, Any]) -> str:
    """模拟程序在哪：设置里写了就用设置的（你自己装好的那一份），没写就用首次设置下载的那一份。"""
    own = str((cfg.get("sim") or {}).get("server_dir") or "")
    return own or str(current().get("server_dir") or "")


def version_of(folder: str | Path | None) -> str:
    """这一份是哪个版本：首次设置下载的看记录；你自己装的从文件夹名里认（例 PCRCalculator-2.11.1-win-x64\\2.11.1\\server）。"""
    if not folder:
        return ""
    cur = current()
    if cur and Path(cur["server_dir"]) == Path(folder):
        return str(cur.get("tag", "")).lstrip("vV")
    m = re.findall(r"(\d+\.\d+\.\d+)", str(folder))
    return m[-1] if m else ""


def newer(a: str, b: str) -> bool:
    """版本 a 比 b 新吗（2.11.1 这种写法；认不出的当作不新）。"""
    def key(v: str) -> tuple[int, ...]:
        return tuple(int(x) for x in re.findall(r"\d+", v)[:4])
    try:
        return bool(a) and key(a) > key(b or "0")
    except ValueError:
        return False


# ---------------------------------------------------------------- 问 GitHub
def _open(req: urllib.request.Request, timeout: float) -> Any:
    """每次都重新看一遍现在的代理设置。urllib 自己的 urlopen 只在第一次用的时候看一眼：界面开着以后才打开代理、再点一次的人，走的还是没开代理时的路
    （2027-01-02 在你电脑上拿 2.12.0 试的时候查到的）。"""
    return urllib.request.build_opener().open(req, timeout=timeout)      # noqa: S310  只连 GitHub


def _get(url: str, timeout: float) -> bytes:
    with _open(urllib.request.Request(url, headers=UA), timeout) as r:
        return r.read()


def _is_jp(d: dict[str, Any]) -> bool:
    return bool(JP_LINE.search(str(d.get("name") or "")) or JP_LINE.search(str(d.get("tag_name") or "")))


def latest_release(api: str = "", timeout: float = 15.0) -> Release:
    """GitHub 上最新的正式版（不算预发布，也不算日服那条线，见 JP_LINE）和它的 Windows 包。api 不给就是 API_LATEST。"""
    api = api or API_LATEST
    d = json.loads(_get(api, timeout))
    if _is_jp(d):                                  # 最新的正式版是日服那条线的：往前找国服的最新一版
        rows = json.loads(_get(api.removesuffix("/latest") + "?per_page=50", timeout))
        good = [r for r in rows if not r.get("prerelease") and not r.get("draft") and not _is_jp(r)]
        if not good:
            raise ValueError("最近的版本都是日服的")
        d = max(good, key=lambda r: _version_key(str(r.get("tag_name") or "")))
    for a in d.get("assets") or []:
        if ASSET.search(str(a.get("name", ""))):
            digest = str(a.get("digest") or "")
            return Release(str(d.get("tag_name", "")), str(a["name"]), str(a["browser_download_url"]), int(a.get("size") or 0),
                           str(d.get("published_at") or ""), digest[7:].lower() if digest.startswith("sha256:") else "")
    raise ValueError(f"最新版 {d.get('tag_name')} 里没有 Windows 的包")


def check_update(cfg: dict[str, Any], force: bool = False, api: str = "") -> dict[str, Any]:
    """有没有比本机这一份新的版本。每天最多问一次（force 时不管）。返回 {have, latest, newer, release, checked, error}。"""
    have = version_of(server_dir(cfg))
    memo = _read(home() / "update_check.json")
    if not force and time.time() - float(memo.get("at", 0)) < CHECK_EVERY and memo.get("latest"):
        rel = memo.get("release")
        return {"have": have, "latest": memo["latest"], "newer": newer(memo["latest"], have), "release": rel,
                "checked": memo.get("checked", ""), "error": ""}
    try:
        rel = latest_release(api)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, urllib.error.URLError) as e:
        return {"have": have, "latest": memo.get("latest", ""), "newer": False, "release": memo.get("release"),
                "checked": memo.get("checked", ""), "error": f"没查成：{e}"}
    checked = time.strftime("%Y-%m-%d %H:%M")
    _write(home() / "update_check.json", {"at": time.time(), "latest": rel.version, "release": asdict(rel), "checked": checked})
    return {"have": have, "latest": rel.version, "newer": newer(rel.version, have), "release": asdict(rel), "checked": checked, "error": ""}


def check_memo() -> dict[str, Any]:
    """上一次查新版查到的（不联网）：{"latest", "release", "checked"}；没查成过是空的。"""
    return _read(home() / "update_check.json")


def fetch_license(tag: str, timeout: float = 15.0) -> str:
    try:
        return _get(LICENSE_RAW.format(tag=tag), timeout).decode("utf-8", "replace")
    except (OSError, urllib.error.URLError):
        return ""


# ---------------------------------------------------------------- 下载和取出
def download(rel: Release, progress: Callable[[int, int], None] | None = None, stop: Callable[[], bool] | None = None,
             timeout: float = 60.0) -> Path:
    """下载 Windows 完整包到临时文件夹。下到一半断了、关掉了，下次接着下（国内连 GitHub 慢，从头来的话永远下不完）。
    大小、校验值对不上就扔掉重来；这两种和被叫停都算失败（抛 OSError）。"""
    dest = paths.tmp_dir() / f"pcrcalc_{rel.version}.zip"
    part = dest.with_name(dest.name + ".part")
    for old in paths.tmp_dir().glob("pcrcalc_*.zip.part"):      # 别的版本下到一半的：用不上了
        if old != part:
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
    have = part.stat().st_size if part.is_file() and rel.size else 0
    if have >= (rel.size or 1):
        part.unlink(missing_ok=True)
        have = 0
    headers = {"User-Agent": UA["User-Agent"]}
    if have:
        headers["Range"] = f"bytes={have}-"
    try:
        r = _open(urllib.request.Request(rel.asset_url, headers=headers), timeout)
    except urllib.error.HTTPError as e:
        if not have or e.code != 416:                        # 416 = 它那边没有这么长：手里这半截不对，从头来
            raise
        part.unlink(missing_ok=True)
        return download(rel, progress, stop, timeout)
    with r:
        on = have > 0 and r.status == 206                    # 服务器肯从中间接着给；不肯就从头来
        got = have if on else 0
        total = rel.size or int(r.headers.get("Content-Length") or 0)
        with open(part, "ab" if on else "wb") as f:
            while True:
                if stop is not None and stop():
                    raise OSError("下载被叫停了")
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
    if rel.size and got != rel.size:
        if got > rel.size:
            part.unlink(missing_ok=True)
        raise OSError(f"下载的大小不对（{got} 字节，应该是 {rel.size}）")
    if rel.sha256 and _sha256(part) != rel.sha256:
        part.unlink(missing_ok=True)
        raise OSError("下载的内容不对（和 GitHub 上写的校验值对不上），不要了")
    part.replace(dest)
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def extract_server(zip_path: Path, rel: Release, license_text: str = "") -> Path:
    """只取出包里的 server 文件夹，放到 versions/<版本>/server。许可证原文和来源写在旁边。"""
    root = home() / "versions" / rel.version
    target = root / "server"
    (root / "来源.txt").unlink(missing_ok=True)           # 「来源.txt」最后才写：取到一半断了，下次就知道这份不完整（见 extracted）
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = Path(info.filename).parts
            if "server" not in parts or info.is_dir():
                continue
            rel_parts = parts[parts.index("server") + 1:]
            if not rel_parts or any(p in ("..", "") for p in rel_parts):
                continue
            out = target.joinpath(*rel_parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            n += 1
    if n == 0:
        raise OSError("包里没有 server 文件夹")
    note = ""
    if not has_rainbow(target):
        with zipfile.ZipFile(zip_path) as z:
            src = next((i for i in z.infolist() if not i.is_dir() and i.filename.replace("\\", "/").endswith("StreamingAssets/Datas/rainbow.json")
                        and i.file_size >= RAINBOW_MIN), None)
            if src is not None:
                out = target / RAINBOW_REL
                out.parent.mkdir(parents=True, exist_ok=True)
                with z.open(src) as f_in, open(out, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out)
                note = f"补上：{RAINBOW_REL.as_posix()}（从同一个包里的 {src.filename} 取的，模拟程序反哈希数据库要用，server 文件夹里没带）\n"
    _write_source(root, rel, note, license_text)
    return target


def _write_source(root: Path, rel: Release, note: str = "", license_text: str = "") -> None:
    """取出来的那一份旁边写上来源和许可证。「来源.txt」最后才写：有它 = 这一份是完整的（见 extracted）。"""
    local = rel.asset_url.startswith(LOCAL_MARK)
    (root / "来源.txt").write_text(f"PCRCalculator {rel.tag}\n来源：{rel.asset_url}\n源码：{SOURCE_URL}\n许可证：{LICENSE_NAME}"
                                  f"（{LICENSE_URL.format(tag=rel.tag) if rel.tag.startswith('v') else SOURCE_URL}）\n"
                                  f"{'导入' if local else '下载'}时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                                  "新龙娘pcr 原样使用这个程序，没有改动。\n" + note, encoding="utf-8")
    if license_text:
        (root / "LICENSE.txt").write_text(license_text, encoding="utf-8")


def extracted(rel: Release) -> Path | None:
    """这一版以前已经下载、取出来过（体检没过、或者装到一半关掉了）：server 文件夹完整就直接用，不再下载一遍。
    完整 = 里面有模拟程序、旁边写了「来源.txt」（取出的最后一步才写它）。"""
    from longniang_pcr.sim.server import find_exe
    root = home() / "versions" / rel.version
    folder = root / "server"
    return folder if (root / "来源.txt").is_file() and find_exe(folder) is not None else None


# ---------------------------------------------------------------- 找不到模拟程序时：缺了什么、能不能接着用
# 2026-12-06 用户转来的：有玩家把程序关了一小时再打开，又要重新下载 PCRCalculator（导出排查包也被挡住了）。
# 工具自己不删 versions 里的东西（只有重新取出同一版时先清掉那一份），PCRCalculator 也没有比 2.11.1 新的版本；
# 当时又什么都没记，排查包里看不出少的是哪样。现在：找不到就把看到的都记进 logs/模拟安装.log，界面上说清楚少了什么；
# 记录丢了、可装好过（体检通过过）的那一份还完整，就接着用它，不叫人重新下载。
def folder_text(folder: Path) -> str:
    """一个 server 文件夹现在什么样：几个文件、主程序在不在、最后改动的时间（versions 里的还看「来源.txt」在不在）。"""
    from longniang_pcr.sim.server import find_exe
    folder = Path(folder)
    if not folder.is_dir():
        return f"{folder}：不在了"
    n, newest = 0, 0.0
    for f in folder.rglob("*"):
        try:
            if f.is_file():
                n += 1
                newest = max(newest, f.stat().st_mtime)
        except OSError:
            pass
        if n >= 20000:
            break
    text = f"{folder}：{n} 个文件，主程序 PCRCalculatorServer.exe {'在' if find_exe(folder) is not None else '不在'}"
    if folder.parent.parent == home() / "versions":
        text += f"，来源.txt {'在' if (folder.parent / '来源.txt').is_file() else '不在'}"
    return text + (f"，最后改动 {time.strftime('%Y-%m-%d %H:%M', time.localtime(newest))}" if newest else "")


def describe() -> list[str]:
    """装好的记录（current.json）和 versions 里每一份现在什么样，一份一行。"""
    rec_file = home() / "current.json"
    rec = _read(rec_file)
    lines = ["装好的记录 current.json：" + (json.dumps(rec, ensure_ascii=False) if rec else "读不出来" if rec_file.exists() else "没有")]
    vers = home() / "versions"
    roots = sorted(r for r in vers.iterdir() if r.is_dir()) if vers.is_dir() else []
    return lines + ([folder_text(r / "server") for r in roots] or ["versions 里什么也没有"])


def why_missing(cfg: dict[str, Any]) -> tuple[str, list[str]]:
    """找不到模拟程序：给界面的一句话，和记进日志的几行（describe 那几行）。"""
    own = str((cfg.get("sim") or {}).get("server_dir") or "")
    if own:
        lines = [f"设置里写的模拟程序位置：{own}", folder_text(Path(own))]
        if not Path(own).is_dir():
            return f"设置里写的 PCRCalculator 模拟程序文件夹不在了：{own}", lines
        return f"设置里写的文件夹里找不到 PCRCalculator 的主程序（PCRCalculatorServer.exe）：{own}", lines
    lines = describe()
    rec = _read(home() / "current.json")
    d = Path(rec["server_dir"]) if rec.get("server_dir") else None
    if d is None:
        vers = home() / "versions"
        if not (vers.is_dir() and any(r.is_dir() for r in vers.iterdir())):
            return "还没有 PCRCalculator 的模拟程序", lines
        return "还没有装好的 PCRCalculator（留着的几份不完整、或者没体检通过过）", lines
    if not d.is_dir():
        return f"装好的 PCRCalculator 整个文件夹不在了（{d}），可能是被清理软件删了", lines
    return (f"装好的 PCRCalculator 文件夹还在，主程序 PCRCalculatorServer.exe 却不见了——多半是杀毒软件把它删了或隔离了（{d}）。"
            "可以在杀毒软件里把它恢复、把这个文件夹设成信任；或者设成信任以后再下载一次"), lines


def _tag_of(root: Path) -> str:
    """versions/<版本> 旁边「来源.txt」第一行写的版本标签（「PCRCalculator v2.11.1」→ v2.11.1）。"""
    try:
        first = (root / "来源.txt").read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError, UnicodeDecodeError):
        return ""
    m = re.match(r"PCRCalculator\s+(\S+)", first)
    return m.group(1) if m else ""


def recover(cfg: dict[str, Any]) -> dict[str, str]:
    """装好的记录丢了、或者记的那个文件夹不能用了，可 versions 里还有一份完整（主程序和「来源.txt」都在）、而且体检通过过的：
    接着用它（有几份就用最新的），记录照它重写。设置里写了你自己装的那一份时不管（那是你定的）。返回 {"tag", "server_dir"}，没有能用的返回 {}。"""
    from longniang_pcr.sim.server import find_exe
    if (cfg.get("sim") or {}).get("server_dir"):
        return {}
    passed = set((_read(home() / "health.json").get("results") or {}))
    failed = _read(home() / SYNC_FILE).get("tag")          # 换上又退回来的那一版：有别的就不用它
    vers = home() / "versions"
    best: tuple[tuple[Any, ...], str, Path] | None = None
    for root in (sorted(vers.iterdir()) if vers.is_dir() else []):
        tag, folder = _tag_of(root), root / "server"
        if tag and tag in passed and find_exe(folder) is not None:
            key = (tag != failed, _version_key(tag))
            if best is None or key > best[0]:
                best = (key, tag, folder)
    if best is None:
        return {}
    set_current(best[1], best[2])
    return {"tag": best[1], "server_dir": str(best[2])}


# ---------------------------------------------------------------- 本地导入
# 2026-12-06 用户要的：连不上 GitHub、或者手里已经有下好的包的玩家，把 PCRCalculator 的 Windows 完整包放进程序文件夹里的「导入」，
# 点「开始导入」。取出来放的地方、体检、通过了才用，都和在线下载的一样；不同的只是包从哪来。
IMPORT_DIR = "导入"
LOCAL_MARK = "本地导入"
VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")
LICENSE_FILES = ("LICENSE", "LICENSE.txt", "LICENSE.md")
SERVER_NAMES = ("PCRCalculatorServer.exe", "PCRCalculatorServer")


@dataclass
class Local:
    path: Path                      # 放进「导入」的压缩包，或者解压出来的文件夹
    kind: str                       # "zip" / "folder"
    release: Release                # 照下载的那一份填：版本从名字里认，来源写「本地导入（文件名）」
    server: str = ""                # 模拟程序在包里的哪儿（压缩包里的路径 / 文件夹里 server 文件夹的位置）


def import_dir(root: str | Path) -> Path:
    """本地导入时放包的文件夹：程序文件夹里的「导入」。"""
    return Path(root) / IMPORT_DIR


def _version_in(*texts: str) -> str:
    for t in texts:
        m = VERSION_RE.findall(str(t).replace("\\", "/"))
        if m:
            return m[-1]
    return ""


def _local_release(path: Path, version: str, size: int) -> Release:
    return Release(tag=f"v{version}" if version else LOCAL_MARK, asset_name=path.name, asset_url=f"{LOCAL_MARK}（{path.name}）", size=size)


def _zip_server(path: Path) -> str:
    """压缩包里 server 文件夹下的模拟程序在哪；没有、或者不是能读的压缩包，返回空串（PCRCalculator 的源码包就没有）。"""
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                parts = Path(name.replace("\\", "/")).parts
                if len(parts) >= 2 and parts[-2] == "server" and parts[-1] in SERVER_NAMES:
                    return name
    except (OSError, zipfile.BadZipFile):
        return ""
    return ""


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def find_local(folder: str | Path) -> Local | None:
    """「导入」里找 PCRCalculator 的 Windows 完整包：压缩包（里面有 server 文件夹和模拟程序），或者解压出来的整个文件夹。
    放了好几个用版本最新的，一样新的用最后放进来的。一个都没有返回 None。"""
    base = Path(folder)
    if not base.is_dir():
        return None
    found: list[tuple[tuple[int, ...], float, Local]] = []
    for p in base.iterdir():
        try:
            if p.is_file() and p.suffix.lower() == ".zip":
                inner = _zip_server(p)
                if inner:
                    rel = _local_release(p, _version_in(p.name, inner), p.stat().st_size)
                    found.append((_version_key(rel.version), p.stat().st_mtime, Local(p, "zip", rel, inner)))
            elif p.is_dir():
                exes = sorted(e for name in SERVER_NAMES for e in p.rglob(name) if e.is_file())
                exe = next((e for e in exes if e.parent.name == "server"), exes[0] if exes else None)
                if exe is not None:
                    rel = _local_release(p, _version_in(p.name, exe.relative_to(base)), 0)
                    found.append((_version_key(rel.version), p.stat().st_mtime, Local(p, "folder", rel, str(exe.parent))))
        except OSError:
            continue
    if not found:
        return None
    return max(found, key=lambda t: (t[0], t[1]))[2]


def local_license(local: Local) -> str:
    """包里带的许可证原文（LICENSE / LICENSE.txt / LICENSE.md）；没带返回空串。"""
    try:
        if local.kind == "zip":
            with zipfile.ZipFile(local.path) as z:
                name = next((n for n in z.namelist() if Path(n.replace("\\", "/")).name in LICENSE_FILES), None)
                return z.read(name).decode("utf-8", "replace") if name else ""
        hit = next((f for name in LICENSE_FILES for f in sorted(Path(local.path).rglob(name)) if f.is_file()), None)
        return hit.read_text(encoding="utf-8", errors="replace") if hit else ""
    except (OSError, zipfile.BadZipFile, KeyError):
        return ""


def install_local(local: Local, license_text: str = "") -> Path:
    """把找到的包放进运行目录（和下载的同一个地方：versions/<版本>/server），原样使用，不改它。
    压缩包照下载的那一套取 server 文件夹；文件夹就把它的 server 整个复制过去。反哈希用的对照表 server 里没带时，从同一个包里找。"""
    text = license_text or local_license(local)
    if local.kind == "zip":
        return extract_server(local.path, local.release, text)
    rel = local.release
    root = home() / "versions" / rel.version
    target = root / "server"
    (root / "来源.txt").unlink(missing_ok=True)
    if target.exists():
        shutil.rmtree(target)
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(local.server, target)
    note = ""
    if not has_rainbow(target):
        src = next((f for f in sorted(Path(local.path).rglob("rainbow.json"))
                    if f.parent.name == "Datas" and f.stat().st_size >= RAINBOW_MIN), None)
        if src is not None:
            out = target / RAINBOW_REL
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, out)
            note = f"补上：{RAINBOW_REL.as_posix()}（从同一个文件夹里的 {src.relative_to(local.path).as_posix()} 取的，模拟程序反哈希数据库要用，server 文件夹里没带）\n"
    _write_source(root, rel, note, text)
    return target


def has_rainbow(server: Path) -> bool:
    """这个 server 文件夹里有没有反哈希用的对照表（模拟程序从零下载数据库时要用）。"""
    try:
        return (Path(server) / RAINBOW_REL).stat().st_size >= RAINBOW_MIN
    except OSError:
        return False


def ensure_rainbow(server: Path, tag: str, progress: Callable[[int, int], None] | None = None, timeout: float = 60.0,
                   url: str = "") -> str:
    """server 文件夹里缺对照表时，从 PCRCalculator 官方仓库同一个版本（tag）里下载这一个文件放进去（只连 GitHub）。
    返回做了什么（一句话）；下不下来、内容不对抛 OSError。已经有了就什么都不做。"""
    if has_rainbow(server):
        return ""
    url = url or RAINBOW_RAW.format(tag=tag)
    out = Path(server) / RAINBOW_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    got = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
        with _open(req, timeout) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
        data = json.loads(part.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not data or got < RAINBOW_MIN:
            raise ValueError("内容不对")
    except (OSError, ValueError, urllib.error.URLError) as e:
        part.unlink(missing_ok=True)
        raise OSError(f"没能补上模拟程序反哈希用的对照表（{url}）：{e}") from None
    part.replace(out)
    return f"从官方仓库（{tag}）补上了模拟程序反哈希用的对照表（{SZ.mb(got)} MB）"


# ---------------------------------------------------------------- 体检
HEALTH_QUEST = 770531601                                  # 难度 5 第五层首领「奇美拉」：这一关只有首领一个敌人
HEALTH_TEAM = (105801, 100101, 100301, 104401, 103601)    # 佩可莉姆、日和莉、怜、伊莉亚、镜华：黎明界 NPC 表里都有，都会打人
HEALTH_SKIP_ROLES = frozenset({"治疗型", "增益型"})        # 补人时不要的：只奶、只加增益的，可能一下都不打


def health_request(gd: Any) -> list[Any]:
    """体检用的固定战斗：5 个黎明界 NPC（佩可莉姆、日和莉、怜、伊莉亚、镜华）打难度 5 第五层的奇美拉（没有遗物），要每一下命中的记录。
    这一关只有首领一个敌人，打出去的每一下都落在首领身上，"打到首领的命中记录"只要模拟程序正常就一定有。
    （2026-12-04 之前是可可萝（公主）单人打厄勒克特拉夫人：她是治疗型、首领前面还有 4 个小怪，
      内测包真跑时 7 秒就被打死、一下都没打到首领，体检永远过不了，改成这样。）
    游戏资料里没有这一关：换成敌人最少的首领关。这几个人缺了：按编号补（先补 NPC 表里有的），不要治疗型、增益型。"""
    from longniang_pcr.sim.request import Battle
    if HEALTH_QUEST in gd.quests:
        quest = HEALTH_QUEST
    else:
        quest = min((q for q in gd.quests.values() if q.kind == "boss"), key=lambda q: (len(q.enemies), q.id)).id

    def usable(u: int) -> bool:
        unit = gd.units.get(u)
        return unit is not None and bool(getattr(unit, "playable", True))

    team = [u for u in HEALTH_TEAM if usable(u)]
    if len(team) < 5:
        rest = [u for u in sorted(gd.units, key=lambda u: (u not in gd.npc, u))
                if u not in team and usable(u) and not HEALTH_SKIP_ROLES & set(getattr(gd.units[u], "roles", ()) or ())]
        team += rest[:5 - len(team)]
    return [Battle(quest, 5, tuple(team), tuple(team), (), 0, 666)]


def health_key(gd: Any) -> str:
    """体检战斗本身的样子（关卡、难度、上场的人、种子）。记结果时一起记下：体检战斗换过，以前的结果就不拿来比。"""
    return "；".join(f"{b.quest}/难度{b.difficulty}/{'、'.join(str(u) for u in b.team)}/种子{b.seed}" for b in health_request(gd))


def health_account(gd: Any) -> Any:
    """体检用的练度：照黎明界的 NPC 表（这份游戏数据里一定有的练度）；NPC 表里没有这个人才用一份固定的。
    （原来一律用 300 级、30 阶的固定练度，可能超出这份数据的上限：2026-12-04 内测包第一次真跑体检没过，改成这样。）"""
    from longniang_pcr.account.store import Account, UnitBuild
    from longniang_pcr.sim.request import npc_build
    acc = Account(source="体检用的练度（黎明界 NPC 表）")
    for b in health_request(gd):
        for u in b.team:
            acc.units[u] = npc_build(gd, u) if u in gd.npc else UnitBuild(u, 200, 5, 20, [5] * 6, [200] * 4, love=8, uniqueEqLv=0)
    return acc


def signature(outcomes: list[Any]) -> list[list[int]]:
    return [[o.result, o.frames, o.damage, o.boss_left if o.boss_left is not None else -1] for o in outcomes]


def _dump_health(sim: Any, gd: Any) -> str:
    """体检没过时，把那一场的请求和模拟程序的原始回答存进 logs/模拟体检.json（排查用；导出排查包会带上 logs）。返回存在哪，没存成返回空。"""
    try:
        from longniang_pcr.sim import request as R
        b = health_request(gd)[0]
        req = R.build(b, health_account(gd), gd, hits=True)
        raw = sim._post([req], timeout=120.0)
        q = gd.quests.get(b.quest)
        main = getattr(q, "main", None)
        out = paths.logs_dir() / "模拟体检.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"quest": b.quest, "boss_ids": [getattr(main, "id", None), getattr(main, "unit", None)],
                                   "request": req, "response": raw}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return str(out)
    except Exception:  # noqa: BLE001 —— 只是排查用的，存不成不影响别的
        return ""


HEALTH_LIMIT = 120.0           # 体检那一场最多等这么久（在现下资源的时间不算；它自己给一场最多 60 秒）


def health_check(sim: Any, tag: str, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """对一个已经准备好的模拟程序跑体检。返回 {ok, changed, message, signature}；结果按版本记下来，下一版拿来比。stop() 返回 True 就不等了。"""
    from longniang_pcr.sim.simulator import SimDown
    gd = sim.gamedata
    if gd is None:
        return {"ok": False, "changed": False, "message": "没有游戏资料，体检没法拼请求", "signature": []}
    try:
        outs = sim.run(health_request(gd), health_account(gd), boss_hp=True, use_cache=False, watch=sim.patience(HEALTH_LIMIT, stop))
    except SimDown as e:
        return {"ok": False, "changed": False, "message": f"接口不能用：{e}", "signature": []}
    bad = [o for o in outs if not o.ok]
    if bad:
        return {"ok": False, "changed": False, "message": f"模拟程序说算不了：{bad[0].message}", "signature": []}
    if any(o.frames <= 0 or o.boss_hp is None for o in outs):
        o = next(o for o in outs if o.frames <= 0 or o.boss_hp is None)
        what = "、".join(x for x, miss in (("战斗的帧数", o.frames <= 0), ("打到首领的命中记录", o.boss_hp is None)) if miss)
        where = _dump_health(sim, gd)
        return {"ok": False, "changed": False, "signature": [],
                "message": f"返回里少了要用的字段：{what}（结果 {o.result}，{o.frames} 帧，总伤害 {o.damage}）" + (f"；这一场的请求和回答存在 {where}" if where else "")}
    sig = signature(outs)
    key = health_key(gd)
    book = _read(home() / "health.json")
    if book.get("battle") != key:         # 体检战斗换过（或者是第一次）：以前记的不是这一场的结果，不拿来比
        book = {"battle": key}
    last_tag = book.get("last_tag")
    before = (book.get("results") or {}).get(last_tag) if last_tag and last_tag != tag else None
    changed = before is not None and before != sig
    book.setdefault("results", {})[tag] = sig
    book["last_tag"] = tag
    _write(home() / "health.json", book)
    msg = "体检通过" + ("：结果和上一版不一样（它的算法或数据更新了，旧的缓存不再用，训练数据要重训）" if changed
                     else "：结果和上一版一样" if before is not None else "")
    return {"ok": True, "changed": changed, "message": msg, "signature": sig}
