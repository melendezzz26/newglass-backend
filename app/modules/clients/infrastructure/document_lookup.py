"""Consulta de DNI (RENIEC) y RUC (SUNAT) a través de Decolecta.

RENIEC y SUNAT no publican una API abierta: se usa un proveedor con token
(``DECOLECTA_TOKEN``). Sin token la consulta queda deshabilitada y el registro
manual sigue funcionando igual.
"""
import os
import threading
import time

import httpx

from app.modules.clients.domain.errors import DocumentLookupError, DocumentNotFoundError

BASE_URL = "https://api.decolecta.com/v1"
TIMEOUT_SECONDS = 6.0
# El plan gratuito de Decolecta trae pocas consultas al mes: cada número ya
# consultado se reutiliza durante una semana (y uno inexistente, un día).
FOUND_TTL_SECONDS = 7 * 24 * 3600
NOT_FOUND_TTL_SECONDS = 24 * 3600
MAX_CACHED = 2000
_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}
_cache_lock = threading.Lock()


def _cached(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry[0] <= time.monotonic():
            _cache.pop(key, None)
            return None
        return entry


def _remember(key, value, ttl):
    with _cache_lock:
        if len(_cache) >= MAX_CACHED:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic() + ttl, value)


class DecolectaDocumentLookup:
    def __init__(self, token: str, client: httpx.Client | None = None):
        self._token = token
        self._client = client

    @classmethod
    def from_environment(cls):
        token = os.getenv("DECOLECTA_TOKEN", "").strip()
        return cls(token) if token else None

    def find(self, document_type: str, number: str) -> dict:
        if self._client is not None:  # cliente inyectado (pruebas): sin memoria compartida
            return self._query(document_type, number)
        key = (document_type, number)
        entry = _cached(key)
        if entry is not None:
            if entry[1] is None:
                raise DocumentNotFoundError()
            return dict(entry[1])
        try:
            result = self._query(document_type, number)
        except DocumentNotFoundError:
            _remember(key, None, NOT_FOUND_TTL_SECONDS)
            raise
        _remember(key, dict(result), FOUND_TTL_SECONDS)
        return result

    def _query(self, document_type: str, number: str) -> dict:
        path = "/reniec/dni" if document_type == "DNI" else "/sunat/ruc"
        client = self._client or httpx.Client(timeout=TIMEOUT_SECONDS)
        try:
            response = client.get(BASE_URL + path, params={"numero": number},
                                  headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"})
        except httpx.HTTPError as error:
            raise DocumentLookupError() from error
        finally:
            if self._client is None:
                client.close()
        if response.status_code in (400, 404, 422):
            raise DocumentNotFoundError()
        if response.status_code != 200:
            raise DocumentLookupError()
        try:
            data = response.json()
        except ValueError as error:
            raise DocumentLookupError() from error
        if not isinstance(data, dict):
            raise DocumentLookupError()
        if document_type == "DNI":
            parts = [data.get("first_name"), data.get("first_last_name"), data.get("second_last_name")]
            name = " ".join(str(part).strip() for part in parts if part and str(part).strip()) or str(data.get("full_name") or "").strip()
            if not name:
                raise DocumentNotFoundError()
            return {"nombre_razon_social": name[:150], "estado": None, "condicion": None, "direccion": None}
        name = str(data.get("razon_social") or "").strip()
        if not name:
            raise DocumentNotFoundError()
        return {"nombre_razon_social": name[:150],
                "estado": str(data["estado"])[:40] if data.get("estado") else None,
                "condicion": str(data["condicion"])[:40] if data.get("condicion") else None,
                "direccion": _address(data)}


def _address(data: dict) -> str | None:
    """Dirección fiscal de SUNAT: calle y luego distrito, provincia y departamento."""
    parts = [data.get("direccion"), data.get("distrito"), data.get("provincia"), data.get("departamento")]
    text = " - ".join(str(part).strip() for part in parts if part and str(part).strip() not in ("", "-"))
    return text[:250] or None
