"""Keep new optimization admissions separate from recovery and reads."""

import os

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


ADMISSION_PATHS = frozenset({
    "/api/optimization/start",
    "/api/optimization/rasterize",
    "/api/optimization/runs",
    "/api/optimization/runs/durable",
    "/api/optimization/comparisons",
    "/api/optimization/comparisons-v2",
})
ADMISSION_CLOSED_CODE = "OPTIMIZATION_ADMISSIONS_CLOSED"


def optimization_admissions_open() -> bool:
    return os.getenv("NEWGLASS_OPTIMIZATION_ADMISSIONS") == "open"


class OptimizationAdmissionGate:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            path = scope["path"]
            root_path = scope.get("root_path", "")
            if root_path and path.startswith(root_path + "/"):
                path = path[len(root_path):]
            if path.rstrip("/") in ADMISSION_PATHS and not optimization_admissions_open():
                response = JSONResponse(
                    {"detail": {
                        "code": ADMISSION_CLOSED_CODE,
                        "message": "Las nuevas optimizaciones no están disponibles temporalmente.",
                        "request_accepted": False,
                    }},
                    status_code=503,
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
