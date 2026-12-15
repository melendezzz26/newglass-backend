"""Ejecuta un tipo de prueba y deja su evidencia en tests/reportes/<tipo>/.

Uso (desde la raíz del backend, con el entorno activado):

    python scripts/run_reported_tests.py unitarias
    python scripts/run_reported_tests.py caja-negra
    python scripts/run_reported_tests.py integracion
    python scripts/run_reported_tests.py caja-blanca
    python scripts/run_reported_tests.py seguridad
    python scripts/run_reported_tests.py smoke          # API publicada encendida
    python scripts/run_reported_tests.py carga [--modo estres]

Cada ejecución escribe <tipo>-report.md, <tipo>-report.json y <tipo>-latest.pdf con la fecha
(hora de Lima), el comando, los conteos y el detalle por archivo. Los números salen solo de lo
que devuelven pytest, bandit, pip-audit o Locust; si algo no se pudo ejecutar, el reporte lo dice.
La captura de la terminal (<tipo>-terminal.png) la agrega la persona que ejecutó la prueba.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shlex
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "scripts"))
from reporte_pdf import DocumentoPDF  # noqa: E402

LIMA = timezone(timedelta(hours=-5), "America/Lima")
REPORTES = RAIZ / "tests" / "reportes"
IO = "tests/integration/optimization/"

# Las suites pesadas corren en procesos propios, igual que en GitHub Actions.
SEPARADAS_UNIT = ["tests/unit/optimization/test_comparison_runner.py", "tests/unit/optimization/test_sequential_runner.py"]
SEPARADA_API = "tests/api/optimization/test_security_rejections_postgres.py"
CONCURRENCIA = [
    [IO + "test_comparison_queue_v2.py"],
    [IO + "test_comparison_v2_http_restart.py", IO + "test_distributed_progress.py"],
    [IO + "test_scale_multiprocess_admission.py"],
    [IO + "test_comparison_supervision_v2.py"],
]
CALCULO = IO + "test_comparison_calculation.py"


def _ignorar(rutas):
    return [f"--ignore={ruta}" for ruta in rutas]


PYTEST = {
    "unitarias": {
        "titulo": "Pruebas unitarias del backend",
        "descripcion": "Dominio, casos de uso y motores de optimización probados de forma aislada, sin base de datos real.",
        "lotes": [["tests/unit", "tests/optimization", *_ignorar(SEPARADAS_UNIT)], *[[r] for r in SEPARADAS_UNIT]],
    },
    "caja-negra": {
        "titulo": "Pruebas de caja negra de la API",
        "descripcion": "Cada endpoint se prueba por su contrato: petición de entrada, código HTTP y cuerpo de salida, "
                       "sin mirar el código interno (permisos, validaciones, errores).",
        "lotes": [["tests/api", *_ignorar([SEPARADA_API])], [SEPARADA_API]],
    },
    "integracion": {
        "titulo": "Pruebas de integración del backend",
        "descripcion": "Flujos que cruzan varios módulos con PostgreSQL real: migraciones, repositorios, "
                       "cálculo de comparaciones y eventos.",
        "lotes": [["tests/integration", *_ignorar([CALCULO] + [r for lote in CONCURRENCIA for r in lote])], [CALCULO]],
    },
    "caja-blanca": {
        "titulo": "Pruebas de caja blanca del backend",
        "descripcion": "Pruebas que conocen el diseño interno: reglas de arquitectura por capas y concurrencia "
                       "(colas, workers separados, reinicios de la API, stock compartido).",
        "lotes": [["tests/caja_blanca"], *CONCURRENCIA],
    },
    "smoke": {
        "titulo": "Smoke de la API publicada",
        "descripcion": "Revisión rápida contra la API encendida: salud, inicio de sesión y lecturas principales. "
                       "Necesita NEWGLASS_URL, NEWGLASS_USUARIO y NEWGLASS_CLAVE.",
        "lotes": [["tests/smoke"]],
    },
}


def ahora():
    return datetime.now(LIMA)


def entorno():
    return {
        "sistema": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "cpus": os.cpu_count(),
    }


def ejecutar(comando, env=None):
    print(f"\n$ {' '.join(shlex.quote(c) for c in comando)}", flush=True)
    inicio = time.perf_counter()
    proceso = subprocess.run(comando, cwd=RAIZ, env=env)
    return proceso.returncode, time.perf_counter() - inicio


def archivo_de(classname: str, nombre: str) -> str:
    partes = classname.split(".")
    for indice, parte in enumerate(partes):
        if parte.startswith("test_"):
            return "/".join(partes[: indice + 1]) + ".py"
    return "/".join(partes) + ".py" if partes else nombre


def leer_junit(ruta: Path):
    casos = []
    if not ruta.exists():
        return casos
    raiz = ET.parse(ruta).getroot()
    for caso in raiz.iter("testcase"):
        estado, mensaje = "aprobada", ""
        for etiqueta, valor in (("failure", "fallida"), ("error", "error"), ("skipped", "omitida")):
            nodo = caso.find(etiqueta)
            if nodo is not None:
                estado, mensaje = valor, (nodo.get("message") or "").strip().splitlines()[0:1]
                mensaje = mensaje[0][:300] if mensaje else ""
                break
        casos.append({
            "archivo": archivo_de(caso.get("classname", ""), caso.get("name", "")),
            "prueba": caso.get("name", ""),
            "estado": estado,
            "segundos": round(float(caso.get("time") or 0), 3),
            "mensaje": mensaje,
        })
    return casos


def correr_pytest(tipo):
    definicion = PYTEST[tipo]
    comandos, casos, codigos, duracion = [], [], [], 0.0
    with tempfile.TemporaryDirectory() as temporal:
        for numero, argumentos in enumerate(definicion["lotes"], 1):
            junit = Path(temporal) / f"lote-{numero}.xml"
            comando = [sys.executable, "-m", "pytest", *argumentos, "-q", "-ra", "-p", "no:cacheprovider",
                       f"--junitxml={junit}"]
            codigo, segundos = ejecutar(comando)
            comandos.append("python -m pytest " + " ".join(argumentos))
            codigos.append(codigo)
            duracion += segundos
            casos.extend(leer_junit(junit))
    resumen = contar(casos)
    resumen["duracion_s"] = round(duracion, 1)
    if not casos:
        estado = "NO EJECUTADO"
    elif resumen["fallidas"] or resumen["errores"]:
        estado = "CON FALLOS"
    else:
        estado = "APROBADO"
    por_archivo = defaultdict(list)
    for caso in casos:
        por_archivo[caso["archivo"]].append(caso)
    archivos = [{"archivo": nombre, **contar(lista), "segundos": round(sum(c["segundos"] for c in lista), 2)}
                for nombre, lista in sorted(por_archivo.items())]
    return {
        "tipo": tipo, "titulo": definicion["titulo"], "descripcion": definicion["descripcion"],
        "estado": estado, "comandos": comandos, "codigos_salida": codigos, "resumen": resumen,
        "archivos": archivos,
        "fallos": [c for c in casos if c["estado"] in ("fallida", "error")],
        "omitidas": [c for c in casos if c["estado"] == "omitida"][:200],
    }


def contar(casos):
    total = len(casos)
    cuenta = defaultdict(int)
    for caso in casos:
        cuenta[caso["estado"]] += 1
    return {"total": total, "aprobadas": cuenta["aprobada"], "fallidas": cuenta["fallida"],
            "errores": cuenta["error"], "omitidas": cuenta["omitida"]}


# Hallazgos de bandit revisados por el equipo (ver docs/calidad/seguridad en el frontend).
FALSOS_POSITIVOS = {
    ("B105", "app/modules/authentication/application/use_cases.py"):
        "Hash bcrypt de una contraseña descartada; iguala el tiempo de respuesta para usuarios inexistentes.",
    ("B608", "app/modules/events/infrastructure/postgres_source.py"):
        "Solo se interpola la constante RETENTION del propio código; no entra ningún dato del usuario.",
}


def correr_seguridad():
    comandos, notas = [], []
    hallazgos, dependencias, vulnerables = [], 0, []
    inicio = time.perf_counter()
    with tempfile.TemporaryDirectory() as temporal:
        salida_bandit = Path(temporal) / "bandit.json"
        codigo, _ = ejecutar([sys.executable, "-m", "bandit", "-r", "app", "-q", "-f", "json", "-o", str(salida_bandit)])
        comandos.append("python -m bandit -r app -f json")
        lineas = 0
        if salida_bandit.exists():
            datos = json.loads(salida_bandit.read_text(encoding="utf-8"))
            lineas = datos.get("metrics", {}).get("_totals", {}).get("loc", 0)
            for resultado in datos.get("results", []):
                archivo = resultado["filename"].replace("\\", "/")
                clave = (resultado["test_id"], archivo)
                hallazgos.append({
                    "regla": resultado["test_id"], "severidad": resultado["issue_severity"],
                    "archivo": f"{archivo}:{resultado['line_number']}", "mensaje": resultado["issue_text"],
                    "analisis": FALSOS_POSITIVOS.get(clave, "Pendiente de revisión por el equipo."),
                })
        else:
            notas.append(f"bandit no se pudo ejecutar (código {codigo}). Instálalo con: pip install bandit")
        salida_pip = Path(temporal) / "pip-audit.json"
        codigo, _ = ejecutar([sys.executable, "-m", "pip_audit", "-r", "requirements.txt", "-f", "json",
                              "-o", str(salida_pip)])
        comandos.append("python -m pip_audit -r requirements.txt -f json")
        if salida_pip.exists():
            datos = json.loads(salida_pip.read_text(encoding="utf-8"))
            paquetes = datos.get("dependencies", datos if isinstance(datos, list) else [])
            dependencias = len(paquetes)
            for paquete in paquetes:
                for vuln in paquete.get("vulns", []):
                    vulnerables.append({"paquete": paquete["name"], "version": paquete.get("version"),
                                        "id": vuln.get("id"), "arreglo": ", ".join(vuln.get("fix_versions", []))})
        else:
            notas.append(f"pip-audit no se pudo ejecutar (código {codigo}). Instálalo con: pip install pip-audit")
    altos = sum(h["severidad"] == "HIGH" for h in hallazgos)
    pendientes = sum(h["analisis"].startswith("Pendiente") for h in hallazgos)
    if notas:
        estado = "NO EJECUTADO" if not hallazgos and not dependencias else "INCOMPLETO"
    elif altos or vulnerables:
        estado = "CON HALLAZGOS"
    else:
        estado = "APROBADO"
    return {
        "tipo": "seguridad", "titulo": "Análisis de seguridad del backend",
        "descripcion": "bandit revisa el código Python buscando patrones inseguros; pip-audit compara las "
                       "dependencias con la base de vulnerabilidades conocidas (PyPI/OSV).",
        "estado": estado, "comandos": comandos, "notas": notas,
        "resumen": {"lineas_analizadas": lineas, "hallazgos_bandit": len(hallazgos), "hallazgos_altos": altos,
                    "hallazgos_sin_revisar": pendientes, "paquetes_revisados": dependencias,
                    "vulnerabilidades": len(vulnerables), "duracion_s": round(time.perf_counter() - inicio, 1)},
        "hallazgos": hallazgos, "vulnerabilidades": vulnerables,
    }


ESCALONES = {"normal": [10, 25, 50], "estres": [10, 25, 50, 100, 150, 200]}
SLA_P95_MS, SLA_ERROR = 3000, 5.0


def correr_carga(modo, segundos):
    destino = REPORTES / ("carga" if modo == "normal" else "carga-estres")
    destino.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "NEWGLASS_CARGA_MODO": modo, "NEWGLASS_CARGA_SEGUNDOS": str(segundos)}
    faltan = [v for v in ("NEWGLASS_URL", "NEWGLASS_USUARIO", "NEWGLASS_CLAVE") if not env.get(v)]
    titulo = "Prueba de carga" if modo == "normal" else "Prueba de estrés"
    base = {"tipo": destino.name, "titulo": f"{titulo} de la API (Locust)",
            "descripcion": "Usuarios simultáneos con sesión iniciada que consultan pedidos, inventario, clientes "
                           f"y su sesión. Escalones de {segundos} s: {', '.join(map(str, ESCALONES[modo]))} usuarios. "
                           f"Un escalón es saludable si p95 <= {SLA_P95_MS} ms y error < {SLA_ERROR:g} %."}
    if faltan:
        return {**base, "estado": "NO EJECUTADO", "comandos": [],
                "notas": [f"Faltan las variables de entorno: {', '.join(faltan)}."], "resumen": {}}
    comando = [sys.executable, "-m", "locust", "-f", "tests/carga/locustfile.py", "--headless",
               "--csv", str(destino / "locust"), "--csv-full-history", "--html", str(destino / "informe-locust.html"),
               "--only-summary"]
    codigo, duracion = ejecutar(comando, env)
    estadisticas = destino / "locust_stats.csv"
    if not estadisticas.exists():
        return {**base, "estado": "NO EJECUTADO", "comandos": ["python -m locust -f tests/carga/locustfile.py --headless"],
                "notas": [f"Locust terminó con código {codigo} sin generar estadísticas."], "resumen": {}}
    filas = list(csv.DictReader(estadisticas.open(encoding="utf-8")))
    endpoints = [{
        "nombre": f["Name"], "peticiones": int(f["Request Count"]), "fallas": int(f["Failure Count"]),
        "mediana_ms": float(f["Median Response Time"]), "p95_ms": float(f["95%"]), "p99_ms": float(f["99%"]),
        "max_ms": round(float(f["Max Response Time"])), "rps": round(float(f["Requests/s"]), 2),
    } for f in filas]
    total = next((e for e in endpoints if e["nombre"] == "Aggregated"), None)
    escalones = medir_escalones(destino / "locust_stats_history.csv", ESCALONES[modo])
    saludables = [e["usuarios"] for e in escalones if e["saludable"]]
    quiebre = next((e for e in escalones if not e["saludable"]), None)
    veredicto = {
        "usuarios_saludables": max(saludables) if saludables else 0,
        "punto_de_quiebre": quiebre["usuarios"] if quiebre else None,
        "motivo_quiebre": (f"p95={quiebre['p95_ms']:.0f} ms, error={quiebre['error_pct']:.2f} %" if quiebre else
                           f"Ningún escalón superó el límite hasta {max(ESCALONES[modo])} usuarios."),
    }
    error_total = 100 * total["fallas"] / total["peticiones"] if total and total["peticiones"] else 0
    return {**base, "estado": "APROBADO" if saludables else "CON FALLOS",
            "comandos": [f"python scripts/run_reported_tests.py carga --modo {modo} --segundos {segundos}",
                         "python -m locust -f tests/carga/locustfile.py --headless (lo lanza el script)"],
            "destino": os.environ.get("NEWGLASS_URL"), "veredicto": veredicto, "escalones": escalones,
            "endpoints": endpoints,
            "resumen": {"peticiones": total["peticiones"] if total else 0, "fallas": total["fallas"] if total else 0,
                        "error_pct": round(error_total, 3), "p95_ms": total["p95_ms"] if total else None,
                        "duracion_s": round(duracion, 1)}}


def medir_escalones(ruta: Path, objetivos):
    if not ruta.exists():
        return []
    filas = [f for f in csv.DictReader(ruta.open(encoding="utf-8")) if f.get("Name") == "Aggregated"]
    grupos = defaultdict(list)
    for fila in filas:
        try:
            grupos[int(fila["User Count"])].append(fila)
        except (KeyError, ValueError):
            continue
    resultado, anterior = [], {"Total Request Count": "0", "Total Failure Count": "0"}
    for usuarios in sorted(grupos):
        if usuarios not in objetivos:
            continue  # filas de subida entre escalones
        datos = grupos[usuarios]
        p95 = sorted(float(f["95%"]) for f in datos if f["95%"] not in ("N/A", ""))
        rps = [float(f["Requests/s"]) for f in datos]
        ultima = datos[-1]
        peticiones = int(ultima["Total Request Count"]) - int(anterior["Total Request Count"])
        fallas = int(ultima["Total Failure Count"]) - int(anterior["Total Failure Count"])
        anterior = ultima
        p95_escalon = p95[len(p95) // 2] if p95 else 0.0
        error = 100 * fallas / peticiones if peticiones else 0.0
        resultado.append({"usuarios": usuarios, "peticiones": peticiones, "fallas": fallas,
                          "rps": round(sum(rps) / len(rps), 1) if rps else 0, "p95_ms": p95_escalon,
                          "error_pct": round(error, 2),
                          "saludable": p95_escalon <= SLA_P95_MS and error < SLA_ERROR})
    return resultado


def escribir(reporte):
    destino = REPORTES / reporte["tipo"]
    destino.mkdir(parents=True, exist_ok=True)
    reporte["fecha"] = ahora().strftime("%Y-%m-%d %H:%M:%S (hora de Lima)")
    reporte["entorno"] = entorno()
    nombre = reporte["tipo"]
    (destino / f"{nombre}-report.json").write_text(json.dumps(reporte, ensure_ascii=False, indent=2), encoding="utf-8")
    (destino / f"{nombre}-report.md").write_text(markdown(reporte), encoding="utf-8")
    pdf(reporte, destino / f"{nombre}-latest.pdf")
    return destino


def linea_resumen(reporte):
    r = reporte.get("resumen", {})
    if "aprobadas" in r:
        return (f"{r['aprobadas']}/{r['total']} aprobadas; {r['fallidas']} fallidas; {r['errores']} con error; "
                f"{r['omitidas']} omitidas; {r['duracion_s']} s")
    if "hallazgos_bandit" in r:
        return (f"bandit: {r['hallazgos_bandit']} hallazgos ({r['hallazgos_altos']} altos, "
                f"{r['hallazgos_sin_revisar']} sin revisar) en {r['lineas_analizadas']} líneas; pip-audit: "
                f"{r['vulnerabilidades']} vulnerabilidades en {r['paquetes_revisados']} paquetes")
    if "peticiones" in r:
        v = reporte["veredicto"]
        return (f"{r['peticiones']} peticiones, {r['error_pct']} % de error, p95 {r['p95_ms']} ms; "
                f"soporta {v['usuarios_saludables']} usuarios saludables")
    return "; ".join(reporte.get("notas", [])) or "Sin datos."


def markdown(reporte):
    lineas = [f"# {reporte['titulo']}", "", reporte["descripcion"], "",
              f"- **Fecha de ejecución:** {reporte['fecha']}",
              f"- **Estado:** {reporte['estado']}",
              f"- **Resultado:** {linea_resumen(reporte)}",
              f"- **Entorno:** {reporte['entorno']['sistema']}, Python {reporte['entorno']['python']}, "
              f"{reporte['entorno']['cpus']} CPU",
              f"- **PDF:** `{reporte['tipo']}-latest.pdf` · **Captura de la terminal:** `{reporte['tipo']}-terminal.png`",
              "", "## Comandos", ""]
    lineas += [f"```\n{c}\n```" for c in reporte.get("comandos", [])] or ["(no se ejecutó ningún comando)"]
    for nota in reporte.get("notas", []):
        lineas += ["", f"> {nota}"]
    if "veredicto" in reporte:
        v = reporte["veredicto"]
        lineas += ["", "## Veredicto de capacidad", "",
                   f"- **Usuarios simultáneos saludables:** {v['usuarios_saludables']}",
                   f"- **Punto de quiebre:** {v['punto_de_quiebre'] or 'no se alcanzó'} ({v['motivo_quiebre']})",
                   "", "| Usuarios | Peticiones | RPS | p95 (ms) | Error % | Estado |", "|---:|---:|---:|---:|---:|---|"]
        lineas += [f"| {e['usuarios']} | {e['peticiones']} | {e['rps']} | {e['p95_ms']:.0f} | {e['error_pct']} | "
                   f"{'SALUDABLE' if e['saludable'] else 'QUIEBRE'} |" for e in reporte["escalones"]]
        lineas += ["", "## Por endpoint", "", "| Endpoint | Peticiones | Fallas | Mediana (ms) | p95 (ms) | Máx. (ms) |",
                   "|---|---:|---:|---:|---:|---:|"]
        lineas += [f"| {e['nombre']} | {e['peticiones']} | {e['fallas']} | {e['mediana_ms']:.0f} | {e['p95_ms']:.0f} | "
                   f"{e['max_ms']} |" for e in reporte["endpoints"]]
    if "hallazgos" in reporte:
        lineas += ["", "## Hallazgos de bandit", "", "| Regla | Severidad | Ubicación | Mensaje | Análisis |",
                   "|---|---|---|---|---|"]
        lineas += [f"| {h['regla']} | {h['severidad']} | `{h['archivo']}` | {h['mensaje']} | {h['analisis']} |"
                   for h in reporte["hallazgos"]] or ["| - | - | - | Sin hallazgos | - |"]
        lineas += ["", "## Vulnerabilidades en dependencias (pip-audit)", ""]
        lineas += [f"- {v['paquete']} {v['version']}: {v['id']} (arreglo: {v['arreglo'] or 'sin versión'})"
                   for v in reporte["vulnerabilidades"]] or ["Ninguna vulnerabilidad conocida."]
    if "archivos" in reporte:
        lineas += ["", "## Resultado por archivo", "", "| Archivo | Total | Aprobadas | Fallidas | Omitidas | Segundos |",
                   "|---|---:|---:|---:|---:|---:|"]
        lineas += [f"| `{a['archivo']}` | {a['total']} | {a['aprobadas']} | {a['fallidas'] + a['errores']} | "
                   f"{a['omitidas']} | {a['segundos']} |" for a in reporte["archivos"]]
        lineas += ["", "## Pruebas fallidas", ""]
        lineas += [f"- `{f['archivo']}::{f['prueba']}`: {f['mensaje']}" for f in reporte["fallos"]] or ["Ninguna."]
    return "\n".join(lineas) + "\n"


def pdf(reporte, ruta):
    documento = DocumentoPDF(f"NewGlass - {reporte['titulo']}")
    documento.titulo_principal(reporte["titulo"])
    documento.parrafo(reporte["descripcion"], color="gris")
    documento.subtitulo("Ejecución")
    documento.dato("Fecha", reporte["fecha"])
    color = {"APROBADO": "verde", "CON FALLOS": "rojo", "CON HALLAZGOS": "ambar"}.get(reporte["estado"], "ambar")
    documento.dato("Estado", reporte["estado"])
    documento.dato("Resultado", linea_resumen(reporte))
    documento.dato("Entorno", f"{reporte['entorno']['sistema']}, Python {reporte['entorno']['python']}, "
                              f"{reporte['entorno']['cpus']} CPU")
    for comando in reporte.get("comandos", []):
        documento.dato("Comando", comando)
    for nota in reporte.get("notas", []):
        documento.parrafo(nota, color="ambar")
    documento.y -= 4
    documento.parrafo(f"Estado final: {reporte['estado']}", 12, color, True)
    if "veredicto" in reporte:
        v = reporte["veredicto"]
        documento.subtitulo("Veredicto de capacidad")
        documento.dato("Usuarios saludables", str(v["usuarios_saludables"]))
        documento.dato("Punto de quiebre", f"{v['punto_de_quiebre'] or 'no se alcanzó'} ({v['motivo_quiebre']})")
        documento.tabla(["Usuarios", "Peticiones", "RPS", "p95 (ms)", "Error %", "Estado"],
                        [[e["usuarios"], e["peticiones"], e["rps"], f"{e['p95_ms']:.0f}", e["error_pct"],
                          "SALUDABLE" if e["saludable"] else "QUIEBRE"] for e in reporte["escalones"]],
                        [70, 90, 70, 80, 70, 136],
                        [[None] * 5 + ["verde" if e["saludable"] else "rojo"] for e in reporte["escalones"]])
        documento.subtitulo("Por endpoint")
        documento.tabla(["Endpoint", "Peticiones", "Fallas", "Mediana", "p95", "Máx."],
                        [[e["nombre"], e["peticiones"], e["fallas"], f"{e['mediana_ms']:.0f}", f"{e['p95_ms']:.0f}",
                          e["max_ms"]] for e in reporte["endpoints"]], [206, 70, 50, 60, 60, 70])
    if "hallazgos" in reporte:
        documento.subtitulo("Hallazgos de bandit")
        documento.tabla(["Regla", "Severidad", "Ubicación", "Análisis"],
                        [[h["regla"], h["severidad"], h["archivo"], h["analisis"]] for h in reporte["hallazgos"]]
                        or [["-", "-", "Sin hallazgos", "-"]], [45, 60, 200, 211])
        documento.subtitulo("Vulnerabilidades en dependencias (pip-audit)")
        for vuln in reporte["vulnerabilidades"] or [None]:
            documento.parrafo(f"{vuln['paquete']} {vuln['version']}: {vuln['id']}" if vuln
                              else "Ninguna vulnerabilidad conocida.")
    if "archivos" in reporte:
        documento.subtitulo("Resultado por archivo")
        documento.tabla(["Archivo", "Total", "Aprob.", "Fallidas", "Omit.", "Seg."],
                        [[a["archivo"], a["total"], a["aprobadas"], a["fallidas"] + a["errores"], a["omitidas"],
                          a["segundos"]] for a in reporte["archivos"]],
                        [296, 40, 45, 50, 40, 45],
                        [[None, None, None, "rojo" if a["fallidas"] + a["errores"] else None, None, None]
                         for a in reporte["archivos"]])
        documento.subtitulo("Pruebas fallidas")
        for fallo in reporte["fallos"][:150] or [None]:
            if fallo:
                documento.parrafo(f"{fallo['archivo']}::{fallo['prueba']}", 9, negrita=True)
                documento.parrafo(fallo["mensaje"] or "(sin mensaje)", 8.5, "gris", sangria=12)
            else:
                documento.parrafo("Ninguna.")
    documento.guardar(ruta)


def main():
    analizador = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    analizador.add_argument("tipo", choices=[*PYTEST, "seguridad", "carga"])
    analizador.add_argument("--modo", choices=list(ESCALONES), default="normal", help="Solo para carga")
    analizador.add_argument("--segundos", type=int, default=60, help="Duración de cada escalón de carga")
    argumentos = analizador.parse_args()
    if argumentos.tipo == "seguridad":
        reporte = correr_seguridad()
    elif argumentos.tipo == "carga":
        reporte = correr_carga(argumentos.modo, argumentos.segundos)
    else:
        reporte = correr_pytest(argumentos.tipo)
    destino = escribir(reporte)
    print("\n" + "=" * 72)
    print(f" {reporte['titulo']}")
    print(f" Fecha:     {reporte['fecha']}")
    print(f" Estado:    {reporte['estado']}")
    print(f" Resultado: {linea_resumen(reporte)}")
    print(f" Evidencia: {destino.relative_to(RAIZ)}{os.sep}{reporte['tipo']}-report.md / .json / -latest.pdf")
    print("=" * 72)
    return 0 if reporte["estado"] == "APROBADO" else 1


if __name__ == "__main__":
    sys.exit(main())
