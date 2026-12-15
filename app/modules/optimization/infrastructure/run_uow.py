"""Optimization-owned transaction; shared ORM only in Infrastructure.

The legacy scalar Orders start method commits internally and is deliberately
not used. Geometry rules remain in Orders' public persisted-piece validator.
"""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select
from app.models import Pedido, Pieza, Configuracion, Optimizacion, OptimizacionPedido, EjecucionOptimizacion, MaterialUtilizado, MetricaEjecucion, MovimientoInventario
from ..application.dto import OptimizationRun, RunStatus
from ..application.errors import RunError
from ..domain.metrics import ResidualPolicy, ResidualPolicyVersion
from ..domain.problem import OptimizationConfig, OptimizationResult, MaterialSource
from .confirmation_adapter import confirmed_residual_view
from .run_snapshot import encode, decode, json_value


class SqlOrdersBatch:
    def __init__(self, session):
        self.session = session

    def lock_pending(self, order_ids):
        orders = self._lock(order_ids)
        if any(o.estado != "PENDIENTE" for o in orders):
            raise RunError("STATE_CONFLICT", "Todos los pedidos deben estar pendientes.")
        rows = self.session.scalars(select(Pieza).where(Pieza.id_pedido.in_(order_ids)).order_by(Pieza.id_pieza)).all()
        if {p.id_pedido for p in rows} != set(order_ids):
            raise RunError("INVALID_INPUT", "Todos los pedidos deben tener piezas válidas.")
        return [{k: getattr(p, k) for k in ("id_pedido", "id_pieza", "id_tipo_vidrio", "espesor_mm", "tipo_forma",
                                            "cantidad", "geometria", "area_mm2")} for p in rows]

    def _lock(self, order_ids):
        rows = self.session.scalars(select(Pedido).where(Pedido.id_pedido.in_(order_ids))
                                    .order_by(Pedido.id_pedido).with_for_update()
                                    .execution_options(populate_existing=True)).all()
        if len(rows) != len(order_ids):
            raise RunError("NOT_FOUND", "No se encontraron todos los pedidos seleccionados.")
        return rows

    def require_state(self, order_ids, expected):
        if any(o.estado != expected for o in self._lock(order_ids)):
            raise RunError("STATE_CONFLICT", "El estado del lote ha cambiado.")

    def transition(self, order_ids, expected, target):
        rows = self._lock(order_ids)
        if any(o.estado != expected for o in rows):
            raise RunError("STATE_CONFLICT", "El estado del lote ha cambiado.")
        for row in rows:
            row.estado = target


class SqlRunRepository:
    def __init__(self, session):
        self.session = session

    def create(self, problem, configuration_id, actor_id, *, request_key=None):
        from .worker_jobs import require_durable_ff, require_legacy_admission
        if request_key is None:
            require_legacy_admission(self.session)
        else:
            require_durable_ff(self.session)
        now = datetime.now(timezone.utc)
        row = Optimizacion(fecha_inicio=now, estado="EN_EJECUCION", id_pedido=problem.order_ids[0],
                           id_configuracion=configuration_id, id_usuario_ejecutor=actor_id,
                           criterio_seleccion_version="S1-FF-v1", ff_request_key=request_key)
        self.session.add(row)
        self.session.flush()
        self.session.add_all([OptimizacionPedido(id_optimizacion=row.id_optimizacion, id_pedido=i) for i in problem.order_ids])
        result = OptimizationResult(problem=problem, placements=())
        config = self.session.get(Configuracion, configuration_id)
        snapshot = {**encode(result), "configuration_version": config.version,
                    "residual_minimum_width_mm": str(config.ancho_min_retazo_mm),
                    "residual_minimum_height_mm": str(config.alto_min_retazo_mm)}
        if request_key is not None:
            from .comparison_snapshot import problem_fingerprint
            snapshot["ff_input_sha256"] = problem_fingerprint(problem)
        self.session.add(EjecucionOptimizacion(id_optimizacion=row.id_optimizacion, metodo="FF", fecha_inicio=now,
                                              estado="EN_EJECUCION", completo=False, patron_resultado=snapshot))
        return OptimizationRun(optimization_id=row.id_optimizacion, status=RunStatus.RUNNING, result=result)

    def get(self, optimization_id):
        # One statement snapshot: never mix a parent read before completion with
        # an execution read after completion under PostgreSQL READ COMMITTED.
        pair = self.session.execute(select(Optimizacion, EjecucionOptimizacion).outerjoin(
            EjecucionOptimizacion, (EjecucionOptimizacion.id_optimizacion == Optimizacion.id_optimizacion)
            & (EjecucionOptimizacion.metodo == "FF"))
            .where(Optimizacion.id_optimizacion == optimization_id)
            .execution_options(populate_existing=True)).first()
        if pair is None:
            raise RunError("NOT_FOUND", "No se encontró la optimización.")
        row, execution = pair
        if (row.criterio_seleccion_version != "S1-FF-v1" or execution is None
                or not isinstance(execution.patron_resultado, dict)
                or execution.patron_resultado.get("snapshot_version") != 1):
            raise RunError("NOT_FOUND", "La corrida histórica no tiene un resultado FF versionado.")
        result = decode(execution.patron_resultado)
        if row.ff_request_key is not None:
            from .comparison_snapshot import problem_fingerprint
            if execution.patron_resultado.get("ff_input_sha256") != problem_fingerprint(result.problem):
                raise RunError("INTERNAL_ERROR", "La entrada congelada de FF requiere revisión.")
        links = tuple(self.session.scalars(select(OptimizacionPedido.id_pedido)
                      .where(OptimizacionPedido.id_optimizacion == optimization_id).order_by(OptimizacionPedido.id_pedido)))
        expected_execution_state = {"EN_EJECUCION": "EN_EJECUCION", "COMPLETADA": "COMPLETADA",
                                    "SIN_SOLUCION": "COMPLETADA", "FALLIDA": "FALLIDA"}[row.estado]
        expected_selection = execution.id_ejecucion if row.estado == "COMPLETADA" else None
        if (links != result.problem.order_ids or execution.estado != expected_execution_state
                or execution.completo != result.complete or row.id_ejecucion_seleccionada != expected_selection):
            raise RunError("INTERNAL_ERROR", "La trazabilidad de la corrida requiere revisión.")
        confirmation = execution.patron_resultado.get("confirmation")
        if confirmation is not None and (confirmation.get("receipt_version") != 1
                or confirmation.get("receipt", {}).get("optimization_id") != optimization_id):
            raise RunError("INTERNAL_ERROR", "La confirmación persistida requiere revisión.")
        from ..domain.metrics import ResidualRectangle
        regions = execution.patron_resultado.get('residual_rectangles', [])
        residuals = tuple(ResidualRectangle(**{k: Decimal(v) if k in (
            'x_mm', 'y_mm', 'width_mm', 'height_mm', 'area_mm2') else v for k, v in r.items()}) for r in regions)
        if confirmation is not None:
            result, residuals = confirmed_residual_view(result, residuals, confirmation,
                versioned=execution.patron_resultado.get("residual_policy") is not None)
        return OptimizationRun(optimization_id=optimization_id, status=RunStatus(row.estado), result=result,
                               confirmed=confirmation is not None, residuals=residuals)


    def require_owned(self, optimization_id, actor_id):
        owner = self.session.scalar(select(Optimizacion.id_usuario_ejecutor).where(
            Optimizacion.id_optimizacion == optimization_id, Optimizacion.comparison_snapshot.is_(None)))
        if owner != actor_id:
            raise RunError("NOT_FOUND", "No se encontró la optimización.")

    def get_owned(self, optimization_id, actor_id):
        self.require_owned(optimization_id, actor_id)
        return self.get(optimization_id)

    def find_ff_request(self, actor_id, key):
        return self.session.scalar(select(Optimizacion.id_optimizacion).where(
            Optimizacion.id_usuario_ejecutor == actor_id, Optimizacion.ff_request_key == key))

    def require_ff_owned(self, optimization_id, actor_id):
        if self.session.scalar(select(Optimizacion.id_optimizacion).where(
                Optimizacion.id_optimizacion == optimization_id, Optimizacion.id_usuario_ejecutor == actor_id,
                Optimizacion.ff_request_key.is_not(None))) is None:
            raise RunError("NOT_FOUND", "No se encontró la solicitud durable de FF.")

    def ff_worker_input(self, optimization_id):
        row = self.session.get(Optimizacion, optimization_id)
        if row is None or row.ff_request_key is None:
            raise RunError("RECOVERY_BLOCKED", "No se encontró la solicitud durable de FF.")
        run = self.get(optimization_id)
        execution = self._execution(optimization_id)
        return run, row.id_usuario_ejecutor, execution.id_ejecucion

    def residual_limits(self, optimization_id):
        execution = self._execution(optimization_id)
        snapshot = execution.patron_resultado
        return Decimal(snapshot["residual_minimum_width_mm"]), Decimal(snapshot["residual_minimum_height_mm"])

    def _execution(self, optimization_id):
        return self.session.scalar(select(EjecucionOptimizacion).where(
            EjecucionOptimizacion.id_optimizacion == optimization_id, EjecucionOptimizacion.metodo == "FF"))

    def _lock_write(self, optimization_id, claim, *, without_dispatch=False):
        from .worker_jobs import WorkerJobs
        registered = WorkerJobs(self.session).require_owner_if_registered(
            optimization_id, claim, without_dispatch=without_dispatch, kind="FF")
        row = self.session.scalar(select(Optimizacion).where(Optimizacion.id_optimizacion == optimization_id)
                                  .with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise RunError("NOT_FOUND", "No se encontró la optimización.")
        if registered != (row.ff_request_key is not None):
            raise RunError("RECOVERY_BLOCKED", "La solicitud y el trabajo operativo de FF difieren.")
        return row

    def save_result(self, optimization_id, result, residuals, *, claim=None, policy=None):
        row = self._lock_write(optimization_id, claim)
        if row.estado != "EN_EJECUCION":
            raise RunError("STATE_CONFLICT", "La corrida ya ha finalizado.")
        original = self.get(optimization_id)
        # Only provider candidates may change after acceptance, never requested units/config.
        if result.problem.order_ids != original.result.problem.order_ids or result.problem.config != original.result.problem.config or result.problem.units != original.result.problem.units:
            raise RunError("STATE_CONFLICT", "El resultado no corresponde al snapshot aceptado.")
        if row.ff_request_key is not None:
            from .worker_jobs import WorkerJobs
            WorkerJobs(self.session).require_ff_join(optimization_id, claim)
            if result.problem != original.result.problem:
                raise RunError("STATE_CONFLICT", "El resultado de FF no corresponde a la entrada congelada.")
        SqlOrdersBatch(self.session).transition(result.problem.order_ids, "EN_OPTIMIZACION",
                                                "OPTIMIZADO" if result.complete else "PENDIENTE")
        execution = self._execution(optimization_id)
        now = datetime.now(timezone.utc)
        row.estado = "COMPLETADA" if result.complete else "SIN_SOLUCION"
        row.fecha_fin = execution.fecha_fin = now
        execution.estado, execution.completo = "COMPLETADA", result.complete
        snapshot = execution.patron_resultado
        minimums = (Decimal(snapshot["residual_minimum_width_mm"]), Decimal(snapshot["residual_minimum_height_mm"]))
        if policy is not None and (policy.minimum_width_mm, policy.minimum_height_mm) != minimums:
            raise RunError("STATE_CONFLICT", "La política de retazos no corresponde a la entrada aceptada.")
        # The durable FF worker computes residuals with its own (versioned) policy; record that one.
        policy = policy or ResidualPolicy(version=ResidualPolicyVersion.CORRECTED,
                                          minimum_width_mm=minimums[0], minimum_height_mm=minimums[1])
        execution.patron_resultado = {**snapshot, **encode(result), "residual_rectangles": json_value(residuals),
                                      "residual_policy": json_value(policy)}
        row.id_ejecucion_seleccionada = execution.id_ejecucion if result.complete else None
        aggregated = {}
        for material in result.materials_used:
            key = material.source, material.material_id
            aggregated[key] = aggregated.get(key, 0) + 1
        for (source, identifier), quantity in aggregated.items():
            self.session.add(MaterialUtilizado(id_ejecucion=execution.id_ejecucion,
                id_plancha=identifier if source is MaterialSource.SHEET else None,
                id_retazo=identifier if source is MaterialSource.REMNANT else None, cantidad_utilizada=quantity))
        if result.metrics is not None:
            m = result.metrics
            self.session.add(MetricaEjecucion(id_ejecucion=execution.id_ejecucion,
                area_material_total_mm2=m.material_area_mm2, area_piezas_colocadas_mm2=m.placed_piece_area_mm2,
                aprovechamiento_pct=m.utilization_pct, merma_mm2=m.waste_mm2,
                retazo_recuperable_mm2=m.recoverable_remnant_mm2, planchas_nuevas_usadas=m.new_sheets_used,
                tiempo_computacional_ms=result.computation_time_ms))
        return OptimizationRun(optimization_id=optimization_id, status=RunStatus(row.estado), result=result,
                               residuals=tuple(residuals))


    def fail(self, optimization_id, code, placements=(), *, claim=None, without_dispatch=False):
        """Called by the stopped calculator, in a fresh transaction after rollback.

        The parent lock fences late failure reports from a subsequent execution.
        Never release orders independently of the durable failure record.
        """
        row = self._lock_write(optimization_id, claim, without_dispatch=without_dispatch)
        if row.estado != "EN_EJECUCION":
            return self.get(optimization_id)  # A late disconnect cannot overwrite a committed terminal result.
        original = self.get(optimization_id)
        problem = original.result.problem
        if row.ff_request_key is None:
            stocks = {p.stock.identity: p.stock for p in placements}
            problem = replace(problem, groups=tuple(replace(g, stock_candidates=tuple(
                s for s in stocks.values() if s.material_key == g.key)) for g in problem.groups))
        result = OptimizationResult(problem=problem, placements=tuple(placements))
        self._require_unconsumed(optimization_id, original)
        SqlOrdersBatch(self.session).transition(problem.order_ids, "EN_OPTIMIZACION", "PENDIENTE")
        execution = self._execution(optimization_id)
        row.estado, execution.estado = "FALLIDA", "FALLIDA"
        row.fecha_fin = execution.fecha_fin = datetime.now(timezone.utc)
        row.id_ejecucion_seleccionada = None
        execution.completo = result.complete
        execution.patron_resultado = {**execution.patron_resultado, **encode(result), "failure_code": code}
        return OptimizationRun(optimization_id=optimization_id, status=RunStatus.FAILED, result=result)

    def _require_unconsumed(self, optimization_id, run):
        consumed = self.session.scalar(select(MovimientoInventario.id_movimiento).where(
            MovimientoInventario.id_optimizacion == optimization_id,
            MovimientoInventario.tipo_evento == "CONSUMO_OPTIMIZACION").limit(1))
        if run.confirmed or consumed is not None:
            raise RunError("STATE_CONFLICT", "La corrida tiene consumo de inventario; requiere revisión.")

    def recover_stopped(self, optimization_id):
        """Administrative/offline reconciliation only; caller proves owner stopped.

        FF has no durable process identity. Neither a GET nor elapsed time is
        evidence that its owner stopped. Comparisons have their own recovery.
        """
        row = self.session.scalar(select(Optimizacion).where(Optimizacion.id_optimizacion == optimization_id)
                                  .with_for_update().execution_options(populate_existing=True))
        original = self.get(optimization_id)
        if row.ff_request_key is not None:
            raise RunError("RECOVERY_BLOCKED", "La corrida durable requiere la reconciliación del worker.")
        if original.status not in (RunStatus.RUNNING, RunStatus.FAILED):
            return original
        self._require_unconsumed(optimization_id, original)
        orders = SqlOrdersBatch(self.session)
        locked = orders._lock(original.result.problem.order_ids)
        # A failed run can already have released its orders, which may now be
        # owned by another aggregate. Never change that aggregate's state.
        other_owner = self.session.scalar(select(OptimizacionPedido.id_optimizacion).join(Optimizacion).where(
            OptimizacionPedido.id_pedido.in_(original.result.problem.order_ids),
            OptimizacionPedido.id_optimizacion != optimization_id,
            Optimizacion.estado == "EN_EJECUCION").limit(1))
        if original.status is RunStatus.FAILED:
            if other_owner is not None or all(o.estado == "PENDIENTE" for o in locked):
                return original
            orders.transition(original.result.problem.order_ids, "EN_OPTIMIZACION", "PENDIENTE")
            return original
        if other_owner is not None:
            raise RunError("STATE_CONFLICT", "El lote pertenece a otra ejecución; requiere revisión.")
        return self.fail(optimization_id, "EXECUTION_INTERRUPTED")


class SqlRunUnitOfWork:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def __enter__(self):
        self.session = self.session_factory()
        self.orders = SqlOrdersBatch(self.session)
        self.runs = SqlRunRepository(self.session)
        from .comparison_stock import SqlComparisonStock
        self.stock = SqlComparisonStock(self.session)
        from .confirmation_adapter import SqlConfirmationRepository
        self.confirmation = SqlConfirmationRepository(self.session, self.runs)
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                try:
                    self.session.commit()
                except BaseException:
                    self.session.rollback()
                    raise
            else:
                self.session.rollback()
        finally:
            self.session.close()

    def configuration(self):
        configs = self.session.scalars(select(Configuracion).where(Configuracion.vigente.is_(True))).all()
        if len(configs) != 1:
            raise RunError("CONFIG_CONFLICT", "Se requiere una única configuración vigente completa.")
        c = configs[0]
        try:
            config = OptimizationConfig(resolution_mm=c.resolucion_raster_mm, margin_mm=c.margen_mm,
                                        separation_mm=c.separacion_mm, angular_step_deg=c.paso_angular_grados)
        except ValueError as exc:
            raise RunError("CONFIG_CONFLICT", "La configuración vigente está incompleta o es inválida.") from exc
        return c.id_configuracion, config
