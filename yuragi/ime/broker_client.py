"""The management tools' line to the broker for status, restart, keymap reload and data reload.

On Windows the broker listens on \\\\.\\pipe\\yuragi-ime-<user SID>-<session>; on macOS
and Ubuntu the input program does, on a Unix domain socket (socket_path(); docs/MACOS.md,
docs/UBUNTU.md §6). Elsewhere there is no broker. These functions connect and say hello as
a TIP would. A retry restarts the engine; a keymap reload keeps its sessions. Nothing here
starts a broker.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import time

HELLO = {"op": "hello", "proto": 1}


def socket_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "yuragi-ime" / "broker.sock"
    return Path.home() / ".local" / "share" / "yuragi-ime" / "broker.sock"


def pipe_address() -> str:
    import ctypes
    from ctypes import wintypes
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Declared: undeclared, ctypes takes the pseudo handle (HANDLE)-1 as a 32-bit int
    # and passes 0xFFFFFFFF, which OpenProcessToken rejects (ERROR_INVALID_HANDLE).
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(wintypes.LPWSTR)]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken")
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation")
        sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        text = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid_pointer), ctypes.byref(text)):
            raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW")
        sid = text.value
        kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)
    session = wintypes.DWORD()
    kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    return rf"\\.\pipe\yuragi-ime-{sid}-{session.value}"


class _ConnectionBase:
    def __init__(self, timeout: float):
        self.timeout = timeout
        self.buffer = b""

    def read_line(self, seq: int | None = None) -> dict | None:
        """Read one reply within the timeout, skipping events when waiting for a seq."""
        deadline = time.monotonic() + self.timeout
        while True:
            if b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                reply = json.loads(line)
                if isinstance(reply, dict) and (seq is None or reply.get("seq") == seq):
                    return reply
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._receive(remaining):
                return None

    def _receive(self, remaining: float) -> bool:
        """Receive more data within the remaining time; False when none can come."""
        raise NotImplementedError


class _Connection(_ConnectionBase):
    def __init__(self, address: str, timeout: float):
        super().__init__(timeout)
        import _winapi
        self.api = _winapi
        # Overlapped, so that a read can be waited for with a time limit. OSError: no broker.
        self.handle = _winapi.CreateFile(address, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0,
                                         _winapi.NULL, _winapi.OPEN_EXISTING,
                                         _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)

    def send(self, msg: dict) -> None:
        pending, _ = self.api.WriteFile(self.handle, (json.dumps(msg) + "\n").encode("utf-8"),
                                        overlapped=True)
        pending.GetOverlappedResult(True)

    def _receive(self, remaining: float) -> bool:
        pending, _ = self.api.ReadFile(self.handle, 4096, overlapped=True)
        if self.api.WaitForSingleObject(pending.event, int(remaining * 1000)) != self.api.WAIT_OBJECT_0:
            pending.cancel()
        try:
            pending.GetOverlappedResult(True)
        except OSError:  # cancelled at the time limit, or the broker went away
            return False
        self.buffer += pending.getbuffer() or b""
        return True

    def close(self) -> None:
        self.api.CloseHandle(self.handle)


class _SocketConnection(_ConnectionBase):
    def __init__(self, address: str, timeout: float):
        super().__init__(timeout)
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.socket.settimeout(timeout)
            self.socket.connect(address)  # OSError: no input program
        except OSError:
            self.socket.close()
            raise

    def send(self, msg: dict) -> None:
        self.socket.sendall((json.dumps(msg) + "\n").encode("utf-8"))

    def _receive(self, remaining: float) -> bool:
        self.socket.settimeout(remaining)
        try:
            chunk = self.socket.recv(4096)
        except TimeoutError:
            return False
        if not chunk:
            return False
        self.buffer += chunk
        return True

    def close(self) -> None:
        self.socket.close()


def _connect(address: str | None, timeout: float) -> _Connection | _SocketConnection | None:
    try:
        if sys.platform == "darwin" or sys.platform.startswith("linux"):
            return _SocketConnection(address or str(socket_path()), timeout)
        if os.name != "nt":
            return None  # no broker
        return _Connection(address or pipe_address(), timeout)
    except OSError:
        return None  # no broker: not running for this user


def _exchange(address: str | None, timeout: float, request: dict | None = None):
    """Connect and say hello; send request, waiting for a reply when it has a seq.
    Returns (hello reply, request reply), or None when no broker answers."""
    connection = _connect(address, timeout)
    if connection is None:
        return None
    try:
        connection.send(HELLO)
        hello = connection.read_line()
        if hello is None:
            return None
        if request is None:
            return hello, None
        connection.send(request)
        if "seq" not in request:
            return hello, None
        return hello, connection.read_line(seq=request["seq"])
    except (OSError, ValueError):
        return None
    finally:
        connection.close()


def status(address: str | None = None, timeout: float = 1.0) -> dict | None:
    """{"state": ready|starting|down|..., "warnings": [...]}; None when no broker answers."""
    hello = _exchange(address, timeout)
    if hello is None:
        return None
    reply = hello[0]
    return {"state": reply.get("state"), "warnings": reply.get("warnings", [])}


def retry(address: str | None = None, timeout: float = 1.0) -> bool:
    """Ask the broker to start the engine again; False when no broker answers."""
    return _exchange(address, timeout, {"op": "retry"}) is not None


def reload_keymap(address: str | None = None, timeout: float = 1.0) -> dict | None:
    reply = _exchange(address, timeout, {"op": "reload_keymap", "seq": 1})
    return reply[1] if reply is not None else None


def reload_data(address: str | None = None, timeout: float = 1.0) -> None:
    """Tell the engine that the learning history or the word list was written."""
    _exchange(address, timeout, {"op": "reload_data", "seq": 1})


def last_stop(logs: Path) -> dict | None:
    """The last stop the broker told the user about (logs/notices.log), with its time."""
    path = Path(logs) / "notices.log"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        try:
            notice = json.loads(line)
        except ValueError:
            continue
        if "stopped" in notice:
            return notice
    return None
