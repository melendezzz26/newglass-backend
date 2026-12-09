from typing import Annotated, Literal
from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field

PositiveNumber = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
Coordinate = Annotated[float, Field(strict=True, allow_inf_nan=False)]
PositiveId = Annotated[int, Field(strict=True, gt=0, le=2147483647)]


class InputSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


# piezas.espesor_mm es NUMERIC(4, 1): fuera de rango sería un 500, no un 422.
Thickness = Annotated[float, Field(strict=True, gt=0, le=999.9, allow_inf_nan=False)]


class PieceInput(InputSchema):
    id_tipo_vidrio: PositiveId
    espesor_mm: Thickness


class RectanguloSchema(PieceInput):
    tipo_forma: Literal["RECTANGULO"]
    cantidad: PositiveId
    width_mm: PositiveNumber
    height_mm: PositiveNumber


class CircunferenciaSchema(PieceInput):
    tipo_forma: Literal["CIRCUNFERENCIA"]
    cantidad: PositiveId
    radius_mm: PositiveNumber


class PoligonoConvexoSchema(PieceInput):
    tipo_forma: Literal["POLIGONO_CONVEXO"]
    cantidad: PositiveId
    vertices_mm: list[Annotated[list[Coordinate], Field(min_length=2, max_length=2)]] = Field(min_length=3, max_length=128)


PiezaSchema = Annotated[
    RectanguloSchema | CircunferenciaSchema | PoligonoConvexoSchema,
    Field(discriminator="tipo_forma"),
]


class UpdateOrderRequest(InputSchema):
    # Cada línea tiene al menos 1 unidad y el pedido admite 500 en total.
    piezas: list[PiezaSchema] = Field(min_length=1, max_length=500)


class CreateOrderRequest(UpdateOrderRequest):
    id_cliente: PositiveId


class CreateOrderResponse(BaseModel):
    id_pedido: int
    id_cliente: int
    estado: Literal["PENDIENTE"]


class PieceResponse(BaseModel):
    id_pieza: int
    id_pedido: int
    id_tipo_vidrio: int
    espesor_mm: Decimal
    tipo_forma: Literal["RECTANGULO", "CIRCUNFERENCIA", "POLIGONO_CONVEXO"]
    cantidad: int
    dimensiones: dict | None
    geometria: dict
    area_mm2: Decimal


class OrderResponse(BaseModel):
    id_pedido: int
    id_cliente: int | None
    fecha_registro: datetime
    estado: Literal["PENDIENTE", "EN_OPTIMIZACION", "OPTIMIZADO", "CONFIRMADO", "CANCELADO"]
    id_usuario_registro: int
    piezas: list[PieceResponse]


# HU-018: importación masiva (SPEC-HU-018 §7).
class ImportRowRequest(InputSchema):
    fila: PositiveId
    texto: str = Field(max_length=4000)


class ImportValidateRequest(InputSchema):
    archivo: str = Field(default="", max_length=255)
    filas: list[ImportRowRequest] = Field(min_length=1, max_length=500)


class ImportSummary(BaseModel):
    total: int
    validas: int
    observadas: int


class ImportRowResponse(BaseModel):
    fila: int
    texto: str
    estado: Literal["VALIDO", "OBSERVADO"]
    tipo_forma: Literal["RECTANGULO", "CIRCUNFERENCIA", "POLIGONO_CONVEXO"] | None
    cantidad: int | None
    medidas: dict | None
    causas: list[str]


class ImportPreviewResponse(BaseModel):
    archivo: str
    resumen: ImportSummary
    filas: list[ImportRowResponse]