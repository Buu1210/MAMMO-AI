"""
Sistema de feedback y corrección radiológica de MammoAI.

Permite a los radiólogos revisar los análisis del modelo, confirmar o
corregir la predicción (clase, densidad ACR y BI-RADS) y registrar
comentarios. Los datos corregidos se usan para:

  * Medir la **concordancia** entre la IA y el criterio del radiólogo.
  * Exportar un CSV de revisión para futuros fine-tunings del modelo.

Las revisiones quedan vinculadas a ``AnalysisRecord`` (``reviewed_by``,
``reviewed_at``, ``feedback_*``, ``agreement``) y auditadas en
``audit_logs``.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy.orm import Session

from src.config import Config
from src.database import AnalysisRecord, User
from src.utils import ensure_dir

# Etiquetas válidas para correcciones
VALID_LABELS = ("Normal", "Benigno", "Maligno")
VALID_DENSITIES = (
    "ACR-a (Predominantemente graso)",
    "ACR-b (Densidades fibroglandulares dispersas)",
    "ACR-c (Heterogéneamente denso)",
    "ACR-d (Extremadamente denso)",
)
VALID_BIRADS = tuple(f"BI-RADS {i}" for i in range(0, 7))


# ====================================================================== #
#  Operaciones de revisión
# ====================================================================== #

def pending_reviews(db: Session, limit: int = 50) -> List[AnalysisRecord]:
    """Devuelve los análisis pendientes de revisión (más antiguos primero)."""
    return (
        db.query(AnalysisRecord)
        .filter(AnalysisRecord.reviewed.is_(False))
        .order_by(AnalysisRecord.created_at.asc())
        .limit(limit)
        .all()
    )


def record_feedback(
    db: Session,
    record_id: int,
    reviewer: User,
    feedback_label: Optional[str] = None,
    feedback_density: Optional[str] = None,
    feedback_birads: Optional[str] = None,
    comment: Optional[str] = None,
) -> AnalysisRecord:
    """
    Registra la revisión/corrección de un análisis.

    Args:
        db: Sesión activa.
        record_id: ID del ``AnalysisRecord`` a revisar.
        reviewer: Usuario radiólogo que realiza la revisión.
        feedback_label: Clase corregida (``None`` = confirmar la del modelo).
        feedback_density: Densidad ACR corregida (opcional).
        feedback_birads: Categoría BI-RADS corregida (opcional).
        comment: Comentario clínico (opcional).

    Returns:
        El ``AnalysisRecord`` actualizado.

    Raises:
        ValueError: Si el registro no existe, ya fue revisado o algún
                    valor corregido no es válido.
    """
    from src.clinical_workflow import authorized_record, require_user
    from src.database import log_audit
    reviewer = require_user(db, reviewer.to_dict(), ("medico",))
    record = authorized_record(db, reviewer.to_dict(), record_id, professional=True)
    if record.is_demo or record.prediction_label not in VALID_LABELS:
        raise ValueError("Solo se pueden revisar análisis reales con clasificación registrada.")
    if record.reviewed:
        raise ValueError(f"El análisis {record_id} ya fue revisado")

    if feedback_label is not None and feedback_label not in VALID_LABELS:
        raise ValueError(f"Etiqueta inválida: {feedback_label}")
    if feedback_density is not None and feedback_density not in VALID_DENSITIES:
        raise ValueError(f"Densidad inválida: {feedback_density}")
    if feedback_birads is not None and feedback_birads not in VALID_BIRADS:
        raise ValueError(f"BI-RADS inválido: {feedback_birads}")
    if comment and len(comment) > 500:
        raise ValueError("El comentario no puede superar 500 caracteres")

    agreement = feedback_label is None or feedback_label == record.prediction_label
    changed = db.query(AnalysisRecord).filter(AnalysisRecord.id == record_id,
        AnalysisRecord.reviewed.is_(False), AnalysisRecord.published_at.is_(None)).update({
            "reviewed": True, "reviewed_by": reviewer.id, "reviewed_at": datetime.now(timezone.utc),
            "feedback_label": feedback_label, "feedback_density": feedback_density,
            "feedback_birads": feedback_birads, "feedback_comment": comment or None,
            "agreement": agreement, "status": "reviewed"}, synchronize_session=False)
    if changed != 1:
        raise ValueError("Otra revisión ya fue guardada; vuelve a cargar el estudio.")
    db.refresh(record)
    log_audit(db, reviewer.id, "clinical", "feedback_submit", f"analysis:{record.id}",
              {"agreement": record.agreement}, commit=False)
    db.commit()
    logger.info(
        "Feedback registrado: análisis {id} por {u} (concordancia={a})",
        id=record_id,
        u=reviewer.username,
        a=record.agreement,
    )
    return record


def list_feedback(
    db: Session, limit: int = 100, offset: int = 0
) -> Tuple[List[AnalysisRecord], int]:
    """Devuelve los análisis revisados (paginados) y el total."""
    total = db.query(AnalysisRecord).filter(AnalysisRecord.reviewed.is_(True)).count()
    rows = (
        db.query(AnalysisRecord)
        .filter(AnalysisRecord.reviewed.is_(True))
        .order_by(AnalysisRecord.reviewed_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return rows, total


def summarize_records(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    real = [r for r in records if not r.get("is_demo")]
    completed = [r for r in real if r.get("prediction_label") in VALID_LABELS]
    reviewed = [r for r in completed if r.get("reviewed") and r.get("agreement") is not None]
    agreed = sum(bool(r["agreement"]) for r in reviewed)
    from math import isfinite
    times = [float(r["inference_ms"]) for r in completed
             if r.get("inference_ms") is not None and isfinite(float(r["inference_ms"]))]
    suspicious = sum(r["prediction_label"] != "Normal" for r in completed)
    return {"received": len(real), "completed": len(completed), "reviewed": len(reviewed),
            "pending": len(real) - sum(bool(r.get("reviewed")) for r in real), "agreed": agreed,
            "agreement_rate": agreed / len(reviewed) if reviewed else None,
            "suspicious": suspicious, "suspicion_rate": suspicious / len(completed) if completed else None,
            "mean_ms": sum(times) / len(times) if times else None, "timed": len(times)}


def agreement_stats(db: Session) -> Dict[str, Any]:
    """
    Calcula métricas de concordancia IA ↔ radiólogo.

    Returns:
        Diccionario con totales, revisados, pendientes, concordancia y
        matriz simplificada de correcciones por clase.
    """
    total = db.query(AnalysisRecord).count()
    reviewed = db.query(AnalysisRecord).filter(AnalysisRecord.reviewed.is_(True)).count()
    pending = total - reviewed
    agreed = (
        db.query(AnalysisRecord)
        .filter(AnalysisRecord.reviewed.is_(True))
        .filter(AnalysisRecord.agreement.is_(True))
        .count()
    )

    corrections = {"Normal": 0, "Benigno": 0, "Maligno": 0}
    disagreed = (
        db.query(AnalysisRecord)
        .filter(AnalysisRecord.reviewed.is_(True))
        .filter(AnalysisRecord.agreement.is_(False))
        .all()
    )
    for row in disagreed:
        target = row.feedback_label or "Normal"
        corrections[target] = corrections.get(target, 0) + 1

    return {
        "total_analyses": total,
        "reviewed": reviewed,
        "pending": pending,
        "agreed": agreed,
        "disagreed": reviewed - agreed,
        "agreement_rate": round(agreed / reviewed, 4) if reviewed else None,
        "corrections_by_class": corrections,
    }


# ====================================================================== #
#  Exportación para fine-tuning
# ====================================================================== #

def export_feedback_csv(
    db: Session, output_path: Optional[Path] = None, config: Optional[Config] = None
) -> Path:
    """
    Exporta las revisiones a CSV (imagen + etiqueta corregida) para
    reentrenar el modelo.

    Columnas: ``id, report_id, image_path, prediction_label,
    feedback_label, feedback_density, feedback_birads, agreement,
    comment, reviewed_at``.
    """
    cfg = config or Config()
    out = Path(output_path) if output_path else (
        cfg.get_path("outputs") / "feedback" / "feedback_export.csv"
    )
    ensure_dir(out.parent)

    rows = (
        db.query(AnalysisRecord)
        .filter(AnalysisRecord.reviewed.is_(True))
        .order_by(AnalysisRecord.reviewed_at.asc())
        .all()
    )

    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "id", "report_id", "image_path", "prediction_label",
            "feedback_label", "feedback_density", "feedback_birads",
            "agreement", "comment", "reviewed_at",
        ])
        for r in rows:
            values = [
                r.id,
                r.report_id,
                r.image_path or "",
                r.prediction_label or "",
                r.feedback_label or r.prediction_label or "",
                r.feedback_density or "",
                r.feedback_birads or "",
                "1" if r.agreement else "0",
                r.feedback_comment or "",
                str(r.reviewed_at) if r.reviewed_at else "",
            ]
            writer.writerow(["'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values])

    logger.info("Feedback exportado a {p} ({n} filas)", p=out, n=len(rows))
    return out
