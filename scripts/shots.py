#!/usr/bin/env python3
"""界面截图（视觉评审用）。

**必须用原生平台**：offscreen 后端缺 CJK 字体，中文会变成方块。所以这个
脚本不设 QT_QPA_PLATFORM，直接抓真实窗口。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from endingdisk.contract.models import Tier  # noqa: E402
from endingdisk.ui.main_window import MainWindow  # noqa: E402
from endingdisk.ui.theme import DARK, apply_theme  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "shots"


def wait_analysis(win: MainWindow, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while win._analysis is None and time.monotonic() < deadline:
        QTest.qWait(50)


def main() -> int:
    OUT.mkdir(exist_ok=True)
    app = QApplication([])
    apply_theme(app, DARK)
    win = MainWindow(demo=True)
    win.show()
    wait_analysis(win)
    QTest.qWait(400)
    win.grab().save(str(OUT / "01-auto-clear.png"))

    win._on_tier_picked(Tier.COMPACT)
    QTest.qWait(300)
    win.grab().save(str(OUT / "02-compact.png"))

    win._on_tier_picked(Tier.SAFE)
    QTest.qWait(300)
    win.grab().save(str(OUT / "03-infeasible.png"))

    win.close()
    print(f"截图已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
