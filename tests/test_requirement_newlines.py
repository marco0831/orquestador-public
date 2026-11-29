"""Saltos de línea del requerimiento: un archivo con CRLF, `\r\r\n` (doble conversión de PowerShell) o `\r` suelto no debe duplicar
saltos al guardarse, y la vista previa de `gate show` no intercala líneas vacías (defecto visto en A1)."""
import unittest

from orquestador import evidence
from orquestador.db import tasks as T
from orquestador.requirements import load_requirement, normalize_newlines, sha256_text
from tests.test_cli_tasks import CliTasksBase

LINEAS = ["Título del requerimiento", "", "Primer párrafo con acentos: él, ñandú.", "", "1. Uno", "2. Dos"]
ESPERADO = "\n".join(LINEAS)


class NormalizeTests(unittest.TestCase):
    def test_every_line_ending_becomes_a_single_newline(self):
        for nombre, sep in (("LF", "\n"), ("CRLF", "\r\n"), ("CRCRLF", "\r\r\n"), ("CR", "\r"), ("mezcla", None)):
            with self.subTest(nombre):
                texto = (sep or "\n").join(LINEAS) if sep else "\r\n".join(LINEAS[:3]) + "\r\r\n" + "\r".join(LINEAS[3:])
                self.assertEqual(normalize_newlines(texto), ESPERADO)


class CliStoresNormalizedRequirementTests(CliTasksBase):
    def test_a_file_with_double_converted_newlines_is_stored_without_doubling(self):
        self.req.write_bytes(("\r\r\n".join(LINEAS) + "\r\r\n").encode("utf-8"))
        code, out = self.create(tid="T-NL", cap=None)
        self.assertEqual(code, 0, out)
        raw = self.requirement_file("T-NL").read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertNotIn(b"\n\n\n", raw)                                     # solo el salto en blanco que escribió la persona
        conn = self.db()
        try:
            m = T.get_meta(conn, "T-NL")
        finally:
            conn.close()
        self.assertEqual(load_requirement("T-NL", m.requirement_sha256, self.home).rstrip("\n"), ESPERADO)
        self.assertEqual(m.requirement_sha256, sha256_text(raw.decode("utf-8")))


class PreviewTests(unittest.TestCase):
    def test_preview_has_no_blank_lines_even_if_the_stored_text_does(self):
        meta = T.TaskMeta("A", "metria", "t", "analysis", None, "a" * 64, None, None, "waiting_gate")
        con_texto = [ln for ln in LINEAS if ln]
        doblado = "\n\n\n".join(con_texto)                    # como el A1 ya guardado
        L = evidence.header(meta, "GATE-PLAN", {"requirement": doblado})
        vista = L[L.index("  requerimiento (primeras líneas):") + 1:]
        self.assertEqual(vista, [f"    | {ln}" for ln in con_texto])
        self.assertFalse(any(ln.strip() == "|" for ln in vista))


if __name__ == "__main__":
    unittest.main()
