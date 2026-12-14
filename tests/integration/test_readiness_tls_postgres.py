import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.shared import database
from main import app
from tests.integration.postgres_support import temporary_postgres


def test_missing_postgres_ca_causes_503_and_verified_certificate_recovers(tmp_path, monkeypatch):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL is required for the ephemeral TLS certificate")
    certificate = tmp_path / "ca.pem"
    private_key = tmp_path / "server.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-days", "1", "-out", str(certificate), "-keyout", str(private_key)],
                   check=True, capture_output=True, timeout=15)

    with temporary_postgres(tmp_path, tls_identity=(certificate, private_key)) as cluster:
        url = cluster.set(host="localhost")
        client = TestClient(app)
        for ca, hostname, status, error in (
            (tmp_path / "missing.pem", "localhost", 503, "root certificate file"),
            (certificate, "127.0.0.1", 503, "does not match host name"),
            (certificate, "localhost", 200, None),
        ):
            engine = create_engine(url.set(host=hostname, query={
                "sslmode": "verify-full", "sslrootcert": str(ca), "connect_timeout": "2",
            }))
            try:
                if error:
                    with pytest.raises(OperationalError) as failure:
                        engine.connect()
                    assert error in str(failure.value.orig)
                monkeypatch.setattr(database, "engine", engine)
                assert client.get("/health/live").status_code == 200
                ready = client.get("/health/ready")
                assert ready.status_code == status
                if error:
                    assert ready.json() == {"status": "not_ready", "schema": "pendiente"}
            finally:
                engine.dispose()
