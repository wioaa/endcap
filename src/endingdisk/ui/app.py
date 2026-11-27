"""界面启动入口。"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .theme import DARK, apply_theme
from .main_window import MainWindow

__all__ = ["run_gui"]


def run_gui(demo: bool = False, shot: str | None = None) -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("EndingDisk")
    apply_theme(app, DARK)
    window = MainWindow(demo=demo)
    window.show()
    if shot:
        # 演示分析跑在 QThread 里，等它出结果再截图。
        def grab() -> None:
            window.grab().save(shot)
            app.quit()

        QTimer.singleShot(2200 if demo else 4000, grab)
    return app.exec()
