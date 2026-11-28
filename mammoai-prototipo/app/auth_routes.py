"""
Routers de autenticación, MFA y administración (RBAC) de MammoAI.

Endpoints:

    POST /api/v1/auth/register            → alta de usuario (medico/operador)
    POST /api/v1/auth/login               → acceso (o token temporal si MFA)
    POST /api/v1/auth/mfa/setup           → genera secreto TOTP + URI otpauth
    POST /api/v1/auth/mfa/confirm         → activa MFA tras verificar un código
    POST /api/v1/auth/mfa/verify          → canjea token temporal + TOTP por JWT
    GET  /api/v1/auth/me                  → perfil del usuario autenticado

    GET  /api/v1/admin/users              → listado de usuarios (solo admin)
    PATCH /api/v1/admin/users/{user_id}   → cambiar rol / estado (solo admin)
    GET  /api/v1/admin/audit              → bitácora de auditoría (solo admin)

Todas las acciones sensibles quedan registradas en ``audit_logs``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.auth import (
    create_access_token,
    decode_token,
    generate_totp_secret,
    get_current_user,
    hash_password,
    lockout_remaining_minutes,
    register_failed_login,
    require_roles,
    reset_failed_logins,
    totp_uri,
    verify_password,
    verify_totp,
)
from src.config import Config
from src.database import ROLES, AuditLog, User, assignable_roles, can_manage_account, get_db, log_audit

auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

MFA_PENDING_MINUTES = 5

# ====================================================================== #
#  Esquemas de petición
# ====================================================================== #

USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,49}$"   # PARCHE-11: sin HTML ni caracteres de control


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, pattern=USERNAME_PATTERN)
    password: str = Field(..., min_length=12, max_length=128)
    email: Optional[str] = Field(None, max_length=255)
    full_name: Optional[str] = Field(None, max_length=120)
    role: Optional[str] = None


class LoginRequest(BaseModel):
    username: str
    password: str


class MFACodeRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=8)


class MFAVerifyRequest(BaseModel):
    temp_token: str
    code: str = Field(..., min_length=6, max_length=8)


class UserUpdateRequest(BaseModel):
    role: Optional[str] = None
    is_active: Optional[bool] = None


# ====================================================================== #
#  Utilidades
# ====================================================================== #

def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _register_audit(
    db: Session,
    request: Request,
    user_id: Optional[uuid.UUID],
    action: str,
    resource: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    try:
        log_audit(db, user_id, _client_ip(request), action, resource, details)
    except Exception as exc:  # la auditoría nunca debe tumbar la petición
        db.rollback()
        logger.warning("Auditoría no registrada: {e}", e=exc)


# ====================================================================== #
#  Registro y login
# ====================================================================== #

@auth_router.post("/register", status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Da de alta un usuario con rol ``medico`` u ``operador`` (no admin)."""
    role = payload.role or "paciente"
    if role != "paciente":
        raise HTTPException(status_code=403, detail="Las cuentas profesionales requieren alta por administración.")
    from src.auth import password_problems
    problems = password_problems(payload.password, payload.username)
    if problems:
        raise HTTPException(status_code=422, detail="La contraseña debe tener: " + ", ".join(problems))
    # PARCHE-06 · Enumeración de cuentas: el mismo mensaje para usuario o correo
    # existentes, para no revelar qué personas tienen cuenta.
    if db.query(User).filter(User.username == payload.username).first() or (
            payload.email and db.query(User).filter(User.email == payload.email).first()):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No se pudo crear la cuenta con esos datos. Prueba otro usuario o inicia sesión.",
        )

    user = User(
        username=payload.username,
        email=payload.email,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
        role=role,
    )
    db.add(user)
    db.commit()
    _register_audit(
        db, request, user.id, "user_register",
        resource=user.username, details={"role": role},
    )
    return {"status": "success", "user": user.to_dict()}


@auth_router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Autentica a un usuario.

    Si el usuario tiene MFA activo devuelve ``mfa_required`` con un token
    temporal (scope ``mfa_pending``); en caso contrario devuelve el JWT.
    """
    user = db.query(User).filter(User.username == payload.username).first()
    if user is not None and lockout_remaining_minutes(user):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.",
        )
    if user is None or not verify_password(payload.password, user.password_hash):
        locked = register_failed_login(user) if user is not None else False
        _register_audit(
            db, request, user.id if user else None,
            "login_locked" if locked else "login_failed",
            resource=payload.username,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario o contraseña incorrectos",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cuenta desactivada; contacte al administrador",
        )

    reset_failed_logins(user)
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    if user.mfa_enabled:
        temp_token = create_access_token(
            subject=str(user.id),
            scope="mfa_pending",
            expires_minutes=MFA_PENDING_MINUTES,
            extra={"username": user.username},
        )
        _register_audit(
            db, request, user.id, "login_mfa_challenge", resource=user.username
        )
        return {
            "status": "success",
            "mfa_required": True,
            "temp_token": temp_token,
            "expires_in_minutes": MFA_PENDING_MINUTES,
        }

    token = create_access_token(subject=str(user.id))
    _register_audit(db, request, user.id, "login_success", resource=user.username)
    return {
        "status": "success",
        "mfa_required": False,
        "access_token": token,
        "token_type": "bearer",
        "user": user.to_dict(),
    }


# ====================================================================== #
#  MFA (TOTP)
# ====================================================================== #

@auth_router.post("/mfa/setup")
def mfa_setup(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Genera un secreto TOTP y la URI otpauth para el usuario actual."""
    if user.mfa_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MFA ya está activado en esta cuenta",
        )
    secret = generate_totp_secret()
    user.mfa_secret = secret
    db.commit()
    _register_audit(db, request, user.id, "mfa_setup", resource=user.username)
    return {
        "status": "success",
        "secret": secret,
        "otpauth_uri": totp_uri(secret, user.username),
        "message": "Escanee el código QR con su app autenticadora y confirme con /mfa/confirm",
    }


@auth_router.post("/mfa/confirm")
def mfa_confirm(
    payload: MFACodeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Activa MFA tras verificar un código TOTP válido."""
    if user.mfa_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="MFA ya está activado"
        )
    if not user.mfa_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Primero ejecute /mfa/setup",
        )
    if not verify_totp(user.mfa_secret, payload.code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Código TOTP inválido"
        )
    user.mfa_enabled = True
    db.commit()
    _register_audit(db, request, user.id, "mfa_enabled", resource=user.username)
    return {"status": "success", "message": "MFA activado correctamente"}


@auth_router.post("/mfa/verify")
def mfa_verify(
    payload: MFAVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Canjea el token temporal del login por un JWT usando el código TOTP."""
    try:
        pending = decode_token(payload.temp_token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token temporal inválido o expirado",
        )
    if pending.get("scope") != "mfa_pending":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Token no válido para MFA"
        )

    try:
        user = db.get(User, uuid.UUID(str(pending.get("sub"))))
    except (ValueError, TypeError):
        user = None
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Usuario no válido"
        )
    if lockout_remaining_minutes(user):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos. Espera unos minutos e inténtalo de nuevo.",
        )
    if not user.mfa_secret or not verify_totp(user.mfa_secret, payload.code):
        locked = register_failed_login(user)
        _register_audit(
            db, request, user.id, "login_locked" if locked else "mfa_failed",
            resource=user.username,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Código TOTP inválido"
        )

    token = create_access_token(subject=str(user.id))
    _register_audit(db, request, user.id, "login_success", resource=user.username)
    return {
        "status": "success",
        "access_token": token,
        "token_type": "bearer",
        "user": user.to_dict(),
    }


@auth_router.get("/me")
def me(user: User = Depends(get_current_user)) -> Dict[str, Any]:
    """Devuelve el perfil del usuario autenticado."""
    return {"status": "success", "user": user.to_dict()}


# ====================================================================== #
#  Administración (solo rol admin)
# ====================================================================== #

@admin_router.get("/users")
def admin_list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
) -> Dict[str, Any]:
    """Lista todos los usuarios del sistema."""
    users = db.query(User).order_by(User.created_at.desc()).all()
    return {"status": "success", "count": len(users), "users": [u.to_dict() for u in users]}


@admin_router.patch("/users/{user_id}")
def admin_update_user(
    user_id: str,
    payload: UserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
) -> Dict[str, Any]:
    """Actualiza el rol o el estado activo de un usuario."""
    try:
        target = db.get(User, uuid.UUID(user_id))
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="UUID inválido")
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado")
    if not can_manage_account(admin.role, target.role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Solo el superadministrador puede gestionar cuentas administradoras")
    if target.id == admin.id and payload.is_active is False:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No puede desactivarse a sí mismo",
        )

    if payload.role is not None:
        if payload.role not in ROLES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Rol inválido. Roles válidos: {', '.join(ROLES)}",
            )
        if payload.role not in assignable_roles(admin.role):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Solo el superadministrador puede asignar roles administradores")
        target.role = payload.role
    if payload.is_active is not None:
        target.is_active = payload.is_active

    db.commit()
    _register_audit(
        db, request, admin.id, "user_update",
        resource=target.username,
        details={"role": payload.role, "is_active": payload.is_active},
    )
    return {"status": "success", "user": target.to_dict()}


@admin_router.get("/audit")
def admin_list_audit(
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
) -> Dict[str, Any]:
    """Devuelve la bitácora de auditoría (más recientes primero)."""
    total = db.query(AuditLog).count()
    entries = (
        db.query(AuditLog)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "status": "success",
        "total": total,
        "limit": limit,
        "offset": offset,
        "entries": [
            {
                "id": e.id,
                "user_id": str(e.user_id) if e.user_id else None,
                "ip_address": e.ip_address,
                "action_type": e.action_type,
                "resource_affected": e.resource_affected,
                "details": e.details,
                "created_at": str(e.created_at) if e.created_at else None,
            }
            for e in entries
        ],
    }
