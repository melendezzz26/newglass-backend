"""Casos de uso de gestión de usuarios. No conocen FastAPI ni SQLAlchemy."""
from app.modules.users.domain.errors import (
    AdministratorRoleForbiddenError,
    DuplicateDniError,
    LastAdministratorError,
    RoleNotFoundError,
    SelfModificationError,
    UserNotFoundError,
)
from app.modules.users.domain.rules import (
    generate_access_username,
    normalize_name,
    validate_dni,
    validate_password,
)
from app.modules.users.domain.user import NewUser, Role, User, UserChanges

from .dto import CreateUserData, UpdateUserData
from .ports import Clock, PasswordHasher, UserRepository


ADMINISTRATOR_ROLE = "Administrador"


def _is_administrator_role(repository: UserRepository, role_id: int) -> bool:
    return any(role.role_id == role_id and role.name == ADMINISTRATOR_ROLE for role in repository.list_roles())


def list_roles(*, repository: UserRepository) -> list[Role]:
    return repository.list_roles()


def list_users(*, repository: UserRepository) -> list[User]:
    return repository.list_users()


def get_user(user_id: int, *, repository: UserRepository) -> User:
    user = repository.find_by_id(user_id)
    if user is None:
        raise UserNotFoundError()
    return user


def create_user(
    data: CreateUserData,
    *,
    repository: UserRepository,
    hash_password: PasswordHasher,
    now: Clock,
    can_manage_administrators: bool = True,
) -> User:
    """Valida los datos, genera el usuario de acceso y guarda la cuenta activa.

    NG-23: con ``can_manage_administrators=False`` (quien no tiene users.admins)
    no se puede crear una cuenta con el rol Administrador.
    """
    first_names = normalize_name(data.first_names, "nombres")
    last_names = normalize_name(data.last_names, "apellidos")
    dni = validate_dni(data.dni)
    password = validate_password(data.password)
    username = generate_access_username(first_names, dni)

    if not repository.role_exists(data.role_id):
        raise RoleNotFoundError("El rol indicado no existe.")
    if not can_manage_administrators and _is_administrator_role(repository, data.role_id):
        raise AdministratorRoleForbiddenError()
    if repository.dni_exists(dni):
        raise DuplicateDniError()

    return repository.add(
        NewUser(
            dni=dni,
            first_names=first_names,
            last_names=last_names,
            username=username,
            password_hash=hash_password(password),
            role_id=data.role_id,
            created_at=now(),
        )
    )


def update_user(
    user_id: int,
    data: UpdateUserData,
    *,
    acting_user_id: int,
    repository: UserRepository,
    hash_password: PasswordHasher,
    can_manage_administrators: bool = True,
) -> User:
    """Modifica nombres, apellidos, rol, contraseña o estado.

    NG-23: sin users.admins no se puede asignar el rol Administrador ni modificar
    a un Administrador existente; nadie puede dejar el sistema sin un
    Administrador activo.

    El DNI y el usuario de acceso no forman parte de los datos modificables.
    """
    user = get_user(user_id, repository=repository)

    first_names = None if data.first_names is None else normalize_name(data.first_names, "nombres")
    last_names = None if data.last_names is None else normalize_name(data.last_names, "apellidos")
    password = None if data.password is None else validate_password(data.password)

    if data.role_id is not None and not repository.role_exists(data.role_id):
        raise RoleNotFoundError("El rol indicado no existe.")

    # Quien administra no puede dejarse sin acceso: así siempre queda al menos
    # un Administrador activo.
    if user_id == acting_user_id:
        deactivates_self = data.is_active is False
        changes_own_role = data.role_id is not None and data.role_id != user.role_id
        if deactivates_self or changes_own_role:
            raise SelfModificationError()

    target_is_admin = _is_administrator_role(repository, user.role_id)
    becomes_admin = data.role_id is not None and _is_administrator_role(repository, data.role_id)
    if not can_manage_administrators and (target_is_admin or becomes_admin):
        raise AdministratorRoleForbiddenError()
    removes_admin = target_is_admin and user.is_active and (
        data.is_active is False or (data.role_id is not None and not becomes_admin))
    if removes_admin:
        active_admins = [u for u in repository.list_users() if u.is_active and u.role_name == ADMINISTRATOR_ROLE]
        if len(active_admins) <= 1:
            raise LastAdministratorError()

    return repository.update(
        user_id,
        UserChanges(
            first_names=first_names,
            last_names=last_names,
            role_id=data.role_id,
            password_hash=None if password is None else hash_password(password),
            is_active=data.is_active,
        ),
    )
