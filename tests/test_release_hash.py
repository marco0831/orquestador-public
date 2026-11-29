"""9.5: release_hash, borrador de la publicación, árbol con índice temporal, GATE-RELEASE con evidencia completa, recálculo y aborto (sin tocar GitHub)."""
import hashlib
import inspect
import re
import tempfile
import unittest
from pathlib import Path

from orquestador import cli, release_draft as RD
from orquestador.config.repos import validate_repos
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import ConfigError
from orquestador.evidence import implementer_mismatch, make_evidence_builder
from orquestador.gate_snapshot import write_snapshot
from orquestador.gates_api import GateError, decide, show_gate
from orquestador.git.guard import GitBlocked, GitGuard
from orquestador.git.repo_manager import RepoManager, Worktree
from orquestador.graph.state import NodeResult, TaskState
from orquestador.graph.wiring import Wiring
from orquestador.release_flow import (RELEASE_NOT_IMPLEMENTED, ReleaseAbort, ReleaseFlow, attach_release, release_hash_in,
                                      snapshot_release_hash)
from tests import realkit as K
from tests.gitkit import git, make_env
from tests.test_verify_real import vscript, to_plan_gate_and_on

FIELDS = dict(base_sha="a" * 40, tree="b" * 40, branch="orq/exp-t-1", slug="acme-org/involve-ng-staffpanel", base_branch="dev",
              title="T-1: Cambiar el estado vacío", body="## Resumen\ncuerpo\n")


class HashTests(unittest.TestCase):
    def test_every_field_changes_the_hash_including_the_destination_slug_and_the_pr_base_branch(self):
        base = RD.compute_release_hash(**FIELDS)
        self.assertRegex(base, r"^[0-9a-f]{64}$")
        for k, v in FIELDS.items():
            with self.subTest(k):
                self.assertNotEqual(RD.compute_release_hash(**{**FIELDS, k: v + "x"}), base, k)
        self.assertEqual(RD.compute_release_hash(**FIELDS), base)                      # determinista

    def test_the_hash_is_length_prefixed_so_moving_text_between_title_and_body_changes_it(self):
        a = RD.compute_release_hash(**{**FIELDS, "title": "ab", "body": "c"})
        b = RD.compute_release_hash(**{**FIELDS, "title": "a", "body": "bc"})
        self.assertNotEqual(a, b)
        c = RD.compute_release_hash(**{**FIELDS, "slug": "x/yz", "base_branch": "dev"})
        d = RD.compute_release_hash(**{**FIELDS, "slug": "x/y", "base_branch": "zdev"})
        self.assertNotEqual(c, d)

    def test_the_hash_is_the_documented_construction(self):
        h = hashlib.sha256()
        for v in (RD.HASH_VERSION, *FIELDS.values()):
            b = v.encode("utf-8")
            h.update(f"{len(b)}:".encode() + b + b"\n")
        self.assertEqual(RD.compute_release_hash(**FIELDS), h.hexdigest())
        self.assertEqual(RD.HASH_VERSION, "orq-release-v1")


class TemplateTests(unittest.TestCase):
    VALS = {"analysis": {"summary": "Añade el estado vacío. Avisa a @alguien y usa ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
                         "plan_files": [{"path": "src/a.ts", "action": "modify", "owner": "implementer", "reason": "Estado vacío"}]},
            "plan_hash": "ab" * 32, "requirement": "REQ-CONFIDENCIAL-12345 texto del requerimiento",
            "results": {"build": {"status": "ok"}, "unit": {"status": "ok"}, "e2e": {"status": "no_aplica"}},
            "unit_baseline": {"tail": " Tests  1 passed (1)"}, "unit_run": {"tail": " Tests  3 passed (3)"}, "review": {"verdict": "approve", "findings": []}}

    def body(self, **over):
        return RD.make_body(task_id="T-1", mode="full", vals={**self.VALS, **over}, branch="orq/exp-t-1", base_branch="dev", slug="o/r")

    def test_the_title_is_one_line_at_most_72_chars_with_the_task_id_and_no_secrets(self):
        t = RD.make_title("T-1", "Cambiar\nel   estado vacío " + "x" * 200 + " ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8")
        self.assertLessEqual(len(t), RD.TITLE_MAX)
        self.assertTrue(t.startswith("T-1: Cambiar el estado vacío"))
        self.assertNotIn("\n", t)
        self.assertEqual(RD.make_title("T-1", "corto"), "T-1: corto")

    def test_the_body_has_the_template_sections_and_never_the_requirement(self):
        b = self.body()
        for needle in ("## Resumen", "## Cambios", "- `src/a.ts` (modify, implementer): Estado vacío", "## Verificación (ejecutada por el orquestador)",
                       "- build: ok", "pruebas unitarias: ok (en verde: 3; preexistentes: 1; agregadas: 2)", "- revisión: approve (hallazgos: 0)",
                       "## Trazabilidad", f"plan_hash: `{'ab' * 32}`", "se publica en `dev` de `o/r` (push fast-forward, sin PR)", "ADR 0034"):
            self.assertIn(needle, b, needle)
        self.assertNotIn("REQ-CONFIDENCIAL", b)
        self.assertNotIn("requerimiento", b.lower().replace("trazabilidad", ""))

    def test_the_body_is_deterministic_without_dates_paths_secrets_or_mentions(self):
        b = self.body()
        self.assertEqual(b, self.body())
        self.assertNotRegex(b, r"\d{4}-\d{2}-\d{2}")
        self.assertNotRegex(b, r"[A-Za-z]:[\\/]")
        self.assertNotIn("ghp_", b)
        self.assertNotIn("@", b)                                                     # una mención notificaría a una persona al abrirse el PR
        self.assertIn("\uff20alguien", b)

    def test_slug_from_url_drops_credentials_and_handles_the_usual_forms(self):
        cases = {"https://github.com/acme-org/involve-ng-staffpanel.git": "acme-org/involve-ng-staffpanel",
                 "https://usuario-gh:ghp_SECRETO@github.com/acme-org/metria.git": "acme-org/metria",
                 "git@github.com:acme-org/candidato.git": "acme-org/candidato",
                 "ssh://git@github.com/acme-org/x": "acme-org/x", "C:\\Users\\x\\tmpabc\\origin.git": "tmpabc/origin"}
        for url, slug in cases.items():
            with self.subTest(url):
                got = RD.slug_from_url(url)
                self.assertEqual(got, slug)
                self.assertNotIn("SECRETO", got)
        with self.assertRaises(RD.ReleaseMismatch):
            RD.slug_from_url("origin")

    def test_repos_toml_slug_is_optional_and_validated(self):
        e = make_env()
        try:
            def cfg(slug):
                r = {"name": "A", "short": "repoa", "path": str(e.repo), "base_branch": "dev", "remote": "origin"}
                if slug is not None:
                    r["slug"] = slug
                return validate_repos({"workspace": {"root": str(e.root), "worktrees_root": str(e.wt_root), "forbidden_git_roots": [str(e.micro)]}, "repos": [r]})
            self.assertIsNone(cfg(None).repos[0].slug)
            self.assertEqual(cfg("acme-org/x").repos[0].slug, "acme-org/x")
            for bad in ("sin-barra", "a/b/c", "a b/c", ""):
                with self.assertRaises(ConfigError):
                    cfg(bad)
        finally:
            e.tmp.cleanup()


class ReleaseBase(unittest.TestCase):
    def setUp(self):
        self.e = make_env()
        self.cfg = K.repo_cfg(self.e)
        self.rm = RepoManager(self.cfg, sandbox_root=Path(self.e.root) / "sandbox")
        self.conn = init_db(Path(self.e.root) / "d.sqlite")
        self.logs = Path(self.e.root) / "logs"
        self.wt = self.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
        git(self.wt.path, "config", "user.name", "t")
        git(self.wt.path, "config", "user.email", "t@example.com")
        T.create_task(self.conn, "T-1", "repoa", "Cambiar el estado vacío", mode="full")
        T.set_worktree(self.conn, "T-1", str(self.wt.path), self.wt.branch)
        (self.wt.path / "src" / "a.ts").write_text("export const a = 2;\n")
        self.state = TaskState(task_id="T-1", mode="full", plan="plan", plan_files=["src/a.ts"], plan_hash="ab" * 32,
                               analysis={"summary": "Cambia a.", "plan_files": [{"path": "src/a.ts", "action": "modify", "owner": "implementer", "reason": "x"}]},
                               results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="no_aplica")},
                               unit_baseline={"ok": True, "exit_code": 0, "tail": " Tests  1 passed (1)"},
                               unit_run={"ok": True, "exit_code": 0, "tail": " Tests  3 passed (3)"}, review={"verdict": "approve", "findings": []})
        self.vals = self.state.model_dump()
        self.flow = ReleaseFlow(self.conn, self.rm)

    def tearDown(self):
        self.conn.close()
        self.e.tmp.cleanup()

    def approve(self, text_extra: str = "") -> RD.ReleaseDraft:
        d = self.flow.draft_for_gate("T-1", self.vals)
        gid = T.open_gate(self.conn, "T-1", "GATE-RELEASE", "ab" * 32)
        write_snapshot(self.conn, self.logs, "T-1", gid, "GATE-RELEASE", "\n".join(["cabecera", *d.render()]) + text_extra)
        T.decide_gate(self.conn, gid, "approved", "tester")
        return d

    def with_cfg(self, **repo_over):
        """Mismo repo, repos.toml DISTINTO (p. ej. otro slug o rama base)."""
        r = {"name": "Repo A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev", "remote": "origin", "forbidden_remotes": ["gitlab"], "e2e": True}
        r.update(repo_over)
        cfg = validate_repos({"workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root), "forbidden_git_roots": [str(self.e.micro)]}, "repos": [r]})
        return ReleaseFlow(self.conn, RepoManager(cfg, sandbox_root=Path(self.e.root) / "sandbox"))


class TemporaryIndexTreeTests(ReleaseBase):
    def messy_worktree(self):
        wt = self.wt.path
        (wt / "dist").mkdir()
        (wt / "dist" / "x.js").write_text("ignorado")                                # archivo IGNORADO (.gitignore: dist/)
        (wt / "nuevo.txt").write_text("sin seguimiento\n")                           # SIN SEGUIMIENTO
        (wt / "crlf.txt").write_bytes(b"a\r\nb\r\n")                                 # CRLF sin seguimiento
        (wt / "src" / "a.ts").write_bytes(b"export const a = 3;\r\nexport const b = 4;\r\n")      # rastreado, modificado, con CRLF
        (wt / "bin.dat").write_bytes(bytes(range(256)) * 8)                           # BINARIO
        (wt / "package.json").unlink()                                                # rastreado, borrado

    def index_bytes(self):
        p = Path(git(self.wt.path, "rev-parse", "--git-path", "index").strip())
        return (p if p.is_absolute() else self.wt.path / p).read_bytes()

    def check_tree_equals_the_real_commit(self):
        self.messy_worktree()
        before = self.index_bytes()
        tree = self.rm.would_commit_tree(self.wt)
        self.assertEqual(self.index_bytes(), before)                                  # el índice REAL no cambió
        self.assertEqual(list((Path(self.e.root) / "sandbox").glob("orq-index-*")), [])    # el índice temporal no queda
        self.assertEqual(self.rm.would_commit_tree(self.wt), tree)                    # repetible
        self.rm.commit(self.wt, "mensaje")
        self.assertEqual(git(self.wt.path, "rev-parse", "HEAD^{tree}").strip(), tree)
        names = git(self.wt.path, "ls-tree", "-r", "--name-only", "HEAD").split()
        self.assertIn("bin.dat", names)
        self.assertIn("nuevo.txt", names)
        self.assertNotIn("dist/x.js", names)                                          # el ignorado no entra
        self.assertNotIn("package.json", names)                                       # el borrado, tampoco

    def test_the_tree_with_the_temporary_index_equals_head_tree_after_a_real_add_A_commit(self):
        self.check_tree_equals_the_real_commit()

    def test_same_with_autocrlf_true_where_crlf_is_normalised_on_add(self):
        git(self.wt.path, "config", "core.autocrlf", "true")
        self.check_tree_equals_the_real_commit()

    def test_a_clean_worktree_has_the_head_tree(self):
        git(self.wt.path, "checkout", "--", "src/a.ts")
        self.assertEqual(self.rm.would_commit_tree(self.wt), git(self.wt.path, "rev-parse", "HEAD^{tree}").strip())

    def test_the_session_is_narrow(self):
        s = self.rm.guard.tree_session()
        sandbox = Path(self.e.root) / "sandbox"
        sandbox.mkdir(exist_ok=True)
        for label, idx, cwd in (("fuera del sandbox", Path(self.e.root) / "orq-index-x", self.wt.path),
                                ("nombre ajeno", sandbox / "otro-indice", self.wt.path),
                                ("subcarpeta del sandbox", sandbox / "sub" / "orq-index-x", self.wt.path),
                                ("repo principal (no worktree)", sandbox / "orq-index-x", self.e.repo),
                                ("raíz microfronts", sandbox / "orq-index-x", self.e.micro)):
            with self.subTest(label), self.assertRaises(GitBlocked):
                s.tree_of(cwd, idx)
        with self.assertRaises(GitBlocked):                                           # sin sandbox configurado
            GitGuard(self.e.policy).tree_session().tree_of(self.wt.path, sandbox / "orq-index-x")

    def test_agents_cannot_use_read_tree_or_write_tree_nor_a_custom_index(self):
        for argv in (["read-tree", "HEAD"], ["write-tree"], ["read-tree", "--empty"]):
            with self.subTest(argv), self.assertRaises(GitBlocked):
                self.rm.guard.run(argv, self.wt.path)
        import os
        os.environ["GIT_INDEX_FILE"] = str(Path(self.e.root) / "otro-indice")
        try:
            self.assertNotIn("GIT_INDEX_FILE", GitGuard._env())                       # un GIT_INDEX_FILE heredado no llega a git
        finally:
            del os.environ["GIT_INDEX_FILE"]

    def test_only_the_guard_and_the_repo_manager_may_use_the_tree_session(self):
        root = Path(__file__).resolve().parents[1] / "src" / "orquestador"
        users = {p.name for p in root.rglob("*.py") if re.search(r"tree_session|TreeGit|GIT_INDEX_FILE", p.read_text(encoding="utf-8"))}
        self.assertEqual(users, {"guard.py", "repo_manager.py"})


class DraftTests(ReleaseBase):
    def test_the_draft_has_everything_the_gate_must_show(self):
        d = self.flow.draft_for_gate("T-1", self.vals)
        self.assertEqual(d.base_sha, git(self.wt.path, "rev-parse", "HEAD").strip())
        self.assertEqual(d.tree, self.rm.would_commit_tree(self.wt))
        self.assertEqual((d.branch, d.base_branch, d.remote), (self.wt.branch, "dev", "origin"))
        self.assertEqual(d.slug, RD.slug_from_url(str(self.e.origin)))
        self.assertTrue(d.slug_source.startswith("derivado del remote"))
        self.assertEqual(d.title, "T-1: Cambiar el estado vacío")
        self.assertEqual(d.commit_message, d.title)
        text = "\n".join(d.render())
        for needle in (f"release_hash: {d.release_hash}", d.base_sha, d.tree, d.branch, "remote: origin", d.slug, "base del PR: dev",
                       "commits que se crearán: 1", f"mensaje exacto: {d.title}", f"título del PR (exacto): {d.title}", "cuerpo del PR (exacto):",
                       "    | ## Resumen", "esto publica en dev (commit + push fast-forward); sin PR"):
            self.assertIn(needle, text, needle)
        self.assertEqual(release_hash_in(text), d.release_hash)                       # UNA sola línea release_hash
        self.assertEqual(d.release_hash, RD.compute_release_hash(base_sha=d.base_sha, tree=d.tree, branch=d.branch, slug=d.slug,
                                                                 base_branch=d.base_branch, title=d.title, body=d.body))

    def test_repos_toml_slug_wins_over_the_derived_one_and_a_change_there_changes_the_hash(self):
        a = self.flow.draft_for_gate("T-1", self.vals)
        b = self.with_cfg(slug="acme-org/involve-ng-staffpanel").draft_for_gate("T-1", self.vals)
        self.assertEqual((b.slug, b.slug_source), ("acme-org/involve-ng-staffpanel", "repos.toml"))
        c = self.with_cfg(slug="acme-org/otro").draft_for_gate("T-1", self.vals)
        self.assertEqual(len({a.release_hash, b.release_hash, c.release_hash}), 3)

    def test_the_hash_takes_the_pr_base_branch_straight_from_repos_toml_not_only_through_the_body(self):
        d = self.with_cfg(base_branch="main").draft_for_gate("T-1", self.vals)
        self.assertEqual(d.base_branch, "main")
        self.assertEqual(d.release_hash, RD.compute_release_hash(base_sha=d.base_sha, tree=d.tree, branch=d.branch, slug=d.slug,
                                                                 base_branch="main", title=d.title, body=d.body))
        self.assertNotEqual(d.release_hash, RD.compute_release_hash(base_sha=d.base_sha, tree=d.tree, branch=d.branch, slug=d.slug,
                                                                    base_branch="dev", title=d.title, body=d.body))

    def test_a_wrong_branch_or_a_missing_worktree_is_refused(self):
        git(self.wt.path, "checkout", "-b", "orq/otra-rama")
        with self.assertRaises(RD.ReleaseMismatch):
            self.flow.draft_for_gate("T-1", self.vals)
        git(self.wt.path, "checkout", self.wt.branch)
        self.conn.execute("UPDATE tasks SET worktree_path=NULL WHERE id='T-1'")
        with self.assertRaises(RD.ReleaseMismatch):
            self.flow.draft_for_gate("T-1", self.vals)

    def test_evidence_builder_shows_the_release_block_or_says_it_cannot_be_approved(self):
        info = {"task_id": "T-1", "gate": "GATE-RELEASE"}
        ok = make_evidence_builder(self.conn, self.rm.guard, self.flow.draft_for_gate)(info, self.vals)
        d = self.flow.draft_for_gate("T-1", self.vals)
        self.assertIn(f"release_hash: {d.release_hash}", ok)
        self.assertIn("RELEASE: LO QUE SE PUBLICARÍA AL APROBAR", ok)
        self.assertLess(ok.index("RELEASE: LO QUE SE PUBLICARÍA"), ok.index("DIFF COMPLETO"))
        none = make_evidence_builder(self.conn, self.rm.guard, None)(info, self.vals)
        self.assertIn("sin calculador del release_hash: este gate NO se puede aprobar", none)
        self.assertIsNone(release_hash_in(none))                                       # sin hash en el snapshot, el release abortaría

        def boom(task_id, vals):
            raise RuntimeError("sin árbol")
        bad = make_evidence_builder(self.conn, self.rm.guard, boom)(info, self.vals)
        self.assertIn("no se pudo calcular el borrador de la publicación: RuntimeError: sin árbol", bad)
        self.assertIn("Este gate NO se puede aprobar", bad)
        self.assertIsNone(release_hash_in(bad))

    def test_the_gate_text_says_what_approving_does_with_the_real_release_steps_or_without_them(self):
        """9.7: el texto de GATE-RELEASE depende del cableado real. Con pasos, aprobar ABRE un PR en borrador; sin pasos, fail-closed."""
        info = {"task_id": "T-1", "gate": "GATE-RELEASE"}
        real = make_evidence_builder(self.conn, self.rm.guard, self.flow.draft_for_gate, publishes=True)(info, self.vals)
        self.assertIn("aprobar PUBLICA EN DEV (commit + push fast-forward a dev, sin PR, sin force)", real)
        self.assertNotIn("aprobar NO publica nada", real)
        self.assertNotIn("implementada", real)
        stub = make_evidence_builder(self.conn, self.rm.guard, self.flow.draft_for_gate, publishes=False)(info, self.vals)
        self.assertIn("aprobar NO publica nada (ni commit, ni push, ni PR)", stub)
        self.assertNotIn("ABRE un PR", stub)
        self.assertNotIn("implementada", stub)

    def test_the_implementer_warning_ignores_the_files_of_the_testers(self):
        """9.7: lo que declara el implementer se compara SOLO con los archivos que son suyos (no con los de unit/e2e)."""
        self.assertIsNone(implementer_mismatch(["src/a.ts"], ["src/a.ts", "src/a.spec.ts", "e2e/b.spec.ts"]))   # testers: no cuentan
        self.assertIsNone(implementer_mismatch([], ["x.spec.ts"]))
        self.assertIn("pero git muestra en sus archivos src/b.ts", implementer_mismatch(["src/a.ts"], ["src/b.ts"]))
        self.assertIn("declaró src/a.ts", implementer_mismatch(["src/a.ts"], []))

    def test_the_pr_title_does_not_repeat_the_task_id(self):
        """9.7: «V1F: specs», no «V1F: V1F specs»; un título que solo empieza parecido al id sí se antepone."""
        self.assertEqual(RD.make_title("V1F", "V1F: specs"), "V1F: specs")
        self.assertEqual(RD.make_title("V1F", "  V1F specs"), "V1F specs")
        self.assertEqual(RD.make_title("V1F", "V1FX foo"), "V1F: V1FX foo")
        self.assertEqual(RD.make_title("V1F", "specs"), "V1F: specs")


class ApprovedHashTests(ReleaseBase):
    def test_no_approved_gate_or_an_untrustworthy_snapshot_aborts(self):
        with self.assertRaises(ReleaseAbort) as c:
            self.flow.approved_hash("T-1")
        self.assertIn("no hay un GATE-RELEASE aprobado", c.exception.reason)
        d = self.approve()
        self.assertEqual(self.flow.approved_hash("T-1"), d.release_hash)
        path = Path(self.conn.execute("SELECT path FROM gate_evidence").fetchone()[0])
        original = path.read_bytes()
        path.write_bytes(original + b"\n")                                            # ALTERADO
        with self.assertRaises(ReleaseAbort) as c:
            self.flow.approved_hash("T-1")
        self.assertIn("ALTERADO", c.exception.reason)
        path.unlink()                                                                 # FALTA
        with self.assertRaises(ReleaseAbort) as c:
            self.flow.approved_hash("T-1")
        self.assertIn("FALTA", c.exception.reason)

    def test_text_that_imitates_the_hash_line_makes_the_snapshot_ambiguous_and_aborts(self):
        self.approve(text_extra="\n  release_hash: " + "f" * 64)
        with self.assertRaises(ReleaseAbort) as c:
            self.flow.approved_hash("T-1")
        self.assertIn("UN release_hash", c.exception.reason)
        self.assertIsNone(release_hash_in("  release_hash: " + "a" * 64 + "\n  release_hash: " + "b" * 64))

    def test_an_approved_gate_without_a_hash_in_its_snapshot_aborts(self):
        gid = T.open_gate(self.conn, "T-1", "GATE-RELEASE", "ab" * 32)
        write_snapshot(self.conn, self.logs, "T-1", gid, "GATE-RELEASE", "evidencia sin bloque RELEASE\n")
        T.decide_gate(self.conn, gid, "approved", "tester")
        with self.assertRaises(ReleaseAbort) as c:
            self.flow.approved_hash("T-1")
        self.assertIn("UN release_hash", c.exception.reason)
        self.assertEqual(snapshot_release_hash(self.conn, gid)[0], "OK")


class VerifyTests(ReleaseBase):
    def assertAborts(self, phase="before_commit", flow=None, text=None):
        with self.assertRaises(ReleaseAbort) as c:
            (flow or self.flow).verify("T-1", self.vals, phase)
        self.assertEqual(c.exception.phase, phase)
        if text:
            self.assertIn(text, c.exception.reason)
        return c.exception

    def test_nothing_changed_verifies(self):
        d = self.approve()
        self.assertEqual(self.flow.verify("T-1", self.vals, "before_commit").release_hash, d.release_hash)
        self.assertEqual(self.flow.check(self.state, {}), (True, "ok"))

    def test_an_ignored_file_does_not_change_what_would_be_published(self):
        d = self.approve()
        (self.wt.path / "dist").mkdir()
        (self.wt.path / "dist" / "z.js").write_text("ignorado")
        self.assertEqual(self.flow.verify("T-1", self.vals, "before_commit").release_hash, d.release_hash)

    def test_each_change_after_the_gate_aborts_without_publishing(self):
        changes = {
            "el diff (archivo rastreado)": lambda: (self.wt.path / "src" / "a.ts").write_text("export const a = 99;\n"),
            "un archivo nuevo sin seguimiento": lambda: (self.wt.path / "src" / "nuevo.ts").write_text("x\n"),
            "un archivo borrado": lambda: (self.wt.path / "package.json").unlink(),
            "el título (de la tarea)": lambda: self.conn.execute("UPDATE tasks SET title='Otro título' WHERE id='T-1'"),
            "el cuerpo (resumen del análisis)": lambda: self.vals["analysis"].update(summary="Otro resumen"),
            "el cuerpo (resultado de pruebas)": lambda: self.vals["results"].update(unit={"status": "failed"}),
        }
        for label, change in changes.items():
            with self.subTest(label):
                self.tearDown()                                                   # libera el entorno anterior antes de crear otro
                self.setUp()
                try:
                    self.approve()
                    change()
                    ex = self.assertAborts()
                    self.assertIn("el release_hash cambió desde la aprobación", ex.reason)
                    self.assertIn("No se publicó nada", ex.render())
                finally:
                    self.tearDown()

    def test_recomputing_with_another_branch_aborts(self):
        self.approve()
        git(self.wt.path, "checkout", "-b", "orq/otra-rama")
        self.conn.execute("UPDATE tasks SET branch='orq/otra-rama' WHERE id='T-1'")          # el registro de la tarea también la sigue
        self.assertAborts(text="el release_hash cambió")                                   # misma base y árbol, otra rama: otro hash

    def test_a_new_commit_on_the_branch_changes_the_base_and_aborts(self):
        self.approve()
        git(self.wt.path, "add", "-A")
        git(self.wt.path, "commit", "-m", "alguien commiteó antes")
        self.assertAborts()

    def test_a_change_in_repos_toml_between_approval_and_publication_aborts(self):
        self.approve()
        self.assertAborts(flow=self.with_cfg(slug="acme-org/otro"), text="el release_hash cambió")           # slug destino (ahora declarado)
        self.assertAborts(flow=self.with_cfg(base_branch="main"), text="el release_hash cambió")               # rama base del PR

    def test_a_template_change_aborts(self):
        self.approve()
        orig = RD.make_body
        RD.make_body = lambda **kw: orig(**kw) + "linea nueva de la plantilla\n"
        try:
            self.assertAborts(text="el release_hash cambió")
        finally:
            RD.make_body = orig

    def test_the_gate_verifier_rejects_a_changed_publication_after_the_approval(self):
        from orquestador.release_check import make_release_verifier
        d = self.approve()
        runs = (self.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, finished_at) "
                                  "VALUES ('r1','T-1','frontend_implementer','haiku','low','ok','2026-01-01T00:00:00Z','2026-01-01T00:00:09Z')"), self.conn.commit())
        gate_hash = self.conn.execute("SELECT plan_hash FROM gates WHERE task_id='T-1'").fetchone()[0]
        state = self.state.model_copy(update={"plan_hash": gate_hash})
        v = make_release_verifier(self.conn, extra=self.flow.check)
        self.assertEqual(v(state, {"decided_by": "tester"}), (True, "ok"))
        (self.wt.path / "src" / "a.ts").write_text("export const a = 7;\n")
        ok, why = v(state, {"decided_by": "tester"})
        self.assertFalse(ok)
        self.assertIn("el release_hash cambió", why)
        self.assertEqual(d.release_hash[:12] in why, True)
        self.assertIsNotNone(runs)


class FakeSteps:
    """Pasos de publicación FALSOS (sin GitHub): el commit es real (RepoManager.commit); push y PR solo se registran."""

    def __init__(self, base: ReleaseBase, after_commit=None, after_push=None, extra_commit=False, commit_message=None):
        self.b, self.calls = base, []
        self.after_commit, self.after_push, self.extra_commit, self.commit_message = after_commit, after_push, extra_commit, commit_message

    def commit(self, ctx):
        self.calls.append("commit")
        self.b.rm.commit(self.b.wt, self.commit_message or ctx.draft.commit_message)
        if self.extra_commit:
            (self.b.wt.path / "otro.txt").write_text("x\n")
            self.b.rm.commit(self.b.wt, "commit de más")
        if self.after_commit:
            self.after_commit()

    def push(self, ctx):
        self.calls.append("push")
        if self.after_push:
            self.after_push()

    def open_pr(self, ctx):
        self.calls.append("pr")
        return "https://example.invalid/pull/1"


class RunTests(ReleaseBase):
    def spy(self):
        phases = []
        orig = self.flow.verify

        def verify(task_id, vals, phase, *a):
            phases.append(phase)
            return orig(task_id, vals, phase, *a)
        self.flow.verify = verify
        return phases

    def test_happy_path_recomputes_the_hash_before_each_step_in_order(self):
        self.approve()
        phases, steps = self.spy(), FakeSteps(self)
        out = self.flow.run("T-1", self.vals, steps)
        self.assertEqual((out["status"], out["pr_url"]), ("done", "https://example.invalid/pull/1"))
        self.assertEqual(steps.calls, ["commit", "push", "pr"])
        self.assertEqual(phases, ["before_commit", "before_push", "before_pr"])           # recalculado ANTES de cada paso con efecto
        self.assertEqual(git(self.wt.path, "log", "-n", "1", "--format=%B").strip(), "T-1: Cambiar el estado vacío")

    def test_without_real_steps_it_verifies_and_fails_closed(self):
        self.approve()
        out = self.flow.run("T-1", self.vals)
        self.assertEqual(out, {"status": "failed", "detail": RELEASE_NOT_IMPLEMENTED})
        (self.wt.path / "src" / "a.ts").write_text("export const a = 5;\n")
        out = self.flow.run("T-1", self.vals)                                              # cambió: aborta con el motivo, no con «no implementada»
        self.assertEqual(out["status"], "failed")
        self.assertIn("el release_hash cambió", out["detail"])
        self.assertIn("No se publicó nada", out["detail"])

    def test_a_change_before_the_commit_runs_no_step_at_all(self):
        self.approve()
        (self.wt.path / "src" / "a.ts").write_text("export const a = 5;\n")
        steps = FakeSteps(self)
        out = self.flow.run("T-1", self.vals, steps)
        self.assertEqual(steps.calls, [])
        self.assertEqual(out["status"], "failed")
        self.assertIsNone(out["published_branch"])

    def test_a_change_between_commit_and_push_aborts_before_the_push(self):
        self.approve()
        steps = FakeSteps(self, after_commit=lambda: self.conn.execute("UPDATE tasks SET title='Título nuevo' WHERE id='T-1'"))
        out = self.flow.run("T-1", self.vals, steps)
        self.assertEqual(steps.calls, ["commit"])                                          # ni push ni PR
        self.assertEqual(out["status"], "failed")
        self.assertIn("before_push", out["detail"])
        self.assertIsNone(out["published_branch"])

    def test_an_extra_commit_or_a_wrong_commit_message_aborts_before_the_push(self):
        for label, kw, text in (("commit de más", {"extra_commit": True}, "exactamente 1 commit sobre la base aprobada"),
                                ("mensaje distinto", {"commit_message": "otro mensaje"}, "mensaje del commit")):
            with self.subTest(label):
                self.tearDown()                                                   # libera el entorno anterior antes de crear otro
                self.setUp()
                try:
                    self.approve()
                    steps = FakeSteps(self, **kw)
                    out = self.flow.run("T-1", self.vals, steps)
                    self.assertEqual(steps.calls, ["commit"])
                    self.assertIn(text, out["detail"])
                finally:
                    self.tearDown()

    def test_an_abort_after_the_push_reports_the_published_branch_without_pr_and_the_exact_recovery(self):
        d = self.approve()
        steps = FakeSteps(self, after_push=lambda: self.conn.execute("UPDATE tasks SET title='Cambió tras el push' WHERE id='T-1'"))
        out = self.flow.run("T-1", self.vals, steps)
        self.assertEqual(steps.calls, ["commit", "push"])                                  # el PR NO se abrió
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["published_branch"], d.branch)
        text = out["detail"]
        self.assertIn("before_pr", text)
        for needle in ("RAMA PUBLICADA SIN PR", d.branch, f"({d.slug})", "el PR NO se abrió",
                       f'git -C "{self.e.repo}" push origin --delete {d.branch}',
                       "orq gate show T-1", "orq tasks create --repo repoa --mode full --id T-1-2", "--requirement-file", "su GATE-RELEASE calculará el release_hash"):
            self.assertIn(needle, text, needle)
        self.assertEqual(out["recovery"] in text, True)

    def test_a_dirty_worktree_after_the_commit_aborts_before_the_push(self):
        self.approve()
        steps = FakeSteps(self, after_commit=lambda: (self.wt.path / "sucio.txt").write_text("quedó sin commitear\n"))
        out = self.flow.run("T-1", self.vals, steps)
        self.assertEqual(steps.calls, ["commit"])
        self.assertIn("cambios sin commitear", out["detail"])

    def test_a_failing_abort_before_publishing_never_mentions_a_published_branch(self):
        self.approve()
        out = self.flow.run("T-1", self.vals, FakeSteps(self, extra_commit=True))
        self.assertNotIn("RAMA PUBLICADA SIN PR", out["detail"])


class GateIntegrationTests(unittest.IsolatedAsyncioTestCase):
    F = [{"id": "T-1", "mode": "full", "max_usd": 5.0}]

    async def at_release_gate(self, r):
        await to_plan_gate_and_on(r)
        self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "GATE-RELEASE")
        ev, draft = r.k.release_tools
        return ev, draft, await show_gate(r.k.saver, r.k.conn, "T-1", ev, draft)

    async def test_the_gate_shows_the_release_and_the_snapshot_holds_the_hash(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            ev, draft, info = await self.at_release_gate(r)
            self.assertRegex(info["release_hash"], r"^[0-9a-f]{64}$")
            status, snap_hash = snapshot_release_hash(r.k.conn, info["gate_id"])
            self.assertEqual((status, snap_hash), ("OK", info["release_hash"]))            # snapshot v7 con el release_hash DENTRO
            for needle in ("RELEASE: LO QUE SE PUBLICARÍA AL APROBAR", "base del PR: dev", "esto publica en dev (commit + push fast-forward); sin PR",
                           "commits que se crearán: 1", "título del PR (exacto): T-1\n", "CAMBIOS REALES", "DIFF COMPLETO"):
                self.assertIn(needle, info["evidence"], needle)
            self.assertNotIn("T-1: T-1", info["evidence"])                                  # 9.7: el id no se duplica en el título del PR

    async def test_approving_requires_typing_the_release_hash_not_the_plan_hash(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            ev, draft, info = await self.at_release_gate(r)
            for wrong in (info["plan_hash"][:8], "00000000", None):
                with self.subTest(wrong), self.assertRaises(GateError) as c:
                    await decide(r.k.saver, r.k.conn, "T-1", "approved", tty_ok=True, user="t", typed_prefix=wrong, release_draft=draft)
                self.assertIn("release_hash", str(c.exception))
            with self.assertRaises(GateError) as c:                                        # sin el calculador, GATE-RELEASE no se aprueba
                await decide(r.k.saver, r.k.conn, "T-1", "approved", tty_ok=True, user="t", typed_prefix=info["release_hash"][:8])
            self.assertIn("exige el release_hash", str(c.exception))
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[3], "pending")
            await decide(r.k.saver, r.k.conn, "T-1", "approved", tty_ok=True, user="t", typed_prefix=info["release_hash"][:8], release_draft=draft)
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[3], "approved")

    async def test_rejecting_does_not_need_the_hash(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            ev, draft, info = await self.at_release_gate(r)
            await decide(r.k.saver, r.k.conn, "T-1", "rejected", tty_ok=True, user="t", release_draft=draft)
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[3], "rejected")

    async def test_a_change_after_the_gate_opened_blocks_the_approval(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            ev, draft, info = await self.at_release_gate(r)
            wt = Path(T.get_meta(r.k.conn, "T-1").worktree_path)
            (wt / "src" / "a.ts").write_text("export const a = 12345;\n")                   # el diff cambia tras abrirse el gate
            live = (await show_gate(r.k.saver, r.k.conn, "T-1", ev, draft))["release_hash"]
            self.assertNotEqual(live, info["release_hash"])
            with self.assertRaises(GateError) as c:
                await decide(r.k.saver, r.k.conn, "T-1", "approved", tty_ok=True, user="t", typed_prefix=live[:8], release_draft=draft)
            self.assertIn("cambió desde que se abrió el gate", str(c.exception))
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[3], "pending")

    async def test_a_change_after_the_approval_stops_the_task_before_release_without_publishing(self):
        from orquestador.graph.nodes import RELEASE_NOT_IMPLEMENTED as NOT_IMPL
        from tests.graphkit import approve_pending
        from tests.test_real_agents import git_published
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            await self.at_release_gate(r)
            await approve_pending(r.k, only={"T-1"})
            wt = Path(T.get_meta(r.k.conn, "T-1").worktree_path)
            (wt / "src" / "a.ts").write_text("export const a = 999;\n")                     # cambia entre la aprobación y la publicación
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            detail = (await r.k.app.aget_state({"configurable": {"thread_id": "T-1"}})).values["detail"]
            self.assertIn("el release_hash cambió desde la aprobación", detail)
            self.assertNotEqual(detail, NOT_IMPL)
            self.assertEqual(r.k.log.count("release"), 0)                                   # ni siquiera llegó al nodo release
            self.assertEqual(git_published(r), set())

    async def test_approved_and_unchanged_the_release_verifies_then_fails_closed(self):
        from orquestador.graph.nodes import RELEASE_NOT_IMPLEMENTED as NOT_IMPL
        from tests.graphkit import approve_pending
        async with K.real_kit(vscript(needs_e2e=False), tasks=self.F) as r:
            await self.at_release_gate(r)
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            self.assertEqual((await r.k.app.aget_state({"configurable": {"thread_id": "T-1"}})).values["detail"], NOT_IMPL)
            self.assertEqual(r.k.log.count("release", "end"), 1)


class WiringTests(ReleaseBase):
    def test_real_agents_require_the_release_flow(self):
        parts = dict(release_verifier=lambda s, d: (True, ""), locks=object(), write_verifier=lambda s, n: [], interruption_guard=lambda t, a: None,
                     memory=object(), node_journal=object(), cierre_verifier=lambda s, d: (True, ""))
        with self.assertRaises(ConfigError) as c:
            Wiring(agents=object(), **parts).require_complete()
        self.assertIn("release_flow", str(c.exception))
        Wiring(agents=object(), release_flow=object(), **parts).require_complete()
        Wiring(**parts).require_complete()                                                # sin agentes reales (ensayo stub) no se exige

    def test_attach_release_wires_the_flow_and_a_verifier_that_recomputes_the_hash(self):
        parts = dict(release_verifier=lambda s, d: (True, "original"), locks=object(), write_verifier=lambda s, n: [], interruption_guard=lambda t, a: None,
                     memory=object(), node_journal=object(), cierre_verifier=lambda s, d: (True, ""))
        w = attach_release(Wiring(**parts), self.conn, self.rm)
        self.assertIsInstance(w.release_flow, ReleaseFlow)
        self.assertIsNot(w.release_verifier, parts["release_verifier"])

    def test_the_release_node_delegates_to_the_flow_and_keeps_only_status_and_detail(self):
        import asyncio
        from langchain_core.runnables import RunnableConfig
        from orquestador.graph.nodes import Behavior, make_nodes

        class Flow:
            def run(self, task_id, vals):
                return {"status": "failed", "detail": "lo decide el flujo", "published_branch": "orq/x", "recovery": "..."}
        node = make_nodes(Behavior(), Wiring.for_tests(release_flow=Flow()))["release"]
        out = asyncio.run(node(TaskState(task_id="T-1"), RunnableConfig(configurable={})))
        self.assertEqual(out, {"status": "failed", "detail": "lo decide el flujo"})

    def test_the_cli_and_the_production_builder_use_the_release_flow(self):
        from orquestador import gate_flow
        from orquestador.graph.production import build_production
        # 10a.2: el cableado de `gate` vive en gate_flow (compartido con la TUI); la CLI solo lo usa y decide con él.
        gate_src = inspect.getsource(cli._gate)
        for needle in ("gate_flow.context(conn, rm)", "gate_flow.freeze(conn, paths.logs_dir(), pres)", "release_draft=flow.draft_for_gate",
                       '"release_hash"'):
            self.assertIn(needle, gate_src, needle)
        context_src = inspect.getsource(gate_flow.context)
        for needle in ("ReleaseFlow(conn, rm, steps)", "publishes=flow.steps is not None"):
            self.assertIn(needle, context_src, needle)
        self.assertIn("ReleaseService(conn, rm, journal=NodeJournal(", inspect.getsource(gate_flow.release_steps))
        self.assertIn("attach_release(", inspect.getsource(build_production))
        run_src = inspect.getsource(cli._run_scheduler)
        self.assertIn('operation_sandbox("run")', run_src)                                  # sandbox ÚNICO de la operación (paso 1 de la autonomía)
        self.assertIn("make_evidence_builder(conn, rm.guard, flow.draft_for_gate, publishes=flow.steps is not None)", run_src)   # snapshot: hash y qué hace aprobar


if __name__ == "__main__":
    unittest.main()
