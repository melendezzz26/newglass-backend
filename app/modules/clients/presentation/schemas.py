from datetime import datetime

from pydantic import BaseModel, Field, StrictStr

from app.modules.clients.domain.client import Client


class ClientCreateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    nombre_razon_social: StrictStr = Field(max_length=150)
    tipo_documento: StrictStr = Field(max_length=10)
    numero_documento: StrictStr = Field(max_length=20)
    telefono: StrictStr | None = Field(default=None, max_length=20)


class ClientUpdateRequest(BaseModel):
    """Solo nombre y teléfono: el tipo y número de documento no se editan."""
    model_config = {"extra": "forbid"}

    nombre_razon_social: StrictStr | None = Field(default=None, max_length=150)
    telefono: StrictStr | None = Field(default=None, max_length=20)


class ClientResponse(BaseModel):
    id_cliente: int
    tipo_documento: str | None
    numero_documento: str | None
    nombre_razon_social: str
    telefono: str | None
    estado: bool
    fecha_registro: datetime

    @classmethod
    def from_domain(cls, client: Client) -> "ClientResponse":
        return cls(
            id_cliente=client.client_id,
            tipo_documento=client.document_type,
            numero_documento=client.document_number,
            nombre_razon_social=client.name,
            telefono=client.phone,
            estado=client.is_active,
            fecha_registro=client.created_at,
        )


class DocumentLookupResponse(BaseModel):
    nombre_razon_social: str
    estado: str | None = None
    condicion: str | None = None
    direccion: str | None = None
