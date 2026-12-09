import hashlib
import json
import logging

from fastapi import APIRouter, Depends, File, HTTPException, Path, Request, Response, status, Query, UploadFile
from fastapi.encoders import jsonable_encoder
from datetime import date
from typing import Optional
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from .schemas import (
    CreateOrderRequest, CreateOrderResponse, ImportPreviewResponse, ImportValidateRequest,
    OrderResponse, UpdateOrderRequest,
)
from ..application.bulk_import import ImportFileError, PreviewImportUseCase
from ..infrastructure.spreadsheet_reader import file_name, read_rows
from ..application.use_cases import CreateOrderUseCase, GetOrderUseCase, ListOrdersUseCase, UpdateOrderUseCase, CancelOrderUseCase
from ..domain.exceptions import (
    InvalidOrderException,
    InvalidGeometryException,
    OrderNotFoundException,
    OrderStateConflictException,
)
from .dependencies import get_create_order_use_case, get_order_use_case, get_list_orders_use_case, get_update_order_use_case, get_cancel_order_use_case
from app.modules.authentication.presentation.dependencies import require_permission
from app.modules.authentication.domain.user import AuthenticatedUser


class OrderRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validate_request(request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                # Overflowing JSON numbers (e.g. 1e400) parse as infinity.
                # Do not echo input: non-finite values cannot be JSON encoded.
                detail = [{key: item[key] for key in ("loc", "msg", "type")}
                          for item in error.errors()]
                raise HTTPException(status_code=422, detail=detail) from error

        return validate_request


router = APIRouter(prefix="/api/orders", tags=["Pedidos"], route_class=OrderRoute)
logger = logging.getLogger(__name__)

permiso_ver_pedidos = require_permission("orders.view")
permiso_crear_pedidos = require_permission("orders.create")
permiso_editar_pedidos = require_permission("orders.update")
permiso_cancelar_pedidos = require_permission("orders.cancel")

@router.post("", response_model=CreateOrderResponse, status_code=status.HTTP_201_CREATED)

def create_order(
    request: CreateOrderRequest,
    user: AuthenticatedUser = Depends(permiso_crear_pedidos),
    use_case: CreateOrderUseCase = Depends(get_create_order_use_case),
):
    try:
        piezas_dict = [p.model_dump() for p in request.piezas]
        id_pedido = use_case.execute(
            id_usuario=user.user_id,
            piezas_raw=piezas_dict,
            id_cliente=request.id_cliente,
        )
        return CreateOrderResponse(id_pedido=id_pedido, id_cliente=request.id_cliente, estado="PENDIENTE")
    except InvalidOrderException as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except InvalidGeometryException as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        logger.exception("Order creation failed")
        raise HTTPException(status_code=500, detail="No se pudo guardar el pedido. Inténtalo otra vez.") from e

# HU-018: importación masiva. Ningún endpoint de importación escribe en la base de datos.
MAX_IMPORT_FILE_BYTES = 1024 * 1024


def _preview(archivo, rows, skip_header=True):
    try:
        return PreviewImportUseCase().execute(archivo, rows, skip_header)
    except ImportFileError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error


@router.post("/import/preview", response_model=ImportPreviewResponse)
def preview_import(
    archivo: UploadFile = File(...),
    _user: AuthenticatedUser = Depends(permiso_crear_pedidos),
):
    content = archivo.file.read(MAX_IMPORT_FILE_BYTES + 1)
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail="El archivo supera el tamaño máximo de 1 MB.")
    try:
        rows = read_rows(archivo.filename, content)
    except ImportFileError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    return _preview(file_name(archivo.filename), rows)


@router.post("/import/validate", response_model=ImportPreviewResponse)
def validate_import(
    request: ImportValidateRequest,
    _user: AuthenticatedUser = Depends(permiso_crear_pedidos),
):
    # Las filas ya vienen de una vista previa: ninguna es de títulos, aunque no tenga números.
    return _preview(file_name(request.archivo), [(row.fila, row.texto) for row in request.filas], skip_header=False)

def _weak_etag(payload) -> str:
    """ETag débil del contenido exacto de la página (mismo filtro, mismo orden)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return 'W/"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32] + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    candidates = {value.strip() for value in header.split(",")}
    # Comparación débil (RFC 9110 §8.8.3.2): W/"x" equivale a "x".
    return "*" in candidates or etag in candidates or etag.removeprefix("W/") in candidates


@router.get("")
def list_orders(
    request: Request,
    response: Response,
    page: int = Query(1, ge=1, description="Número de página"),
    limit: int = Query(10, ge=1, le=100, description="Registros por página"),
    estado: Optional[str] = Query(None, description="Filtrar por estado del pedido"),
    cliente: Optional[str] = Query(None, description="Filtrar por nombre de cliente"),
    fecha: Optional[date] = Query(None, description="Filtrar por fecha exacta (YYYY-MM-DD)"),
    user: AuthenticatedUser = Depends(permiso_ver_pedidos),
    use_case: ListOrdersUseCase = Depends(get_list_orders_use_case)
):
    """Lista paginada con validación condicional (ETag / If-None-Match).

    El tablero de optimización consulta los pedidos pendientes cada 15 s. Si la
    página no cambió, la API responde 304 sin cuerpo: el navegador conserva su
    copia, no se serializa ni transfiere la lista y la UI no vuelve a pintar.
    """
    try:
        payload = jsonable_encoder(use_case.execute(page=page, limit=limit, estado=estado, cliente=cliente, fecha=fecha))
    except Exception as e:
        logger.exception("Order list retrieval failed")
        raise HTTPException(status_code=500, detail="No se pudieron cargar los pedidos.") from e
    etag = _weak_etag(payload)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Authorization"}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return payload

@router.get("/{id_pedido}", response_model=OrderResponse)
def get_order(
    id_pedido: int = Path(gt=0, le=2147483647),
    user: AuthenticatedUser = Depends(permiso_ver_pedidos),
    use_case: GetOrderUseCase = Depends(get_order_use_case),
):
    try:
        return use_case.execute(id_pedido)
    except OrderNotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        logger.exception("Order retrieval failed")
        raise HTTPException(status_code=500, detail="No se pudo consultar el pedido. Inténtalo otra vez.") from e

@router.put("/{id_pedido}", status_code=status.HTTP_200_OK)
def update_order(
    request: UpdateOrderRequest,
    id_pedido: int = Path(gt=0, le=2147483647),
    user: AuthenticatedUser = 	Depends(permiso_editar_pedidos),
    use_case: UpdateOrderUseCase = Depends(get_update_order_use_case),
):
    try:
        piezas_dict = [p.model_dump() for p in request.piezas]
        use_case.execute(id_pedido=id_pedido, piezas_raw=piezas_dict)
        return {"message": "Pedido actualizado exitosamente", "id_pedido": id_pedido}
    except OrderNotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except OrderStateConflictException as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except InvalidOrderException as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except InvalidGeometryException as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        logger.exception("Order update failed")
        raise HTTPException(status_code=500, detail="No se pudo actualizar el pedido. Inténtalo otra vez.") from e

@router.delete("/{id_pedido}", status_code=status.HTTP_200_OK)
def delete_order(
    id_pedido: int = Path(gt=0, le=2147483647),
    user: AuthenticatedUser = Depends(permiso_cancelar_pedidos),
    use_case: CancelOrderUseCase = Depends(get_cancel_order_use_case),
):
    try:
        use_case.execute(id_pedido=id_pedido)
        return {"message": "Pedido cancelado exitosamente", "id_pedido": id_pedido}
    except OrderNotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except OrderStateConflictException as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except InvalidOrderException as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        logger.exception("Order cancellation failed")
        raise HTTPException(status_code=500, detail="No se pudo cancelar el pedido.") from e
