from contextlib import contextmanager
import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.modules.authentication.presentation.dependencies import require_permission
from app.modules.clients.application import use_cases
from app.modules.clients.application.dto import CreateClientData
from app.modules.clients.application.ports import ClientRepository
from app.modules.clients.domain.errors import (
    ClientNotFoundError, DocumentLookupError, DocumentLookupNotConfiguredError, DocumentNotFoundError,
    DuplicateClientDocumentError, InvalidClientDataError,
)
from app.modules.clients.presentation.dependencies import get_client_repository, get_document_lookup
from app.modules.clients.presentation.schemas import ClientCreateRequest, ClientResponse, ClientUpdateRequest, DocumentLookupResponse

logger = logging.getLogger(__name__)


class ClientRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validate_request(request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                # Igual que Orders: no reflejar entradas arbitrarias, credenciales
                # rechazadas o números no finitos en la respuesta de validación.
                detail = [{key: item[key] for key in ("loc", "msg", "type")}
                          for item in error.errors()]
                raise HTTPException(status_code=422, detail=detail) from error

        return validate_request


router = APIRouter(
    prefix="/api/clients",
    tags=["Clientes"],
    route_class=ClientRoute,
)


@contextmanager
def client_errors_as_http():
    try:
        yield
    except InvalidClientDataError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ClientNotFoundError as error:
        raise HTTPException(status_code=404, detail="Cliente no encontrado.") from error
    except DocumentLookupNotConfiguredError as error:
        raise HTTPException(status_code=503, detail="La consulta a RENIEC/SUNAT no está configurada. Escribe el nombre a mano.") from error
    except DocumentNotFoundError as error:
        raise HTTPException(status_code=404, detail="No se encontró ese documento en RENIEC/SUNAT. Revisa el número o escribe el nombre a mano.") from error
    except DocumentLookupError as error:
        raise HTTPException(status_code=502, detail="RENIEC/SUNAT no respondió. Escribe el nombre a mano o inténtalo luego.") from error
    except DuplicateClientDocumentError as error:
        raise HTTPException(
            status_code=409, detail="Ya existe un cliente con ese tipo y número de documento.",
        ) from error
    except Exception as error:
        logger.exception("Client operation failed")
        raise HTTPException(
            status_code=500, detail="No se pudo completar la operación de clientes. Inténtalo otra vez.",
        ) from error


@router.post("", response_model=ClientResponse, status_code=status.HTTP_201_CREATED)
def create_client(
    data: ClientCreateRequest,
    repository: ClientRepository = Depends(get_client_repository),
    _=Depends(require_permission("orders.create")),
):
    with client_errors_as_http():
        client = use_cases.create_client(
            CreateClientData(
                name=data.nombre_razon_social,
                document_type=data.tipo_documento,
                document_number=data.numero_documento,
                phone=data.telefono,
            ),
            repository=repository,
        )
        return ClientResponse.from_domain(client)


@router.get("/lookup", response_model=DocumentLookupResponse, summary="Consultar nombre por DNI (RENIEC) o RUC (SUNAT)")
def lookup_document(
    tipo_documento: str = Query(max_length=10),
    numero_documento: str = Query(max_length=20),
    lookup=Depends(get_document_lookup),
    _=Depends(require_permission("orders.create")),
):
    with client_errors_as_http():
        return use_cases.lookup_document(tipo_documento, numero_documento, lookup=lookup)


@router.get("", response_model=list[ClientResponse])
def list_clients(
    document: str | None = Query(default=None, max_length=20, description="Número de documento exacto."),
    query: str | None = Query(default=None, max_length=150, description="Parte del nombre, sin distinguir mayúsculas."),
    repository: ClientRepository = Depends(get_client_repository),
        _=Depends(require_permission("orders.view")),
):
    with client_errors_as_http():
        return [ClientResponse.from_domain(client) for client in use_cases.list_clients(
            repository=repository, document=document, query=query,
        )]


@router.patch("/{id_cliente}", response_model=ClientResponse, summary="Corregir nombre o teléfono de un cliente")
def update_client(
    data: ClientUpdateRequest,
    id_cliente: int = Path(gt=0, le=2147483647),
    repository: ClientRepository = Depends(get_client_repository),
    _=Depends(require_permission("orders.create")),
):
    with client_errors_as_http():
        client = use_cases.update_client(
            id_cliente, repository=repository, name=data.nombre_razon_social,
            phone=data.telefono, phone_given="telefono" in data.model_fields_set,
        )
        return ClientResponse.from_domain(client)
