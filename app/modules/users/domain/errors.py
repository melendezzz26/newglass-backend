"""Errores del módulo de usuarios. No dependen de HTTP ni de la base."""


class InvalidUserDataError(ValueError):
    """Algún dato del usuario no cumple las reglas (nombre, DNI, contraseña o rol)."""


class RoleNotFoundError(InvalidUserDataError):
    """El rol indicado no existe."""


class DuplicateDniError(Exception):
    """Ya existe un usuario con ese DNI."""


class UserNotFoundError(Exception):
    """No existe un usuario con ese identificador."""


class SelfModificationError(Exception):
    """Un Administrador intentó desactivarse o cambiar su propio rol."""


class RoleNotRegisteredError(Exception):
    """No existe un rol con ese identificador (S1-RBAC, 404)."""


class UnknownPermissionError(Exception):
    """Se pidió asignar un código que no está en el catálogo de permisos (RN-06, 422)."""


class ProtectedPermissionError(Exception):
    """Se intentó quitar al Administrador un permiso protegido (RN-05, 409)."""


class AdministratorRoleForbiddenError(Exception):
    """NG-23: crear o promover Administradores exige el permiso users.admins (403)."""


class LastAdministratorError(Exception):
    """NG-23: la operación dejaría el sistema sin ningún Administrador activo (409)."""
