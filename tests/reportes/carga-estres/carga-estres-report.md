# Prueba de estrés de la API (Locust)

Usuarios simultáneos con sesión iniciada que consultan pedidos, inventario, clientes y su sesión. Escalones de 60 s: 10, 25, 50, 100, 150, 200 usuarios. Un escalón es saludable si p95 <= 3000 ms y error < 5 %.

- **Fecha de ejecución:** 2026-12-16 00:34:48 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** 2149 peticiones, 32.573 % de error, p95 30000.0 ms; soporta 50 usuarios saludables
- **Entorno:** Windows 10, Python 3.11.9, 6 CPU
- **PDF:** `carga-estres-latest.pdf` · **Captura de la terminal:** `carga-estres-terminal.png`

## Comandos

```
python scripts/run_reported_tests.py carga --modo estres --segundos 60
```
```
python -m locust -f tests/carga/locustfile.py --headless (lo lanza el script)
```

## Veredicto de capacidad

- **Usuarios simultáneos saludables:** 50
- **Punto de quiebre:** 100 (p95=3500 ms, error=73.53 %)

| Usuarios | Peticiones | RPS | p95 (ms) | Error % | Estado |
|---:|---:|---:|---:|---:|---|
| 10 | 218 | 3.3 | 770 | 0.0 | SALUDABLE |
| 25 | 540 | 8.4 | 1000 | 0.0 | SALUDABLE |
| 50 | 655 | 10.8 | 3000 | 0.0 | SALUDABLE |
| 100 | 136 | 7.1 | 3500 | 73.53 | QUIEBRE |
| 150 | 250 | 7.5 | 30000 | 100.0 | QUIEBRE |
| 200 | 350 | 10.5 | 30000 | 100.0 | QUIEBRE |

## Por endpoint

| Endpoint | Peticiones | Fallas | Mediana (ms) | p95 (ms) | Máx. (ms) |
|---|---:|---:|---:|---:|---:|
| Inventario: planchas | 442 | 140 | 2400 | 30000 | 30535 |
| Inventario: retazos | 320 | 107 | 2600 | 30000 | 30542 |
| Listar clientes | 292 | 107 | 2600 | 30000 | 30498 |
| Listar pedidos | 792 | 237 | 2600 | 30000 | 30534 |
| Mi sesión y permisos | 151 | 56 | 1300 | 30000 | 30649 |
| Tipos de vidrio | 152 | 53 | 2600 | 30000 | 30545 |
| Aggregated | 2149 | 700 | 2600 | 30000 | 30649 |
