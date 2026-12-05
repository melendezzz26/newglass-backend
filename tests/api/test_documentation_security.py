import re

from fastapi.testclient import TestClient

from main import app


def test_api_keeps_restrictive_csp():
    client = TestClient(app)
    for path in ("/health/live", "/openapi.json", "/docs/unknown"):
        response = client.get(path)
        assert response.headers["content-security-policy"] == (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none';"
        )
        assert response.headers["x-frame-options"] == "DENY"


def test_documentation_assets_and_inline_nonce_are_scoped_by_response():
    client = TestClient(app)
    nonces = set()
    for path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
        response = client.get(path)
        assert response.status_code == 200
        head = client.head(path)
        assert head.status_code == 200 and head.content == b""
        assert response.headers["cache-control"] == "no-store"
        csp = response.headers["content-security-policy"]
        assert ("https://cdn.redoc.ly/redoc/logo-mini.svg" in csp) == (path == "/redoc")
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        assert nonce not in nonces
        nonces.add(nonce)
        assert "'unsafe-inline'" not in csp.split("script-src ", 1)[1].split(";", 1)[0]
        assert "<script>" not in response.text
        if path != "/redoc":
            assert f'<script nonce="{nonce}">' in response.text
        assert "fonts.googleapis.com" not in response.text
