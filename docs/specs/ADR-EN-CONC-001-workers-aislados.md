# Dos comparaciones V2 con workers aislados

Staging v34 usa una plaza global y un solo worker Basic. El piloto anterior de dos plazas sigue disponible para laboratorios con una slice compartida. El nuevo perfil `isolated-worker-v1` conserva dos presupuestos separados y exige acreditación Linux para cada uno.

## Propiedad y operación

- Cada worker ejecuta los seis motores en secuencia. Cada servicio atiende una plaza fija, 1 o 2, y tiene como máximo un cálculo activo. La fila 2 de `optimization_worker_slots` indica el perfil. Su JSON usa una forma explícita distinta de la acreditación de laboratorio. La columna y las restricciones actuales admiten el nuevo valor, así que el cambio carece de migración SQL.
- La misma transacción de reclamación mantiene el candado de cola, filtra la primera comparación elegible y conserva `UNIQUE(slot)`, la FK de plazas y la exclusión GiST de FF/V1. La admisión V2, idempotencia, paquetes IPC, progreso, confirmación y protección de stock usan los mecanismos existentes. El perfil exige V2 exclusivo y una activación con cero trabajos activos, bloqueados, en espera o sin propiedad acreditada.
- El heartbeat PostgreSQL, el token y la generación que cercan la publicación de resultados se conservan. Si el worker desaparece y otro namespace carece de prueba de fin de sus descendientes, el intento sigue `RECOVERY_BLOCKED` con su plaza y protección de inventario. La otra plaza puede seguir. La pérdida del heartbeat o reiniciar un dyno jamás constituyen por sí solos una prueba de cierre.
- Cada servicio valida cgroup v2 dedicado, límite duro de RAM, swap cero, cuota CPU de un núcleo, límite de tareas y contadores OOM. Conserva los límites actuales de supervisor (280 MiB), dirección virtual del motor (128 MiB) y RSS agregado (448 MiB) dentro del contorno de 512 MiB. Un bloqueo de kernel en el inode del cgroup impide inscribir ambos workers en el mismo presupuesto. Los ancestros con límites visibles deben poder sostener dos presupuestos. El servicio pausa admisión al 80 % y solicita el cierre de su propio trabajo al 90 % o ante pérdida de acreditación durante la supervisión.
- Dos workers abren hasta cuatro conexiones. Con el pool web actual (5 y 2 de overflow) el máximo presupuestado de aplicación es 11, más conexiones operativas y otros clientes. Se usa Session Pooler con `verify-full` por conexión remota.

## Alternativas de infraestructura

| Formación | Cómputo mensual máximo | Diferencia frente a v34 |
|---|---:|---:|
| Web Basic + worker Basic actual | US$14 | US$0 |
| Web Basic + worker Basic + workeraux Basic | US$21 | US$7 |
| Web Standard-1X + dos worker Standard-1X | US$75 | US$61 |
| Web Standard-1X + dos worker Standard-2X | US$125 | US$111 |

Un solo worker Basic de 512 MiB carece de capacidad para sostener dos presupuestos RSS de 448 MiB y el margen operativo requerido. Un solo dyno para dos workers requiere dos cgroups independientes delegables o el perfil de slice compartida acreditada, además de RAM y CPU suficientes. El laboratorio de slice existente exige al menos 1.536 MiB y dos núcleos de cuota. La opción Basic con dos tipos de proceso distintos evita mezclar tiers y mantiene un dyno por tipo. Las tarifas de cómputo continuo se prorratean y excluyen add-ons e impuestos. [Heroku Pricing](https://www.heroku.com/pricing/) · [Dyno scaling limits](https://devcenter.heroku.com/articles/dyno-scaling-and-process-limits) · [Dyno sizes](https://devcenter.heroku.com/articles/dyno-sizes)

## Puertas para Staging

1. Con autorización de gasto y ventana, acreditar un cgroup propio y todos sus contadores en un proceso del mismo runtime y formación que los workers. Ejecutar `IsolatedWorker.discover(1)` con los límites del Procfile. El diagnóstico Basic de v34 carecía de contadores legibles. La cuota comercial y la memoria de `/proc/meminfo` carecen de evidencia del presupuesto del contenedor. Si el runtime resulta inadecuado, conservar una plaza o llevar los workers a una plataforma Linux con cgroups verificables.
2. Verificar el proyecto `bd-pruebas-ng`, esquema `s2conc01b400`, política V2 exclusiva, TLS y slug. Poner `newglass-api-staging` en mantenimiento, pausar escritores externos, drenar la cola y luego detener los procesos anteriores. Confirmar cero trabajos activos, pendientes o bloqueados y generar un respaldo consistente de `public` con SHA-256 y verificación de lectura. Desplegar el commit exacto por fast-forward a `refs/heads/master` del remoto Heroku exclusivo de Staging.
3. Preparar `NEWGLASS_ISOLATED_WORKERS=1`. Para Basic, la formación prevista es `web=1:basic worker=1:basic workeraux=1:basic`. Para Standard-1X es `web=1:standard-1x worker=2:standard-1x workeraux=0`. El Procfile asigna a `worker.1` la plaza 1. `worker.2` o `workeraux.1` ocupan la 2 según la formación elegida. Con el router cerrado y los workers detenidos, el operador debe adaptar el activador protegido de Staging para verificar aplicación, slug, proyecto, revisión, respaldo vigente y ventana de mantenimiento antes de llamar `configure_isolated_capacity(tx, enabled=True)` dentro de su unidad de trabajo PostgreSQL. El CLI general mantiene su restricción de loopback. Usar el procedimiento transaccional de capacidad y mantener el piloto V2 exclusivo.
4. Iniciar los workers, confirmar que ambos acreditan sus límites, verificar lecturas de cola y ejecutar muestras sintéticas con dos Operarios. Comprobar completitud, solapamiento, reconexión, cancelación sin consumo, RSS por dyno y registros de R14/R15 del proveedor. Mantener cerrada la admisión pública hasta superar las comprobaciones. Escalar los tamaños por separado según las mediciones del runtime real.
5. Para volver a una plaza, cerrar admisión y verificar drenaje, cerrar workers y ejecutar `configure_isolated_capacity(tx, enabled=False)`. Si no puede acreditarse el cierre, el comando se niega y conserva la plaza y las reservas. Una vez eliminada la plaza 2, volver a la formación de un web y un worker, retirar la variable introducida para el modo aislado si se vuelve al modo anterior, verificar TLS, salud y cola, y reabrir. En esa configuración también se puede recuperar el slug anterior acreditado si falla el candidato. El historial de jobs, intentos, eventos y resultados no se reescribe.

## Reproducción local

En Linux con systemd de usuario, PostgreSQL 17 desechable y las dependencias existentes, ejecutar `NEWGLASS_TEST_ISOLATED_WORKERS=1 python -m pytest -s tests/integration/optimization/test_isolated_workers.py tests/unit/optimization/test_isolated_worker.py`. Configurar `NEWGLASS_TEST_PG_BIN` con los binarios de la versión 17. Las pruebas crean dos cgroups con 512 MiB, una CPU y 96 tareas cada uno. Usar los presupuestos del Procfile para reproducir el perfil Staging. Las mediciones cubren pedidos sintéticos de 20, 40, 100, 200 y 300 piezas con dos tipos de rectángulo y un triángulo, raster de 5 mm y planchas compartidas de 600 × 450 mm. El reloj monotónico registra la ejecución nativa de FF fuera de las esperas del instrumento de prueba. La prueba de concurrencia comprueba además que la suma de CPU de ambos FF exceda el tiempo de pared entre el primer inicio y el último cierre.

## Evidencia del laboratorio

PostgreSQL 17.12 y WSL2, con dos sesiones autenticadas de Operario. Cada fila corresponde a dos pedidos iguales en tamaño y a una corrida por configuración. Las 120 ejecuciones de motor de la matriz completaron todas las piezas. Las simulaciones conservaron existencias y movimientos.

| Piezas por pedido | Lote 1 plaza (s) | Lote 2 plazas (s) | Comparaciones solapadas (s) | FF nativo solapado (s) | RSS por worker (MiB) | RSS agregado (MiB) | CPU por cgroup (s) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 20 | 13,45 | 8,22 | 6,06 | 0,000 | 127,3 / 127,2 | 250,3 | 5,0 / 5,0 |
| 40 | 17,95 | 11,95 | 8,72 | 0,000 | 185,7 / 129,2 | 311,2 | 7,7 / 7,6 |
| 100 | 28,35 | 19,92 | 16,96 | 0,000 | 136,5 / 136,3 | 272,5 | 15,3 / 15,3 |
| 200 | 64,93 | 38,29 | 35,27 | 0,703 | 148,7 / 149,4 | 298,0 | 33,9 / 33,9 |
| 300 | 86,67 | 39,07 | 36,84 | 1,258 | 160,9 / 160,5 | 320,2 | 37,1 / 37,2 |

Los picos fueron 127,3 MiB de memoria contabilizada por un cgroup y 320,2 MiB de RSS agregado muestreado de procesos. El RSS puede contabilizar páginas compartidas en varios procesos. PostgreSQL atendió hasta dos conexiones de worker con una plaza y cuatro con dos plazas. Los contadores OOM y OOM kill quedaron en cero. R14/R15 y la capacidad efectiva de cómputo de Heroku se verifican en la ventana autorizada. El resultado caracteriza el lote y el raster ensayados.
