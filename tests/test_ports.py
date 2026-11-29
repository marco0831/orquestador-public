"""Etapa 8: asignación de puertos por tarea, en memoria (base 4400, 100 puertos, verificación real de puerto libre)."""
import socket
import threading
import unittest

from orquestador.config.scheduler import PortsSection, load_scheduler
from orquestador.ports import NoFreePort, PortAllocator, port_is_free
from tests.graphkit import CONFIG


def collide(alloc: PortAllocator, n: int = 3) -> list[str]:
    """Ids que arrancan en el MISMO índice (para forzar colisiones sin depender de la suerte)."""
    target = alloc.start_index("T-0")
    found, i = [], 0
    while len(found) < n:
        tid = f"X-{i}"
        if alloc.start_index(tid) == target:
            found.append(tid)
        i += 1
    return found


class AllocatorTests(unittest.TestCase):
    def test_the_start_index_is_stable_and_inside_the_range(self):
        a = PortAllocator(4400, 100, is_free=lambda p: True)
        b = PortAllocator(4400, 100, is_free=lambda p: True)
        for tid in ("C1", "C2", "T-1", "tarea larga con ñ"):
            self.assertEqual(a.start_index(tid), b.start_index(tid))
            self.assertIn(a.acquire(tid), range(4400, 4500))
            self.assertEqual(a.acquire(tid), 4400 + a.start_index(tid))      # sin colisión, el puerto de partida

    def test_acquire_is_idempotent_for_the_same_task(self):
        a = PortAllocator(is_free=lambda p: True)
        self.assertEqual(a.acquire("T-1"), a.acquire("T-1"))
        self.assertEqual(len(a.held()), 1)

    def test_two_tasks_with_the_same_start_index_get_different_ports(self):
        a = PortAllocator(is_free=lambda p: True)
        ids = collide(a, 3)
        ports = [a.acquire(t) for t in ids]
        self.assertEqual(len(set(ports)), 3)
        self.assertEqual(ports[1], ports[0] + 1 if ports[0] < 4499 else 4400)   # sondeo lineal con vuelta al inicio

    def test_wraps_around_the_end_of_the_range(self):
        a = PortAllocator(4400, 4, is_free=lambda p: True)
        ids = collide(a, 4) if a.start_index("T-0") == 3 else [t for t in (f"w{i}" for i in range(500)) if a.start_index(t) == 3][:2]
        first, second = a.acquire(ids[0]), a.acquire(ids[1])
        self.assertEqual((first, second), (4403, 4400))

    def test_release_is_idempotent_and_the_port_can_be_reused(self):
        a = PortAllocator(is_free=lambda p: True)
        ids = collide(a, 2)
        p0 = a.acquire(ids[0])
        a.release(ids[0])
        a.release(ids[0])
        a.release("nunca-reservada")
        self.assertEqual(a.held(), {})
        self.assertEqual(a.acquire(ids[1]), p0)                  # liberado: otra tarea con el mismo punto de partida lo recibe

    def test_exhausting_the_range_fails_loudly_and_never_hands_out_a_held_port(self):
        a = PortAllocator(4400, 3, is_free=lambda p: True)
        got = {a.acquire(f"t{i}") for i in range(3)}
        self.assertEqual(got, {4400, 4401, 4402})
        with self.assertRaises(NoFreePort):
            a.acquire("t3")
        self.assertEqual(len(a.held()), 3)

    def test_a_port_busy_for_real_is_skipped(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:      # ocupa un puerto de VERDAD
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            busy = s.getsockname()[1]
            self.assertFalse(port_is_free(busy))
            a = PortAllocator(busy, 10)                               # rango que EMPIEZA en el ocupado
            ids = [t for t in (f"b{i}" for i in range(2000)) if a.start_index(t) == 0][:1]
            self.assertNotEqual(a.acquire(ids[0]), busy)
        self.assertTrue(port_is_free(busy))

    def test_concurrent_acquires_never_share_a_port(self):
        a = PortAllocator(is_free=lambda p: True)
        out: dict[str, int] = {}
        ids = collide(a, 8)
        ts = [threading.Thread(target=lambda t=t: out.__setitem__(t, a.acquire(t))) for t in ids]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(set(out.values())), 8)

    def test_release_all_and_invalid_ranges(self):
        a = PortAllocator(is_free=lambda p: True)
        a.acquire("a")
        a.acquire("b")
        a.release_all()
        self.assertEqual(a.held(), {})
        for base, count in ((80, 10), (4400, 0), (65000, 1000)):
            with self.assertRaises(ValueError):
                PortAllocator(base, count)


class PortsConfigTests(unittest.TestCase):
    def test_the_real_config_is_4400_to_4499(self):
        cfg = load_scheduler(CONFIG / "scheduler.toml")
        self.assertEqual((cfg.ports.base, cfg.ports.count), (4400, 100))

    def test_config_validation(self):
        with self.assertRaises(ValueError):
            PortsSection(base=80)
        with self.assertRaises(ValueError):
            PortsSection(count=1)


if __name__ == "__main__":
    unittest.main()
