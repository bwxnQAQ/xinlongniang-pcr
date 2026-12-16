"""每个新设备会话读取同一份持久化测试开关，不改变模拟器设置。"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from longniang_pcr import paths


@dataclass(frozen=True)
class FallbackMode:
    capture: bool = False
    touch: bool = False

    @staticmethod
    def path() -> Path:
        return paths.runtime_dir() / "mumu-fallback.json"

    @classmethod
    def load(cls) -> FallbackMode:
        try:
            data = json.loads(cls.path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        return cls(data.get("capture") is True, data.get("touch") is True)

    def save(self) -> None:
        path = self.path()
        with NamedTemporaryFile(dir=path.parent, suffix=".new", delete=False, mode="w", encoding="utf-8") as f:
            json.dump(asdict(self), f)
        temp = Path(f.name)
        try:
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
