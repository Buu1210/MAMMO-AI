from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import pandas as pd
import plotly.express as px
import streamlit as st
import app_utils as au
import plotly_theme as pt
from src.database import AnalysisRecord, SessionLocal
from src.clinical_workflow import require_user, visible_records
from src.feedback import summarize_records

st.set_page_config(page_title="MammoAI · Actividad clínica", page_icon=":material/monitoring:", layout="wide")
au.inject_css()
au.navigation()
user = au.login_form(("admin", "medico", "operador", "auditor"), "dashboard")
if user is None:
    st.stop()
au.page_header_html("Actividad y calidad", "monitoring", "Una mirada clara a la actividad autorizada · Datos reales, denominadores visibles")
au.support_notice()
if st.button("Actualizar métricas", icon=":material/refresh:"):
    st.rerun()
with SessionLocal() as db:
    current = require_user(db, user)
    records = visible_records(db, current).filter(AnalysisRecord.is_demo.is_(False)).all()
    data = [{"id": r.id, "created_at": r.created_at, "prediction_label": r.prediction_label,
             "density": (r.density_label or "")[:5] or None, "birads": r.birads_category,
             "reviewed": bool(r.reviewed), "agreement": r.agreement, "is_demo": r.is_demo,
             "inference_ms": r.inference_ms, "model": r.model_version or "No registrado",
             "status": r.status or "Legado", "alert_flag": r.alert_flag} for r in records]
if not data:
    au.empty_state("Todavía no hay actividad en tu ámbito", "Los estudios autorizados aparecerán aquí cuando se reciban. No mostramos datos simulados como actividad real.", "monitoring")
    st.caption("Los análisis anteriores al registro por cuenta no se incluyen en estos indicadores.")
    st.stop()
frame = pd.DataFrame(data)
frame["date"] = pd.to_datetime(frame["created_at"], utc=True, errors="coerce").dt.date
filters = st.columns([2, 1.5, 1.5, 1.5])
valid_dates = frame["date"].dropna()
period = filters[0].date_input("Intervalo (UTC)", value=(valid_dates.min(), valid_dates.max())) if not valid_dates.empty else ()
models = filters[1].multiselect("Modelo", sorted(frame["model"].unique()))
labels = filters[2].multiselect("Predicción", au.CLASS_LABELS)
review = filters[3].selectbox("Revisión", ["Todas", "Pendientes", "Revisadas"])
filtered = frame.copy()
if isinstance(period, (tuple, list)) and len(period) == 2:
    filtered = filtered[filtered["date"].notna() & (filtered["date"] >= period[0]) & (filtered["date"] <= period[1])]
if models:
    filtered = filtered[filtered["model"].isin(models)]
if labels:
    filtered = filtered[filtered["prediction_label"].isin(labels)]
if review != "Todas":
    filtered = filtered[filtered["reviewed"] == (review == "Revisadas")]
stats = summarize_records(filtered.where(pd.notna(filtered), None).to_dict("records"))
columns = st.columns(4)
columns[0].metric("Análisis completados", stats["completed"], help="Predicciones reales en la población filtrada; no diagnósticos confirmados.")
columns[1].metric("Predicciones sospechosas", f"{stats['suspicion_rate']:.1%}" if stats["suspicion_rate"] is not None else "N/D",
                  help="Benigno o Maligno / análisis completados. No equivale a cáncer confirmado ni a la alerta técnica de Maligno.")
columns[2].metric("Preproceso + inferencia", f"{stats['mean_ms']:.0f} ms" if stats["mean_ms"] is not None else "N/D",
                  help=f"n={stats['timed']}. Excluye carga del modelo, CAM, PDF y persistencia; tiempos históricos faltantes no se inventan.")
columns[3].metric("Concordancia de clasificación", f"{stats['agreement_rate']:.1%}" if stats["agreement_rate"] is not None else "N/D",
                  help=f"{stats['agreed']} acuerdos / {stats['reviewed']} revisiones comparables. No es sensibilidad ni verdad histológica.")
st.caption(f"{stats['received']} recibidos · {stats['pending']} pendientes de revisión · Concordancia: {stats['agreed']}/{stats['reviewed']} · Tiempos: n={stats['timed']}. Demostraciones excluidas.")
if filtered.empty:
    au.empty_state("No hay coincidencias", "Amplía las fechas o elimina algún filtro.", "filter_alt_off")
else:
    left, right = st.columns(2, gap="large")
    with left, st.container(border=True):
        st.markdown("#### Distribución de predicciones")
        counts = filtered["prediction_label"].dropna().value_counts().rename_axis("Clase").reset_index(name="Análisis")
        if not counts.empty:
            st.plotly_chart(px.pie(counts, names="Clase", values="Análisis", color="Clase", hole=.68,
                                   color_discrete_map=pt.CLASS_COLORS, template=pt.LUMEN_LIGHT), width="stretch")
    with right, st.container(border=True):
        st.markdown("#### Evolución de la actividad")
        daily = filtered.dropna(subset=["date"]).groupby("date").size().reset_index(name="Recibidos")
        st.plotly_chart(px.area(daily, x="date", y="Recibidos", template=pt.LUMEN_LIGHT,
                                color_discrete_sequence=[pt.ACCENT_LIGHT], labels={"date": "Fecha (UTC)"}), width="stretch")
    for column, field, title, palette in zip(st.columns(2, gap="large"), ["birads", "density"],
                                             ["BI-RADS estimado por IA", "Densidad ACR estimada"], [pt.BIRADS_COLORS, pt.ACR_COLORS]):
        with column, st.container(border=True):
            st.markdown(f"#### {title}")
            counts = filtered[field].dropna().value_counts().sort_index().rename_axis("Categoría").reset_index(name="Análisis")
            if counts.empty:
                st.info("Sin datos disponibles para este gráfico.")
            else:
                fig = px.bar(counts, x="Categoría", y="Análisis", color="Categoría", color_discrete_map=palette, template=pt.LUMEN_LIGHT)
                fig.update_layout(showlegend=False)
                st.plotly_chart(fig, width="stretch")
            st.caption(f"Sin dato: {int(filtered[field].isna().sum())}. Categorías de IA, no resultados clínicos definitivos.")
    with st.expander("Detalle de la población filtrada"):
        st.dataframe(filtered[["id", "date", "prediction_label", "model", "status", "reviewed", "agreement", "inference_ms"]], hide_index=True, width="stretch")

with st.expander("Procedencia y límites de los indicadores"):
    st.write("La fuente es el registro SQL del análisis, vinculado por ID a la revisión médica y al esquema del repositorio. No se unen filas por nombre de archivo ni se duplican con el CSV histórico.")
    st.write("Sospechosa significa Benigno o Maligno en la clasificación binaria del repositorio. La alerta técnica (clase decidida Maligno con la regla argmax(p / umbral)) es otra regla. La concordancia compara clasificación de IA y revisión, no confirma enfermedad.")
    st.caption(f"Registros sin fecha excluidos de filtros temporales: {int(frame['date'].isna().sum())}.")
    if user["role"] in ("superadmin", "admin", "auditor"):
        try:
            legacy = au.load_history()
            st.caption(f"Historial anterior sin cuenta asociada: {len(legacy)} análisis, que no se cuentan en los indicadores ni en la concordancia.")
        except Exception:
            st.caption("No se pudo leer el historial anterior; los indicadores no cambian.")
