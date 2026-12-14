# Cambios del backend tras la auditoría y la retroalimentación del profesor (diciembre 2026)

Rama `claude/project-thread-o2c86w`. Se mantiene la arquitectura actual, un monolito modular
(presentation / application / domain / infrastructure) con FastAPI, SQLAlchemy, PostgreSQL y
Heroku `web` + `worker`. **Nada está fusionado ni aplicado en producción**: todo espera la revisión
del PR.

Fuera de este PR, porque los llevan otros hilos del proyecto:
- **Motores, error promedio y Colab**: hilo "Diferenciar los seis motores de corte".
- **Tipos de vidrio de QA en la base**: hilo "Limpiar tipos de vidrio indebidos".
- **Validaciones y mensajes del frontend, consumo de SSE y retiro de los botones "Actualizar"**:
  frontend, PR 27.

## 1. Resumen para decidir

| Tema | Antes | Después |
|---|---|---|
| Refresco de pedidos (profesor) | Cada pestaña consultaba `GET /api/orders` cada 15 s, aunque nada cambiara | El servidor **empuja** un evento solo cuando algo cambia (`GET /api/events`, Server-Sent Events) |
| Consultas por usuario y hora para el refresco | 960 sentencias SQL y unos 300 KB por pestaña (con 20 pedidos pendientes) | 8 sentencias de autenticación por hora y conexión, más 4 por cada cambio real |
| Trabajo bloqueado (P0, comparación 89) | `RECOVERY_BLOCKED` para siempre: plaza, pedidos y stock retenidos | Liberación auditada (CLI y ruta de administrador) y automática a los 10 min si el dueño desapareció |
| Base caída o pool agotado | Error 500 tras 30 s | 503 con `Retry-After: 5` tras 5 s y un mensaje claro |
| Validación en el backend (profesor) | Medidas absurdas y valores fuera de rango llegaban a la base (500) | 422 con un mensaje claro, y CHECK en la base para DNI, RUC y teléfono |
| Sesiones | Un token robado seguía vivo 8 h aunque se cambiara la contraseña | Cambiar la contraseña, desactivar la cuenta o usar "cerrar todas las sesiones" invalida los tokens |

## 2. Cambios, motivo y riesgo que mitigan

### 2.1 Notificaciones del servidor en lugar del sondeo de 15 s (profesor, NG-18)

| Cambio | Por qué | Riesgo que mitiga |
|---|---|---|
| `GET /api/events` (`app/modules/events/`): `text/event-stream` con Bearer; eventos `pedido`, `comparacion` (solo al dueño) e `inventario`, filtrados por permisos; `retry: 5000`, `: ping` cada 20 s y cierre al vencer el token o a los 15 min | El profesor pidió notificaciones push: el navegador abre una conexión y escucha, en vez de usar `setInterval` | Agotar de nuevo la cuota gratuita de Supabase (acceso bloqueado hasta el 27/11) |
| Tabla `eventos_sistema` y disparadores en `pedidos`, `optimizaciones`, `planchas` y `retazos` con `pg_notify` | Los disparadores cubren **todas** las rutas de escritura, incluido el worker, sin repetir código en cada caso de uso. Se entregan al confirmar la transacción, así que un cambio revertido no se anuncia | Eventos perdidos o falsos, y un frontend desincronizado |
| Una sola fuente por proceso: `LISTEN newglass_eventos` en una conexión dedicada. Si el pooler no entrega notificaciones (se detecta con una notificación de prueba), se pasa a sondear la bandeja cada 5 s, solo mientras haya conexiones abiertas | En modo LISTEN no hay consultas periódicas. En modo sondeo, el costo no crece con el número de usuarios | Que el canal nuevo vuelva a generar carga por usuario |
| La autenticación del stream abre y cierra su propia sesión antes de transmitir | Una conexión SSE abierta no debe retener una conexión del pool (tamaño 5) | Pool agotado con pocas pestañas abiertas |
| Límite de 5 streams por usuario y 200 por proceso (429 con `Retry-After`); un cliente lento recibe `resync` en vez de acumular eventos | Para acotar la memoria | Agotamiento de memoria por clientes lentos o abusivos |
| Editar un pedido actualiza su fila, y el disparador emite `actualizado` | Antes, editar solo reemplazaba piezas y la fila del pedido no cambiaba | El frontend no se enteraba de una edición |

**Medición** (`tests/api/orders/test_polling_cost.py`, PostgreSQL real, 20 pedidos pendientes):

| | Sentencias SQL | Bytes de respuesta |
|---|---|---|
| Una consulta `GET /api/orders?estado=PENDIENTE` (con autenticación) | 4 | 1.258 |
| **Antes**: sondeo cada 15 s, por pestaña y hora | **960** | **~302 KB** |
| Con ETag/304 (también en este PR, por si se mantiene un sondeo de respaldo) | 960 | 0 de cuerpo |
| **Después (SSE)**: por conexión y hora (autenticación al conectar y reconexión cada 15 min) | **8** | solo eventos de ~80 bytes |
| Después: por cada cambio real de un pedido | 4 (el frontend recarga la lista una vez) | 1 lista |
| Fuente de eventos en modo LISTEN, por proceso web | 1 al arrancar y 0 periódicas | — |
| Fuente en modo de respaldo (sondeo de la bandeja), por proceso web | 720 por hora, compartidas por todos los usuarios y solo con alguien conectado | — |

Con 3 usuarios y 2 pestañas cada uno, el refresco pasa de unas **5.760 sentencias por hora** a
**48 más 4 por cambio** en modo LISTEN. El sondeo de 15 s también reconstruía la lista completa
en cada consulta.

### 2.2 Validación en el backend (profesor: "el backend acepta valores extremos")

| Cambio | Por qué | Riesgo |
|---|---|---|
| Piezas: ancho, alto, diámetro o caja del polígono ≤ 4000 mm, que es el límite real del optimizador (`INTERNAL_MAX_DIMENSION_MM`); espesor ≤ 999,9; ≤ 500 líneas; ≤ 128 vértices | Antes se aceptaban medidas de 10⁹ mm, que se guardaban y luego ninguna optimización podía cortar | Pedidos imposibles de optimizar y errores 500 |
| Se mantienen 1..500 unidades por línea y 500 por pedido (`MAX_ORDER_UNITS`), con prueba nueva | El profesor fijó el máximo razonable en 500 piezas | La captura con 2,5·10²³ piezas |
| Planchas y retazos: medida ≤ 99.999.999,99 con 2 decimales, espesor ≤ 999,9 con 1 decimal, cantidad ≤ 2.147.483.647 | Son los límites de las columnas `NUMERIC(10,2)`, `NUMERIC(4,1)` e `INTEGER` | Un valor fuera de rango producía un 500 en lugar de un 422 |
| Clientes: nombre y búsqueda ≤ 150; en la base, `CHECK ... NOT VALID` para DNI de 8 dígitos, RUC de 11 y teléfono de 9 | La API ya validaba DNI, RUC y teléfono; ahora la base también lo exige, aunque alguien escriba sin pasar por la API | Las capturas del profesor ("fdfdffrefffef", "bfdbdbg") |

`NOT VALID` aplica la regla a las filas nuevas o editadas sin bloquear la migración por datos de
prueba antiguos.

### 2.3 Base de datos y disponibilidad

| ID | Cambio | Riesgo |
|---|---|---|
| NG-08 | `pool_timeout` 5 s (`DB_POOL_TIMEOUT`) y `pool_recycle` 1800 s (`DB_POOL_RECYCLE`) | Esperas de 30 s y conexiones cerradas por Supavisor |
| NG-08 | Pool agotado, base caída o un 500 causado por una conexión perdida responden **503 + `Retry-After: 5`**, con un mensaje genérico y sin texto del driver | Errores 500 confusos y fuga de host o usuario en los mensajes |
| NG-21 | Una base remota sin `sslmode`, o con `disable`, `allow` o `prefer`, usa `sslmode=require` (desde 2026-12-14 se eleva con un aviso en el log en vez de impedir el arranque). `DB_REQUIRE_TLS_VERIFY_FULL=1` exige `verify-full` | Credenciales en texto plano |
| NG-20 | 16 índices sobre claves foráneas y 2 parciales del camino del worker | Escaneos completos en las uniones y los `DELETE ... CASCADE` |
| NG-09 | RLS activado en todas las tablas de `public` y privilegios de `anon` y `authenticated` revocados | Acceso directo con la clave pública de Supabase |
| — | `Procfile`: fase `release: python -m alembic upgrade head` | Desplegar código nuevo sobre un esquema viejo |

### 2.4 Worker y trabajos bloqueados

| ID | Cambio | Riesgo |
|---|---|---|
| **NG-06 (P0)** | `release_blocked`: libera un trabajo `RECOVERY_BLOCKED` con motivo obligatorio y fila en `auditoria_operaciones`. Exige al menos 60 s sin heartbeat, nunca libera un dueño vivo en el mismo host y conserva los resultados completos. Las ejecuciones sin terminar quedan `WORKER_STOPPED` y los pedidos vuelven a `PENDIENTE` u `OPTIMIZADO`. Se usa por CLI (`python -m app.modules.optimization.release_blocked`) o por la ruta `POST /api/optimization/admin/comparisons/{id}/release-blocked` (permiso nuevo `optimization.supervise`, solo Administrador) | Plaza, pedidos y protecciones de stock retenidos para siempre (comparación 89) |
| NG-06 | Liberación automática a los 600 s (`NEWGLASS_RECOVERY_AUTO_RELEASE_SECONDS`; 0 la desactiva) cuando el dueño estaba en otro dyno. La seguridad la garantiza el fencing por token y generación: un dueño antiguo no puede escribir | El bloqueo vuelve tras cada reinicio de dyno |
| NG-07 | Si la base bloqueó el trabajo durante una caída, el propio dueño vivo lo cierra con su mismo token y generación | El worker nunca vuelve a reclamar trabajo |
| NG-11 | `GET /api/optimization/admin/jobs` muestra la cola, los trabajos en curso y los bloqueados, y `release-orders` libera pedidos de otro usuario con motivo | El administrador no veía ni podía resolver trabajos ajenos |
| NG-18 | Worker ocioso: espera exponencial de 0,25 a 2 s (`NEWGLASS_WORKER_IDLE_MAX_SECONDS`) y heartbeat cada 1 s | El 98 % de las sentencias medidas venía del bucle del worker. En reposo hace unas 8 veces menos consultas |
| NG-19 | Margen de heartbeat configurable (`NEWGLASS_WORKER_HEARTBEAT_GRACE_SECONDS`, **0 por defecto**, igual que antes) | Queda desactivado hasta validarlo en la fase de pruebas de caídas, porque cambia el contrato que cubren `test_comparison_v2_http_restart` |

### 2.5 Seguridad y cuentas

| ID | Cambio | Riesgo |
|---|---|---|
| NG-22 | `usuarios.sesion_version` y claim `sv` en el token. Cambiar la contraseña o desactivar la cuenta invalida los tokens. Nueva ruta `POST /api/auth/logout-all` | Token robado vivo durante 8 h |
| NG-23 | Crear o asignar Administradores exige `users.admins`; nunca se retira al último Administrador activo | Escalada de privilegios y quedarse sin administrador |
| NG-10 | `TRUSTED_PROXY_HOPS=1` en Heroku: la IP del límite de intentos sale del `X-Forwarded-For` que añade el router, no de lo que envía el cliente | Bloquear a todos tras 5 fallos de cualquiera, o evadir el bloqueo |
| NG-24 | El login verifica un hash bcrypt fijo aunque la cuenta no exista | Enumerar usuarios por el tiempo de respuesta |
| NG-43 | Aviso si `SECRET_KEY` tiene menos de 32 bytes; tokens con `iat` | Firma débil |
| — | Cabecera HSTS | Degradación a HTTP |
| NG-59 | Editar la cantidad o el estado de una plancha o un retazo deja `AJUSTE_CANTIDAD` o `AJUSTE_ESTADO` en el historial | Cambios de stock sin rastro |

## 3. Pruebas ejecutadas

Suites como en CI, en procesos separados para las sensibles a recursos, con PostgreSQL 16 temporal:

| Suite | Resultado |
|---|---|
| `tests/unit` + `tests/api` (sin las de optimización, que en CI corren aparte) | 2.951 pasan |
| `tests/api/optimization/*` (un proceso por archivo) | Todas pasan |
| `tests/integration` (general) | Pasan, salvo `test_coordination_acl_migration`: usa el privilegio `MAINTAIN` de PostgreSQL 17 y el entorno local es 16. Con ese privilegio quitado localmente, también pasa. Sin relación con estos cambios |
| `test_comparison_queue_v2`, `test_comparison_v2_http_restart`, `test_distributed_progress` y `test_comparison_supervision_v2` | Todas pasan |
| Nuevas | Liberación P0 de punta a punta con worker real (SIGKILL, auditoría, fencing y siguiente trabajo); SSE (contrato, permisos, dueño, 401, 429 y resync); disparadores y LISTEN/sondeo en PostgreSQL real; CHECK de clientes; límites de pedidos e inventario; IP real; revocación de sesiones; 503 |

## 4. Despliegue (requiere tu aprobación; nada de esto se ha hecho)

1. Fusionar el PR. El `release` de Heroku aplica la migración `s3ops01a001` antes de arrancar los dynos.
2. Variables (todas tienen un valor por defecto seguro): `TRUSTED_PROXY_HOPS` (el Procfile pone 1),
   `NEWGLASS_EVENTS_MODE` (`listen` por defecto; usa `poll` si `DATABASE_URL` apunta al pooler en
   modo transacción, puerto 6543), `NEWGLASS_EVENTS_POLL_SECONDS` (5),
   `NEWGLASS_RECOVERY_AUTO_RELEASE_SECONDS` (600) y `DB_POOL_TIMEOUT` (5).
3. **Comparación 89** (acción en producción; solo con tu visto bueno):
   `heroku run python -m app.modules.optimization.release_blocked --comparison 89 --operator "<nombre>" --reason "<motivo>"`
   muestra la simulación. Con `--yes` se aplica y queda auditada.
4. Frontend: el PR 27 consume `/api/events` y quita los botones "Actualizar". Si la ruta no existe,
   el frontend vuelve a un sondeo de respaldo cada 60 s.

## 5. Siguiente fase: pruebas

Con esto, la base, el worker y la API quedan listos para la fase de pruebas acordada: dos usuarios
a la vez sobre los mismos pedidos, caída del backend y de la base (incluido activar NG-19), smoke,
E2E, caja negra y caja blanca, y métricas de calidad.
