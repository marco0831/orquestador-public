"""Gestión de procesos: Windows (taskkill, kernel32) y POSIX (grupo de procesos, `ps`)."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import zlib

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


async def kill_tree(pid: int) -> None:
    """Mata el proceso y sus descendientes con `taskkill /T /F`.

    Limitación conocida: no alcanza hijos huérfanos si el padre ya murió
    (alternativa futura: Job Objects).
    """
    if sys.platform != "win32":
        _posix_kill(pid)
        return
    proc = await asyncio.create_subprocess_exec(
        "taskkill", "/PID", str(pid), "/T", "/F",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()


SPAWN_KW: dict = {} if sys.platform == "win32" else {"start_new_session": True}   # POSIX: el hijo encabeza su grupo → killpg alcanza a sus descendientes


def _posix_kill(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)          # el proceso lanzado con SPAWN_KW es líder de su grupo
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _posix_query(pid: int) -> tuple[int, bool] | None:
    """(huella de la hora de inicio según `ps`, vivo). Un zombi cuenta como muerto."""
    try:
        r = subprocess.run(["ps", "-o", "lstart=,stat=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                           env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    line = r.stdout.strip()
    if r.returncode != 0 or not line:
        return None
    started, _, stat = line.rpartition(" ")
    return zlib.crc32(" ".join(started.split()).encode()), not stat.startswith("Z")


def _query(pid: int) -> tuple[int, bool] | None:
    """(hora de creación FILETIME, sigue vivo) de un PID, o None si no existe / no se puede consultar."""
    if sys.platform != "win32":
        return _posix_query(pid)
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
    if sys.platform != "win32":
        _posix_kill(pid)
        return
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=False)
