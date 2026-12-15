from app.modules.clients.domain.errors import InvalidClientDataError


FIELD_LABELS = {
    "nombre_razon_social": "El nombre o razón social",
    "tipo_documento": "El tipo de documento",
    "numero_documento": "El número de documento",
    "telefono": "El celular",
    "document": "El documento",
    "query": "El texto de búsqueda",
}


def _label(field: str) -> str:
    return FIELD_LABELS.get(field, field)


def normalize_text(value: str, field: str) -> str:
    if not isinstance(value, str) or "\0" in value:
        raise InvalidClientDataError(f"{_label(field)} debe ser texto válido, sin caracteres nulos.")
    return value.strip()


def required_text(value: str, field: str) -> str:
    result = normalize_text(value, field)
    if not result:
        raise InvalidClientDataError(f"{_label(field)} no puede estar vacío.")
    return result


def optional_text(value: str | None, field: str) -> str | None:
    return None if value is None else normalize_text(value, field) or None


RUC_PREFIXES = ("10", "15", "16", "17", "20")
_RUC_WEIGHTS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)


def is_valid_ruc(number: str) -> bool:
    """RUC de SUNAT: 11 dígitos, prefijo de contribuyente válido y dígito verificador (módulo 11)."""
    if len(number) != 11 or not number.isdigit() or number[:2] not in RUC_PREFIXES:
        return False
    remainder = 11 - sum(int(digit) * weight for digit, weight in zip(number, _RUC_WEIGHTS)) % 11
    return {10: 0, 11: 1}.get(remainder, remainder) == int(number[10])


def validate_phone(phone: str | None) -> None:
    """Celular peruano: 9 dígitos que empiezan con 9."""
    if phone and (len(phone) != 9 or not phone.isdigit()):
        raise InvalidClientDataError("El teléfono/celular debe contener exactamente 9 dígitos.")
    if phone and not phone.startswith("9"):
        raise InvalidClientDataError("El celular debe empezar con 9.")
