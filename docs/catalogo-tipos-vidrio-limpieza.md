# Tipos de vidrio indebidos en staging: origen y corrección

Fecha de la revisión: 9 de diciembre de 2026.
Base revisada: Supabase `bd-pruebas-ng` (la que usa el API de staging en Heroku). Solo lectura durante el análisis.

## 1. Qué apareció de más

El catálogo correcto es el de **SP-005**, cargado por la migración `1c8754481a08` (TA-013): **6 tipos y 28 combinaciones tipo-espesor**.

| Tipo | Espesores (mm) |
|---|---|
| Incoloro | 3, 4, 5.5, 6, 8, 10, 12 |
| Bronce | 4, 5.5, 6, 8, 10 |
| Gris | 4, 5.5, 6, 8, 10 |
| Catedral | 3, 3.5, 5 |
| Reflejante | 4, 5.5, 6, 8 |
| Espejo | 2, 3, 4, 6 |

Los seis tipos (ids 1 a 6) están completos y activos en la base. Además hay **36 tipos que no pertenecen al catálogo**. De ellos, 18 siguen activos y por eso salen en el formulario de pedidos, por ejemplo `QA corte 1126060626-adaptive`, el que aparece en la captura del profesor.

| Ids | Nombre | Activos | Planchas | Pedidos | Creados |
|---|---|---|---|---|---|
| 7 a 14 | `QA corte <MMDDhhmmss>-fixed/adaptive` y `QA almacén …` | 8 de 8 | 28 | 96 (todos `PENDIENTE`) | 26/11/2026, 05:47 a 06:07 UTC |
| 15 a 32 | `F2B-SYN-<hash>-<caso>-<espesor>` ("Stock de aceptación de Fase 2B") | 0 de 18 | 18 | 27 en total entre ambas filas F2B | 08/12/2026, 03:11 a 03:29 UTC |
| 33 a 42 | `F2B-SYN-<hash>-<caso>-<espesor>` | 10 de 10 | 10 | (incluidos arriba) | 08/12/2026, misma ventana |

Ningún pedido mezcla piezas de un tipo de prueba con piezas del catálogo. Los usuarios y clientes de esos pedidos también son de prueba: `Operario QA Autoscaling …`, `Prueba sintética Aceptación NewGlass`, y clientes `QA autoscaling …` y `F2B-SYN-…`.

## 2. De dónde vino

No sale de ningún seed, migración ni constante del código. Ninguna rama de los tres repositorios contiene esos nombres. Los datos los escribieron **corridas de prueba ejecutadas contra la base de staging**:

1. **Laboratorio de autoscaling (26/11).** Fueron cuatro corridas, dos `fixed` y dos `adaptive`, que corresponden a `scripts/autoscale_*`, `scripts/locust_newglass.py` y `tests/integration/optimization/test_autoscale_lab.py`. Entraron al repositorio con el **PR #25 del backend** ("Fase 2B · Infraestructura histórica", merge del 07/12). Cada corrida creó un tipo "corte" y otro "almacén", con sus operarios, clientes, planchas y 12 o 36 pedidos.
2. **Aceptación sintética de la Fase 2B (08/12).** Se ejecutó justo después de los merges de los PR #24 y #25 del backend y del PR #25 del frontend. El PR #25 describe "una ventana de aceptación restringida a … pedidos sintéticos autorizados". Cada caso creó su propio tipo `F2B-SYN-…`. Las corridas posteriores dejaron 10 de esos tipos activos.

El API no tiene forma de desactivar ni borrar un tipo de vidrio: solo existen `POST` y `GET /api/inventory/tipos-vidrio`. Por eso nadie pudo limpiarlos desde la aplicación.

## 3. Qué se corrigió

Se añadió `scripts/limpiar_catalogo_pruebas.py`, con pruebas en `tests/unit/test_limpiar_catalogo_pruebas.py`:

- Por defecto es **dry-run**: muestra cada tipo, su origen, y sus planchas, retazos y pedidos.
- Comprueba que el catálogo SP-005 esté completo y activo.
- Con `--aplicar --informe archivo.json` **desactiva** (`estado = false`) los tipos de prueba y sus planchas y retazos activos, en una sola transacción. **No borra nada.** El formulario de pedidos ya filtra los tipos inactivos, y el optimizador ya no ofrece ese stock.
- Con `--revertir archivo.json` deja todo exactamente como estaba.
- Solo toca nombres que siguen los patrones de prueba (`QA …`, `F2B-SYN-…`). Un tipo fuera del catálogo con otro nombre solo se informa, salvo que se pase `--incluir-otros`.

```bash
python -m scripts.limpiar_catalogo_pruebas                              # revisar
python -m scripts.limpiar_catalogo_pruebas --aplicar --informe limpieza.json
python -m scripts.limpiar_catalogo_pruebas --revertir limpieza.json     # deshacer
```

Efecto esperado en staging: 18 tipos y 38 planchas pasan a inactivos. Quedan 6 tipos visibles.

## 4. Qué se decidió no tocar

- **No se borró ningún dato.** Los 123 pedidos de prueba, sus piezas, optimizaciones y movimientos se conservan como evidencia de las pruebas de los compañeros. Borrarlos es irreversible y queda a decisión del equipo.
- **No se añadió una migración.** Una migración que desactive "todo lo que no sea SP-005" también afectaría tipos legítimos que el negocio cree más adelante. El hilo de backend y base de datos tiene además una migración en curso (`s3ops01a001`).
- **No se cerró el catálogo en el API.** `POST /tipos-vidrio` sigue abierto para `inventory.manage`. Cerrarlo es una decisión de producto, que se recomienda abajo.
- **No se revirtió ningún merge.** Los cambios ajenos se listan en la sección 5 para que el equipo decida.

## 5. Otros cambios de esos merges, ajenos al alcance del curso

| PR | Cambio | Efecto | Recomendación |
|---|---|---|---|
| backend #24 | Puerta de admisión del optimizador cerrada por defecto (`NEWGLASS_OPTIMIZATION_ADMISSIONS`) | Si la variable no vale `open`, el optimizador responde 503 | Confirmar el valor en Heroku |
| backend #24 | Se recortaron `scripts/run_security_audit_zap.py` (-260 líneas), `scripts/test_ta_qa_009_safety.py` (-56) y los reportes ZAP (-1.000 líneas) | La evidencia de TA-QA-009 y OWASP ZAP cambió respecto de lo presentado el 03/12 | Verificar que el informe técnico cite la versión vigente |
| backend #25 | Controlador de autoscaling para Heroku, Locust, Grafana, Prometheus y workers Standard-2X (`Procfile` con `worker` y `workeraux`) | Infraestructura de pago (presupuesto de US$125 a US$269/mes según `docs/observability`) que no está en los documentos iniciales | Mantener desactivado; no ejecutar contra staging sin acuerdo del equipo |
| backend #25 | Ventana de "aceptación sintética" que crea datos en staging | Origen de los tipos `F2B-SYN-…` | Ejecutar esas aceptaciones en una base desechable |
| frontend #25 | `scripts/run_ta_qa_005_real.mjs` pasó de 439 a 27 líneas, y `ci.yml` perdió 25 líneas | La evidencia de usabilidad TA-QA-005 se ejecuta de otra forma | Verificar que el CI siga corriendo lo que exige TA-QA-005 |

## 6. Recomendaciones para que no vuelva a pasar

1. Las corridas de carga, autoscaling y aceptación deben usar una base desechable, como ya hacen `scripts/isolated_qa.py` y `tests/integration/postgres_support.py`, y nunca la de staging que usa el profesor.
2. Valorar un endpoint `PATCH /api/inventory/tipos-vidrio/{id}` para activar o desactivar tipos desde la aplicación, o cerrar el catálogo a SP-005.
3. Antes de una demo, ejecutar `python -m scripts.limpiar_catalogo_pruebas` en dry-run: si lista tipos activos fuera del catálogo, hay datos de prueba a la vista.

## 7. Observaciones del profesor (02/12) y dónde se atienden

| Observación | Dónde se atiende |
|---|---|
| DNI/RUC y campos numéricos del cliente aceptan letras | Hilo "Completar validaciones del frontend" (PR #27 del frontend). Las reglas del backend ya existen desde el PR #23 |
| Límite superior de cantidad (se aceptó 2.5e23) | Mismo hilo. El backend limita a 500 desde el PR #23 |
| Ubicación del botón Cancelar | Mismo hilo |
| Quitar "Actualizar resultado" y usar notificaciones push o SSE | Hilos de frontend y de backend y base de datos (contrato `GET /api/events`) |
| Prueba computacional de los seis motores, con 100 a 200 pedidos y error promedio | Hilo "Diferenciar los seis motores de corte" |
| Tipos de vidrio que no corresponden | Este documento |
