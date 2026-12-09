"""NG-11 y NG-06: vía administrativa separada para trabajos de otros usuarios.

Las rutas de comparación siguen aisladas por propietario (404 a cualquier otro
usuario, incluido el Administrador). Estas rutas aparte exigen el permiso nuevo
``optimization.supervise`` (solo Administrador por defecto), piden un motivo y
dejan traza en ``auditoria_operaciones``. Nunca confirman ni eligen un resultado
en nombre de otro: solo ven el estado y liberan.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from ..application.errors import RunError
from .comparison_v2_routes import get_comparison_v2_uow
from .run_auth import run_permission
from .run_routes import RunRoute

Id = Annotated[int, Path(gt=0, le=2147483647)]
router = APIRouter(prefix="/admin", route_class=RunRoute, tags=["Supervisión de optimización"])
supervise = run_permission("optimization.supervise")
# Mismo valor que stale_release.OPERATOR_MIN_STALE_SECONDS; los modelos se importan
# dentro de cada ruta para que la API arranque sin abrir la base (test_lazy_db_import).
OPERATOR_MIN_STALE_SECONDS = 60


class SupervisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    motivo: str = Field(min_length=5, max_length=500)


class SupervisedJob(BaseModel):
    comparison_id: int
    owner_user_id: int
    owner_username: str | None
    state: Literal["WAITING", "RUNNING", "RECOVERY_BLOCKED", "OPTIMIZADO"]
    order_ids: list[int]
    heartbeat_age_seconds: int | None
    releasable: bool


class SupervisionOverview(BaseModel):
    jobs: list[SupervisedJob]
    operator_min_stale_seconds: int


@router.get("/jobs", response_model=SupervisionOverview)
def overview(user=Depends(supervise), uow=Depends(get_comparison_v2_uow)):
    """Trabajos en cola, en curso o bloqueados, y comparaciones con pedidos aún en OPTIMIZADO."""
    from app.models import OptimizationWorkerJob as Job, Optimizacion, OptimizacionPedido, Pedido, Usuario
    with uow() as tx:
        session = tx.session
        now = session.scalar(select(func.clock_timestamp()))
        orders = {}
        for comparison_id, order_id in session.execute(select(OptimizacionPedido.id_optimizacion,
                                                              OptimizacionPedido.id_pedido)):
            orders.setdefault(comparison_id, []).append(order_id)
        jobs = []
        active = session.execute(select(Job, Optimizacion.id_usuario_ejecutor, Usuario.usuario)
            .join(Optimizacion, Optimizacion.id_optimizacion == Job.comparison_id)
            .join(Usuario, Usuario.id_usuario == Optimizacion.id_usuario_ejecutor)
            .where(Job.state != "TERMINAL").order_by(Job.comparison_id)).all()
        for job, owner, username in active:
            age = int((now - job.heartbeat_at).total_seconds()) if job.heartbeat_at is not None else None
            state = "RECOVERY_BLOCKED" if job.state == "RUNNING" and age is not None and age >= 10 else job.state
            jobs.append(SupervisedJob(comparison_id=job.comparison_id, owner_user_id=owner, owner_username=username,
                state=state, order_ids=sorted(orders.get(job.comparison_id, [])), heartbeat_age_seconds=age,
                releasable=state == "RECOVERY_BLOCKED" and age is not None and age >= OPERATOR_MIN_STALE_SECONDS))
        # Latest CMP-v2 comparison per order that is still OPTIMIZADO (awaiting its owner's decision).
        stuck = session.execute(select(Optimizacion.id_optimizacion, Optimizacion.id_usuario_ejecutor, Usuario.usuario)
            .join(OptimizacionPedido, OptimizacionPedido.id_optimizacion == Optimizacion.id_optimizacion)
            .join(Pedido, Pedido.id_pedido == OptimizacionPedido.id_pedido)
            .join(Usuario, Usuario.id_usuario == Optimizacion.id_usuario_ejecutor)
            .where(Pedido.estado == "OPTIMIZADO", Optimizacion.criterio_seleccion_version == "CMP-v2",
                   Optimizacion.fecha_fin.is_not(None))
            .distinct().order_by(Optimizacion.id_optimizacion)).all()
        seen = {job.comparison_id for job in jobs}
        for comparison_id, owner, username in stuck:
            if comparison_id in seen:
                continue
            current = tx.comparisons_v2.get(comparison_id)
            if current.released or current.confirmation is not None:
                continue
            jobs.append(SupervisedJob(comparison_id=comparison_id, owner_user_id=owner, owner_username=username,
                state="OPTIMIZADO", order_ids=sorted(orders.get(comparison_id, [])), heartbeat_age_seconds=None,
                releasable=True))
    return SupervisionOverview(jobs=jobs, operator_min_stale_seconds=OPERATOR_MIN_STALE_SECONDS)


@router.post("/comparisons/{comparison_id}/release-blocked")
def release_blocked_job(comparison_id: Id, request: SupervisionRequest, user=Depends(supervise),
                        uow=Depends(get_comparison_v2_uow)):
    """Libera un trabajo bloqueado de cualquier usuario: plaza, pedidos y stock protegido."""
    from ..infrastructure.stale_release import release_blocked
    with uow() as tx:
        return release_blocked(tx, comparison_id, reason=request.motivo, operator=user.username,
                               actor_id=user.user_id)


@router.post("/comparisons/{comparison_id}/release-orders")
def release_orders(comparison_id: Id, request: SupervisionRequest, user=Depends(supervise),
                   uow=Depends(get_comparison_v2_uow)):
    """Devuelve a PENDIENTE los pedidos de una comparación terminada y no confirmada de otro usuario."""
    from app.models import AuditoriaOperacion, Optimizacion
    with uow() as tx:
        row = tx.session.get(Optimizacion, comparison_id)
        if row is None or row.criterio_seleccion_version != "CMP-v2":
            raise RunError("NOT_FOUND", "No se encontró la comparación.")
        current = tx.comparisons_v2.get(comparison_id)
        if current.released:
            raise RunError("STATE_CONFLICT", "Los pedidos de esta comparación ya fueron liberados.")
        owner = row.id_usuario_ejecutor
        released = tx.comparisons_v2.release(comparison_id, owner, current.version)
        tx.session.add(AuditoriaOperacion(id_optimizacion=comparison_id, accion="LIBERAR_PEDIDOS",
            motivo=request.motivo.strip(), operador=user.username[:100], id_usuario=user.user_id,
            estado_anterior="OPTIMIZADO", detalle={"owner_user_id": owner,
                                                   "orders": list(current.problem.order_ids)}))
        tx.session.flush()
        return {"comparison_id": comparison_id, "owner_user_id": owner, "orders": list(current.problem.order_ids),
                "orders_state": "PENDIENTE", "version": released.version}
