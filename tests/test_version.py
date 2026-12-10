# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""版本号一致性：pyproject 与代码里的常量必须说的是同一件事。"""

from __future__ import annotations

import tomllib
from pathlib import Path

from endcap import REVISION, VERSION_TUPLE, __version__


def test_version_matches_pyproject():
    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == ".".join(str(p) for p in VERSION_TUPLE)
    assert data["tool"]["endcap"]["revision"] == REVISION
    assert __version__ == data["project"]["version"] + data["tool"]["endcap"]["revision"]


def test_version_is_display_form_not_pep440():
    # 1.0.0B 不是合法 PEP 440，所以字母只能待在自定义字段里。
    # 三段数字不写死在这里 —— 升版本时不该顺手改断言（那等于把测试变成复读机）。
    assert REVISION.isalpha() and len(REVISION) == 1
    assert __version__ == ".".join(str(p) for p in VERSION_TUPLE) + REVISION
    assert __version__.count(".") == 2
