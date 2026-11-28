"""
Página del Tutor de IA — simulación gamificada (Streamlit).

Flujo conforme al repositorio MAMMO-AI: el sistema abre una
``sesion_simulacion``, presenta ``escenario``s con imágenes de
referencia (la IA sugiere normal/sospechosa), el usuario decide y
justifica, se registra la ``respuesta_escenario`` con puntaje y el
tutor da retroalimentación. Incluye casos donde la IA se equivoca
para fomentar un uso crítico de la herramienta.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = APP_DIR.parent
for _p in (str(PROJECT_ROOT), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import streamlit as st
from html import escape

import app_utils as au

st.set_page_config(
    page_title="MammoAI · Tutor de IA",
    page_icon="🎓",
    layout="wide",
)

au.inject_css(surface="sala")
au.navigation()
if au.login_form(("medico", "operador", "admin", "auditor"), "tutor") is None:
    st.stop()

st.markdown(
    """
    <div class="lmd-hero">
      <div class="lmd-hero-inner">
        <div class="lmd-eyebrow lmd-eyebrow-hero">MAMMOAI · SIMULACIÓN GAMIFICADA</div>
        <h1 class="lmd-hero-title">Tutor de IA</h1>
        <p class="lmd-hero-sub">Practica la lectura de mamografías con casos de
        referencia. La IA te sugiere una clasificación; tú decides. Al final
        verás tu desempeño y en qué casos la IA se equivocó.</p>
        <div class="lmd-hero-tags">
          <span class="lmd-tag">Casos con etiqueta real</span>
          <span class="lmd-tag">Puntaje por caso</span>
          <span class="lmd-tag">Casos donde la IA falla</span>
        </div>
      </div>
    </div>
    """,
    unsafe_allow_html=True,
)

au.render_disclaimer()

with st.expander("Cómo leer los aciertos de la IA en el tutor", icon=":material/info:"):
    st.markdown(
        "- La sugerencia del tutor es una **tarea binaria**: *normal* frente a *sospechosa* "
        "(sospechosa = benigno o maligno). Su porcentaje de aciertos **no es** la exactitud del "
        "clasificador de 3 clases ni su sensibilidad para Maligno.\n"
        "- El rendimiento del modelo se mide aparte, en la partición de prueba, con las métricas "
        "de evaluación (`outputs/evaluation/metrics.json`).\n"
        "- Las imágenes de práctica vienen de la partición de **validación**. La partición de prueba "
        "no se muestra aquí, para que siga siendo una medición independiente."
    )

from src import repository  # noqa: E402

CASOS_POR_SESION = {1: 2, 2: 2, 3: 1}  # dificultad: cantidad

CLASE_FILL = {
    "normal": "#7FB387",
    "sospechosa": "#E5534B",
}
CLASE_TXT = {"normal": "NORMAL", "sospechosa": "SOSPECHOSA"}


def _chip_sugerencia(prediccion: str) -> str:
    color = CLASE_FILL.get(prediccion, "#93A3B3")
    return (
        f'<span class="lmd-tag" style="background:{color};color:#0b1220;'
        f'font-weight:700;">IA SUGIERE: {CLASE_TXT[prediccion]}</span>'
    )


# ---------------------------------------------------------------------- #
#  Sin escenarios: instrucciones para generarlos
# ---------------------------------------------------------------------- #
total_escenarios = repository.total_escenarios_activos()
if total_escenarios == 0:
    st.info(
        "Aún no hay escenarios de práctica. Ejecuta primero:\n\n"
        "```\n"
        ".venv/Scripts/python.exe scripts/seed_repo_db.py\n"
        ".venv/Scripts/python.exe scripts/build_tutor_scenarios.py\n"
        "```",
        icon=":material/school:",
    )
    st.stop()

# ---------------------------------------------------------------------- #
#  Inicio de sesión de práctica
# ---------------------------------------------------------------------- #
if st.session_state.get("tutor_sesion") is None:
    st.markdown(
        """
        <div class="lmd-panel-head">
          <div class="lmd-eyebrow">Práctica</div>
          <h3>Iniciar una sesión de simulación</h3>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        f"Hay **{total_escenarios}** escenarios disponibles. Cada sesión "
        f"presenta {sum(CASOS_POR_SESION.values())} casos: 2 fáciles, "
        "2 intermedios y 1 difícil (un caso donde la IA se equivoca)."
    )
    iniciar = st.button(
        "Iniciar sesión de práctica",
        type="primary",
        icon=":material/play_circle:",
    )
    if iniciar:
        user = st.session_state.get("mammoai_user")
        st.session_state["tutor_sesion"] = repository.crear_sesion_simulacion(user)
        orden = repository.listar_escenarios_activos(
            por_dificultad=dict(CASOS_POR_SESION)
        )
        if not orden:
            orden = repository.listar_escenarios_activos(
                limit=sum(CASOS_POR_SESION.values())
            )
        st.session_state["tutor_orden"] = [e["id_escenario"] for e in orden]
        st.session_state["tutor_idx"] = 0
        st.session_state["tutor_inicio_caso"] = time.time()
        st.session_state["tutor_resultado"] = None
        st.session_state["tutor_final"] = False
        st.rerun()
    st.stop()

# ---------------------------------------------------------------------- #
#  Resumen final de la sesión
# ---------------------------------------------------------------------- #
if st.session_state.get("tutor_final"):
    id_sesion = st.session_state["tutor_sesion"]
    filas = repository.desempeno_tutor(id_sesion)
    correctas = sum(1 for f in filas if f["decision_correcta"])
    ia_fallo = [f for f in filas if f["ia_se_equivoco"]]
    seguido_fallo = [f for f in ia_fallo if f["siguio_a_la_ia"]]
    puntaje_total = sum(f["puntaje_obtenido"] for f in filas)
    puntaje_max = sum(f["dificultad"] * 0 + 10 for f in filas) or 1

    st.markdown(
        """
        <div class="lmd-panel-head">
          <div class="lmd-eyebrow">Sesión finalizada</div>
          <h3>Resumen de desempeño</h3>
        </div>
        """,
        unsafe_allow_html=True,
    )
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Aciertos", f"{correctas}/{len(filas)}")
    m2.metric("Puntaje", f"{puntaje_total}/{10 * len(filas)}")
    m3.metric("Casos donde la IA falló", str(len(ia_fallo)))
    m4.metric("Seguiste a la IA en su fallo", str(len(seguido_fallo)))

    if seguido_fallo:
        st.warning(
            f"En {len(seguido_fallo)} caso(s) la IA se equivocó y tu decisión "
            "coincidió con la de ella. Recuerda: la IA es un apoyo, no un "
            "sustituto de tu criterio clínico.",
            icon=":material/psychology_alt:",
        )
    else:
        st.success(
            "No seguiste a la IA en ningún caso donde ella fallara. "
            "Buen uso crítico de la herramienta.",
            icon=":material/verified:",
        )

    tabla = [
        {
            "Caso": f["titulo"],
            "Tu decisión": f["decision_usuario"],
            "Etiqueta real": f["etiqueta_real"],
            "La IA dijo": f["prediccion_mostrada"],
            "Correcta": "✅" if f["decision_correcta"] else "❌",
            "La IA se equivocó": "⚠️" if f["ia_se_equivoco"] else "—",
            "Puntaje": f["puntaje_obtenido"],
            "Tiempo (s)": f["tiempo_respuesta_s"],
        }
        for f in filas
    ]
    st.dataframe(tabla, use_container_width=True, hide_index=True)

    if st.button(
        "Nueva sesión de práctica",
        type="primary",
        icon=":material/replay:",
    ):
        for clave in (
            "tutor_sesion", "tutor_orden", "tutor_idx",
            "tutor_inicio_caso", "tutor_resultado", "tutor_final",
        ):
            st.session_state.pop(clave, None)
        st.rerun()
    st.stop()

# ---------------------------------------------------------------------- #
#  Caso actual
# ---------------------------------------------------------------------- #
orden = st.session_state.get("tutor_orden", [])
idx = st.session_state.get("tutor_idx", 0)
id_sesion = st.session_state["tutor_sesion"]

if not orden or idx >= len(orden):
    st.session_state["tutor_final"] = True
    repository.finalizar_sesion_simulacion(id_sesion)
    st.rerun()

id_escenario = orden[idx]
escenarios = repository.listar_escenarios_activos()
escenario = next((e for e in escenarios if e["id_escenario"] == id_escenario), None)
if escenario is None:
    st.error("No se pudo cargar el escenario. Inicia una nueva sesión.")
    st.stop()

progreso = f"Caso {idx + 1} de {len(orden)}"
st.progress((idx + 1) / len(orden), text=progreso)

st.markdown(
    f"""
    <div class="lmd-panel-head">
      <div class="lmd-eyebrow">Nivel {escenario['dificultad']} · Puntaje máx. {escenario['puntaje_maximo']}</div>
      <h3>{escape(str(escenario['titulo']))}</h3>
    </div>
    """,
    unsafe_allow_html=True,
)

col_imagen, col_form = st.columns([3, 2])

with col_imagen:
    ruta_img = repository.resolve_ruta_archivo(escenario["ruta_archivo"])
    try:
        rgb = au.read_image_as_rgb(ruta_img)
        st.image(
            au._resize_for_display(rgb),
            caption=f"Imagen de referencia · {ruta_img.name}",
            width="stretch",
        )
    except Exception as exc:
        st.error(f"No se pudo cargar la imagen de referencia: {exc}")

with col_form:
    st.markdown(
        _chip_sugerencia(escenario["prediccion_mostrada"]),
        unsafe_allow_html=True,
    )
    st.markdown(escenario["descripcion"])
    decision = st.radio(
        "Tu decisión",
        ["Normal", "Sospechosa"],
        index=None,
        key=f"tutor_dec_{id_escenario}",
        horizontal=True,
    )
    justificacion = st.text_area(
        "Justificación (opcional)",
        key=f"tutor_just_{id_escenario}",
        placeholder="¿Qué observaste en la imagen que sustenta tu decisión?",
    )
    enviar = st.button(
        "Enviar decisión",
        type="primary",
        width="stretch",
        icon=":material/send:",
        key=f"tutor_btn_{id_escenario}",
    )
    if enviar:
        if decision is None:
            st.error("Selecciona Normal o Sospechosa antes de enviar.")
            st.stop()
        tiempo_s = max(1, int(time.time() - st.session_state["tutor_inicio_caso"]))
        resultado = repository.responder_escenario(
            id_sesion=id_sesion,
            id_escenario=id_escenario,
            decision_usuario="normal" if decision == "Normal" else "sospechosa",
            justificacion=justificacion,
            tiempo_respuesta_s=tiempo_s,
        )
        st.session_state["tutor_resultado"] = resultado

# ---------------------------------------------------------------------- #
#  Retroalimentación del caso
# ---------------------------------------------------------------------- #
resultado = st.session_state.get("tutor_resultado")
if resultado is not None:
    if resultado["decision_correcta"]:
        st.success(
            f"Correcto: la etiqueta real es **{CLASE_TXT[resultado['etiqueta_real']]}**. "
            f"Puntaje: {resultado['puntaje_obtenido']}/{resultado['puntaje_maximo']}.",
            icon=":material/check_circle:",
        )
    else:
        st.error(
            f"Incorrecto: la etiqueta real es **{CLASE_TXT[resultado['etiqueta_real']]}**. "
            f"Puntaje: {resultado['puntaje_obtenido']}/{resultado['puntaje_maximo']}.",
            icon=":material/cancel:",
        )
    if resultado["ia_se_equivoco"]:
        st.warning(
            "La IA se equivocó en este caso. Observa por qué tu criterio "
            "clínico es indispensable y no debes seguir ciegamente la "
            "sugerencia automática.",
            icon=":material/psychology_alt:",
        )
    st.info(escenario["retroalimentacion"], icon=":material/forum:")

    if idx + 1 < len(orden):
        etiqueta = "Siguiente caso"
    else:
        etiqueta = "Finalizar sesión y ver resumen"
    if st.button(etiqueta, type="primary", icon=":material/arrow_forward:"):
        st.session_state["tutor_idx"] = idx + 1
        st.session_state["tutor_inicio_caso"] = time.time()
        st.session_state["tutor_resultado"] = None
        if idx + 1 >= len(orden):
            repository.finalizar_sesion_simulacion(id_sesion)
            st.session_state["tutor_final"] = True
        st.rerun()
