from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from sqlalchemy import or_, inspect, text
from sqlalchemy.orm import Session

from src.config import Config
from src.database import (AnalysisRecord, AuditLog, Base, SessionLocal, SystemSetting, User, get_engine, log_audit,
                          role_allowed)
from src.viewer import decode_upload

STAFF = ("medico", "operador", "admin")  # superadmin hereda admin (role_allowed)


def storage_root() -> Path:
    return Path(os.environ.get("MAMMOAI_ARTIFACT_ROOT") or Config().get_path("outputs")) / "clinical"


def backup_database() -> Path:
    engine = get_engine()
    if engine.dialect.name != "sqlite" or engine.url.database == ":memory:":
        raise ValueError("La copia local solo admite SQLite; PostgreSQL requiere su procedimiento de backup.")
    folder = storage_root() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"mammoai_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:8]}.sqlite"
    with sqlite3.connect(engine.url.database) as source, sqlite3.connect(target) as dest:
        source.backup(dest)
    return target


def ensure_schema() -> None:
    engine = get_engine()
    inspector = inspect(engine)
    missing = []
    for table in ("users", "analysis_records", "audit_logs"):
        if inspector.has_table(table):
            existing = {c["name"] for c in inspector.get_columns(table)}
            missing.extend((table, c) for c in Base.metadata.tables[table].columns if c.name not in existing)
    if missing:
        if engine.dialect.name != "sqlite":
            raise RuntimeError("Se requiere aplicar la migración de esquema antes de abrir la aplicación.")
        backup_database()
        with engine.begin() as conn:
            for table, column in missing:
                conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN "{column.name}" {column.type.compile(dialect=engine.dialect)}'))
    Base.metadata.create_all(engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_request ON analysis_records(request_key)"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_repo ON analysis_records(repo_analysis_id)"))
            for operation in ("UPDATE", "DELETE"):
                conn.execute(text(f"CREATE TRIGGER IF NOT EXISTS audit_no_{operation.lower()} BEFORE {operation} ON audit_logs BEGIN SELECT RAISE(ABORT, 'Audit log is append-only'); END"))
    elif engine.dialect.name == "postgresql":
        # Mismas garantías que en SQLite: auditoría solo de inserción e idempotencia de solicitudes.
        with engine.begin() as conn:
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_request ON analysis_records(request_key)"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_repo ON analysis_records(repo_analysis_id)"))
            conn.execute(text(
                "CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS "
                "$$ BEGIN RAISE EXCEPTION 'Audit log is append-only'; END $$"))
            conn.execute(text(
                "CREATE OR REPLACE TRIGGER audit_logs_no_change BEFORE UPDATE OR DELETE ON audit_logs "
                "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"))
    from src.repository import init_repo_schema, ensure_modelo_registrado
    init_repo_schema()
    if engine.dialect.name != "postgresql":
        ensure_modelo_registrado()
    # En PostgreSQL el rol de la app no puede escribir el catálogo de modelos (diseño oficial,
    # mínimo privilegio): lo registra el dueño con `scripts/pg_portable.py setup` o `... catalogo`.


def require_user(db: Session, identity: dict[str, Any], roles: tuple[str, ...] | None = None) -> User:
    try:
        user = db.get(User, uuid.UUID(str(identity["id"])), populate_existing=True)
    except (KeyError, ValueError, TypeError) as exc:
        raise PermissionError("Inicia sesión para continuar.") from exc
    if user is None or not user.is_active or not role_allowed(user.role, roles):
        raise PermissionError("Tu cuenta no tiene permiso para esta acción.")
    return user


def visible_records(db: Session, user: User):
    query = db.query(AnalysisRecord)
    if user.role in ("superadmin", "admin", "auditor"):
        return query
    if user.role == "paciente":
        return query.filter(AnalysisRecord.owner_id == user.id)
    return query.filter(or_(AnalysisRecord.created_by == user.id, AnalysisRecord.assigned_to == user.id))


def authorized_record(db: Session, identity: dict[str, Any], record_id: int, professional: bool = False) -> AnalysisRecord:
    user = require_user(db, identity, STAFF if professional else None)
    record = visible_records(db, user).filter(AnalysisRecord.id == record_id).first()
    if record is None:
        raise PermissionError("El estudio no está disponible para esta cuenta.")
    return record


def submit_study(content: bytes, filename: str, identity: dict[str, Any], request_key: str,
                 doctor_id: str | None = None, owner_id: str | None = None) -> int:
    decode_upload(content, filename)
    with SessionLocal() as db:
        user = require_user(db, identity, STAFF + ("paciente",))
        existing = db.query(AnalysisRecord).filter_by(request_key=request_key).first()
        if existing:
            authorized_record(db, identity, existing.id)
            return existing.id
        doctor = db.get(User, uuid.UUID(doctor_id)) if doctor_id else None
        if doctor and (not doctor.is_active or doctor.role != "medico"):
            raise ValueError("Selecciona un profesional activo.")
        if user.role == "paciente" and doctor is None:
            raise ValueError("Selecciona el profesional que revisará tu estudio.")
        owner = user if user.role == "paciente" else (db.get(User, uuid.UUID(owner_id)) if owner_id else None)
        if owner and (not owner.is_active or owner.role != "paciente"):
            raise ValueError("La cuenta de paciente no está activa.")
        folder = storage_root() / str(user.id) / uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=False)
        path = folder / ("original" + Path(filename).suffix.lower())
        path.write_bytes(content)
        record = AnalysisRecord(owner_id=owner.id if owner else None,
                                assigned_to=doctor.id if doctor else (user.id if user.role == "medico" else None),
                                created_by=user.id, request_key=request_key, image_path=storage_relative(path),
                                file_hash=hashlib.sha256(content).hexdigest(), status="pending", is_demo=False)
        db.add(record)
        try:
            db.flush()
            log_audit(db, user.id, "streamlit", "study_received", f"analysis:{record.id}",
                      {"consent_upload": True}, commit=False)
            db.commit()
        except Exception:
            db.rollback()
            path.unlink(missing_ok=True)
            raise
        return record.id


def storage_relative(path: str | Path | None) -> str | None:
    """Ruta relativa a ``storage_root`` para guardar en BD (portable entre equipos)."""
    if not path:
        return None
    p = Path(path)
    try:
        return p.resolve().relative_to(storage_root().resolve()).as_posix()
    except ValueError:
        return str(p)


def clinical_path(value: str) -> Path:
    path = storage_path(value)
    if not path.is_file():
        raise PermissionError("El artefacto no está disponible en el almacenamiento protegido.")
    return path


def storage_path(value: str) -> Path:
    """Resuelve una ruta guardada dentro del almacenamiento protegido (exista o no el archivo)."""
    from pathlib import PureWindowsPath
    root = storage_root().resolve()
    raw = str(value)
    windows = PureWindowsPath(raw)
    # Una ruta de Windows ("D:\...\clinical\...") vista desde Linux (Docker) no es absoluta ni se separa
    # por "\": se normaliza para poder reubicarla igual que en Windows.
    candidate = Path(*windows.parts) if (windows.drive or "\\" in raw) and Path(raw).parts == (raw,) else Path(raw)
    foreign = bool(windows.drive) and not Path(raw).is_absolute()
    if not candidate.is_absolute() and not foreign:
        candidate = root / candidate
    elif (foreign or not candidate.resolve().is_relative_to(root)) and "clinical" in candidate.parts:
        # Ruta absoluta de otro equipo o de otra carpeta del proyecto: se reubica bajo el almacenamiento actual.
        parts = candidate.parts
        idx = len(parts) - 1 - parts[::-1].index("clinical")
        candidate = root.joinpath(*parts[idx + 1:])
    path = candidate.resolve()
    if not path.is_relative_to(root):
        raise PermissionError("El artefacto no está disponible en el almacenamiento protegido.")
    return path


def study_bytes(identity: dict[str, Any], record_id: int) -> tuple[bytes, str]:
    with SessionLocal() as db:
        record = authorized_record(db, identity, record_id, professional=True)
        path = clinical_path(record.image_path)
        return path.read_bytes(), path.name


def link_repository(db: Session, record: AnalysisRecord, user: User, result: dict[str, Any]) -> int:
    from src.repository import Analisis, Mamografia, MapaCalor, Modelo, Rol, Usuario, MODELO_VERSION_512, formato_de_archivo
    email = f"{user.id.hex}@account.mammoai.local"
    account = db.query(Usuario).filter_by(correo=email).first()
    if account is None:
        role = db.query(Rol).filter_by(nombre="profesional_salud").one()
        account = Usuario(id_rol=role.id_rol, nombres="Cuenta", apellidos="Profesional", correo=email,
                          hash_contrasena="!disabled", acepta_terminos=False, activo=True)
        db.add(account)
        db.flush()
    model = db.query(Modelo).filter_by(version=MODELO_VERSION_512).first()
    if result["model_version"] not in ("best_model.pth", "best_model_512.pth"):
        model = db.query(Modelo).filter_by(ruta_pesos=f"models/{result['model_version']}").first()
    if model is None:
        raise ValueError("Registra el modelo y sus métricas en el catálogo antes de procesar estudios.")
    mammogram = db.query(Mamografia).filter_by(id_usuario=account.id_usuario, hash_sha256=record.file_hash).first()
    if mammogram is None:
        mammogram = Mamografia(id_usuario=account.id_usuario, ruta_archivo=storage_relative(record.image_path),
                              hash_sha256=record.file_hash, formato=formato_de_archivo(record.image_path))
        db.add(mammogram)
        db.flush()
    probabilities = result["result"]["class_probabilities"]
    suspicious = result["result"]["prediction_label"] != "Normal"
    binary_confidence = 1 - probabilities["Normal"] if suspicious else probabilities["Normal"]
    analysis = Analisis(id_mamografia=mammogram.id_mamografia, id_modelo=model.id_modelo,
                       clasificacion="sospechosa" if suspicious else "normal", confianza=binary_confidence,
                       tiempo_respuesta_ms=max(1, round(result.get("total_ms") or result["inference_ms"])),
                       aviso_mostrado=True)
    db.add(analysis)
    db.flush()
    if result.get("overlay_path"):
        db.add(MapaCalor(id_analisis=analysis.id_analisis, ruta_imagen=storage_relative(result["overlay_path"]),
                        metodo="Grad-CAM", capa_objetivo="conv_head"))
    return analysis.id_analisis


@contextmanager
def analysis_job(identity: dict[str, Any], record_id: int, file_hash: str) -> Iterator[Path]:
    with SessionLocal() as db:
        record = authorized_record(db, identity, record_id, professional=True)
        path = clinical_path(record.image_path)
        if record.file_hash != file_hash:
            raise ValueError("La imagen no corresponde al estudio seleccionado.")
        changed = db.query(AnalysisRecord).filter(AnalysisRecord.id == record_id,
            AnalysisRecord.status.in_(("pending", "error"))).update({"status": "processing"}, synchronize_session=False)
        if changed != 1:
            raise ValueError("El estudio ya está en procesamiento o tiene un resultado guardado.")
        db.commit()
    try:
        yield path
    except BaseException:
        with SessionLocal() as db:
            changed = db.query(AnalysisRecord).filter_by(id=record_id, status="processing").update({"status": "error"})
            if changed:
                log_audit(db, uuid.UUID(identity["id"]), "clinical", "analysis_failed", f"analysis:{record_id}", commit=False)
            db.commit()
        raise


def persist_analysis(identity: dict[str, Any], record_id: int, result: dict[str, Any]) -> None:
    with SessionLocal() as db:
        record = authorized_record(db, identity, record_id, professional=True)
        user = require_user(db, identity, STAFF)
        if record.status != "processing":
            raise ValueError("El estudio no tiene una reserva de procesamiento activa.")
        record.prediction_label = result["result"]["prediction_label"]
        record.density_label = result["result"]["density_label"]
        record.probabilities = result["result"]["class_probabilities"]
        record.birads_category = result["birads"]
        record.risk_level = result["report"].risk_level
        record.report_id = result["report_id"]
        record.model_version = result["model_version"]
        record.model_hash = result["model_hash"]
        record.inference_ms = result["inference_ms"]
        record.total_ms = result["total_ms"]
        record.alert_threshold = result["threshold"]
        alert = result["result"].get("alert")
        record.alert_flag = bool(alert) if alert is not None else record.probabilities["Maligno"] >= result["threshold"]
        record.artifacts = {k: result.get(k) for k in ("overlay_path", "cam_path", "pdf_saved_path", "risk",
                           "laterality", "laterality_detected", "laterality_source", "laterality_issue")}
        for key in ("overlay_path", "cam_path", "pdf_saved_path"):
            record.artifacts[key] = storage_relative(record.artifacts.get(key))
        record.status = "processed"
        record.repo_analysis_id = link_repository(db, record, user, result)
        log_audit(db, user.id, "streamlit", "analysis_completed", f"analysis:{record.id}",
                  {"model_hash": record.model_hash, "laterality": result.get("laterality"),
                   "laterality_detected": result.get("laterality_detected"),
                   "laterality_source": result.get("laterality_source"),
                   "laterality_issue": result.get("laterality_issue")}, commit=False)
        db.commit()


def publish_summary(identity: dict[str, Any], record_id: int, summary: str, follow_up: str) -> None:
    if not summary.strip() or not follow_up.strip() or len(summary) > 1200 or len(follow_up) > 600:
        raise ValueError("Completa resumen (hasta 1200 caracteres) y próximos pasos (hasta 600).")
    with SessionLocal() as db:
        user = require_user(db, identity, ("medico",))
        record = authorized_record(db, identity, record_id, professional=True)
        if not record.reviewed or record.reviewed_by != user.id or not record.owner_id or record.is_demo:
            raise ValueError("Solo quien revisó el estudio real puede publicarlo para su paciente asignada.")
        if record.published_at:
            raise ValueError("El resumen ya está publicado; no se sobrescriben informes publicados.")
        changed = db.query(AnalysisRecord).filter(AnalysisRecord.id == record_id,
            AnalysisRecord.published_at.is_(None), AnalysisRecord.reviewed_by == user.id,
            AnalysisRecord.owner_id == record.owner_id).update({"patient_summary": summary.strip(),
                "follow_up": follow_up.strip(), "published_at": datetime.now(timezone.utc),
                "published_by": user.id, "status": "published"}, synchronize_session=False)
        if changed != 1:
            raise ValueError("El estudio cambió; vuelve a cargar antes de publicar.")
        log_audit(db, user.id, "streamlit", "patient_summary_published", f"analysis:{record.id}", commit=False)
        db.commit()


def patient_result(identity: dict[str, Any], record_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        require_user(db, identity, ("paciente",))
        record = authorized_record(db, identity, record_id)
        data = {"id": record.id, "created_at": str(record.created_at), "status": record.status or "pending"}
        if record.status == "published" and record.reviewed and record.published_at and not record.is_demo:
            author = db.get(User, record.published_by)
            data.update(label=record.feedback_label or record.prediction_label,
                        summary=record.patient_summary, follow_up=record.follow_up,
                        density=record.feedback_density, published_at=str(record.published_at),
                        author=author.full_name or author.username if author else "Profesional responsable")
        return data


def patient_pdf(data: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepInFrame
    buffer = io.BytesIO()
    style = ParagraphStyle("body", fontName="Helvetica", fontSize=11, leading=16, textColor=colors.HexColor("#263B40"), alignment=TA_LEFT)
    title = ParagraphStyle("title", parent=style, fontSize=23, leading=29, textColor=colors.HexColor("#0B6B73"))
    published = data.get("status") == "published" and data.get("summary")
    parts = [Paragraph("MammoAI · Tu estudio", title), Spacer(1, 18),
             Paragraph("Resumen revisado para la consulta" if published else "Comprobante de recepción · NO es un resultado", style),
             Paragraph(escape(f"Estudio #{data['id']} · Recibido: {data['created_at'][:16]} UTC"), style), Spacer(1, 20)]
    if published:
        for heading, value in (("Tu resumen", data["summary"]), ("Próximos pasos", data["follow_up"]),
                               ("Revisado y publicado por", f"{data['author']} · {data['published_at'][:16]} UTC")):
            parts += [Paragraph(f"<b>{heading}</b>", style), Paragraph(escape(value).replace("\n", "<br/>"), style), Spacer(1, 15)]
    else:
        parts.append(Paragraph("Tu estudio está pendiente de revisión. Este comprobante no contiene una interpretación médica.", style))
    parts += [Spacer(1, 20), Paragraph("Conserva tu informe médico original. Este resumen facilita la conversación con tu equipo de salud y no sustituye una consulta. Si tienes cambios o síntomas nuevos, consulta sin esperar al próximo control.", style)]
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=48, leftMargin=48, topMargin=48, bottomMargin=48,
                            title="MammoAI · Resumen para la consulta", author="MammoAI")
    doc.build([KeepInFrame(A4[0] - 96, A4[1] - 96, parts, mode="shrink")])
    return buffer.getvalue()


def ensure_report_pdf(artifacts: dict[str, Any]) -> Path:
    """Devuelve la ruta del pre-reporte PDF y lo genera la primera vez que se pide (requisito 4.1)."""
    from src.report_generator import ReportData, ReportGenerator
    value = (artifacts or {}).get("pdf_saved_path")
    if not value:
        raise FileNotFoundError("El estudio no tiene pre-reporte.")
    pdf = storage_path(value)
    if not pdf.exists():
        source = pdf.with_name("report.json")
        if not source.exists():
            raise FileNotFoundError("Faltan los datos del pre-reporte.")
        fields = {f for f in ReportData.__dataclass_fields__}
        data = {k: v for k, v in json.loads(source.read_text(encoding="utf-8")).items() if k in fields}
        for key in ("original_image_path", "heatmap_path", "overlay_path"):
            try:
                data[key] = str(clinical_path(data[key])) if data.get(key) else None
            except PermissionError:
                data[key] = None
        pdf.write_bytes(ReportGenerator().generate_pdf_bytes(ReportData(**data)))
    return pdf


def record_download(identity: dict[str, Any], record_id: int, artifact: str) -> None:
    with SessionLocal() as db:
        user = require_user(db, identity)
        authorized_record(db, identity, record_id)
        log_audit(db, user.id, "streamlit", "download_prepared", f"analysis:{record_id}", {"artifact": artifact})
