"""模拟结果的缓存：同一场战斗（请求内容一样、模拟程序和游戏数据的版本也一样）不算第二遍。

键是「请求内容 + 模拟程序身份 + 游戏数据版本」的摘要；任何一样变了，旧结果自然查不到（不用专门清）。
存在新龙娘pcr 运行目录（%LOCALAPPDATA%\\xinlongniang-pcr）的 SQLite 文件里，多个线程可以同时查。

2026-12-27（「攒着」第 13 条）：以前一个文件一直往里加、从来不删，有玩家 C 盘被吃掉几十 G；盘满了存不进去还整个报错退出。现在：
- 总共最多约 cap（默认 2 GB）。文件一代一代的：sim_cache.sqlite 是最早的一代，之后是 sim_cache.1.sqlite、sim_cache.2.sqlite……
  只往最新的一代里存；它到了 cap 的一半，就开新的一代，再往前的那一代整个删掉——删文件马上把地方还回来，不用 VACUUM
  （VACUUM 整理时要再占一份同样大的地方，C 盘快满时做不了）。查的时候新的一代、上一代都查。
  以前留下的那个大文件（超过 cap 的一半）第一次打开就算满了，开新的一代；它比 cap 还大就不留着查、直接删掉。
- 界面、跑迷宫的程序各开着一份：别的程序还开着的旧文件删不掉，下次存、查的时候再删（隔一会儿看一次有没有更新的一代、旧的删没删掉）。
- 存不进去（盘满了、文件坏了、被占着）：不再报错，记下原因（error，写成人话），这一次不存、接着跑；查不了当没查到。
"""
from __future__ import annotations

import errno
import hashlib
import json
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

CAP = 2 * 1024 ** 3                 # 缓存一共最多这么大（两代，每代满了是一半）
CHECK_EVERY = 30.0                  # 隔多少秒看一次：别的程序开了更新的一代没有、该删的旧文件删掉没有
LOW_FREE = 3 * 1024 ** 3            # 缓存所在的盘剩下不到这么多：界面、运行记录提醒一句


def request_key(request: dict[str, Any], program: str, data: str) -> str:
    body = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{program}\n{data}\n{body}".encode("utf-8")).hexdigest()


def generations(base: Path) -> dict[int, Path]:
    """base（…/sim_cache.sqlite）那一组缓存文件：{第几代: 文件}。base 自己是第 0 代。"""
    pat = re.compile(rf"^{re.escape(base.stem)}(?:\.(\d+))?{re.escape(base.suffix)}$")
    out: dict[int, Path] = {}
    try:
        for p in base.parent.iterdir():
            m = pat.match(p.name)
            if m and p.is_file():
                out[int(m.group(1) or 0)] = p
    except OSError:
        pass
    return out


def gen_file(base: Path, gen: int) -> Path:
    return base if gen == 0 else base.with_name(f"{base.stem}.{gen}{base.suffix}")


def drive_name(folder: Path) -> str:
    """「C 盘」这种说法；不是 Windows 的盘符就说文件夹。"""
    d = Path(folder).drive
    return f"{d.rstrip(':')} 盘" if d else f"{folder} 所在的磁盘"


def free_bytes(folder: Path) -> int | None:
    try:
        return int(shutil.disk_usage(folder).free)
    except OSError:
        return None


def disk_report(base: Path) -> dict[str, Any]:
    """缓存文件一共多大、所在的盘还剩多少（界面、排查包的环境信息用）。"""
    files = generations(base)
    sizes = {}
    for g, p in sorted(files.items()):
        try:
            sizes[p.name] = p.stat().st_size
        except OSError:
            pass
    free = free_bytes(base.parent if base.parent.exists() else Path(base.anchor or "."))
    return {"folder": str(base.parent), "files": sizes, "total": sum(sizes.values()), "free": free, "drive": drive_name(base.parent),
            "low": free is not None and free < LOW_FREE}


def disk_text(rep: dict[str, Any], cap: int = CAP) -> str:
    """disk_report 的结果写成一句：缓存多大、上限、盘还剩多少；盘快满了再说一句怎么办。"""
    free = rep.get("free")
    out = f"模拟结果的缓存 {_human(rep.get('total', 0))}（最多约 {_human(cap)}，满了自动删掉旧的那一半）"
    if free is not None:
        out += f"；{rep.get('drive', '')}还剩 {_human(free)}"
    if rep.get("low"):
        out += (f"。{rep.get('drive', '')}快满了：模拟结果可能存不进缓存（工具照样跑，只是不存，同样的战斗要重算），"
                f"清理一下 {rep.get('drive', '')}；也可以关掉界面，删掉 {rep.get('folder', '')} 里 sim_cache 开头的文件（只是缓存）")
    return out + "。"


def _human(n: float) -> str:
    from longniang_pcr import sizes as SZ
    return SZ.human(float(n or 0))


def _full(e: BaseException) -> bool:
    return getattr(e, "errno", None) == errno.ENOSPC or "full" in str(e).lower()


def human_error(what: str, e: BaseException, base: Path) -> str:
    """存 / 查 / 打开缓存出错时，给人看的一句（哪个盘满了、能删哪个文件）。"""
    folder = base.parent
    if _full(e):
        free = free_bytes(folder)
        left = f"（还剩 {free / 1024 ** 2:.0f} MB）" if free is not None else ""
        return (f"模拟结果的缓存{what}不了：{drive_name(folder)}满了{left}。工具接着跑，这些结果这次不存（同样的战斗以后要重算）。"
                f"缓存在 {folder}，关掉界面以后可以删掉 {base.stem} 开头的那几个文件（只是缓存，同一个文件夹里的 pcrcalc_data 别删）；"
                f"也清理一下 {drive_name(folder)}。")
    return f"模拟结果的缓存{what}的时候出错了（{type(e).__name__}: {e}）：这一次不{what}，接着跑。缓存在 {folder}。"


class ResultCache:
    def __init__(self, path: Path, cap: int = CAP):
        self.path = Path(path)                     # 第 0 代（sim_cache.sqlite）：文件夹和名字都从它来
        self.cap = max(int(cap), 64 * 1024)
        self.error = ""                            # 最近一次出错的原因（人话）；没出过错是空的
        self.error_kind = ""                       # 是哪一种错（「存|满了」这样）：原因那句里带着还剩多少 MB，一直在变，说没说过按这个认
        self.errors = 0                            # 一共出过几次错（调用的地方拿它看有没有新的错要说）
        self._lock = threading.Lock()
        self._cur: tuple[int, sqlite3.Connection] | None = None      # 往里存的那一代
        self._prev: tuple[int, sqlite3.Connection] | None = None     # 上一代（只查）
        self._checked = 0.0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                self._refresh(force=True)
        except (OSError, sqlite3.Error) as e:
            self._fail("打开", e)

    # ---------------------------------------------------------------- 一代一代的文件
    def _size(self, gen: int) -> int:
        try:
            return gen_file(self.path, gen).stat().st_size
        except OSError:
            return 0

    def _open(self, gen: int) -> sqlite3.Connection:
        db = sqlite3.connect(str(gen_file(self.path, gen)), check_same_thread=False, timeout=10)
        db.execute("create table if not exists result (key text primary key, body text not null, at real not null)")
        db.commit()
        return db

    def _refresh(self, force: bool = False) -> None:
        """看要不要换一代：别的程序开了更新的一代就跟过去；最新的一代满了就开新的。再把该删的旧文件删掉。要在锁里调。"""
        now = time.time()
        if not force and now - self._checked < CHECK_EVERY:
            return
        self._checked = now
        gens = generations(self.path)
        target = max([*gens, self._cur[0] if self._cur else 0])
        if self._size(target) >= self.cap // 2:
            target += 1
        if self._cur is None or self._cur[0] != target:
            self._move_to(target, gens)
        self._sweep()

    def _move_to(self, target: int, gens: dict[int, Path]) -> None:
        new_cur = (target, self._open(target))
        older = [g for g in gens if g < target]
        prev_gen = max(older) if older else None
        keep: list[tuple[int, sqlite3.Connection]] = [c for c in (self._cur, self._prev) if c is not None]
        new_prev = None
        if prev_gen is not None and self._size(prev_gen) <= self.cap:       # 太大的（以前留下的大文件）不留着查
            new_prev = next((c for c in keep if c[0] == prev_gen), None) or (prev_gen, self._open(prev_gen))
        for c in keep:
            if c is not new_prev:
                c[1].close()
        self._cur, self._prev = new_cur, new_prev

    def _sweep(self) -> None:
        """比上一代更早的、太大没留着查的：删掉（别的程序还开着的删不掉，下次再删）。"""
        alive = {c[0] for c in (self._cur, self._prev) if c is not None}
        for g, p in generations(self.path).items():
            if g in alive or (self._cur is not None and g > self._cur[0]):
                continue
            for f in (p, p.with_name(p.name + "-journal")):
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    break

    def _fail(self, what: str, e: BaseException) -> None:
        self.errors += 1
        self.error_kind = f"{what}|{'满了' if _full(e) else type(e).__name__}"
        self.error = human_error(what, e, self.path)

    # ---------------------------------------------------------------- 查、存
    def get_many(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            try:
                self._refresh()
                for c in (self._cur, self._prev):
                    rest = [k for k in keys if k not in out]
                    if c is None or not rest:
                        continue
                    for i in range(0, len(rest), 500):
                        part = rest[i:i + 500]
                        q = "select key, body from result where key in (%s)" % ",".join("?" * len(part))
                        for k, body in c[1].execute(q, part):
                            out[k] = json.loads(body)
            except (OSError, sqlite3.Error, ValueError) as e:
                self._fail("查", e)
        return out

    def put_many(self, items: dict[str, dict[str, Any]]) -> None:
        if not items:
            return
        now = time.time()
        rows = [(k, json.dumps(v, ensure_ascii=False, separators=(",", ":")), now) for k, v in items.items()]
        with self._lock:
            try:
                self._refresh()
                if self._cur is None:
                    return
                db = self._cur[1]
                try:
                    db.executemany("insert or replace into result (key, body, at) values (?, ?, ?)", rows)
                    db.commit()
                except sqlite3.Error:
                    try:
                        db.rollback()
                    except sqlite3.Error:
                        pass
                    raise
                if self._size(self._cur[0]) >= self.cap // 2:                  # 这一代满了：马上开新的一代
                    self._refresh(force=True)
            except (OSError, sqlite3.Error) as e:
                self._fail("存", e)

    def count(self) -> int:
        n = 0
        with self._lock:
            for c in (self._cur, self._prev):
                if c is not None:
                    try:
                        n += int(c[1].execute("select count(*) from result").fetchone()[0])
                    except sqlite3.Error:
                        pass
        return n

    def files(self) -> dict[int, Path]:
        return generations(self.path)

    def close(self) -> None:
        with self._lock:
            for c in (self._cur, self._prev):
                if c is not None:
                    try:
                        c[1].close()
                    except sqlite3.Error:
                        pass
            self._cur = self._prev = None
