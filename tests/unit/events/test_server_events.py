"""GET /api/events (SSE): contrato con el frontend, permisos y aislamiento por usuario."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.modules.events.application.broker import EventBroker, ServerEvent
from app.modules.events.presentation.router import (EventSession, format_event, get_event_authorizer,
                                                    get_event_broker)
from main import app

ALL = frozenset({"orders.view", "optimization.view", "inventory.view"})


@pytest.fixture
def broker():
    instance = EventBroker()  # Sin fuente: las pruebas publican directamente.
    app.dependency_overrides[get_event_broker] = lambda: instance
    yield instance
    app.dependency_overrides.clear()


def authorize_as(user_id=7, permissions=ALL, seconds=1.5):
    def authorizer(token):
        if token != "valido":
            from fastapi import HTTPException
            raise HTTPException(401, "Sesión no válida. Inicia sesión otra vez.")
        return EventSession(user_id=user_id, permissions=permissions, expires_at=time.time() + seconds)
    app.dependency_overrides[get_event_authorizer] = lambda: authorizer


def publish_when_subscribed(broker, events):
    def run():
        deadline = time.monotonic() + 5
        while broker.subscriber_count == 0 and time.monotonic() < deadline:
            time.sleep(.01)
        for event in events:
            broker.publish(event)
    thread = threading.Thread(target=run)
    thread.start()
    return thread


def read_stream(headers={"Authorization": "Bearer valido"}):
    with TestClient(app) as client, client.stream("GET", "/api/events", headers=headers) as response:
        return response.status_code, response.headers, response.read().decode()


def test_without_or_with_a_bad_token_it_answers_401_before_streaming(broker):
    authorize_as()
    with TestClient(app) as client:
        assert client.get("/api/events").status_code == 401
        assert client.get("/api/events", headers={"Authorization": "Bearer otro"}).status_code == 401
    assert broker.subscriber_count == 0


def test_stream_announces_retry_and_delivers_order_events(broker):
    authorize_as()
    thread = publish_when_subscribed(broker, [
        ServerEvent("pedido", {"id_pedido": 41, "estado": "PENDIENTE", "accion": "creado"}, 10),
        ServerEvent("inventario", {"tipo": "plancha", "id": 3, "accion": "actualizado"}, 11),
    ])
    status, headers, body = read_stream()
    thread.join()
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"].startswith("no-cache")
    assert body.startswith("retry: 5000\n\nevent: conectado\ndata: {}\n\n")
    assert 'id: 10\nevent: pedido\ndata: {"id_pedido":41,"estado":"PENDIENTE","accion":"creado"}\n\n' in body
    assert "event: inventario" in body
    assert broker.subscriber_count == 0  # The stream released its subscription.


def test_comparison_events_reach_only_their_owner_without_the_owner_id(broker):
    authorize_as(user_id=7)
    thread = publish_when_subscribed(broker, [
        ServerEvent("comparacion", {"id": 5, "estado": "COMPLETADA", "id_usuario": 8}, 1),
        ServerEvent("comparacion", {"id": 6, "estado": "FALLIDA", "id_usuario": 7}, 2),
    ])
    _, _, body = read_stream()
    thread.join()
    assert '"id":5' not in body
    assert 'event: comparacion\ndata: {"id":6,"estado":"FALLIDA"}' in body
    assert "id_usuario" not in body


def test_channels_follow_the_role_permissions(broker):
    authorize_as(permissions=frozenset({"inventory.view", "optimization.view"}))  # Almacenero
    thread = publish_when_subscribed(broker, [
        ServerEvent("pedido", {"id_pedido": 1, "estado": "PENDIENTE", "accion": "creado"}, 1),
        ServerEvent("inventario", {"tipo": "retazo", "id": 2, "accion": "creado"}, 2),
    ])
    _, _, body = read_stream()
    thread.join()
    assert "event: pedido" not in body and "event: inventario" in body


def test_per_user_stream_limit_answers_429(broker):
    authorize_as()
    broker.max_streams_per_user = 0
    with TestClient(app) as client:
        response = client.get("/api/events", headers={"Authorization": "Bearer valido"})
    assert response.status_code == 429 and response.headers["retry-after"] == "30"


def test_format_event_is_one_sse_frame():
    frame = format_event(ServerEvent("pedido", {"id_pedido": 1, "estado": "CANCELADO", "accion": "cancelado"}, 9))
    assert frame == 'id: 9\nevent: pedido\ndata: {"id_pedido":1,"estado":"CANCELADO","accion":"cancelado"}\n\n'


def test_publish_counts_only_matching_subscribers_and_survives_a_broken_filter():
    import asyncio

    async def scenario():
        broker = EventBroker()
        ok = broker.subscribe(1, lambda event: True)
        broker.subscribe(2, lambda event: 1 / 0)
        delivered = broker.publish(ServerEvent("pedido", {"id_pedido": 1}, 1))
        await asyncio.sleep(0)
        return delivered, ok.queue.qsize()
    assert asyncio.run(scenario()) == (1, 1)


def test_a_slow_client_gets_one_resync_instead_of_an_unbounded_backlog():
    import asyncio

    async def scenario():
        broker = EventBroker()
        slow = broker.subscribe(1, lambda event: True)
        for index in range(250):
            broker.publish(ServerEvent("pedido", {"id_pedido": index}, index))
        await asyncio.sleep(0)
        return [slow.queue.get_nowait().channel for _ in range(slow.queue.qsize())]
    assert asyncio.run(scenario()) == ["resync"]
