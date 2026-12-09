"""Costo en la base del refresco de pedidos: sondeo de 15 s frente a SSE.

Cifras que cita docs/CAMBIOS-AUDITORIA-2026-12.md. Se mide contra PostgreSQL
real contando sentencias SQL por petición (autenticación incluida).
"""
from copy import deepcopy

import sqlalchemy as sa

from tests.api.orders.test_orders_api import PAYLOAD, authenticated  # noqa: F401

POLLS_PER_HOUR = 3600 // 15


def count_statements(engine, action):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        result = action()
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    return result, [s for s in statements if not s.lstrip().upper().startswith(("SAVEPOINT", "RELEASE"))]


def test_cost_of_one_pending_orders_poll(client, authenticated, session_factory, capsys):
    _, headers = authenticated
    for _ in range(20):
        assert client.post("/api/orders", json=deepcopy(PAYLOAD), headers=headers).status_code == 201
    engine = session_factory.kw["bind"]
    url = "/api/orders?estado=PENDIENTE"
    first, statements = count_statements(engine, lambda: client.get(url, headers=headers))
    assert first.status_code == 200
    etag = first.headers["etag"]
    again, conditional = count_statements(engine, lambda: client.get(url, headers={**headers, "If-None-Match": etag}))
    assert again.status_code == 304 and again.content == b""
    per_poll = len(statements)
    with capsys.disabled():
        print(f"\n[costo] sondeo: {per_poll} sentencias y {len(first.content)} bytes por consulta; "
              f"{per_poll * POLLS_PER_HOUR} sentencias y {len(first.content) * POLLS_PER_HOUR} bytes "
              f"por pestaña y hora; con ETag 304: {len(conditional)} sentencias y 0 bytes de cuerpo")
    # Sanity bounds so the documented numbers stay true.
    assert per_poll <= 8 and len(conditional) == per_poll
