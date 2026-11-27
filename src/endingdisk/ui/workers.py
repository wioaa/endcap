"""后台线程：分析、搬运。

两条原则：

* 线程里**不碰界面**，只发信号；界面线程只做渲染。
* 取消是协作式的：``threading.Event`` 传进内核，内核在循环点检查。点「停止」
  之后最坏要等当前一段搬完 —— 这是 ``FSCTL_MOVE_FILE`` 的原子性决定的，
  假装能立刻停只会让"已完成/未完成"说不清。
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QThread, Signal

from ..contract.models import Plan
from ..core.analyzer import Analysis, AnalysisError, Analyzer
from ..core.demo import DemoExecutor, build_demo_scene
from ..core.executor import Executor
from ..core.planner import PlanParams
from ..contract.models import Tier

__all__ = ["AnalyzeWorker", "RunWorker"]


class AnalyzeWorker(QThread):
    stageChanged = Signal(str)
    scanProgress = Signal(int, str)
    completed = Signal(object)
    failed = Signal(str, bool)

    def __init__(
        self,
        path: str,
        tier: Tier,
        params: PlanParams,
        *,
        demo: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._path = path
        self._tier = tier
        self._params = params
        self._demo = demo
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:  # noqa: D401
        try:
            if self._demo:
                scene = build_demo_scene(self._params, self._tier)
                self.completed.emit(scene.analysis)
                return
            analyzer = Analyzer()
            analysis = analyzer.analyze(
                self._path,
                tier=self._tier,
                params=self._params,
                on_stage=self.stageChanged.emit,
                on_scan=self.scanProgress.emit,
                should_cancel=self.cancel_event.is_set,
            )
            if self.cancel_event.is_set():
                self.failed.emit("已取消", False)
                return
            self.completed.emit(analysis)
        except AnalysisError as exc:
            self.failed.emit(exc.reason, exc.needs_admin)
        except Exception as exc:  # pragma: no cover - 兜底，不能让线程静默死掉
            self.failed.emit(f"分析失败：{exc}", False)


class RunWorker(QThread):
    progressed = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        analysis: Analysis,
        plan: Plan,
        *,
        demo: bool = False,
        delay_s: float = 0.0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._analysis = analysis
        self._plan = plan
        self._demo = demo
        self._delay = delay_s
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:  # noqa: D401
        try:
            if self._demo:
                scene = build_demo_scene()
                executor = DemoExecutor(
                    scene,
                    delay_s=self._delay,
                    on_progress=self.progressed.emit,
                    should_cancel=self.cancel_event.is_set,
                )
            else:
                executor = Executor(
                    on_progress=self.progressed.emit,
                    should_cancel=self.cancel_event.is_set,
                )
            report = executor.run(self._plan)
            self.completed.emit(report)
        except Exception as exc:  # pragma: no cover
            self.failed.emit(f"执行失败：{exc}")
