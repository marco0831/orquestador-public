# PR (involveconnect-ng-candidato): `chore/test-fix` → `dev`

## Título
`chore(test): npm test ejecuta y termina solo (buildTarget esbuild) + excluir 6 specs con vi.mock relativo`

## Resumen
`npm test -- --watch=false` fallaba siempre en este repo con `pluginOptions.instrumentForCoverage is not a function`, así que **ninguna prueba unitaria se ejecutaba** (ni en local ni en CI). Este PR hace que el comando ejecute las pruebas, termine solo y salga con exit 0, y deja a la vista las pruebas que hoy no pueden ejecutarse.

## Causa raíz
El target `test` (`@angular/build:unit-test`) no define `buildTarget`, así que toma el predeterminado (`involveconnect-ng-candidato:build:development`), que es el builder de Native Federation (`@angular-architects/native-federation:build`); `unit-test` no lo soporta. El target `esbuild` (`@angular/build:application`) sí. Mismo diagnóstico y misma corrección que en `involvemetria-ng-admin`.

## Cambios
**Commit 1** — `fix(test): buildTarget esbuild en el target test y exclusión de 6 specs con vi.mock relativo`
- `angular.json`, target `test`: `"buildTarget": "involveconnect-ng-candidato:esbuild:production"` y `"exclude"` con los 6 specs de abajo.
- Se usa la configuración `production` y no `development` a propósito: `development` reemplaza `environment.ts` por la versión de desarrollo, que activa el orden «psicométricas antes de video» y rompe `apply-form.util.spec.ts`. Con `production` (o `dev-deploy`) esas pruebas pasan.

**Commit 2** — `test(postulacion): agregar getTabs al mock de la API en postulacion-open.spec.ts`
- `findLiveApplication` llama a `api.getTabs('COMPLETE'|'INCOMPLETE', …)` además de `api.list(…)`; el mock solo definía `list` (`TypeError: api.getTabs is not a function`). Se agrega `getTabs: vi.fn(async () => ({ ok: true as const, value: [] }))` a los dos mocks. Sin cambios de código de producción.

## Criterio y evidencia
- `npm test -- --watch=false`: **exit 0, termina solo (~10 s)**, 49 archivos y 307 pruebas en verde con ambos commits (con solo el commit 1: 305 en verde y las 2 de `postulacion-open` rojas, que arregla el commit 2).
- Antes de este PR: exit 1 en ~6 s, 0 pruebas ejecutadas.

## Deuda visible: 6 specs excluidos
Estos specs **no se ejecutan** (no se pueden cargar) hasta que se arreglen. Causa común: usan `vi.mock('<ruta relativa>')` y el sistema `unit-test` de Angular no lo soporta: *«The "vi.mock" and related methods are not supported for relative imports with the Angular unit-test system. Please use Angular TestBed for mocking dependencies.»*

| Spec | Qué mockea con `vi.mock` |
|---|---|
| `src/app/features/perfil/application/cv-persist-education.spec.ts` | `../../../core/validation` (`ValidationService`) |
| `src/app/features/perfil/application/perfil-item-validation.spec.ts` | `../../../core/validation` (`ValidationService`) |
| `src/app/features/perfil/application/social-url.spec.ts` | `../../../core/validation` (`ValidationService`) |
| `src/app/features/perfil/components/phone-verify-dialog/phone-verify.util.spec.ts` | `../../../../core/validation` (`formatInput`) |
| `src/app/features/postulacion/application/submitted-readout.util.spec.ts` | `../../../core/vacancy/vacancy.mapper` (`formatVacancySalary`) |
| `src/app/shared/media/video-capture-session.spec.ts` | `./video-recorder` (`pickRecorderMime`, `openCameraStream`, `attachMutedLivePreview`, `startRecorder`) |

**Arreglo sugerido (seguimiento, no en este PR):** sustituir cada `vi.mock` por inyección con `TestBed`:
- Para `ValidationService`: proveerlo con `{ provide: ValidationService, useClass: FakeValidationService }` en el `TestBed` (o instanciar el servicio real, que ya es puro).
- Para las funciones sueltas (`formatInput`, `formatVacancySalary`, `video-recorder`): pasarlas por parámetro o por un `InjectionToken` en el código bajo prueba, o probar con las implementaciones reales y datos de entrada controlados.
Al arreglar un spec, quitarlo de `exclude` en `angular.json`.

## Notas
- No cambia código de producción ni dependencias.
- Con este PR, `verify` del orquestador puede usar las pruebas unitarias de este repo (el orquestador comprueba `npm test` en `origin/dev` antes de cada tarea).
