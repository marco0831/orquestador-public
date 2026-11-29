"""Mutaciones de 10a.2 (decidir gates desde la TUI). Uso: python scripts/mutate.py scripts/mutants/tui_10a2.py --strict

Cada una quita una defensa concreta; la prueba indicada debe fallar (DETECTADA).
  a. congelar DESPUÉS de decidir (un intento fallido no deja snapshot de lo que se vio)
  b. sin paso de confirmación (el prefijo correcto decide de inmediato)
  c. congelar sin consola real (antes de tocar la base)
  d. prefijo no validado en la pantalla (un prefijo incorrecto llega a la confirmación)
  e. RECHAZAR no exigido en la pantalla
  f. el campo acepta el pegado
  g. headless cuenta como consola real
  gp-d. decidir sin comparar el hash vivo con el de la fila (GATE-PLAN, punto d)
  gp-f. decidir con una función que no es gates_api.decide, desde gate_flow (GATE-PLAN, punto f)
"""
D = "src/orquestador/tui/decide.py"
T = "tests.test_tui_decide"

MUTS = [
    ("a_congelar_despues_de_decidir", D,
     "                freeze(conn, ctx.logs_dir, pres)\n"
     "                await decide_gate(saver, conn, pres.task_id, action, typed=typed, release_draft=flow.draft_for_gate,\n"
     "                                  tty_ok=ctx.console_ok(), user=ctx.user, fingerprint=fingerprint_fn(conn, ctx.rm))\n",
     "                await decide_gate(saver, conn, pres.task_id, action, typed=typed, release_draft=flow.draft_for_gate,\n"
     "                                  tty_ok=ctx.console_ok(), user=ctx.user, fingerprint=fingerprint_fn(conn, ctx.rm))\n"
     "                freeze(conn, ctx.logs_dir, pres)\n",
     [f"{T}.DecideFlowTests.test_a_wrong_prefix_is_refused_nothing_is_recorded_but_the_shown_text_is_frozen"]),
    ("b_sin_confirmacion", D,
     '        self.typed = typed\n        self.stage = "confirm"\n',
     '        self.typed = typed\n        self.stage = "confirm"\n        self._confirm()\n',
     [f"{T}.DecideScreenTests.test_a_valid_prefix_only_asks_for_confirmation_and_nothing_is_recorded_yet"]),
    ("c_congelar_sin_consola", D,
     "        if not ctx.console_ok():\n",
     "        if False:\n",
     [f"{T}.DecideFlowTests.test_without_a_real_console_nothing_is_frozen_and_nothing_is_recorded"]),
    ("d_prefijo_no_validado_en_pantalla", D,
     "            if typed != self.expected:\n",
     "            if False:\n",
     [f"{T}.DecideScreenTests.test_a_wrong_prefix_does_not_reach_the_confirmation"]),
    ("e_rechazar_no_exigido", D,
     "        elif typed != REJECT_WORD:\n",
     "        elif False:\n",
     [f"{T}.DecideScreenTests.test_reject_needs_the_exact_word"]),
    ("f_el_campo_acepta_el_pegado", D,
     "    def _on_paste(self, event: events.Paste) -> None:\n",
     "    def _unused_paste(self, event: events.Paste) -> None:\n",
     [f"{T}.DecideScreenTests.test_pasted_text_is_ignored_in_the_decision_field"]),
    ("g_headless_es_consola_real", D,
     "    return stdin_is_real_console() and not app.is_headless and not app.is_web\n",
     "    return stdin_is_real_console() and not app.is_web\n",
     [f"{T}.DecideScreenTests.test_decisions_are_disabled_in_headless_even_with_a_real_stdin"]),
    ("gp_d_decidir_sin_hash_vivo", "src/orquestador/gates_api.py",
     '    if info["row_hash"] != info["plan_hash"]:\n',
     "    if False:\n",
     [f"{T}.LiveRecomputeTests.test_a_plan_that_changed_after_the_gate_was_presented_is_refused_even_with_the_right_prefix"]),
    ("gp_f_decidir_sin_gates_api", "src/orquestador/gate_flow.py",
     "    return await decide(saver, conn, task_id, DECISION[action], tty_ok=tty_ok, user=user, typed_prefix=typed,\n"
     "                        release_draft=release_draft, fingerprint=fingerprint)\n",
     "    from .db import tasks as _T\n"
     '    gate = conn.execute("SELECT id FROM gates WHERE task_id=? ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()\n'
     "    _T.decide_gate(conn, gate[0], DECISION[action], user)\n"
     "    return {}\n",
     [f"{T}.OnlyGatesApiDecideTests.test_no_module_of_the_tui_or_gate_flow_writes_the_decision_directly",
     f"{T}.DecideFlowTests.test_a_wrong_prefix_is_refused_nothing_is_recorded_but_the_shown_text_is_frozen"]),
]
