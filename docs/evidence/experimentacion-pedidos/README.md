# Experimentación de los seis motores por pedidos (Colab)

Notebook: [`Experimentacion_Seis_Motores_Pedidos.ipynb`](Experimentacion_Seis_Motores_Pedidos.ipynb)

Abrir en Colab:
https://colab.research.google.com/github/melendezzz26/newglass-backend/blob/main/docs/evidence/experimentacion-pedidos/Experimentacion_Seis_Motores_Pedidos.ipynb

Luego *Entorno de ejecución → Ejecutar todas*. Con 100 pedidos la corrida tarda unos 10 minutos.

**Versión de los motores:** el notebook fija `COMMIT = 106d6f4` (versión de `main` al 16/12/2026).
Las tablas y figuras guardadas se obtuvieron con ese commit. Respecto de la corrida anterior (commit `88ef4c6`), las
disposiciones, las planchas, los trazos y el aprovechamiento no cambian; sí cambian la **merma** y el **retazo
recuperable**, porque desde `b59301a` una plancha puede devolver varios retazos al inventario y la merma se calcula
sobre esa política. Quien compare con una corrida propia debe usar el mismo commit y los mismos parámetros de la celda 2.

La versión guardada en el repositorio ya está ejecutada con 100 pedidos generados con la semilla 2026, de modo que
las tablas y los gráficos se ven sin ejecutar nada. La carpeta `resultados_experimento/` contiene las figuras en PNG,
el Excel de resultados, la plantilla de pedidos y el Excel con los 100 pedidos usados.

## Qué cambió respecto del notebook anterior y por qué

| Antes | Ahora | Por qué |
|---|---|---|
| Leía resultados ya guardados (CSV de commits antiguos); no ejecutaba los motores. | Descarga el backend en un commit fijo y ejecuta los seis motores de producción (`EngineExecutionAdapter`) en el propio Colab. | El profesor pidió probar los motores; ahora la evidencia se produce en el notebook y se puede repetir. |
| La unidad era la pieza o la "carga" (50, 100, 200, 300 cuadrados iguales de 100 × 100 mm). | La unidad es el **pedido**. Se eligen 100, 200, 300 u otro número de pedidos. | Indicación del profesor: 100 pedidos, no 100 figuras. Las piezas iguales hacían que los motores empataran. |
| Una sola entrada sintética. | Dos entradas: **subir un Excel** con pedidos (con plantilla descargable y un ejemplo de N pedidos ya llenado) o **generar** los pedidos automáticamente. Si no se sube nada, se generan. | Pedido del usuario: poder probar con pedidos propios o generados. |
| Sin variabilidad de tamaño. | Pedidos pequeños (5–20 piezas), medianos (21–50) y grandes (51–100), por defecto 30 % / 50 % / 20 %, configurables. Piezas mixtas: rectángulos, círculos, trapecios, triángulos, y retazos de inventario en algunos pedidos. | Que el experimento se parezca a un taller real y que los motores tengan decisiones distintas que tomar. |
| Métricas de tiempo, memoria y merma por carga. | Por motor: **error promedio** respecto a la mejor solución conocida (con IC 95 %), exceso de merma, % de pedidos donde logra la mejor, **planchas**, **trazos de corte**, retazo recuperable, aprovechamiento y **tiempo**. También por tamaño de pedido. | Lo que pidió el profesor: desperdicio, planchas, cortes, tiempo y error promedio. |
| No se medía la diferenciación entre motores. | Matriz de % de pedidos en que cada par de motores obtiene métricas distintas y disposición distinta, más prueba de Friedman con W de Kendall. | Demostrar que los seis motores se comportan distinto. |
| Planchas de un motor en figuras separadas, cada una con su propia escala, colores por defecto y etiquetas superpuestas. | Una figura por pedido: **una fila por motor y una columna por plancha, todas a la misma escala**, con una leyenda única (pieza / retazo recuperable / merma) y las métricas de cada motor al lado. Vista ampliada con los trazos de corte. | Las imágenes no se veían juntas y confundían a quien no es del tema. |
| Gráficos con colores distintos en cada figura. | Un color fijo por motor en todos los gráficos (paleta apta para daltonismo), títulos que dicen qué se mide, unidad y si conviene un valor alto o bajo, mejor valor resaltado. | Legibilidad en una presentación. |
| Sin comprobación de repetibilidad en el propio notebook. | Semilla fija y una celda que repite 5 pedidos y verifica que disposición y métricas coincidan exactamente. | Corridas deterministas. |

## Definiciones

* **Mejor solución conocida** de un pedido: entre los seis motores, la que coloca más piezas y, a igualdad, usa menos
  material; si empatan, la de menor merma. No es un óptimo demostrado.
* **Error de material (%)** = (material del motor − material de la mejor) / material de la mejor × 100.
* **Exceso de merma (pp)** = (merma del motor − menor merma del pedido) / área de las piezas × 100.
* **Trazos de corte**: pasadas rectas de la cortadora. Bordes alineados de varias piezas sobre una misma recta cuentan
  como un solo trazo si entre ellos no hay otra pieza; cada borde inclinado y cada círculo cuentan como uno. Es una
  estimación geométrica calculada en el notebook a partir de las posiciones, no una métrica del backend.
* **Merma** y **retazo recuperable** son las métricas del backend (`calculate_metrics`, política corregida, mínimo
  100 × 100 mm).

## Reproducir fuera de Colab

```bash
cd newglass-backend/docs/evidence/experimentacion-pedidos
pip install pandas numpy matplotlib scipy openpyxl nbconvert ipykernel
jupyter nbconvert --to notebook --execute Experimentacion_Seis_Motores_Pedidos.ipynb --output corrida.ipynb
```

Dentro del repositorio el notebook usa el backend local en lugar de clonarlo. Las disposiciones y métricas son idénticas
entre corridas con la misma semilla; solo cambian los tiempos.
