from __future__ import annotations

import sys
import uuid
import hashlib
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import numpy as np
import streamlit as st
import app_utils as au
import plotly_theme as pt
from src.clinical_workflow import (authorized_record, clinical_path, require_user, visible_records,
                                   submit_study, study_bytes, record_download, ensure_report_pdf)
from src.report_generator import binary_summary
from src.database import AnalysisRecord, SessionLocal, User
from src.viewer import decode_upload, window_image

st.set_page_config(page_title="MammoAI · Estación médica", page_icon=":material/radiology:", layout="wide")
au.inject_css("sala")
au.navigation()
user = au.login_form(("medico", "operador", "admin"), "medical")
if user is None:
    st.stop()
au.page_header_html("Estación médica", "radiology", "LECTURA ASISTIDA · Imagen primero, criterio profesional siempre")
au.support_notice()

with st.expander("Bandeja de estudios / nueva imagen", expanded=not st.session_state.get("active_study")):
    existing_tab, new_tab = st.tabs(["Estudios asignados", "Cargar nueva imagen"])
    with existing_tab:
        with SessionLocal() as db:
            current = require_user(db, user)
            records = visible_records(db, current).order_by(AnalysisRecord.created_at.desc()).all()
            choices = {r.id: f"#{r.id} · {au.local_time(r.created_at)} · {au.status_label(r.status)}" for r in records if r.image_path}
        if choices:
            selected = st.selectbox("Abrir estudio", list(choices), format_func=choices.get)
            if st.button("Abrir en el visor", type="primary"):
                st.session_state["active_study"] = selected
                st.rerun()
        else:
            st.info("No tienes estudios asignados todavía. Puedes cargar una imagen o recibir una desde el portal.")
    with new_tab:
        upload = st.file_uploader("Mamografía", type=["dcm", "dicom", "png", "jpg", "jpeg", "tiff", "tif"], key="medical_upload", max_upload_size=100)
        with SessionLocal() as db:
            patients = db.query(User).filter_by(role="paciente", is_active=True).all()
            doctors = db.query(User).filter_by(role="medico", is_active=True).all()
            patient_options = {None: "Sin cuenta paciente vinculada", **{str(p.id): p.full_name or p.username for p in patients}}
            doctor_options = {None: "Sin asignación", **{str(d.id): d.full_name or d.username for d in doctors}}
        owner = st.selectbox("Cuenta paciente (verifica identidad antes de vincular)", list(patient_options), format_func=patient_options.get)
        doctor = str(user["id"]) if user["role"] == "medico" else st.selectbox("Profesional responsable", list(doctor_options), format_func=doctor_options.get)
        consent = st.checkbox("Tengo autorización para almacenar y analizar esta imagen.")
        if upload:
            try:
                image = decode_upload(upload.getvalue(), upload.name)
                au.private_image(au._resize_for_display(window_image(image), 320), caption="Vista previa · original conservado")
                if st.button("Guardar y abrir estudio", disabled=not consent, type="primary"):
                    fingerprint = hashlib.sha256(upload.getvalue()).hexdigest() + str(owner) + str(doctor)
                    token = st.session_state.setdefault("medical_requests", {}).setdefault(fingerprint, uuid.uuid4().hex)
                    st.session_state["active_study"] = submit_study(upload.getvalue(), upload.name, user, token, doctor_id=doctor, owner_id=owner)
                    st.rerun()
            except ValueError as exc:
                st.error(str(exc))
            except Exception:
                st.error("No se pudo abrir el estudio. Revisa la bandeja antes de repetir la carga.")

record_id = st.session_state.get("active_study")
if not record_id:
    au.empty_state("Tu próxima lectura comienza aquí", "Abre un estudio asignado o carga una imagen autorizada. Puedes explorar la anatomía antes de revelar la IA.", "radiology")
    st.stop()
try:
    with SessionLocal() as db:
        record = authorized_record(db, user, record_id, professional=True)
        status = record.status
        artifacts = dict(record.artifacts or {})
        probabilities = dict(record.probabilities or {})
        metadata = {"label": record.prediction_label, "density": record.density_label, "birads": record.birads_category,
                    "model": record.model_version, "inference_ms": record.inference_ms, "total_ms": record.total_ms,
                    "report_id": record.report_id,
                    "reviewed": record.reviewed, "threshold": record.alert_threshold}
    content, filename = study_bytes(user, record_id)
    if st.session_state.get("viewer_study") != record_id:
        st.session_state["viewer_image"] = decode_upload(content, filename)
        st.session_state["viewer_study"] = record_id
    viewer = st.session_state["viewer_image"]
except (PermissionError, ValueError) as exc:
    st.error(str(exc))
    st.stop()

st.markdown(f"#### Estudio #{record_id} · {status or 'legado'}")
if artifacts.get("laterality"):
    st.caption(f"Lateralidad utilizada en el reporte: {artifacts['laterality']} · Dato confirmado al analizar")
if viewer.is_dicom:
    st.caption(f"DICOM · Lateralidad en archivo: {viewer.laterality or 'No informada'} · Proyección: {viewer.view or 'No informada'} · Fotometría: {'MONOCHROME1' if viewer.monochrome1 else 'MONOCHROME2'}")
left, right = st.columns([2.5, 1], gap="large")
with right:
    st.markdown("### Asistencia de IA")
    if status in ("pending", "error"):
        laterality = au.laterality_control(viewer, f"lat_{record_id}")
        age = st.number_input("Edad (0 = no informada)", min_value=0, max_value=120, value=0, key=f"age_{record_id}")
        if st.button("Analizar imagen", type="primary", width="stretch", icon=":material/neurology:"):
            try:
                with st.status("Preparando imagen, inferencia, mapa y reporte…", expanded=True) as progress:
                    analysis = au.perform_analysis(content, filename, laterality, age, record_id=record_id, identity=user)
                    progress.update(label="Análisis guardado", state="complete")
                st.rerun()
            except Exception:
                au.logger.exception("No se pudo completar el estudio {}", record_id)
                st.error("No se pudo completar el análisis. El estudio sigue disponible; revisa el servicio antes de reintentar.")
    elif status == "processing":
        st.info("Este estudio se está procesando. No se enviará otra inferencia.")
        if st.button("Consultar estado del análisis"):
            st.rerun()
    elif probabilities:
        reveal = st.toggle("Revelar resultados de IA", value=False, key=f"reveal_{record_id}")
        if reveal:
            binary, binary_conf = binary_summary(probabilities, metadata["label"])
            st.markdown(au.binary_result_html(binary, binary_conf), unsafe_allow_html=True)
            st.markdown(f"**Detalle en 3 clases: {metadata['label']}**")
            for label, probability in probabilities.items():
                st.markdown(au.probability_bar_html(label, probability, pt.CLASS_COLORS_SALA[label], label == metadata["label"]), unsafe_allow_html=True)
            st.caption("Softmax no calibrado: no representa certeza clínica.")
            if metadata["label"] == "Normal":
                st.caption(
                    "Limitación conocida: todas las imágenes Normal del entrenamiento provienen de Mini-MIAS. "
                    "En la evaluación, el modelo clasificó como Normal 19 de 22 estudios anormales de esa misma fuente, "
                    "así que una predicción Normal no descarta hallazgos y requiere lectura profesional."
                )
            st.metric("Equivalencia BI-RADS orientativa", metadata["birads"])
            st.caption("Calculada con reglas a partir de la clase y la confianza de la IA. No es una evaluación BI-RADS ni indica conducta; la categoría la asigna el profesional.")
            st.metric("Densidad estimada", metadata["density"])
            st.caption("Limitación conocida: la cabeza de densidad acierta ~33 % en test (nivel de azar para 4 clases). No usar como dato clínico.")
            st.metric("Score compuesto", f"{artifacts['risk']:.2f}" if artifacts.get("risk") is not None else "N/D")
            st.caption("70 % P(Maligno) + 30 % densidad. No es riesgo absoluto de cáncer.")
            st.caption(f"Modelo: {metadata['model']} · Inferencia: {metadata['inference_ms']:.0f} ms"
                       + (f" · Respuesta total: {metadata['total_ms'] / 1000:.1f} s" if metadata["total_ms"] is not None else "")
                       if metadata["inference_ms"] is not None else "Tiempo no registrado")
            st.caption(
                f"Alerta de investigación cuando la clase decidida es Maligno · regla argmax(p / umbral) · umbral Maligno {metadata['threshold']:.2f}"
                if metadata["threshold"] is not None else "Regla de alerta no registrada"
            )
        else:
            st.info("La IA permanece oculta para facilitar una primera lectura independiente.")
        if artifacts.get("pdf_saved_path"):
            if st.button("Preparar pre-reporte PDF", key=f"medical_report_{record_id}"):
                try:
                    pdf_path = ensure_report_pdf(artifacts)
                    record_download(user, record_id, "medical_report")
                    au.private_download("Descargar pre-reporte PDF", pdf_path.read_bytes(),
                                       file_name=f"pre_reporte_{record_id}.pdf", mime="application/pdf", on_click="ignore")
                except (FileNotFoundError, PermissionError) as exc:
                    st.error(str(exc))
        if user["role"] == "medico":
            st.page_link("pages/feedback.py", label="Revisar y publicar resumen", icon=":material/fact_check:")
    else:
        st.info("Este registro antiguo no tiene probabilidades ni artefactos vinculados al nuevo visor.")
with left:
    cam = np.load(clinical_path(artifacts["cam_path"]), allow_pickle=False) if artifacts.get("cam_path") else None
    au.viewer_controls(viewer, cam, f"viewer_{record_id}")
    if status not in ("pending", "error") and cam is None:
        st.info("Mapa de activación no disponible. El resultado y el reporte se conservan.")
