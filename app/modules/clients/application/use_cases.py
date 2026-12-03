from datetime import datetime, timezone

from app.modules.clients.application.dto import CreateClientData
from app.modules.clients.application.ports import ClientRepository, Clock
from app.modules.clients.domain.client import Client, NewClient
from app.modules.clients.domain.rules import optional_text, required_text
from app.modules.clients.domain.errors import InvalidClientDataError
import re


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def create_client(
    data: CreateClientData, *, repository: ClientRepository, now: Clock = utc_now,
) -> Client:
    name = required_text(data.name, "nombre_razon_social")
    document_type = optional_text(data.document_type, "tipo_documento")
    document_number = optional_text(data.document_number, "numero_documento")
    phone = optional_text(data.phone, "telefono")
    if document_type not in ("DNI", "RUC"):
        raise InvalidClientDataError("El tipo de documento debe ser DNI o RUC.")
    if document_type:
        length = 8 if document_type == "DNI" else 11
        if not document_number or not re.fullmatch(rf"[0-9]{{{length}}}", document_number):
            raise InvalidClientDataError(f"El {document_type} debe contener exactamente {length} dígitos.")
    if phone and not re.fullmatch(r"[0-9]{9}", phone):
        raise InvalidClientDataError("El teléfono/celular debe contener exactamente 9 dígitos.")
    created_at = now()
    if not isinstance(created_at, datetime) or created_at.utcoffset() is None:
        raise ValueError("El reloj debe devolver una fecha con zona horaria.")
    return repository.add(NewClient(
        name=name,
        document_type=document_type,
        document_number=document_number,
        phone=phone,
        created_at=created_at.astimezone(timezone.utc),
    ))


def list_clients(
    *, repository: ClientRepository, document: str | None = None, query: str | None = None,
) -> list[Client]:
    if document is not None:
        document = required_text(document, "document")
        if not re.fullmatch(r"(?:[0-9]{8}|[0-9]{11})", document):
            raise InvalidClientDataError("Ingresa un DNI de 8 dígitos o un RUC de 11 dígitos.")
    return repository.list_clients(
        document=None if document is None else required_text(document, "document"),
        query=None if query is None else required_text(query, "query"),
    )
