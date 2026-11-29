"""9b: JiraGuard. Sin red: solo decide qué petición puede salir."""
import unittest

from orquestador.jira.errors import JiraBlocked
from orquestador.jira.guard import JiraGuard

OK_SEARCH = {"jql": "assignee = currentUser() AND status in (\"Por hacer\", \"En curso\")", "fields": ["summary", "status"],
             "maxResults": 50, "nextPageToken": "p2"}


class GuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.g = JiraGuard()

    def test_permitidas(self):
        self.assertEqual(self.g.check("GET", "/myself"), "myself")
        self.assertEqual(self.g.check("GET", "/issue/SCRUM-4612"), "issue")
        self.assertEqual(self.g.check("GET", "/issue/SCRUM-4612/comment"), "comments")
        self.assertEqual(self.g.check("POST", "/search/jql", OK_SEARCH), "search")
        self.assertEqual(self.g.check("POST", "/search/jql", {"jql": "project = SCRUM AND status = \"En curso\""}), "search")

    def test_metodos_de_escritura_bloqueados(self):
        for method in ("PUT", "PATCH", "DELETE"):
            with self.assertRaises(JiraBlocked):
                self.g.check(method, "/issue/SCRUM-4612")
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/issue/SCRUM-4612/comment", {"body": "x"})
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/issue/SCRUM-4612/transitions", {"transition": {"id": "1"}})
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/issue", {"fields": {}})

    def test_el_post_de_busqueda_no_admite_otros_metodos(self):
        for method in ("PUT", "PATCH", "DELETE"):
            with self.assertRaises(JiraBlocked, msg=method):
                self.g.check(method, "/search/jql", OK_SEARCH)

    def test_rutas_no_listadas(self):
        for path in ("/issue/SCRUM-4612/transitions", "/user/search", "/project", "/search", "/issue/abc", "/issue/SCRUM-1/attachments"):
            with self.assertRaises(JiraBlocked, msg=path):
                self.g.check("GET", path)
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/search", OK_SEARCH)                     # el endpoint heredado ya no se usa

    def test_query_string_y_control_bloqueados(self):
        for path in ("/myself?x=1", "/issue/SCRUM-1#x", "/issue/SCRUM-1\r\nHost: evil"):
            with self.assertRaises(JiraBlocked, msg=path):
                self.g.check("GET", path)

    def test_get_con_cuerpo_bloqueado(self):
        with self.assertRaises(JiraBlocked):
            self.g.check("GET", "/myself", {"x": 1})

    def test_cuerpo_de_busqueda_solo_con_claves_permitidas(self):
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/search/jql", {**OK_SEARCH, "expand": "changelog"})
        with self.assertRaises(JiraBlocked):
            self.g.check("POST", "/search/jql", {**OK_SEARCH, "transition": "1"})

    def test_cuerpo_de_busqueda_valores_fuera_de_forma(self):
        bad = [
            None, [], {"fields": ["summary"]},                                  # sin jql
            {"jql": "corto"},                                                   # jql demasiado corto
            {"jql": "x" * 2001},
            {"jql": OK_SEARCH["jql"], "maxResults": 0},
            {"jql": OK_SEARCH["jql"], "maxResults": 101},
            {"jql": OK_SEARCH["jql"], "maxResults": True},                      # bool no es entero
            {"jql": OK_SEARCH["jql"], "fields": "summary"},
            {"jql": OK_SEARCH["jql"], "fields": ["sum mary"]},
            {"jql": OK_SEARCH["jql"], "nextPageToken": 5},
        ]
        for body in bad:
            with self.assertRaises(JiraBlocked, msg=repr(body)):
                self.g.check("POST", "/search/jql", body)


if __name__ == "__main__":
    unittest.main()
