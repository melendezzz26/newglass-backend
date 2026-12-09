"""NG-22: cierre de todas las sesiones de una cuenta incrementando su versión."""
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import Usuario


class SqlAlchemySessionRevoker:
    def __init__(self, db: Session) -> None:
        self._db = db

    def revoke_all(self, user_id: int) -> None:
        self._db.execute(update(Usuario).where(Usuario.id_usuario == user_id)
                         .values(sesion_version=Usuario.sesion_version + 1))
        self._db.commit()
