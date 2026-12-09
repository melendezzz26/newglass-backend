"""Rutas de gestión de usuarios: traducen HTTP a casos de uso y errores a códigos."""
from contextlib import contextmanager
from datetime import datetime, timezone

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.modules.authentication.domain.user import AuthenticatedUser
from app.modules.users.application import use_cases
from app.modules.users.application.dto import CreateUserData, UpdateUserData
from app.modules.users.application.ports import UserRepository
from app.modules.authentication.application.ports import PermissionReader
from app.modules.authentication.presentation.dependencies import get_permission_reader
from app.modules.users.domain.errors import (
    AdministratorRoleForbiddenError,
    LastAdministratorError,
    DuplicateDniError,
    InvalidUserDataError,
    SelfModificationError,
    UserNotFoundError,
)
from app.shared.security import hash_password

from .dependencies import get_user_repository, require_user_management, require_users_view
from .schemas import RoleResponse, UserCreateRequest, UserResponse, UserUpdateRequest

# Cada ruta exige un permiso del catálogo: users.view para consultar y
# users.manage para crear o editar (S1-RBAC, SPEC §4.4).
router = APIRouter(prefix="/api/users", tags=["Usuarios"])

# id_usuario es INTEGER en PostgreSQL: un valor fuera de rango llegaría a la base y
# provocaría un error 500. Se rechaza antes con 422, igual que roles_router.py.
UserId = Annotated[int, Path(gt=0, le=2147483647)]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def domain_errors_as_http():
    try:
        yield
    except InvalidUserDataError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error))
    except DuplicateDniError:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ya existe un usuario con ese DNI.")
    except SelfModificationError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "No puedes desactivar tu propia cuenta ni cambiar tu propio rol.",
        )
    except UserNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuario no encontrado.")
    except AdministratorRoleForbiddenError:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Solo quien tiene el permiso de administrar Administradores puede crear o modificar esa cuenta.")
    except LastAdministratorError:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Debe quedar al menos un Administrador activo en el sistema.")


def _can_manage_administrators(user: AuthenticatedUser, reader: PermissionReader) -> bool:
    return reader.role_has_permission(user.role, "users.admins")


@router.get("/roles", response_model=list[RoleResponse])
def list_roles(
    repository: UserRepository = Depends(get_user_repository),
    _=Depends(require_users_view),
):
    return [RoleResponse.from_domain(role) for role in use_cases.list_roles(repository=repository)]


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    data: UserCreateRequest,
    repository: UserRepository = Depends(get_user_repository),
    acting_user: AuthenticatedUser = Depends(require_user_management),
    permission_reader: PermissionReader = Depends(get_permission_reader),
):
    with domain_errors_as_http():
        user = use_cases.create_user(
            CreateUserData(
                first_names=data.nombres,
                last_names=data.apellidos,
                dni=data.dni,
                password=data.password,
                role_id=data.id_rol,
            ),
            repository=repository,
            hash_password=hash_password,
            now=_utc_now,
            can_manage_administrators=_can_manage_administrators(acting_user, permission_reader),
        )
    return UserResponse.from_domain(user)


@router.get("", response_model=list[UserResponse])
def list_users(
    repository: UserRepository = Depends(get_user_repository),
    _=Depends(require_users_view),
):
    return [UserResponse.from_domain(user) for user in use_cases.list_users(repository=repository)]


@router.get("/{id_usuario}", response_model=UserResponse)
def get_user(
    id_usuario: UserId,
    repository: UserRepository = Depends(get_user_repository),
    _=Depends(require_users_view),
):
    with domain_errors_as_http():
        return UserResponse.from_domain(use_cases.get_user(id_usuario, repository=repository))


@router.patch("/{id_usuario}", response_model=UserResponse)
def update_user(
    id_usuario: UserId,
    data: UserUpdateRequest,
    repository: UserRepository = Depends(get_user_repository),
    acting_user: AuthenticatedUser = Depends(require_user_management),
    permission_reader: PermissionReader = Depends(get_permission_reader),
):
    with domain_errors_as_http():
        user = use_cases.update_user(
            id_usuario,
            UpdateUserData(
                first_names=data.nombres,
                last_names=data.apellidos,
                role_id=data.id_rol,
                password=data.password,
                is_active=data.estado,
            ),
            acting_user_id=acting_user.user_id,
            repository=repository,
            hash_password=hash_password,
            can_manage_administrators=_can_manage_administrators(acting_user, permission_reader),
        )
    return UserResponse.from_domain(user)
