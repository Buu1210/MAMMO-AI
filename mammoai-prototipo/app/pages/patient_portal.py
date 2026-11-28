from __future__ import annotations

import sys
import uuid
import hashlib
from html import escape
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import streamlit as st
import app_utils as au
from src.clinical_workflow import patient_pdf, patient_result, record_download, submit_study, visible_records, require_user
from src.database import AnalysisRecord, SessionLocal, User
from src.viewer import decode_upload, window_image

st.set_page_config(page_title="MammoAI · Tu estudio", page_icon=":material/favorite:", layout="wide")
au.inject_css()
au.navigation()
st.markdown('''<section class="clinical-hero"><div class="clinical-eyebrow">UN ESPACIO PARA TI</div>
<h1>Tu estudio, explicado<br>con <em>claridad.</em></h1>
<p>No tienes que entenderlo todo de inmediato. Aquí puedes enviar tu estudio, aprender y consultar lo que tu profesional ha revisado para ti.</p>
<span class="clinical-badge">A tu ritmo</span><span class="clinical-badge">Con acompañamiento profesional</span></section>''', unsafe_allow_html=True)

studies, education = st.tabs(["Mi estudio", "Aprender y resolver dudas"])
with education:
    st.subheader("¿Qué es la densidad mamaria?")
    st.write("Las mamas contienen grasa y tejido glandular y fibroso. La densidad describe cuánto tejido de cada tipo se ve en la mamografía; no se puede saber por el tamaño ni al tocarlas.")
    choice = st.select_slider("Explora los cuatro tipos de densidad", options=["A · Principalmente grasa", "B · Algo de tejido fibroglandular", "C · Heterogéneamente densa", "D · Extremadamente densa"])
    descriptions = {
        "A": "Predomina el tejido graso, que suele facilitar la lectura de la mamografía.",
        "B": "Hay algunas áreas de tejido fibroso y glandular entre el tejido graso.",
        "C": "Hay más tejido denso. Algunas alteraciones pueden resultar más difíciles de distinguir en una mamografía.",
        "D": "Predomina el tejido denso, lo que puede dificultar la lectura. El equipo médico valora tu contexto y tus antecedentes."
    }
    st.info(descriptions[choice[0]])
    st.write("En mamas densas (tipos C y D), el equipo puede valorar una ecografía u otra prueba complementaria. No todas las personas la necesitan; la decisión depende de tu estudio, antecedentes y valoración médica.")
    st.caption("Esta explicación es educativa. El selector no calcula ni diagnostica tu densidad.")
    for question, answer in [
        ("¿Un resultado que requiere valoración significa cáncer?", "No. Significa que el estudio debe interpretarse con más información. Contacta a tu profesional, lleva tus imágenes anteriores y sigue las indicaciones de tu informe."),
        ("¿Qué significa un hallazgo benigno?", "Es un hallazgo que el profesional considera no canceroso. Quistes y ciertas calcificaciones pueden ser ejemplos, pero MammoAI no identifica esos tipos de lesión. Solo tu informe puede decir qué se observó."),
        ("¿Cuándo debo repetir el control?", "El intervalo lo indica tu profesional. Un control rutinario puede ser anual en algunos programas; un seguimiento a seis meses se usa en situaciones concretas, no para todo hallazgo benigno. Si tienes síntomas nuevos, consulta sin esperar al control."),
        ("¿Para qué sirven los estudios anteriores?", "Ayudan a comparar cambios a lo largo del tiempo. Lleva las imágenes y los informes previos a tu consulta."),
        ("¿Quién puede ver mi estudio?", "Tu cuenta accede a tus propios estudios. El equipo autorizado que lo recibe y revisa puede acceder a la información. Los archivos se almacenan en el servidor; evita subir datos de otras personas sin autorización."),
        ("¿Por qué mi resultado está pendiente?", "La imagen debe ser revisada y el resumen publicado por el profesional asignado. Una predicción de IA no se publica automáticamente como resultado médico.")]:
        with st.expander(question):
            st.write(answer)

with studies:
    user = au.login_form(("paciente",), key_prefix="patient")
    if user is not None:
        st.markdown("### Tu espacio personal")
        history_tab, upload_tab = st.tabs(["Mis estudios", "Enviar un estudio"])
        with upload_tab:
            st.write("Envía una imagen por estudio. Conserva también el archivo y el informe originales de tu centro de salud.")
            uploaded = st.file_uploader("Arrastra tu mamografía o selecciona un archivo", type=["png", "jpg", "jpeg", "tif", "tiff", "dcm", "dicom"], key="patient_upload", max_upload_size=100)
            with SessionLocal() as db:
                doctors = db.query(User).filter_by(role="medico", is_active=True).all()
                options = {str(d.id): d.full_name or d.username for d in doctors}
            if not options:
                st.info("Aún no hay profesionales habilitados para recibir estudios. Contacta a administración.")
            if uploaded and options:
                try:
                    content = uploaded.getvalue()
                    image = decode_upload(content, uploaded.name)
                    preview, form = st.columns([1, 1])
                    with preview:
                        au.private_image(au._resize_for_display(window_image(image), 500), caption="Vista previa de tu imagen")
                    with form:
                        doctor = st.selectbox("Profesional que revisará tu estudio", list(options), format_func=options.get)
                        consent = st.checkbox("Este estudio es mío y autorizo su almacenamiento y revisión por el profesional seleccionado.")
                        st.caption("La imagen puede contener datos personales. Se guardará en el servidor; no se garantiza anonimización automática.")
                        if st.button("Enviar para revisión", type="primary", disabled=not consent, icon=":material/send:"):
                            fingerprint = hashlib.sha256(content).hexdigest() + doctor
                            token = st.session_state.setdefault("patient_requests", {}).setdefault(fingerprint, uuid.uuid4().hex)
                            record_id = submit_study(content, uploaded.name, user, token, doctor_id=doctor)
                            st.success(f"Estudio #{record_id} recibido. Puedes seguir su estado en Mis estudios.")
                except ValueError as exc:
                    st.error(str(exc))
                except Exception:
                    st.error("No se pudo enviar el estudio. No vuelvas a enviarlo sin comprobar primero Mis estudios.")
        with history_tab:
            if st.button("Actualizar mis estudios", icon=":material/refresh:"):
                st.rerun()
            with SessionLocal() as db:
                current = require_user(db, user, ("paciente",))
                records = visible_records(db, current).order_by(AnalysisRecord.created_at.desc()).all()
                labels = {r.id: f"Estudio #{r.id} · {au.local_time(r.created_at)}" for r in records}
            if not labels:
                au.empty_state("Tu espacio está listo", "Todavía no has enviado un estudio. Puedes hacerlo desde la pestaña Enviar un estudio.", "favorite")
            else:
                selected = st.selectbox("Selecciona tu estudio", list(labels), format_func=labels.get)
                data = patient_result(user, selected)
                if data.get("summary"):
                    color, heading = {"Normal": ("normal", "Sin hallazgos sospechosos en la revisión"), "Benigno": ("benign", "Hallazgo benigno según la revisión"), "Maligno": ("review", "Tu estudio necesita valoración especializada")}[data["label"]]
                    st.markdown(f'<div class="clinical-result {color}"><div class="clinical-eyebrow">REVISADO Y PUBLICADO</div><h3>{heading}</h3><p>{escape(data["summary"])}</p></div>', unsafe_allow_html=True)
                    st.markdown("#### Tu siguiente paso")
                    st.write(data["follow_up"])
                    st.caption(f"Publicado por {data['author']} · {au.local_time(data['published_at'])}")
                    st.info("Un resumen no sustituye una consulta ni garantiza ausencia de enfermedad. Si notas cambios o síntomas nuevos, consulta a tu equipo de salud.")
                else:
                    heading = "Necesitamos revisar el archivo" if data["status"] == "error" else "Pendiente de revisión profesional"
                    st.markdown(f'<div class="clinical-result pending"><h3>{heading}</h3><p>Tu estudio está recibido. La interpretación de la IA no se publica automáticamente; tu profesional revisará y compartirá un resumen contigo.</p></div>', unsafe_allow_html=True)
                if st.button("Preparar resumen de una página" if data.get("summary") else "Preparar comprobante de recepción", key=f"patient_pdf_{selected}"):
                    record_download(user, selected, "patient_summary" if data.get("summary") else "receipt")
                    au.private_download("Descargar PDF", patient_pdf(data), file_name=f"mi_estudio_{selected}.pdf", mime="application/pdf", icon=":material/download:", on_click="ignore")
