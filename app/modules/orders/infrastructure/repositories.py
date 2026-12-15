from typing import List, Dict, Any, Callable
from decimal import Decimal
from sqlalchemy.orm import Session
from sqlalchemy import select, null, func, delete, update, case
import os
from datetime import datetime, timedelta, timezone, date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from app.models import Pedido, Pieza, Plancha, Retazo, TipoVidrio, TipoVidrioEspesor, Cliente
from ..application.ports import OrderMutationResult, OrderRepositoryPort

def _business_timezone():
    """Zona horaria del negocio: el filtro por fecha usa el día que ve el usuario, no el día UTC."""
    try:
        return ZoneInfo(os.getenv("NEWGLASS_TIMEZONE", "America/Lima"))
    except (ZoneInfoNotFoundError, ValueError):
        return timezone(timedelta(hours=-5))  # Perú no usa horario de verano


def _local_day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=_business_timezone()).astimezone(timezone.utc)
    return start, start + timedelta(days=1)


class SQLAlchemyOrderRepository(OrderRepositoryPort):
    def __init__(self, session: Session):
        self.session = session

    def validate_catalog(self, id_tipo_vidrio: int, espesor_mm: Decimal) -> bool:
        stmt = select(TipoVidrioEspesor).join(TipoVidrio).where(
            TipoVidrio.estado.is_(True),
            TipoVidrioEspesor.id_tipo_vidrio == id_tipo_vidrio,
            TipoVidrioEspesor.espesor_mm == espesor_mm
        )
        result = self.session.execute(stmt).scalars().first()
        return result is not None

    def material_name(self, id_tipo_vidrio: int) -> str | None:
        return self.session.execute(
            select(TipoVidrio.nombre).where(TipoVidrio.id_tipo_vidrio == id_tipo_vidrio)).scalar_one_or_none()

    def sheet_sizes(self, id_tipo_vidrio: int, espesor_mm: Decimal) -> list[tuple[Decimal, Decimal]]:
        sheets = self.session.execute(select(Plancha.ancho_mm, Plancha.alto_mm).where(
            Plancha.id_tipo_vidrio == id_tipo_vidrio, Plancha.espesor_mm == espesor_mm).distinct()).all()
        remnants = self.session.execute(select(Retazo.geometria).where(
            Retazo.id_tipo_vidrio == id_tipo_vidrio, Retazo.espesor_mm == espesor_mm,
            Retazo.estado.is_(True))).scalars().all()
        sizes = [(Decimal(w), Decimal(h)) for w, h in sheets]
        for geometry in remnants:
            if isinstance(geometry, dict) and geometry.get("type") == "RECTANGULO":
                try:
                    sizes.append((Decimal(str(geometry["width_mm"])), Decimal(str(geometry["height_mm"]))))
                except (KeyError, ArithmeticError, ValueError):
                    continue
        return sizes

    def create_order(self, id_usuario: int, piezas: List[Dict[str, Any]], *, id_cliente: int) -> int:
        try:
            nuevo_pedido = Pedido(
                fecha_registro=datetime.now(timezone.utc),
                estado='PENDIENTE',
                id_usuario_registro=id_usuario,
                id_cliente=id_cliente,
            )
            self.session.add(nuevo_pedido)
            self.session.flush()

            for p in piezas:
                nueva_pieza = Pieza(
                    id_tipo_vidrio=p['id_tipo_vidrio'],
                    espesor_mm=p['espesor_mm'],
                    tipo_forma=p['tipo_forma'],
                    cantidad=p['cantidad'],
                    dimensiones=p['dimensiones'] if p['dimensiones'] is not None else null(),
                    geometria=p['geometria'],
                    area_mm2=p['area_mm2'],
                    id_pedido=nuevo_pedido.id_pedido
                )
                self.session.add(nueva_pieza)

            # Capture before commit expires ORM attributes: no second DB read
            # may turn a successful commit into a reported failure.
            id_pedido = nuevo_pedido.id_pedido
            self.session.commit()
            return id_pedido
        except Exception:
            self.session.rollback()
            raise

    def get_order(self, id_pedido: int) -> Dict[str, Any] | None:
        # Un SELECT ofrece una vista consistente de cabecera e hijos, sin lazy
        # loading ni objetos ORM escapando del adaptador de persistencia.
        rows = self.session.execute(
            select(Pedido, Pieza).outerjoin(Pieza, Pieza.id_pedido == Pedido.id_pedido)
            .where(Pedido.id_pedido == id_pedido).order_by(Pieza.id_pieza)
            .execution_options(populate_existing=True)
        ).all()
        if not rows:
            return None
        order = rows[0][0]
        return {
            "id_pedido": order.id_pedido,
            "fecha_registro": order.fecha_registro,
            "estado": order.estado,
            "id_usuario_registro": order.id_usuario_registro,
            "id_cliente": order.id_cliente,
            "piezas": [{
                "id_pieza": piece.id_pieza, "id_pedido": piece.id_pedido,
                "id_tipo_vidrio": piece.id_tipo_vidrio, "espesor_mm": piece.espesor_mm,
                "tipo_forma": piece.tipo_forma, "cantidad": piece.cantidad,
                "dimensiones": piece.dimensiones, "geometria": piece.geometria,
                "area_mm2": piece.area_mm2,
            } for _, piece in rows if piece is not None],
        }

    def start_optimization(self, id_pedido: int, validate: Callable[[dict], None]) -> OrderMutationResult:
        try:
            # CAS obtiene el bloqueo de escritura de cabecera. Releer DESPUÉS
            # evita validar piezas obsoletas si update/cancel ganó la carrera.
            # El cambio tentativo nunca es visible sin validación y commit.
            identifier = self.session.execute(
                update(Pedido)
                .where(Pedido.id_pedido == id_pedido, Pedido.estado == "PENDIENTE")
                .values(estado="EN_OPTIMIZACION")
                .returning(Pedido.id_pedido)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            if identifier is None:
                exists = self.session.execute(
                    select(Pedido.id_pedido).where(Pedido.id_pedido == id_pedido)
                ).scalar_one_or_none()
                self.session.rollback()
                return (OrderMutationResult.NOT_FOUND if exists is None
                        else OrderMutationResult.STATE_CONFLICT)
            validate(self.get_order(id_pedido))
            self.session.commit()
            return OrderMutationResult.UPDATED
        except Exception:
            self.session.rollback()
            raise

    def list_orders(self, limit: int, offset: int, estado: str | None = None, cliente: str | None = None, fecha: date | None = None) -> dict:

        conditions = []
        if estado:
            conditions.append(Pedido.estado == estado)
        if fecha:
            # Antes se comparaba el día UTC: un pedido registrado después de las 7 p. m. en Lima
            # aparecía en el filtro del día siguiente.
            start, end = _local_day_bounds(fecha)
            conditions.append(Pedido.fecha_registro >= start)
            conditions.append(Pedido.fecha_registro < end)
        if cliente:
            conditions.append(Cliente.nombre_razon_social.ilike(f"%{cliente}%"))

        # Consulta base
        stmt = select(Pedido, Cliente.nombre_razon_social).outerjoin(Cliente, Pedido.id_cliente == Cliente.id_cliente)
        count_stmt = select(func.count(Pedido.id_pedido)).outerjoin(Cliente, Pedido.id_cliente == Cliente.id_cliente)

        if conditions:
            stmt = stmt.where(*conditions)
            count_stmt = count_stmt.where(*conditions)

        # 1. Obtenemos el total de registros (para la paginación)
        total = self.session.execute(count_stmt).scalar() or 0

        # 2. Obtenemos los registros con límite y offset
        orden_prioridad = case(
            (Pedido.estado == "PENDIENTE", 1),
            (Pedido.estado == "EN_OPTIMIZACION", 2),
            (Pedido.estado == "OPTIMIZADO", 3),
            (Pedido.estado == "CONFIRMADO", 4),
            (Pedido.estado == "CANCELADO", 5),
            else_=6
        )

        stmt = stmt.order_by(
            orden_prioridad.asc(),
            Pedido.fecha_registro.desc(),
            Pedido.id_pedido.desc(),
        ).offset(offset).limit(limit)
        rows = self.session.execute(stmt).all()

        items = []
        for order, cliente_nombre in rows:
            items.append({
                "id_pedido": order.id_pedido,
                "fecha_registro": order.fecha_registro,
                "estado": order.estado,
                "cliente": cliente_nombre
            })

        return {"total": total, "items": items}

    def update_order(self, id_pedido: int, piezas: List[Dict[str, Any]]) -> OrderMutationResult:
        try:
            # Lock and recheck in the same transaction as replacing the pieces.
            order_state = self.session.execute(
                select(Pedido.estado).where(Pedido.id_pedido == id_pedido).with_for_update()
            ).scalar_one_or_none()
            if order_state is None:
                self.session.rollback()
                return OrderMutationResult.NOT_FOUND
            if order_state != "PENDIENTE":
                self.session.rollback()
                return OrderMutationResult.STATE_CONFLICT

            # The row lock prevents a concurrent state transition until commit.
            self.session.execute(delete(Pieza).where(Pieza.id_pedido == id_pedido))
            self.session.flush()

            # Insert the full replacement in the same transaction.
            for p in piezas:
                nueva_pieza = Pieza(
                    id_tipo_vidrio=p['id_tipo_vidrio'],
                    espesor_mm=p['espesor_mm'],
                    tipo_forma=p['tipo_forma'],
                    cantidad=p['cantidad'],
                    dimensiones=p['dimensiones'] if p['dimensiones'] is not None else null(),
                    geometria=p['geometria'],
                    area_mm2=p['area_mm2'],
                    id_pedido=id_pedido
                )
                self.session.add(nueva_pieza)

            # Touch the order row so the database trigger publishes one
            # "actualizado" event (GET /api/events) for the whole edit.
            self.session.execute(update(Pedido).where(Pedido.id_pedido == id_pedido)
                                 .values(estado=Pedido.estado))
            self.session.commit()
            return OrderMutationResult.UPDATED
        except Exception:
            self.session.rollback()
            raise

    def cancel_order(self, id_pedido: int) -> OrderMutationResult:
        try:
            order_state = self.session.execute(
                select(Pedido.estado).where(Pedido.id_pedido == id_pedido).with_for_update()
            ).scalar_one_or_none()
            if order_state is None:
                self.session.rollback()
                return OrderMutationResult.NOT_FOUND
            if order_state != "PENDIENTE":
                self.session.rollback()
                return OrderMutationResult.STATE_CONFLICT

            self.session.execute(
                update(Pedido)
                .where(Pedido.id_pedido == id_pedido)
                .values(estado="CANCELADO")
            )
            self.session.commit()
            return OrderMutationResult.UPDATED
        except Exception:
            self.session.rollback()
            raise
