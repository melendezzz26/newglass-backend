from typing import List, Dict, Any
from decimal import Decimal
from app.modules.clients.application.ports import ClientLookup
from .ports import OrderMutationResult, OrderRepositoryPort
from ..domain.geometry import GeometryValidator, describe_piece, fits_in_sheet, validate_minimum_extent
from ..domain.limits import MAX_ORDER_UNITS
from ..domain.exceptions import (
    InvalidGeometryException,
    InvalidOrderException,
    OrderNotFoundException,
    OrderStateConflictException,
)
from datetime import date

def validate_order_quantities(pieces):
    total = 0
    for piece in pieces:
        quantity = piece.get("cantidad")
        if type(quantity) is not int or not 1 <= quantity <= MAX_ORDER_UNITS:
            raise InvalidOrderException(f"La cantidad de cada pieza debe ser un entero entre 1 y {MAX_ORDER_UNITS}.")
        total += quantity
        if total > MAX_ORDER_UNITS:
            raise InvalidOrderException(f"El pedido no puede superar {MAX_ORDER_UNITS} unidades en total.")

def _name(repository, id_tipo_vidrio):
    name = repository.material_name(id_tipo_vidrio)
    return name if isinstance(name, str) and name.strip() else None


def _material_label(repository, id_tipo_vidrio, espesor_mm):
    name = _name(repository, id_tipo_vidrio)
    thickness = f"{Decimal(espesor_mm).normalize():f}"
    return f"{name} de {thickness} mm" if name else f"el vidrio seleccionado de {thickness} mm"


def invalid_material_message(repository, id_tipo_vidrio, espesor_mm):
    name = _name(repository, id_tipo_vidrio)
    thickness = f"{Decimal(espesor_mm).normalize():f}"
    if name:
        return f"El vidrio {name} no está disponible en {thickness} mm. Elige otro espesor."
    return "El tipo de vidrio seleccionado no existe o está inactivo. Elige otro."


def validate_pieces_fit(repository, piezas_validadas):
    """La pieza debe caber en alguna plancha o retazo registrado de su material.

    Si el material todavía no tiene planchas registradas no se bloquea (TA-036):
    el optimizador lo comprobará cuando llegue el stock.
    """
    sizes = {}
    for number, piece in enumerate(piezas_validadas, start=1):
        try:
            validate_minimum_extent(piece["geometria"])
        except ValueError as error:
            raise InvalidGeometryException(f"Pieza {number}: {error}") from error
        key = (piece["id_tipo_vidrio"], piece["espesor_mm"])
        if key not in sizes:
            found = repository.sheet_sizes(*key)
            sizes[key] = list(found) if isinstance(found, (list, tuple)) else []
        available = sizes[key]
        if not available or any(fits_in_sheet(piece["geometria"], w, h) for w, h in available):
            continue
        largest = max(available, key=lambda size: size[0] * size[1])
        raise InvalidGeometryException(
            f"La pieza {number} ({describe_piece(piece['geometria'])}) no cabe en ninguna plancha ni retazo "
            f"de {_material_label(repository, *key)}. La plancha más grande mide "
            f"{Decimal(largest[0]).normalize():f} × {Decimal(largest[1]).normalize():f} mm.")


class CreateOrderUseCase:
    def __init__(self, repository: OrderRepositoryPort, clients: ClientLookup):
        self.repository = repository
        self.clients = clients

    def execute(self, id_usuario: int, piezas_raw: List[Dict[str, Any]], *, id_cliente: int | None = None) -> int:
        if type(id_cliente) is not int or not 0 < id_cliente <= 2147483647:
            raise InvalidOrderException("Selecciona un cliente válido para registrar el pedido.")
        if not self.clients.exists(id_cliente):
            raise InvalidOrderException("El cliente seleccionado no existe. Busca o registra otro cliente.")
        if not piezas_raw:
            raise InvalidOrderException("El pedido debe contener al menos una pieza.")
        validate_order_quantities(piezas_raw)
        piezas_validadas = []
        parejas_validadas = set()

        for p in piezas_raw:
            id_tipo_vidrio = p.get("id_tipo_vidrio")
            espesor = p.get("espesor_mm")
            if type(id_tipo_vidrio) is not int or not 0 < id_tipo_vidrio <= 2147483647:
                raise InvalidOrderException("El tipo de vidrio de cada pieza debe ser un identificador válido.")
            if type(espesor) not in (int, float, Decimal):
                raise InvalidOrderException("El espesor de cada pieza debe ser numérico, finito y positivo.")
            espesor_mm = Decimal(str(espesor))
            if not espesor_mm.is_finite() or espesor_mm <= 0:
                raise InvalidOrderException("El espesor de cada pieza debe ser numérico, finito y positivo.")
            pareja = (id_tipo_vidrio, espesor_mm)
            if pareja not in parejas_validadas:
                if not self.repository.validate_catalog(id_tipo_vidrio, espesor_mm):
                    raise InvalidOrderException(invalid_material_message(self.repository, id_tipo_vidrio, espesor_mm))
                parejas_validadas.add(pareja)
            tipo_forma = p.get("tipo_forma")
            cantidad = p.get("cantidad", 0)
            if type(cantidad) is not int or not 0 < cantidad <= 2147483647:
                raise InvalidOrderException("La cantidad debe ser mayor a 0.")

            if tipo_forma == "RECTANGULO":
                w = p.get("width_mm", 0.0)
                h = p.get("height_mm", 0.0)
                try:
                    area = GeometryValidator.validate_rectangle(w, h)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = {"type": "RECTANGULO", "width_mm": w, "height_mm": h}
                geometria = {"type": "RECTANGULO", "width_mm": w, "height_mm": h}
                piezas_validadas.append({
                    "tipo_forma": "RECTANGULO",
                    "cantidad": cantidad,
                    "dimensiones": dimensiones,
                    "geometria": geometria,
                    "area_mm2": area
                })

            elif tipo_forma == "CIRCUNFERENCIA":
                r = p.get("radius_mm", 0.0)
                try:
                    area = GeometryValidator.validate_circle(r)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = {"type": "CIRCUNFERENCIA", "radius_mm": r}
                geometria = {"type": "CIRCUNFERENCIA", "radius_mm": r}
                piezas_validadas.append({
                    "tipo_forma": "CIRCUNFERENCIA",
                    "cantidad": cantidad,
                    "dimensiones": dimensiones,
                    "geometria": geometria,
                    "area_mm2": area
                })

            elif tipo_forma == "POLIGONO_CONVEXO":
                vertices = p.get("vertices_mm", [])
                try:
                    area = GeometryValidator.validate_convex_polygon(vertices)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = None
                geometria = {"type": "POLIGONO_CONVEXO", "vertices_mm": vertices}
                piezas_validadas.append({
                    "tipo_forma": "POLIGONO_CONVEXO",
                    "cantidad": cantidad,
                    "dimensiones": dimensiones,
                    "geometria": geometria,
                    "area_mm2": area
                })
            else:
                raise InvalidOrderException(f"Tipo de forma no soportado: {tipo_forma}")

            piezas_validadas[-1].update(id_tipo_vidrio=id_tipo_vidrio, espesor_mm=espesor_mm)

        # TA-036: registrar no exige stock. La consulta compatible pertenece
        # al flujo posterior de Optimization; el catálogo sí sigue validándose.
        validate_pieces_fit(self.repository, piezas_validadas)
        return self.repository.create_order(id_usuario, piezas_validadas, id_cliente=id_cliente)


class GetOrderUseCase:
    def __init__(self, repository: OrderRepositoryPort):
        self.repository = repository

    def execute(self, id_pedido: int) -> Dict[str, Any]:
        if type(id_pedido) is not int or not 0 < id_pedido <= 2147483647:
            raise InvalidOrderException("El identificador del pedido debe ser un entero positivo válido.")
        order = self.repository.get_order(id_pedido)
        if order is None:
            raise OrderNotFoundException("Pedido no encontrado.")
        return order

class ListOrdersUseCase:
    def __init__(self, repository: OrderRepositoryPort):
        self.repository = repository

    def execute(self, page: int, limit: int, estado: str | None = None, cliente: str | None = None, fecha: date | None = None) -> Dict[str, Any]:
        # Validaciones de paginación
        if page < 1: page = 1
        if limit < 1: limit = 10

        offset = (page - 1) * limit

        result = self.repository.list_orders(
            limit=limit,
            offset=offset,
            estado=estado,
            cliente=cliente,
            fecha=fecha
        )

        return {
            "items": result["items"],
            "total": result["total"],
            "page": page,
            "limit": limit,
            "total_pages": (result["total"] + limit - 1) // limit if limit > 0 else 0
        }

    # Agrega esta nueva clase al final del archivo
class UpdateOrderUseCase:
    def __init__(self, repository: OrderRepositoryPort):
        self.repository = repository

    def execute(self, id_pedido: int, piezas_raw: List[Dict[str, Any]]) -> None:
        validate_order_quantities(piezas_raw)
        if type(id_pedido) is not int or not 0 < id_pedido <= 2147483647:
            raise InvalidOrderException("El identificador del pedido debe ser un entero positivo válido.")

        # Validate the command before entering the repository transaction.
        if not piezas_raw:
            raise InvalidOrderException("El pedido debe contener al menos una pieza.")
        piezas_validadas = []
        parejas_validadas = set()

        for p in piezas_raw:
            id_tipo_vidrio = p.get("id_tipo_vidrio")
            espesor = p.get("espesor_mm")
            if type(id_tipo_vidrio) is not int or not 0 < id_tipo_vidrio <= 2147483647:
                raise InvalidOrderException("El tipo de vidrio de cada pieza debe ser un identificador válido.")
            if type(espesor) not in (int, float, Decimal):
                raise InvalidOrderException("El espesor de cada pieza debe ser numérico, finito y positivo.")
            espesor_mm = Decimal(str(espesor))
            if not espesor_mm.is_finite() or espesor_mm <= 0:
                raise InvalidOrderException("El espesor de cada pieza debe ser numérico, finito y positivo.")
            pareja = (id_tipo_vidrio, espesor_mm)
            if pareja not in parejas_validadas:
                if not self.repository.validate_catalog(id_tipo_vidrio, espesor_mm):
                    raise InvalidOrderException(invalid_material_message(self.repository, id_tipo_vidrio, espesor_mm))
                parejas_validadas.add(pareja)
            tipo_forma = p.get("tipo_forma")
            cantidad = p.get("cantidad", 0)
            if type(cantidad) is not int or not 0 < cantidad <= 2147483647:
                raise InvalidOrderException("La cantidad debe ser mayor a 0.")

            if tipo_forma == "RECTANGULO":
                w = p.get("width_mm", 0.0)
                h = p.get("height_mm", 0.0)
                try:
                    area = GeometryValidator.validate_rectangle(w, h)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = {"type": "RECTANGULO", "width_mm": w, "height_mm": h}
                geometria = {"type": "RECTANGULO", "width_mm": w, "height_mm": h}
                piezas_validadas.append({"tipo_forma": "RECTANGULO", "cantidad": cantidad, "dimensiones": dimensiones, "geometria": geometria, "area_mm2": area})

            elif tipo_forma == "CIRCUNFERENCIA":
                r = p.get("radius_mm", 0.0)
                try:
                    area = GeometryValidator.validate_circle(r)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = {"type": "CIRCUNFERENCIA", "radius_mm": r}
                geometria = {"type": "CIRCUNFERENCIA", "radius_mm": r}
                piezas_validadas.append({"tipo_forma": "CIRCUNFERENCIA", "cantidad": cantidad, "dimensiones": dimensiones, "geometria": geometria, "area_mm2": area})

            elif tipo_forma == "POLIGONO_CONVEXO":
                vertices = p.get("vertices_mm", [])
                try:
                    area = GeometryValidator.validate_convex_polygon(vertices)
                except ValueError as e:
                    raise InvalidGeometryException(str(e))

                dimensiones = None
                geometria = {"type": "POLIGONO_CONVEXO", "vertices_mm": vertices}
                piezas_validadas.append({"tipo_forma": "POLIGONO_CONVEXO", "cantidad": cantidad, "dimensiones": dimensiones, "geometria": geometria, "area_mm2": area})
            else:
                raise InvalidOrderException(f"Tipo de forma no soportado: {tipo_forma}")

            piezas_validadas[-1].update(id_tipo_vidrio=id_tipo_vidrio, espesor_mm=espesor_mm)

        # The repository's locked result is authoritative for existence/state.
        validate_pieces_fit(self.repository, piezas_validadas)
        result = self.repository.update_order(id_pedido, piezas_validadas)
        if result is OrderMutationResult.NOT_FOUND:
            raise OrderNotFoundException("Pedido no encontrado.")
        if result is OrderMutationResult.STATE_CONFLICT:
            raise OrderStateConflictException(
                "El pedido cambió de estado y ya no se puede editar."
            )

class CancelOrderUseCase:
    def __init__(self, repository: OrderRepositoryPort):
        self.repository = repository

    def execute(self, id_pedido: int) -> None:
        result = self.repository.cancel_order(id_pedido)
        if result is OrderMutationResult.NOT_FOUND:
            raise OrderNotFoundException("Pedido no encontrado.")
        if result is OrderMutationResult.STATE_CONFLICT:
            raise OrderStateConflictException(
                "El pedido cambió de estado y ya no se puede cancelar."
            )
