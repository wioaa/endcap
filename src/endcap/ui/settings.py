# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""用户配置：JSON，不用 QSettings。

QSettings 写注册表：看不见、拷不走、贴不进 issue。JSON 放在
``%APPDATA%\\Endcap\\settings.json``，可用 ``ENDCAP_CONFIG`` 覆盖。
原子写 + 损坏备份：坏了要能查，不能静默重置。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

__all__ = ["DEFAULTS", "config_path", "load", "save"]

DEFAULTS: dict = {
    "volume": "",
    "tier": "auto",
    "auto": True,
    "max_segments": 4,
    # 自动找候选的规则（最小大小 GiB / 距卷尾百分比），默认等于「标准」档。
    "find_min_gib": 1.0,
    "find_tail_percent": 12.5,
    # 尾区过滤默认关闭：空闲空间大的卷上，卷尾往往一个够大的文件都没有，
    # 当成硬门槛会让「自动找」永远返回空结果。
    "find_tail_filter": False,
    "find_sort": "score",
    "geometry": [1420, 980],
}


def config_path() -> Path:
    override = os.environ.get("ENDCAP_CONFIG")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Endcap" / "settings.json"


def load() -> dict:
    path = config_path()
    data = dict(DEFAULTS)
    if not path.exists():
        return data
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("配置根节点不是对象")
    except Exception:
        try:
            path.replace(path.with_suffix(f".broken-{int(time.time())}.json"))
        except OSError:
            pass
        return data

    # 逐字段恢复：一个坏字段不该拖掉全部设置。
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        if isinstance(default, int) and not isinstance(value, bool):
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = default
        if isinstance(default, bool):
            value = bool(value)
        if key == "tier" and value not in ("auto", "safe", "balanced", "compact", "clear"):
            value = default
        data[key] = value
    return data


def save(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: data.get(key, value) for key, value in DEFAULTS.items()}
    fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
