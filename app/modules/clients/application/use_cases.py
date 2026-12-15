from datetime import datetime, timezone

from app.modules.clients.application.dto import CreateClientData
from app.modules.clients.application.ports import ClientRepository, Clock
from app.modules.clients.domain.client import Client, NewClient
from app.modules.clients.domain.rules import is_valid_ruc, optional_text, required_text, validate_phone
from app.modules.clients.domain.errors import ClientNotFoundError, DocumentLookupNotConfiguredError, InvalidClientDataError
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
        if document_type == "RUC" and not is_valid_ruc(document_number):
            raise InvalidClientDataError(
                "El RUC no es válido: debe empezar con 10, 15, 16, 17 o 20 y su último dígito debe coincidir con el verificador de SUNAT.")
    validate_phone(phone)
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


def update_client(
    client_id: int, *, repository: ClientRepository, name: str | None = None,
    phone: str | None = None, phone_given: bool = False,
) -> Client:
    """Como en los ERP habituales: se corrigen nombre y teléfono; el documento no cambia.

    Cambiar el documento sería otro cliente y rompería el historial de sus pedidos.
    """
    changes = {}
    if name is not None:
        changes["name"] = required_text(name, "nombre_razon_social")
    if phone_given:
        phone = optional_text(phone, "telefono")
        validate_phone(phone)
        changes["phone"] = phone
    if not changes:
        raise InvalidClientDataError("Indica el nombre o el teléfono que quieres corregir.")
    client = repository.update(client_id, **changes)
    if client is None:
        raise ClientNotFoundError()
    return client


def validate_document(document_type: str, document_number: str) -> str:
    document_number = required_text(document_number, "numero_documento")
    if document_type not in ("DNI", "RUC"):
        raise InvalidClientDataError("El tipo de documento debe ser DNI o RUC.")
    length = 8 if document_type == "DNI" else 11
    if not re.fullmatch(rf"[0-9]{{{length}}}", document_number):
        raise InvalidClientDataError(f"El {document_type} debe contener exactamente {length} dígitos.")
    if document_type == "RUC" and not is_valid_ruc(document_number):
        raise InvalidClientDataError(
            "El RUC no es válido: debe empezar con 10, 15, 16, 17 o 20 y su último dígito debe coincidir con el verificador de SUNAT.")
    return document_number


def lookup_document(document_type: str, document_number: str, *, lookup) -> dict:
    """Autocompleta el nombre desde RENIEC (DNI) o SUNAT (RUC). Solo lee; no registra nada."""
    document_number = validate_document(document_type, document_number)
    if lookup is None:
        raise DocumentLookupNotConfiguredError()
    return lookup.find(document_type, document_number)
