"""B02 opt-in persistence. No runner, admission, HTTP routes or stock consumption."""
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import logging
import re

from sqlalchemy import JSON, and_, func, or_, select, text
from sqlalchemy.exc import DBAPIError

from app.models import (Configuracion, EjecucionOptimizacion, MaterialUtilizado,
                        MetricaEjecucion, Optimizacion, OptimizacionPedido)
from ..application.comparison_catalog import METHODS_V2
from ..application.comparison_persistence_contracts import (
    PersistedComparisonV2, PersistedExecutionV2, VisualReferenceV2,
)
from ..application.comparison_v2_contracts import ComparisonInputV2, ExecutionPayloadV2
from ..application.errors import RunError
from ..application.supervision_contracts import runtime_metadata, identity
from ..domain.metrics import ResidualPolicy, ResidualPolicyVersion, ResidualRectangle
from ..domain.problem import MaterialSource
from .comparison_snapshot import canonical_json
from .comparison_uow import SqlComparisonRepository, SqlComparisonUnitOfWork, now
from .comparison_v2_snapshot import (RESULT_SNAPSHOT_V4, encode_comparison_input_v2, decode_comparison_input_v2,
                                     encode_result_v4, decode_comparison_result)
from .confirmation_adapter import confirmed_residual_view
from .process_lifecycle import process_scope
from .worker_jobs import RecoveredClaim, WorkerJobs, owner_token
from .run_snapshot import json_value

logger = logging.getLogger(__name__)

# Separate two-integer advisory lock space from the per-key bigint locks.
QUEUE_LOCK = (154632111, 1)


def _utc(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() != timezone.utc.utcoffset(stamp):
        raise ValueError("Persisted stop marker requires UTC")
    return stamp


class SqlComparisonV2Repository:
    def __init__(self, session):
        self.session = session
        self._verified_claims = {}  # Scope is one SQL unit of work.
        self.legacy = SqlComparisonRepository(session)

    def history_owned(self, actor_id, *, before_id=None, limit=20):
        """Two bounded projections; no result blobs, locks, recovery or execution."""
        query = select(Optimizacion.id_optimizacion, Optimizacion.fecha_inicio,
            Optimizacion.estado, Optimizacion.criterio_seleccion_version,
            Optimizacion.comparison_snapshot["confirmation"]["confirmed_at"].as_string().label("confirmed_at"),
            Optimizacion.comparison_snapshot["released_at"].as_string().label("released_at")).where(
                Optimizacion.id_usuario_ejecutor == actor_id,
                Optimizacion.criterio_seleccion_version.in_(("CMP-v1", "CMP-v2")),
                Optimizacion.comparison_snapshot.is_not(None))
        if before_id is not None:
            query = query.where(Optimizacion.id_optimizacion < before_id)
        rows = self.session.execute(query.order_by(Optimizacion.id_optimizacion.desc()).limit(limit)).all()
        identifiers = [row.id_optimizacion for row in rows]
        orders = {identifier: [] for identifier in identifiers}
        for identifier, order_id in self.session.execute(select(
                OptimizacionPedido.id_optimizacion, OptimizacionPedido.id_pedido).where(
                    OptimizacionPedido.id_optimizacion.in_(identifiers)).order_by(OptimizacionPedido.id_pedido)):
            orders[identifier].append(order_id)
        return dict(items=[dict(comparison_id=row.id_optimizacion,
            profile="comparison-v2" if row.criterio_seleccion_version == "CMP-v2" else "comparison-v1",
            started_at=row.fecha_inicio, status=row.estado, order_ids=orders[row.id_optimizacion],
            confirmed=row.confirmed_at is not None, released=row.released_at is not None) for row in rows],
            next_before_id=identifiers[-1] if len(rows) == limit else None)

    def _lock(self, comparison_id):
        return self.legacy._lock(comparison_id)

    def _execution(self, comparison_id, execution_id):
        return self.legacy._execution(comparison_id, execution_id)

    def find_by_key(self, actor_id, key, *, lock=True):
        if lock:
            lock_id = int.from_bytes(hashlib.sha256(f"comparison:{actor_id}:{key}".encode()).digest()[:8], "big", signed=True)
            self.session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id})
        identifier = self.session.scalar(select(Optimizacion.id_optimizacion).where(
            Optimizacion.id_usuario_ejecutor == actor_id, Optimizacion.comparison_key == key))
        return self.get(identifier) if identifier is not None else None

    def lock_queue(self, *, wait=True):
        if wait:
            self.session.execute(text("SET LOCAL lock_timeout = '250ms'"))
            self.session.execute(select(func.pg_advisory_xact_lock(*QUEUE_LOCK)))
            return True
        return self.session.scalar(select(func.pg_try_advisory_xact_lock(*QUEUE_LOCK)))

    @staticmethod
    def _waiting_rows():
        snapshot = Optimizacion.comparison_snapshot
        return and_(Optimizacion.estado == "EN_EJECUCION", Optimizacion.criterio_seleccion_version == "CMP-v2",
                    snapshot["queue_version"].as_string() == "1",
                    snapshot["runtime"]["supervisor"].as_string().is_(None))

    def waiting_count(self):
        return self.session.scalar(select(func.count()).select_from(Optimizacion).where(self._waiting_rows()))

    def has_waiting(self, identifier=None):
        query = select(Optimizacion.id_optimizacion).where(self._waiting_rows())
        if identifier is not None:
            query = query.where(Optimizacion.id_optimizacion == identifier)
        return self.session.scalar(select(query.exists()))

    def next_waiting(self):
        if not self.lock_queue(wait=False):
            return None
        active = self.session.scalar(select(select(Optimizacion.id_optimizacion).where(
            Optimizacion.estado == "EN_EJECUCION", Optimizacion.criterio_seleccion_version == "CMP-v2",
            ~func.coalesce(self._waiting_rows(), False)).exists()))
        if active:
            return None
        identifier = self.session.scalar(select(Optimizacion.id_optimizacion).where(self._waiting_rows())
            .order_by(Optimizacion.id_optimizacion).limit(1).with_for_update(skip_locked=True))
        return self.get(identifier) if identifier is not None else None

    def create(self, frozen: ComparisonInputV2, actor_id, key, *, managed=False, queued=False):
        if (not isinstance(frozen, ComparisonInputV2) or type(actor_id) is not int
                or not 0 < actor_id <= 2147483647 or not isinstance(key, str)
                or re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key) is None):
            raise RunError("INVALID_INPUT", "Entrada o identidad de comparación inválida.")
        previous = self.find_by_key(actor_id, key)
        encoded = encode_comparison_input_v2(frozen)
        if previous is not None:
            if encoded != encode_comparison_input_v2(self._input(previous)):
                raise RunError("STATE_CONFLICT", "La clave identifica otra entrada congelada.")
            return previous
        config = self.session.get(Configuracion, frozen.configuration_id)
        if config is None or config.version != frozen.configuration_version:
            raise RunError("CONFIG_CONFLICT", "La configuración no corresponde al snapshot.")
        row = Optimizacion(fecha_inicio=now(), estado="EN_EJECUCION", id_pedido=frozen.problem.order_ids[0],
            id_configuracion=frozen.configuration_id, id_usuario_ejecutor=actor_id,
            criterio_seleccion_version="CMP-v2", comparison_key=key, comparison_version=1,
            comparison_snapshot={**encoded, "runtime": (dict(runtime_version=1, supervisor_stopped_at=None,
                supervisor=None, workers={}) if managed else {"supervisor_stopped_at": None}),
                **({"queue_version": 1} if queued else {})})
        self.session.add(row)
        self.session.flush()
        self.session.add_all([OptimizacionPedido(id_optimizacion=row.id_optimizacion, id_pedido=i)
                              for i in frozen.problem.order_ids])
        for method in METHODS_V2:
            execution = EjecucionOptimizacion(id_optimizacion=row.id_optimizacion, metodo=method,
                fecha_inicio=row.fecha_inicio, estado="EN_EJECUCION", completo=False)
            self.session.add(execution)
            self.session.flush()
            execution.patron_resultado = self._record(row.id_optimizacion, execution, "QUEUED", None, (), ())
        self.session.flush()
        return self.get(row.id_optimizacion)

    @staticmethod
    def _input(current):
        return ComparisonInputV2(problem=current.problem, methods=current.methods,
            configuration_id=current.configuration_id, configuration_version=current.configuration_version,
            requested_pieces=current.requested_pieces, minimum_width_mm=current.minimum_width_mm,
            minimum_height_mm=current.minimum_height_mm)

    @staticmethod
    def _record(comparison_id, execution, dispatch, payload, residuals, references, *, frozen_identity=None):
        value = dict(profile="comparison-v2", comparison_id=comparison_id,
            execution_id=execution.id_ejecucion, method=execution.metodo, dispatch_state=dispatch,
            snapshot=encode_result_v4(payload) if payload is not None else None,
            residual_rectangles=json_value(residuals), visual_references=[r.record() for r in references])
        if payload is not None:
            value["frozen_input"] = frozen_identity
        canonical_json(value)
        return value

    def get_compatible(self, identifier):
        """Internal read dispatcher; preserves original legacy DTOs and never recalculates."""
        row = self.session.get(Optimizacion, identifier, populate_existing=True)
        if row is None:
            raise RunError("NOT_FOUND", "No se encontró la optimización.")
        if row.comparison_snapshot is None:
            from .run_uow import SqlRunRepository
            return SqlRunRepository(self.session).get(identifier)
        version = row.comparison_snapshot.get("comparison_snapshot_version")
        if type(version) is int and version == 1:
            return self.legacy.get(identifier)
        return self.get(identifier)

    def get(self, identifier):
        pairs = self.session.execute(select(Optimizacion, EjecucionOptimizacion).outerjoin(
            EjecucionOptimizacion, EjecucionOptimizacion.id_optimizacion == Optimizacion.id_optimizacion)
            .where(Optimizacion.id_optimizacion == identifier).execution_options(populate_existing=True)).all()
        if not pairs or pairs[0][0].comparison_snapshot is None:
            raise RunError("NOT_FOUND", "No se encontró la comparación v2.")
        row, stored = pairs[0][0], pairs[0][0].comparison_snapshot
        if stored.get("comparison_snapshot_version") == 1:
            raise RunError("COMPARISON_PROFILE_MISMATCH", "La comparación pertenece al perfil comparison-v1.")
        try:
            operational = {"runtime", "released_at", "released_by", "released_selection_id", "confirmation", "cancellation", "queue_version"}
            frozen = decode_comparison_input_v2({k: v for k, v in stored.items() if k not in operational})
            if row.criterio_seleccion_version != "CMP-v2" or row.id_configuracion != frozen.configuration_id:
                raise ValueError("Aggregate profile/configuration identity mismatch")
            runtime = stored["runtime"]
            runtime_metadata(runtime, [e.id_ejecucion for _, e in pairs if e is not None])
            queue_version = stored.get("queue_version")
            if "queue_version" in stored and (type(queue_version) is not int or queue_version != 1
                                               or runtime.get("runtime_version") != 1):
                raise ValueError("Invalid comparison queue metadata")
            if queue_version == 1 and runtime.get("supervisor") is not None and "owner_scope" not in runtime:
                raise ValueError("Queued comparison owner scope is missing")
            cancel = stored.get("cancellation")
            if cancel is not None:
                if (not isinstance(cancel, dict)
                    or not {"requested_at", "requested_by", "request_key"} <= set(cancel)
                    or set(cancel) - {"requested_at", "requested_by", "request_key", "status", "verified_at"}
                    or type(cancel["requested_by"]) is not int
                    or cancel["requested_by"] != row.id_usuario_ejecutor
                    or not isinstance(cancel["request_key"], str)
                    or re.fullmatch(r"[A-Za-z0-9_-]{8,64}", cancel["request_key"]) is None
                    or cancel.get("status", "REQUESTED") not in
                       ("REQUESTED", "CANCELLED", "COMPLETED_BEFORE_CANCEL")
                    or ("verified_at" in cancel) != (cancel.get("status") in ("CANCELLED", "COMPLETED_BEFORE_CANCEL"))):
                    raise ValueError("Invalid cancellation request identity")
                _utc(cancel["requested_at"])
                if "verified_at" in cancel: _utc(cancel["verified_at"])
            stopped = runtime["supervisor_stopped_at"] is not None
            release_fields = {"released_at", "released_by", "released_selection_id"}
            release_keys = set(stored) & release_fields
            released = bool(release_keys)
            if released:
                if (release_keys != release_fields or not stopped
                    or type(stored["released_by"]) is not int or stored["released_by"] != row.id_usuario_ejecutor
                    or row.id_ejecucion_seleccionada is not None):
                    raise ValueError("Invalid release ownership or closure")
                if _utc(stored["released_at"]) < _utc(runtime["supervisor_stopped_at"]):
                    raise ValueError("Release precedes safe closure")
            if stopped:
                if row.fecha_fin is None or _utc(runtime["supervisor_stopped_at"]) != row.fecha_fin:
                    raise ValueError("Inconsistent supervisor stop marker")
            if cancel is not None:
                if stopped != ("verified_at" in cancel):
                    raise ValueError("Cancellation finality disagrees with supervisor closure")
            by_method = {e.metodo: e for _, e in pairs if e is not None}
            if len(pairs) != len(frozen.methods) or set(by_method) != set(frozen.methods):
                raise ValueError("Missing or inconsistent execution identities")
            input_identity = dict(input_sha256=stored["input_sha256"], configuration_id=frozen.configuration_id,
                                  configuration_version=frozen.configuration_version)
            executions = tuple(self._read_execution(identifier, by_method[method], frozen, input_identity)
                               for method in frozen.methods)
            if stopped and any(e.dispatch_state != "TERMINATED" for e in executions):
                raise ValueError("Stopped aggregate contains active execution")
            expected_status = ("EN_EJECUCION" if not stopped else
                "COMPLETADA" if any(e.eligible for e in executions) else
                "FALLIDA" if any(e.status == "FALLIDA" for e in executions) else "SIN_SOLUCION")
            if row.estado != expected_status:
                raise ValueError("Aggregate state does not match persisted executions")
            if cancel is not None and stopped:
                interrupted = any(e.diagnostic is not None and
                    e.diagnostic.termination_reason == "CANCELLED" for e in executions)
                expected_cancel = "CANCELLED" if interrupted else "COMPLETED_BEFORE_CANCEL"
                if cancel["status"] != expected_cancel:
                    raise ValueError("Cancellation finality differs from execution diagnostics")
            selected = next((e for e in executions if e.execution_id == row.id_ejecucion_seleccionada), None)
            if row.id_ejecucion_seleccionada is not None and (not stopped or selected is None or not selected.eligible):
                raise ValueError("Selected execution is not an eligible owned result")
            if released and stored["released_selection_id"] is not None and not any(
                    type(stored["released_selection_id"]) is int and e.execution_id == stored["released_selection_id"]
                    and e.eligible for e in executions):
                raise ValueError("Released selection does not belong to the comparison")
            confirmation = stored.get("confirmation")
            if "confirmation" in stored:
                from .comparison_confirmation import decode_receipt
                if (not isinstance(confirmation, dict) or released or selected is None or not stopped
                    or confirmation.get("receipt_version") != 1
                    or type(confirmation.get("receipt_version")) is not int
                    or confirmation.get("actor_id") != row.id_usuario_ejecutor
                    or confirmation.get("execution_id") != selected.execution_id
                    or confirmation.get("method") != selected.method
                    or type(confirmation.get("expected_version")) is not int
                    or confirmation["expected_version"] != row.comparison_version - 1
                    or not isinstance(confirmation.get("key"), str)
                    or re.fullmatch(r"[A-Za-z0-9_-]{8,64}", confirmation["key"]) is None):
                    raise ValueError("Invalid durable confirmation identity/version")
                receipt = decode_receipt(confirmation["receipt"])
                if (receipt.optimization_id != identifier or receipt.order_ids != frozen.problem.order_ids
                    or receipt.materials_consumed != selected.result.materials_used
                    or _utc(confirmation["confirmed_at"]) < _utc(runtime["supervisor_stopped_at"])):
                    raise ValueError("Confirmation receipt differs from selected execution")
            for _, execution in pairs:
                own_receipt = execution.patron_resultado.get("confirmation")
                if (own_receipt != (confirmation if selected and execution.id_ejecucion == selected.execution_id else None)
                    or "confirmation" in execution.patron_resultado and own_receipt is None):
                    raise ValueError("Execution confirmation differs from aggregate")
            links = tuple(self.session.scalars(select(OptimizacionPedido.id_pedido).where(
                OptimizacionPedido.id_optimizacion == identifier).order_by(OptimizacionPedido.id_pedido)))
            if links != frozen.problem.order_ids or row.id_pedido != links[0]:
                raise ValueError("Order ownership differs from the frozen input")
            return PersistedComparisonV2(comparison_id=identifier, version=row.comparison_version,
                status=row.estado, actor_id=row.id_usuario_ejecutor, input_sha256=stored["input_sha256"],
                problem=frozen.problem, requested_pieces=frozen.requested_pieces, methods=frozen.methods,
                configuration_id=frozen.configuration_id, configuration_version=frozen.configuration_version,
                minimum_width_mm=frozen.minimum_width_mm, minimum_height_mm=frozen.minimum_height_mm,
                executions=executions, selected_execution_id=row.id_ejecucion_seleccionada, workers_stopped=stopped,
                runtime=runtime, released=released, confirmation=confirmation, cancellation=cancel, queue_version=queue_version)
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError) as error:
            logger.warning("Invalid persisted v2 trace for comparison %s: %s", identifier, error)
            raise RunError("INTERNAL_ERROR", "La trazabilidad persistida v2 requiere revisión.") from error

    def get_owned(self, identifier, actor_id):
        row = self.session.get(Optimizacion,identifier,populate_existing=True)
        if row is None or row.id_usuario_ejecutor != actor_id:
            raise RunError("NOT_FOUND", "No se encontró la comparación.")
        if not row.comparison_snapshot or row.comparison_snapshot.get("profile") != "comparison-v2":
            raise RunError("COMPARISON_PROFILE_MISMATCH", "El recurso pertenece a otro perfil de optimización.")
        return self.get(identifier)

    def request_cancellation(self, identifier, actor_id, key, expected_version, *, distributed=False):
        """Atomically persist a cancellation intention; does NOT stop or retire workers.

        This is an internal repository primitive, not a public cancellation endpoint.
        The orchestrator must signal only the matching supervised job *after* commit,
        then prove descendant closure before reporting a cancelled terminal result.
        """
        if (type(actor_id) is not int or not 0 < actor_id <= 2147483647
            or not isinstance(key, str) or re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key) is None
            or type(expected_version) is not int or expected_version <= 0):
            raise RunError("INVALID_INPUT", "Identidad o versión de cancelación inválida.")
        row = self._lock(identifier)
        current = self.get_owned(identifier, actor_id)
        prior = row.comparison_snapshot.get("cancellation")
        if prior is not None:
            if prior["request_key"] != key or prior["requested_by"] != actor_id:
                raise RunError("STATE_CONFLICT", "El trabajo tiene otra solicitud de cancelación.")
            return current
        if current.terminal or current.released or current.confirmation is not None:
            raise RunError("STATE_CONFLICT", "La comparación ya no admite cancelación.")
        jobs = WorkerJobs(self.session)
        # Distributed execution advances this version for dispatch and results.
        # The immutable comparison ID still identifies the user's active job.
        # Waiting, blocked and legacy work retain the strict version check.
        active_distributed = (distributed and current.queue_version == 1 and not current.waiting
                              and jobs.status(identifier) == "RUNNING")
        if current.version != expected_version and not (active_distributed and expected_version < current.version):
            raise RunError("STATE_CONFLICT", "La versión del trabajo cambió.")
        row.comparison_snapshot = {**row.comparison_snapshot, "cancellation": {
            "requested_at": now().isoformat(), "requested_by": actor_id, "request_key": key,
            "status": "REQUESTED"}}
        row.comparison_version += 1
        self.session.flush()
        if jobs.status(identifier) is not None:
            jobs.progress.append(identifier, "CANCELLATION_REQUESTED")
        return self.get(identifier)

    def release(self, identifier, actor_id, expected_version):
        row = self.legacy._lock(identifier)
        current = self.get_owned(identifier,actor_id)
        if current.released:
            if expected_version not in (current.version-1,current.version):
                raise RunError("STATE_CONFLICT", "La versión del trabajo cambió.")
            return current
        if current.cancellation is not None and current.cancellation["status"] == "CANCELLED":
            raise RunError("STATE_CONFLICT", "La cancelación cerró este trabajo; el pedido ya está libre.")
        if current.version != expected_version or not current.terminal or not current.supervisor_stopped:
            raise RunError("STATE_CONFLICT", "El trabajo debe tener cierre seguro y versión vigente.")
        if current.confirmation is not None:
            raise RunError("STATE_CONFLICT", "El trabajo tiene una elección que requiere otro ciclo.")
        if any(e.eligible for e in current.executions):
            from .run_uow import SqlOrdersBatch
            SqlOrdersBatch(self.session).transition(current.problem.order_ids,"OPTIMIZADO","PENDIENTE")
        row.comparison_snapshot = {**row.comparison_snapshot,"released_at":now().isoformat(),
            "released_by":actor_id,"released_selection_id":current.selected_execution_id}
        row.id_ejecucion_seleccionada = None
        row.comparison_version += 1
        self.session.flush()
        return self.get(identifier)

    def select(self, identifier, execution_id, expected_version, actor_id):
        row = self._lock(identifier)
        current = self.get_owned(identifier, actor_id)
        if (type(expected_version) is not int or current.version != expected_version
            or not current.terminal or not current.supervisor_stopped or current.released
            or current.confirmation is not None
            or current.cancellation is not None and current.cancellation["status"] == "CANCELLED"):
            raise RunError("STATE_CONFLICT", "La comparación no admite cambios en este estado o versión.")
        if type(execution_id) is not int or not any(
                e.execution_id == execution_id and e.eligible for e in current.executions):
            raise RunError("NOT_CONFIRMABLE", "Selecciona un resultado completo y guardado de esta comparación.")
        row.id_ejecucion_seleccionada = execution_id
        row.comparison_version += 1
        self.session.flush()
        return self.get(identifier)

    @staticmethod
    def _references(values, comparison_id, execution_id, method):
        references = tuple(VisualReferenceV2.from_record(v) if isinstance(v, dict) else v for v in values)
        if any(not isinstance(r, VisualReferenceV2) or (r.comparison_id, r.execution_id, r.method) != (
            comparison_id, execution_id, method) for r in references):
            raise ValueError("Cross-execution visual reference")
        if len({r.mask_ref for r in references}) != len(references):
            raise ValueError("Duplicate visual reference")
        return references

    def _read_execution(self, comparison_id, row, frozen, input_identity):
        data = row.patron_resultado
        envelope = {"profile", "comparison_id", "execution_id", "method", "dispatch_state", "snapshot",
                    "residual_rectangles", "visual_references"}
        if not isinstance(data, dict) or set(data) - {"confirmation", "frozen_input"} != envelope:
            raise ValueError("Invalid execution envelope")
        if (type(data["comparison_id"]) is not int or type(data["execution_id"]) is not int
                or (data["profile"], data["comparison_id"], data["execution_id"], data["method"]) != (
                    "comparison-v2", comparison_id, row.id_ejecucion, row.metodo)):
            raise ValueError("Execution snapshot belongs to another owner")
        refs = self._references(data["visual_references"], comparison_id, row.id_ejecucion, row.metodo)
        snapshot = data["snapshot"]
        payload = decode_comparison_result(snapshot, expected_method=row.metodo) if snapshot is not None else None
        if snapshot is not None and snapshot["snapshot_version"] == RESULT_SNAPSHOT_V4:
            binding = data.get("frozen_input")
            if (binding != input_identity or any(type(binding[key]) is not type(value)
                                                for key, value in input_identity.items())):
                raise ValueError("Result differs from its frozen input identity")
        elif "frozen_input" in data:
            raise ValueError("Unexpected frozen input identity")
        result = payload.result if payload else None
        policy = payload.residual_policy if payload else None
        if payload is None:
            if (data["dispatch_state"] not in ("QUEUED", "STARTING", "RUNNING") or row.estado != "EN_EJECUCION"
                    or row.completo or row.fecha_fin is not None or data["residual_rectangles"]):
                raise ValueError("Active execution contains terminal state")
        else:
            if data["dispatch_state"] != "TERMINATED" or row.fecha_fin is None:
                raise ValueError("Terminal result lacks its stop state")
            if row.estado != ("COMPLETADA" if result is not None else "FALLIDA") or row.completo != bool(result and result.complete):
                raise ValueError("SQL state/completeness differs from durable result")
            if result is not None and (result.problem != frozen.problem or result.computation_time_ms is None
                                      or result.placements and result.metrics is None):
                raise ValueError("Result differs from frozen input or lacks calculated metrics/time")
        if policy is not None and (policy.minimum_width_mm, policy.minimum_height_mm) != (
                frozen.minimum_width_mm, frozen.minimum_height_mm):
            raise ValueError("Result policy differs from frozen residual dimensions")
        residuals = tuple(ResidualRectangle(**{k: Decimal(v) if k in (
            "x_mm", "y_mm", "width_mm", "height_mm", "area_mm2") else v for k, v in item.items()})
            for item in data["residual_rectangles"])
        used = {(s.source.value, s.material_id, s.physical_unit_index) for s in result.materials_used} if result else set()
        if any((r.material_source, r.material_id, r.stock_unit_index) not in used for r in residuals):
            raise ValueError("Residual references an unowned source")
        if data.get("confirmation") is not None:
            result, residuals = confirmed_residual_view(result, residuals, data["confirmation"], versioned=policy is not None)
        return PersistedExecutionV2(execution_id=row.id_ejecucion, method=row.metodo, status=row.estado,
            result=result, residuals=residuals, diagnostic=payload.diagnostic if payload else None,
            failure_code=payload.diagnostic.termination_reason if payload and result is None else None,
            dispatch_state=data["dispatch_state"], visual_references=refs, residual_policy=policy)

    def _writable(self, comparison_id, expected_version):
        row = self.legacy._lock(comparison_id)
        current = self.get(comparison_id)
        if type(expected_version) is not int or current.version != expected_version or current.terminal:
            raise RunError("STATE_CONFLICT", "La comparación cambió o ya está cerrada.")
        return row, current

    def set_dispatch_state(self, comparison_id, execution_id, state, expected_version):
        row, _ = self._writable(comparison_id, expected_version)
        registered = self._require_write_claim(comparison_id)
        execution = self.legacy._execution(comparison_id, execution_id)
        data = execution.patron_resultado
        if (data["dispatch_state"], state) not in (("QUEUED", "STARTING"), ("STARTING", "RUNNING")):
            raise RunError("STATE_CONFLICT", "Transición de despacho inválida.")
        execution.patron_resultado = {**data, "dispatch_state": state}
        row.comparison_version += 1
        self.session.flush()
        if registered and state == "RUNNING":
            WorkerJobs(self.session).progress.append(comparison_id, "ENGINE_STARTED", execution_id=execution_id)
        return self.get(comparison_id)

    def _require_write_claim(self, identifier, *, without_dispatch=False):
        return WorkerJobs(self.session).require_owner_if_registered(identifier, self._verified_claims.get(identifier),
                                                                   without_dispatch=without_dispatch)

    def save_execution(self, comparison_id, execution_id, payload: ExecutionPayloadV2, residuals, expected_version,
                       *, without_dispatch=False):
        row, current = self._writable(comparison_id, expected_version)
        registered = self._require_write_claim(comparison_id, without_dispatch=without_dispatch)
        execution = self.legacy._execution(comparison_id, execution_id)
        if (execution.estado != "EN_EJECUCION" or not isinstance(payload, ExecutionPayloadV2)
                or payload.method != execution.metodo or payload.diagnostic is None
                or without_dispatch and (payload.result is not None or current.runtime.get("supervisor") is not None)
                or payload.result is not None and (payload.result.problem != current.problem
                    or execution.patron_resultado["dispatch_state"] != "RUNNING")):
            raise RunError("STATE_CONFLICT", "Resultado, motor o despacho no corresponde a la ejecución.")
        if payload.result is not None and payload.residual_policy != ResidualPolicy(
                version=ResidualPolicyVersion.CORRECTED, minimum_width_mm=current.minimum_width_mm,
                minimum_height_mm=current.minimum_height_mm):
            raise RunError("STATE_CONFLICT", "El resultado no acredita la política de cálculo vigente.")
        previous = next(e for e in current.executions if e.execution_id == execution_id)
        frozen_identity = dict(input_sha256=current.input_sha256, configuration_id=current.configuration_id,
                               configuration_version=current.configuration_version)
        execution.patron_resultado = self._record(comparison_id, execution, "TERMINATED", payload,
            residuals, previous.visual_references, frozen_identity=frozen_identity)
        execution.estado = "COMPLETADA" if payload.result is not None else "FALLIDA"
        execution.completo = bool(payload.result and payload.result.complete)
        execution.fecha_fin = now()
        row.comparison_version += 1
        if payload.result is not None:
            self._result_rows(execution_id, payload.result)
        self.session.flush()
        if registered and previous.dispatch_state == "RUNNING":
            WorkerJobs(self.session).progress.append(comparison_id, "ENGINE_FINISHED", execution_id=execution_id,
                                                    reason=payload.diagnostic.termination_reason)
        return self.get(comparison_id)

    def _result_rows(self, execution_id, result):
        quantities = {}
        for stock in result.materials_used:
            key = stock.source, stock.material_id
            quantities[key] = quantities.get(key, 0) + 1
        for (source, identifier), quantity in quantities.items():
            self.session.add(MaterialUtilizado(id_ejecucion=execution_id,
                id_plancha=identifier if source is MaterialSource.SHEET else None,
                id_retazo=identifier if source is MaterialSource.REMNANT else None, cantidad_utilizada=quantity))
        if result.metrics is not None:
            m = result.metrics
            self.session.add(MetricaEjecucion(id_ejecucion=execution_id, area_material_total_mm2=m.material_area_mm2,
                area_piezas_colocadas_mm2=m.placed_piece_area_mm2, aprovechamiento_pct=m.utilization_pct,
                merma_mm2=m.waste_mm2, retazo_recuperable_mm2=m.recoverable_remnant_mm2,
                planchas_nuevas_usadas=m.new_sheets_used, tiempo_computacional_ms=result.computation_time_ms))

    def save_visual_references(self, comparison_id, execution_id, references, expected_version):
        row, _ = self._writable(comparison_id, expected_version)
        self._require_write_claim(comparison_id)
        execution = self.legacy._execution(comparison_id, execution_id)
        try:
            refs = self._references(references, comparison_id, execution_id, execution.metodo)
        except (TypeError, ValueError) as error:
            raise RunError("STATE_CONFLICT", "La referencia visual no pertenece a esta ejecución.") from error
        data = {**execution.patron_resultado, "visual_references": [r.record() for r in refs]}
        canonical_json(data)
        execution.patron_resultado = data
        row.comparison_version += 1
        self.session.flush()
        return self.get(comparison_id)

    def save_supervised_visual_references(self, comparison_id, execution_id, references, token):
        """Hot visual path: lock ownership/version, never decode six result graphs."""
        row = self._lock(comparison_id)
        stored = row.comparison_snapshot or {}
        runtime = stored.get('runtime', {})
        if (row.criterio_seleccion_version != 'CMP-v2' or row.fecha_fin is not None
                or runtime.get('supervisor_stopped_at') is not None
                or (runtime.get('supervisor') or {}).get('token') != owner_token(token)):
            raise RunError('STATE_CONFLICT', 'La comparación ya no pertenece al supervisor activo.')
        WorkerJobs(self.session).require_owner_if_registered(comparison_id, token)
        execution = self._execution(comparison_id, execution_id)
        if execution.estado != 'EN_EJECUCION':
            raise RunError('STATE_CONFLICT', 'La ejecución ya terminó.')
        try:
            refs = self._references(references, comparison_id, execution_id, execution.metodo)
        except (TypeError, ValueError) as error:
            raise RunError('STATE_CONFLICT', 'La referencia visual no pertenece a esta ejecución.') from error
        data = {**execution.patron_resultado, 'visual_references': [r.record() for r in refs]}
        canonical_json(data)
        execution.patron_resultado = data
        row.comparison_version += 1
        self.session.flush()

    def get_visual_reference(self, comparison_id, execution_id, mask_ref):
        pair = self.session.execute(select(EjecucionOptimizacion.metodo,
            EjecucionOptimizacion.patron_resultado['visual_references']).where(
                EjecucionOptimizacion.id_optimizacion == comparison_id,
                EjecucionOptimizacion.id_ejecucion == execution_id)).first()
        references = self._references(pair[1], comparison_id, execution_id, pair[0]) if pair else ()
        reference = next((r for r in references if r.mask_ref == mask_ref), None)
        if reference is None:
            raise RunError("NOT_FOUND", "La referencia visual no pertenece a esta ejecución.")
        return reference

    def visual_scope_owned(self, comparison_id, actor_id, execution_id=None):
        """Authorize visual reads without selecting any execution result JSON."""
        row = self.session.execute(select(Optimizacion.fecha_fin,
            Optimizacion.comparison_snapshot['runtime']['supervisor_stopped_at']).where(
                Optimizacion.id_optimizacion == comparison_id,
                Optimizacion.id_usuario_ejecutor == actor_id,
                Optimizacion.criterio_seleccion_version == 'CMP-v2')).first()
        if row is None:
            raise RunError('NOT_FOUND', 'No se encontró la comparación v2.')
        if execution_id is not None:
            own = self.session.scalar(select(EjecucionOptimizacion.id_ejecucion).where(
                EjecucionOptimizacion.id_optimizacion == comparison_id,
                EjecucionOptimizacion.id_ejecucion == execution_id))
            if own is None: raise RunError('NOT_FOUND', 'La ejecución no pertenece a esta comparación.')
        return row[0] is not None and row[1] is not None

    def record_supervisor_stopped(self, comparison_id, stopped_at, expected_version, *, claim=None, closure="JOINED"):
        """Persist an internally observed fact; obtaining process proof belongs to B05."""
        row, current = self._writable(comparison_id, expected_version)
        if any(e.dispatch_state != "TERMINATED" for e in current.executions):
            raise RunError("STATE_CONFLICT", "Todavía hay ejecuciones sin resolver.")
        WorkerJobs(self.session).finish_if_registered(comparison_id, claim, closure=closure)
        stamp = _utc(stopped_at)
        cancellation = row.comparison_snapshot.get("cancellation")
        if cancellation is not None:
            cancelled = any(e.diagnostic is not None and
                e.diagnostic.termination_reason == "CANCELLED" for e in current.executions)
            cancellation = {**cancellation, "status":
                "CANCELLED" if cancelled else "COMPLETED_BEFORE_CANCEL",
                "verified_at": stamp.isoformat()}
        row.comparison_snapshot = {**row.comparison_snapshot, "runtime": {
            **row.comparison_snapshot["runtime"], "supervisor_stopped_at": stamp.isoformat()},
            **({"cancellation": cancellation} if cancellation is not None else {})}
        row.estado = ("COMPLETADA" if any(e.eligible for e in current.executions) else
                      "FALLIDA" if any(e.status == "FALLIDA" for e in current.executions) else "SIN_SOLUCION")
        row.fecha_fin = stamp
        row.comparison_version += 1
        self.session.flush()
        return self.get(comparison_id)

    def claim_supervisor(self, comparison_id, token, owner):
        row = self.legacy._lock(comparison_id)
        current = self.get(comparison_id)
        runtime = row.comparison_snapshot["runtime"]
        if (current.terminal or runtime.get("runtime_version") != 1 or runtime["supervisor"] is not None
            or any(e.dispatch_state != "QUEUED" for e in current.executions)):
            return False
        WorkerJobs(self.session).require_owner_if_registered(comparison_id, token)
        updated = {**runtime, "supervisor": dict(token=owner_token(token), identity=identity(owner))}
        if current.queue_version == 1:
            updated["owner_scope"] = process_scope()
        runtime_metadata(updated, [e.execution_id for e in current.executions])
        row.comparison_snapshot = {**row.comparison_snapshot, "runtime": updated}
        row.comparison_version += 1
        self.session.flush()
        return True

    def require_supervisor(self, comparison_id, token):
        row = self.legacy._lock(comparison_id)
        current = self.get(comparison_id)
        owner = current.runtime.get("supervisor")
        if owner is None or owner["token"] != owner_token(token):
            raise RunError("STATE_CONFLICT", "La comparación tiene otro dueño o no tiene identidad verificable.")
        WorkerJobs(self.session).require_owner_if_registered(comparison_id, token)
        self._verified_claims[comparison_id] = token
        return row, current

    def reset_proven_unstarted(self, comparison_id, claim):
        row, current = self.require_supervisor(comparison_id, claim)
        if (not isinstance(claim, RecoveredClaim) or current.cancellation or current.runtime["workers"]
                or any(e.dispatch_state != "QUEUED" for e in current.executions)):
            raise RunError("RECOVERY_BLOCKED", "La comparación ya contiene actividad del intento anterior.")
        runtime = {**row.comparison_snapshot["runtime"], "supervisor": None}
        runtime.pop("owner_scope", None)
        row.comparison_snapshot = {**row.comparison_snapshot, "runtime": runtime}
        row.comparison_version += 1
        WorkerJobs(self.session).requeue_proven(comparison_id, claim)

    def record_worker(self, comparison_id, execution_id, token, worker):
        row, current = self.require_supervisor(comparison_id, token)
        self.legacy._execution(comparison_id, execution_id)
        runtime = row.comparison_snapshot["runtime"]
        key = str(execution_id)
        workers = dict(runtime["workers"])
        if key in workers and workers[key] is not None and workers[key] != worker:
            raise RunError("STATE_CONFLICT", "La identidad del worker no puede sustituirse.")
        workers[key] = identity(worker) if worker is not None else None
        row.comparison_snapshot = {**row.comparison_snapshot, "runtime": {**runtime, "workers": workers}}
        row.comparison_version += 1
        self.session.flush()
        return self.get(comparison_id)


class SqlComparisonPersistenceUnitOfWork(SqlComparisonUnitOfWork):
    def __enter__(self):
        super().__enter__()
        self.comparisons_v2 = SqlComparisonV2Repository(self.session)
        from .comparison_confirmation import SqlComparisonV2ConfirmationRepository
        self.comparison_confirmation_v2 = SqlComparisonV2ConfirmationRepository(self.session, self.comparisons_v2)
        return self

    def consistent_snapshot(self, *, serializable=False):
        self.session.connection(execution_options={"isolation_level": "SERIALIZABLE" if serializable else "REPEATABLE READ"})

    def captured_configuration(self):
        from ..domain.problem import OptimizationConfig
        rows = self.session.scalars(select(Configuracion).where(Configuracion.vigente.is_(True))).all()
        if len(rows) != 1:
            raise RunError("CONFIG_CONFLICT", "Se requiere una configuración vigente única.")
        c = rows[0]
        self._captured_config = c
        try:
            config = OptimizationConfig(resolution_mm=c.resolucion_raster_mm, margin_mm=c.margen_mm,
                separation_mm=c.separacion_mm, angular_step_deg=c.paso_angular_grados)
        except (ValueError, TypeError) as error:
            raise RunError("CONFIG_CONFLICT", "La configuracion vigente no es valida.") from error
        return c.id_configuracion, c.version, config, c.ancho_min_retazo_mm, c.alto_min_retazo_mm

    def unfinished(self, *, legacy_only=False):
        # Standalone FF has a separate recovery procedure and no comparison
        # supervisor to reconcile. Keep malformed comparisons in this scan.
        query = select(Optimizacion.id_optimizacion).where(
            Optimizacion.estado == "EN_EJECUCION",
            or_(Optimizacion.comparison_snapshot != JSON.NULL,
                Optimizacion.criterio_seleccion_version.in_(("CMP-v1", "CMP-v2"))))
        if legacy_only:
            query = query.where(Optimizacion.criterio_seleccion_version != "CMP-v2",
                ~func.coalesce(Optimizacion.comparison_snapshot["worker_tracking"].as_string() == "1", False))
        return list(self.session.scalars(query.order_by(Optimizacion.id_optimizacion)))

    def recover_historical(self, comparison_id):
        row = self.session.get(Optimizacion, comparison_id)
        if row.comparison_snapshot and row.comparison_snapshot.get("comparison_snapshot_version") == 1:
            return self.comparisons.reconcile_stopped(comparison_id).terminal
        return None

    def __exit__(self, exc_type, exc, traceback):
        from ..application.comparison_acceptance_v2 import SnapshotConflict
        def conflict(error):
            return isinstance(error, DBAPIError) and (getattr(error.orig, "sqlstate", None) in ("40001", "40P01", "55P03")
                or getattr(error.orig, "sqlstate", None) == "23505" and getattr(
                    getattr(error.orig, "diag", None), "constraint_name", None) in
                    ("uq_optimizaciones_comparison_key", "uq_optimizaciones_ff_request_key"))
        try:
            result = super().__exit__(exc_type, exc, traceback)
        except DBAPIError as error:
            if conflict(error): raise SnapshotConflict() from error
            raise
        if conflict(exc): raise SnapshotConflict() from exc
        return result
