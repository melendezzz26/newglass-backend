"""Interactive documentation with a route-specific script nonce."""
from secrets import token_urlsafe

from fastapi import FastAPI, Request
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)

CDN = "https://cdn.jsdelivr.net"
SWAGGER = f"{CDN}/npm/swagger-ui-dist@5.31.0"
REDOC = f"{CDN}/npm/redoc@2.5.0/bundles/redoc.standalone.js"
REDOC_ATTRIBUTION = "https://cdn.redoc.ly/redoc/logo-mini.svg"


def _openapi_url(request: Request, app: FastAPI) -> str:
    return request.scope.get("root_path", "").rstrip("/") + app.openapi_url


def _document(response, *, extra_image=None):
    nonce = token_urlsafe(24)
    response.body = response.body.replace(b"<script>", f'<script nonce="{nonce}">'.encode())
    response.headers["content-length"] = str(len(response.body))
    response.headers["cache-control"] = "no-store"
    images = "'self' data: " + extra_image if extra_image else "'self' data:"
    response.headers["content-security-policy"] = (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; "
        f"script-src 'nonce-{nonce}' {CDN}; style-src 'self' 'unsafe-inline' {CDN}; "
        f"connect-src 'self'; img-src {images}; font-src 'self' data:; worker-src blob:;"
    )
    return response


def install_api_docs(app: FastAPI) -> None:
    @app.api_route("/docs", methods=["GET", "HEAD"], include_in_schema=False)
    def swagger(request: Request):
        root = request.scope.get("root_path", "").rstrip("/")
        return _document(get_swagger_ui_html(
            openapi_url=_openapi_url(request, app),
            title=f"{app.title} - Swagger UI",
            oauth2_redirect_url=root + "/docs/oauth2-redirect",
            swagger_js_url=f"{SWAGGER}/swagger-ui-bundle.js",
            swagger_css_url=f"{SWAGGER}/swagger-ui.css",
            swagger_favicon_url="data:,",
        ))

    @app.api_route("/docs/oauth2-redirect", methods=["GET", "HEAD"], include_in_schema=False)
    def oauth_redirect():
        return _document(get_swagger_ui_oauth2_redirect_html())

    @app.api_route("/redoc", methods=["GET", "HEAD"], include_in_schema=False)
    def redoc(request: Request):
        return _document(get_redoc_html(
            openapi_url=_openapi_url(request, app),
            title=f"{app.title} - ReDoc",
            redoc_js_url=REDOC,
            redoc_favicon_url="data:,",
            with_google_fonts=False,
        ), extra_image=REDOC_ATTRIBUTION)
