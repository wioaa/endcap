#!/usr/bin/env python3
"""无头冒烟：装配真实 MainWindow，跑完"分析 → 换档 → 模拟搬运"。

pytest 里的界面用例只到"出方案"；这里再往下走一步，确认**执行路径**能
把一个 137 段的文件压成一段。用内存执行器而不是 ``FSCTL_MOVE_FILE``：
冒烟不该要求管理员，也不该动真实磁盘。

成功输出 ``[PASS]`` 并以 0 退出；任何一步失败输出 ``[FAIL]`` 并退出 1。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ENDINGDISK_CONFIG", str(Path(tempfile.gettempdir()) / "endingdisk-smoke.json"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from endingdisk.contract.models import Tier  # noqa: E402
from endingdisk.core.demo import DemoExecutor  # noqa: E402
from endingdisk.ui.main_window import MainWindow  # noqa: E402
from endingdisk.ui.theme import DARK, apply_theme  # noqa: E402


def main() -> int:
    app = QApplication([])
    apply_theme(app, DARK)
    win = MainWindow(demo=True)
    win.show()

    deadline = time.monotonic() + 20
    while win._analysis is None and time.monotonic() < deadline:
        QTest.qWait(50)
    if win._analysis is None:
        print("[FAIL] 演示分析超时")
        return 1
    if win._plan is None or win._plan.segments_after != 1:
        print(f"[FAIL] 自动档没有给出单段方案：{win._plan}")
        return 1
    print(f"[PASS] 分析完成：{win._analysis.chosen_tier.value} · 1 段方案")

    win._on_tier_picked(Tier.COMPACT)
    if win._plan is None or win._plan.segments_after != 3:
        print(f"[FAIL] 紧凑档应得 3 段，实际 {getattr(win._plan, 'segments_after', None)}")
        return 1
    print("[PASS] 档位切换：紧凑 → 3 段")

    win._on_tier_picked(Tier.CLEAR)
    if win._plan is None or win._plan.segments_after != 1:
        print("[FAIL] 清场档应得 1 段")
        return 1

    report = DemoExecutor(win._demo_scene, delay_s=0.0).run(win._plan)
    runs = report.final_runs
    if report.state.value != "done" or len(runs) != 1:
        print(f"[FAIL] 模拟搬运：{report.state.value} · {len(runs)} 段")
        return 1
    tail_ok = runs[0].lcn + runs[0].count == win._analysis.volume.total_clusters
    print(f"[PASS] 搬运完成：{len(win._plan.ops)} 段操作 → 1 段，贴尾={tail_ok}")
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
