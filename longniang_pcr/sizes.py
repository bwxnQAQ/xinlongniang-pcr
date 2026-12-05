"""文件大小怎么写：和 Windows 资源管理器、GitHub 发布页一样按 1024 算（1 MB = 1024 × 1024 字节）。

2026-12-06 用户转来的：有玩家说 PCRCalculator 的包「应该是 142MB，显示 149MB」。同一个文件（149,393,185 字节）：
以前按 1 MB = 1000 × 1000 字节算是 149，Windows 和 GitHub 按 1024 × 1024 算是 142。现在都照 Windows 的算法写。
（tools/update.py、tools/reset.py 不导入这个包，各自照同样的算法写。放在包的最上面一层：模拟那一层（sim）也要用，它不能引 ui。）
"""
from __future__ import annotations

KB = 1024
MB = 1024 * KB
GB = 1024 * MB


def mb(n: float, digits: int = 0) -> str:
    """字节数 → MB 数（不带单位），例 149393185 → 「142」，digits=1 → 「142.5」。"""
    return f"{n / MB:.{digits}f}"


def human(n: float) -> str:
    """字节数 → 「1.2 GB」「142.5 MB」「340 KB」。"""
    if n >= GB:
        return f"{n / GB:.1f} GB"
    if n >= 100 * KB:
        return f"{n / MB:.1f} MB"
    return f"{n / KB:.0f} KB"
