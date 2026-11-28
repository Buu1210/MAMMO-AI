from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import streamlit as st
import app_utils as au
from src.clinical_workflow import authorized_record, publish_summary, require_user, visible_records, study_bytes
from src.report_generator import binary_summary
from src.database import AnalysisRecord, SessionLocal
from src.feedback import VALID_LABELS, VALID_DENSITIES, VALID_BIRADS, record_feedback
from src.viewer import decode_upload, window_image

st.set_page_config(page_title="MammoAI · Revisión y publicación", page_icon=":material/fact_check:", layout="wide")
au.inject_css()
au.navigation()
user = au.login_form(("medico",), "feedback")
if user is None:
    st.stop()
au.page_header_html("Revisión y publicación", "fact_check", "Tu interpretación es la que acompaña a la paciente. La IA no firma informes.")
au.support_notice()
with SessionLocal() as db:
    current = require_user(db, user, ("medico",))
    records = visible_records(db, current).filter(AnalysisRecord.prediction_label.is_not(None), AnalysisRecord.is_demo.is_(False)).order_by(AnalysisRecord.created_at.desc()).all()
    options = {r.id: f"#{r.id} · {au.local_time(r.created_at)} · {au.status_label(r.status)}" for r in records}
if not options:
    au.empty_state("No tienes análisis para revisar", "Analiza un estudio asignado desde la estación médica y vuelve a esta sección.", "fact_check")
    st.stop()
record_id = st.selectbox("Estudio", list(options), format_func=options.get, placeholder="Selecciona un estudio")
with SessionLocal() as db:
    record = authorized_record(db, user, record_id, professional=True)

left, right = st.columns([1.3, 1])
with left:
    try:
        content, name = study_bytes(user, record_id)
        au.private_image(au._resize_for_display(window_image(decode_upload(content, name)), 650), caption="Imagen del estudio seleccionado", width="stretch")
    except (ValueError, PermissionError):
        st.warning("La imagen histórica no está en el almacenamiento protegido. No publiques un resumen sin comprobar el estudio original.")
    if st.button("Abrir herramientas del visor"):
        st.session_state["active_study"] = record_id
        st.switch_page("pages/analysis.py")
with right:
    st.markdown("### Dictamen profesional")
    if record.reviewed or st.toggle("Revelar predicción de la IA", value=False, key=f"reveal_ai_{record_id}"):
        binary, binary_conf = binary_summary(dict(record.probabilities or {}), record.prediction_label)
        st.caption(f"Clasificación preliminar IA: {binary} ({binary_conf:.0%}) · Detalle: {record.prediction_label} · "
                   f"{record.birads_category} (equivalencia orientativa, no es evaluación BI-RADS)")
    else:
        st.caption("La predicción de la IA permanece oculta para que tu primera lectura sea independiente.")
    if not record.reviewed:
        with st.form(f"review_{record_id}"):
            label = st.selectbox("Clasificación revisada", VALID_LABELS, index=None, placeholder="Selecciona tu interpretación")
            density = st.selectbox("Densidad revisada", [None, *VALID_DENSITIES], format_func=lambda x: x or "No informada", placeholder="Selecciona una opción")
            birads = st.selectbox("BI-RADS revisado", [None, *VALID_BIRADS], format_func=lambda x: x or "No informado", placeholder="Selecciona una opción")
            comment = st.text_area("Comentario profesional", max_chars=500)
            confirm = st.checkbox("He revisado la imagen y confirmo que este dictamen corresponde al estudio seleccionado.")
            save = st.form_submit_button("Guardar revisión", type="primary")
        if save:
            if label is None or not confirm:
                st.error("Selecciona una clasificación y confirma la revisión del estudio.")
            else:
                try:
                    with SessionLocal() as db:
                        reviewer = require_user(db, user, ("medico",))
                        record_feedback(db, record_id, reviewer, label, density, birads, comment)
                    st.rerun()
                except (ValueError, PermissionError) as exc:
                    st.error(str(exc))
                except Exception:
                    st.error("No se guardó la revisión. Comprueba la conexión y vuelve a consultar el estudio.")
    else:
        st.success(f"Revisión registrada: {record.feedback_label or record.prediction_label}")
        st.write(record.feedback_comment or "Sin comentario adicional.")
        if record.status == "published":
            st.info("Resumen publicado. No se sobrescriben informes ya publicados.")
            st.write(record.patient_summary)
            st.write(record.follow_up)
        elif not record.owner_id:
            st.info("Este estudio no tiene una cuenta paciente vinculada. Administración puede vincularla tras comprobar su identidad.")
        elif str(record.reviewed_by) != user["id"]:
            st.info("Solo el profesional que revisó este estudio puede publicar su resumen.")
        else:
            st.markdown("#### Resumen para la paciente")
            st.caption("Escribe en lenguaje claro. No copies probabilidades, siglas sin explicación ni hallazgos que no has observado.")
            with st.form(f"publish_{record_id}"):
                summary = st.text_area("Qué muestra el estudio", max_chars=1200, height=160)
                follow_up = st.text_area("Próximos pasos indicados por ti", max_chars=600, height=100,
                                         help="Un control anual o a seis meses solo debe indicarse cuando corresponde clínicamente a esta persona.")
                confirm = st.checkbox("Autorizo compartir este resumen y seguimiento con la cuenta paciente vinculada.")
                publish = st.form_submit_button("Publicar para la paciente", type="primary")
            if publish:
                if not confirm:
                    st.error("Confirma la publicación antes de continuar.")
                else:
                    try:
                        publish_summary(user, record_id, summary, follow_up)
                        st.rerun()
                    except (ValueError, PermissionError) as exc:
                        st.error(str(exc))
                    except Exception:
                        st.error("No se pudo publicar. Comprueba el estado antes de volver a intentarlo.")
