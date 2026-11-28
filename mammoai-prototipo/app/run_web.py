"""Arranque de la app web con cabeceras de seguridad (PARCHE-12).

Streamlit no permite configurar cabeceras HTTP. Este lanzador agrega un middleware
ASGI al servidor Starlette de Streamlit (>= 1.67), antes de que atienda la primera
petición, con las cabeceras que OWASP ZAP marcó como ausentes: anti-clickjacking,
CSP, X-Content-Type-Options y Referrer-Policy.

Uso (reemplaza a ``streamlit run app/streamlit_app.py``):
    python app/run_web.py [--server.port 8501 ...]
"""

from __future__ import annotations

import sys
from pathlib import Path

APP = Path(__file__).resolve().parent

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'",   # Streamlit y Plotly generan scripts en línea
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https://fonts.gstatic.com",
    "media-src 'self' data: blob:",
    "connect-src 'self'",                    # 'self' cubre el websocket del mismo origen (CSP3)
    "frame-src 'self' blob: data:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

class SecurityHeadersMiddleware:
    """Middleware ASGI: agrega las cabeceras a todas las respuestas HTTP."""

    def __init__(self, app) -> None:
        self.app = app
        self.headers = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {k for k, _ in self.headers} | {b"server"}
                message["headers"] = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names] + self.headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


def install() -> None:
    from starlette.middleware import Middleware
    import streamlit.web.server.starlette.starlette_app as starlette_app

    original = starlette_app.create_streamlit_middleware

    def with_security_headers():
        return [Middleware(SecurityHeadersMiddleware), *original()]

    starlette_app.create_streamlit_middleware = with_security_headers


def main() -> None:
    from streamlit.web import cli as stcli

    install()

    sys.argv = ["streamlit", "run", str(APP / "streamlit_app.py"), *sys.argv[1:]]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
