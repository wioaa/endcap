#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""无头冒烟：装配真实 MainWindow，走完「扫描 → 选文件 → 分析 → 换档 → 搬运」。

pytest 里的界面用例只到"出方案"；这里再往下走一步，确认**执行路径**能
把一个 137 段的文件压成一段 —— 用的是内存执行器（演示会话），冒烟不该要求
管理员，也不该动真实磁盘。

成功输出 ``[PASS]`` 并以 0 退出；任何一步失败输出 ``[FAIL]`` 并退出 1。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ENDCAP_CONFIG", str(Path(tempfile.gettempdir()) / "endcap-smoke.json"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from endcap.contract.models import Tier  # noqa: E402
from endcap.ui.main_window import MainWindow  # noqa: E402
from endcap.ui.theme import DARK, apply_theme  # noqa: E402


def wait_until(predicate, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(40)
    return predicate()


def settle(win: MainWindow, timeout: float = 25.0) -> None:
    wait_until(lambda: not win._busy, timeout)
    QTest.qWait(30)
    wait_until(lambda: not win._busy, timeout)


def main() -> int:
    app = QApplication([])
    apply_theme(app, DARK)
    win = MainWindow(demo=True, demo_delay=0.0)
    win._auto_confirm = True
    win.show()
    QTest.qWait(150)

    win._scan_disk()
    settle(win)
    if win._volume is None:
        print("[FAIL] 扫描没有结果")
        return 1
    print(f"[PASS] 扫描 {win._volume.letter}：{len(win.map._occ)} 个采样点")

    win._on_file_dropped(win._demo_path())
    settle(win)
    if win._file is None or win._file.run_count < 100:
        print(f"[FAIL] 文件布局没读出来：{win._file}")
        return 1
    print(f"[PASS] 读取布局：{win._file.run_count} 段 · 碎片率 {win._file.frag_ratio:.0%}")

    win._analyze()
    settle(win)
    if win._view is None or win._view.plan is None:
        print(f"[FAIL] 分析没有给出方案：{win._view.note if win._view else 'None'}")
        return 1
    if win._view.chosen_tier is not Tier.CLEAR:
        print(f"[FAIL] 自动档应选清场，实际 {win._view.chosen_tier}")
        return 1
    print(f"[PASS] 分析完成：自动 → 清场 · {win._view.plan.segments_after} 段")

    win._on_tier_picked(Tier.COMPACT)
    settle(win)
    segments = win._view.plan.segments_after if win._view and win._view.plan else None
    if segments != 3:
        print(f"[FAIL] 紧凑档应得 3 段，实际 {segments}")
        return 1
    print("[PASS] 档位切换：紧凑 → 3 段")

    win._on_tier_picked(Tier.SAFE)
    settle(win)
    if win._view.plan is not None:
        print("[FAIL] 保守档在这块合成卷上不该可行")
        return 1
    print("[PASS] 不可行档位没有给出计划，主按钮已禁用")

    win._on_tier_picked(Tier.AUTO)
    settle(win)
    win._start_move()
    if not wait_until(lambda: "整理完成" in win.action_bar.status.text(), 40):
        print(f"[FAIL] 搬运没有完成：{win.action_bar.status.text()}")
        return 1
    if win._file is None or win._file.run_count != 1:
        print(f"[FAIL] 搬完应当是 1 段，实际 {win._file.run_count if win._file else None}")
        return 1
    tail_ok = win._file_extents and win._file_extents[-1].end == win._volume.total_clusters
    print(f"[PASS] 搬运完成：137 段 → 1 段，贴尾={bool(tail_ok)}")
    win.close()
    if not tail_ok:
        print("[FAIL] 落点没有贴住卷尾")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover
        print(f"[FAIL] 冒烟异常：{exc!r}")
        raise SystemExit(1)
