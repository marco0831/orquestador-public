"""Detección de consola interactiva real.

En Windows `sys.stdin.isatty()` devuelve True para el dispositivo NUL (`< NUL`), por lo que no basta
para distinguir a un humano de un agente. Además se exige que el handle de stdin sea una consola
(`GetConsoleMode` falla para NUL y para tuberías).
"""
from __future__ import annotations

import sys


def stdin_is_real_console() -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetStdHandle.restype = wintypes.HANDLE
    handle = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    mode = wintypes.DWORD()
    return bool(handle) and bool(k32.GetConsoleMode(handle, ctypes.byref(mode)))
