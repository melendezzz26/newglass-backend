from contextlib import asynccontextmanager
import asyncio
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from app.shared.config import cors_origins
from app.shared.observability.api_docs import install_api_docs
from app.shared.observability.health import router as health_router
from app.shared.security import SecurityHeadersMiddleware
from app.shared.security.validation_errors import sanitized_validation_handler
from app.shared.http_errors import install_database_error_handlers

from app.modules.authentication.presentation.router import router as authentication_router
from app.modules.inventory.presentation.router import router as inventory_router
from app.modules.users.presentation.router import router as users_router
from app.modules.users.presentation.roles_router import router as roles_router
from app.modules.orders.presentation.router import router as orders_router
from app.modules.clients.presentation.router import router as clients_router
from app.modules.optimization.presentation.admission_gate import OptimizationAdmissionGate
from app.modules.optimization.presentation.router import router as optimization_router
from app.modules.events.presentation.router import router as events_router

@asynccontextmanager
async def lifespan(app):
    from app.modules.optimization.presentation.comparison_supervision_v2 import get_comparison_v2_coordinator
    # The production provider starts no V2 calculation threads in the API.
    await asyncio.to_thread(get_comparison_v2_coordinator().start_service)
    try:
        yield
    finally:
        await asyncio.to_thread(get_comparison_v2_coordinator().shutdown)
        from app.modules.optimization.presentation.comparison_routes import get_comparison_runtime
        await asyncio.to_thread(get_comparison_runtime().shutdown)


app = FastAPI(
    title="Optimizador de Corte de Vidrio",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)
install_api_docs(app)

# TA-041: los errores 422 de validación nunca devuelven los datos enviados (p. ej., la contraseña).
app.add_exception_handler(RequestValidationError, sanitized_validation_handler)
# NG-08: pool agotado o base caída => 503 con Retry-After, nunca 500.
install_database_error_handlers(app)

# Run inside CORS and security headers, before an admission handler can write.
app.add_middleware(OptimizationAdmissionGate)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "PUT"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "If-None-Match"],
    expose_headers=["Location", "X-Comparison-Recovery", "ETag", "Retry-After"],
)

# Hardening defensivo: cabeceras HTTP de seguridad recomendadas por OWASP
app.add_middleware(SecurityHeadersMiddleware)

# Rutas de autenticaciÃ³n (HU-001)
app.include_router(authentication_router)
# Rutas de inventario (TA-003)
app.include_router(inventory_router)
# Rutas de gestiÃ³n de usuarios (HU-003)
app.include_router(users_router)
# Rutas de roles y permisos configurables (S1-RBAC)
app.include_router(roles_router)
# Rutas de pedidos (HU-007)
app.include_router(orders_router)
# Rutas de consulta y alta de clientes (HU-012 T02)
app.include_router(clients_router)
app.include_router(optimization_router)
# Notificaciones del servidor (SSE): sustituyen el sondeo de pedidos cada 15 s.
app.include_router(events_router)
app.include_router(health_router)


@app.get("/")
def inicio():
    return {
        "mensaje": "Backend del optimizador de vidrio funcionando"
    }
