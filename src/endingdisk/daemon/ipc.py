"""进程间传输：命名管道 + 帧收发。

为什么用命名管道而不是 socket / 文件：

* socket 要选端口，还要处理防火墙提示；
* 临时文件当信箱能做，但清理、并发、权限都是额外风险；
* 命名管道是 Windows 上现成的、有 ACL 的单机 IPC，默认 DACL 就是
  「创建者 + SYSTEM + Administrators」，别的标准用户连不上。

安全模型（写清楚，因为它决定了这个工具的边界）：

1. 管道名由界面层生成，带 128 位随机串，只通过命令行交给 helper。**管道名
   本身就是凭据**：猜不到就连接不上。
2. helper 只接受**父进程 PID** 的连接（``--parent`` 显式传入，因为提权后
   父子关系会被 UAC 打断）。同机其它进程即使知道名字也会被拒。
3. 握手帧必须带一次性 token；握手成功后 token 立即作废。
4. 协议只允许执行层自己算出来的计划，客户端不能提交 ops（见 session 注释）。

第 1 条单独用不够（同用户进程可以读别人的命令行），所以 2、3 必须一起用。
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Any

from ..contract.wire import FrameDecoder, ProtocolError, encode_frame

__all__ = [
    "ConnectionClosed",
    "MessageReader",
    "MemoryTransport",
    "PipeClient",
    "PipeServer",
    "Transport",
    "iter_messages",
    "send_message",
]

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3

ERROR_PIPE_CONNECTED = 535
ERROR_PIPE_BUSY = 231
ERROR_BROKEN_PIPE = 109
ERROR_NO_DATA = 232
ERROR_PIPE_NOT_CONNECTED = 233

#: 单次读的缓冲。帧可能比它大，解码器会自己拼。
CHUNK = 64 * 1024


class ConnectionClosed(Exception):
    """对端关闭或管道断开。"""


class Transport:
    def send(self, data: bytes) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    def recv(self, size: int) -> bytes:  # pragma: no cover - 抽象
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - 抽象
        pass


def send_message(transport: Transport, message: dict[str, Any]) -> None:
    transport.send(encode_frame(message))


class MessageReader:
    """按帧读消息，内部保留半帧。

    握手时读到的第一块数据里可能已经带了下一帧（客户端连续发两个请求），
    所以解码器必须跟着连接走，不能每次调用新建一个 —— 那会丢掉多读的字节。
    """

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._decoder = FrameDecoder()
        self._pending: list[dict[str, Any]] = []

    def read(self) -> dict[str, Any]:
        while not self._pending:
            chunk = self._transport.recv(CHUNK)
            if not chunk:
                raise ConnectionClosed("对端关闭了连接")
            self._pending.extend(self._decoder.feed(chunk))
        return self._pending.pop(0)


def iter_messages(transport: Transport):
    """阻塞读消息。对端断开时抛 :class:`ConnectionClosed`。"""
    reader = MessageReader(transport)
    while True:
        yield reader.read()


class MemoryTransport(Transport):
    """测试替身：一端写入，另一端读出。不涉及任何系统调用。"""

    def __init__(self, inbox: bytearray | None = None, outbox: bytearray | None = None) -> None:
        self._inbox = inbox if inbox is not None else bytearray()
        self._outbox = outbox if outbox is not None else bytearray()
        self.closed = False

    def send(self, data: bytes) -> None:
        self._outbox.extend(data)

    def recv(self, size: int) -> bytes:
        if not self._inbox:
            raise ConnectionClosed("没有更多数据")
        take = bytes(self._inbox[:size])
        del self._inbox[:size]
        return take

    def close(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------
# 命名管道
# --------------------------------------------------------------------------


def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.CreateNamedPipeW.restype = wintypes.HANDLE
    lib.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
    ]
    lib.ConnectNamedPipe.restype = wintypes.BOOL
    lib.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    lib.DisconnectNamedPipe.restype = wintypes.BOOL
    lib.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
    lib.CreateFileW.restype = wintypes.HANDLE
    lib.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    lib.ReadFile.restype = wintypes.BOOL
    lib.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    lib.WriteFile.restype = wintypes.BOOL
    lib.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    lib.FlushFileBuffers.restype = wintypes.BOOL
    lib.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    lib.CloseHandle.restype = wintypes.BOOL
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    lib.WaitNamedPipeW.restype = wintypes.BOOL
    lib.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    lib.GetNamedPipeClientProcessId.restype = wintypes.BOOL
    lib.GetNamedPipeClientProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    lib.PeekNamedPipe.restype = wintypes.BOOL
    lib.PeekNamedPipe.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    return lib


_PIPE_PREFIX = r"\\.\pipe\\"


class PipeTransport(Transport):
    def __init__(self, handle: int, *, lib=None) -> None:
        self._handle = handle
        self._lib = lib or _kernel32()
        self._closed = False

    @property
    def handle(self) -> int:
        return self._handle

    def send(self, data: bytes) -> None:
        if self._closed:
            raise ConnectionClosed("管道已关闭")
        view = memoryview(data)
        sent = 0
        while sent < len(data):
            chunk = view[sent:]
            written = wintypes.DWORD(0)
            ok = self._lib.WriteFile(
                wintypes.HANDLE(self._handle),
                bytes(chunk),
                len(chunk),
                ctypes.byref(written),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                raise ConnectionClosed(f"写管道失败（WinError {err}）")
            if written.value == 0:
                raise ConnectionClosed("写管道没有进展")
            sent += written.value

    def recv(self, size: int) -> bytes:
        if self._closed:
            raise ConnectionClosed("管道已关闭")
        buffer = ctypes.create_string_buffer(size)
        read = wintypes.DWORD(0)
        ok = self._lib.ReadFile(
            wintypes.HANDLE(self._handle),
            buffer,
            size,
            ctypes.byref(read),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            if err in (ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED, ERROR_NO_DATA):
                return b""
            raise ConnectionClosed(f"读管道失败（WinError {err}）")
        return buffer.raw[: read.value]

    def flush(self) -> None:
        self._lib.FlushFileBuffers(wintypes.HANDLE(self._handle))

    def client_pid(self) -> int:
        pid = wintypes.ULONG(0)
        ok = self._lib.GetNamedPipeClientProcessId(
            wintypes.HANDLE(self._handle), ctypes.byref(pid)
        )
        return int(pid.value) if ok else 0

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._lib.CloseHandle(wintypes.HANDLE(self._handle))


class PipeServer:
    """单实例服务端：一次服务一个客户端，断开后重新等待。"""

    def __init__(self, name: str, *, lib=None) -> None:
        self.name = name if name.startswith("\\\\") else _PIPE_PREFIX + name
        self._lib = lib or _kernel32()
        self._handle: int | None = None
        self._broken = False

    def listen(self) -> PipeTransport:
        """创建管道并阻塞等待客户端。返回已连接的传输对象。"""
        handle = self._lib.CreateNamedPipeW(
            self.name,
            PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1,
            CHUNK * 4,
            CHUNK * 4,
            0,
            None,
        )
        if handle == INVALID_HANDLE_VALUE or handle is None:
            err = ctypes.get_last_error()
            raise OSError(err, f"创建命名管道失败：{self.name}")
        self._handle = int(handle)
        ok = self._lib.ConnectNamedPipe(wintypes.HANDLE(self._handle), None)
        if not ok:
            err = ctypes.get_last_error()
            if err != ERROR_PIPE_CONNECTED:
                self._lib.CloseHandle(wintypes.HANDLE(self._handle))
                self._handle = None
                raise OSError(err, f"等待客户端连接失败（WinError {err}）")
        return PipeTransport(self._handle, lib=self._lib)

    def recycle(self, transport: PipeTransport) -> None:
        """一次会话结束：断开并让下一次 listen 新建实例。"""
        try:
            transport.flush()
        except ConnectionClosed:
            pass
        try:
            self._lib.DisconnectNamedPipe(wintypes.HANDLE(transport.handle))
        finally:
            transport.close()
            self._handle = None

    def close(self) -> None:
        if self._handle:
            self._lib.CloseHandle(wintypes.HANDLE(self._handle))
            self._handle = None


class PipeClient:
    def __init__(self, name: str, *, lib=None) -> None:
        self.name = name if name.startswith("\\\\") else _PIPE_PREFIX + name
        self._lib = lib or _kernel32()

    def connect(self, timeout_s: float = 60.0) -> PipeTransport:
        """在 ``timeout_s`` 内反复尝试。UAC 弹窗可能停留很久，所以默认 60 秒。

        管道还不存在（helper 正在启动）和管道忙（连接正在建立）是两种不同的
        等待：前者只能短睡，后者可以交给 ``WaitNamedPipeW``。
        """
        step_ms = 150
        waited_ms = 0
        last_error = 2
        while waited_ms <= timeout_s * 1000:
            handle = self._lib.CreateFileW(
                self.name,
                GENERIC_READ | GENERIC_WRITE,
                0,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            if handle != INVALID_HANDLE_VALUE and handle is not None:
                return PipeTransport(int(handle), lib=self._lib)
            last_error = ctypes.get_last_error()
            if last_error == ERROR_PIPE_BUSY:
                self._lib.WaitNamedPipeW(self.name, step_ms)
            elif last_error in (2, 3):
                time.sleep(step_ms / 1000.0)
            else:
                raise OSError(last_error, f"连接执行层管道失败（WinError {last_error}）")
            waited_ms += step_ms
        raise OSError(last_error, f"连不上执行层管道：{self.name}")


def peek_available(transport: PipeTransport) -> int:
    """管道里还有多少字节可读。用于「发完就退出」时判断是否还有残帧。"""
    lib = _kernel32()
    available = wintypes.DWORD(0)
    lib.PeekNamedPipe(
        wintypes.HANDLE(transport.handle), None, 0, None, ctypes.byref(available), None
    )
    return int(available.value)

