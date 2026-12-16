# Reportes de pruebas

Aquí queda la evidencia de cada ejecución, una carpeta por tipo de prueba. El script
`python scripts/run_reported_tests.py <tipo>` crea o reemplaza los tres primeros archivos;
la captura la agrega la persona que ejecutó la prueba.

| Archivo | Quién lo genera | Contenido |
|---|---|---|
| `<tipo>-report.md` | El script | Fecha (hora de Lima), comando, conteos y detalle por archivo |
| `<tipo>-report.json` | El script | Los mismos datos en JSON, de donde salen los números del README |
| `<tipo>-latest.pdf` | El script | El reporte listo para imprimir o adjuntar |
| `<tipo>-terminal.png` | El integrante | Captura de su terminal al terminar el comando (comando, resumen y hora visibles) |

Las carpetas `carga/` y `carga-estres/` también guardan el informe HTML y los CSV de Locust.
