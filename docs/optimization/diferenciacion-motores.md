# Diferenciación de los seis motores de corte

Fecha: 2026-12-09 · Rama: `claude/project-thread-ckxvjc` · Base: `main` a51edad

## Por qué

En las demostraciones los motores parecían dar el mismo resultado, y era cierto.
Con las 200 entradas del paquete de auditoría (`auditoria-motores/entradas/A_5mm_m5_s3`,
resolución 5 mm, margen 5, separación 3) y los seis casos de demostración CP-01..06:

- **HF era idéntico a FF en el 100 % de los pedidos.** Su búsqueda de "bolsillos" exige una
  región totalmente cerrada; con el empaquetado de arriba a la izquierda casi nunca existe
  (0 bolsillos aceptados en 200 pedidos), así que siempre devolvía la jugada de FF.
- **BF coincidía con FF en el 74 %** y **M5 con WF en el 59 %**: todos tomaban la misma
  posición y la misma orientación (la primera que cabe) y solo podían diferir al elegir
  entre varias fuentes ya abiertas, cosa rara con 1–3 planchas.
- **En los casos CP-01..06, FF, BF, WF, HF y M5 producían exactamente la misma disposición**
  (solo M6 era distinto). Es lo que se ve en la presentación.
- Efecto lateral: como los ángulos se prueban 0°, 5°, 10°…, un rectángulo que no cabía a 0°
  quedaba inclinado a 85° en vez de girarse a 90°.

## Qué cambió en cada motor

La arquitectura no cambia: todos siguen usando el recorrido común `pack()` y la misma
interfaz `optimize()`/`EngineExecutionAdapter`. Lo nuevo es un modo opcional
`orientation_mode="quarter_turns"` en `domain/packing.py`: para cada fuente ofrece al
selector cada giro de 0/90/180/270 que quepa (en su posición canónica). Si ningún giro recto
cabe, usa el primer ángulo libre como FF. Los criterios de puntuación están en
`domain/placement_scores.py` (contacto con bordes/piezas y crecimiento del área usada).

| Motor | Antes | Ahora | Por qué así |
|---|---|---|---|
| FF | Primera fuente, primer ángulo, primera posición | **Sin cambios** | Es la referencia. |
| BF | Fuente con menos capacidad libre tras colocar | Esa misma regla de fuente y, dentro de ella, el giro con **más contacto** con bordes y piezas (perímetro de contacto) | "El hueco que mejor abraza la pieza": Best Fit en 2D. |
| WF | Fuente en uso con más capacidad libre; si no cabe, abre la siguiente | Igual, y dentro de la fuente el giro **más holgado** (menos contacto) | Contraparte exacta de BF; antes, con una sola plancha, repetía FF jugada a jugada. |
| HF | Bolsillos certificados sobre la jugada de FF (nunca se activaban) | **Regla de relleno**: entre fuentes en uso, el giro que menos agranda el área ya usada (0 = cae dentro de un hueco). Mantiene la búsqueda de bolsillos y la protección contra usar más planchas o colocar menos que FF | Hace lo que su nombre promete. `HoleFillingLimits(fill_rule=0)` conserva el comportamiento anterior. |
| M5 | Fuente que deja el mayor retazo rectangular, con la orientación de FF | Además **compara los giros** por el mayor retazo recuperable | Best Residual Fit también decide la orientación. |
| M6 | Beam Search ancho 2; al llegar al límite de tiempo o de memoria se detenía con un resultado parcial | **Política "anytime"**: pasado el 50 % de su tiempo, o si la frontera ya no cabe en el presupuesto de memoria, sigue con un solo nodo y 4 candidatos con la misma puntuación en vez de detenerse | Ya era diferencial; el problema era su costo. Sigue siendo búsqueda nativa: nunca completa con otro motor. `narrow_after_fraction=None` restaura lo anterior. |

## Similitud entre motores, antes y después (200 pedidos de la auditoría)

"Disposición idéntica" = mismas piezas, fuentes, posiciones y ángulos. "Métricas idénticas" =
mismas planchas, merma y retazos.

| Par | Disposición idéntica antes | Disposición idéntica después | Métricas idénticas antes | Métricas idénticas después |
|---|---|---|---|---|
| FF – BF | 74% | 16% | 81% | 17% |
| FF – WF | 28% | 10% | 32% | 12% |
| FF – HF | 100% | 10% | 100% | 12% |
| FF – M5 | 30% | 2% | 33% | 4% |
| FF – M6-BS | 4% | 4% | 6% | 6% |
| BF – WF | 25% | 16% | 31% | 22% |
| BF – HF | 74% | 12% | 81% | 18% |
| BF – M5 | 26% | 2% | 31% | 7% |
| BF – M6-BS | 4% | 4% | 6% | 6% |
| WF – HF | 28% | 11% | 32% | 16% |
| WF – M5 | 59% | 3% | 70% | 10% |
| WF – M6-BS | 4% | 4% | 6% | 6% |
| HF – M5 | 30% | 2% | 33% | 6% |
| HF – M6-BS | 4% | 14% | 6% | 16% |
| M5 – M6-BS | 4% | 2% | 6% | 5% |

Ningún par supera ahora el 22 % de métricas idénticas: **al menos el 78 % de los pedidos
muestran diferencias en cada par** (objetivo pedido: 70–80 %). El número de planchas sigue
siendo igual en ~90 % de los pares, y es lo esperable: lo fija sobre todo el área total de
las piezas, no la heurística.

| Disposiciones distintas entre los 6 motores | Pedidos antes | Pedidos después |
|---|---|---|
| 1 | 7 | 1 |
| 2 | 44 | 8 |
| 3 | 58 | 8 |
| 4 | 59 | 18 |
| 5 | 32 | 40 |
| 6 | 0 | 125 |

## Calidad y tiempo (mismos 200 pedidos)

| Motor | Planchas medias antes | después | Merma media m² antes | después | Rectángulos inclinados (no 90°) antes | después | Tiempo medio s antes | después |
|---|---|---|---|---|---|---|---|---|
| FF | 2.705 | 2.705 | 2.056 | 2.056 | 281 | 281 | 0.34 | 0.34 |
| BF | 2.705 | 2.660 | 2.064 | 1.740 | 283 | 7 | 0.41 | 0.42 |
| WF | 2.735 | 2.680 | 2.143 | 1.831 | 213 | 7 | 0.34 | 0.32 |
| HF | 2.705 | 2.665 | 2.056 | 1.692 | 281 | 20 | 0.39 | 0.60 |
| M5 | 2.725 | 2.715 | 2.083 | 1.905 | 212 | 2 | 0.36 | 0.31 |
| M6-BS | 2.660 | 2.660 | 1.615 | 1.615 | 10 | 10 | 0.66 | 0.66 |

Ningún motor empeora en planchas medias y todos los que cambiaron bajan la merma; los
rectángulos inclinados casi desaparecen. HF tarda más porque corre FF como referencia para
su protección. Las 800 disposiciones nuevas (BF, WF, HF, M5 × 200) pasaron el validador
geométrico continuo independiente de la auditoría (Shapely) sin ninguna violación.

A 1 mm (12 pedidos de la configuración B de la auditoría): BF, WF y M5 son más rápidos que
antes (1,8 / 1,5 / 1,8 s de media frente a 2,4 / 1,8 / 1,9 s) porque ya no prueban 72 ángulos
cuando 0° no cabe; HF sube de 2,0 a 3,2 s.

## Casos de demostración

| Caso | Disposiciones distintas antes | después | Merma mm² antes (FF/BF/WF/HF/M5/M6) | Merma mm² después (FF/BF/WF/HF/M5/M6) |
|---|---|---|---|---|
| EXP-SMALL-001 | 1 | 1 | 0 / 0 / 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 / 0 / 0 |
| EXP-MEDIUM-001 | 3 | 5 | 202 / 194 / 202 / 202 / 202 / 197 | 202 / 194 / 202 / 188 / 188 / 197 |
| EXP-COMPLEX-001 | 4 | 6 | 747 / 747 / 732 / 747 / 732 / 699 | 747 / 702 / 687 / 714 / 700 / 699 |
| CP-01 | 2 | 4 | 497919 / 497919 / 497919 / 497919 / 497919 / 379746 | 497919 / 497919 / 497919 / 499128 / 260328 / 379746 |
| CP-02 | 2 | 5 | 279492 / 279492 / 279492 / 279492 / 279492 / 363810 | 279492 / 363810 / 179028 / 363810 / 363810 / 363810 |
| CP-03 | 2 | 6 | 756100 / 756100 / 756100 / 756100 / 756100 / 517920 | 756100 / 739620 / 681954 / 697320 / 283392 / 517920 |
| CP-04 | 2 | 4 | 166753 / 166753 / 166753 / 166753 / 166753 / 238393 | 166753 / 238393 / 238393 / 238393 / 480775 / 238393 |
| CP-05 | 2 | 4 | 2011124 / 2011124 / 2011124 / 2011124 / 2011124 / 1511784 | 2011124 / 1511784 / 1511784 / 1511784 / 1457276 / 1511784 |
| CP-06 | 2 | 6 | 553307 / 553307 / 553307 / 553307 / 553307 / 358224 | 553307 / 549261 / 549261 / 550470 / 358224 / 358224 |

## Costo computacional de M6

| Caso | Antes | Después |
|---|---|---|
| Lote académico de 800 piezas (`scripts/benchmark_academic_800.py`) | COMPLETED, 100,0 s | COMPLETED, **68,0 s**, mismas 2 planchas y 32,207 % de aprovechamiento (se estrechó en la pieza 470) |
| 200 piezas grandes a 1 mm (`scripts/benchmark_load_engines.py`) | Se detiene por memoria con **81/200** colocadas | Se detiene por memoria con **160/200** |
| 800 piezas grandes a 1 mm (mismo script) | 85/800 | 159/800 |
| 200 pedidos de la auditoría | 0,66 s de media | igual (nunca llega al 50 % de su tiempo) |

Pendiente: en pedidos de piezas grandes a 1 mm con más de ~12 planchas, el presupuesto de
estado de 32 MiB sigue sin alcanzar ni para un nodo (cada plancha a 1 mm ocupa ~2 MB).
Resolverlo exige comprimir las planchas cerradas o subir ese presupuesto, y conviene medirlo
en el dyno antes de decidir. Los tiempos son de un contenedor de 4 núcleos, no del dyno.

## Lo que ve el usuario (API)

`diagnostic.statistics` de cada ejecución trae ahora, sin cambiar el contrato (ya admite
contadores con nombre):

| Contador | Significado |
|---|---|
| `layout_signature` | Huella de 28 bits de la disposición exacta. Dos motores con el mismo valor dieron el mismo corte. |
| `layout_rotated_units` | Piezas colocadas con giro distinto de 0°. |
| `layout_tilted_units` | Piezas con giro no múltiplo de 90°. |
| `layout_sources_used` / `layout_remnants_used` | Fuentes usadas y cuántas son retazos. |
| `narrowed_at_level`, `narrowed_by_time`, `narrowed_by_memory` (M6) | Si y dónde M6 pasó a un solo nodo. |

Las métricas que ya existían (aprovechamiento, merma, planchas, retazo recuperable,
`computation_time_ms`) no cambian. El frontend (PR aparte en `newglass-frontend`) muestra
"Misma disposición que …", el tiempo y las piezas giradas de cada motor.

## Pruebas

- 1 189 pruebas unitarias de optimización pasan (20 nuevas en
  `tests/unit/optimization/test_engine_differentiation.py`). Se actualizaron las que fijaban
  el comportamiento anterior: "HF = FF sin bolsillo" (ahora con `fill_rule=0`) y "BF inclina
  a 70°" (ahora BF gira a 90°, que es lo correcto).
- Resto de la suite con PostgreSQL 16 real: 1 728 pasan; 83 fallan **igual en `main` sin
  estos cambios** (mismos nombres; pasan si se corren aislados, así que dependen del orden
  de la suite). No los introduce este cambio.

## Fuera de este cambio (para el informe posterior)

Por decisión del equipo, el benchmark determinístico de error promedio y el notebook de Colab
que pidió el profesor quedan para el informe que se hará después de terminar el sistema. Un
borrador del script, el notebook y una primera corrida de 200 pedidos (antes y después) están
guardados en la carpeta del proyecto `informe-motores-pendiente/`, fuera del repositorio.

## Reproducir

Con el paquete de auditoría: `auditoria-motores/scripts/random_exp.py` (o cualquier
`EngineExecutionAdapter(m).execute(...)` sobre `entradas/A_5mm_m5_s3/R001..R200.json`).
Los motores son deterministas: las disposiciones y métricas se repiten exactamente.
