"""Keep new optimization admissions separate from recovery and reads."""

import json
import os
import time

from jwt import InvalidTokenError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.shared.security import decode_access_token


ADMISSION_PATHS = frozenset({
    "/api/optimization/start",
    "/api/optimization/rasterize",
    "/api/optimization/runs",
    "/api/optimization/runs/durable",
    "/api/optimization/comparisons",
    "/api/optimization/comparisons-v2",
})
ADMISSION_CLOSED_CODE = "OPTIMIZATION_ADMISSIONS_CLOSED"
ADMISSION_CLOSED_DETAIL = {
    "code": ADMISSION_CLOSED_CODE,
    "message": "Las nuevas optimizaciones no están disponibles temporalmente.",
    "request_accepted": False,
}
_COMPARISON_V2_PATH = "/api/optimization/comparisons-v2"
_MAX_ACCEPTANCE_SECONDS = 7200
_MAX_ID = 2147483647


def optimization_admissions_open() -> bool:
    return os.getenv("NEWGLASS_OPTIMIZATION_ADMISSIONS") == "open"


def _acceptance_orders(scope: Scope) -> frozenset[int]:
    headers = Headers(scope=scope).getlist("authorization")
    if len(headers) != 1 or len(headers[0]) > 4096:
        return frozenset()
    scheme, _, token = headers[0].partition(" ")
    if scheme.lower() != "bearer" or not token:
        return frozenset()
    try:
        document = json.loads(os.getenv("NEWGLASS_OPTIMIZATION_ACCEPTANCE_SCOPE", ""))
        expires_at = document["expires_at"]
        users = document["users"]
        if (type(expires_at) is not int or not 0 < expires_at - time.time() <= _MAX_ACCEPTANCE_SECONDS
                or not isinstance(users, dict) or not 1 <= len(users) <= 2):
            return frozenset()
        subject = decode_access_token(token)["sub"]
        orders = users.get(subject)
        if (not isinstance(orders, list) or not 1 <= len(orders) <= 50
                or not all(type(order) is int and 0 < order <= _MAX_ID for order in orders)):
            return frozenset()
        return frozenset(orders)
    except (InvalidTokenError, ValueError, KeyError, TypeError, RecursionError):
        return frozenset()


class OptimizationAdmissionGate:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            path = scope["path"]
            root_path = scope.get("root_path", "")
            if root_path and path.startswith(root_path + "/"):
                path = path[len(root_path):]
            path = path.rstrip("/")
            if path in ADMISSION_PATHS and not optimization_admissions_open():
                if (path == _COMPARISON_V2_PATH
                        and os.getenv("NEWGLASS_OPTIMIZATION_ADMISSIONS") == "acceptance"
                        and (orders := _acceptance_orders(scope))):
                    scope.setdefault("state", {})["optimization_acceptance_orders"] = orders
                    await self.app(scope, receive, send)
                    return
                response = JSONResponse(
                    {"detail": ADMISSION_CLOSED_DETAIL},
                    status_code=503,
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
