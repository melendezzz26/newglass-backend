# Pruebas del backend de NewGlass

Cada tipo de prueba se ejecuta con un solo comando que, además de correr las pruebas, deja su
evidencia (Markdown, JSON y PDF) en [`tests/reportes/<tipo>/`](reportes/). La persona que la
ejecuta agrega la captura de su terminal (`<tipo>-terminal.png`).

```bash
python scripts/run_reported_tests.py <tipo>
```

| Tipo | Qué prueba | Carpetas | Comando | ¿Necesita la API publicada? |
|---|---|---|---|---|
| Unitarias | Dominio, casos de uso y motores de optimización, aislados | `unit/`, `optimization/` | `python scripts/run_reported_tests.py unitarias` | No |
| Caja negra | Contratos de cada endpoint: entrada, código HTTP y salida, sin mirar el código | `api/` | `python scripts/run_reported_tests.py caja-negra` | No |
| Integración | Flujos entre módulos con PostgreSQL real: migraciones, repositorios, cálculo | `integration/` | `python scripts/run_reported_tests.py integracion` | No (PostgreSQL local) |
| Caja blanca | Reglas de arquitectura por capas y concurrencia: colas, workers, reinicios, stock compartido | `caja_blanca/` y las suites de concurrencia de `integration/optimization/` | `python scripts/run_reported_tests.py caja-blanca` | No (PostgreSQL local) |
| Seguridad | Código inseguro (bandit) y dependencias vulnerables (pip-audit) | — | `python scripts/run_reported_tests.py seguridad` | No |
| Smoke | Revisión rápida: salud, login, lecturas principales y cabeceras de seguridad | `smoke/` | `python scripts/run_reported_tests.py smoke` | Sí |
| Carga | 10, 25 y 50 usuarios con sesión iniciada | `carga/` | `python scripts/run_reported_tests.py carga` | Sí |
| Estrés | 10 a 200 usuarios hasta encontrar el punto de quiebre | `carga/` | `python scripts/run_reported_tests.py carga --modo estres` | Sí |

Las suites que en GitHub Actions corren en procesos propios (por memoria y procesos hijos) también
corren separadas aquí; ninguna se omite. `contracts/` y los módulos sueltos de `tests/` son datos y
utilidades compartidas por las pruebas, no pruebas en sí.

## Antes de ejecutar

```bash
python -m venv venv
venv\Scripts\activate            # Windows (en Linux o macOS: source venv/bin/activate)
pip install -r requirements.txt
pip install bandit pip-audit locust   # solo para seguridad y carga
```

- **PostgreSQL local:** integración y caja blanca crean un clúster PostgreSQL temporal con `initdb` y
  lo borran al terminar; no tocan ninguna base real. Necesitan PostgreSQL 16 o superior instalado. Si
  `initdb` no está en el PATH, indicar su carpeta (en Windows, por ejemplo,
  `$env:NEWGLASS_TEST_PG_BIN="C:\Program Files\PostgreSQL\16\bin"`). Sin PostgreSQL esas pruebas
  salen como omitidas y el reporte lo dice.
- **Smoke y carga:** usan un usuario de prueba con rol Administrador creado para esto, nunca una
  cuenta real. Las credenciales van en variables de entorno y nunca en archivos del repositorio:

```powershell
$env:NEWGLASS_URL="https://newglass-api-staging-5f52e8e9b00c.herokuapp.com"
$env:NEWGLASS_USUARIO="<usuario de prueba>"
$env:NEWGLASS_CLAVE="<su contraseña>"
```

## Windows y pruebas solo Linux

30 pruebas de `unit/optimization/` (`test_sequential_runner.py`, `test_comparison_runner.py` y una de
`test_resource_profile.py`) lanzan procesos reales y los vigilan con `/proc` (procfs), límites de
`resource` y `SIGKILL`. Windows no tiene esas funciones, así que llevan la marca `solo_linux` y en
Windows salen como **omitidas** con ese motivo, no como fallidas. En el CI (Ubuntu) se ejecutan
siempre. Para correrlas en Windows, usar WSL.

El log del último CI exitoso, con las pruebas de integración y API sobre PostgreSQL, está en
[`reportes/ci/`](reportes/ci/README.md).

## Criterios

- Un reporte de pytest es **APROBADO** si no hay pruebas fallidas ni con error.
- Un escalón de carga es **saludable** si el percentil 95 del tiempo de respuesta es de 3 s o menos y
  el error es menor a 5 %. El reporte indica cuántos usuarios simultáneos son saludables y en qué
  escalón se quiebra.
- Si algo falla o no se pudo ejecutar, el reporte se guarda igual y lo dice: no se borra ni se omite
  ninguna prueba para obtener verde.
