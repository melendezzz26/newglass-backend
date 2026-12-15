"""Smoke de la API publicada: revisión rápida de que lo esencial responde.

Se ejecuta solo si existen NEWGLASS_URL, NEWGLASS_USUARIO y NEWGLASS_CLAVE (usuario de prueba
con rol Administrador, nunca una cuenta real). Sin esas variables, todo se omite: por eso no
corre en GitHub Actions. Comando: python scripts/run_reported_tests.py smoke
"""
import os
import time

import pytest

import httpx

URL = os.environ.get("NEWGLASS_URL", "").rstrip("/")
USUARIO = os.environ.get("NEWGLASS_USUARIO", "")
CLAVE = os.environ.get("NEWGLASS_CLAVE", "")
LIMITE_SEGUNDOS = 5

pytestmark = pytest.mark.skipif(not (URL and USUARIO and CLAVE),
                                reason="Definir NEWGLASS_URL, NEWGLASS_USUARIO y NEWGLASS_CLAVE")


def pedir(metodo, ruta, **opciones):
    inicio = time.perf_counter()
    respuesta = httpx.request(metodo, URL + ruta, timeout=30, **opciones)
    segundos = time.perf_counter() - inicio
    assert segundos < LIMITE_SEGUNDOS, f"{ruta} tardó {segundos:.1f} s (límite {LIMITE_SEGUNDOS} s)"
    return respuesta


@pytest.fixture(scope="module")
def sesion():
    respuesta = pedir("POST", "/api/auth/login", json={"username": USUARIO, "password": CLAVE})
    assert respuesta.status_code == 200, f"Login respondió {respuesta.status_code}"
    return {"Authorization": f"Bearer {respuesta.json()['access_token']}"}


def test_la_api_esta_viva():
    respuesta = pedir("GET", "/health/live")
    assert respuesta.status_code == 200


def test_la_raiz_responde():
    assert pedir("GET", "/").status_code == 200


def test_una_ruta_protegida_sin_sesion_responde_401():
    assert pedir("GET", "/api/orders").status_code == 401


def test_un_usuario_inexistente_no_inicia_sesion():
    respuesta = pedir("POST", "/api/auth/login", json={"username": "Z99999999", "password": "clave-incorrecta"})
    assert respuesta.status_code in (401, 429)
    assert "access_token" not in respuesta.text


def test_el_usuario_de_prueba_inicia_sesion_y_ve_su_rol(sesion):
    respuesta = pedir("GET", "/api/auth/me", headers=sesion)
    assert respuesta.status_code == 200
    datos = respuesta.json()
    assert datos["username"].upper() == USUARIO.upper() and datos["permisos"]


@pytest.mark.parametrize("ruta", [
    "/api/orders?page=1&limit=5",
    "/api/inventory/tipos-vidrio",
    "/api/inventory/planchas",
    "/api/inventory/retazos",
    "/api/clients",
])
def test_las_lecturas_principales_responden(sesion, ruta):
    respuesta = pedir("GET", ruta, headers=sesion)
    assert respuesta.status_code == 200, f"{ruta} respondió {respuesta.status_code}"


def test_la_api_envia_cabeceras_de_seguridad():
    cabeceras = pedir("GET", "/health/live").headers
    for nombre in ("strict-transport-security", "x-content-type-options", "x-frame-options",
                   "content-security-policy", "referrer-policy"):
        assert nombre in {clave.lower() for clave in cabeceras}, f"Falta la cabecera {nombre}"
