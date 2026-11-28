"""Configuración inicial: superadministrador con código de instalación (PARCHE-14) y primer administrador."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import clinical_workflow as workflow, database, repository, serving, setup_inicial  # noqa: E402
from src.auth import verify_password  # noqa: E402
from src.database import AuditLog, User  # noqa: E402

CLAVE = "Kp7#vQ2!mZx9Lr"


@pytest.fixture
def vacia(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'vacia.sqlite').as_posix()}")
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_ENGINE", engine)
    for module in (database, workflow, repository, serving, setup_inicial):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setattr(setup_inicial, "CODE_FILE", tmp_path / "codigo.local.txt")
    workflow.ensure_schema()
    yield sessions
    engine.dispose()


def _codigo() -> str:
    return setup_inicial.CODE_FILE.read_text(encoding="utf-8").splitlines()[-1]


def test_instalacion_nueva_pide_superadmin_y_genera_codigo(vacia):
    assert setup_inicial.needs_superadmin() and setup_inicial.needs_first_admin()
    path = setup_inicial.ensure_setup_code()
    assert path.exists() and len(_codigo()) == 20  # XXXXXX-XXXXXX-XXXXXX
    assert setup_inicial.ensure_setup_code().read_text(encoding="utf-8") == path.read_text(encoding="utf-8")


def test_codigo_incorrecto_no_crea_cuenta(vacia):
    setup_inicial.ensure_setup_code()
    with pytest.raises(PermissionError):
        setup_inicial.create_superadmin("AAAAAA-BBBBBB-CCCCCC", "superadmin", "Super", CLAVE)
    assert setup_inicial.needs_superadmin()


def test_contrasena_debil_no_crea_cuenta(vacia):
    setup_inicial.ensure_setup_code()
    with pytest.raises(ValueError):
        setup_inicial.create_superadmin(_codigo(), "superadmin", "Super", "corta")
    with pytest.raises(ValueError):
        setup_inicial.create_superadmin(_codigo(), "<script>", "Super", CLAVE)


def test_flujo_completo_superadmin_y_primer_admin(vacia):
    setup_inicial.ensure_setup_code()
    super_ = setup_inicial.create_superadmin(_codigo().lower(), "superadmin", "Super Admin", CLAVE)
    assert super_["role"] == "superadmin"
    assert not setup_inicial.CODE_FILE.exists()          # el código es de un solo uso
    assert not setup_inicial.needs_superadmin() and setup_inicial.needs_first_admin()
    with pytest.raises(PermissionError):                 # nadie puede repetir el paso 1
        setup_inicial.create_superadmin("cualquiera", "otro", "Otro", CLAVE)
    admin = setup_inicial.create_first_admin(super_, "admin.laura", "Laura", "Admin#Seguro2026")
    assert admin["role"] == "admin" and not setup_inicial.needs_first_admin()
    with vacia() as db:
        cuenta = db.query(User).filter_by(username="superadmin").one()
        assert verify_password(CLAVE, cuenta.password_hash)
        acciones = {a.action_type for a in db.query(AuditLog).all()}
    assert {"setup_superadmin", "user_create"} <= acciones


def test_solo_el_superadmin_crea_el_primer_admin(vacia):
    with vacia() as db:
        medico = User(username="dr.prueba", role="medico", password_hash="x", is_active=True)
        db.add(medico)
        db.commit()
        identidad = medico.to_dict()
    with pytest.raises(PermissionError):
        setup_inicial.create_first_admin(identidad, "admin.x", "X", "Admin#Seguro2026")


def test_codigo_de_instalacion_por_secreto(vacia, monkeypatch):
    monkeypatch.setenv("MAMMOAI_SETUP_CODE", "secreto-de-prueba-2026")
    assert "MAMMOAI_SETUP_CODE" in setup_inicial.setup_code_hint()
    setup_inicial.ensure_setup_code()
    assert not setup_inicial.CODE_FILE.exists()          # con secreto no se escribe archivo
    with pytest.raises(PermissionError):
        setup_inicial.create_superadmin("otro-codigo-cualquiera", "superadmin", "Super", CLAVE)
    user = setup_inicial.create_superadmin("SECRETO-DE-PRUEBA-2026", "superadmin", "Super", CLAVE)
    assert user["role"] == "superadmin"
