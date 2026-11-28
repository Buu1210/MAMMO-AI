"""
Página de comparación bilateral de mamografías (Streamlit).

Compara lado a lado la mama izquierda y la derecha y calcula métricas
de asimetría (SSIM, correlación de histogramas, Bhattacharyya, Dice,
MAE/PSNR) junto con un mapa de diferencias.
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = APP_DIR.parent
for _p in (str(PROJECT_ROOT), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cv2
import numpy as np
import streamlit as st

import app_utils as au

st.set_page_config(
    page_title="MammoAI · Comparación bilateral",
    page_icon="⚖️",
    layout="wide",
)

au.inject_css(surface="sala")
au.navigation()
if au.login_form(("medico", "operador", "admin"), "bilateral") is None:
    st.stop()

st.markdown(
    """
    <div class="lmd-hero">
      <div class="lmd-hero-inner">
        <div class="lmd-eyebrow lmd-eyebrow-hero">MAMMOAI · COMPARACIÓN BILATERAL</div>
        <h1 class="lmd-hero-title">Comparación Bilateral de Mamas</h1>
        <p class="lmd-hero-sub">Sube la misma vista (CC o MLO) de cada mama y compara la asimetría
        con SSIM, histogramas, Bhattacharyya, Dice y mapa de diferencias.
        La derecha se refleja automáticamente antes de comparar.</p>
        <div class="lmd-hero-tags">
          <span class="lmd-tag">SSIM</span>
          <span class="lmd-tag">Histogramas</span>
          <span class="lmd-tag">Dice</span>
          <span class="lmd-tag">Mapa de diferencias</span>
        </div>
      </div>
    </div>
    """,
    unsafe_allow_html=True,
)

au.render_disclaimer()

ALLOWED_TYPES = ["dcm", "dicom", "png", "jpg", "jpeg", "tiff"]

st.markdown(
    """
    <div class="lmd-panel-head">
      <div class="lmd-eyebrow">Entrada</div>
      <h3>Carga ambas mamas</h3>
    </div>
    """,
    unsafe_allow_html=True,
)

col_left, col_right = st.columns(2)

with col_left:
    left_file = col_left.file_uploader(
        "Mama izquierda",
        type=ALLOWED_TYPES,
        key="bilateral_left",
    )

with col_right:
    right_file = col_right.file_uploader(
        "Mama derecha",
        type=ALLOWED_TYPES,
        key="bilateral_right",
    )

mirror = st.checkbox(
    "Reflejar la mama derecha antes de comparar (recomendado)",
    value=True,
)

if left_file is None or right_file is None:
    st.markdown(
        """
        <div class="lmd-empty-state">
          <span class="material-symbols-rounded notranslate" translate="no">compare_arrows</span>
          <p>Sube ambas imágenes para realizar la comparación.<br>
          Usa la misma vista en las dos (CC o MLO) para una comparación válida.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.stop()

# ---------------------------------------------------------------------- #
#  Previsualización lado a lado
# ---------------------------------------------------------------------- #
left_path = au.save_upload(left_file.getvalue(), left_file.name)
right_path = au.save_upload(right_file.getvalue(), right_file.name)

st.markdown(
    """
    <div class="lmd-panel-head">
      <div class="lmd-eyebrow">Previsualización</div>
      <h3>Lado a lado</h3>
    </div>
    """,
    unsafe_allow_html=True,
)

preview_l, preview_r = st.columns(2)
with preview_l:
    au.private_image(
        au._resize_for_display(au.read_image_as_rgb(left_path)),
        caption=f"Izquierda · {left_file.name}",
        width="stretch",
    )
with preview_r:
    au.private_image(
        au._resize_for_display(au.read_image_as_rgb(right_path)),
        caption=f"Derecha · {right_file.name}",
        width="stretch",
    )

st.divider()

if not st.button(
    "Comparar asimetría",
    type="primary",
    width="stretch",
    icon=":material/compare_arrows:",
):
    st.stop()

# ---------------------------------------------------------------------- #
#  Cálculo de asimetría
# ---------------------------------------------------------------------- #
with st.spinner("Calculando métricas de asimetría..."):
    from src.bilateral_analysis import BilateralAnalyzer
    from src.config import Config

    analyzer = BilateralAnalyzer(config=Config())
    result = analyzer.compare_files(left_path, right_path, mirror=mirror)

# --- Score de asimetría -------------------------------------------------- #
score = result.asymmetry_score
st.markdown(
    """
    <div class="lmd-panel-head">
      <div class="lmd-eyebrow">Resultado</div>
      <h3>Score de asimetría</h3>
    </div>
    """,
    unsafe_allow_html=True,
)

if result.flag_review:
    st.error(f"{result.interpretation}", icon=":material/warning:")
else:
    st.success(f"{result.interpretation}", icon=":material/check_circle:")

st.markdown(
    f"""
    <div class="confidence-gauge">
        <div class="gauge-bar">
            <div class="gauge-fill" style="width: {score * 100:.1f}%;
                 background-color: var(--lmd-accent);"></div>
        </div>
        <div class="gauge-label">{score:.2f}</div>
    </div>
    """,
    unsafe_allow_html=True,
)
st.caption(
    "Score de asimetría compuesto: 45% SSIM + 25% Bhattacharyya + "
    "15% correlación de histogramas + 15% Dice de tejido."
)

# --- Métricas ------------------------------------------------------------- #
m1, m2, m3, m4, m5, m6 = st.columns(6)
m1.metric("SSIM", f"{result.ssim:.3f}")
m2.metric("Corr. histogramas", f"{result.hist_correlation:.3f}")
m3.metric("Bhattacharyya", f"{result.bhattacharyya:.3f}")
m4.metric("Dice (tejido)", f"{result.dice_tissue:.3f}")
m5.metric("MAE", f"{result.mae:.1f}")
m6.metric("PSNR (dB)", f"{result.psnr:.1f}")

# --- Mapa de diferencias ---------------------------------------------------- #
st.markdown(
    """
    <div class="lmd-panel-head">
      <div class="lmd-eyebrow">Mapa</div>
      <h3>Mapa de diferencias</h3>
    </div>
    """,
    unsafe_allow_html=True,
)
if result.difference_map is not None:
    diff_u = (result.difference_map * 255).round().astype(np.uint8)
    colored_bgr = cv2.applyColorMap(diff_u, cv2.COLORMAP_INFERNO)
    colored = cv2.cvtColor(colored_bgr, cv2.COLOR_BGR2RGB)
    au.private_image(
        colored,
        caption="Zonas brillantes = mayor diferencia entre ambas mamas",
        width="stretch",
    )

    diff_path = analyzer.save_difference_map(
        result,
        left_path.parent / f"bilateral_diff_{left_path.stem}.png",
    )
    with open(diff_path, "rb") as fh:
        au.private_download(
            "Descargar mapa de diferencias",
            data=fh.read(),
            file_name=Path(diff_path).name,
            mime="image/png",
            width="stretch",
            icon=":material/download:",
        )
    st.caption(f"Mapa guardado en: {diff_path}")

with st.expander("Detalle de métricas (JSON)"):
    st.json(result.to_dict())

au.render_disclaimer()
