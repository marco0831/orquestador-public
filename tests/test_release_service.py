"""ReleaseService (ADR 0034): commit -> push DIRECTO a dev (solo fast-forward, nunca force) -> sin PR; idempotente, con un remoto bare LOCAL.
Nada de esto toca GitHub: PROHIBIDO usar el gh real o hacer push a un origin real."""
import json
import os
import sys
import unittest
from pathlib import Path

from orquestador.agents.contracts import CONTRACTS
from orquestador.config.models import load_models
from orquestador.graph.registry import DETERMINISTIC_AGENTS, MODEL_AGENTS, REAL_AGENTS, missing_agents
from orquestador.journal import NodeJournal
from orquestador.permissions import load_permissions
from orquestador.release_flow import ReleaseFlow
from orquestador.release_service import ReleaseService
from tests.gitkit import git
from tests.graphkit import CONFIG
from tests.test_release_hash import ReleaseBase

FAKE = Path(__file__).resolve().parent / "fake_gh.py"


class Killed(BaseException):
    """Una caída del proceso (no es una Exception: ni el flujo ni el servicio la capturan)."""


class Killer(ReleaseService):
    """Mata el proceso DESPUÉS de completar el paso indicado."""
    kill_after = None

    def _maybe(self, step):
        if self.kill_after == step:
            raise Killed(step)

    def commit(self, ctx):
        super().commit(ctx)
        self._maybe("commit")

    def push(self, ctx):
        super().push(ctx)
        self._maybe("push")

    def open_pr(self, ctx):
        url = super().open_pr(ctx)
        self._maybe("pr")
        return url


class ServiceBase(ReleaseBase):
    def setUp(self):
        super().setUp()
        self.gh_dir = Path(self.e.root) / "gh"
        self.journal = NodeJournal(self.conn, lambda task: ("head", "state"))
        self.guard_calls = []
        orig = self.rm.guard.run

        def spy(argv, *a, **k):
            self.guard_calls.append(list(argv))
            return orig(argv, *a, **k)
        self.rm.guard.run = spy

    def service(self, cls=ReleaseService, rm=None, **env):
        return cls(self.conn, rm or self.rm, journal=self.journal, executable=[sys.executable, str(FAKE)],
                   env={**os.environ, "FAKE_GH_DIR": str(self.gh_dir), **env})

    def release(self, svc=None, flow=None):
        return (flow or self.flow).run("T-1", self.vals, svc or self.service())

    def gh_calls(self):
        p = self.gh_dir / "calls.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def creates(self):
        return [c for c in self.gh_calls() if c["argv"][:2] == ["pr", "create"]]

    def pushes(self):
        return [a for a in self.guard_calls if a and a[0] == "push"]

    def head(self):
        return git(self.wt.path, "rev-parse", "HEAD").strip()

    def orq_refs(self):
        return [r for r in git(self.e.origin, "for-each-ref", "--format=%(refname)", "refs/heads/orq").split("\n") if r.strip()]

    def remote_dev(self):
        return git(self.e.origin, "rev-parse", "refs/heads/dev").strip()


class HappyPathTests(ServiceBase):
    def test_commit_then_fast_forward_push_to_dev_and_no_pr(self):
        d = self.approve()
        self.assertEqual(self.remote_dev(), d.base_sha)
        out = self.release()
        self.assertEqual(out["status"], "done", out["detail"])
        self.assertEqual(out["pr_url"], f"https://github.com/{d.slug}/commit/{self.head()}")
        self.assertEqual(git(self.wt.path, "log", "-n", "1", "--format=%B").strip(), d.title)
        self.assertEqual(git(self.wt.path, "log", "--format=%H", f"{d.base_sha}..HEAD").split(), [self.head()])
        self.assertEqual(self.remote_dev(), self.head())                       # dev avanzó al commit aprobado
        self.assertEqual(self.orq_refs(), [])                                  # la rama orq/ NO se sube
        self.assertEqual(self.pushes(), [["push", "origin", "HEAD:refs/heads/dev"]])
        self.assertEqual(self.gh_calls(), [])                                  # sin gh: no hay PR

    def test_every_step_is_in_the_node_journal_in_order(self):
        self.approve()
        self.release()
        rows = self.journal.rows("T-1")
        self.assertEqual([(r.node, r.event, r.status) for r in rows],
                         [("release:commit", "node_start", None), ("release:commit", "node_end", "ok"), ("release:push", "node_start", None),
                          ("release:push", "node_end", "ok")])
        self.assertEqual({r.checkpoint_id for r in rows}, {self.flow.approved_hash("T-1")[:16]})


class DevMovedTests(ServiceBase):
    def test_if_dev_moved_since_the_plan_it_aborts_and_never_forces(self):
        d = self.approve()
        other = git(self.e.origin, "commit-tree", f"{d.base_sha}^{{tree}}", "-p", d.base_sha, "-m", "otro cambio en dev").strip()
        git(self.e.origin, "update-ref", "refs/heads/dev", other)
        out = self.release()
        self.assertEqual(out["status"], "failed")
        self.assertIn("avanzó", out["detail"])
        self.assertEqual(self.remote_dev(), other)                             # intacta
        self.assertEqual(self.pushes(), [])


class IdempotencyTests(ServiceBase):
    def run_after_kill(self, step):
        d = self.approve()
        svc = self.service(Killer)
        svc.kill_after = step
        with self.assertRaises(Killed):
            self.release(svc)
        out = ReleaseFlow(self.conn, self.rm).run("T-1", self.vals, self.service())          # «proceso nuevo»
        self.assertEqual(out["status"], "done", out["detail"])
        return d

    def assertNothingDuplicated(self, d):
        self.assertEqual(len(git(self.wt.path, "log", "--format=%H", f"{d.base_sha}..HEAD").split()), 1)
        self.assertEqual(len(self.pushes()), 1)
        self.assertEqual(self.remote_dev(), self.head())
        self.assertEqual(self.orq_refs(), [])

    def test_a_kill_after_the_commit_does_not_commit_again(self):
        self.assertNothingDuplicated(self.run_after_kill("commit"))

    def test_a_kill_after_the_push_does_not_push_again(self):
        self.assertNothingDuplicated(self.run_after_kill("push"))

    def test_a_kill_after_the_last_step_does_not_push_again(self):
        self.assertNothingDuplicated(self.run_after_kill("pr"))

    def test_a_kill_inside_a_step_leaves_its_node_start_open_and_the_rerun_still_completes_once(self):
        d = self.approve()

        class DieOnPushEnd(NodeJournal):
            def end(self, start_id, status="ok"):
                if self.row(start_id).node == "release:push":
                    raise Killed("push")
                return super().end(start_id, status)
        journal = DieOnPushEnd(self.conn, lambda task: ("head", "state"))
        svc = ReleaseService(self.conn, self.rm, journal=journal, executable=[sys.executable, str(FAKE)], env={**os.environ, "FAKE_GH_DIR": str(self.gh_dir)})
        with self.assertRaises(Killed):
            self.release(svc)
        rows = [(r.node, r.event) for r in self.journal.rows("T-1")]
        self.assertIn(("release:push", "node_start"), rows)
        self.assertNotIn(("release:push", "node_end"), rows)
        out = ReleaseFlow(self.conn, self.rm).run("T-1", self.vals, self.service())
        self.assertEqual(out["status"], "done", out["detail"])
        self.assertNothingDuplicated(d)
        self.assertEqual([r.attempt for r in self.journal.rows("T-1", "release:push") if r.event == "node_start"], [1, 2])


class RegistryTests(unittest.TestCase):
    """release_manager entra como agente DETERMINISTA: sin modelo, sin prompt ni contrato, perfil de solo lectura, y `full` ya no echa nada en falta."""

    def test_release_manager_is_a_registered_deterministic_agent(self):
        self.assertIn("release_manager", DETERMINISTIC_AGENTS)
        self.assertIn("release_manager", REAL_AGENTS)
        self.assertNotIn("release_manager", MODEL_AGENTS)
        self.assertNotIn("release_manager", CONTRACTS)
        self.assertFalse((CONFIG / "prompts" / "release_manager.md").exists())
        self.assertEqual(missing_agents("full"), set())
        self.assertEqual(missing_agents("full", e2e=False), set())

    def test_its_profile_cannot_write_or_run_anything(self):
        prof = load_permissions(CONFIG / "permissions.toml", load_models(CONFIG / "models.toml")).agents["release_manager"]
        self.assertFalse(prof.writes)
        self.assertEqual(prof.tools, ["Read"])

    def test_full_is_admitted_only_by_staffpanel_in_repos_toml_since_9_7(self):
        import tomllib
        for repo in tomllib.loads((CONFIG / "repos.toml").read_text(encoding="utf-8"))["repos"]:
            if repo.get("kind", "frontend") == "backend":                # Etapa 12: backend de solo lectura, nunca full
                self.assertNotIn("full", repo["modes"], repo["short"])
                continue
            self.assertIn("full", repo["modes"], repo["short"])          # 2026-11-25: los tres repos admiten full


if __name__ == "__main__":
    unittest.main()
