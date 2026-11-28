"""
Capa de persistencia de MammoAI (SQLAlchemy 2.0).

Soporta SQLite (desarrollo) y PostgreSQL (producción) mediante la URL
configurada en ``database.url``:

  * SQLite     : ``sqlite:///data/mammoai.db``
  * PostgreSQL : ``postgresql+psycopg2://usuario:clave@host:5432/mammoai``

Modelos:

  * ``User``           : usuarios con rol RBAC y estado MFA.
  * ``AnalysisRecord`` : registro de análisis clínicos, con campos de
                         revisión radiológica (``reviewed_by``/``reviewed_at``).
  * ``AuditLog``       : bitácora inmutable de auditoría.

El esquema DDL equivalente para PostgreSQL está en
``database/schema.sql``; ``init_db()`` crea las tablas automáticamente
con el ORM y siembra el usuario administrador.
"""

from __future__ import annotations

import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Generator, Optional

from loguru import logger
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Float,
    event,
    Integer,
    String,
    Uuid,
    create_engine,
    func,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.orm import Session

from src.config import Config
from src.utils import ensure_dir

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ROLES = ("superadmin", "admin", "medico", "operador", "auditor", "paciente")

# superadmin: todo lo de admin + gestionar cuentas administradoras.
# admin: gestiona cuentas no administradoras, estudios, modelo y auditoría.
PRIVILEGED_ROLES = ("superadmin", "admin")


def role_allowed(role: str | None, roles) -> bool:
    """``True`` si ``role`` está en ``roles``; superadmin hereda los permisos de admin."""
    if roles is None:
        return True
    return role in roles or (role == "superadmin" and "admin" in roles)


def assignable_roles(actor_role: str | None) -> tuple[str, ...]:
    """Roles que puede asignar quien administra: solo superadmin crea o asigna administradores."""
    if actor_role == "superadmin":
        return ROLES
    if actor_role == "admin":
        return tuple(r for r in ROLES if r not in PRIVILEGED_ROLES)
    return ()


def can_manage_account(actor_role: str | None, target_role: str | None) -> bool:
    """Un admin no puede modificar cuentas administradoras; superadmin puede modificarlas todas."""
    if actor_role == "superadmin":
        return True
    return actor_role == "admin" and target_role not in PRIVILEGED_ROLES

Base = declarative_base()


# ====================================================================== #
#  Modelos ORM
# ====================================================================== #

class User(Base):
    """Usuario del sistema con rol RBAC y configuración MFA."""

    __tablename__ = "users"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(255), unique=True, nullable=True)
    full_name = Column(String(120), nullable=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default="medico")
    mfa_secret = Column(String(64), nullable=True)
    mfa_enabled = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    # Bloqueo por intentos fallidos (persistente: no depende de la sesión
    # del navegador). Nullable para que la migración ligera de SQLite
    # pueda añadir las columnas a tablas existentes.
    failed_login_count = Column(Integer, nullable=True, default=0)
    locked_until = Column(DateTime, nullable=True)

    def to_dict(self) -> Dict[str, Any]:
        """Serializa el usuario sin exponer el hash de contraseña."""
        return {
            "id": str(self.id),
            "username": self.username,
            "email": self.email,
            "full_name": self.full_name,
            "role": self.role,
            "mfa_enabled": bool(self.mfa_enabled),
            "is_active": bool(self.is_active),
            "created_at": str(self.created_at) if self.created_at else None,
            "last_login_at": str(self.last_login_at) if self.last_login_at else None,
        }


class AnalysisRecord(Base):
    """Registro de un análisis clínico, con revisión radiológica opcional."""

    __tablename__ = "analysis_records"

    # BigInteger no autoincrementa en SQLite: variante Integer para desarrollo local.
    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    report_id = Column(String(24), nullable=True, index=True)
    patient_id_anon = Column(String(64), nullable=True)
    image_path = Column(String(500), nullable=True)
    prediction_label = Column(String(20), nullable=True)
    birads_category = Column(String(16), nullable=True)
    risk_level = Column(String(16), nullable=True)
    density_label = Column(String(48), nullable=True)
    is_demo = Column(Boolean, nullable=False, default=False)
    owner_id = Column(Uuid, ForeignKey("users.id"), nullable=True, index=True)
    assigned_to = Column(Uuid, ForeignKey("users.id"), nullable=True, index=True)
    status = Column(String(20), nullable=True, default="pending")
    request_key = Column(String(64), nullable=True, unique=True)
    file_hash = Column(String(64), nullable=True)
    model_version = Column(String(128), nullable=True)
    model_hash = Column(String(64), nullable=True)
    probabilities = Column(JSON, nullable=True)
    inference_ms = Column(Float, nullable=True)
    total_ms = Column(Float, nullable=True)
    alert_threshold = Column(Float, nullable=True)
    alert_flag = Column(Boolean, nullable=True)
    artifacts = Column(JSON, nullable=True)
    repo_analysis_id = Column(Integer, nullable=True, unique=True)
    patient_summary = Column(String(1200), nullable=True)
    follow_up = Column(String(600), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(Uuid, ForeignKey("users.id"), nullable=True)
    # Revisión y corrección radiológica (feedback)
    reviewed = Column(Boolean, nullable=False, default=False)
    reviewed_by = Column(Uuid, ForeignKey("users.id"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    feedback_label = Column(String(20), nullable=True)
    feedback_density = Column(String(48), nullable=True)
    feedback_birads = Column(String(16), nullable=True)
    feedback_comment = Column(String(500), nullable=True)
    agreement = Column(Boolean, nullable=True)
    created_by = Column(Uuid, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def to_dict(self) -> Dict[str, Any]:
        """Serializa el registro para la UI/API."""
        return {
            "id": self.id,
            "report_id": self.report_id,
            "patient_id_anon": self.patient_id_anon,
            "image_path": self.image_path,
            "prediction_label": self.prediction_label,
            "birads_category": self.birads_category,
            "risk_level": self.risk_level,
            "density_label": self.density_label,
            "is_demo": bool(self.is_demo),
            "status": self.status,
            "model_version": self.model_version,
            "model_hash": self.model_hash,
            "inference_ms": self.inference_ms,
            "alert_threshold": self.alert_threshold,
            "alert_flag": self.alert_flag,
            "reviewed": bool(self.reviewed),
            "reviewed_by": str(self.reviewed_by) if self.reviewed_by else None,
            "reviewed_at": str(self.reviewed_at) if self.reviewed_at else None,
            "feedback_label": self.feedback_label,
            "feedback_density": self.feedback_density,
            "feedback_birads": self.feedback_birads,
            "feedback_comment": self.feedback_comment,
            "agreement": bool(self.agreement) if self.agreement is not None else None,
            "created_at": str(self.created_at) if self.created_at else None,
        }


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key = Column(String(80), primary_key=True)
    value = Column(JSON, nullable=False)
    updated_by = Column(Uuid, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AuditLog(Base):
    """Eventos de auditoría protegidos contra modificaciones desde el ORM."""

    __tablename__ = "audit_logs"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    user_id = Column(Uuid, ForeignKey("users.id"), nullable=True)
    ip_address = Column(String(45), nullable=False, default="unknown")
    action_type = Column(String(50), nullable=False)
    resource_affected = Column(String(100), nullable=True)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


# ====================================================================== #
#  Motor y sesión
# ====================================================================== #

_ENGINE: Optional[Engine] = None
_ENGINE_LOCK = threading.Lock()


def _resolve_url(url: str) -> str:
    """Resuelve rutas SQLite relativas contra la raíz del proyecto."""
    if not url.startswith("sqlite"):
        return url
    db_path = url[len("sqlite:///"):]
    if db_path.startswith(":memory:"):
        return url
    p = Path(db_path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    ensure_dir(p.parent)
    return f"sqlite:///{p.as_posix()}"


def get_engine() -> Engine:
    """Devuelve el motor de base de datos (singleton thread-safe)."""
    global _ENGINE
    if _ENGINE is None:
        with _ENGINE_LOCK:
            if _ENGINE is None:
                cfg = Config()
                url = _resolve_url(
                    os.environ.get("MAMMOAI_DATABASE_URL")
                    or str(cfg.get("database", "url", default="sqlite:///data/mammoai.db"))
                )
                echo = bool(cfg.get("database", "echo", default=False))
                kwargs: Dict[str, Any] = {"pool_pre_ping": True}
                if url.startswith("sqlite"):
                    kwargs["connect_args"] = {"check_same_thread": False}
                _ENGINE = create_engine(url, echo=echo, **kwargs)
                logger.info("Motor de BD creado: {u}", u=url.split("@")[-1])
    return _ENGINE


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
    bind=get_engine(),
)


def get_db() -> Generator[Session, None, None]:
    """Dependencia FastAPI: entrega una sesión y la cierra al terminar."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ====================================================================== #
#  Inicialización y auditoría
# ====================================================================== #

def _migrate_sqlite() -> None:
    """
    Agrega columnas nuevas a tablas existentes en SQLite (ADD COLUMN).

    ``create_all`` no altera tablas ya creadas; esta migración ligera
    evita errores de esquema al actualizar la aplicación en desarrollo.
    Solo aplica a SQLite (no destructiva).
    """
    from sqlalchemy import inspect, text

    engine = get_engine()
    if engine.url.get_backend_name() != "sqlite":
        return

    inspector = inspect(engine)
    for table_name in ("users", "analysis_records", "audit_logs"):
        if table_name not in Base.metadata.tables or not inspector.has_table(table_name):
            continue
        existing = {col["name"] for col in inspector.get_columns(table_name)}
        with engine.begin() as conn:
            for column in Base.metadata.tables[table_name].columns:
                if column.name in existing:
                    continue
                col_type = column.type.compile(dialect=engine.dialect)
                conn.execute(
                    text(
                        f"ALTER TABLE {table_name} "
                        f"ADD COLUMN {column.name} {col_type}"
                    )
                )
                logger.info(
                    "Migración SQLite: columna {t}.{c} agregada",
                    t=table_name,
                    c=column.name,
                )


def init_db(
    admin_username: Optional[str] = None,
    admin_password: Optional[str] = None,
    admin_email: Optional[str] = None,
) -> None:
    """
    Crea las tablas y siembra el usuario administrador si no existe.

    La contraseña del admin se toma de la variable de entorno
    ``MAMMOAI_ADMIN_PASSWORD``, del parámetro ``admin_password`` o, en
    último caso, de un valor por defecto de desarrollo (con advertencia).
    """
    from src.auth import hash_password  # import local: evita ciclo con src.auth

    cfg = Config()
    Base.metadata.create_all(bind=get_engine())
    _migrate_sqlite()

    # Esquema del repositorio MAMMO-AI (mamografia, analisis, mapa_calor,
    # escenario, sesion_simulacion, ...): idempotente, se crea en SQLite
    # o se asocia al esquema `mammo_ai` en PostgreSQL.
    from src.repository import init_repo_schema  # import local: evita ciclo

    init_repo_schema()

    username = admin_username or str(
        cfg.get("auth", "admin_username", default="admin")
    )
    password = (
        admin_password
        or os.environ.get("MAMMOAI_ADMIN_PASSWORD")
        or cfg.get("auth", "admin_default_password", default=None)
    )

    with SessionLocal() as db:
        admin = db.query(User).filter(User.username == username).first()
        if admin is not None:
            return

        if db.query(User).filter(User.role == "superadmin").first() is not None:
            return  # ya hay una cuenta superadministradora: no se crea otra por defecto

        if not password:
            # Sin contraseña explícita no se crea ninguna cuenta: la primera cuenta
            # superadministradora se crea con el asistente de configuración inicial
            # (código de instalación de un solo uso, ver src/setup_inicial.py).
            from src.setup_inicial import ensure_setup_code
            ensure_setup_code()
            return

        db.add(
            User(
                username=username,
                email=admin_email,
                full_name="Superadministrador del sistema",
                password_hash=hash_password(password),
                role="superadmin",
                is_active=True,
            )
        )
        db.commit()
        logger.info("Usuario superadministrador '{u}' creado", u=username)


def _safe_audit_text(value: Optional[str]) -> Optional[str]:
    """PARCHE-13 · Datos no confiables en la auditoría: solo caracteres seguros y 100 como máximo.

    Evita guardar (y luego devolver en /admin/audit) HTML o scripts tecleados en el login.
    """
    if value is None:
        return None
    return re.sub(r"[^\w.@:/\-]", "_", str(value))[:100]


def log_audit(
    db: Session,
    user_id: Optional[uuid.UUID],
    ip_address: Optional[str],
    action_type: str,
    resource_affected: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    commit: bool = True,
) -> AuditLog:
    """
    Registra una entrada en la bitácora de auditoría.

    Args:
        db: Sesión activa de base de datos.
        user_id: UUID del usuario que ejecuta la acción (``None`` si es anónima).
        ip_address: Dirección IP de origen.
        action_type: Tipo de acción (e.g. ``"login"``, ``"analyze"``).
        resource_affected: Recurso afectado (opcional).
        details: Diccionario JSON con detalles adicionales.

    Returns:
        La entrada ``AuditLog`` creada.
    """
    entry = AuditLog(
        user_id=user_id,
        ip_address=ip_address or "unknown",
        action_type=action_type,
        resource_affected=_safe_audit_text(resource_affected),
        details=details or {},
    )
    db.add(entry)
    if commit:
        db.commit()
    return entry


@event.listens_for(AuditLog, "before_update")
@event.listens_for(AuditLog, "before_delete")
def _protect_audit(mapper: Any, connection: Any, target: AuditLog) -> None:
    raise ValueError("Los eventos de auditoría no se pueden modificar ni borrar.")
