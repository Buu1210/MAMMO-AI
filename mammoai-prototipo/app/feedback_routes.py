"""
Endpoints de feedback y revisión radiológica de MammoAI.

    GET  /api/v1/feedback/pending      → análisis pendientes de revisión
    POST /api/v1/feedback/{record_id}  → registrar revisión/corrección
    GET  /api/v1/feedback/summary      → métricas de concordancia IA ↔ radiólogo
    GET  /api/v1/feedback/export       → CSV de revisiones (solo admin)

Acceso: roles ``medico`` y ``admin``; la exportación solo ``admin``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.auth import get_current_user, require_roles
from src.database import AnalysisRecord, User, get_db, log_audit
from src.feedback import (
    agreement_stats,
    export_feedback_csv,
    list_feedback,
    pending_reviews,
    record_feedback,
)

feedback_router = APIRouter(prefix="/api/v1/feedback", tags=["feedback"])


class FeedbackRequest(BaseModel):
    feedback_label: Optional[str] = Field(None, max_length=20)
    feedback_density: Optional[str] = Field(None, max_length=48)
    feedback_birads: Optional[str] = Field(None, max_length=16)
    comment: Optional[str] = Field(None, max_length=500)


def _audit(
    db: Session,
    request: Request,
    user: User,
    action: str,
    resource: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    try:
        log_audit(
            db,
            user.id,
            request.client.host if request.client else "unknown",
            action,
            resource,
            details,
        )
    except Exception:
        db.rollback()


@feedback_router.get("/pending")
def feedback_pending(
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("medico", "admin")),
) -> Dict[str, Any]:
    """Lista los análisis pendientes de revisión radiológica."""
    from src.clinical_workflow import visible_records
    rows = visible_records(db, user).filter(AnalysisRecord.reviewed.is_(False), AnalysisRecord.is_demo.is_(False), AnalysisRecord.prediction_label.is_not(None)).order_by(AnalysisRecord.created_at).limit(limit).all()
    return {
        "status": "success",
        "count": len(rows),
        "records": [r.to_dict() for r in rows],
    }


@feedback_router.post("/{record_id}")
def feedback_submit(
    record_id: int,
    payload: FeedbackRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("medico", "admin")),
) -> Dict[str, Any]:
    """
    Registra la revisión de un análisis.

    Si ``feedback_label`` se omite, se confirma la predicción del modelo
    (concordancia = True).
    """
    if not payload.feedback_label and not payload.feedback_density and not payload.feedback_birads and not payload.comment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Indique una corrección o un comentario para registrar la revisión",
        )
    try:
        record = record_feedback(
            db,
            record_id,
            reviewer=user,
            feedback_label=payload.feedback_label,
            feedback_density=payload.feedback_density,
            feedback_birads=payload.feedback_birads,
            comment=payload.comment,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="No autorizado para revisar este estudio") from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    return {"status": "success", "record": record.to_dict()}


@feedback_router.get("/summary")
def feedback_summary(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("medico", "admin")),
) -> Dict[str, Any]:
    """Métricas de concordancia entre la IA y las revisiones radiológicas."""
    from src.clinical_workflow import visible_records
    from src.feedback import summarize_records
    rows = [r.to_dict() for r in visible_records(db, user).all()]
    stats = summarize_records(rows)
    return {"status": "success", **stats, "total_analyses": stats["completed"]}


@feedback_router.get("/export")
def feedback_export(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("admin")),
) -> FileResponse:
    """Exporta las revisiones en CSV (solo administradores)."""
    csv_path = export_feedback_csv(db)
    return FileResponse(
        path=str(csv_path),
        media_type="text/csv",
        filename=Path(csv_path).name,
    )
