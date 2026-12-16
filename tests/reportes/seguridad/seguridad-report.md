# Análisis de seguridad del backend

bandit revisa el código Python buscando patrones inseguros; pip-audit compara las dependencias con la base de vulnerabilidades conocidas (PyPI/OSV).

- **Fecha de ejecución:** 2026-12-16 01:37:01 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** bandit: 2 hallazgos (0 altos, 0 sin revisar) en 19459 líneas; pip-audit: 0 vulnerabilidades en 39 paquetes
- **Entorno:** Windows 10, Python 3.11.9, 12 CPU
- **PDF:** `seguridad-latest.pdf` · **Captura de la terminal:** `seguridad-terminal.png`

## Comandos

```
python -m bandit -r app -f json
```
```
python -m pip_audit -r requirements.txt -f json
```

## Hallazgos de bandit

| Regla | Severidad | Ubicación | Mensaje | Análisis |
|---|---|---|---|---|
| B105 | LOW | `app/modules/authentication/application/use_cases.py:22` | Possible hardcoded password: '$2b$12$C6UzMDM.H6dfI/f/IKcEeO5xEiWKrTSo4yCjsPYOjfnyLFyO8JoYa' | Hash bcrypt de una contraseña descartada; iguala el tiempo de respuesta para usuarios inexistentes. |
| B608 | MEDIUM | `app/modules/events/infrastructure/postgres_source.py:93` | Possible SQL injection vector through string-based query construction. | Solo se interpola la constante RETENTION del propio código; no entra ningún dato del usuario. |

## Vulnerabilidades en dependencias (pip-audit)

Ninguna vulnerabilidad conocida.
