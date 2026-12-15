"""Generador mínimo de PDF sin dependencias externas.

Escribe páginas tamaño carta con Helvetica y codificación WinAnsi, suficiente para
reportes de pruebas en español (tildes y eñes incluidas).
"""
from __future__ import annotations

import textwrap
from pathlib import Path

ANCHO, ALTO, MARGEN = 612, 792, 48
COLORES = {
    "tinta": (0.09, 0.11, 0.16),
    "gris": (0.40, 0.43, 0.50),
    "linea": (0.86, 0.88, 0.91),
    "verde": (0.05, 0.47, 0.30),
    "rojo": (0.70, 0.10, 0.10),
    "ambar": (0.66, 0.43, 0.02),
    "azul": (0.10, 0.32, 0.65),
}


def _texto(valor: str) -> str:
    seguro = str(valor).replace("—", "-").replace("–", "-").replace("≤", "<=")
    seguro = seguro.replace("≥", ">=").replace("→", "->").replace("…", "...")
    seguro = seguro.replace("✓", "OK").replace("✗", "X").replace("·", "-")
    seguro = seguro.encode("cp1252", "replace").decode("cp1252")
    return seguro.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


class DocumentoPDF:
    """Acumula líneas con estilo y las reparte en páginas."""

    def __init__(self, titulo: str):
        self.titulo = titulo
        self.paginas: list[list[str]] = []
        self._nueva_pagina()

    def _nueva_pagina(self):
        self.paginas.append([])
        self.y = ALTO - MARGEN

    def _reservar(self, alto: float):
        if self.y - alto < MARGEN + 20:
            self._nueva_pagina()

    def _escribir(self, x, texto, tam=10, negrita=False, color="tinta"):
        fuente = "F2" if negrita else "F1"
        r, g, b = COLORES[color]
        self.paginas[-1].append(
            f"BT {r:.2f} {g:.2f} {b:.2f} rg /{fuente} {tam} Tf {x:.1f} {self.y:.1f} Td ({_texto(texto)}) Tj ET")

    def titulo_principal(self, texto: str):
        self._reservar(30)
        self._escribir(MARGEN, texto, 18, True)
        self.y -= 26

    def subtitulo(self, texto: str):
        self._reservar(28)
        self.y -= 6
        self._escribir(MARGEN, texto, 13, True, "azul")
        self.y -= 6
        r, g, b = COLORES["linea"]
        self.paginas[-1].append(f"{r} {g} {b} RG 0.8 w {MARGEN} {self.y:.1f} m {ANCHO - MARGEN} {self.y:.1f} l S")
        self.y -= 14

    def parrafo(self, texto: str, tam=10, color="tinta", negrita=False, sangria=0):
        ancho = int((ANCHO - 2 * MARGEN - sangria) / (tam * 0.5))
        for linea in textwrap.wrap(str(texto), ancho) or [""]:
            self._reservar(tam + 4)
            self._escribir(MARGEN + sangria, linea, tam, negrita, color)
            self.y -= tam + 4

    def dato(self, clave: str, valor: str):
        self._reservar(14)
        self._escribir(MARGEN, clave, 10, True)
        ancho = int((ANCHO - 2 * MARGEN - 150) / 5)
        lineas = textwrap.wrap(str(valor), ancho) or [""]
        for i, linea in enumerate(lineas):
            if i:
                self._reservar(14)
            self._escribir(MARGEN + 150, linea, 10)
            self.y -= 14

    def tabla(self, encabezados: list[str], filas: list[list], anchos: list[int], colores=None):
        def fila(valores, negrita=False, color_fila=None):
            celdas = [textwrap.wrap(str(v), max(4, int(a / 4.6))) or [""] for v, a in zip(valores, anchos)]
            alto = max(len(c) for c in celdas) * 11 + 4
            self._reservar(alto)
            x = MARGEN
            for indice, (celda, ancho) in enumerate(zip(celdas, anchos)):
                y0 = self.y
                for linea in celda:
                    color = color_fila[indice] if color_fila and color_fila[indice] else "tinta"
                    self._escribir(x, linea, 8.5, negrita, color)
                    self.y -= 11
                self.y = y0
                x += ancho
            self.y -= alto
            r, g, b = COLORES["linea"]
            self.paginas[-1].append(
                f"{r} {g} {b} RG 0.5 w {MARGEN} {self.y + 7:.1f} m {ANCHO - MARGEN} {self.y + 7:.1f} l S")

        fila(encabezados, True)
        for indice, valores in enumerate(filas):
            fila(valores, color_fila=colores[indice] if colores else None)
        self.y -= 6

    def guardar(self, ruta: Path):
        objetos: list[bytes] = []
        total = len(self.paginas)
        ids_paginas = []
        siguiente = 5  # 1 catálogo, 2 páginas, 3 Helvetica, 4 Helvetica-Bold
        cuerpos = []
        for numero, comandos in enumerate(self.paginas, 1):
            pie = (f"BT 0.40 0.43 0.50 rg /F1 8 Tf {MARGEN} 24 Td "
                   f"({_texto(self.titulo)} - página {numero} de {total}) Tj ET")
            contenido = "\n".join(comandos + [pie]).encode("cp1252", "replace")
            cuerpos.append((siguiente, siguiente + 1, contenido))
            ids_paginas.append(siguiente)
            siguiente += 2
        objetos.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{i} 0 R" for i in ids_paginas)
        objetos.append(f"<< /Type /Pages /Kids [{kids}] /Count {total} >>".encode())
        for nombre in ("Helvetica", "Helvetica-Bold"):
            objetos.append(f"<< /Type /Font /Subtype /Type1 /BaseFont /{nombre} /Encoding /WinAnsiEncoding >>".encode())
        for id_pagina, id_contenido, contenido in cuerpos:
            objetos.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {ANCHO} {ALTO}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {id_contenido} 0 R >>".encode())
            objetos.append(f"<< /Length {len(contenido)} >>\nstream\n".encode() + contenido + b"\nendstream")
        salida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        posiciones = []
        for numero, objeto in enumerate(objetos, 1):
            posiciones.append(len(salida))
            salida += f"{numero} 0 obj\n".encode() + objeto + b"\nendobj\n"
        inicio_xref = len(salida)
        salida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
        for posicion in posiciones:
            salida += f"{posicion:010d} 00000 n \n".encode()
        salida += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{inicio_xref}\n%%EOF\n".encode()
        ruta.write_bytes(bytes(salida))
