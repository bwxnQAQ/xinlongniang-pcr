"""练度：一台电脑上存好几份账号数据（多账号的玩家一个游戏账号一份），名字自己起（2026-12-06 用户要的）。

每一份是 data/ 下的一个账号数据文件：第一份是 data/account.json（以前只有这一份，升级上来的直接当成第一份「练度1」，不用重扫），
新建的依次是 data/account_2.json、data/account_3.json……；名单和现在选的是哪一份记在 data/accounts.json。
没有 data/accounts.json 的时候（刚拿到手、以前的版本升级上来）就当只有「练度1」一份，有了改动才写这个文件。

界面上「扫描角色和练度」那一栏选练度、新建、改名、删除；扫描写进选中的那一份。点「黎明界迷宫」开始时，有两份以上就弹窗问
这一次用哪一份（只有一份不问）。界面开功能时把那一份的文件名放进环境变量 LNPCR_ACCOUNT：功能跑着的时候界面上就算换了练度，
正在跑的这一项也一直用开始时的那一份。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from longniang_pcr import paths

INDEX = "accounts.json"                  # data/ 下：练度名单、现在选的是哪一份
FIRST = "account.json"                   # 第一份（以前唯一的那一份）
ENV = "LNPCR_ACCOUNT"                    # 界面开功能时放的：这一项用哪一份（文件名）
NAME_MAX = 16                            # 名字最多几个字
FILE_RE = re.compile(r"^account(_[0-9]{1,3})?\.json$")
PROGRESS_DIR = ("logs", "scan_progress")    # 「继续扫描」的进度：每个练度一份（见 account/progress.py）


@dataclass
class Profile:
    name: str
    file: str                            # data/ 下的文件名：account.json、account_2.json……


class Book:
    """练度名单。改了以后调 save() 才写进 data/accounts.json。"""

    def __init__(self, root: Path, items: list[Profile], current: str):
        self.root, self.items, self.current = root, items, current

    # ---- 查 ----
    def find(self, file: str) -> Profile | None:
        return next((p for p in self.items if p.file == file), None)

    def active(self) -> Profile:
        """这一次用哪一份：界面开功能时给了（环境变量）就用那一份，不然用名单里选中的。"""
        want = os.environ.get(ENV, "")
        return self.find(want) or self.find(self.current) or self.items[0]

    def path(self, p: Profile | None = None) -> Path:
        return self.root / "data" / (p or self.active()).file

    def backup_path(self, p: Profile) -> Path:
        f = self.path(p)
        return f.with_name(f.stem + ".上一份" + f.suffix)

    def progress_path(self, p: Profile | None = None) -> Path:
        return self.root.joinpath(*PROGRESS_DIR) / (Path((p or self.active()).file).stem + ".json")

    def rows(self) -> list[dict[str, Any]]:
        """界面要显示的：每一份的名字、文件、有几个角色、什么时候扫的、是不是选中的。"""
        out = []
        for p in self.items:
            units, when = 0, ""
            try:
                d = json.loads(self.path(p).read_text(encoding="utf-8"))
                units, when = len(d.get("units") or []), str(d.get("updated") or "")
            except (OSError, ValueError, AttributeError):
                pass
            out.append({"name": p.name, "file": p.file, "units": units, "updated": when, "current": p.file == self.current})
        return out

    # ---- 改 ----
    def check_name(self, name: str, skip: str = "") -> str:
        """名字能不能用：能用返回整理好的名字，不能用抛 ValueError（说清楚为什么）。"""
        name = " ".join(str(name or "").split())
        if not name:
            raise ValueError("名字不能是空的")
        if len(name) > NAME_MAX:
            raise ValueError(f"名字最多 {NAME_MAX} 个字")
        if any(p.name == name and p.file != skip for p in self.items):
            raise ValueError(f"已经有一个叫「{name}」的练度了")
        return name

    def suggest(self) -> str:
        """新建时先填上的名字：练度2、练度3……里第一个没人用的。"""
        n = len(self.items) + 1
        while any(p.name == f"练度{n}" for p in self.items):
            n += 1
        return f"练度{n}"

    def add(self, name: str) -> Profile:
        """新建一份（空的，扫描以后才有数据），并且选中它（接下来的扫描写进它）。"""
        name = self.check_name(name)
        used = {p.file for p in self.items}
        for n in range(1, 1000):
            file = FIRST if n == 1 else f"account_{n}.json"
            if file not in used and not (self.root / "data" / file).exists():     # 磁盘上有同名的旧文件也不用：不认领来历不明的数据
                break
        else:
            raise ValueError("练度太多了")
        p = Profile(name, file)
        self.items.append(p)
        self.current = file
        return p

    def rename(self, file: str, name: str) -> None:
        p = self.find(file)
        if p is None:
            raise ValueError("没有这个练度")
        p.name = self.check_name(name, skip=file)

    def select(self, file: str) -> None:
        if self.find(file) is None:
            raise ValueError("没有这个练度")
        self.current = file

    def remove(self, file: str) -> Profile:
        """删掉一份：名单里去掉，它的账号数据（连上一份）、继续扫描的进度一起删。只剩一份时不让删。"""
        p = self.find(file)
        if p is None:
            raise ValueError("没有这个练度")
        if len(self.items) <= 1:
            raise ValueError("只剩这一个练度了，不能删（要清空数据用「恢复初始状态」）")
        for f in (self.path(p), self.backup_path(p), self.progress_path(p)):
            f.unlink(missing_ok=True)
        self.items.remove(p)
        if self.current == file:
            self.current = self.items[0].file
        return p

    def save(self) -> None:
        f = self.root / "data" / INDEX
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps({"current": self.current, "list": [{"name": p.name, "file": p.file} for p in self.items]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(f)


def load(root: Path | None = None) -> Book:
    """读练度名单。没有名单（刚拿到手、以前的版本升级上来）、名单坏了：当成只有「练度1」（data/account.json）一份。"""
    root = root or paths.PROJECT_ROOT
    items: list[Profile] = []
    current = ""
    try:
        d = json.loads((root / "data" / INDEX).read_text(encoding="utf-8"))
        for x in d.get("list") or []:
            name, file = " ".join(str(x.get("name") or "").split())[:NAME_MAX], str(x.get("file") or "")
            if name and FILE_RE.match(file) and file not in {p.file for p in items}:
                items.append(Profile(name, file))
        current = str(d.get("current") or "")
    except (OSError, ValueError, AttributeError, TypeError):
        items = []
    if not items:
        items = [Profile("练度1", FIRST)]
    if current not in {p.file for p in items}:
        current = items[0].file
    return Book(root, items, current)


def active(root: Path | None = None) -> Profile:
    return load(root).active()


def active_path(root: Path | None = None) -> Path:
    """这一次用的那一份账号数据的文件（迷宫、扫描、界面热身都读它）。"""
    book = load(root)
    return book.path(book.active())


def label(root: Path | None = None) -> str:
    """说话时怎么称呼这一份：只有一份时不提名字（多账号才要分清），有好几份时是「练度「名字」」。"""
    book = load(root)
    return f"练度「{book.active().name}」" if len(book.items) > 1 else ""
