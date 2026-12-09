"""Comando de operador para listar y liberar trabajos en RECOVERY_BLOCKED (NG-06).

Uso (por ejemplo con ``heroku run``):

    python -m app.modules.optimization.release_blocked --list
    python -m app.modules.optimization.release_blocked --comparison 89 \\
        --operator "Nombre Apellido" --reason "Dyno worker.1 reemplazado el 08/12 03:29 UTC"

Sin ``--yes`` solo muestra lo que haría. La liberación es auditada en
``auditoria_operaciones`` y respeta las salvaguardas de ``stale_release``.
"""
import argparse
import json
import logging
from functools import partial

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.shared.config import database_engine_options, database_url
from app.models import OptimizationWorkerJob as Job, Optimizacion
from .application.errors import RunError
from .infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
from .infrastructure.stale_release import OPERATOR_MIN_STALE_SECONDS, release_blocked


def list_blocked(tx):
    now = tx.session.scalar(select(func.clock_timestamp()))
    rows = tx.session.execute(select(Job, Optimizacion.id_usuario_ejecutor, Optimizacion.fecha_inicio)
        .join(Optimizacion, Optimizacion.id_optimizacion == Job.comparison_id)
        .where(Job.state.in_(("RUNNING", "RECOVERY_BLOCKED")))
        .order_by(Job.comparison_id)).all()
    return [{"comparison_id": job.comparison_id, "state": job.state, "kind": job.kind, "slot": job.slot,
             "owner_user_id": owner, "started_at": started.isoformat(),
             "heartbeat_age_seconds": int((now - job.heartbeat_at).total_seconds())}
            for job, owner, started in rows]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="Listar trabajos con plaza (RUNNING o RECOVERY_BLOCKED)")
    parser.add_argument("--comparison", type=int, help="Identificador de la optimización a liberar")
    parser.add_argument("--operator", help="Nombre de quien libera (queda en la auditoría)")
    parser.add_argument("--reason", help="Motivo de la liberación (mínimo 5 caracteres)")
    parser.add_argument("--min-stale-seconds", type=int, default=OPERATOR_MIN_STALE_SECONDS,
                        help="Antigüedad mínima del último heartbeat (mínimo 60)")
    parser.add_argument("--yes", action="store_true", help="Aplicar la liberación; sin esta opción es una simulación")
    args = parser.parse_args(argv)
    if not args.list and args.comparison is None:
        parser.error("Usa --list o indica --comparison.")
    if args.comparison is not None and (not args.operator or not args.reason):
        parser.error("La liberación exige --operator y --reason.")
    if args.min_stale_seconds < OPERATOR_MIN_STALE_SECONDS:
        parser.error(f"--min-stale-seconds no puede ser menor que {OPERATOR_MIN_STALE_SECONDS}.")
    logging.basicConfig(level=logging.INFO)
    url = database_url()
    options = database_engine_options(url)
    engine = create_engine(url, **{**options, "pool_size": 1, "max_overflow": 0})
    uow = partial(SqlComparisonPersistenceUnitOfWork, sessionmaker(engine))
    try:
        if args.list:
            with uow() as tx:
                print(json.dumps(list_blocked(tx), indent=2, ensure_ascii=False))
            if args.comparison is None:
                return 0
        try:
            with uow() as tx:
                outcome = release_blocked(tx, args.comparison, reason=args.reason, operator=args.operator,
                                          min_stale_seconds=args.min_stale_seconds)
                if not args.yes:
                    tx.session.rollback()
                    print("SIMULACIÓN (nada se guardó; repite con --yes para aplicar):")
            print(json.dumps(outcome, indent=2, ensure_ascii=False, default=str))
            return 0
        except RunError as error:
            print(f"No se liberó: {error.code}: {error}")
            return 2
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
