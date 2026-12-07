# Dos workers Standard-2X en Staging

La formación objetivo es `web=1:standard-1x worker=2:standard-2x`. Heroku impide mezclar Basic y Standard. El presupuesto mensual continuo de cómputo es US$125. La aplicación sigue usando PostgreSQL para la cola y el registro de las plazas 1 y 2.

## Presupuesto del worker

`NEWGLASS_BOUNDED_DYNO_WORKERS=1` selecciona el perfil `bounded-process-worker-v1`. Cada dyno tiene una plaza según su identidad `worker.1` o `worker.2`. Para otros entornos se conserva la configuración existente. El operador acredita el tamaño del dyno mediante la formación de Heroku antes de activar el perfil.

- El lanzador reduce el límite duro de direcciones virtuales de cada proceso heredero a 256 MiB y el de tareas por UID a un máximo de 128. Usa un solo CPU de la afinidad disponible y limita el paralelismo interno de bibliotecas numéricas antes de importarlas. El motor mantiene su límite individual de 128 MiB, los plazos de cálculo y el control de descendientes de V2.
- El camino de ejecución de V2 permite un supervisor, un motor a la vez y un único `resource_tracker`. Bajo esa topología la suma conservadora de los espacios virtuales es 768 MiB. El margen restante del presupuesto nominal de 1 GiB queda para gastos del dyno y del kernel. El guard comprueba la identidad, afinidad de hilos, límites de cada PID y la topología observable. Los cálculos pausados por una discrepancia solo liberan su plaza tras comprobar el cierre.
- El presupuesto de 448 MiB del supervisor sigue siendo un umbral por RSS muestreado. Los límites de direcciones virtuales son exigibles por el kernel por proceso. La suma presupuestada depende de la topología de procesos del servicio. La cuota de CPU compartida de Heroku puede introducir variabilidad aunque cada worker tenga una afinidad acotada.
- Se mantienen TLS, sesiones por propietario, fencing, heartbeats, exclusión GiST y confirmación transaccional. El perfil de plaza se almacena en el campo JSON existente y carece de migración SQL.

## Puertas de despliegue

1. Confirmar el slug, proyecto, esquema y perfil V2 exclusivo. Cerrar el router en mantenimiento, drenar sin cancelar trabajos, detener el worker anterior y generar un respaldo verificado del esquema de aplicación.
2. Desplegar el SHA exacto y configurar el web Standard-1X y una instancia worker Standard-2X. Comprobar el arranque con los límites aplicados, TLS y salud. Habilitar localmente la plaza 2 mediante la unidad de trabajo existente en una transacción, usando el activador protegido para Staging.
3. Subir la formación a dos workers y esperar sus muestras diferenciadas. Enviar dos pedidos sintéticos mediante sesiones independientes. Exigir avance de CPU de los dos motores identificados en períodos superpuestos, seis resultados por comparación, cierre, privacidad y ausencia de consumo. Probar cancelación por separado y cotejar los eventos de recurso. Reabrir el router al terminar.
4. Si falla una puerta, cerrar admisiones, esperar el cierre de todos los procesos y retirar la plaza 2 solo con la cola drenada y sin propiedad ambigua. Reducir a un worker o recuperar el slug y la formación Basic anteriores una vez retirada la plaza 2. Los resultados y reservas históricos se conservan.

## Diseño del autoscaler

Un controlador independiente leerá la cantidad de trabajos `WAITING` elegibles y la edad del más antiguo según el reloj de PostgreSQL. Propuesta inicial: subir de 1 a 2 si hay al menos dos solicitudes esperando o la más antigua supera 20 segundos durante tres muestras consecutivas. Bajar de 2 a 1 con la cola vacía durante diez minutos y una espera mínima de dos minutos entre cambios. Registrar decisiones en modo observación antes de conceder acceso de escritura.

Cada decisión tendrá un identificador, una generación y un estado duradero en PostgreSQL. Un único controlador reclama la decisión mediante candado de transacción. Tras consultar la formación real, ajusta exclusivamente la cantidad de `worker` en la API del UUID acreditado de Staging. Si la respuesta es incierta, consulta la formación y reconcilia el estado antes de volver a emitir un cambio. La credencial de la API se mantiene fuera de web y workers, acotada a Staging.

Para reducir capacidad, el controlador marca el drenaje en la misma transacción que coordina la reclamación. Los workers terminan los trabajos activos y siguen acreditando su cierre. Si Heroku no garantiza cuál dyno retira, se drenan ambos manteniendo la admisión a cola. Solo con cierre acreditado, cero plazas activas o bloqueadas y un presupuesto válido se envía la reducción a un worker. La operación se pospone ante trabajo bloqueado, pérdida de PostgreSQL, formación no esperada o reconciliación pendiente. Después se reanuda la reclamación en la plaza disponible. El autoscaler carece de ejecución automática durante esta entrega.
