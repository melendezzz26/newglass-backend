"""Activa el worker V2 separado (política ``pilot``) en una base remota, una sola vez.

El frontend publicado usa comparaciones V2 (``VITE_OPTIMIZATION_MODE=distributed-v2``) y
el proceso ``worker`` se niega a arrancar si la política no está activada. Una base
nueva nace con ``pilot = false`` y ``python -m app.modules.optimization.worker_v2
--enable-pilot`` solo acepta PostgreSQL local, así que en Heroku no había forma
soportada de activarlo. Uso::

    heroku run python -m scripts.activar_worker_v2 -a <app>

Reutiliza ``enable_pilot`` (bloquea la cola y rechaza cálculos legacy abiertos).
Si ya está activo no cambia nada. No activa el modo mixto ni cambia plazas.
"""
import argparse
import sys

CONFIRMATION_WORD = "ACTIVAR"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--yes", action="store_true", help="No pedir confirmación por teclado.")
    args = parser.parse_args(argv)

    from functools import partial

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import sessionmaker

    from app.modules.optimization.application.errors import RunError
    from app.modules.optimization.infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
    from app.modules.optimization.infrastructure.worker_jobs import enable_pilot
    from app.shared.config import database_engine_options, database_url

    url = database_url()
    target = make_url(url)
    if target.get_backend_name() != "postgresql":
        print("El worker V2 requiere PostgreSQL.")
        return 1
    print(f"Se activará el worker V2 separado en la base {target.database} de {target.host}.")
    if not args.yes and input(f"Escribe {CONFIRMATION_WORD} para continuar: ").strip() != CONFIRMATION_WORD:
        print("Cancelado. No se modificó nada.")
        return 1
    engine = create_engine(url, **{**database_engine_options(url), "pool_size": 1, "max_overflow": 0})
    try:
        with SqlComparisonPersistenceUnitOfWork(sessionmaker(engine)) as tx:
            adopted = enable_pilot(tx)
    except RunError as error:
        print(f"No se activó ({error.code}): {error.message}")
        return 1
    finally:
        engine.dispose()
    print(f"Worker V2 activo. Comparaciones en espera adoptadas: {adopted}. "
          "Ahora escala el proceso: heroku ps:scale worker=1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
