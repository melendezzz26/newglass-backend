# Integración y API con PostgreSQL: log del último CI exitoso

- **Ejecución:** [Backend CI #49734504430](https://github.com/melendezzz26/newglass-backend/actions/runs/49734504430)
- **Commit:** `2a37c17` de `main` (16/12/2026, 01:24 a 01:35, hora de Lima)
- **Entorno:** Ubuntu 24.04 (GitHub Actions), Python 3.11.18, **PostgreSQL 17.12** instalado en el job.
  Con `NEWGLASS_REQUIRE_POSTGRES=1`, una prueba que necesita PostgreSQL falla si no lo encuentra:
  no puede saltarse en silencio.
- **Log completo:** [`backend-ci-49734504430.log`](backend-ci-49734504430.log), descargado de GitHub
  Actions sin editar (solo se quitaron los códigos de color de la terminal).

| Lote (proceso de pytest propio) | Aprobadas | Omitidas | Fallidas |
|---|---:|---:|---:|
| General: `tests/` (unitarias, API, integración con PostgreSQL, caja blanca, smoke) | 4130 | 41 | 0 |
| `integration/optimization/test_comparison_calculation.py` | 8 | 0 | 0 |
| `integration/optimization/test_comparison_supervision_v2.py` | 32 | 0 | 0 |
| `integration/optimization/test_scale_multiprocess_admission.py` | 3 | 0 | 0 |
| `integration/optimization/test_comparison_queue_v2.py` | 6 | 0 | 0 |
| `integration/optimization/test_comparison_v2_http_restart.py` y `test_distributed_progress.py` | 26 | 0 | 0 |
| `unit/optimization/test_sequential_runner.py` | 26 | 0 | 0 |
| `unit/optimization/test_comparison_runner.py` | 14 | 0 | 0 |
| `api/optimization/test_security_rejections_postgres.py` | 4 | 0 | 0 |
| **Total** | **4249** | **41** | **0** |

Las 41 omitidas no son de integración ni de API sobre PostgreSQL:

| Omitidas | Archivo | Motivo |
|---:|---|---|
| 11 | `tests/smoke/test_smoke_api.py` | Necesitan la API publicada y sus credenciales; se ejecutan aparte ([`../smoke`](../smoke)). |
| 14 | `integration/optimization/test_isolated_workers.py` | Requieren cgroups de una sesión systemd local. |
| 10 | `integration/optimization/test_parallel_lab.py` | Laboratorio Linux aislado con systemd. |
| 6 | `integration/optimization/test_autoscale_lab.py` | Laboratorio local de Locust, explícito. |
