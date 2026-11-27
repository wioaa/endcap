"""命名管道端到端：握手、请求、事件、拒绝、退出。

用的是**真的**命名管道（不是内存替身），因为最容易出错的恰恰是系统调用那层：
同步句柄上的阻塞读会不会卡住写、连接建立的先后顺序、断开后能不能重连。
这些只有真跑一遍才知道。
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from endingdisk.daemon.client import HelperClient, HelperError, new_pipe_name
from endingdisk.daemon.server import HelperServer, events_name

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="命名管道只在 Windows 上")

TOKEN = "0123456789abcdef0123456789abcdef"


class Boom(Exception):
    pass


class StubSession:
    """执行层替身：不动磁盘，专测协议。"""

    elevated = False

    def __init__(self) -> None:
        self.cancelled = False

    def call(self, op, payload, emit):
        if op == "ping":
            return {"elevated": False, "has_volume": False, "has_file": False, "busy": False}
        if op == "volumes":
            return {"volumes": []}
        if op == "slow":
            for i in range(3):
                emit({"event": "progress", "done_clusters": i + 1, "total_clusters": 3})
                time.sleep(0.01)
            return {"ok": True}
        if op == "cancel":
            self.cancelled = True
            return {"cancelled": True}
        if op == "boom":
            raise RuntimeError("执行层炸了")
        if op == "reject":
            from endingdisk.daemon.session import RequestError

            raise RequestError("这个盘不行", code="no_volume")
        raise AssertionError(f"未知 op {op}")


def start_server(name: str, *, token: str = TOKEN, parent: int | None = None, session=None):
    server = HelperServer(
        name,
        token=token,
        parent_pid=os.getpid() if parent is None else parent,
        session=session or StubSession(),
        idle_exit_s=0,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_handshake_request_and_quit():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        info = client.connect()
        assert info["pid"] == os.getpid()
        assert client.info["pid_check"] is True
        assert client.request("ping")["elevated"] is False
        assert client.request("volumes")["volumes"] == []
        client.request("quit")
        thread.join(timeout=5)
        assert not thread.is_alive(), "quit 之后服务端应当退出"
    finally:
        client.close(say_bye=False)


def test_events_arrive_on_the_event_pipe_in_order():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    seen: list[int] = []
    try:
        client.connect()
        data = client.request("slow", on_event=lambda e: seen.append(e.get("done_clusters") or 0))
        assert data["ok"] is True
        assert seen == [1, 2, 3], "进度事件应当按顺序、在响应之前全部到达"
    finally:
        client.close()
        thread.join(timeout=5)


def test_wrong_token_is_rejected():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, "ffffffffffffffffffffffffffffffff")
    with pytest.raises(HelperError) as info:
        client.connect()
    assert info.value.code in ("handshake", "disconnected", "timeout")
    client.close(say_bye=False)
    thread.join(timeout=5)
    assert not thread.is_alive(), "令牌不对时服务端应当直接退出，而不是继续挂着"


def test_foreign_parent_is_rejected():
    """不是发起者的进程连上来，服务端必须直接断开。"""
    name = new_pipe_name()
    server, thread = start_server(name, parent=1)
    client = HelperClient(name, TOKEN)
    with pytest.raises((HelperError, OSError)):
        client.connect()
    client.close(say_bye=False)
    thread.join(timeout=5)
    assert not thread.is_alive(), "陌生 PID 连上来时服务端应当退出"


def test_error_response_keeps_code_and_message():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        client.connect()
        with pytest.raises(HelperError) as info:
            client.request("reject")
        assert info.value.code == "no_volume"
        assert "这个盘不行" in info.value.message
    finally:
        client.close()
        thread.join(timeout=5)


def test_internal_failure_does_not_kill_the_server():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        client.connect()
        with pytest.raises(HelperError) as info:
            client.request("boom")
        assert info.value.code == "internal"
        # 服务端还活着：下一个请求照常
        assert client.request("ping")["busy"] is False
    finally:
        client.close()
        thread.join(timeout=5)


def test_events_pipe_name_is_derived():
    assert events_name("X") == "X-evt"
