"""NG-08: con la base caída o el pool agotado la API responde 503 + Retry-After, nunca 500."""
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError, TimeoutError as PoolTimeoutError

from app.shared.http_errors import UNAVAILABLE_CODE, install_database_error_handlers


def build_app():
    app = FastAPI()
    install_database_error_handlers(app)

    @app.get("/api/orders/down")
    def down():
        raise OperationalError("SELECT 1", {}, Exception("could not connect to host secreto.example"))

    @app.get("/api/optimization/pool")
    def pool():
        raise PoolTimeoutError("QueuePool limit reached")

    @app.get("/api/orders/wrapped")
    def wrapped():
        try:
            raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))
        except OperationalError as error:
            raise HTTPException(500, "Error interno") from error

    @app.get("/api/orders/data")
    def data():
        try:
            raise IntegrityError("INSERT", {}, Exception("duplicate key"))
        except IntegrityError as error:
            raise HTTPException(500, "Error interno") from error

    @app.get("/api/orders/missing")
    def missing():
        raise HTTPException(404, "No existe")

    return TestClient(app, raise_server_exceptions=False)


def test_database_down_is_503_with_retry_after_and_no_driver_text():
    response = build_app().get("/api/orders/down")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.json()["code"] == UNAVAILABLE_CODE
    assert "secreto" not in response.text and "connect" not in response.text


def test_pool_exhaustion_keeps_the_optimization_error_format():
    response = build_app().get("/api/optimization/pool")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == UNAVAILABLE_CODE


def test_a_500_caused_by_a_lost_connection_becomes_503():
    assert build_app().get("/api/orders/wrapped").status_code == 503


def test_data_errors_and_other_http_errors_are_unchanged():
    client = build_app()
    assert client.get("/api/orders/data").status_code == 500
    missing = client.get("/api/orders/missing")
    assert missing.status_code == 404 and missing.json() == {"detail": "No existe"}
