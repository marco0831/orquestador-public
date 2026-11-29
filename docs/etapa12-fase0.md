# Etapa 12 — Fase 0: verificaciones de Gradle en los repos de backend (2026-11-28)

Método: clones temporales `git clone --local` de `involve-sb-core-starter` e `involve-candidate-sb-back` en el scratchpad, en
`origin/dev` del repo LOCAL (c3ee49d y 8359a23). [S] El `dev` local puede ir detrás de GitHub. No se tocaron los repos de `Backend/`
ni su `.git`. Comandos medidos con `scratchpad/f0run.py` (bash de Git, `--no-daemon`). Java 25.0.4 (Adoptium), Gradle 9.5.1.

## S12a — `./gradlew` o `gradlew.bat`
- [V] `./gradlew --version` funciona en Git Bash (el shell de la herramienta Bash de Claude Code en Windows). Patrón para permisos:
  `Bash(./gradlew compileJava)`, `Bash(./gradlew test)`.
- [V] `gradlew` está en Git con modo `100644` (sin bit de ejecución). En Windows no importa; en macOS/Linux daría
  «permission denied» → la generalización debe invocar `sh ./gradlew` o hacer `chmod +x` en el worktree.

## Hallazgo bloqueante del entorno — Gradle no arranca desde esta sesión de Claude Code
- [V] Desde la sesión de Claude Code (dentro y fuera del sandbox, con `gradlew` y `gradlew.bat`, con TEMP de ruta larga) TODO
  Gradle falla en 3–4 s con `IOException: Unable to establish loopback connection`, causa
  `SocketException: Invalid argument: connect` en `sun.nio.ch.UnixDomainSockets.connect0` (el `Pipe` interno de Java NIO).
- [V] El mismo comando en la consola del usuario y en la Terminal de la app funciona (`BUILD SUCCESSFUL`).
- [S] El proceso de Claude Code impide a sus hijos crear sockets AF_UNIX. Si `claude -p` lanzado por el orquestador hereda la misma
  restricción, el `backend_implementer` y el `backend_unit_tester` NO podrán correr `./gradlew`. **Pendiente de verificar** con una
  sonda `claude -p` lanzada desde el orquestador (como S11). Si falla: el orquestador corre el build y las pruebas (como hoy
  `npm run build`) y los agentes quedan sin `Bash`.

### S12e — sonda `claude -p` lanzado fuera de la app (como el orquestador)
- Script `scratchpad/s12e.ps1` en la Terminal (consola del usuario): `claude -p --model sonnet --setting-sources project --tools Bash
  --allowedTools "Bash(./gradlew --no-daemon help[ --stacktrace])"` en el clone de core-starter.
- [V] Corrida 1: el agente ejecutó el comando y Gradle respondió «Gradle could not start your build» (sin la causa; el prompt no la pedía).
- [V] Corrida 2 (con `--stacktrace`): `BUILD SUCCESSFUL in 5s`.
- Conclusión: fuera de la app el agente SÍ puede correr `./gradlew`; la restricción de sockets es de esta sesión de la app, no de
  `claude -p`. [S] La falla de la corrida 1 es intermitente y sin causa conocida → la evidencia autoritativa de build y pruebas debe
  correrla el orquestador (como `npm run build`), y el agente usa `./gradlew` solo para iterar.
- [V] `--max-budget-usd 0.30` no alcanza para una llamada mínima de sonnet con herramientas (corta antes de responder); con 1.00 sí.

## S12b — build en un clone desde `origin/dev`
- [V] Sin `~/.m2` el build de los servicios no resuelve `involve-sb-core-starter`. `./gradlew publishToMavenLocal -x test` en
  core-starter: exit 0 en 19 s (15 s con caché).
- [V] `involve-candidate-sb-back`: `./gradlew build -x test` exit 0 en 34 s (primera vez) y 12 s (segunda).
- Consecuencia: antes de cualquier tarea de backend, el orquestador debe asegurar core-starter publicado en mavenLocal (o fallar con
  un mensaje claro). Hoy no lo hace.

## S12c — ¿`./gradlew test` necesita BD/Docker?
- [V] `./gradlew test` en candidate: exit 0 en 37 s (15 s con caché). 483 pruebas, 0 fallas, **299 omitidas** (36 suites completas,
  todas `*IntegrationTest`/`*E2ETest`).
- [V] Las pruebas de integración usan Testcontainers con `disabledWithoutDocker = true`; Docker Desktop está instalado pero el motor
  no respondió (`docker info` vacío). [S] Por eso se omiten.
- Consecuencia: sin Docker, `./gradlew test` en verde solo cubre las pruebas unitarias. La evidencia de backend debe mostrar las
  omitidas y no puede tratarlas como verdes; la integración requiere Docker arriba.

## S12d — tiempos y `~/.gradle` compartido
- [V] Dos ejecuciones simultáneas (core-starter `publishToMavenLocal` y candidate `test`) con el mismo `~/.gradle`: ambas exit 0
  (15 s cada una), sin errores de bloqueo. Compatible con `max_concurrent_tasks = 2`.
- Tiempos de referencia: build en frío ~35 s, con caché ~12–15 s; test ~15–37 s (sin integración).

## Decisiones que esto pide (para el diseño de la Etapa 12)
1. S12e resuelta: los agentes pueden tener `Bash(./gradlew …)`, pero el build y las pruebas que cuentan los ejecuta el orquestador.
2. Paso del orquestador «core-starter en mavenLocal» (verificar o publicar) antes de tareas de backend.
3. Evidencia de pruebas de backend con el conteo de omitidas; `verify` con integración solo si Docker responde.
4. Portabilidad: `sh ./gradlew` o `chmod +x` por el modo `100644`.
