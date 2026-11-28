"""Pruebas del bloqueo de cuenta por intentos fallidos (src/auth.py)."""

from datetime import timedelta

from src.auth import (
    LOCKOUT_MINUTES,
    MAX_FAILED_LOGINS,
    _utcnow_naive,
    lockout_remaining_minutes,
    register_failed_login,
    reset_failed_logins,
)
from src.database import User


def _user() -> User:
    return User(username="prueba", password_hash="x", role="medico",
                failed_login_count=None, locked_until=None)


def test_sin_bloqueo_inicial():
    assert lockout_remaining_minutes(_user()) == 0


def test_bloquea_al_llegar_al_maximo():
    user = _user()
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert register_failed_login(user) is False
    assert lockout_remaining_minutes(user) == 0
    assert register_failed_login(user) is True
    assert 0 < lockout_remaining_minutes(user) <= LOCKOUT_MINUTES


def test_bloqueo_expira():
    user = _user()
    user.locked_until = _utcnow_naive() - timedelta(seconds=1)
    assert lockout_remaining_minutes(user) == 0


def test_reset_tras_acceso_correcto():
    user = _user()
    register_failed_login(user)
    register_failed_login(user)
    reset_failed_logins(user)
    assert user.failed_login_count == 0
    assert user.locked_until is None
