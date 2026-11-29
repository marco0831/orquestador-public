"""Gestión de procesos en Windows."""
from __future__ import annotations

import asyncio
import subprocess
import sys

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


async def kill_tree(pid: int) -> None:
    """Mata el proceso y sus descendientes con `taskkill /T /F`.

    Limitación conocida: no alcanza hijos huérfanos si el padre ya murió
    (alternativa futura: Job Objects).
    """
    proc = await asyncio.create_subprocess_exec(
        "taskkill", "/PID", str(pid), "/T", "/F",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()


def _query(pid: int) -> tuple[int, bool] | None:
    """(hora de creación FILETIME, sigue vivo) de un PID, o None si no existe / no se puede consultar."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return None
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return None
        return (c.dwHighDateTime << 32) | c.dwLowDateTime, code.value == STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def start_time(pid: int) -> int | None:
    """Hora de creación del proceso (FILETIME). Junto con el PID identifica al proceso sin ambigüedad."""
    q = _query(pid)
    return q[0] if q else None


def is_same_process_alive(pid: int, started: int | None) -> bool | None:
    """True si el PID sigue vivo Y es el mismo proceso (misma hora de creación).
    False si ya no existe o es otro proceso (PID reutilizado). None si no se puede verificar la identidad
    (no se registró la hora de creación): en ese caso NO se debe matar."""
    if started is None:
        return None
    q = _query(pid)
    return bool(q and q[1] and q[0] == started)


def kill_tree_sync(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=False)
