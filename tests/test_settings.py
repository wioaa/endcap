# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""配置读写：坏文件要备份，单个坏字段不能拖掉全部设置。"""

from __future__ import annotations

import json

from endcap.ui import settings


def test_roundtrip():
    data = dict(settings.DEFAULTS)
    data.update({"volume": "I:", "tier": "compact", "auto": False, "max_segments": 6})
    settings.save(data)
    loaded = settings.load()
    assert loaded["volume"] == "I:"
    assert loaded["tier"] == "compact"
    assert loaded["auto"] is False
    assert loaded["max_segments"] == 6


def test_corrupt_file_is_backed_up_and_defaults_used():
    path = settings.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    loaded = settings.load()
    assert loaded == settings.DEFAULTS
    backups = list(path.parent.glob("*.broken-*.json"))
    assert backups, "损坏的配置必须留一份，否则查不出为什么设置没生效"


def test_single_bad_field_keeps_the_rest():
    path = settings.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(settings.DEFAULTS)
    payload.update({"volume": "D:", "tier": "nonsense", "max_segments": "abc"})
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = settings.load()
    assert loaded["volume"] == "D:"
    assert loaded["tier"] == "auto"          # 非法值回默认
    assert loaded["max_segments"] == 4       # 非数字回默认
