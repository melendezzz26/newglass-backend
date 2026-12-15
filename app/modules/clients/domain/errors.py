"""Errores del contrato de clientes."""


class InvalidClientDataError(ValueError):
    pass


class DuplicateClientDocumentError(Exception):
    pass


class ClientNotFoundError(Exception):
    pass


class DocumentLookupNotConfiguredError(Exception):
    pass


class DocumentNotFoundError(Exception):
    pass


class DocumentLookupError(Exception):
    pass
