"""界面启动入口。"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .theme import DARK, apply_theme
from .main_window import MainWindow

__all__ = ["run_gui"]


def run_gui(
    demo: bool = False,
    shot: str | None = None,
    script: str = "",
    demo_delay: float = 0.12,
    shot_delay: int | None = None,
) -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("EndingDisk")
    apply_theme(app, DARK)
    window = MainWindow(demo=demo, demo_delay=demo_delay)
    window.show()
    if demo and script:
        window.run_demo_script(move=script in ("move", "done"))
    if shot:
        # 截图必须等脚本跑完（分析走 QThread，没法同步等）。
        delay = shot_delay if shot_delay is not None else (4000 if script else 1200)
        if script == "done":
            delay = shot_delay if shot_delay is not None else 14000

        def grab() -> None:
            window.grab().save(shot)
            app.quit()

        QTimer.singleShot(delay, grab)
    return app.exec()
