# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""内核：不依赖 PySide6，可在 CI / CLI / 无头环境跑完整规划。"""

from __future__ import annotations

from .analyzer import Analysis, AnalysisError, Analyzer, estimate_seconds
from .executor import ExecutionReport, Executor, JobState
from .planner import PlanParams

__all__ = [
    "Analysis",
    "AnalysisError",
    "Analyzer",
    "ExecutionReport",
    "Executor",
    "JobState",
    "PlanParams",
    "estimate_seconds",
]
