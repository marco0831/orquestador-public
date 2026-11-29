"""Mutaciones del fail-closed de GATE-CIERRE (la huella es obligatoria). Uso: python scripts/mutate.py scripts/mutants/cierre_10a3b.py --strict

  1. el default de `allow_no_fingerprint` vuelve a permitir decidir sin huella
  2. se quita la negativa cuando no hay huella (la rama fail-closed)
"""
GA = "src/orquestador/gates_api.py"
T = "tests.test_gate_fingerprint.CierreDecisionTests"

MUTS = [
    ("1_default_permite_sin_huella", GA, "                 allow_no_fingerprint: bool = False) -> dict:", "                 allow_no_fingerprint: bool = True) -> dict:",
     [f"{T}.test_cierre_cannot_be_approved_without_a_fingerprint_function_by_default", f"{T}.test_no_module_of_src_passes_the_legacy_flag"]),
    ("2_sin_la_rama_fail_closed", GA, "        elif not allow_no_fingerprint:", "        elif False:",
     [f"{T}.test_cierre_cannot_be_approved_without_a_fingerprint_function_by_default"]),
]
