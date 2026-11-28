"""Configuración inicial de MammoAI (primer arranque con la base vacía).

Paso 1: crear la cuenta **superadministradora**. Para que nadie más pueda adueñarse de una
instalación nueva (PARCHE-14 · Toma de control en la instalación inicial), el paso exige un
**código de instalación de un solo uso** que se genera en el equipo donde corre la app:

    config/codigo_instalacion.local.txt   (no se sube a git; se borra al usarse)

Paso 2: el superadministrador crea la primera cuenta **administradora**.

Después de eso la aplicación funciona normalmente; las demás cuentas (médicos, operadores,
auditores, pacientes) se crean desde Administración.
"""

from __future__ import annotations

import hmac
import re
import secrets
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy.exc import IntegrityError

from src.auth import hash_password, password_problems
from src.database import PROJECT_ROOT, SessionLocal, User, log_audit

CODE_FILE = PROJECT_ROOT / "config" / "codigo_instalacion.local.txt"
USERNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,49}")


def needs_superadmin() -> bool:
    """``True`` mientras no exista una cuenta superadministradora activa."""
    with SessionLocal() as db:
        return db.query(User).filter(User.role == "superadmin", User.is_active.is_(True)).first() is None


def needs_first_admin() -> bool:
    """``True`` mientras no exista ninguna cuenta administradora activa."""
    with SessionLocal() as db:
        return db.query(User).filter(User.role == "admin", User.is_active.is_(True)).first() is None


def _env_code() -> str:
    """Código fijado por el entorno (en la nube no hay consola para leer archivos: va como secreto)."""
    import os
    return os.environ.get("MAMMOAI_SETUP_CODE", "").strip().upper()


def setup_code_hint() -> str:
    """Dónde encontrar el código de instalación, para mostrarlo en el asistente."""
    if _env_code():
        return "Usa el código de instalación definido en los secretos del servidor (MAMMOAI_SETUP_CODE)."
    return (f"Para confirmar que tienes acceso a este equipo, copia el código de instalación del archivo "
            f"`config/{CODE_FILE.name}` (se borra al terminar este paso).")


def ensure_setup_code() -> Path:
    """Genera (una sola vez) el código de instalación y devuelve la ruta del archivo."""
    if _env_code():
        return CODE_FILE
    if not CODE_FILE.exists():
        code = "-".join(secrets.token_hex(3).upper() for _ in range(3))
        CODE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CODE_FILE.write_text(
            "Código de instalación de MammoAI (un solo uso; se borra al crear el superadministrador)\n"
            f"{code}\n", encoding="utf-8")
        logger.warning("Configuración inicial pendiente. Código de instalación en {}", CODE_FILE)
    return CODE_FILE


def _read_code() -> str:
    lines = [l.strip() for l in CODE_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    return lines[-1] if lines else ""


def _validate_account(username: str, password: str) -> None:
    if not USERNAME_RE.fullmatch(username or ""):
        raise ValueError("El usuario debe tener de 3 a 50 caracteres: letras, números, punto, guion o guion bajo.")
    problems = password_problems(password, username)
    if problems:
        raise ValueError("La contraseña debe tener: " + ", ".join(problems) + ".")


def create_superadmin(code: str, username: str, full_name: str, password: str) -> dict[str, Any]:
    """Paso 1. Crea el superadministrador si el código es correcto y aún no existe ninguno."""
    if not needs_superadmin():
        raise PermissionError("La configuración inicial ya se completó.")
    expected = _env_code() or (_read_code() if CODE_FILE.exists() else "")
    if len(expected) < 12 or not hmac.compare_digest((code or "").strip().upper(), expected):
        raise PermissionError("El código de instalación no es correcto.")
    username = (username or "").strip()
    _validate_account(username, password)
    with SessionLocal() as db:
        if db.query(User).filter(User.role == "superadmin").first() is not None:
            raise PermissionError("La configuración inicial ya se completó.")
        user = User(username=username, full_name=(full_name or "").strip() or None,
                    password_hash=hash_password(password), role="superadmin", is_active=True)
        db.add(user)
        try:
            db.flush()
        except IntegrityError as exc:
            raise ValueError("Ese nombre de usuario ya existe.") from exc
        log_audit(db, user.id, "setup", "setup_superadmin", username, commit=False)
        db.commit()
        data = user.to_dict()
    CODE_FILE.unlink(missing_ok=True)
    logger.info("Superadministrador inicial creado: {}", username)
    return data


def create_first_admin(identity: dict[str, Any], username: str, full_name: str, password: str) -> dict[str, Any]:
    """Paso 2. El superadministrador crea la primera cuenta administradora."""
    from src.clinical_workflow import require_user
    username = (username or "").strip()
    _validate_account(username, password)
    with SessionLocal() as db:
        actor = require_user(db, identity, ("superadmin",))
        user = User(username=username, full_name=(full_name or "").strip() or None,
                    password_hash=hash_password(password), role="admin", is_active=True)
        db.add(user)
        try:
            db.flush()
        except IntegrityError as exc:
            raise ValueError("Ese nombre de usuario ya existe.") from exc
        log_audit(db, actor.id, "setup", "user_create", str(user.id), {"role": "admin", "origen": "configuracion_inicial"},
                  commit=False)
        db.commit()
        return user.to_dict()
