# Recuperar el staging (Heroku + Supabase)

Guía corta para volver a levantar la API después de que se apagaran los workers o se cambiara
la base. El detalle de la auditoría del 2026-12-14 está en la carpeta del proyecto.

## 1. Diagnóstico en un comando

```bash
heroku run python -m scripts.diagnostico_despliegue -a <app>
```

Solo lee. Muestra `OK`, `AVISO` o `FALLA` para: `DATABASE_URL` (driver, host directo de Supabase
que Heroku no alcanza por IPv6, pooler en modo transacción), TLS, `SECRET_KEY`, `CORS_ORIGINS`
(debe incluir `https://melendezzz26.github.io`), `NEWGLASS_OPTIMIZATION_ADMISSIONS`, conexión,
migraciones, roles y Administrador, configuración de corte vigente y señal del worker.
No imprime contraseñas ni el texto de error del driver.

## 2. Variables mínimas en Heroku

| Variable | Valor |
|---|---|
| `DATABASE_URL` | Cadena del **Session pooler** de Supabase (`*.pooler.supabase.com:5432`). Acepta `postgres://`, `postgresql://` o `postgresql+psycopg://`. |
| `SECRET_KEY` | 32 bytes o más (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `CORS_ORIGINS` | `https://melendezzz26.github.io` |
| `NEWGLASS_OPTIMIZATION_ADMISSIONS` | `open` para que se puedan lanzar optimizaciones |

Si se quiere el perfil acotado (`NEWGLASS_BOUNDED_DYNO_WORKERS=1`), `DATABASE_URL` debe terminar en
`?sslmode=verify-full&sslrootcert=certs/prod-ca-2021.crt`. Con un solo worker Basic no hace falta:
quitar esa variable.

## 3. Formación

La base de staging tiene `optimization_worker_policy.pilot = true`: las comparaciones V2 (las que usa
el frontend publicado, `VITE_OPTIMIZATION_MODE=distributed-v2`) **solo** las ejecuta el proceso
`worker`. Sin un dyno `worker`, los pedidos quedan en cola para siempre.

Formación mínima: `heroku ps:type web=basic worker=basic` y `heroku ps:scale web=1 worker=1`
(unos US$14 al mes; la formación documentada de 1 Standard-1X + 2 Standard-2X cuesta US$125).

## 4. Base nueva

Con la `DATABASE_URL` nueva configurada, el despliegue ejecuta `alembic upgrade head` en la fase
`release`. Después, una sola vez:

```bash
heroku run python seed.py -a <app>
heroku run python -m scripts.create_first_admin -a <app>
heroku run "python seed.py --optimization-demo --responsable <usuario>" -a <app>
```

Una base nueva nace con `pilot = false`. Con eso la API rechaza las comparaciones V2 (las que usa el
frontend publicado) y el dyno `worker` se cae al arrancar con "El servicio separado de comparación V2
aún no está habilitado". `worker_v2 --enable-pilot` solo acepta PostgreSQL local, así que en Heroku:

```bash
heroku run python -m scripts.activar_worker_v2 -a <app>   # escribe ACTIVAR
heroku ps:scale worker=1 -a <app>
```
