# Pruebas de caja blanca del backend

Pruebas que conocen el diseño interno: reglas de arquitectura por capas y concurrencia (colas, workers separados, reinicios de la API, stock compartido).

- **Fecha de ejecución:** 2026-12-16 01:38:16 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** 10/77 aprobadas; 0 fallidas; 0 con error; 67 omitidas; 11.0 s
- **Entorno:** Windows 10, Python 3.11.9, 12 CPU
- **PDF:** `caja-blanca-latest.pdf` · **Captura de la terminal:** `caja-blanca-terminal.png`

## Comandos

```
python -m pytest tests/caja_blanca
```
```
python -m pytest tests/integration/optimization/test_comparison_queue_v2.py
```
```
python -m pytest tests/integration/optimization/test_comparison_v2_http_restart.py tests/integration/optimization/test_distributed_progress.py
```
```
python -m pytest tests/integration/optimization/test_scale_multiprocess_admission.py
```
```
python -m pytest tests/integration/optimization/test_comparison_supervision_v2.py
```

## Resultado por archivo

| Archivo | Total | Aprobadas | Fallidas | Omitidas | Segundos |
|---|---:|---:|---:|---:|---:|
| `tests/caja_blanca/test_arquitectura_capas.py` | 10 | 10 | 0 | 0 | 0.61 |
| `tests/integration/optimization/test_comparison_queue_v2.py` | 6 | 0 | 0 | 6 | 0.01 |
| `tests/integration/optimization/test_comparison_supervision_v2.py` | 32 | 0 | 0 | 32 | 0.02 |
| `tests/integration/optimization/test_comparison_v2_http_restart.py` | 21 | 0 | 0 | 21 | 0.04 |
| `tests/integration/optimization/test_distributed_progress.py` | 5 | 0 | 0 | 5 | 0.0 |
| `tests/integration/optimization/test_scale_multiprocess_admission.py` | 3 | 0 | 0 | 3 | 0.01 |

## Pruebas fallidas

Ninguna.
