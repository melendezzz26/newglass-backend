"""NG-06 (P0): salida segura y auditada para trabajos en RECOVERY_BLOCKED.

Problema: un trabajo pasa a RECOVERY_BLOCKED cuando su heartbeat no se renueva
en 10 s. La recuperación automática original solo acepta como prueba de cierre
el mismo boot_id y el mismo namespace PID del dueño. En Heroku un dyno
reemplazado nunca los conserva, así que la plaza, los pedidos EN_OPTIMIZACION y
las protecciones de stock quedaban retenidos para siempre (comparación 89).

Por qué es seguro liberar sin esa prueba:
- El fencing por token y generación ya rechaza cualquier escritura de un dueño
  anterior: si el proceso antiguo siguiera vivo (partición de red), no podría
  guardar resultados, cambiar pedidos ni confirmar stock tras la liberación.
- Solo se libera tras un plazo muy superior al heartbeat (10 s) y al SIGKILL de
  Heroku (30 s): 60 s para el operador y 600 s para la liberación automática.
- Si el dueño está en ESTE mismo host y su proceso sigue vivo, nunca se libera.
- Ninguna liberación inventa resultados: los motores sin terminar quedan como
  WORKER_STOPPED, los completos se conservan y los pedidos vuelven a PENDIENTE
  (u OPTIMIZADO si algún motor ya tenía una solución completa).
- Cada liberación deja una fila en auditoria_operaciones con motivo y estado previo.
"""
from datetime import datetime, timedelta, timezone
import logging
import os

from sqlalchemy import func, select

from app.models import AuditoriaOperacion, OptimizationWorkerAttempt as Attempt
from app.models import OptimizationWorkerJob as Job
from ..application.comparison_v2_contracts import ExecutionDiagnostic, ExecutionPayloadV2
from ..application.errors import RunError
from .process_lifecycle import process_identity, process_scope
from .worker_jobs import HEARTBEAT_LIMIT, RecoveredClaim

logger = logging.getLogger(__name__)

OPERATOR_MIN_STALE_SECONDS = 60  # Igual en presentation/admin_routes.py
DEFAULT_AUTO_RELEASE_SECONDS = 600


def auto_release_seconds():
    """0 desactiva la liberación automática; por defecto 600 s (10 min)."""
    raw = os.getenv("NEWGLASS_RECOVERY_AUTO_RELEASE_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_AUTO_RELEASE_SECONDS
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError("NEWGLASS_RECOVERY_AUTO_RELEASE_SECONDS debe ser un entero.") from None
    if value != 0 and value < OPERATOR_MIN_STALE_SECONDS:
        raise RuntimeError("NEWGLASS_RECOVERY_AUTO_RELEASE_SECONDS debe ser 0 o al menos 60.")
    return value


def _owner_alive_here(attempt):
    """True only when the recorded owner is provably alive on this very host."""
    if attempt is None or not attempt.owner_identity:
        return False
    try:
        if attempt.owner_scope != process_scope():
            return False  # Another dyno or boot: its PID says nothing here.
        identity = dict(attempt.owner_identity)
        return process_identity(identity["pid"]) == identity
    except (OSError, KeyError, ValueError, TypeError):
        return False


def _lock_job(tx, comparison_id):
    job = tx.session.scalar(select(Job).where(Job.comparison_id == comparison_id)
                            .with_for_update().execution_options(populate_existing=True))
    if job is None:
        raise RunError("NOT_FOUND", "La optimización no tiene un trabajo operativo registrado.")
    now = tx.session.scalar(select(func.clock_timestamp()))
    return job, now


def _close_v2(tx, identifier, claim):
    _, current = tx.comparisons_v2.require_supervisor(identifier, claim)
    for execution in current.executions:
        if execution.dispatch_state != "TERMINATED":
            failure = ExecutionPayloadV2(method=execution.method, result=None, diagnostic=ExecutionDiagnostic(
                origin="SUPERVISOR", termination_reason="WORKER_STOPPED", statistics={"operator_released": 1}))
            current = tx.comparisons_v2.save_execution(identifier, execution.execution_id, failure, (),
                                                       current.version)
    eligible = any(e.eligible for e in current.executions) and current.cancellation is None
    tx.orders.transition(current.problem.order_ids, "EN_OPTIMIZACION", "OPTIMIZADO" if eligible else "PENDIENTE")
    tx.comparisons_v2.record_supervisor_stopped(identifier, datetime.now(timezone.utc), current.version,
                                                claim=claim, closure="OPERATOR_RELEASE")
    return {"orders": list(current.problem.order_ids), "orders_state": "OPTIMIZADO" if eligible else "PENDIENTE",
            "completed_engines": [e.method for e in current.executions if e.eligible]}


def _close_ff(tx, identifier, claim):
    run, _, _ = tx.runs.ff_worker_input(identifier)
    tx.runs.fail(identifier, "WORKER_STOPPED", claim=claim)
    tx.worker_jobs.finish_if_registered(identifier, claim, closure="OPERATOR_RELEASE")
    return {"orders": list(run.result.problem.order_ids), "orders_state": "PENDIENTE", "completed_engines": []}


def release_blocked(tx, comparison_id, *, reason, operator, actor_id=None,
                    min_stale_seconds=OPERATOR_MIN_STALE_SECONDS, action="LIBERAR_BLOQUEADO"):
    """Close one blocked job in the caller's transaction and record the audit row."""
    if not isinstance(reason, str) or len(reason.strip()) < 5:
        raise RunError("INVALID_INPUT", "Indica un motivo de al menos 5 caracteres.")
    if not isinstance(operator, str) or not operator.strip():
        raise RunError("INVALID_INPUT", "Indica quién realiza la liberación.")
    tx.comparisons_v2.lock_queue()
    job, now = _lock_job(tx, comparison_id)
    if job.state == "RUNNING" and job.heartbeat_at <= now - HEARTBEAT_LIMIT:
        tx.worker_jobs.block_stale()
        job, now = _lock_job(tx, comparison_id)
    if job.state != "RECOVERY_BLOCKED":
        raise RunError("STATE_CONFLICT", "Solo se liberan trabajos en RECOVERY_BLOCKED; este está en "
                       f"{job.state}.")
    stale = (now - job.heartbeat_at).total_seconds()
    if stale < min_stale_seconds:
        raise RunError("STATE_CONFLICT", f"El último heartbeat fue hace {int(stale)} s; espera al menos "
                       f"{min_stale_seconds} s antes de liberar.")
    attempt = tx.session.get(Attempt, (job.comparison_id, job.generation))
    if _owner_alive_here(attempt):
        raise RunError("RECOVERY_BLOCKED", "El proceso dueño sigue vivo en este servidor; detenlo antes.")
    claim = RecoveredClaim(job.owner_token, job.generation)
    previous = {"state": job.state, "kind": job.kind, "slot": job.slot, "generation": job.generation,
                "heartbeat_at": job.heartbeat_at.isoformat(), "stale_seconds": int(stale),
                "owner_scope": attempt.owner_scope if attempt is not None else None}
    if job.kind == "V2":
        outcome = _close_v2(tx, comparison_id, claim)
    elif job.kind == "FF":
        outcome = _close_ff(tx, comparison_id, claim)
    else:
        raise RunError("STATE_CONFLICT", "Los trabajos V1 heredados no se liberan con este procedimiento.")
    tx.session.add(AuditoriaOperacion(id_optimizacion=comparison_id, accion=action, motivo=reason.strip(),
                                      operador=operator.strip()[:100], id_usuario=actor_id,
                                      estado_anterior="RECOVERY_BLOCKED", detalle={**previous, **outcome}))
    tx.session.flush()
    logger.warning("worker_job_released comparison_id=%s action=%s operator=%s stale_seconds=%s",
                   comparison_id, action, operator.strip()[:100], int(stale))
    return {"comparison_id": comparison_id, **previous, **outcome}


def blocked_candidates(tx, older_than_seconds):
    cutoff = tx.session.scalar(select(func.clock_timestamp())) - timedelta(seconds=older_than_seconds)
    return tx.session.scalars(select(Job.comparison_id).where(
        Job.state == "RECOVERY_BLOCKED", Job.kind.in_(("V2", "FF")), Job.heartbeat_at <= cutoff)
        .order_by(Job.comparison_id)).all()


def auto_release_stale(tx):
    """Called by idle workers: release jobs whose owner vanished long ago (another dyno)."""
    threshold = auto_release_seconds()
    if not threshold:
        return []
    released = []
    for identifier in blocked_candidates(tx, threshold):
        attempt_scope = tx.session.scalar(select(Attempt.owner_scope).join(
            Job, (Job.comparison_id == Attempt.comparison_id) & (Job.generation == Attempt.generation))
            .where(Job.comparison_id == identifier))
        try:
            with tx.session.begin_nested():
                released.append(release_blocked(
                    tx, identifier, reason=f"Dueño sin heartbeat durante más de {threshold} s "
                    f"(ámbito {attempt_scope or 'desconocido'}).", operator="worker-automatico",
                    min_stale_seconds=threshold, action="LIBERACION_AUTOMATICA"))
        except RunError as error:
            logger.warning("worker_job_auto_release_skipped comparison_id=%s reason=%s", identifier, error.code)
    return released
