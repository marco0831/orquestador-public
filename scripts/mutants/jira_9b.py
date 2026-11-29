"""Mutaciones de la Etapa 9b (Jira, solo lectura). Uso: python scripts/mutate.py scripts/mutants/jira_9b.py --strict

  1. el guard admite PUT en la ruta de búsqueda
  2. el guard no revisa las claves del cuerpo de búsqueda
  3. el guard admite cualquier ruta bajo /issue/
  4. el guard no rechaza query strings
  5. el cliente no pasa por el guard
  6. no se neutralizan las arrobas
  7. no se sanea el texto (secretos, etiquetas del sistema)
  8. la confirmación tecleada no se exige
  9. no se exige consola real
 10. no se rechaza una clave repetida antes de tocar la red
 11. la tarea se crea ya lanzada (no pendiente)
 12. `env_secrets` no incluye el token
 13. el aviso ntfy se envía aunque no haya nuevos
 14. un seen.json corrupto se trata como vacío (contaría de más)
 15. el valor por defecto de --comments deja de ser 0
 16. el requerimiento de más de 8000 caracteres no falla
 17. el inbox no verifica la identidad (/myself) antes de leer
 18. take no verifica la identidad antes de leer el ticket
"""
G = "src/orquestador/jira/guard.py"
C = "src/orquestador/jira/client.py"
TX = "src/orquestador/jira/text.py"
TK = "src/orquestador/jira/take.py"
IN = "src/orquestador/jira/inbox.py"
RQ = "src/orquestador/jira/requirement.py"
CLI = "src/orquestador/cli.py"
GT = "tests.test_jira_guard.GuardTests"
CT = "tests.test_jira_client.ClientTests"
XT = "tests.test_jira_text.TextTests"
KT = "tests.test_jira_take.TakeTests"
IT = "tests.test_jira_client.InboxTests"
QT = "tests.test_jira_text.RequirementTests"

MUTS = [
    ("1_guard_admite_put_en_busqueda", G,
     '        if method == "POST" and path == "/search/jql":', '        if method in ("POST", "PUT") and path == "/search/jql":',
     [f"{GT}.test_el_post_de_busqueda_no_admite_otros_metodos"]),
    ("2_guard_no_revisa_claves_del_cuerpo", G,
     "        extra = set(body) - SEARCH_BODY_KEYS", "        extra = set()",
     [f"{GT}.test_cuerpo_de_busqueda_solo_con_claves_permitidas"]),
    ("3_guard_admite_cualquier_ruta_issue", G,
     "            if ISSUE.fullmatch(path):", '            if path.startswith("/issue/"):',
     [f"{GT}.test_rutas_no_listadas"]),
    ("4_guard_admite_query_string", G,
     '        if "?" in path or "#" in path or "\\n" in path or "\\r" in path:', '        if "\\n" in path or "\\r" in path:',
     [f"{GT}.test_query_string_y_control_bloqueados"]),
    ("5_cliente_sin_guard", C,
     "        self._guard.check(method, path, body)", "        None",
     [f"{CT}.test_el_cliente_no_envia_nada_que_el_guard_rechace"]),
    ("6_sin_neutralizar_arrobas", TX,
     '    return text.replace("@", "＠")', "    return text",
     [f"{XT}.test_menciones_neutralizadas"]),
    ("7_sin_sanear", TX,
     "    out, _ = sanitize_text(text, 10 ** 6, secrets)", "    out, _ = text, None",
     [f"{XT}.test_secretos_redactados_y_etiquetas_del_sistema_neutralizadas"]),
    ("8_sin_confirmacion_tecleada", TK,
     '    if confirm(f"Teclea la clave {draft.key} para confirmar: ").strip() != draft.key:', "    if False:",
     [f"{KT}.test_commit_con_clave_mal_tecleada_no_crea_nada"]),
    ("9_sin_consola_real", TK,
     "    if not tty_ok:", "    if False:",
     [f"{KT}.test_commit_sin_consola_real_no_crea_nada"]),
    ("10_clave_repetida_no_se_rechaza", TK,
     "    if T.get_meta(conn, key) is not None:", "    if False:",
     [f"{KT}.test_clave_repetida_se_rechaza_tras_crear_y_antes_de_red", f"{KT}.test_tarea_sin_requerimiento_tambien_bloquea_antes_de_red"]),
    ("11_tarea_lanzada_al_crear", TK,
     "        T.create_task(conn, draft.key, draft.repo, draft.title, mode=draft.mode, requirement_sha256=sha, jira_key=draft.key)",
     '        T.create_task(conn, draft.key, draft.repo, draft.title, mode=draft.mode, requirement_sha256=sha, jira_key=draft.key)\n'
     '        T.set_status(conn, draft.key, "running")',
     [f"{KT}.test_commit_correcto_crea_tarea_con_id_y_jira_key"]),
    ("12_env_secrets_vacio", TK,
     "    return sensitive_env_values(env)", "    return []",
     [f"{KT}.test_env_secrets_incluye_el_token"]),
    ("13_aviso_sin_nuevos", IN,
     "    if new and notifier is not None:", "    if notifier is not None:",
     [f"{IT}.test_segunda_consulta_sin_nuevos_no_avisa"]),
    ("14_seen_corrupto_es_vacio", IN,
     '        raise JiraError(f"{path.name} no es legible ({type(e).__name__}): se detiene para no contar tickets nuevos de más") from e',
     "        return set()",
     [f"{IT}.test_seen_corrupto_se_detiene_sin_avisar"]),
    ("15_comments_por_defecto_distinto_de_cero", CLI,
     '    jt.add_argument("--comments", type=int, default=0,', '    jt.add_argument("--comments", type=int, default=5,',
     ["tests.test_jira_take.TakeTests.test_parser_de_la_cli"]),
    ("16_requerimiento_sin_limite", RQ,
     "    if len(text) > MAX_REQUIREMENT_CHARS:", "    if False:",
     [f"{QT}.test_mas_de_8000_falla_cerrado_y_dice_cuanto_sobra"]),
    ("17_inbox_sin_verificar_identidad", IN,
     "    client.verify_identity(cfg.site.email)                # antes de leer nada: un token anónimo daría «0 tickets» sin error",
     "    None",
     [f"{IT}.test_respuesta_anonima_no_es_cero_tickets", f"{IT}.test_otra_cuenta_no_verificada"]),
    ("18_take_sin_verificar_identidad", TK,
     "    client.verify_identity(cfg.site.email)                # antes de leer el ticket",
     "    None",
     [f"{KT}.test_identidad_no_verificada_no_lee_el_ticket"]),
]
