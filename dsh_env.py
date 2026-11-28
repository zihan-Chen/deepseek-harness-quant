# -*- coding: utf-8 -*-
"""环境自检/修补（导入即生效，无副作用）。

修复背景（2026-11-28）：本机 `TEMP`/`TMP` 是 Windows 8.3 短路径
（`C:\\Users\\ADMINI~1\\AppData\\Local\\Temp`），SQLite 在需要落排序临时文件时
（任何带 `GROUP BY` / `ORDER BY` 的查询）报 `unable to open database file`，
导致 `scan.load_quality()`、因子查询、审计脚本等随即失败。

处理：仅当检测到 `~` 短路径时，把 TEMP/TMP 指到仓库内 `data/tmp`（可写、随仓库忽略）。
其他环境（正常长路径）不做任何改动。
"""
import os
from pathlib import Path

_BASE = Path(__file__).resolve().parent


def fix_temp() -> None:
    cur = (os.environ.get("TEMP") or "") + (os.environ.get("TMP") or "")
    if "~" not in cur:
        return
    target = _BASE / "data" / "tmp"
    try:
        target.mkdir(parents=True, exist_ok=True)
        os.environ["TEMP"] = os.environ["TMP"] = str(target)
    except Exception:
        pass


fix_temp()
