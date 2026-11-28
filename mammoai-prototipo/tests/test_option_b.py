from __future__ import annotations

import io
import uuid
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src import clinical_workflow as workflow
from src import database, repository, serving
from src.database import AnalysisRecord, AuditLog, User
from src.feedback import record_feedback, summarize_records
from src.viewer import ViewerImage, blend_cam, decode_upload, window_image


def png_bytes(value: int = 80) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(np.full((48, 32), value, dtype=np.uint8)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def clinical(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'test.sqlite').as_posix()}")
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_ENGINE", engine)
    for module in (database, workflow, repository, serving):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    monkeypatch.setenv("MAMMOAI_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    workflow.ensure_schema()
    with sessions() as db:
        accounts = {}
        for name, role in (("patient", "paciente"), ("other", "paciente"), ("doctor", "medico"), ("doctor2", "medico"), ("admin", "admin")):
            account = User(username=name, role=role, password_hash="test-only", is_active=True)
            db.add(account)
            db.flush()
            accounts[name] = account.to_dict()
        db.commit()
    yield sessions, accounts
    engine.dispose()


def test_alpha_endpoints_and_alignment():
    image = np.full((20, 30, 3), 100, np.uint8)
    cam = np.linspace(0, 1, 12, dtype=np.float32).reshape(3, 4)
    assert np.array_equal(blend_cam(image, cam, 0), image)
    assert blend_cam(image, cam, 1).shape == image.shape
    other = np.zeros_like(image)
    assert np.array_equal(blend_cam(image, cam, 1), blend_cam(other, cam, 1))
    with pytest.raises(ValueError):
        blend_cam(image, cam, 1.1)


def test_constant_16bit_and_inversion():
    buffer = io.BytesIO()
    Image.fromarray(np.full((12, 12), 1200, np.uint16)).save(buffer, format="PNG")
    image = decode_upload(buffer.getvalue(), "test.png")
    assert image.pixels.max() == 1200
    normal = window_image(image)
    assert np.array_equal(window_image(image, invert=True), 255 - normal)
    assert np.array_equal(window_image(image), normal)


@pytest.mark.parametrize("filename,content", [("image.exe", b"bad"), ("image.png", b"bad"), ("image.jpg", png_bytes())])
def test_upload_validation(filename, content):
    with pytest.raises(ValueError):
        decode_upload(content, filename)


def dicom_bytes(photo: str = "MONOCHROME2", frames: int = 1, image_side: str | None = None,
                series_side: str | None = None, frame_side: str | None = None,
                group_name: str = "PerFrameFunctionalGroupsSequence") -> bytes:
    import pydicom
    from pydicom.dataset import Dataset, FileDataset
    from pydicom.uid import ExplicitVRLittleEndian, DigitalMammographyXRayImageStorageForPresentation, generate_uid
    meta = Dataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = DigitalMammographyXRayImageStorageForPresentation
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\0" * 128)
    ds.Rows, ds.Columns = 12, 12
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = photo
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.NumberOfFrames = frames
    ds.WindowCenter, ds.WindowWidth = 100, 200
    ds.RescaleSlope, ds.RescaleIntercept = 2, -50
    ds.PixelData = np.arange(144 * frames, dtype=np.uint16).tobytes()
    if image_side is not None:
        ds.ImageLaterality = image_side
    if series_side is not None:
        ds.Laterality = series_side
    if frame_side is not None:
        anatomy = Dataset()
        anatomy.FrameLaterality = frame_side
        group = Dataset()
        group.FrameAnatomySequence = [anatomy]
        setattr(ds, group_name, [group])
    buffer = io.BytesIO()
    pydicom.dcmwrite(buffer, ds, enforce_file_format=True)
    return buffer.getvalue()


def test_dicom_window_photometric_and_frames():
    mono2 = decode_upload(dicom_bytes(), "scan.dcm")
    mono1 = decode_upload(dicom_bytes("MONOCHROME1"), "scan.dcm")
    assert mono2.pixels[0, 0] == -50
    assert np.array_equal(window_image(mono1, 100, 200), 255 - window_image(mono2, 100, 200))
    with pytest.raises(ValueError, match="sola imagen"):
        decode_upload(dicom_bytes(frames=2), "scan.dcm")


@pytest.mark.parametrize("image_side,series_side,frame_side,expected,issue", [
    ("L", None, None, "L", False),
    ("R", None, None, "R", False),
    (None, "L", None, "L", False),
    (None, None, "R", "R", False),
    ("L", "L", "L", "L", False),
    ("L", "B", None, "L", False),
    ("L", "R", None, None, True),
    ("R", None, "L", None, True),
    (None, "B", None, None, True),
    ("U", None, None, None, True),
    ("X", None, None, None, True),
    (None, None, None, None, False),
])
def test_dicom_laterality_sources_and_conflicts(image_side, series_side, frame_side, expected, issue):
    from app.app_utils import detect_laterality
    from src.viewer import laterality_metadata
    content = dicom_bytes(image_side=image_side, series_side=series_side, frame_side=frame_side)
    image = decode_upload(content, "renamed.dcm")
    assert image.laterality == expected
    assert bool(image.laterality_issue) is issue
    assert laterality_metadata(content, "renamed.dcm") == (
        image.laterality, image.laterality_source, image.laterality_issue)
    assert detect_laterality(content, "renamed.dcm") == {"L": "Izquierda", "R": "Derecha"}.get(expected)
    if expected:
        assert image.laterality_source.startswith("DICOM")


def test_shared_frame_laterality():
    image = decode_upload(dicom_bytes(frame_side="L", group_name="SharedFunctionalGroupsSequence"), "scan.dcm")
    assert image.laterality == "L" and "SharedFunctionalGroupsSequence" in image.laterality_source


def test_raster_laterality_only_uses_indexed_content(monkeypatch):
    import hashlib
    from src import metadata_lookup
    content = png_bytes()
    digest = hashlib.md5(content).hexdigest()
    monkeypatch.setattr(metadata_lookup, "_load_hash_map", lambda: {digest: "R"})
    image = decode_upload(content, "arbitrary.png")
    assert image.laterality == "R" and "contenido" in image.laterality_source
    assert decode_upload(png_bytes(81), "LEFT.png").laterality is None
    monkeypatch.setattr(metadata_lookup, "_load_hash_map", lambda: {digest: "invalid"})
    assert decode_upload(content, "RIGHT.png").laterality is None


def test_invalid_dicom_detection_does_not_fall_back_to_hash(monkeypatch):
    from app.app_utils import detect_laterality
    from src import metadata_lookup
    from src.viewer import laterality_metadata
    monkeypatch.setattr(metadata_lookup, "lookup_laterality_by_hash", lambda _: "R")
    assert detect_laterality(b"bad", "scan.dcm") is None
    assert laterality_metadata(b"bad", "scan.dcm")[2]


def test_laterality_control_keeps_manual_correction():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string(
        "import numpy as np\n"
        "import streamlit as st\n"
        "from app.app_utils import laterality_control\n"
        "from src.viewer import ViewerImage\n"
        "pixels = np.zeros((2, 2), np.uint8)\n"
        "image = ViewerImage(pixels, pixels, laterality='R', laterality_source='DICOM · ImageLaterality')\n"
        "selected = laterality_control(image, 'lat_test')\n"
        "st.checkbox('Otra herramienta')\n"
        "st.write(selected)\n"
    ).run(timeout=20)
    assert not app.exception and app.selectbox[0].value == "Derecha"
    app.selectbox[0].select("Izquierda").run()
    assert not app.exception and app.selectbox[0].value == "Izquierda"
    assert any("Corrección manual: Izquierda" in caption.value for caption in app.caption)
    app.checkbox[0].check().run()
    assert app.selectbox[0].value == "Izquierda"


def test_laterality_correction_survives_switching_studies():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string(
        "import numpy as np\n"
        "import streamlit as st\n"
        "from app.app_utils import laterality_control\n"
        "from src.viewer import ViewerImage\n"
        "study = st.radio('Estudio', [1, 2])\n"
        "pixels = np.zeros((2, 2), np.uint8)\n"
        "image = ViewerImage(pixels, pixels, laterality='R' if study == 1 else 'L', laterality_source='DICOM')\n"
        "laterality_control(image, f'lat_{study}')\n"
    ).run(timeout=20)
    assert not app.exception and app.selectbox[0].value == "Derecha"
    app.selectbox[0].select("N/A").run()
    app.radio[0].set_value(2).run()
    assert not app.exception and app.selectbox[0].value == "Izquierda"
    app.radio[0].set_value(1).run()
    assert not app.exception and app.selectbox[0].value == "N/A"


@pytest.mark.parametrize("issue", [None, "Metadatos contradictorios"])
def test_laterality_control_without_reliable_side(issue):
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string(
        "import numpy as np\n"
        "from app.app_utils import laterality_control\n"
        "from src.viewer import ViewerImage\n"
        "pixels = np.zeros((2, 2), np.uint8)\n"
        f"laterality_control(ViewerImage(pixels, pixels, laterality_issue={issue!r}), 'lat_unknown')\n"
    ).run(timeout=20)
    assert not app.exception and app.selectbox[0].value == "N/A"
    assert bool(app.warning) == bool(issue)
    app.selectbox[0].select("Izquierda").run()
    assert not app.exception and app.selectbox[0].value == "Izquierda"


def test_confirmed_laterality_is_persisted_and_audited(clinical, monkeypatch):
    import hashlib
    sessions, users = clinical
    content = png_bytes()
    record_id = workflow.submit_study(content, "scan.png", users["doctor"], uuid.uuid4().hex)
    monkeypatch.setattr(workflow, "link_repository", lambda *args: None)
    result = {
        "result": {"prediction_label": "Normal", "density_label": "ACR a", "class_probabilities":
                   {"Normal": .8, "Benigno": .1, "Maligno": .1}},
        "birads": "BI-RADS 1", "report": SimpleNamespace(risk_level="bajo"), "report_id": "lat-test",
        "model_version": "test", "model_hash": "test", "inference_ms": 1.0, "total_ms": 2.0,
        "threshold": .5, "laterality": "Izquierda", "laterality_detected": "Derecha",
        "laterality_source": "DICOM · ImageLaterality", "laterality_issue": None,
    }
    with workflow.analysis_job(users["doctor"], record_id, hashlib.sha256(content).hexdigest()):
        workflow.persist_analysis(users["doctor"], record_id, result)
    with sessions() as db:
        record = db.get(AnalysisRecord, record_id)
        assert record.artifacts["laterality"] == "Izquierda"
        assert record.artifacts["laterality_detected"] == "Derecha"
        event = db.query(AuditLog).filter_by(action_type="analysis_completed").one()
        assert event.details["laterality"] == "Izquierda"
        assert event.details["laterality_detected"] == "Derecha"
    assert workflow.study_bytes(users["doctor"], record_id)[0] == content


def test_scope_idempotency_and_role_revocation(clinical):
    sessions, users = clinical
    patient, doctor = users["patient"], users["doctor"]
    key = uuid.uuid4().hex
    record_id = workflow.submit_study(png_bytes(), "scan.png", patient, key, doctor_id=doctor["id"])
    assert workflow.submit_study(png_bytes(), "scan.png", patient, key, doctor_id=doctor["id"]) == record_id
    with sessions() as db:
        assert db.query(AnalysisRecord).count() == 1
        assert workflow.authorized_record(db, doctor, record_id, True).id == record_id
        for identity in (users["other"], users["doctor2"]):
            with pytest.raises(PermissionError):
                workflow.authorized_record(db, identity, record_id)
        with pytest.raises(PermissionError):
            workflow.require_user(db, doctor, ("admin",))
        account = db.get(User, uuid.UUID(doctor["id"]))
        account.is_active = False
        db.commit()
        with pytest.raises(PermissionError):
            workflow.require_user(db, doctor)


def test_review_publish_and_private_summary(clinical):
    sessions, users = clinical
    record_id = workflow.submit_study(png_bytes(), "scan.png", users["patient"], uuid.uuid4().hex, doctor_id=users["doctor"]["id"])
    assert "label" not in workflow.patient_result(users["patient"], record_id)
    with pytest.raises(ValueError):
        workflow.publish_summary(users["doctor"], record_id, "Revisado", "Consultar")
    with sessions() as db:
        record = db.get(AnalysisRecord, record_id)
        record.prediction_label, record.status = "Benigno", "processed"
        db.commit()
        doctor = db.get(User, uuid.UUID(users["doctor"]["id"]))
        record_feedback(db, record_id, doctor, "Normal", comment="Revisión de prueba")
        assert db.get(AnalysisRecord, record_id).agreement is False
    workflow.publish_summary(users["doctor"], record_id, "Resumen de prueba sin hallazgos sospechosos", "Seguimiento indicado en consulta")
    data = workflow.patient_result(users["patient"], record_id)
    assert data["label"] == "Normal" and data["status"] == "published"
    assert "probabilities" not in data and "image_path" not in data
    with pytest.raises(PermissionError):
        workflow.patient_result(users["other"], record_id)
    with pytest.raises(ValueError):
        workflow.publish_summary(users["doctor"], record_id, "Cambio", "Cambio")
    with sessions() as db:
        assert db.query(AuditLog).filter_by(action_type="patient_summary_published").count() == 1


def test_admin_cannot_sign_review(clinical):
    sessions, users = clinical
    record_id = workflow.submit_study(png_bytes(), "scan.png", users["admin"], uuid.uuid4().hex)
    with sessions() as db:
        admin = db.get(User, uuid.UUID(users["admin"]["id"]))
        with pytest.raises(PermissionError):
            record_feedback(db, record_id, admin, "Normal")


def test_audit_append_only_and_backup(clinical):
    sessions, users = clinical
    workflow.submit_study(png_bytes(), "scan.png", users["admin"], uuid.uuid4().hex)
    with sessions() as db:
        with pytest.raises(Exception):
            db.execute(text("DELETE FROM audit_logs"))
            db.commit()
        db.rollback()
        assert db.query(AuditLog).count() == 1
    backup = workflow.backup_database()
    import sqlite3
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT count(*) FROM analysis_records").fetchone()[0] == 1


def test_kpis_exclude_demo_and_missing_values():
    rows = [{"prediction_label": "Normal", "is_demo": False, "reviewed": True, "agreement": True, "inference_ms": 10},
            {"prediction_label": "Maligno", "is_demo": False, "reviewed": True, "agreement": False, "inference_ms": None},
            {"prediction_label": "Benigno", "is_demo": True, "reviewed": True, "agreement": True, "inference_ms": 500},
            {"prediction_label": None, "is_demo": False, "reviewed": False}]
    stats = summarize_records(rows)
    assert stats["completed"] == 2 and stats["received"] == 3
    assert stats["agreement_rate"] == .5 and stats["suspicion_rate"] == .5
    assert stats["mean_ms"] == 10 and stats["timed"] == 1
    assert summarize_records([])["agreement_rate"] is None


def test_nan_timing_is_excluded():
    assert summarize_records([{"prediction_label": "Normal", "inference_ms": float("nan")}])["timed"] == 0


def test_processing_reservation_and_failure_recovery(clinical):
    import hashlib
    sessions, users = clinical
    content = png_bytes()
    record_id = workflow.submit_study(content, "scan.png", users["doctor"], uuid.uuid4().hex)
    digest = hashlib.sha256(content).hexdigest()
    with pytest.raises(RuntimeError, match="fallo controlado"):
        with workflow.analysis_job(users["doctor"], record_id, digest):
            with pytest.raises(ValueError, match="procesamiento"):
                with workflow.analysis_job(users["doctor"], record_id, digest):
                    pytest.fail("Se permitió una segunda inferencia simultánea")
            raise RuntimeError("fallo controlado")
    with sessions() as db:
        assert db.get(AnalysisRecord, record_id).status == "error"
        assert db.query(AuditLog).filter_by(action_type="analysis_failed").count() == 1
    with workflow.analysis_job(users["doctor"], record_id, digest):
        with sessions() as db:
            record = db.get(AnalysisRecord, record_id)
            record.status = "processed"
            db.commit()
    with pytest.raises(ValueError):
        with workflow.analysis_job(users["doctor"], record_id, digest):
            pytest.fail("Se reemplazó un resultado")


def test_pdf_one_page_long_text():
    import re
    data = {"id": 1, "created_at": "2026-11-15", "status": "published", "summary": "Explicación clara. " * 60,
            "follow_up": "Seguimiento. " * 40, "author": "Profesional de prueba", "published_at": "2026-11-15"}
    document = workflow.patient_pdf(data)
    assert document.startswith(b"%PDF-") and document.rstrip().endswith(b"%%EOF")
    assert len(re.findall(rb"/Type\s*/Page\b", document)) == 1


def test_api_authorization_and_batch_partial_errors(clinical, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import HTTPException
    from app import api
    from src.auth import create_access_token
    sessions, users = clinical
    monkeypatch.setenv("MAMMOAI_SECRET_KEY", "test-only-secret-with-at-least-thirty-two-bytes")
    monkeypatch.setattr(api, "SessionLocal", sessions)
    record_id = workflow.submit_study(png_bytes(), "scan.png", users["doctor"], uuid.uuid4().hex)
    calls = []
    def analyze(content, filename, *args):
        calls.append(filename)
        if filename == "invalid.png":
            raise HTTPException(422, "Imagen inválida")
        return {"filename": filename}
    monkeypatch.setattr(api, "_analyze_file", analyze)
    with TestClient(api.app) as client:
        assert client.post("/api/v1/analyze", files={"file": ("test.png", png_bytes())}).status_code == 401
        patient_header = {"Authorization": "Bearer " + create_access_token(users["patient"]["id"])}
        assert client.post("/api/v1/analyze", headers=patient_header, files={"file": ("test.png", png_bytes())}).status_code == 403
        doctor_header = {"Authorization": "Bearer " + create_access_token(users["doctor2"]["id"])}
        assert client.get(f"/api/v1/analyses/{record_id}/report", headers=doctor_header).status_code == 403
        response = client.post("/api/v1/batch", headers=doctor_header,
            files=[("files", ("invalid.png", b"bad")), ("files", ("valid.png", png_bytes()))])
        assert response.status_code == 200
        assert [r["status"] for r in response.json()["results"]] == ["error", "success"]
        assert calls == ["invalid.png", "valid.png"]


def test_invalid_model_selection_does_not_change_state(clinical):
    _, users = clinical
    previous = serving.selection()
    with pytest.raises(ValueError, match="elegible"):
        serving.activate(users["admin"], "../../invalid.pth", .5, "Prueba de validación", previous["revision"])
    assert serving.selection() == previous


def test_viewer_reset_restores_all_controls():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string(
        "import numpy as np\n"
        "from app.app_utils import viewer_controls\n"
        "from src.viewer import ViewerImage\n"
        "pixels = np.arange(256, dtype=np.float32).reshape(16, 16)\n"
        "viewer_controls(ViewerImage(pixels, pixels.astype(np.uint8)), np.ones((4, 4), np.float32), 'test')\n"
    ).run(timeout=20)
    assert not app.exception
    app.selectbox[0].select("Tejido denso")
    app.toggle[0].set_value(True)
    app.toggle[1].set_value(True)
    app.toggle[2].set_value(True)
    app.run()
    app.slider[0].set_value(100)
    app.slider[1].set_value(-1.0)
    app.run()
    app.button[0].click().run()
    assert not app.exception
    assert app.selectbox[0].value == "Estándar"
    assert all(not toggle.value for toggle in app.toggle)
    assert len(app.slider) == 1
    assert app.slider[0].value == 40 and app.slider[0].disabled
    assert app.session_state["test_revision"] == 1
