"""Pruebas de los requisitos de la matriz de trazabilidad (2.1, 4.1, 7.1) y del rol superadmin."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.database import assignable_roles, can_manage_account, role_allowed  # noqa: E402
from src.report_generator import BIRADS_DESCRIPTIONS, AVISO_APOYO, ReportGenerator, binary_summary  # noqa: E402

PROHIBIDO = re.compile(r"biopsia|urgente|oncol|tratamiento|control anual|6 meses|no es cáncer|no son cáncer",
                       re.IGNORECASE)


# --------------------------------------------------------------------- 2.1
@pytest.mark.parametrize("label, probs, esperado", [
    ("Normal", {"Normal": 0.7, "Benigno": 0.2, "Maligno": 0.1}, ("Normal", 0.7)),
    ("Benigno", {"Normal": 0.3, "Benigno": 0.5, "Maligno": 0.2}, ("Sospechosa", 0.7)),
    ("Maligno", {"Normal": 0.1, "Benigno": 0.1, "Maligno": 0.8}, ("Sospechosa", 0.9)),
])
def test_clasificacion_binaria_con_confianza(label, probs, esperado):
    etiqueta, confianza = binary_summary(probs, label)
    assert etiqueta == esperado[0]
    assert confianza == pytest.approx(esperado[1])


def test_reporte_incluye_clasificacion_binaria():
    report = ReportGenerator().generate_report(prediction=2, confidence=0.6,
                                               class_probabilities={"Normal": 0.25, "Benigno": 0.15, "Maligno": 0.6})
    assert report.binary_label == "Sospechosa"
    assert report.binary_confidence == pytest.approx(0.75)


# --------------------------------------------------------------------- 7.1
def test_textos_del_prereporte_no_recomiendan_conductas():
    for categoria, info in BIRADS_DESCRIPTIONS.items():
        for campo in ("titulo", "descripcion", "recomendacion", "explicacion_paciente"):
            assert not PROHIBIDO.search(info[campo]), (categoria, campo, info[campo])
    assert "no es un diagnóstico" in AVISO_APOYO.lower()


def test_pdf_y_html_llevan_el_aviso_de_apoyo():
    gen = ReportGenerator()
    report = gen.generate_report(prediction=2, confidence=0.9,
                                 class_probabilities={"Normal": 0.05, "Benigno": 0.05, "Maligno": 0.9})
    html = gen.generate_html_string(report)
    assert "NO es un diagnóstico" in html and "Clasificación preliminar" in html
    assert not PROHIBIDO.search(html)
    assert gen.generate_pdf_bytes(report)[:4] == b"%PDF"


def test_bilateral_sin_recomendaciones():
    from src.bilateral_analysis import _interpret
    for score in (0.1, 0.2, 0.4, 0.8):
        texto, _ = _interpret(score)
        assert "recomienda" not in texto.lower() and "normales" not in texto.lower()


# --------------------------------------------------------------- superadmin
def test_superadmin_hereda_permisos_de_admin():
    assert role_allowed("superadmin", ("admin",))
    assert role_allowed("admin", ("admin",))
    assert not role_allowed("medico", ("admin",))
    assert not role_allowed("admin", ("superadmin",))


def test_solo_superadmin_gestiona_administradores():
    assert "admin" in assignable_roles("superadmin") and "superadmin" in assignable_roles("superadmin")
    assert "admin" not in assignable_roles("admin") and "superadmin" not in assignable_roles("admin")
    assert can_manage_account("superadmin", "admin")
    assert not can_manage_account("admin", "admin")
    assert not can_manage_account("admin", "superadmin")
    assert can_manage_account("admin", "medico")
    assert assignable_roles("medico") == ()


# -------------------------------------------------------------- portabilidad
def test_rutas_clinicas_relativas_y_reubicadas(tmp_path, monkeypatch):
    from src import clinical_workflow as cw
    root = tmp_path / "clinical"
    monkeypatch.setattr(cw, "storage_root", lambda: root)
    archivo = root / "u1" / "s1" / "original.png"
    archivo.parent.mkdir(parents=True)
    archivo.write_bytes(b"x")
    rel = cw.storage_relative(archivo)
    assert rel == "u1/s1/original.png"
    assert cw.clinical_path(rel) == archivo.resolve()
    otro_equipo = r"D:\otra carpeta\outputs\clinical\u1\s1\original.png"
    assert cw.clinical_path(otro_equipo) == archivo.resolve()
    with pytest.raises(PermissionError):
        cw.clinical_path(r"C:\Windows\clinical\..\system.ini")


# --------------------------------------------------------------------- 4.1
def test_evidencia_de_tiempo_de_respuesta():
    data = json.loads((ROOT / "outputs" / "evaluation" / "latencia_analisis.json").read_text(encoding="utf-8"))
    assert data["etapas"]["total_sin_pdf"]["p95_ms"] < 10_000
