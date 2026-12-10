# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""后台调用：把一次 ``session.call`` 放到线程里跑。

界面线程从不直接调执行层 —— 一次分析可能两分钟，一次搬簇可能半小时。
线程里只做三件事：拿到会话（可能触发提权）、执行调用、把事件/结果发回界面。

事件从执行层的读线程发进来，用的是 Qt 的队列连接：跨线程 emit 是安全的，
而且界面总是在自己的线程里处理。
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from ..daemon.client import HelperError

__all__ = ["CallWorker"]


class CallWorker(QThread):
    event = Signal(object)
    notice = Signal(str)
    done = Signal(str, object)
    failed = Signal(str, str, bool)

    def __init__(
        self,
        factory: Callable[[Callable[[str], None]], Any],
        op: str,
        payload: dict[str, Any],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._factory = factory
        self._op = op
        self._payload = payload

    def run(self) -> None:  # noqa: D401
        try:
            session = self._factory(self.notice.emit)
            data = session.call(self._op, self._payload, self.event.emit)
        except HelperError as exc:
            self.failed.emit(exc.message, exc.code, exc.needs_admin)
        except OSError as exc:
            # 连不上执行层走这里。``str(OSError)`` 会带上 "[Errno 5]" 这种前缀，
            # 用户看不懂，也没有任何可行动信息；只留我们写的那句说明。
            message = getattr(exc, "strerror", "") or str(exc)
            self.failed.emit(str(message), "helper", False)
        except Exception as exc:  # pragma: no cover - 兜底，线程不能静默死
            self.failed.emit(f"{exc}", "internal", False)
        else:
            self.done.emit(self._op, data)
