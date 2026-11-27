"""界面冒烟：真实 MainWindow + 演示卷，走通"分析 → 换档 → 状态"。

不截图、不依赖显示器（``QT_QPA_PLATFORM=offscreen``）。这里断言的是
**装配与状态机**，视觉另用 scripts/shots.py 在原生平台验收。
"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtTest import QTest  # noqa: E402

from endingdisk.contract.models import Tier  # noqa: E402
from endingdisk.ui.main_window import MainWindow  # noqa: E402


def _wait_analysis(win: MainWindow, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while win._analysis is None and time.monotonic() < deadline:
        QTest.qWait(50)
    assert win._analysis is not None, "演示分析没有在超时内完成"


def test_demo_window_analyzes_and_switches_tier(qapp):
    win = MainWindow(demo=True)
    win.show()
    try:
        _wait_analysis(win)
        assert win._state.value == "planned"
        assert win._plan is not None and win._plan.segments_after == 1
        assert win.chart._analysis is not None

        win._on_tier_picked(Tier.COMPACT)
        assert win._plan is not None and win._plan.segments_after == 3

        win._on_tier_picked(Tier.CLEAR)
        assert win._plan is not None and win._plan.segments_after == 1

        win._on_auto_changed(True)
        assert win._plan is not None and win._plan.segments_after == 1
    finally:
        win.close()


def test_buttons_follow_state(qapp):
    win = MainWindow(demo=True)
    win.show()
    try:
        _wait_analysis(win)
        assert win.control.start_btn.isEnabled()
        assert win.control.analyze_btn.isEnabled()
        assert not win.control.stop_btn.isEnabled()
    finally:
        win.close()


def test_empty_selection_lock(qapp):
    """没选文件时，开始归位必须是灰的 —— 空选择不能被当成整卷。"""
    win = MainWindow(demo=False)
    try:
        assert win._file is None
        assert not win.control.start_btn.isEnabled()
    finally:
        win.close()
