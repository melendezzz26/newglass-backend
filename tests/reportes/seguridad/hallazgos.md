# Revisión de hallazgos de seguridad — NewGlass Backend

**Fecha del análisis:** 2026-12-16  
**Fuentes analizadas (sin modificar código):**
- Informe pasivo OWASP ZAP 2.17.0: `tests/reportes/seguridad/zap/zap-report.json` y `tests/reportes/seguridad/zap/zap-report.html` (escaneo en `Modo estándar` sobre `http://127.0.0.1:8000`, `82` endpoints).
- Reporte estático y de dependencias: `tests/reportes/seguridad/seguridad-report.json` (`bandit` y `pip-audit`).

---

## 1. Alertas de OWASP ZAP (`tests/reportes/seguridad/zap/zap-report.json`)

Conteo reportado por ZAP: **0 Alto**, **3 Medio** (`7` instancias), **1 Bajo** (`2` instancias) y **2 Informativo** (`3` instancias). Todas las alertas de riesgo Medio y Bajo corresponden exclusivamente a las páginas HTML de documentación (`/docs` y `/redoc`), no a los endpoints JSON `/api/*`.

| Alerta | Riesgo | URL | ¿Aplica a NewGlass? | ¿Qué haríamos? |
| :--- | :--- | :--- | :--- | :--- |
| **CSP: Failure to Define Directive with No Fallback** (`10055-13`, CWE-693) | Medio (Alta) | `http://127.0.0.1:8000/docs`<br>`http://127.0.0.1:8000/redoc` | Aplica parcialmente: solo afecta a las cabeceras `content-security-policy` de las páginas HTML de documentación (`/docs` y `/redoc`), donde falta la directiva `form-action` (que según el informe no hace fallback a `default-src`). No afecta a los endpoints JSON de negocio. | Agregar `form-action 'none'` (o `'self'`) en la cabecera `Content-Security-Policy` de `/docs` y `/redoc` (solicitar arreglo menor / issue si se mantienen expuestos), o deshabilitar `/docs` y `/redoc` en el entorno publicado. |
| **CSP: style-src unsafe-inline** (`10055-6`, CWE-693) | Medio (Alta) | `http://127.0.0.1:8000/docs`<br>`http://127.0.0.1:8000/redoc` | Aplica solo a las vistas HTML de documentación (`/docs` y `/redoc`), cuya cabecera `content-security-policy` incluye `style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net`. No aplica al tráfico `/api/*` ni al frontend SPA. | Evaluar solicitar el ajuste para quitar `'unsafe-inline'` usando hashes/nonces o CSS propio en Swagger/ReDoc, o deshabilitar `/docs` y `/redoc` en producción si no son necesarios públicamente. |
| **Falta atributo de integridad de recursos secundarios** (`90003`, CWE-345) | Medio (Alta) | `http://127.0.0.1:8000/docs` (`swagger-ui.css` y `swagger-ui-bundle.js`)<br>`http://127.0.0.1:8000/redoc` (`redoc.standalone.js`) | Aplica a las etiquetas `<link>` y `<script>` externas hacia `https://cdn.jsdelivr.net` en `/docs` y `/redoc`, que no incluyen el atributo `integrity` (SRI). No aplica a los endpoints JSON `/api/*`. | Pedir el arreglo en un issue para añadir el atributo `integrity` (SRI) a los recursos externos o servir los estáticos de Swagger/ReDoc desde el propio backend (o desactivar `/docs` y `/redoc` en producción). |
| **Inclusión de archivos fuente JavaScript entre dominios** (`10017`, CWE-829) | Bajo (Media) | `http://127.0.0.1:8000/docs` (`swagger-ui-bundle.js`)<br>`http://127.0.0.1:8000/redoc` (`redoc.standalone.js`) | Aplica solo a `/docs` y `/redoc`, que cargan los scripts de Swagger UI (`5.31.0`) y ReDoc (`2.5.0`) desde el dominio externo `cdn.jsdelivr.net` (no controlable por usuarios finales). No aplica a `/api/*`. | Mantenerlo como riesgo bajo aceptado en desarrollo/documentación con fuente fija de confianza (`cdn.jsdelivr.net`), o servir los bundles localmente / deshabilitar `/docs` y `/redoc` en producción. |
| **Aplicación Web Moderna** (`10109`) | Informativo (Media) | `http://127.0.0.1:8000/docs`<br>`http://127.0.0.1:8000/redoc` | No es una vulnerabilidad (aviso heurístico porque las páginas cargan scripts sin enlaces HTML tradicionales). | Ninguna acción necesaria, tal como indica el propio informe (*«Se trata de una alerta informativa, por lo que no es necesario realizar ningún cambio»*). |
| **Petición de Autenticación Identificada** (`10111`) | Informativo (Alta) | `http://127.0.0.1:8000/api/auth/login` (`POST`) | No es una vulnerabilidad: identifica el endpoint de inicio de sesión (`username`, `password`) para el rastreo/autenticación de ZAP. | Ninguna acción necesaria, tal como indica el propio informe (*«Se trata de una alerta informativa y no de una vulnerabilidad, por lo que no hay nada que corregir»*). |

---

## 2. Hallazgos de Bandit (`tests/reportes/seguridad/seguridad-report.json`)

`bandit` analizó `19,459` líneas de `app/` y reportó **2 hallazgos** (`0` altos, `1` medio, `1` bajo). `pip-audit` reportó **0 vulnerabilidades** en `39` paquetes.

| Regla | Severidad | Archivo y línea | Veredicto | Explicación |
| :--- | :--- | :--- | :--- | :--- |
| **B105** | LOW | `app/modules/authentication/application/use_cases.py:22` | **Falso positivo** | La constante `DUMMY_PASSWORD_HASH` contiene un hash `bcrypt` (coste `12`) de una contraseña aleatoria descartada, no una credencial real ni una clave de acceso. Se usa únicamente en `authenticate()` cuando el usuario no existe (`account is None`, línea 40) para ejecutar `verify_password(...)` e igualar el tiempo de respuesta respecto a usuarios existentes, evitando la enumeración de cuentas por tiempo. |
| **B608** | MEDIUM | `app/modules/events/infrastructure/postgres_source.py:93` | **Falso positivo** | Bandit detecta el f-string dentro de `text(f"DELETE FROM eventos_sistema WHERE fecha < now() - interval '{RETENTION}'")`, pero el único valor interpolado es la constante literal `RETENTION = "1 day"` definida en la línea 30 del mismo archivo. No entra ningún dato del usuario ni parámetro externo, por lo que no existe vector de inyección SQL. |
