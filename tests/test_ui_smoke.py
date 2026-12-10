# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""界面冒烟：真实 MainWindow + 演示会话，走通"扫描 → 选文件 → 分析 → 换档 → 搬运"。

不截图、不依赖显示器（``QT_QPA_PLATFORM=offscreen``）。这里断言的是
**装配与状态机**；像素另用 ``scripts/shots.py`` 在原生平台验收。

所有异步步骤都用 ``QTest.qWait`` 轮询真实状态，不靠 sleep 猜时间。
"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtTest import QTest  # noqa: E402

from endcap.contract.models import Tier  # noqa: E402
from endcap.ui.main_window import MainWindow  # noqa: E402


def _wait(win: MainWindow, predicate, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(40)


def _settle(win: MainWindow, timeout: float = 20.0) -> None:
    """等后台调用彻底结束。

    只等 ``_view`` 之类的结果是不够的：done 信号先到、finished 后到，中间
    还有一段"忙"的窗口，此时发起下一个调用会被排队，测试就会等错东西。
    """
    _wait(win, lambda: not win._busy, timeout)
    QTest.qWait(30)
    _wait(win, lambda: not win._busy, timeout)


@pytest.fixture
def win(qapp):
    """每个测试一个窗口，结束时**必须真正销毁**。

    只 ``close()`` 不够：Qt 默认只是隐藏窗口，Python 侧的壳在测试函数返回时
    被 GC，C++ 对象跟着删，而事件队列里可能还有指向它的事件。现象很迷惑 ——
    106 个用例全过，进程退出码却是 0xC0000005，而且只在全量跑时偶发。
    """
    window = MainWindow(demo=True, demo_delay=0.01)
    window._auto_confirm = True  # 无人值守：跳过清场的二次确认
    window.show()
    QTest.qWait(120)  # 让 _load_volumes 把盘符条建出来
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_demo_scan_and_analyze(win):
    win._scan_disk()
    _settle(win)
    assert win._volume is not None
    assert win._volume.mount_point == "I:\\"
    assert win.map._occ, "扫描后地图应当有采样数据"

    win._on_file_dropped(win._demo_path())
    _settle(win)
    assert win._file is not None and win._file.run_count > 100

    win._analyze()
    _settle(win)
    assert win._view is not None
    assert win._view.chosen_tier is Tier.CLEAR
    assert win._view.plan is not None and win._view.plan.segments_after == 1
    assert win.preview._view is not None
    assert win.action_bar.primary.isEnabled()
    assert "整理" in win.action_bar.primary.text()


def test_tier_switch_updates_plan(win):
    win._scan_disk()
    _settle(win)
    win._on_file_dropped(win._demo_path())
    _settle(win)
    win._analyze()
    _settle(win)

    win._on_tier_picked(Tier.COMPACT)
    _settle(win)
    assert win._view.plan is not None and win._view.plan.segments_after == 3

    win._on_tier_picked(Tier.SAFE)
    _settle(win)
    assert win._view.plan is None, "保守档在这块合成卷上应当不可行"
    assert not win.action_bar.primary.isEnabled()


def test_empty_state_locks_primary(win):
    """没扫盘时主按钮是"扫描磁盘"，没选文件时是"选择文件…"，都不是"开始整理"。"""
    assert win._file is None
    assert win.action_bar.primary.text() == "扫描磁盘"


def test_move_runs_through_and_updates_file(win):
    win._scan_disk()
    _settle(win)
    win._on_file_dropped(win._demo_path())
    _settle(win)
    win._analyze()
    _settle(win)
    before = win._file.run_count

    win._start_move()
    _wait(win, lambda: "整理完成" in win.action_bar.status.text(), timeout=30)
    assert "整理完成" in win.action_bar.status.text()
    assert win._file is not None and win._file.run_count == 1
    assert before > 100
    # 搬完之后目标文件应当只剩一段，且地图上还留着"已腾空"的痕迹
    assert len(win._file_extents) == 1
    assert win._freed_extents
    assert win.action_bar.primary.text() == "分析"
