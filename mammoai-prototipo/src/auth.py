"""
Autenticación y control de acceso de MammoAI.

Proporciona:

  * Hashing de contraseñas con scrypt (stdlib, sin dependencias extra).
  * TOTP (RFC 6238) para MFA con secretos base32 y URI ``otpauth://``.
  * Tokens JWT firmados con HS256 (PyJWT) y expiración configurable.
  * Dependencias FastAPI: ``get_current_user`` y ``require_roles`` (RBAC).

La clave de firma se lee de ``auth.secret_key`` en el YAML o de la
variable de entorno ``MAMMOAI_SECRET_KEY`` (recomendado en producción).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from loguru import logger
from sqlalchemy.orm import Session

from src.config import Config
from src.database import User, get_db

# ====================================================================== #
#  Configuración de autenticación
# ====================================================================== #

_INSECURE_SECRETS = {"", "mammoai-dev-cambiar-en-produccion", "changeme", "secret", "cambiar_en_produccion"}
_RUNTIME_SECRET = secrets.token_urlsafe(48)


def _auth_config() -> tuple:
    """Devuelve ``(secret_key, algorithm)`` desde entorno + YAML.

    PARCHE-01 · Secreto JWT por defecto: nunca se firma con la clave de ejemplo
    del YAML. Sin ``MAMMOAI_SECRET_KEY`` (>= 32 caracteres) se usa una clave
    aleatoria de proceso en desarrollo, y en producción (``MAMMOAI_ENV=production``)
    la API se niega a emitir o validar tokens.
    """
    cfg = Config()
    secret = os.environ.get("MAMMOAI_SECRET_KEY") or str(cfg.get("auth", "secret_key", default=""))
    if secret in _INSECURE_SECRETS or len(secret) < 32:
        if os.environ.get("MAMMOAI_ENV", "").lower() == "production":
            raise RuntimeError("Define MAMMOAI_SECRET_KEY (>= 32 caracteres) antes de iniciar en producción.")
        secret = _RUNTIME_SECRET
    algorithm = str(cfg.get("auth", "algorithm", default="HS256"))
    if algorithm not in ("HS256", "HS384", "HS512"):
        raise RuntimeError("Algoritmo JWT no permitido.")
    return secret, algorithm


PASSWORD_MIN_LENGTH = 12


def password_problems(password: str, username: str | None = None) -> list[str]:
    """PARCHE-05 · Política única de contraseñas para registro, alta y cambio de clave."""
    problems = []
    if len(password or "") < PASSWORD_MIN_LENGTH:
        problems.append(f"al menos {PASSWORD_MIN_LENGTH} caracteres")
    if not any(c.islower() for c in password) or not any(c.isupper() for c in password):
        problems.append("mayúsculas y minúsculas")
    if not any(c.isdigit() for c in password):
        problems.append("al menos un número")
    if not any(not c.isalnum() for c in password):
        problems.append("al menos un símbolo")
    if username and len(username) >= 3 and username.lower() in password.lower():
        problems.append("no contener el nombre de usuario")
    return problems


# ====================================================================== #
#  Hashing de contraseñas (scrypt)
# ====================================================================== #

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    """
    Genera el hash scrypt de una contraseña.

    Returns:
        Cadena con formato ``scrypt$N$r$p$salt_hex$hash_hex``.
    """
    salt_bytes = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_bytes,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    return (
        f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}$"
        f"{salt_bytes.hex()}${digest.hex()}"
    )


def verify_password(password: str, encoded: str) -> bool:
    """Verifica una contraseña contra un hash scrypt almacenado."""
    try:
        scheme, n, r, p, salt_hex, hash_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=32,
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


# ====================================================================== #
#  Bloqueo por intentos fallidos
# ====================================================================== #

MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def lockout_remaining_minutes(user: User) -> int:
    """Minutos de bloqueo restantes (0 si la cuenta no está bloqueada)."""
    until = user.locked_until
    if until is None:
        return 0
    if until.tzinfo is not None:
        until = until.astimezone(timezone.utc).replace(tzinfo=None)
    remaining = (until - _utcnow_naive()).total_seconds()
    return -int(-remaining // 60) if remaining > 0 else 0


def register_failed_login(user: User) -> bool:
    """
    Suma un intento fallido y bloquea la cuenta al llegar al máximo.

    El llamador hace ``commit``. Devuelve ``True`` si la cuenta quedó
    bloqueada con este intento.
    """
    user.failed_login_count = int(user.failed_login_count or 0) + 1
    if user.failed_login_count >= MAX_FAILED_LOGINS:
        user.locked_until = _utcnow_naive() + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_login_count = 0
        logger.warning("Cuenta '{u}' bloqueada {m} min por intentos fallidos",
                       u=user.username, m=LOCKOUT_MINUTES)
        return True
    return False


def reset_failed_logins(user: User) -> None:
    """Limpia el contador tras un acceso correcto (el llamador hace ``commit``)."""
    user.failed_login_count = 0
    user.locked_until = None


# ====================================================================== #
#  TOTP (RFC 6238) — MFA
# ====================================================================== #

def generate_totp_secret() -> str:
    """Genera un secreto base32 (20 bytes) para TOTP."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _totp_code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def generate_totp_code(secret: str, for_time: Optional[float] = None) -> str:
    """Genera el código TOTP de 6 dígitos para el instante dado."""
    counter = int((for_time if for_time is not None else time.time()) // 30)
    return _totp_code(secret, counter)


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    """
    Verifica un código TOTP con una ventana de tolerancia.

    Args:
        secret: Secreto base32 compartido.
        code: Código de 6 dígitos introducido por el usuario.
        window: Número de intervalos de 30 s de tolerancia a cada lado.

    Returns:
        ``True`` si el código es válido.
    """
    if not secret or not code:
        return False
    try:
        code_int = int(code)
    except (TypeError, ValueError):
        return False
    counter = int(time.time() // 30)
    for offset in range(-window, window + 1):
        if _totp_code(secret, counter + offset) == f"{code_int:06d}":
            return True
    return False


def totp_uri(secret: str, username: str, issuer: Optional[str] = None) -> str:
    """Construye la URI ``otpauth://`` para apps autenticadoras."""
    cfg = Config()
    issuer_name = issuer or str(cfg.get("auth", "mfa_issuer", default="MammoAI"))
    return (
        f"otpauth://totp/{issuer_name}:{username}"
        f"?secret={secret}&issuer={issuer_name}&algorithm=SHA1&digits=6&period=30"
    )


# ====================================================================== #
#  Tokens JWT
# ====================================================================== #

def create_access_token(
    subject: str,
    scope: str = "access",
    expires_minutes: Optional[int] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Crea un token JWT firmado.

    Args:
        subject: Identificador del sujeto (UUID del usuario).
        scope: ``"access"`` (sesión completa) o ``"mfa_pending"``
               (token temporal del flujo MFA).
        expires_minutes: Validez en minutos; por defecto
                         ``auth.token_expire_minutes``.
        extra: Claims adicionales.

    Returns:
        Token JWT codificado.
    """
    secret, algorithm = _auth_config()
    if expires_minutes is None:
        expires_minutes = int(
            Config().get("auth", "token_expire_minutes", default=480)
        )
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "sub": str(subject),
        "scope": scope,
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, secret, algorithm=algorithm)


def decode_token(token: str) -> Dict[str, Any]:
    """
    Decodifica y verifica un token JWT.

    Raises:
        jwt.PyJWTError: Si el token es inválido o está expirado.
    """
    secret, algorithm = _auth_config()
    return jwt.decode(token, secret, algorithms=[algorithm])


# ====================================================================== #
#  Dependencias FastAPI (RBAC)
# ====================================================================== #

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")

_CREDENTIALS_ERROR = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Credenciales inválidas o expiradas",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Resuelve el usuario autenticado a partir del token Bearer."""
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        logger.debug("Token JWT inválido en get_current_user")
        raise _CREDENTIALS_ERROR

    if payload.get("scope") != "access":
        raise _CREDENTIALS_ERROR

    user_id = payload.get("sub")
    try:
        user = db.get(User, uuid.UUID(str(user_id)))
    except (ValueError, TypeError, AttributeError):
        raise _CREDENTIALS_ERROR

    if user is None or not user.is_active:
        raise _CREDENTIALS_ERROR
    return user


def require_roles(*roles: str):
    """
    Fábrica de dependencia: restringe el acceso a los roles indicados.

    Uso::

        @router.get("/admin/usuarios")
        def listar(user: User = Depends(require_roles("admin"))):
            ...
    """
    def dependency(user: User = Depends(get_current_user)) -> User:
        from src.database import role_allowed
        if not role_allowed(user.role, roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Acceso denegado: se requiere rol {' o '.join(roles)}",
            )
        return user

    return dependency
