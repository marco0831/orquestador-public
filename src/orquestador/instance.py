"""Instancia única del orquestador.

La recuperación tras una caída (matar al `claude` huérfano, marcar `interrupted`) solo es correcta si NO hay otra
instancia viva ejecutando runs: un run `running` sin proceso orquestador significaría otra cosa. El candado es un
bloqueo del sistema operativo sobre un archivo: lo libera el propio SO si el proceso muere (no queda archivo
huérfano que haya que adivinar si está vivo).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .errors import OrchestratorError


class InstanceBusy(OrchestratorError):
    pass


class InstanceLock:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> "InstanceLock":
        if self._fd is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)           # byte 0; el PID se escribe a partir del 1
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            raise InstanceBusy(f"ya hay otra instancia del orquestador en ejecución ({self.path})") from e
        os.lseek(fd, 1, os.SEEK_SET)
        os.ftruncate(fd, 1) if sys.platform != "win32" else None
        os.write(fd, f"\n{os.getpid()}\n".encode())
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> "InstanceLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()
