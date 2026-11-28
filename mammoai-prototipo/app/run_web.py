"""Arranque de la app web con cabeceras de seguridad (PARCHE-12).

Streamlit no permite configurar cabeceras HTTP. Este lanzador agrega un middleware
ASGI al servidor Starlette de Streamlit (>= 1.67), antes de que atienda la primera
petición, con las cabeceras que OWASP ZAP marcó como ausentes: anti-clickjacking,
CSP, X-Content-Type-Options y Referrer-Policy.

Uso (reemplaza a ``streamlit run app/streamlit_app.py``):
    python app/run_web.py [--server.port 8501 ...]
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent

# Orígenes que pueden mostrar la app dentro de su página (p. ej. "https://huggingface.co" en un Space).
# Sin la variable, solo el mismo sitio (anti-clickjacking completo).
_EXTRA_ANCESTORS = " ".join(o for o in os.environ.get("MAMMOAI_FRAME_ANCESTORS", "").split()
                            if o.startswith("https://") and "*" not in o)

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
    f"frame-ancestors 'self' {_EXTRA_ANCESTORS}".strip(),
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}
if not _EXTRA_ANCESTORS:  # X-Frame-Options no admite listas: solo se usa sin orígenes extra
    SECURITY_HEADERS["X-Frame-Options"] = "SAMEORIGIN"

class SecurityHeadersMiddleware:
    """Middleware ASGI: agrega las cabeceras a todas las respuestas HTTP."""

    def __init__(self, app) -> None:
        self.app = app
        self.headers = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]

    ASSET_PREFIXES = ("/static/", "/_stcore/", "/media/", "/component/", "/app/static/")

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_page = not scope.get("path", "/").startswith(self.ASSET_PREFIXES)
        if is_page:
            # Las páginas se reescriben (idioma), así que se piden sin compresión.
            scope = {**scope, "headers": [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"accept-encoding"]}
        state = {"start": None, "html": False, "body": []}

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {k for k, _ in self.headers} | {b"server"}
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in names] + self.headers
                content_type = dict(headers).get(b"content-type", b"")
                if is_page and content_type.startswith(b"text/html"):
                    state.update(start={**message, "headers": headers}, html=True)
                    return
                message["headers"] = headers
                await send(message)
                return
            if state["html"] and message["type"] == "http.response.body":
                state["body"].append(message.get("body", b""))
                if message.get("more_body"):
                    return
                body = mark_spanish(b"".join(state["body"]))
                start = state["start"]
                start["headers"] = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"] + [
                    (b"content-length", str(len(body)).encode())]
                await send(start)
                await send({"type": "http.response.body", "body": body, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_with_headers)


def mark_spanish(html: bytes) -> bytes:
    """Declara la página en español y no traducible.

    Streamlit sirve index.html con lang="en"; Chrome ofrece "traducir" la página y, al hacerlo,
    traduce también los nombres de los íconos de Material Symbols (p. ej. "favorite" -> "FAVORITO"),
    que dejan de dibujarse. Con lang="es", translate="no" y la etiqueta notranslate de Google no ocurre.
    """
    html = html.replace(b'<html lang="en">', b'<html lang="es" translate="no" class="notranslate">', 1)
    if b'name="google"' not in html:
        html = html.replace(b"<head>", b'<head><meta name="google" content="notranslate" />', 1)
    return html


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
