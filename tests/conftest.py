# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""pytest 公共装置。

两件事必须在导入 Qt 之前做掉：

1. 强制 ``offscreen`` —— CI 与本地无显示环境都能跑界面用例；
2. 把配置文件指到临时目录 —— 界面关窗会写配置，不隔离就会污染开发机
   （旧项目为此让冒烟测试红过一次）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# src 布局 + 不要求 pip install：把 src 放进 sys.path，conftest 在收集阶段
# 就会被导入，所以连 `pytest --collect-only`（testflow 的套件清单）也能用。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("ENDCAP_CONFIG", str(tmp_path / "settings.json"))
    return tmp_path / "settings.json"


@pytest.fixture(scope="session")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    # 兜底清理：解释器拆模块时如果还有顶层窗口没销毁，Qt 会在 C 层访问违例。
    # 表现很有欺骗性 —— 所有用例都 PASS，只是进程退出码 0xC0000005。
    for widget in app.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    app.processEvents()
    app.quit()
