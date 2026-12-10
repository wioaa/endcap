# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""Endcap —— 把一个大文件搬到卷尾，并尽量压成连续的一段。

包的公开面只有版本与一条说明。界面在 :mod:`endcap.ui`，内核在
:mod:`endcap.core`，两者之间只共享 :mod:`endcap.contract` 里的模型。
"""

from __future__ import annotations

__all__ = ["__version__", "VERSION_TUPLE", "APP_NAME", "TAGLINE"]

#: 三段版本号。字母在 pyproject 的 ``[tool.endcap].revision`` 里，
#: 冻结产物读不到 toml，所以这里也存一份；``tests/test_version.py`` 盯着两者一致。
VERSION_TUPLE = (1, 1, 0)
REVISION = "D"

__version__ = ".".join(str(p) for p in VERSION_TUPLE) + REVISION

APP_NAME = "Endcap"
TAGLINE = "把一个大文件，钉到卷尾"
