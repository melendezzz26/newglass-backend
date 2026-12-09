"""Retroalimentación del profesor (02/12): DNI/RUC y teléfono solo dígitos, también en la base."""
import pytest
import sqlalchemy as sa

from .postgres_support import new_database, upgrade

INSERT = sa.text("INSERT INTO clientes (tipo_documento, numero_documento, nombre_razon_social, telefono, "
                 "estado, fecha_registro) VALUES (:tipo, :numero, :nombre, :telefono, true, now())")


@pytest.mark.parametrize("tipo, numero, telefono, nombre", [
    ("DNI", "fdfdffre", None, "Cliente"), ("DNI", "7123456", None, "Cliente"),
    ("RUC", "2012345678A", None, "Cliente"), ("OTRO", "71234567", None, "Cliente"),
    ("DNI", "71234567", "bfdbdbg", "Cliente"), ("DNI", "71234567", None, "   "),
])
def test_database_rejects_documents_and_phones_with_letters(isolated_postgres, tipo, numero, telefono, nombre):
    with new_database(isolated_postgres) as engine:
        assert upgrade(engine, "head").returncode == 0
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as connection:
                connection.execute(INSERT, dict(tipo=tipo, numero=numero, telefono=telefono, nombre=nombre))
        with engine.begin() as connection:
            connection.execute(INSERT, dict(tipo="RUC", numero="20123456789", telefono="987654321", nombre="Válido"))
