"""Pruebas de los parches de seguridad (ver security/PARCHES_SEGURIDAD.md)."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))


@pytest.fixture()
def client(monkeypatch):
    import src.serving as serving
    monkeypatch.setattr(serving, "descriptor", lambda: {"name": "modelo.pth"})
    from app.api import app
    return TestClient(app)  # sin "with": no ejecuta el lifespan (no toca la BD)


def test_parche01_no_firma_con_secreto_por_defecto(monkeypatch):
    from src import auth
    monkeypatch.delenv("MAMMOAI_SECRET_KEY", raising=False)
    monkeypatch.delenv("MAMMOAI_ENV", raising=False)
    secret, _ = auth._auth_config()
    assert secret not in auth._INSECURE_SECRETS and len(secret) >= 32
    monkeypatch.setenv("MAMMOAI_ENV", "production")
    with pytest.raises(RuntimeError):
        auth._auth_config()
    monkeypatch.setenv("MAMMOAI_SECRET_KEY", "x" * 40)
    assert auth._auth_config()[0] == "x" * 40


def test_parche02_cors_sin_comodin(client):
    r = client.options("/health", headers={"Origin": "https://atacante.example", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") not in ("*", "https://atacante.example")


def test_parche03_cabeceras_de_seguridad(client):
    r = client.get("/health")
    for header in ("x-content-type-options", "x-frame-options", "content-security-policy", "referrer-policy", "cache-control"):
        assert header in r.headers, header
    assert r.headers["x-frame-options"] == "DENY"
    assert "server" not in r.headers


def test_parche05_politica_de_contrasenas():
    from src.auth import password_problems
    assert password_problems("Corta1!")
    assert password_problems("todominusculas123!")
    assert password_problems("SinNumeros!!!!")
    assert password_problems("SinSimbolos1234")
    assert password_problems("Maria.Gomez#2026", "maria.gomez")
    assert password_problems("Kp7#vQ2!mZx9Lr") == []


def test_parche05_y_11_registro_valida_datos(client):
    r = client.post("/api/v1/auth/register", json={"username": "<script>x", "password": "Kp7#vQ2!mZx9Lr"})
    assert r.status_code == 422
    r = client.post("/api/v1/auth/register", json={"username": "paciente.nueva", "password": "debil"})
    assert r.status_code == 422


def test_parche07_health_no_revela_detalles(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_parche12_lanzador_web_agrega_cabeceras():
    import importlib
    run_web = importlib.import_module("run_web")
    assert "frame-ancestors 'self'" in run_web.CSP
    assert run_web.SECURITY_HEADERS["X-Content-Type-Options"] == "nosniff"


def test_parche13_auditoria_sanea_texto():
    from src.database import _safe_audit_text
    limpio = _safe_audit_text("<script>alert(1)</script>")
    assert not set("<>()\"'") & set(limpio)
    assert _safe_audit_text("analysis:41") == "analysis:41"
    assert len(_safe_audit_text("a" * 500)) == 100
    assert _safe_audit_text(None) is None


def test_pagina_en_espanol_y_no_traducible():
    import importlib
    run_web = importlib.import_module("run_web")
    html = run_web.mark_spanish(b'<!doctype html><html lang="en">\n<head><meta charset="UTF-8" /></head></html>')
    assert b'<html lang="es" translate="no"' in html
    assert b'<meta name="google" content="notranslate" />' in html
