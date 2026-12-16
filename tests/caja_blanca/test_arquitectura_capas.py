"""Caja blanca: reglas de arquitectura por capas del backend.

Cada módulo de app/modules sigue domain -> application -> infrastructure/presentation.
Estas pruebas leen el código fuente (no lo ejecutan) y fallan si una capa interna
depende de una externa.
"""
import ast
from pathlib import Path

import pytest

MODULOS = Path(__file__).resolve().parents[2] / "app" / "modules"
LIBRERIAS_DE_INFRAESTRUCTURA = ("sqlalchemy", "fastapi", "starlette", "psycopg", "psycopg2", "requests", "httpx")


def importaciones(archivo: Path):
    arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                yield nodo.lineno, alias.name
        elif isinstance(nodo, ast.ImportFrom):
            prefijo = "." * nodo.level
            yield nodo.lineno, prefijo + (nodo.module or "")


def archivos_de(capa: str):
    return sorted(MODULOS.glob(f"*/{capa}/**/*.py"))


def violaciones(capa: str, prohibido):
    encontradas = []
    for archivo in archivos_de(capa):
        for linea, nombre in importaciones(archivo):
            if prohibido(nombre):
                encontradas.append(f"{archivo.relative_to(MODULOS.parent.parent)}:{linea} importa {nombre}")
    return encontradas


def test_existen_modulos_con_capa_de_dominio():
    assert len(archivos_de("domain")) >= 10


@pytest.mark.parametrize("libreria", LIBRERIAS_DE_INFRAESTRUCTURA)
def test_el_dominio_no_depende_de_frameworks_ni_base_de_datos(libreria):
    assert violaciones("domain", lambda nombre: nombre.split(".")[0] == libreria) == []


def test_el_dominio_no_importa_infraestructura_ni_presentacion():
    def prohibido(nombre):
        partes = nombre.lstrip(".").split(".")
        return "infrastructure" in partes or "presentation" in partes
    assert violaciones("domain", prohibido) == []


def test_la_aplicacion_no_importa_la_capa_de_presentacion():
    assert violaciones("application", lambda nombre: "presentation" in nombre.lstrip(".").split(".")) == []
