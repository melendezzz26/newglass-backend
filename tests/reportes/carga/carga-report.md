# Prueba de carga de la API (Locust)

Usuarios simultáneos con sesión iniciada que consultan pedidos, inventario, clientes y su sesión. Escalones de 60 s: 10, 25, 50 usuarios. Un escalón es saludable si p95 <= 3000 ms y error < 5 %.

- **Fecha de ejecución:** 2026-12-16 00:27:44 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** 1475 peticiones, 0.0 % de error, p95 2800.0 ms; soporta 25 usuarios saludables
- **Entorno:** Windows 10, Python 3.11.9, 6 CPU
- **PDF:** `carga-latest.pdf` · **Captura de la terminal:** `carga-terminal.png`

## Comandos

```
python scripts/run_reported_tests.py carga --modo normal --segundos 60
```
```
python -m locust -f tests/carga/locustfile.py --headless (lo lanza el script)
```

## Veredicto de capacidad

- **Usuarios simultáneos saludables:** 25
- **Punto de quiebre:** 50 (p95=3200 ms, error=0.00 %)

| Usuarios | Peticiones | RPS | p95 (ms) | Error % | Estado |
|---:|---:|---:|---:|---:|---|
| 10 | 224 | 3.4 | 790 | 0.0 | SALUDABLE |
| 25 | 549 | 8.6 | 960 | 0.0 | SALUDABLE |
| 50 | 702 | 11.5 | 3200 | 0.0 | QUIEBRE |

## Por endpoint

| Endpoint | Peticiones | Fallas | Mediana (ms) | p95 (ms) | Máx. (ms) |
|---|---:|---:|---:|---:|---:|
| Inventario: planchas | 326 | 0 | 1100 | 2800 | 4064 |
| Inventario: retazos | 200 | 0 | 920 | 2900 | 3999 |
| Listar clientes | 197 | 0 | 1100 | 2700 | 3214 |
| Listar pedidos | 542 | 0 | 1200 | 2900 | 4167 |
| Mi sesión y permisos | 109 | 0 | 530 | 1400 | 2308 |
| Tipos de vidrio | 101 | 0 | 1400 | 3100 | 3982 |
| Aggregated | 1475 | 0 | 1000 | 2800 | 4167 |
