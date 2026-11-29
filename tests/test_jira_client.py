"""9b: cliente HTTP, configuración e inbox contra el Jira FALSO (loopback). Ninguna prueba sale a la red."""
import json
import tempfile
import unittest
from pathlib import Path

from orquestador.errors import ConfigError
from orquestador.jira.client import JiraClient
from orquestador.jira.config import api_root, load_jira
from orquestador.jira.errors import AUTH_MSG, JiraAuthError, JiraBlocked, JiraError, JiraIdentityError
from orquestador.jira.inbox import load_seen, run_inbox
from tests.fakejira import FakeJira

EMAIL = "cuenta@ejemplo.test"
TOKEN = "tok-fake-PRUEBA-0001"
ROOT = Path(__file__).resolve().parents[1]
CFG_TEXT = (ROOT / "config" / "jira.toml").read_text(encoding="utf-8")


class FakeNotifier:
    def __init__(self):
        self.sent: list[str] = []

    def send_text(self, text):
        self.sent.append(text)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "jira.toml"
        self.cfg_path.write_text(CFG_TEXT.replace('email = "you@example.com"', f'email = "{EMAIL}"'), encoding="utf-8")
        self.cfg = load_jira(self.cfg_path)
        self.fake = FakeJira(EMAIL, TOKEN, page_size=1)
        self.base = self.fake.start()
        self.env = {"JIRA_API_TOKEN": TOKEN}
        self.client = JiraClient(self.cfg, self.env, base_url=self.base)

    def tearDown(self):
        self.fake.stop()
        self.tmp.cleanup()

    def test_lectura_basica(self):
        self.assertEqual(self.client.myself()["accountId"], "fake-account-id-0001")
        self.assertEqual(self.client.issue("SCRUM-4612")["key"], "SCRUM-4612")
        self.assertEqual(len(self.client.comments("SCRUM-4612")), 3)

    def test_busqueda_pagina_con_nextpagetoken(self):
        keys = []
        token = None
        for _ in range(5):
            page = self.client.search("project = SCRUM AND assignee = currentUser()", ["summary"], 50, token)
            keys += [i["key"] for i in page["issues"]]
            token = page.get("nextPageToken")
            if not token or page.get("isLast"):
                break
        self.assertEqual(keys, ["SCRUM-4612", "SCRUM-4613"])

    def test_solo_salen_peticiones_de_lectura(self):
        self.client.myself()
        self.client.search("project = SCRUM AND assignee = currentUser()", ["summary"], 10)
        self.client.issue("SCRUM-4612")
        self.client.comments("SCRUM-4612")
        self.assertTrue(self.fake.requests)
        for method, path, body in self.fake.requests:
            self.assertIn((method, path.split("/rest/api/3")[-1]),
                          {("GET", "/myself"), ("POST", "/search/jql"), ("GET", "/issue/SCRUM-4612"), ("GET", "/issue/SCRUM-4612/comment")})

    def test_el_cliente_no_envia_nada_que_el_guard_rechace(self):
        with self.assertRaises(JiraBlocked):
            self.client._call("DELETE", "/issue/SCRUM-4612")
        with self.assertRaises(JiraBlocked):
            self.client._call("POST", "/issue/SCRUM-4612/comment", {"body": "x"})
        self.assertEqual(self.fake.requests, [])                           # ni una petición llegó al falso

    def test_401_403_son_token_invalido(self):
        for code in ("401", "403"):
            self.fake.mode = code
            with self.assertRaises(JiraAuthError) as cm:
                self.client.myself()
            self.assertIn(AUTH_MSG, str(cm.exception))
            self.assertNotIn(TOKEN, str(cm.exception))
        self.fake.mode = "ok"

    def test_token_incorrecto_da_401_del_servidor(self):
        bad = JiraClient(self.cfg, {"JIRA_API_TOKEN": "otro-token"}, base_url=self.base)
        with self.assertRaises(JiraAuthError):
            bad.myself()

    def test_falta_el_token(self):
        with self.assertRaises(JiraAuthError) as cm:
            JiraClient(self.cfg, {}, base_url=self.base)
        self.assertIn("JIRA_API_TOKEN", str(cm.exception))

    def test_otros_errores_se_informan_sin_reintento(self):
        for code, text in (("404", "404"), ("429", "429"), ("500", "HTTP 500")):
            self.fake.mode = code
            n = len(self.fake.requests)
            with self.assertRaises(JiraError) as cm:
                self.client.issue("SCRUM-4612")
            self.assertIn(text, str(cm.exception))
            self.assertEqual(len(self.fake.requests) - n, 1)               # un solo intento
        self.fake.mode = "ok"

    def test_respuesta_no_json(self):
        self.fake.mode = "badjson"
        with self.assertRaises(JiraError) as cm:
            self.client.myself()
        self.assertIn("no es JSON", str(cm.exception))
        self.fake.mode = "ok"

    def test_sin_conexion(self):
        dead = JiraClient(self.cfg, self.env, base_url="http://127.0.0.1:9/rest/api/3")   # puerto cerrado en loopback
        with self.assertRaises(JiraError) as cm:
            dead.myself()
        self.assertIn("sin conexión", str(cm.exception))


class ConfigTests(unittest.TestCase):
    def write(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "jira.toml"
        p.write_text(text, encoding="utf-8")
        return p

    def test_config_del_repo_es_valida(self):
        cfg = load_jira(ROOT / "config" / "jira.toml", env={}, local_file=ROOT / "no-existe.toml")
        self.assertEqual(cfg.site.host, "example.atlassian.net")
        self.assertEqual(api_root(cfg.site), "https://example.atlassian.net/rest/api/3")

    def test_forma_gateway(self):
        cfg = load_jira(ROOT / "config" / "jira.toml", env={}, local_file=ROOT / "no-existe.toml")
        gw = cfg.site.model_copy(update={"api_base": "gateway"})
        self.assertEqual(api_root(gw), f"https://api.atlassian.com/ex/jira/{cfg.site.cloud_id}/rest/api/3")

    def test_host_que_no_es_atlassian_se_rechaza(self):
        for host in ("evil.example.com", "example.atlassian.net.evil.com", "https://example.atlassian.net", "x.atlassian.net/ruta"):
            text = CFG_TEXT.replace('host = "example.atlassian.net"', f'host = "{host}"')
            with self.assertRaises(ConfigError, msg=host):
                load_jira(self.write(text))

    def test_campos_desconocidos_y_token_en_config_se_rechazan(self):
        with self.assertRaises(ConfigError):
            load_jira(self.write(CFG_TEXT + "\n[extra]\nx = 1\n"))
        with self.assertRaises(ConfigError):
            load_jira(self.write(CFG_TEXT.replace('timeout_s = 20', 'timeout_s = 20\ntoken = "x"')))


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = Path(self.tmp.name) / "jira.toml"
        self.cfg_path.write_text(CFG_TEXT.replace('email = "you@example.com"', f'email = "{EMAIL}"'), encoding="utf-8")
        self.cfg = load_jira(self.cfg_path)
        self.fake = FakeJira(EMAIL, TOKEN, page_size=1)
        self.addCleanup(self.fake.stop)
        self.client = JiraClient(self.cfg, {"JIRA_API_TOKEN": TOKEN}, base_url=self.fake.start())
        self.seen = Path(self.tmp.name) / "logs" / "jira" / "seen.json"

    def test_primera_consulta_cuenta_todos_como_nuevos_y_avisa_solo_conteo(self):
        n = FakeNotifier()
        rows, new = run_inbox(self.client, self.cfg, self.seen, (), n)
        self.assertEqual([r.key for r in rows], ["SCRUM-4612", "SCRUM-4613"])
        self.assertEqual(new, 2)
        self.assertEqual(n.sent, ["jira 2 nuevos"])
        self.assertEqual(load_seen(self.seen), {"SCRUM-4612", "SCRUM-4613"})

    def test_segunda_consulta_sin_nuevos_no_avisa(self):
        run_inbox(self.client, self.cfg, self.seen, (), FakeNotifier())
        n = FakeNotifier()
        _, new = run_inbox(self.client, self.cfg, self.seen, (), n)
        self.assertEqual(new, 0)
        self.assertEqual(n.sent, [])

    def test_error_de_token_no_cambia_estado_ni_avisa(self):
        run_inbox(self.client, self.cfg, self.seen, (), FakeNotifier())
        before = self.seen.read_text(encoding="utf-8")
        self.fake.mode = "401"
        n = FakeNotifier()
        with self.assertRaises(JiraIdentityError):
            run_inbox(self.client, self.cfg, self.seen, (), n)
        self.assertEqual(self.seen.read_text(encoding="utf-8"), before)
        self.assertEqual(n.sent, [])

    def test_respuesta_anonima_no_es_cero_tickets(self):
        """El caso real del ensayo: /myself 401 y búsqueda 200 vacía. Antes daba «0 asignados» sin error."""
        self.fake.anonymous = True
        n = FakeNotifier()
        with self.assertRaises(JiraIdentityError) as cm:
            run_inbox(self.client, self.cfg, self.seen, (), n)
        self.assertIn("identidad no verificada", str(cm.exception))
        self.assertFalse(self.seen.exists())                               # no toca seen.json
        self.assertEqual(n.sent, [])                                       # ni avisa
        self.assertFalse(any(m == "POST" and p == "/search/jql" for m, p, _ in self.fake.requests))
        self.fake.anonymous = False

    def test_otra_cuenta_no_verificada(self):
        self.fake.myself_email = "otra.persona@ejemplo.test"
        with self.assertRaises(JiraIdentityError):
            run_inbox(self.client, self.cfg, self.seen, (), FakeNotifier())
        self.assertFalse(self.seen.exists())
        self.assertFalse(any(p == "/search/jql" for _, p, _ in self.fake.requests))

    def test_cero_resultados_con_identidad_verificada_se_guarda(self):
        self.fake.data["search"] = []
        rows, new = run_inbox(self.client, self.cfg, self.seen, (), FakeNotifier())
        self.assertEqual((rows, new), ([], 0))
        self.assertEqual(load_seen(self.seen), set())

    def test_seen_corrupto_se_detiene_sin_avisar(self):
        self.seen.parent.mkdir(parents=True)
        self.seen.write_text("{no es json", encoding="utf-8")
        n = FakeNotifier()
        with self.assertRaises(JiraError) as cm:
            run_inbox(self.client, self.cfg, self.seen, (), n)
        self.assertIn("no es legible", str(cm.exception))
        self.assertEqual(n.sent, [])


if __name__ == "__main__":
    unittest.main()
