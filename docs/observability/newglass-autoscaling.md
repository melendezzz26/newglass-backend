# Escalamiento automático y observabilidad de NewGlass

Staging v36 ejecuta un web Standard-1X y dos workers Standard-2X con dos plazas. Esta rama amplía el registro para capacidad variable y se valida en PostgreSQL 17 desechable. La revisión `s2conc01a500` queda pendiente de autorización remota. El proceso de control permanece fuera de la formación y no arranca desde el Procfile.

## Control y presupuesto

Un solo controlador obtiene un candado de sesión de PostgreSQL y registra planes y eventos antes de llamar a la API. El gestor usa el Session Pooler con TLS `verify-full` y un socket dedicado sin transacción larga durante llamadas HTTPS. Verifica el UUID, nombre, tier y cantidades autorizadas de NewGlass Staging. La actualización de formación fija una cantidad absoluta y solo cambia un eje por decisión. Si la respuesta se pierde, primero concilia la cantidad observada. Reintenta como máximo tres veces con pausa y conserva el plan cuando ya no puede verificarlo. Un cambio externo de formación o una recuperación bloqueada impiden nuevas decisiones. La falta de señales HTTP frescas suspende las decisiones sobre web.

Para aumentar workers, la nueva plaza empieza en drenaje, aunque el proceso ya puede arrancar. Se habilita cuando la formación observada y el registro de salud de PostgreSQL acreditan el worker nuevo. La reducción drena todas las plazas mientras Heroku decide qué proceso retirar. La cola acepta nuevas solicitudes dentro de sus límites y las comparaciones activas continúan. El cambio de formación requiere cero procesos con trabajo o cierre ambiguo. El controlador elimina las plazas sobrantes únicamente después de observar la formación estable. Las reservas y el fencing de cada trabajo se conservan. Se evitan dos controladores independientes porque Heroku documenta que su autoscaling web nativo puede desactivarse por una carrera con escaladores externos. [Autoscaling de Heroku](https://devcenter.heroku.com/articles/autoscaling)

| Formación mensual continua | Cómputo | Presupuesto de conexiones de aplicación y control |
|---|---:|---:|
| 1 web + 1 worker | US$75 | 11 |
| 1 web + 2 workers fijos de Staging | US$125 | 13 |
| 2 web + 2 workers | US$150 | 20 |
| 2 web + 4 workers | US$250 | 24 |

Se presupuestan 7 conexiones por web, 2 por worker y 2 de control y observación en el piloto. El valor real debe reconciliarse con los límites de Supabase y los clientes externos antes de ejecutar. La facturación por segundo significa que la capacidad pico no equivale al consumo mensual. El límite predeterminado de US$125 impide ejecutar el rango completo. [Tarifas de Heroku](https://devcenter.heroku.com/articles/usage-and-billing)

## Señales y límites del ensayo

- Web usa un archivo local actualizado de manera atómica, con muestras observadas de los últimos diez segundos. Evalúa p95 de 400 ms, al menos 5 solicitudes/s, 20 muestras y opcionalmente utilización mayor de 80 %. El error de servidor o transporte debe quedar debajo de 20 % para escalar. La muestra se descarta tras 45 segundos. Una lectura de un archivo de métricas conserva el origen del dato. El piloto puede alimentarlo desde Locust, pero en servicio continuo debe provenir de tráfico observado del router o de un colector que represente a los usuarios reales.
- Workers usan espera, antigüedad, actividad, disponibilidad y duración media de intentos cerrados. Propuesta inicial de ascenso con dos en cola, una espera de 20 s o trabajo estimado atrasado, tras tres muestras y con todos los workers activos. Descenso tras diez minutos de calma y espera mínima de dos minutos entre cambios.
- Criterio de piloto para negocio. Cada lote completa los seis motores en jobs cerrados, mantiene integridad y stock, reduce la mediana de espera al menos 20 % respecto a la formación fija de igual carga y conserva p95 HTTP de almacén bajo 500 ms y 5xx debajo de 1 %. Registrar siempre tamaño de muestra, desviaciones, p99, tiempos de arranque y R14/R15. Los umbrales acelerados del smoke local solo sirven para demostrar las transiciones.
- Detener carga por anomalías de integridad, presupuesto de conexiones alcanzado, errores repetidos o cierre ambiguo. Locust usa un umbral configurado de 5xx o errores de transporte tras acumular 20 muestras. Puede detenerse además después de tres mediciones de p95 sobre el límite configurado, cada una con al menos 50 muestras. La aprobación del titular de Staging y los límites de la plataforma siguen vigentes para experimentos remotos. [Guía de carga](https://devcenter.heroku.com/articles/load-testing-guidelines)

## Locust reproducible

Instalar `requirements-autoscale-lab.txt` en el entorno QA junto a las dependencias existentes del backend. Usar PostgreSQL 17 desechable. Para el smoke mixto con dos corridas, provisionar `NEWGLASS_TEST_PG_BIN`, `NEWGLASS_TEST_AUTOSCALE_LOAD=1` y `NG_AUTOSCALE_ARTIFACTS` fuera de Git y ejecutar:

```bash
python -m pytest -q -s tests/unit/test_autoscale_policy.py tests/integration/optimization/test_autoscale_lab.py
```

El harness crea sesiones distintas y usa Uvicorn, PostgreSQL y motores reales. El adaptador de formación inicia y detiene esos procesos de laboratorio. El resultado local mide arranque de procesos Linux. Las corridas reciben las mismas cantidades, geometrías y duración de carga. La comparación preserva tiempos separados de admisión HTTP, espera, cómputo y cierre. La rampa mixta usa 2, 5 y 10 usuarios. Los escenarios dedicados comprueban un pico de 4 Operarios y la rampa de Almaceneros 2, 5, 10 y 20. La prueba de estrés opcional `NEWGLASS_TEST_AUTOSCALE_HIGH=1` arranca con 20 Almaceneros y prueba objetivos de 50 y 100 con un corte de 5 % de errores de servidor o p95 sostenido de 800 ms. Para extrapolar resultados, repetir cada esquema con más de una semilla.

Para escenarios independientes, seleccionar `Operario` o `Almacenero` al final de la orden. En el escenario mixto omitir ese filtro. En cada nivel, `NG_LOAD_FIXTURES` debe apuntar a un archivo privado (modo 0600) con `target`, `disposable` y un usuario y recurso sintético exclusivo por sesión. Los pedidos se preparan antes de la prueba. Una etapa puede tener menos usuarios que el total de fixtures. El controlador y el generador de carga tienen aprobaciones remotas independientes.

```bash
export NG_LOAD_STEPS=2,5,10,20,50,100
export NG_LOAD_STAGE_SECONDS=60
export NG_LOAD_SPAWN_RATE=5
export NG_LOAD_DRAIN_SECONDS=180
export NG_LOAD_TELEMETRY=/ruta/qa/locust.json
python -m locust -f scripts/locust_newglass.py --headless --host http://127.0.0.1:8063 Operario
```

Para picos usar por ejemplo `NG_LOAD_STEPS=5,20` con `NG_LOAD_SPAWN_RATE=20`. Para verificar descenso conservar la etapa sin usuarios al final. El CSV guarda códigos de estado, duración, rol y alias de ruta sin cookies, contraseñas ni datos comerciales. Las simulaciones liberan pedidos por la API. Las confirmaciones de stock compartido se verifican por separado en PostgreSQL desechable. [Locust](https://docs.locust.io/en/stable/configuration.html)

## Prometheus y Grafana

Iniciar dos exportadores antes de las corridas. Prometheus toma los puntos reales de cada archivo y los etiqueta por experimento. La utilidad de imagen utiliza las series crudas de ambos experimentos.

```bash
python -m scripts.autoscale_observability serve /ruta/qa/artifacts --run fixed --port 9167
python -m scripts.autoscale_observability serve /ruta/qa/artifacts --run adaptive --port 9168
prometheus --config.file=docs/observability/prometheus-autoscaling.yml
python -m scripts.autoscale_observability chart /ruta/qa/artifacts
python -m scripts.autoscale_observability compare /ruta/qa/artifacts
```

Importar `newglass-autoscaling.grafana.json` y seleccionar la fuente Prometheus. Web y workers representan procesos arriba y se distinguen de la formación deseada. El gráfico de errores usa R14, R15 y reinicios solo cuando el colector entrega sus contadores observados. En remoto, completar la fuente `dynos` con registros del Log Drain y eventos de Heroku, corroborar la formación por API y distinguir CPU Linux en núcleos de la carga de dyno del proveedor. La ruta del exportador escucha solo en loopback. [Prometheus](https://prometheus.io/docs/prometheus/latest/getting_started/) · [Heroku runtime metrics](https://devcenter.heroku.com/articles/log-runtime-metrics)

Para visualizar el ensayo ya ejecutado, generar `fixed.openmetrics` y `adaptive.openmetrics` con `python -m scripts.autoscale_observability replay /ruta/qa/artifacts --run fixed` y la variante `--run adaptive`. Importar cada archivo con `promtool tsdb create-blocks-from openmetrics archivo.openmetrics /ruta/tsdb-qa-vacía` antes de arrancar un Prometheus aislado sobre ese directorio. En Grafana seleccionar el intervalo UTC registrado en las cronologías. El uso de una TSDB aparte evita solapar muestras de la cabeza activa. [Importación histórica de Prometheus](https://prometheus.io/docs/prometheus/latest/storage/#backfilling-from-openmetrics-format)

El colector `scripts.autoscale_heroku_telemetry` consume la salida de `heroku logs --tail --app newglass-api-staging`. Requiere dos rutas privadas, `--http-samples` y `--dyno-metrics`, que se pasan al controlador con `--samples` y `--dyno-runtime-json`. La salida del colector conserva solo estadísticas y tiempos. El p95 del router usa `connect + service`, mientras Locust mide tiempo HTTP de extremo a extremo agrupado por rol. El RSS y la carga aparecen cuando Heroku ya emite `log-runtime-metrics`. Para el piloto con Locust, usar el JSON de Locust en `--samples` y el del colector en `--dyno-runtime-json`.

Grafana local es suficiente para el laboratorio. Grafana Cloud Free anuncia hasta 10.000 series activas con 14 días de retención y Pro desde US$19/mes más uso. Hosted Graphite integra Log Drains de Heroku y su plan inicial publicado cuesta hasta US$19/mes por 250 series en la tabla vigente del Marketplace. Presupuesto máximo de cómputo más monitoreo inicial de pago, US$269/mes antes de consumo variable, impuestos y otros servicios. No se contrató ningún complemento. [Grafana Cloud](https://grafana.com/pricing/) · [Hosted Graphite](https://elements.heroku.com/addons/hostedgraphite)

## Puerta para el ensayo remoto

Con la autorización de capacidad, verificar respaldo y cerrar admisiones. Drenar comparaciones y aplicar `s2conc01a500` durante la ventana, porque la revisión cambia restricciones GiST y necesita un candado de esquema. Desplegar el candidato de esta rama y volver a acreditar la formación fija, los registros de salud de cada plaza y las lecturas de recursos. Arrancar el controlador externo primero con `--inspect` y `--samples` sobre un archivo de telemetría observado. El token Heroku y la URL del Session Pooler se suministran por variables privadas a ese proceso. Cuando se autorice la mutación, `--apply-heroku-staging` y la variable de habilitación explícita permiten aplicar los límites aprobados. Los argumentos del CLI gobiernan presupuesto, conexiones, mínimos, máximos, cooldown y umbrales.

Conservar una copia de la cronología fija antes de pasar a adaptativa. Si falta evidencia, suspender el controlador, reconciliar la formación observada y completar el drenaje sin cerrar procesos activos. Volver a dos workers fijos solo tras retirar plazas sobrantes y acreditar que el estado de control carece de planes pendientes. La reversión de esquema requiere este mismo cierre. Las cuentas y datos del piloto pertenecen exclusivamente a staging.

## Resultado de laboratorio

Con la rampa mixta 2, 5 y 10, la formación adaptativa llegó a dos procesos web y dos workers antes de regresar a uno de cada tipo. Cada perfil cerró cinco trabajos con inventario de las simulaciones intacto. La espera mediana fue 0,57 s fija y 0,39 s adaptativa. El p95 de almacén fue 50,6 ms y 21,5 ms. El mayor tiempo total bajó de 23,95 s a 16,72 s y la mediana total subió de 8,78 s a 9,54 s. Por tanto, el piloto debe evaluar tanto cola como tiempo de extremo a extremo.

Cuatro Operarios y una rampa gradual de veinte Almaceneros completaron sus escenarios separados. Los ensayos de altas simultáneas de veinte Almaceneros detuvieron ambos perfiles por p95 sostenido sobre 800 ms, antes de alcanzar 50 o 100. El perfil adaptativo no confirmó un cambio de formación antes del corte. La prueba local de la plaza 4 verificó exclusión GiST, recuperación tras respuesta perdida y bloqueo de reducción con trabajo activo.
