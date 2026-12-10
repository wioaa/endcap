# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""进程间传输：命名管道 + 帧收发。

为什么用命名管道而不是 socket / 文件：

* socket 要选端口，还要处理防火墙提示；
* 临时文件当信箱能做，但清理、并发、权限都是额外风险；
* 命名管道是 Windows 上现成的、有 ACL 的单机 IPC。

**DACL 必须自己写**（踩过的坑之一）：提权进程用默认 DACL 建出来的管道，ACL
里只有 ``SYSTEM`` 和 ``Built-in Administrators`` —— 提权令牌的 owner 是
Administrators 组，当前用户自己的 SID 根本不在里面。结果就是界面（标准
令牌）``CreateFileW`` 直接失败，报 ``WinError 5``，而管道明明存在、
``GetLastError`` 也不是「找不到」。所以这里显式把用户 SID 加进 DACL。

**光有 DACL 还不够，必须写强制完整性标签**（踩过的坑之二，也是更隐蔽的那个）：
管道对象同样受 MIC（Mandatory Integrity Control）管辖，对象标签在创建时从
创建者令牌继承。提权进程的标签是 High，界面通常 Medium、偶尔 **Low** ——
低等级对高等级的对象**写**属于 write-up，内核在 DACL 之前就按标签拒了，
**即使 DACL 把完整读写明确给了这个用户**，返回的仍然是 ``WinError 5``。
症状和上一条一模一样，所以只改 DACL 会得到"我明明授权了它还是拒绝"的假象。

实测对照（同一台机器、同一个 SID、同一个 DACL，只差标签）：

====================================  ======================  ==================
对象标签                                Medium 客户端           Low 客户端
====================================  ======================  ==================
（未指定，随创建者）                    看创建者                ``WinError 5``
``S:(ML;;NW;;;ME)``                    成功                    ``WinError 5``
``S:(ML;;NW;;;LW)``                    成功                    成功
====================================  ======================  ==================

所以标签固定降到 **Low**（``LW``）而不是 Medium：界面被低完整性启动器拉起时
也是 Low，标到 Medium 仍然连不上（实测踩过 —— 用户那次就是从低完整性启动器
开的界面）。降到 Low 只影响"同一用户内哪些完整性等级能连"，而这个工具的准入
边界本来就不是完整性等级，而是 DACL（同一用户）+ 父进程 PID + 一次性 token，
这三道门一条都没放宽。

安全模型（写清楚，因为它决定了这个工具的边界）：

1. 管道名由界面层生成，带 128 位随机串，只通过命令行交给 helper。**管道名
   本身就是凭据**：猜不到就连接不上。
2. helper 只接受**父进程 PID** 的连接（``--parent`` 显式传入，因为提权后
   父子关系会被 UAC 打断）。同机其它进程即使知道名字也会被拒。
3. 握手帧必须带一次性 token；握手成功后 token 立即作废。
4. 协议只允许执行层自己算出来的计划，客户端不能提交 ops（见 session 注释）。

第 1 条单独用不够（同用户进程可以读别人的命令行），所以 2、3 必须一起用。
DACL 放宽到「当前用户」不等于放行陌生人：同一个用户的其他进程仍然过不了
PID 和 token 两道门，而这两道门才是真正拦人的地方。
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
    "current_user_sid",
    "iter_messages",
    "security_attributes",
    "security_sddl",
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
ERROR_ACCESS_DENIED = 5

#: 单次读的缓冲。帧可能比它大，解码器会自己拼。
CHUNK = 64 * 1024

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1

#: 管道对象上的「读 + 写」：``FILE_GENERIC_READ | FILE_GENERIC_WRITE``。
#: 不写成 SDDL 的 ``GRGW``，是因为那两个是 generic 位，要等内核做一次
#: generic mapping 才落到具体权限上；写具体值最不容易出意外。
_PIPE_RW = 0x12019F

#: 强制完整性标签：``ML`` = 对象标签，``NW`` = no-write-up，``LW`` = Low。
#:
#: 少了它，提权进程建出的管道是 High 标签，低/中等完整性的界面连过去会在**检查
#: DACL 之前**就被 MIC 拒掉（也是 ``WinError 5``）—— 只看 DACL 永远查不出来。
#:
#: 标到 **Low** 而不是 Medium：界面正常是 Medium，但被低完整性启动器（沙箱、
#: 某些包管理器的子进程）拉起时就是 Low，Medium 标签对它是 write-up，实测连不上。
#: 降到 Low 之后 Low/Medium/High 三种调用方都能写；准入边界仍在 DACL + PID +
#: token 上，没有放宽。
_LABEL_SDDL = "S:(ML;;NW;;;LW)"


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


_KERNEL32: Any = None
_ADVAPI32: Any = None


def _kernel32():
    # 单例：每次调用都 WinDLL 会反复 LoadLibrary/FreeLibrary，而别的线程可能
    # 正阻塞在这个库的代码里（ConnectNamedPipe），库被卸载就是访问违例。
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    # GetCurrentProcess 返回的是伪句柄，不声明 restype 会被当成 c_int 截断成
    # 32 位，64 位下再传回去就是另一个值了。
    lib.GetCurrentProcess.restype = wintypes.HANDLE
    lib.GetCurrentProcess.argtypes = []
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
    # LocalFree 在 kernel32 上（advapi32 只有个别系统还转发）。
    lib.LocalFree.restype = wintypes.HLOCAL
    lib.LocalFree.argtypes = [wintypes.HLOCAL]
    _KERNEL32 = lib
    return lib


_PIPE_PREFIX = r"\\.\pipe\\"


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]


class _TokenUser(ctypes.Structure):
    _fields_ = [("User", _SidAndAttributes)]


def _advapi32():
    global _ADVAPI32
    if _ADVAPI32 is not None:
        return _ADVAPI32
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.OpenProcessToken.restype = wintypes.BOOL
    lib.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    lib.GetTokenInformation.restype = wintypes.BOOL
    lib.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    lib.ConvertSidToStringSidW.restype = wintypes.BOOL
    # 用 c_void_p 收指针，不用 LPWSTR：LPWSTR 是 c_wchar_p，ctypes 会在取值时
    # 转换成 Python str，之后拿去做 cast + LocalFree 未必是 API 给的那个地址。
    # 释放到错误地址 = 堆损坏，且往往到进程退出才炸。
    lib.ConvertSidToStringSidW.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    lib.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.ULONG),
    ]
    _ADVAPI32 = lib
    return lib


def current_user_sid() -> str:
    """当前进程所属用户的 SID 字符串（``S-1-5-21-...``）。取不到返回空串。

    提权不会换用户 SID，只换令牌里的组和完整性级别，所以 helper（管理员）
    和界面（标准用户）取到的是同一个值 —— 除非用户走的是"输入另一个管理员
    账号"的 UAC，那种情况下界面得把自己的 SID 通过命令行带过去。
    """
    if not hasattr(ctypes, "WinDLL"):  # pragma: no cover - 非 Windows
        return ""
    kernel32 = _kernel32()
    advapi = _advapi32()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
    ):
        return ""
    try:
        size = wintypes.DWORD(0)
        advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        if size.value <= 0:
            return ""
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(
            token, _TOKEN_USER, buffer, size.value, ctypes.byref(size)
        ):
            return ""
        info = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        raw = ctypes.c_void_p()
        if not advapi.ConvertSidToStringSidW(info.User.Sid, ctypes.byref(raw)):
            return ""
        try:
            return ctypes.wstring_at(raw.value) if raw.value else ""
        finally:
            if raw.value:
                kernel32.LocalFree(raw)
    finally:
        kernel32.CloseHandle(token)


#: DACL 缓存。一个进程只属于一个用户，``(sids, 要不要标签)`` 也就那么两三种组合；
#: 缓存住 SECURITY_ATTRIBUTES 和它的描述符，避免每次建管道都解析一遍 SDDL，
#: 也避免描述符被提前释放（内核只在使用它的那一刻读）。
_SA_CACHE: dict[tuple[tuple[str, ...], bool], _SecurityAttributes | None] = {}


def security_sddl(sids: tuple[str, ...] = (), *, label: bool = True) -> str:
    """管道用的 SDDL 字符串。``sids`` 为空时返回空串（调用方退回默认 DACL）。

    拆成纯函数是为了能直接断言 —— 这个字符串里的两段（用户 ACE、完整性
    标签）各自对应一次线上事故，都得能被测试盯住，而不是"建管道没报错"。

    ``label=False`` 时只给 DACL。唯一需要它的场合是进程完整性等级低于 Medium
    （见 :meth:`PipeServer.listen`）：那时设标签等于抬高，内核不让。
    """
    key = tuple(dict.fromkeys(s for s in sids if s))
    if not key:
        return ""
    entries = "".join(f"(A;;0x{_PIPE_RW:X};;;{sid})" for sid in key)
    # 系统和管理员保留原有权限：万一有服务或工具需要查看管道，不至于被卡住。
    acl = f"D:(A;;GA;;;SY)(A;;GA;;;BA){entries}"
    return (acl + _LABEL_SDDL) if label else acl


def security_attributes(
    sids: tuple[str, ...] = (), *, label: bool = True
) -> _SecurityAttributes | None:
    """构造允许 ``sids`` 读写的管道安全属性。失败返回 ``None``（退回默认 DACL）。

    两段缺一不可：

    * **DACL 里要有调用方的用户 SID** —— 提权进程用默认 DACL 建出的管道只含
      SYSTEM 和 Built-in Administrators，界面（标准令牌）连过去就是
      ``WinError 5``。这不是配置问题，是 UAC 的必然结果。
    * **完整性标签要降到 Medium** —— 否则 High 对象拒绝 Medium 的 write-up，
      同样是 ``WinError 5``，而且 DACL 写得再对也没用（见模块注释的实测对照）。
    """
    key = (tuple(dict.fromkeys(s for s in sids if s)), label)
    if key in _SA_CACHE:
        return _SA_CACHE[key]
    sddl = security_sddl(key[0], label=label)
    if not sddl or not hasattr(ctypes, "WinDLL"):  # pragma: no cover - 非 Windows
        _SA_CACHE[key] = None
        return None

    advapi = _advapi32()
    descriptor = wintypes.LPVOID()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        _SA_CACHE[key] = None
        return None
    attributes = _SecurityAttributes()
    attributes.nLength = ctypes.sizeof(_SecurityAttributes)
    attributes.lpSecurityDescriptor = descriptor
    attributes.bInheritHandle = False
    _SA_CACHE[key] = attributes
    return attributes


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

    def __init__(self, name: str, *, lib=None, allow_sids: tuple[str, ...] = ()) -> None:
        self.name = name if name.startswith("\\\\") else _PIPE_PREFIX + name
        self._lib = lib or _kernel32()
        self._handle: int | None = None
        self._broken = False
        self._allow_sids = allow_sids
        # 显式 DACL + 完整性标签：少了任何一个，提权进程建出的管道标准用户都连不
        # 上（WinError 5），见模块注释里的两个坑。
        self._sa = security_attributes(allow_sids)
        #: 设标签失败时的错误码（0 = 成功或本来就没设）。调用方可以据此记日志。
        self.label_error = 0
        #: 管道对象上最终有没有贴标签。没有也能工作，只是要求创建者本身不比调用方高。
        self.labelled = self._sa is not None

    def _create(self, attributes: _SecurityAttributes | None) -> int | None:
        sa = ctypes.cast(ctypes.pointer(attributes), wintypes.LPVOID) if attributes else None
        handle = self._lib.CreateNamedPipeW(
            self.name,
            PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1,
            CHUNK * 4,
            CHUNK * 4,
            0,
            sa,
        )
        if handle is None or handle == INVALID_HANDLE_VALUE:
            return None
        return int(handle)

    def _open(self) -> int:
        """建出管道句柄（不连接）。带标签失败时退回只带 DACL 的那份。

        退回的保底理由：**标签只能降、不能升**。Low 已经是最低一档，所以正常情况下
        谁都能把标签设成 Low；真遇上策略不让设（或将来标签再调整），退回到只带
        DACL 也不能把执行层打死 —— 那种情况下对象标签随创建者，不会高于调用方。
        """
        handle = self._create(self._sa)
        if handle is not None:
            return handle
        err = ctypes.get_last_error()
        if self._sa is None:
            raise OSError(err, f"创建命名管道失败：{self.name}")
        fallback = security_attributes(self._allow_sids, label=False)
        handle = self._create(fallback)
        if handle is None:
            raise OSError(
                ctypes.get_last_error(),
                f"创建命名管道失败：{self.name}（带标签那次是 WinError {err}）",
            )
        # 退回成功：记下原因，但没有标签也够用（对象标签随创建者）。
        self.label_error = err
        self.labelled = False
        return handle

    def listen(self) -> PipeTransport:
        """创建管道并阻塞等待客户端。返回已连接的传输对象。"""
        handle = self._open()
        self._handle = handle
        ok = self._lib.ConnectNamedPipe(wintypes.HANDLE(handle), None)
        if not ok:
            err = ctypes.get_last_error()
            if err != ERROR_PIPE_CONNECTED:
                self._lib.CloseHandle(wintypes.HANDLE(handle))
                self._handle = None
                raise OSError(err, f"等待客户端连接失败（WinError {err}）")
        return PipeTransport(handle, lib=self._lib)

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
        handle = self._handle
        self._handle = None
        if handle:
            self._lib.CloseHandle(wintypes.HANDLE(handle))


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
            elif last_error == ERROR_ACCESS_DENIED:
                # 管道在，但访问被拒。两个成因都会报 5：ACL 里没有这个账户，
                # 或者对象完整性标签高于本进程（提权进程建管道时的老毛病）。
                # 两者都无法在这里补救，说清楚比抛 errno 有用。
                raise OSError(
                    last_error,
                    "执行层拒绝了这次连接（管道的账户权限或完整性等级不允许）",
                )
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

