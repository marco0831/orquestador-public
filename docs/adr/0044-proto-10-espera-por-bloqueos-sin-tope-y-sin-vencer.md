+++
number = 44
title = "proto.10: espera por bloqueos sin tope y sin vencer mientras el holder siga vivo"
status = "proposed"
date = "2026-12-03"
supersedes = []
evidence = ["config/scheduler.py", "config/scheduler.toml", "src/orquestador/locks.py", "src/orquestador/graph/production.py", "tests/test_locks_wait_policy.py"]
body_sha256 = "7f75956f32705ae9996b425460b3db15999310e751e25ac67ea58a735360beb9"
+++
## Contexto
Cuando varias subtareas del prototipo corren en paralelo y tocan los mismos archivos (p. ej. `proyecto/ESTADO.md`,
`proyecto/spec/observaciones-v1.1.md`), se encadenan por los bloqueos de archivos (`FileLockManager`). Si la tarea que
bloquea tarda o queda esperando a una persona, las demas vencian el tope `[locks] max_wait_minutes = 60` y caian en
HUMAN-INTERVENTION sin haber hecho nada (paso 3 veces en la tanda 1 de los hitos 6 y 7). El tope tiene sentido para no
esperar para siempre a un holder MUERTO, no a uno que sigue vivo.

## Decision
Se anade a `[locks]` de `scheduler.toml` (y a `config/scheduler.py::LocksSection`):
1. `max_wait_minutes = 0` ahora es valido y significa SIN TOPE (espera infinita); `max_wait_s` devuelve `math.inf`. Un
   valor negativo sigue siendo invalido.
2. `wait_while_holder_active` (bool): cuando esta activo, la espera NO vence mientras TODAS las tareas que retienen los
   bloqueos en conflicto sigan vivas (estado no terminal); solo vence (pasado el tope) si algun holder ya murio o quedo
   en estado terminal. El default en CODIGO es `false` (comportamiento viejo: tope duro), para no cambiar en silencio una
   garantia de seguridad ni romper instalaciones existentes; se ACTIVA explicitamente en `config/scheduler.toml`
   (`wait_while_holder_active = true`), que es la configuracion de este orquestador.

## Consecuencias
- Con la opcion activa (la de este repo), una subtarea que espera a una hermana viva ya no cae en HUMAN-INTERVENTION por
  tiempo: espera a que la hermana termine y libere. Si la hermana queda atascada esperando a una persona, se puede
  cancelar con `orq tasks cancel` (proto.8), lo que libera sus bloqueos.
- El default apagado mantiene el comportamiento anterior para quien no lo configure.
- `test_locks_wait_policy` cubre la nueva semantica; los tests del mecanismo de tope siguen con el default apagado.
