"""SSE en PostgreSQL real: disparadores de eventos_sistema y fuente LISTEN/sondeo."""
from datetime import datetime, timezone
import time

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.modules.events.infrastructure.postgres_source import PostgresEventSource
from .postgres_support import new_database, upgrade


class CollectingBroker:
    subscriber_count = 1

    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(event)
        return 1


def seed(engine):
    with engine.begin() as connection:
        connection.execute(sa.text("INSERT INTO roles (nombre) VALUES ('Operario')"))
        connection.execute(sa.text(
            "INSERT INTO usuarios (dni, nombres, apellidos, usuario, password_hash, estado, fecha_creacion, id_rol) "
            "VALUES ('70000001', 'Ana', 'Prueba', 'O70000001', 'x', true, now(), "
            "(SELECT id_rol FROM roles WHERE nombre = 'Operario'))"))
        return connection.scalar(sa.text("SELECT id_usuario FROM usuarios"))


def new_order(engine, user_id):
    with engine.begin() as connection:
        return connection.scalar(sa.text(
            "INSERT INTO pedidos (fecha_registro, estado, id_usuario_registro) VALUES (:now, 'PENDIENTE', :user) "
            "RETURNING id_pedido"), {"now": datetime.now(timezone.utc), "user": user_id})


def events(engine):
    with engine.connect() as connection:
        return [(canal, datos) for canal, datos in connection.execute(sa.text(
            "SELECT canal, datos FROM eventos_sistema ORDER BY id_evento"))]


def test_triggers_record_order_life_cycle_and_skip_rolled_back_changes(isolated_postgres):
    with new_database(isolated_postgres) as engine:
        assert upgrade(engine, "head").returncode == 0
        user = seed(engine)
        order = new_order(engine, user)
        with engine.begin() as connection:
            connection.execute(sa.text("UPDATE pedidos SET estado = estado WHERE id_pedido = :id"), {"id": order})
            connection.execute(sa.text("UPDATE pedidos SET estado = 'EN_OPTIMIZACION' WHERE id_pedido = :id"), {"id": order})
        with pytest.raises(sa.exc.DBAPIError):
            with engine.begin() as connection:
                connection.execute(sa.text("UPDATE pedidos SET estado = 'CANCELADO' WHERE id_pedido = :id"), {"id": order})
                connection.execute(sa.text("SELECT 1/0"))
        with engine.begin() as connection:
            connection.execute(sa.text("UPDATE pedidos SET estado = 'CANCELADO' WHERE id_pedido = :id"), {"id": order})
        assert events(engine) == [
            ("pedido", {"id_pedido": order, "estado": "PENDIENTE", "accion": "creado"}),
            ("pedido", {"id_pedido": order, "estado": "PENDIENTE", "accion": "actualizado"}),
            ("pedido", {"id_pedido": order, "estado": "EN_OPTIMIZACION", "accion": "estado"}),
            ("pedido", {"id_pedido": order, "estado": "CANCELADO", "accion": "cancelado"}),
        ]
        with engine.connect() as connection:
            assert connection.scalar(sa.text(
                "SELECT relrowsecurity FROM pg_class WHERE relname = 'eventos_sistema'")) is True


@pytest.mark.parametrize("mode", ["listen", "poll"])
def test_source_delivers_committed_events_without_per_user_queries(isolated_postgres, monkeypatch, mode):
    monkeypatch.setenv("NEWGLASS_EVENTS_MODE", mode)
    monkeypatch.setenv("NEWGLASS_EVENTS_POLL_SECONDS", "1")
    with new_database(isolated_postgres) as engine:
        assert upgrade(engine, "head").returncode == 0
        user = seed(engine)
        broker = CollectingBroker()
        source = PostgresEventSource(broker, url=engine.url.render_as_string(hide_password=False),
                                     session_factory=sessionmaker(engine))
        source.start()
        try:
            deadline = time.monotonic() + 10
            while source.last_id is None and time.monotonic() < deadline:
                time.sleep(.05)
            assert source.last_id is not None, "source never became ready"
            order = new_order(engine, user)
            deadline = time.monotonic() + 10
            while not broker.events and time.monotonic() < deadline:
                time.sleep(.05)
            assert [(e.channel, e.data["id_pedido"], e.data["accion"]) for e in broker.events] == [
                ("pedido", order, "creado")]
            assert source.mode == mode
            if mode == "listen":
                # Pushed by pg_notify: only the start-up read touched the table.
                assert source.queries == 1
        finally:
            source.stop()
