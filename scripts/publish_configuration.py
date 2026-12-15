"""Publica una nueva versión de la configuración de corte con paso angular de 5°.

También sirve para fijar la separación de corte (ancho del disco, diamante o chorro
de agua entre piezas) y el margen del borde, en milímetros::

    python -m scripts.publish_configuration --responsable USUARIO_ADMIN --separacion 3 --margen 10

Se usa una sola vez en una base creada antes de TA-016, donde todo cálculo responde
"Sprint 2 requiere una configuración vigente con paso angular de 5°". Uso, desde
``backend/``::

    python -m scripts.publish_configuration --responsable USUARIO_ADMIN

Copia los demás parámetros de la versión vigente, la deja como histórica y crea
la nueva versión vigente. Si la vigente ya tiene 5°, no cambia nada.
"""
import argparse
import sys

CONFIRMATION_WORD = "PUBLICAR"


def _millimetres(text):
    from decimal import Decimal, InvalidOperation
    try:
        value = Decimal(text.replace(",", "."))
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Escribe un número en milímetros, por ejemplo 3 o 2.5.") from None
    if not value.is_finite() or value < 0 or value > 100 or value.as_tuple().exponent < -2:
        raise argparse.ArgumentTypeError("Usa un valor entre 0 y 100 mm con hasta 2 decimales.")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--responsable", required=True,
                        help="Usuario activo existente al que se atribuye la nueva versión.")
    parser.add_argument("--separacion", type=_millimetres, help="Separación de corte entre piezas, en mm.")
    parser.add_argument("--margen", type=_millimetres, help="Margen libre en el borde de la plancha, en mm.")
    args = parser.parse_args(argv)

    # Imports diferidos: la base se abre solo al ejecutar el comando.
    from app.modules.optimization.infrastructure.configuration_publication import (
        ConfigurationPublicationError, publish_angular_step_version,
    )
    from app.shared.database import SessionLocal, engine

    extra = "".join(f", {name} {value} mm" for name, value in (("separación", args.separacion),
                                                              ("margen", args.margen)) if value is not None)
    print(f"Se publicará una nueva versión de configuración con paso angular de 5°{extra}")
    print(f"en la base: {engine.url.database}")
    if input(f"Escribe {CONFIRMATION_WORD} para continuar: ").strip() != CONFIRMATION_WORD:
        print("Cancelado. No se modificó nada.")
        return 1
    try:
        with SessionLocal() as session:
            result = publish_angular_step_version(session, args.responsable,
                                                  separation_mm=args.separacion, margin_mm=args.margen)
    except ConfigurationPublicationError as error:
        print(f"No se publicó: {error}")
        return 1
    if not result.changed:
        print(f"La versión vigente ({result.current_version}) ya tiene esos valores. No se modificó nada.")
    else:
        print(f"Publicada la versión {result.current_version} con 5°{extra}. "
              f"La versión {result.previous_version} queda como histórica.")
    return 0


if __name__ == "__main__":
    sys.exit(main())