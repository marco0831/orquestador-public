"""Mutaciones de la sección 4.2 de docs/etapa10a3-plan.md (GATE-CIERRE con huella). Uso: python scripts/mutate.py scripts/mutants/cierre_10a3.py --strict

  1. no recalcular la huella viva dentro de la transacción (se compara la fijada consigo misma)
  2. comparar solo la base (ignora árbol y harness)
  3. árbol = HEAD^{tree}: no ve los cambios sin confirmar (en vez de `add -A` con índice temporal)
  4. la ruta del log entra en el harness (la huella cambiaría con ORQUESTADOR_HOME)
  5. UPDATE permitido sobre gate_fingerprints (se quita el trigger de la migración v8)
  6. aprobar con huella distinta mostrando solo un aviso
  7. calcular la huella solo en la presentación y no al decidir
"""
GF = "src/orquestador/gate_fingerprint.py"
GA = "src/orquestador/gates_api.py"
MG = "src/orquestador/db/migrations.py"
T_TREE = "tests.test_gate_fingerprint"

MUTS = [
    ("1_comparar_fijada_consigo_misma", GA,
     "        live = fingerprint(task_id, vals)\n",
     "        live = dict(fixed)\n",
     [f"{T_TREE}.CierreDecisionTests.test_a_tree_change_after_opening_is_refused_and_nothing_is_recorded"]),
    ("2_solo_la_base", GF,
     "    return [k for k in FIELDS if fixed[k] != live[k]]\n",
     "    return [k for k in FIELDS[:1] if fixed[k] != live[k]]\n",
     [f"{T_TREE}.CierreDecisionTests.test_a_tree_change_after_opening_is_refused_and_nothing_is_recorded"]),
    ("3_arbol_HEAD_tree", GF,
     '    tree = rm.would_commit_tree(Worktree(meta.repo_short, path, meta.branch, ""))\n',
     '    tree = rm.guard.out(["rev-parse", "HEAD^{tree}"], path).strip()\n',
     [f"{T_TREE}.RealTreeTests.test_a_tracked_change_moves_the_tree_and_reverting_restores_it"]),
    ("4_log_en_el_harness", GF,
     '    out: dict = {"ok": d.get("ok"), "exit_code": d.get("exit_code")}\n',
     '    out: dict = {"ok": d.get("ok"), "exit_code": d.get("exit_code"), "log": d.get("log")}\n',
     [f"{T_TREE}.HarnessCanonicalTests.test_log_paths_times_run_ids_and_cost_do_not_change_the_hash"]),
    ("5_update_permitido", MG,
     "    \"\"\"CREATE TRIGGER gate_fingerprints_no_update BEFORE UPDATE ON gate_fingerprints\n"
     "BEGIN SELECT RAISE(ABORT, 'gate_fingerprints es inmutable: no se actualiza'); END\"\"\",\n",
     '    "SELECT 1",\n',
     [f"{T_TREE}.FingerprintStoreTests.test_update_and_delete_are_refused_on_a_migrated_database"]),
    ("6_aviso_sin_bloqueo", GA,
     '        if moved:\n            raise GateError("cambió "',
     '        if moved:\n            _ = GateError("cambió "',
     [f"{T_TREE}.CierreDecisionTests.test_a_tree_change_after_opening_is_refused_and_nothing_is_recorded"]),
    ("7_solo_en_presentacion", GA,
     '    if decision == "approved" and info["gate"] == "GATE-CIERRE" and fingerprint is not None:\n',
     "    if False:\n",
     [f"{T_TREE}.CierreDecisionTests.test_a_tree_change_after_opening_is_refused_and_nothing_is_recorded"]),
]
