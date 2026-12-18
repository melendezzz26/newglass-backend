# Pruebas unitarias del backend

Dominio, casos de uso y motores de optimización probados de forma aislada, sin base de datos real.

- **Fecha de ejecución:** 2026-12-18 12:15:16 (hora de Lima)
- **Estado:** APROBADO
- **Resultado:** 2312/2344 aprobadas; 0 fallidas; 0 con error; 32 omitidas; 55.8 s
- **Entorno:** Windows 10, Python 3.11.9, 32 CPU
- **PDF:** `unitarias-latest.pdf` · **Captura de la terminal:** `unitarias-terminal.png`

## Comandos

```
python -m pytest tests/unit tests/optimization --ignore=tests/unit/optimization/test_comparison_runner.py --ignore=tests/unit/optimization/test_sequential_runner.py
```
```
python -m pytest tests/unit/optimization/test_comparison_runner.py
```
```
python -m pytest tests/unit/optimization/test_sequential_runner.py
```

## Resultado por archivo

| Archivo | Total | Aprobadas | Fallidas | Omitidas | Segundos |
|---|---:|---:|---:|---:|---:|
| `tests/optimization/test_placement.py` | 97 | 97 | 0 | 0 | 0.01 |
| `tests/optimization/test_raster_mask.py` | 21 | 21 | 0 | 0 | 0.0 |
| `tests/optimization/test_rasterize_material.py` | 16 | 16 | 0 | 0 | 0.18 |
| `tests/optimization/test_rasterize_polygon.py` | 19 | 19 | 0 | 0 | 0.1 |
| `tests/optimization/test_rasterize_standard.py` | 24 | 24 | 0 | 0 | 0.02 |
| `tests/unit/authentication/test_client_ip.py` | 9 | 9 | 0 | 0 | 0.0 |
| `tests/unit/authentication/test_layer_dependencies.py` | 3 | 3 | 0 | 0 | 0.01 |
| `tests/unit/authentication/test_login_attempt_store.py` | 7 | 7 | 0 | 0 | 0.09 |
| `tests/unit/authentication/test_login_attempt_use_case.py` | 10 | 10 | 0 | 0 | 0.0 |
| `tests/unit/authentication/test_login_attempts_policy.py` | 18 | 18 | 0 | 0 | 0.0 |
| `tests/unit/authentication/test_permission_catalog.py` | 5 | 5 | 0 | 0 | 0.0 |
| `tests/unit/authentication/test_permission_seed.py` | 10 | 10 | 0 | 0 | 0.08 |
| `tests/unit/authentication/test_use_cases.py` | 11 | 11 | 0 | 0 | 0.0 |
| `tests/unit/authentication/test_username.py` | 26 | 26 | 0 | 0 | 0.0 |
| `tests/unit/clients/test_layer_dependencies.py` | 2 | 2 | 0 | 0 | 0.01 |
| `tests/unit/clients/test_use_cases.py` | 36 | 36 | 0 | 0 | 0.02 |
| `tests/unit/events/test_server_events.py` | 8 | 8 | 0 | 0 | 6.31 |
| `tests/unit/inventory/test_catalog.py` | 35 | 35 | 0 | 0 | 0.03 |
| `tests/unit/inventory/test_geometry.py` | 169 | 169 | 0 | 0 | 0.0 |
| `tests/unit/inventory/test_movement_history.py` | 7 | 7 | 0 | 0 | 0.0 |
| `tests/unit/inventory/test_movement_model.py` | 4 | 4 | 0 | 0 | 0.0 |
| `tests/unit/inventory/test_service.py` | 134 | 134 | 0 | 0 | 0.12 |
| `tests/unit/inventory/test_writeoff.py` | 19 | 19 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/application/test_order_quantity_limit.py` | 11 | 11 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/application/test_piece_fit.py` | 3 | 3 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/application/test_preview_import.py` | 19 | 19 | 0 | 0 | 0.01 |
| `tests/unit/modules/orders/application/test_use_cases.py` | 27 | 27 | 0 | 0 | 0.02 |
| `tests/unit/modules/orders/domain/test_bulk_import.py` | 52 | 52 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/domain/test_domain_geometry.py` | 21 | 21 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/domain/test_polygon_construction.py` | 13 | 13 | 0 | 0 | 0.0 |
| `tests/unit/modules/orders/infrastructure/test_spreadsheet_reader.py` | 33 | 33 | 0 | 0 | 0.45 |
| `tests/unit/modules/orders/test_layer_dependencies.py` | 2 | 2 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_accept_run_load_limits.py` | 12 | 12 | 0 | 0 | 0.16 |
| `tests/unit/optimization/test_beam_memory.py` | 9 | 9 | 0 | 0 | 0.5 |
| `tests/unit/optimization/test_beam_memory_incremental.py` | 13 | 13 | 0 | 0 | 4.88 |
| `tests/unit/optimization/test_beam_search.py` | 6 | 6 | 0 | 0 | 0.34 |
| `tests/unit/optimization/test_beam_search_independent.py` | 12 | 12 | 0 | 0 | 0.05 |
| `tests/unit/optimization/test_beam_search_t02.py` | 13 | 13 | 0 | 0 | 1.11 |
| `tests/unit/optimization/test_best_fit.py` | 23 | 23 | 0 | 0 | 0.03 |
| `tests/unit/optimization/test_best_residual_fit.py` | 34 | 34 | 0 | 0 | 0.04 |
| `tests/unit/optimization/test_commercial_raster.py` | 6 | 6 | 0 | 0 | 0.13 |
| `tests/unit/optimization/test_common_rules.py` | 9 | 9 | 0 | 0 | 0.09 |
| `tests/unit/optimization/test_comparison.py` | 54 | 54 | 0 | 0 | 1.66 |
| `tests/unit/optimization/test_comparison_contract.py` | 2 | 2 | 0 | 0 | 0.02 |
| `tests/unit/optimization/test_comparison_runner.py` | 14 | 4 | 0 | 10 | 0.0 |
| `tests/unit/optimization/test_comparison_snapshot.py` | 24 | 24 | 0 | 0 | 0.03 |
| `tests/unit/optimization/test_comparison_v2_contract.py` | 49 | 49 | 0 | 0 | 0.11 |
| `tests/unit/optimization/test_confirmation.py` | 13 | 13 | 0 | 0 | 0.02 |
| `tests/unit/optimization/test_engine_differentiation.py` | 20 | 20 | 0 | 0 | 16.65 |
| `tests/unit/optimization/test_engine_execution.py` | 114 | 114 | 0 | 0 | 0.88 |
| `tests/unit/optimization/test_experimental_cases.py` | 23 | 23 | 0 | 0 | 0.79 |
| `tests/unit/optimization/test_first_fit.py` | 25 | 25 | 0 | 0 | 0.06 |
| `tests/unit/optimization/test_geometric_preflight.py` | 11 | 11 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_hole_filling.py` | 47 | 47 | 0 | 0 | 0.75 |
| `tests/unit/optimization/test_hu_mat_001_trace.py` | 2 | 2 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_isolated_worker.py` | 7 | 6 | 0 | 1 | 0.2 |
| `tests/unit/optimization/test_largest_rectangle_equivalence.py` | 17 | 17 | 0 | 0 | 2.52 |
| `tests/unit/optimization/test_last_position.py` | 10 | 10 | 0 | 0 | 0.55 |
| `tests/unit/optimization/test_load_budget.py` | 36 | 36 | 0 | 0 | 0.03 |
| `tests/unit/optimization/test_metrics.py` | 27 | 27 | 0 | 0 | 0.1 |
| `tests/unit/optimization/test_ordering_event_limit.py` | 4 | 4 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_parallel_lab_budget.py` | 3 | 2 | 0 | 1 | 0.0 |
| `tests/unit/optimization/test_position_equivalence.py` | 13 | 13 | 0 | 0 | 0.1 |
| `tests/unit/optimization/test_preparation.py` | 22 | 22 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_problem_contract.py` | 24 | 24 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_resource_profile.py` | 7 | 6 | 0 | 1 | 0.06 |
| `tests/unit/optimization/test_retazo_priority.py` | 26 | 26 | 0 | 0 | 0.03 |
| `tests/unit/optimization/test_rotation.py` | 27 | 27 | 0 | 0 | 0.02 |
| `tests/unit/optimization/test_run_admission.py` | 17 | 17 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_run_geometry.py` | 26 | 26 | 0 | 0 | 0.48 |
| `tests/unit/optimization/test_scale_cases.py` | 5 | 5 | 0 | 0 | 0.23 |
| `tests/unit/optimization/test_sequential_runner.py` | 26 | 7 | 0 | 19 | 0.0 |
| `tests/unit/optimization/test_serialization.py` | 3 | 3 | 0 | 0 | 0.07 |
| `tests/unit/optimization/test_six_engines_scale_contract.py` | 24 | 24 | 0 | 0 | 0.99 |
| `tests/unit/optimization/test_soft_stop.py` | 3 | 3 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_sp005_m5.py` | 11 | 11 | 0 | 0 | 0.66 |
| `tests/unit/optimization/test_sprint2_angles.py` | 12 | 12 | 0 | 0 | 0.02 |
| `tests/unit/optimization/test_sprint2_quality.py` | 7 | 7 | 0 | 0 | 0.08 |
| `tests/unit/optimization/test_stock.py` | 7 | 7 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_stock_queries.py` | 2 | 2 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_stuck_order_reconciliation_unit.py` | 13 | 13 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_supervision_contracts.py` | 12 | 12 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_ta045_separation.py` | 106 | 106 | 0 | 0 | 0.15 |
| `tests/unit/optimization/test_ta047_feasibility_red.py` | 10 | 10 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_ta_qa_003_common.py` | 32 | 32 | 0 | 0 | 0.04 |
| `tests/unit/optimization/test_use_cases.py` | 49 | 49 | 0 | 0 | 0.01 |
| `tests/unit/optimization/test_visual_facts.py` | 26 | 26 | 0 | 0 | 0.15 |
| `tests/unit/optimization/test_visual_store.py` | 5 | 5 | 0 | 0 | 0.0 |
| `tests/unit/optimization/test_worst_fit.py` | 39 | 39 | 0 | 0 | 0.36 |
| `tests/unit/shared/test_alembic_config.py` | 2 | 2 | 0 | 0 | 0.01 |
| `tests/unit/shared/test_config.py` | 69 | 69 | 0 | 0 | 1.82 |
| `tests/unit/shared/test_database_session.py` | 5 | 5 | 0 | 0 | 0.0 |
| `tests/unit/shared/test_dev_server.py` | 2 | 2 | 0 | 0 | 0.01 |
| `tests/unit/shared/test_http_errors.py` | 4 | 4 | 0 | 0 | 0.01 |
| `tests/unit/shared/test_login_attempt_config.py` | 19 | 19 | 0 | 0 | 0.0 |
| `tests/unit/shared/test_passwords.py` | 14 | 14 | 0 | 0 | 1.97 |
| `tests/unit/shared/test_tokens.py` | 26 | 26 | 0 | 0 | 1.62 |
| `tests/unit/test_autoscale_policy.py` | 5 | 5 | 0 | 0 | 0.01 |
| `tests/unit/test_backend_failure_summary.py` | 2 | 2 | 0 | 0 | 0.03 |
| `tests/unit/test_ci_contract.py` | 4 | 4 | 0 | 0 | 0.03 |
| `tests/unit/test_database_structure.py` | 3 | 3 | 0 | 0 | 0.44 |
| `tests/unit/test_diagnostico_despliegue.py` | 5 | 5 | 0 | 0 | 0.0 |
| `tests/unit/test_limpiar_catalogo_pruebas.py` | 8 | 8 | 0 | 0 | 0.26 |
| `tests/unit/test_r1_models.py` | 8 | 8 | 0 | 0 | 0.09 |
| `tests/unit/test_r2_models.py` | 4 | 4 | 0 | 0 | 0.05 |
| `tests/unit/test_r3_models.py` | 9 | 9 | 0 | 0 | 0.04 |
| `tests/unit/test_r4_models.py` | 9 | 9 | 0 | 0 | 0.05 |
| `tests/unit/users/test_layer_dependencies.py` | 3 | 3 | 0 | 0 | 0.01 |
| `tests/unit/users/test_role_use_cases.py` | 10 | 10 | 0 | 0 | 0.0 |
| `tests/unit/users/test_rules.py` | 35 | 35 | 0 | 0 | 0.0 |
| `tests/unit/users/test_use_cases.py` | 34 | 34 | 0 | 0 | 0.0 |

## Pruebas fallidas

Ninguna.
