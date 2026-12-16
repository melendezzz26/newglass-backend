# Smoke de la API publicada

Revisión rápida contra la API encendida: salud, inicio de sesión y lecturas principales. Necesita NEWGLASS_URL, NEWGLASS_USUARIO y NEWGLASS_CLAVE.

- **Fecha de ejecución:** 2026-12-16 00:19:17 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** 11/11 aprobadas; 0 fallidas; 0 con error; 0 omitidas; 18.4 s
- **Entorno:** Windows 10, Python 3.11.9, 6 CPU
- **PDF:** `smoke-latest.pdf` · **Captura de la terminal:** `smoke-terminal.png`

## Comandos

```
python -m pytest tests/smoke
```

## Resultado por archivo

| Archivo | Total | Aprobadas | Fallidas | Omitidas | Segundos |
|---|---:|---:|---:|---:|---:|
| `tests/smoke/test_smoke_api.py` | 11 | 11 | 0 | 0 | 13.81 |

## Pruebas fallidas

Ninguna.
