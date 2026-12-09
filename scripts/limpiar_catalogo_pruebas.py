"""Retira de la vista los tipos de vidrio creados por pruebas en la base de staging.

El catálogo del sistema es el de SP-005 (TA-013): seis tipos y 28 combinaciones
tipo-espesor. Las corridas de QA que se ejecutaron contra staging dejaron tipos
extra que aparecen en el formulario de pedidos e inventario:

* ``QA corte <MMDDhhmmss>-fixed|adaptive`` y ``QA almacén ...``: laboratorio de
  autoscaling (26/11/2026).
* ``F2B-SYN-<hash>-<caso>-<espesor>``: aceptación sintética de la Fase 2B
  (08/12/2026), tras el merge del PR #25 del backend.

El script **no borra nada**. Marca como inactivos (``estado = false``) esos tipos
y las planchas y retazos que los usan. Así dejan de salir en el formulario
(que ya filtra ``estado``) y en el stock compatible del optimizador. Los pedidos,
piezas, optimizaciones y movimientos quedan intactos como evidencia.

Por defecto es DRY-RUN. Con ``--aplicar`` escribe en una sola transacción y
guarda el estado anterior de cada fila en el informe JSON, que sirve para
deshacer con ``--revertir``.

Uso, desde la raíz del backend con ``DATABASE_URL`` apuntando a la base:
    python -m scripts.limpiar_catalogo_pruebas                         # dry-run
    python -m scripts.limpiar_catalogo_pruebas --aplicar --informe limpieza.json
    python -m scripts.limpiar_catalogo_pruebas --revertir limpieza.json

Los tipos que no son del catálogo y tampoco siguen un patrón de prueba conocido
se informan como ``otro`` y no se tocan, salvo que se pase ``--incluir-otros``.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Pieza, Plancha, Retazo, TipoVidrio, TipoVidrioEspesor

# SP-005 / migración 1c8754481a08: única fuente del catálogo correcto.
CATALOGO_SP005: dict[str, tuple[Decimal, ...]] = {
    "Incoloro": tuple(Decimal(v) for v in ("3", "4", "5.5", "6", "8", "10", "12")),
    "Bronce": tuple(Decimal(v) for v in ("4", "5.5", "6", "8", "10")),
    "Gris": tuple(Decimal(v) for v in ("4", "5.5", "6", "8", "10")),
    "Catedral": tuple(Decimal(v) for v in ("3", "3.5", "5")),
    "Reflejante": tuple(Decimal(v) for v in ("4", "5.5", "6", "8")),
    "Espejo": tuple(Decimal(v) for v in ("2", "3", "4", "6")),
}

PATRONES_PRUEBA: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("qa-autoscaling", re.compile(r"^QA (corte|almacén|almacen) \d{10}-(fixed|adaptive)$")),
    ("fase-2b-sintetico", re.compile(r"^F2B-SYN-[0-9a-f]{6,}-[A-Z0-9]+-\d+$")),
    ("qa-generico", re.compile(r"^QA[ _-]", re.IGNORECASE)),
)


def clasificar(nombre: str) -> str:
    """Devuelve ``catalogo``, el nombre del patrón de prueba u ``otro``."""
    if nombre in CATALOGO_SP005:
        return "catalogo"
    for origen, patron in PATRONES_PRUEBA:
        if patron.match(nombre):
            return origen
    return "otro"


@dataclass
class TipoInforme:
    id_tipo_vidrio: int
    nombre: str
    origen: str
    estado_antes: bool
    planchas: int
    planchas_activas: int
    retazos: int
    retazos_activos: int
    piezas: int
    pedidos: int
    afectado: bool = False


@dataclass
class Informe:
    modo: str
    generado: str
    catalogo_faltante: list[str] = field(default_factory=list)
    tipos: list[TipoInforme] = field(default_factory=list)
    # Estado previo para --revertir: {"tipos": {id: bool}, "planchas": {...}, "retazos": {...}}
    estado_previo: dict[str, dict[str, bool]] = field(
        default_factory=lambda: {"tipos": {}, "planchas": {}, "retazos": {}})

    def resumen(self) -> dict[str, int]:
        afectados = [t for t in self.tipos if t.afectado]
        return {
            "tipos_fuera_de_catalogo": sum(t.origen != "catalogo" for t in self.tipos),
            "tipos_fuera_de_catalogo_activos": sum(t.origen != "catalogo" and t.estado_antes for t in self.tipos),
            "tipos_afectados": len(afectados),
            "planchas_desactivadas": len(self.estado_previo["planchas"]),
            "retazos_desactivados": len(self.estado_previo["retazos"]),
            "pedidos_que_los_usan": sum(t.pedidos for t in afectados),
        }

    def to_json(self) -> str:
        data = asdict(self)
        data["resumen"] = self.resumen()
        return json.dumps(data, ensure_ascii=False, indent=2)


def verificar_catalogo(session: Session) -> list[str]:
    """Lista lo que falta del catálogo SP-005 (tipo inactivo o combinación ausente)."""
    faltante: list[str] = []
    tipos = {t.nombre: t for t in session.scalars(
        select(TipoVidrio).where(TipoVidrio.nombre.in_(CATALOGO_SP005)))}
    for nombre, espesores in CATALOGO_SP005.items():
        tipo = tipos.get(nombre)
        if tipo is None:
            faltante.append(f"{nombre}: no existe")
            continue
        if not tipo.estado:
            faltante.append(f"{nombre}: inactivo")
        presentes = set(session.scalars(select(TipoVidrioEspesor.espesor_mm)
                                        .where(TipoVidrioEspesor.id_tipo_vidrio == tipo.id_tipo_vidrio)))
        for espesor in espesores:
            if espesor not in presentes:
                faltante.append(f"{nombre} {espesor} mm: combinación ausente")
    return faltante


def _conteo(session: Session, columna, *filtros) -> int:
    return session.scalar(select(func.count()).select_from(columna.table).where(*filtros)) or 0


def limpiar(session: Session, *, aplicar: bool, incluir_otros: bool = False) -> Informe:
    """Analiza y, si ``aplicar``, desactiva tipos de prueba y su stock. No hace commit."""
    informe = Informe(modo="aplicar" if aplicar else "dry-run",
                      generado=datetime.now(timezone.utc).isoformat())
    informe.catalogo_faltante = verificar_catalogo(session)
    for tipo in session.scalars(select(TipoVidrio).order_by(TipoVidrio.id_tipo_vidrio)):
        origen = clasificar(tipo.nombre)
        tid = tipo.id_tipo_vidrio
        fila = TipoInforme(
            id_tipo_vidrio=tid, nombre=tipo.nombre, origen=origen, estado_antes=bool(tipo.estado),
            planchas=_conteo(session, Plancha.id_plancha, Plancha.id_tipo_vidrio == tid),
            planchas_activas=_conteo(session, Plancha.id_plancha, Plancha.id_tipo_vidrio == tid,
                                     Plancha.estado.is_(True)),
            retazos=_conteo(session, Retazo.id_retazo, Retazo.id_tipo_vidrio == tid),
            retazos_activos=_conteo(session, Retazo.id_retazo, Retazo.id_tipo_vidrio == tid,
                                    Retazo.estado.is_(True)),
            piezas=_conteo(session, Pieza.id_pieza, Pieza.id_tipo_vidrio == tid),
            pedidos=session.scalar(select(func.count(func.distinct(Pieza.id_pedido)))
                                   .where(Pieza.id_tipo_vidrio == tid)) or 0,
        )
        objetivo = origen != "catalogo" and (origen != "otro" or incluir_otros)
        if objetivo:
            fila.afectado = bool(tipo.estado or fila.planchas_activas or fila.retazos_activos)
            if aplicar and fila.afectado:
                if tipo.estado:
                    informe.estado_previo["tipos"][str(tid)] = True
                    tipo.estado = False
                for plancha in session.scalars(select(Plancha).where(
                        Plancha.id_tipo_vidrio == tid, Plancha.estado.is_(True))):
                    informe.estado_previo["planchas"][str(plancha.id_plancha)] = True
                    plancha.estado = False
                for retazo in session.scalars(select(Retazo).where(
                        Retazo.id_tipo_vidrio == tid, Retazo.estado.is_(True))):
                    informe.estado_previo["retazos"][str(retazo.id_retazo)] = True
                    retazo.estado = False
        informe.tipos.append(fila)
    session.flush()
    return informe


def revertir(session: Session, estado_previo: dict[str, dict[str, bool]]) -> dict[str, int]:
    """Restaura el ``estado`` guardado por ``--aplicar``. No hace commit."""
    modelos = {"tipos": TipoVidrio, "planchas": Plancha, "retazos": Retazo}
    restaurados = {}
    for clave, modelo in modelos.items():
        cambios = estado_previo.get(clave, {})
        for pk, estado in cambios.items():
            fila = session.get(modelo, int(pk))
            if fila is None:
                raise RuntimeError(f"{clave} {pk} ya no existe; no se revierte nada.")
            fila.estado = bool(estado)
        restaurados[clave] = len(cambios)
    session.flush()
    return restaurados


def imprimir(informe: Informe, out) -> None:
    print(f"Modo: {'APLICAR (escribe)' if informe.modo == 'aplicar' else 'DRY-RUN (no escribe)'}", file=out)
    if informe.catalogo_faltante:
        print("Catálogo SP-005 incompleto: " + "; ".join(informe.catalogo_faltante), file=out)
    else:
        print("Catálogo SP-005 completo: 6 tipos activos y 28 combinaciones.", file=out)
    print(f"{'ID':>4}  {'Origen':<18} {'Activo':<6} {'Planchas':>8} {'Retazos':>7} {'Pedidos':>7}  "
          "Acción  Nombre", file=out)
    for t in informe.tipos:
        if t.origen == "catalogo":
            accion = "-"
        elif t.origen == "otro" and not t.afectado:
            accion = "revisar"
        else:
            accion = "desact." if t.afectado else "ya inac."
        print(f"{t.id_tipo_vidrio:>4}  {t.origen:<18} {'sí' if t.estado_antes else 'no':<6} "
              f"{t.planchas_activas:>3}/{t.planchas:<4} {t.retazos_activos:>3}/{t.retazos:<3} {t.pedidos:>7}  "
              f"{accion:<7} {t.nombre}", file=out)
    print("Resumen: " + json.dumps(informe.resumen(), ensure_ascii=False), file=out)


def main(argv=None, *, session_factory=None, out=sys.stdout) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--aplicar", action="store_true", help="Escribe los cambios (por defecto solo informa).")
    modo.add_argument("--revertir", metavar="INFORME", help="Restaura el estado guardado en un informe JSON.")
    parser.add_argument("--incluir-otros", action="store_true",
                        help="Desactiva también tipos fuera de catálogo sin patrón de prueba conocido.")
    parser.add_argument("--informe", help="Ruta del informe JSON; '-' lo imprime por la salida estándar.")
    args = parser.parse_args(argv)
    if args.aplicar and not args.informe:
        parser.error("--aplicar exige --informe para poder revertir después")
    if session_factory is None:
        from app.shared.database.session import SessionLocal
        session_factory = SessionLocal

    with session_factory() as session:
        if args.revertir:
            with open(args.revertir, encoding="utf-8") as fh:
                previo = json.load(fh)["estado_previo"]
            restaurados = revertir(session, previo)
            session.commit()
            print(f"Revertido: {json.dumps(restaurados, ensure_ascii=False)}", file=out)
            return 0
        informe = limpiar(session, aplicar=args.aplicar, incluir_otros=args.incluir_otros)
        if args.aplicar:
            session.commit()
        else:
            session.rollback()
    imprimir(informe, out)
    if args.informe:
        if args.informe == "-":
            print(informe.to_json(), file=out)
        else:
            with open(args.informe, "w", encoding="utf-8") as fh:
                fh.write(informe.to_json() + "\n")
            print(f"Informe JSON: {args.informe}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
