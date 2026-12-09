"""NG-10: IP real detrás del router de Heroku para el límite de intentos."""
import pytest
from starlette.requests import Request

from app.modules.authentication.presentation.dependencies import get_client_ip, trusted_proxy_hops


def request(forwarded: list[str] | None = None, peer: str = "10.0.0.9") -> Request:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded or []]
    return Request({"type": "http", "headers": headers, "client": (peer, 5000)})


def test_without_trusted_proxies_the_header_is_ignored(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    assert get_client_ip(request(["1.2.3.4"])) == "10.0.0.9"


def test_one_hop_takes_the_address_added_by_the_router(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    # El cliente escribió "6.6.6.6"; el router añadió al final su IP real.
    assert get_client_ip(request(["6.6.6.6, 203.0.113.7"])) == "203.0.113.7"


def test_repeated_headers_are_read_as_one_chain(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert get_client_ip(request(["6.6.6.6", "203.0.113.7, 198.51.100.1"])) == "203.0.113.7"


@pytest.mark.parametrize("forwarded", [None, ["no-es-una-ip"], [""]])
def test_missing_or_invalid_chain_falls_back_to_the_connection(monkeypatch, forwarded):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    assert get_client_ip(request(forwarded)) == "10.0.0.9"


@pytest.mark.parametrize("value", ["-1", "6", "uno"])
def test_invalid_configuration_fails_loudly(monkeypatch, value):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", value)
    with pytest.raises(RuntimeError):
        trusted_proxy_hops()
