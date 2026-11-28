from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import streamlit as st
import app_utils as au

st.set_page_config(page_title="MammoAI · Cuidado con claridad", page_icon=":material/favorite:", layout="wide")
au.inject_css()
au.navigation()
st.markdown('''<section class="clinical-hero">
<div class="clinical-eyebrow">MAMMOAI / TECNOLOGÍA CON SENTIDO HUMANO</div>
<h1>Más claridad.<br>Un cuidado <em>más cercano.</em></h1>
<p>Un espacio para comprender tu estudio, acompañar la lectura profesional y cuidar cada paso de la información.</p>
<span class="clinical-badge">Revisión profesional</span><span class="clinical-badge">Acceso por cuenta</span><span class="clinical-badge">IA como apoyo, siempre</span>
</section>''', unsafe_allow_html=True)

au.bootstrap()
from src.setup_inicial import needs_first_admin, needs_superadmin
if needs_superadmin() or needs_first_admin():
    with st.container(border=True):
        st.markdown("#### Configuración inicial pendiente")
        st.write("Esta instalación todavía no tiene su cuenta superadministradora y su primera cuenta de administración. "
                 "Ábrela desde Administración; necesitarás el código de instalación que está en "
                 "`config/codigo_instalacion.local.txt` en el equipo donde corre la aplicación.")
        st.page_link("pages/admin.py", label="Iniciar configuración", icon=":material/shield_person:")

st.markdown("### Un espacio para cada persona")
st.caption("Elige cómo quieres entrar. Tus permisos se verifican también dentro de cada sección.")
cards = [
    ("favorite", "Para ti", "Portal del paciente", "Comprende tu estudio a tu ritmo. Envía tu imagen, consulta el resumen revisado y prepara tu próxima consulta.", "pages/patient_portal.py", "Consultar mi estudio"),
    ("radiology", "Para profesionales", "Estación médica", "La imagen en el centro. Herramientas de lectura, explicabilidad y revisión profesional en un mismo lugar.", "pages/analysis.py", "Abrir estación médica"),
    ("admin_panel_settings", "Para administración", "Administración y auditoría", "Gestiona accesos, consulta la trazabilidad y controla la configuración del servicio con cambios registrados.", "pages/admin.py", "Gestionar el sistema"),
]
for column, (icon, eyebrow, title, body, page, action) in zip(st.columns(3, gap="large"), cards):
    with column, st.container(border=True):
        st.markdown(f'<div class="clinical-card"><span class="material-symbols-rounded notranslate" translate="no">{icon}</span><div class="clinical-eyebrow">{eyebrow}</div><h3>{title}</h3><p>{body}</p></div>', unsafe_allow_html=True)
        st.page_link(page, label=action, icon=":material/arrow_forward:", width="stretch")

st.markdown('''<div class="clinical-steps">
<div class="clinical-step"><b>01 / COMPRENDER</b><h4>Información que acompaña</h4><p>Lenguaje claro, educación sobre densidad mamaria y respuestas a las preguntas más comunes.</p></div>
<div class="clinical-step"><b>02 / REVISAR</b><h4>El criterio médico primero</h4><p>La IA propone. El profesional interpreta, revisa y decide qué comunicar a la paciente.</p></div>
<div class="clinical-step"><b>03 / CONVERSAR</b><h4>Tu siguiente paso, con contexto</h4><p>Un resumen de una página con el seguimiento indicado para llevar a tu consulta.</p></div>
</div>''', unsafe_allow_html=True)
with st.expander("¿Qué puede y qué no puede hacer MammoAI?"):
    st.write("MammoAI es una herramienta de investigación y apoyo. No sustituye la lectura de un especialista, no confirma ni descarta cáncer y no define por sí sola cuándo debes hacerte otro examen.")
    st.write("Las probabilidades, los mapas de activación y las categorías estimadas requieren interpretación profesional. Los resultados de pacientes solo se publican después de la revisión.")
st.caption("MammoAI — Tecnología de apoyo, decisiones humanas.")
