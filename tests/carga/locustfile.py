"""Carga y estrés de la API de NewGlass con sesión iniciada (Locust).

Cada usuario virtual simula a una persona del taller que revisa pedidos, inventario, retazos
y clientes. La sesión se inicia UNA sola vez al comenzar (un usuario de prueba con rol
Administrador) y todos los usuarios virtuales reutilizan ese token: así la prueba mide la API
y no bloquea la cuenta por demasiados inicios de sesión.

No se lanzan optimizaciones: por diseño el servidor atiende una comparación a la vez y las demás
esperan en cola (restricción del Project Charter), así que su capacidad se mide aparte.

Variables de entorno:
    NEWGLASS_URL       URL de la API (por ejemplo la de Heroku)
    NEWGLASS_USUARIO   usuario de prueba (nunca una cuenta real)
    NEWGLASS_CLAVE     su contraseña
    NEWGLASS_CARGA_MODO      normal (10, 25, 50 usuarios) o estres (10 a 200 usuarios)
    NEWGLASS_CARGA_SEGUNDOS  duración de cada escalón (60 por defecto)

Comando recomendado: python scripts/run_reported_tests.py carga [--modo estres]
También se puede abrir el panel web con: locust -f tests/carga/locustfile.py
"""
import os

import requests
from locust import HttpUser, LoadTestShape, between, events, task

URL = os.environ.get("NEWGLASS_URL", "").rstrip("/")
MODO = os.environ.get("NEWGLASS_CARGA_MODO", "normal")
SEGUNDOS = int(os.environ.get("NEWGLASS_CARGA_SEGUNDOS", "60"))
ESCALONES = {"normal": [10, 25, 50], "estres": [10, 25, 50, 100, 150, 200]}
SESION = {}


def _proxies():
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    return {"http": proxy, "https": proxy} if proxy else None


def _verificacion():
    return os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE") or True


@events.test_start.add_listener
def iniciar_sesion(environment, **_):
    usuario, clave = os.environ.get("NEWGLASS_USUARIO"), os.environ.get("NEWGLASS_CLAVE")
    if not (URL and usuario and clave):
        raise SystemExit("Definir NEWGLASS_URL, NEWGLASS_USUARIO y NEWGLASS_CLAVE antes de la prueba.")
    respuesta = requests.post(f"{URL}/api/auth/login", json={"username": usuario, "password": clave},
                              timeout=30, proxies=_proxies(), verify=_verificacion())
    if respuesta.status_code != 200:
        raise SystemExit(f"No se pudo iniciar sesión: HTTP {respuesta.status_code}")
    SESION["Authorization"] = f"Bearer {respuesta.json()['access_token']}"


class PersonaDelTaller(HttpUser):
    host = URL or "http://127.0.0.1:8000"
    wait_time = between(1, 3)

    def on_start(self):
        if _proxies():
            self.client.proxies = _proxies()
        self.client.verify = _verificacion()

    def leer(self, ruta, nombre):
        with self.client.get(ruta, headers=SESION, name=nombre, catch_response=True) as respuesta:
            if respuesta.status_code != 200:
                respuesta.failure(f"HTTP {respuesta.status_code}")

    @task(5)
    def pedidos(self):
        self.leer("/api/orders?page=1&limit=10", "Listar pedidos")

    @task(3)
    def planchas(self):
        self.leer("/api/inventory/planchas", "Inventario: planchas")

    @task(2)
    def retazos(self):
        self.leer("/api/inventory/retazos", "Inventario: retazos")

    @task(2)
    def clientes(self):
        self.leer("/api/clients", "Listar clientes")

    @task(1)
    def tipos_de_vidrio(self):
        self.leer("/api/inventory/tipos-vidrio", "Tipos de vidrio")

    @task(1)
    def mi_sesion(self):
        self.leer("/api/auth/me", "Mi sesión y permisos")


class Escalones(LoadTestShape):
    """Sube los usuarios por escalones y termina sola al acabar el último."""

    def tick(self):
        transcurrido = self.get_run_time()
        escalones = ESCALONES.get(MODO, ESCALONES["normal"])
        indice = int(transcurrido // SEGUNDOS)
        if indice >= len(escalones):
            return None
        return escalones[indice], 10
