"""Waiting for the end of stdin: the server holds a worker's stdin open, and its end means "stop" (also when the server died)."""

from __future__ import annotations

import os
import sys
import time


def wait_for_end_of_stdin() -> None:
    """Returns when stdin is closed.

    On Windows a read is never left waiting: a synchronous read on a pipe blocks every other call on that handle, and a DLL whose C runtime
    starts up asks for the type of the standard handles, so ``import numpy`` (or any extension module) in another thread hung behind it.
    There the pipe is asked with ``PeekNamedPipe``, which never waits, until it reports that the other end was closed."""
    if sys.platform == "win32" and _poll_windows_pipe():
        return
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass


ERROR_BROKEN_PIPE = 109


def _poll_windows_pipe() -> bool:
    """True when the pipe was closed; False when stdin is not something to ask this way (then the caller reads, as elsewhere)."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = msvcrt.get_osfhandle(0)
    except OSError:
        return True  # no stdin at all
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    peek = kernel32.PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    peek.restype = wintypes.BOOL
    read_file = kernel32.ReadFile
    read_file.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    read_file.restype = wintypes.BOOL
    available = wintypes.DWORD()
    buffer = ctypes.create_string_buffer(4096)
    read = wintypes.DWORD()
    while True:
        if not peek(handle, None, 0, None, ctypes.byref(available), None):
            return ctypes.get_last_error() == ERROR_BROKEN_PIPE  # closed by the server (or it ended); anything else: not a pipe
        if available.value:
            # something was written: take it away (it means nothing) without waiting, since we know it is there
            if not read_file(handle, buffer, min(available.value, len(buffer)), ctypes.byref(read), None):
                return True
            continue
        time.sleep(0.25)
