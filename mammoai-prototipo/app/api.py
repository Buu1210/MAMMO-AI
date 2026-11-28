from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_DIR = Path(__file__).resolve().parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from loguru import logger
from src.auth import require_roles
from src.config import Config
from src.database import SessionLocal, User
from src.clinical_workflow import authorized_record, clinical_path, ensure_report_pdf, ensure_schema, record_download, submit_study
from src.viewer import MAX_BYTES
from app.auth_routes import admin_router, auth_router
from app.feedback_routes import feedback_router

API_VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_schema()
    yield


PRODUCTION = os.environ.get("MAMMOAI_ENV", "").lower() == "production"
# PARCHE-04 · Documentación interactiva expuesta: /docs, /redoc y /openapi.json solo en desarrollo.
app = FastAPI(title="MammoAI API", version=API_VERSION, description="Análisis investigacional autenticado de mamografías",
              lifespan=lifespan, docs_url=None if PRODUCTION else "/docs", redoc_url=None if PRODUCTION else "/redoc",
              openapi_url=None if PRODUCTION else "/openapi.json")

# PARCHE-02 · CORS abierto a cualquier origen: lista explícita, nunca "*".
_origins = [o for o in (os.environ.get("MAMMOAI_CORS_ORIGINS", "").split(",") if os.environ.get("MAMMOAI_CORS_ORIGINS")
            else Config().get("api", "cors_origins", default=[])) if o and o.strip() != "*"]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "PATCH"], allow_headers=["Authorization", "Content-Type"])


class SecurityHeadersMiddleware:
    """PARCHE-03 · Cabeceras de seguridad ausentes (CSP, anti-clickjacking, no-sniff, caché)."""

    HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        (b"cross-origin-opener-policy", b"same-origin"),
        (b"cross-origin-resource-policy", b"same-origin"),
        (b"cache-control", b"no-store"),
        (b"pragma", b"no-cache"),
    ]
    API_CSP = b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    DOCS_CSP = (b"default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                b"style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
                b"frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_docs = scope.get("path", "") in ("/docs", "/redoc")

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"server"]
                headers += self.HEADERS + [(b"content-security-policy", self.DOCS_CSP if is_docs else self.API_CSP)]
                if scope.get("scheme") == "https":
                    headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimitMiddleware:
    def __init__(self, app: Any, limit: int = 100) -> None:
        self.app, self.limit = app, limit
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        now = time.monotonic()
        key = (scope.get("client") or ("unknown",))[0]
        with self.lock:
            recent = self.hits.setdefault(key, deque())
            while recent and now - recent[0] > 60:
                recent.popleft()
            blocked = len(recent) >= self.limit
            if not blocked:
                recent.append(now)
            if len(self.hits) > 10000:
                self.hits = {k: values for k, values in self.hits.items() if values and now - values[-1] <= 60}
        if blocked:
            await JSONResponse({"detail": "Límite de peticiones excedido"}, status_code=429)(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(RateLimitMiddleware, limit=int(os.environ.get("MAMMOAI_RATE_LIMIT") or Config().get("api", "rate_limit", default=100)))
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(feedback_router)


@app.get("/health")
@app.get("/api/v1/health")
def health() -> Dict[str, Any]:
    # PARCHE-07 · /health sin autenticación ya no revela modelo, versión ni hardware.
    from src.serving import descriptor
    try:
        descriptor()
        return {"status": "ok"}
    except Exception:
        return {"status": "model_unavailable"}


def _analyze_file(content: bytes, filename: str, laterality: str, patient_age: Optional[int],
                  with_gradcam: bool, with_report: bool, deidentify: bool, user: User) -> Dict[str, Any]:
    import app_utils as au
    if patient_age is not None and not 0 <= patient_age <= 120:
        raise HTTPException(400, "Edad fuera de rango")
    deidentified = False
    if deidentify and Path(filename).suffix.lower() in (".dcm", ".dicom"):
        from src.deidentify import deidentify_bytes
        try:
            content = deidentify_bytes(content, config=Config())
            deidentified = True
        except Exception as exc:
            raise HTTPException(422, "No se pudo desidentificar el DICOM; el original no se guardó.") from exc
    identity = user.to_dict()
    record_id = submit_study(content, filename, identity, uuid.uuid4().hex)
    analysis = au.perform_analysis(content, filename, laterality, patient_age or 0, record_id, identity)
    result = analysis["result"]
    return {"analysis_id": record_id, "filename": filename, "is_demo": False, "deidentified": deidentified,
            "classification": {"label": result["binary_label"], "confidence": result["binary_confidence"],
                               "note": "Clasificación preliminar de apoyo; no es un diagnóstico."},
            "prediction": {"label": result["prediction_label"], "index": result["prediction"]},
            "confidence": result["confidence"], "class_probabilities": result["class_probabilities"],
            "density": {"label": result["density_label"], "index": result["density"]},
            "birads": analysis["birads"], "risk_score": analysis["risk"], "laterality": laterality,
            "model_version": analysis["model_version"], "threshold": analysis["threshold"],
            "gradcam": {"overlay": f"/api/v1/analyses/{record_id}/overlay", "method": "Grad-CAM"} if with_gradcam and analysis["cam_path"] else None,
            "report": {"report_id": analysis["report_id"], "birads_category": analysis["birads"],
                       "risk_level": analysis["report"].risk_level, "pdf_path": f"/api/v1/analyses/{record_id}/report"} if with_report else None}


@app.post("/api/v1/analyze")
def analyze(request: Request, file: UploadFile = File(...), laterality: str = Form("N/A"),
            patient_age: Optional[int] = Form(None), gradcam: bool = Form(False), report: bool = Form(False),
            deidentify: bool = Form(True), user: User = Depends(require_roles("admin", "medico", "operador"))) -> Dict[str, Any]:
    content = file.file.read(MAX_BYTES + 1)
    try:
        return {"status": "success", **_analyze_file(content, file.filename or "", laterality, patient_age, gradcam, report, deidentify, user)}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, "Acceso denegado") from exc
    except Exception as exc:
        logger.exception("Error en análisis API")
        raise HTTPException(500, "No se pudo completar el análisis. Consulta el estado del estudio antes de repetir.") from exc


@app.post("/api/v1/batch")
def analyze_batch(request: Request, files: List[UploadFile] = File(...), gradcam: bool = Form(False),
                  report: bool = Form(False), deidentify: bool = Form(True),
                  user: User = Depends(require_roles("admin", "medico", "operador"))) -> Dict[str, Any]:
    if len(files) > 20:
        raise HTTPException(422, "Máximo 20 imágenes por lote")
    results = []
    for file in files:
        try:
            results.append(analyze(request, file, "N/A", None, gradcam, report, deidentify, user))
        except HTTPException as exc:
            results.append({"status": "error", "filename": file.filename, "detail": exc.detail, "status_code": exc.status_code})
    return {"status": "success", "n_files": len(results), "results": results}


@app.get("/api/v1/analyses/{record_id}/{artifact}")
def download_artifact(record_id: int, artifact: str,
                      user: User = Depends(require_roles("admin", "medico", "operador"))) -> FileResponse:
    field = {"report": "pdf_saved_path", "overlay": "overlay_path"}.get(artifact)
    if field is None:
        raise HTTPException(404, "Artefacto no disponible")
    try:
        with SessionLocal() as db:
            record = authorized_record(db, user.to_dict(), record_id, professional=True)
            value = (record.artifacts or {}).get(field)
            if not value:
                raise HTTPException(404, "Artefacto no disponible")
            artifacts = dict(record.artifacts or {})
        path = ensure_report_pdf(artifacts) if artifact == "report" else clinical_path(value)
        record_download(user.to_dict(), record_id, artifact)
        return FileResponse(path, filename=f"study_{record_id}{path.suffix}")
    except PermissionError as exc:
        raise HTTPException(403, "Acceso denegado") from exc


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=str(Config().get("api", "host", default="127.0.0.1")),
                port=int(Config().get("api", "port", default=8000)))
