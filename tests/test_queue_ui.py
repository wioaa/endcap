# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""自动找的两个对话框：规则开关的可见状态、候选队列的顺序与选择。

这里断言的是**行为**而不是像素：开关关掉时百分比输入框必须真的禁用（用户要能
一眼看出"当前不生效"），队列的顺序必须跟着预设变、勾选状态不能因为重排丢失。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from endcap.contract.models import Candidate, FindRules, VolumeInfo  # noqa: E402
from endcap.ui.theme import DARK  # noqa: E402
from endcap.ui.widgets.finder_dialog import FinderDialog  # noqa: E402
from endcap.ui.widgets.queue_dialog import QueueDialog  # noqa: E402


def _volume() -> VolumeInfo:
    return VolumeInfo(
        mount_point="X:\\",
        device_path="\\\\.\\X:",
        label="测试卷",
        filesystem="NTFS",
        cluster_size=4096,
        total_clusters=1000,
        free_clusters=500,
    )


def _candidates() -> list[Candidate]:
    def make(name: str, size_mib: int, distance: int) -> Candidate:
        size = size_mib << 20
        return Candidate(
            path=f"X:/{name}",
            size_bytes=size,
            runs=1,
            distance_clusters=distance,
            score=size / (1.0 + distance * 4096),
        )

    return [
        make("mid_near.bin", 4, 0),
        make("big_far.bin", 16, 900),
        make("small_near.bin", 1, 5),
    ]


def test_finder_dialog_tail_filter_is_off_by_default(qapp):
    """默认不按尾区过滤 —— 这才是「能出候选」的默认值。"""
    dialog = FinderDialog(DARK, _volume(), FindRules(min_size_bytes=1024**3))
    try:
        assert dialog.tail_filter.isChecked() is False
        assert dialog.tail_percent.isEnabled() is False, "不生效的输入框必须禁用"
        assert dialog.rules().tail_filter is False
    finally:
        dialog.deleteLater()


def test_finder_dialog_tail_filter_enables_the_percent(qapp):
    dialog = FinderDialog(DARK, _volume(), FindRules(min_size_bytes=1024**3))
    try:
        dialog.tail_filter.setChecked(True)
        assert dialog.tail_percent.isEnabled() is True, "打开开关就该能调比例"
        dialog.tail_percent.setValue(7.5)
        rules = dialog.rules()
        assert rules.tail_filter is True
        assert rules.tail_percent == pytest.approx(7.5)
    finally:
        dialog.deleteLater()


def test_finder_dialog_remembers_sort(qapp):
    dialog = FinderDialog(DARK, _volume(), FindRules(min_size_bytes=1024**3), sort="size_desc")
    try:
        assert dialog.sort_key() == "size_desc"
        dialog.sort.setCurrentIndex(dialog.sort.findData("size_asc"))
        assert dialog.sort_key() == "size_asc"
    finally:
        dialog.deleteLater()


def test_queue_dialog_follows_sort_preset(qapp):
    dialog = QueueDialog(DARK, _candidates(), _volume(), sort="size_desc")
    try:
        names = [row.candidate.path.rsplit("/", 1)[-1] for row in dialog._rows]
        assert names == ["big_far.bin", "mid_near.bin", "small_near.bin"]
        dialog.sort.setCurrentIndex(dialog.sort.findData("size_asc"))
        names = [row.candidate.path.rsplit("/", 1)[-1] for row in dialog._rows]
        assert names == ["small_near.bin", "mid_near.bin", "big_far.bin"]
    finally:
        dialog.deleteLater()


def test_queue_dialog_keeps_selection_across_resort(qapp):
    """重排不能把用户取消的勾又勾回来 —— 那等于偷偷改了队列内容。"""
    dialog = QueueDialog(DARK, _candidates(), _volume(), sort="score")
    try:
        target = "X:/big_far.bin"
        for row in dialog._rows:
            if row.candidate.path == target:
                row.check.setChecked(False)
        assert target not in dialog.selected()

        dialog.sort.setCurrentIndex(dialog.sort.findData("size_desc"))
        assert target not in dialog.selected(), "重排后仍然不该被选上"
        assert len(dialog.selected()) == 2
    finally:
        dialog.deleteLater()


def test_queue_dialog_defaults_to_everything_and_disables_empty_start(qapp):
    dialog = QueueDialog(DARK, _candidates(), _volume())
    try:
        assert len(dialog.selected()) == 3
        dialog._set_all(False)
        assert dialog.selected() == []
        assert dialog.start_btn.isEnabled() is False, "一个都没选就不该能开始"
    finally:
        dialog.deleteLater()


def test_queue_walks_every_item_then_finishes(qapp):
    """队列必须把清单走完并收尾 —— 这是「自动队列处理」的最小闭环。

    用演示会话（合成卷、内存执行器）跑，不碰真实磁盘。
    """
    import time

    from PySide6.QtTest import QTest

    from endcap.ui.main_window import MainWindow

    def settle(timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            QTest.qWait(30)
            if not win._busy:
                QTest.qWait(30)
                if not win._busy:
                    return

    win = MainWindow(demo=True, demo_delay=0.01)
    try:
        win._auto_confirm = True
        win.show()
        QTest.qWait(120)  # 让 _load_volumes 建出盘符条

        win._scan_disk()
        settle()
        assert win._volume is not None, "演示会话应当完成扫描"

        path = win._demo_path()
        win._start_queue([path, path], win._volume.mount_point)

        deadline = time.monotonic() + 120
        while win._queue_active and time.monotonic() < deadline:
            QTest.qWait(40)

        assert win._queue_active is False, "队列必须自己收尾，不能挂住"
        assert win._queue_pos == 2, "两个条目都要走过"
        assert win._queue_ok + len(win._queue_skipped) == 2
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()
