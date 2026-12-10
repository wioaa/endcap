#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""界面截图（视觉评审与文档用）。

**必须用原生平台**：offscreen 后端缺 CJK 字体，中文会变成方块。所以这个
脚本不设 ``QT_QPA_PLATFORM``，直接抓真实窗口。

产出四张，对应一次完整操作的四个瞬间：
``01-analyzed`` 分析完成的文件区视图、``02-whole`` 整盘视图、
``03-moving`` 搬运中、``04-done`` 完成后的前后对比。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from endcap.ui.main_window import MainWindow  # noqa: E402
from endcap.ui.theme import DARK, apply_theme  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "shots"


def wait_until(predicate, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(40)
    return predicate()


def settle(win: MainWindow, timeout: float = 25.0) -> None:
    wait_until(lambda: not win._busy, timeout)
    QTest.qWait(30)
    wait_until(lambda: not win._busy, timeout)


def shoot(win: MainWindow, name: str) -> None:
    QTest.qWait(220)
    path = OUT / name
    win.grab().save(str(path))
    print(f"  {path.name}")


def main() -> int:
    OUT.mkdir(exist_ok=True)
    app = QApplication([])
    apply_theme(app, DARK)
    # 每段 1.4 秒，中间那张"搬运中"才抓得到
    win = MainWindow(demo=True, demo_delay=1.4)
    win._auto_confirm = True
    win.show()
    QTest.qWait(200)

    win._scan_disk()
    settle(win)
    win._on_file_dropped(win._demo_path())
    settle(win)
    win._analyze()
    settle(win)
    shoot(win, "01-analyzed.png")

    win._set_mode("whole")
    settle(win)
    shoot(win, "02-whole.png")

    win._start_move()
    wait_until(lambda: win.action_bar.progress.value() > 0, 20)
    shoot(win, "03-moving.png")
    wait_until(lambda: "整理完成" in win.action_bar.status.text(), 40)
    shoot(win, "04-done.png")

    win.close()
    print(f"截图已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
