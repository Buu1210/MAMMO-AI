"""
Utilidades compartidas de la interfaz web de MammoAI.

Centraliza la resolución de rutas del proyecto, carga cacheada del
modelo con identidad verificada, inferencia,
preprocesamiento, historial de análisis y estilos CSS.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from html import escape
from loguru import logger
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np
import pandas as pd
import streamlit as st
import torch
import torch.nn.functional as F

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
for _p in (str(PROJECT_ROOT), str(APP_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.config import Config  # noqa: E402
from src.preprocessing import dicom_to_png, preprocess_image  # noqa: E402

CLASS_LABELS = ["Normal", "Benigno", "Maligno"]
DENSITY_LABELS = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]
DICOM_EXTENSIONS = {".dcm", ".dicom"}
HISTORY_PATH = PROJECT_ROOT / "data" / "analysis_history.csv"
HISTORY_COLUMNS = [
    "timestamp", "filename", "prediction", "confidence",
    "density", "birads", "risk_score", "is_demo",
]

DISCLAIMER = (
    "MammoAI es una herramienta académica de apoyo: sus resultados son **preliminares**, "
    "**no son un diagnóstico médico** y no recomiendan conductas. Siempre los revisa y "
    "decide un profesional de la salud."
)


# ====================================================================== #
#  Estilos y avisos
# ====================================================================== #

def inject_css(surface: str = "papel") -> None:
    """
    Inyecta el CSS de Lumen Digital en la página actual.

    Args:
        surface: ``"papel"`` (claro editorial, por defecto) o ``"sala"``
            (visor oscuro). ``"sala"`` inyecta además ``sala.css`` DESPUÉS
            del CSS base, de modo que solo se redefinen las variables de
            diseño y ninguna regla de una superficie contamina a la otra.
    """
    css_dir = APP_DIR / "static" / "css"
    base_css = (css_dir / "custom.css").read_text(encoding="utf-8")
    if surface == "sala":
        sala_path = css_dir / "sala.css"
        if sala_path.exists():
            base_css += "\n" + sala_path.read_text(encoding="utf-8")
    base_css += "\n" + (css_dir / "clinical.css").read_text(encoding="utf-8")
    st.markdown(
        f"<style>{base_css}</style>",
        unsafe_allow_html=True,
    )


COLOMBIA_TZ = timezone(timedelta(hours=-5), "COT")  # Colombia no usa horario de verano

STATUS_LABELS = {
    "pending": "Pendiente", "processing": "En análisis", "processed": "Analizado",
    "published": "Publicado", "error": "Con error", None: "Histórico", "": "Histórico",
}


def local_time(value: Any) -> str:
    """Fecha y hora en hora de Colombia (las marcas se guardan en UTC)."""
    if not value:
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value[:16]
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(COLOMBIA_TZ).strftime("%Y-%m-%d %H:%M") + " (hora Colombia)"


def status_label(status: Optional[str]) -> str:
    return STATUS_LABELS.get(status, status or "Histórico")


def md_literal(text: str) -> str:
    """Escapa caracteres de Markdown para mostrar un texto tal cual (p. ej. ``paciente_prueba``)."""
    return "".join("\\" + ch if ch in "\\`*_{}[]()#+-.!|<>~" else ch for ch in str(text))


def render_disclaimer() -> None:
    """Muestra el aviso médico de la herramienta."""
    st.warning(DISCLAIMER)


def render_demo_banner() -> None:
    """Muestra el banner de modo demo."""
    st.markdown(
        '<div class="demo-banner">'
        '<span class="material-symbols-rounded notranslate" translate="no">settings</span>'
        "MODO DEMO — No se encontró models/best_model_1024_scratch.pth. "
        "Los resultados mostrados son simulados.</div>",
        unsafe_allow_html=True,
    )


def page_header_html(title: str, icon_ligature: str, subtitle: str) -> None:
    """
    Encabezado de página con icono Material (ligadura) y subtítulo.

    El icono se renderiza con la fuente Material Symbols que Streamlit
    carga al usar componentes con ``icon=":material/..."`` en la misma
    página (p. ej. ``st.page_link`` o ``st.download_button``).
    """
    st.markdown(
        f"""
        <div class="app-header">
            <h1><span class="header-icon notranslate" translate="no">{icon_ligature}</span>{title}</h1>
            <p>{subtitle}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


SUPPORT_NOTICE = (
    "MammoAI es una herramienta académica de apoyo: sus resultados son preliminares, no son un "
    "diagnóstico médico y no recomiendan conductas. Siempre los revisa y decide un profesional de la salud."
)


def support_notice() -> None:
    """Aviso visible de herramienta de apoyo (requisito 7.1)."""
    st.caption(f":material/info: {SUPPORT_NOTICE}")


def binary_result_html(label: str, confidence: float) -> str:
    """Bloque de clasificación preliminar normal / sospechosa con confianza (requisito 2.1)."""
    # Pensado para la estación médica (tema oscuro "sala"): colores con contraste AA sobre #1b2328.
    suspicious = label == "Sospechosa"
    color = "#FF8A80" if suspicious else "#81C784"
    return (
        f'<div class="binary-result" style="border-left:6px solid {color};padding:10px 14px;'
        f'margin:4px 0 12px;border-radius:6px;background:#1b2328;color:#E6EDF0">'
        f'<div style="font-size:.78rem;letter-spacing:.04em;text-transform:uppercase;color:#B8C4C9">'
        f'Clasificación preliminar de la IA</div>'
        f'<div style="font-size:1.35rem;font-weight:700;color:{color}">{escape(label)}</div>'
        f'<div style="font-size:.9rem;color:#E6EDF0">Confianza: <b>{float(confidence):.1%}</b></div>'
        f'<div style="font-size:.8rem;color:#B8C4C9">Resultado preliminar: debe revisarlo un profesional</div></div>'
    )


def probability_bar_html(
    label: str,
    prob: float,
    fill_color: str,
    predicted: bool = False,
) -> str:
    """
    Barra HTML de probabilidad de una clase (accesible por contraste).

    El texto nunca se superpone al relleno: la etiqueta y el porcentaje
    van sobre la superficie, y el relleno es un elemento gráfico que
    cumple el contraste 3:1 de WCAG 1.4.11 contra la pista.
    """
    pct = min(max(float(prob), 0.0), 1.0) * 100.0
    row_class = "lmd-prob-row is-predicted" if predicted else "lmd-prob-row"
    return (
        f'<div class="{row_class}">'
        f'<span class="lmd-prob-label">{label}</span>'
        f'<div class="lmd-prob-track">'
        f'<div class="lmd-prob-fill" style="width: {pct:.1f}%; '
        f'background-color: {fill_color};"></div>'
        f'</div>'
        f'<span class="lmd-prob-value">{float(prob):.1%}</span>'
        f'</div>'
    )


# Colores de la tarjeta BI-RADS que vienen del backend
# (src/report_generator.py). Mapa de contraste verificado WCAG:
# rellenos claros → tinta oscura; rojos profundos → texto blanco;
# el rojo intermedio lleva velo oscuro para alcanzar 4.5:1.
_BIRADS_DARK_TEXT = {"#FFC107", "#4CAF50", "#8BC34A", "#FF9800"}
_BIRADS_WHITE_TEXT = {"#B71C1C"}
_BIRADS_WHITE_OVERLAY = {"#F44336"}


def birads_card_html(category: str, title: str, color: str) -> str:
    """Tarjeta BI-RADS con el color del backend y texto legible según su luminancia."""
    key = (color or "").strip().upper()
    if key in _BIRADS_WHITE_OVERLAY:
        mode = "birads-on-dark birads-on-dark-overlay"
    elif key in _BIRADS_WHITE_TEXT:
        mode = "birads-on-dark"
    else:
        mode = "birads-on-light"
    return (
        f'<div class="birads-card {mode}" style="background-color: {color};">'
        f'<div class="birads-category">{category}</div>'
        f'<div class="birads-title">{title}</div>'
        f'</div>'
    )


# ====================================================================== #
#  Modelo e inferencia
# ====================================================================== #

def load_model() -> Tuple[Optional[torch.nn.Module], torch.device, bool]:
    from src.serving import get_state
    state = get_state()
    return state["model"], state["device"], False


def preprocess_for_model(path: Path) -> torch.Tensor:
    """Preprocesa una imagen y devuelve el tensor ``(1, C, H, W)`` listo para el modelo."""
    from src.serving import descriptor, input_tensor
    return input_tensor(path, descriptor())


def run_inference(model: torch.nn.Module, path: Path) -> Dict[str, Any]:
    """
    Ejecuta la inferencia del modelo sobre una imagen.

    Returns:
        Diccionario con predicción, confianza, probabilidades por clase
        y densidad mamaria.
    """
    from src.serving import decide, descriptor, input_tensor, predict
    desc = descriptor()
    device = next(model.parameters()).device
    tensor = input_tensor(path, desc).to(device)
    model.eval()
    probs, density_probs = predict(model, tensor, desc)
    pred = decide(probs, desc)
    density = int(np.argmax(density_probs))

    return {
        "prediction": pred,
        "prediction_label": CLASS_LABELS[pred],
        "confidence": float(probs[pred]),
        "class_probabilities": {
            CLASS_LABELS[i]: float(probs[i]) for i in range(len(CLASS_LABELS))
        },
        "density": density,
        "density_label": DENSITY_LABELS[density],
        "is_demo": False,
    }


def demo_prediction() -> Dict[str, Any]:
    """Genera una predicción simulada (modo demo)."""
    rng = np.random.default_rng()
    pred = int(rng.choice([0, 1, 2], p=[0.55, 0.30, 0.15]))
    conf = float(rng.uniform(0.60, 0.97))
    others = rng.dirichlet(np.ones(2)) * (1.0 - conf)
    probs = [0.0, 0.0, 0.0]
    probs[pred] = conf
    j = 0
    for i in range(3):
        if i != pred:
            probs[i] = float(others[j])
            j += 1
    density = int(rng.choice([0, 1, 2, 3], p=[0.15, 0.45, 0.30, 0.10]))
    return {
        "prediction": pred,
        "prediction_label": CLASS_LABELS[pred],
        "confidence": conf,
        "class_probabilities": {CLASS_LABELS[i]: probs[i] for i in range(3)},
        "density": density,
        "density_label": DENSITY_LABELS[density],
        "is_demo": True,
    }


# ====================================================================== #
#  BI-RADS y riesgo
# ====================================================================== #

def assign_birads(prediction: int, confidence: float, cfg: Optional[Config] = None) -> str:
    """
    Asigna la categoría BI-RADS según la predicción y la confianza.

    Usa los umbrales definidos en ``config/config.yaml`` (sección birads).
    """
    cfg = cfg or Config()
    thresholds = cfg.birads_cfg.get("thresholds", {}) or {}

    if prediction == 0:
        t1 = thresholds.get("birads_1", {}).get("min_confidence", 0.90)
        return "BI-RADS 1" if confidence >= t1 else "BI-RADS 0"
    if prediction == 1:
        t2 = thresholds.get("birads_2", {}).get("min_confidence", 0.80)
        t3 = thresholds.get("birads_3", {}).get("min_confidence", 0.50)
        if confidence >= t2:
            return "BI-RADS 2"
        if confidence >= t3:
            return "BI-RADS 3"
        return "BI-RADS 0"
    if prediction == 2:
        t5 = thresholds.get("birads_5", {}).get("min_confidence", 0.75)
        t4 = thresholds.get("birads_4", {}).get("min_confidence", 0.50)
        if confidence >= t5:
            return "BI-RADS 5"
        if confidence >= t4:
            return "BI-RADS 4"
        return "BI-RADS 0"
    return "BI-RADS 0"


def compute_risk_score(class_probabilities: Dict[str, float], density: int) -> float:
    """
    Calcula el score de riesgo compuesto ``[0, 1]``.

    Pondera la probabilidad de malignidad (70%) y la densidad mamaria
    (30%, factor de riesgo reconocido).
    """
    p_maligno = float(class_probabilities.get("Maligno", 0.0))
    density_factor = float(density) / 3.0
    return float(np.clip(0.70 * p_maligno + 0.30 * density_factor, 0.0, 1.0))


# ====================================================================== #
#  Imágenes
# ====================================================================== #

def read_image_as_rgb(path: Path) -> np.ndarray:
    """Carga una imagen (DICOM o estándar) como RGB ``uint8`` (H, W, 3)."""
    p = Path(path)
    if p.suffix.lower() in DICOM_EXTENSIONS:
        gray = dicom_to_png(p)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
    img = cv2.imread(str(p), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"No se pudo leer la imagen: {p}")
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def save_rgb_image(path: Path, rgb: np.ndarray) -> str:
    """Guarda una imagen RGB ``uint8`` (seguro ante rutas no-ASCII)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    bgr = cv2.cvtColor(np.asarray(rgb, dtype=np.uint8), cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(p.suffix or ".png", bgr)
    if not ok:
        raise IOError(f"No se pudo codificar la imagen: {p}")
    buf.tofile(str(p))
    return str(p.resolve())


def save_upload(file_bytes: bytes, filename: str) -> Path:
    """
    Guarda un archivo subido de forma determinista en ``outputs/uploads``.

    El nombre se deriva del hash MD5 del contenido, por lo que re-subir
    el mismo archivo no duplica entradas en disco.
    """
    from src.clinical_workflow import storage_root
    from src.viewer import decode_upload
    decode_upload(file_bytes, filename)
    identity = st.session_state.get("mammoai_user")
    if not identity:
        raise PermissionError("Inicia sesión antes de guardar un estudio.")
    session_id = st.session_state.setdefault("upload_session", uuid.uuid4().hex)
    uploads_dir = storage_root() / str(uuid.UUID(identity["id"])) / session_id
    uploads_dir.mkdir(parents=True, exist_ok=True)
    dest = uploads_dir / (hashlib.sha256(file_bytes).hexdigest() + Path(filename).suffix.lower())
    if not dest.exists():
        dest.write_bytes(file_bytes)
    return dest


def detect_laterality(file_bytes: Optional[bytes], filename: str = "") -> Optional[str]:
    from src.viewer import laterality_metadata

    if not file_bytes:
        return None
    side, _, _ = laterality_metadata(file_bytes, filename)
    return {"L": "Izquierda", "R": "Derecha"}.get(side)


def laterality_control(image: Any, key: str) -> str:
    options = ["N/A", "Izquierda", "Derecha"]
    detected = {"L": "Izquierda", "R": "Derecha"}.get(image.laterality)
    if image.laterality_issue:
        st.warning(image.laterality_issue)
    elif detected:
        st.caption(f"Lateralidad automática: {detected} · {image.laterality_source}")
    else:
        st.caption("Sin lateralidad fiable. El lado no se deduce de la orientación ni del nombre del archivo.")
    if key not in st.session_state:
        st.session_state[key] = st.session_state.get(f"{key}_confirmed", detected or "N/A")
    selected = st.selectbox("Lateralidad confirmada", options, key=key,
        help="Verifica el lado anatómico antes de analizar. Puedes corregir la propuesta automática; N/A significa no informada.")
    st.session_state[f"{key}_confirmed"] = selected
    if selected != (detected or "N/A"):
        st.caption(f"Corrección manual: {selected}. Se usará en el reporte sin modificar el archivo original.")
    return selected


def _resize_for_display(rgb: np.ndarray, max_width: int = 900) -> np.ndarray:
    h, w = rgb.shape[:2]
    if w <= max_width:
        return rgb
    scale = max_width / w
    return cv2.resize(rgb, (max_width, int(h * scale)), interpolation=cv2.INTER_AREA)


# ====================================================================== #
#  Historial de análisis
# ====================================================================== #

def save_history_entry(entry: Dict[str, Any]) -> None:
    """Añade una fila al historial CSV de análisis."""
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    row = {col: entry.get(col, "") for col in HISTORY_COLUMNS}
    df = pd.DataFrame([row])
    df.to_csv(HISTORY_PATH, mode="a", header=not HISTORY_PATH.exists(), index=False)


def load_history() -> pd.DataFrame:
    """Carga el historial de análisis como DataFrame (vacío si no existe)."""
    if not HISTORY_PATH.exists():
        return pd.DataFrame(columns=HISTORY_COLUMNS)
    return pd.read_csv(HISTORY_PATH)


def demo_history_dataframe(n: int = 120) -> pd.DataFrame:
    """Genera un historial sintético para demostrar el dashboard."""
    rng = np.random.default_rng(42)
    end = datetime.now()
    dates = [end - timedelta(days=int(d)) for d in rng.integers(0, 90, n)]
    dates.sort()
    predictions = rng.choice(CLASS_LABELS, size=n, p=[0.55, 0.30, 0.15])
    densities = rng.choice(DENSITY_LABELS, size=n, p=[0.15, 0.45, 0.30, 0.10])

    def birads_for(pred: str, conf: float) -> str:
        if pred == "Normal":
            return "BI-RADS 1" if conf >= 0.90 else "BI-RADS 0"
        if pred == "Benigno":
            return "BI-RADS 2" if conf >= 0.80 else "BI-RADS 3"
        return "BI-RADS 5" if conf >= 0.75 else "BI-RADS 4"

    confidences = np.round(rng.uniform(0.55, 0.98, n), 3)
    return pd.DataFrame({
        "timestamp": [d.strftime("%Y-%m-%d %H:%M:%S") for d in dates],
        "filename": [f"demo_mamografia_{i:03d}.dcm" for i in range(n)],
        "prediction": predictions,
        "confidence": confidences,
        "density": densities,
        "birads": [birads_for(p, c) for p, c in zip(predictions, confidences)],
        "risk_score": np.round(rng.uniform(0.05, 0.95, n), 3),
        "is_demo": [1] * n,
    })


# ====================================================================== #
#  Análisis completo vinculado a un estudio autorizado
# ====================================================================== #

def save_report_data(folder: Path, report: Any) -> None:
    """Guarda los datos del pre-reporte (sin imágenes base64) para generar el PDF después."""
    import dataclasses
    data = {k: v for k, v in dataclasses.asdict(report).items() if not k.endswith("_b64")}
    (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def perform_analysis(
    file_bytes: bytes,
    filename: str,
    laterality: str,
    patient_age: int,
    record_id: Optional[int] = None,
    identity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    from src.clinical_workflow import analysis_job
    identity = identity or st.session_state.get("mammoai_user")
    if identity is None or record_id is None:
        raise PermissionError("Registra y autoriza el estudio antes de analizarlo.")
    with analysis_job(identity, record_id, hashlib.sha256(file_bytes).hexdigest()) as image_path:
        return _run_analysis(file_bytes, filename, laterality, patient_age, record_id, identity, image_path)


def _run_analysis(file_bytes: bytes, filename: str, laterality: str, patient_age: int,
                  record_id: int, identity: Dict[str, Any], image_path: Path) -> Dict[str, Any]:
    from src.clinical_workflow import persist_analysis
    from src.serving import LOCK, decide, get_state, input_tensor, is_alert, predict
    from src.viewer import decode_upload, window_image, blend_cam
    from src.gradcam import GradCAMVisualizer
    from src.report_generator import ReportGenerator, binary_summary
    start = time.perf_counter()
    viewer = decode_upload(file_bytes, filename)
    original = window_image(viewer)
    cam = None
    cam_error = False
    with LOCK:
        state = get_state()
        desc = state["descriptor"]
        model = state["model"]
        t0 = time.perf_counter()
        tensor = input_tensor(image_path, desc).to(state["device"])
        probs, density_probs = predict(model, tensor, desc)
        inference_ms = (time.perf_counter() - t0) * 1000
        pred, density = decide(probs, desc), int(density_probs.argmax())
        result = {"prediction": pred, "prediction_label": CLASS_LABELS[pred], "confidence": float(probs[pred]),
                  "class_probabilities": dict(zip(CLASS_LABELS, map(float, probs))), "density": density,
                  "density_label": DENSITY_LABELS[density], "is_demo": False,
                  "alert": is_alert(probs, pred, desc), "decision_rule": desc.get("decision_rule"),
                  "tta": bool(desc.get("tta"))}
        # Requisito 2.1: clasificación preliminar normal / sospechosa con su confianza.
        result["binary_label"], result["binary_confidence"] = binary_summary(
            result["class_probabilities"], result["prediction_label"])
        visualizer = None
        try:
            visualizer = GradCAMVisualizer(model, config=Config())
            cam = visualizer.generate_from_tensor(tensor, pred, original.shape[:2])
        except Exception:
            logger.exception("Grad-CAM no disponible para el análisis {}", record_id)
            cam_error = True
        finally:
            if visualizer is not None:
                visualizer.remove_hooks()
    overlay = blend_cam(original, cam, 0.4)
    folder = image_path.parent
    overlay_path = save_rgb_image(folder / "overlay.png", overlay) if cam is not None else None
    cam_path = str(folder / "cam.npy") if cam is not None else None
    if cam_path:
        np.save(cam_path, cam, allow_pickle=False)
    original_path = save_rgb_image(folder / "preview.png", original)
    birads = assign_birads(pred, result["confidence"])
    risk = compute_risk_score(result["class_probabilities"], density)
    generator = ReportGenerator()
    report = generator.generate_report(prediction=pred, confidence=result["confidence"], density=density,
        risk_score=risk, heatmap_path=overlay_path, original_image_path=original_path, overlay_path=overlay_path,
        patient_age=patient_age if patient_age and patient_age > 0 else None,
        laterality=laterality, class_probabilities=result["class_probabilities"], is_demo=False)
    # Requisito 4.1: el PDF se genera bajo demanda (botón o API), fuera del tiempo
    # de respuesta. Aquí solo se guardan los datos del pre-reporte.
    pdf_path = folder / "medical_report.pdf"
    save_report_data(folder, report)
    analysis = {"result": result, "birads": birads, "risk": risk, "image_path": str(image_path),
        "overlay_path": overlay_path, "overlay_display": _resize_for_display(overlay), "cam": cam, "cam_path": cam_path,
        "viewer": viewer, "cam_error": cam_error, "report_id": report.report_id,
        "pdf_saved_path": str(pdf_path), "report": report, "is_demo": False, "analysis_id": record_id,
        "model_version": desc["name"], "model_hash": desc["sha256"], "threshold": desc["threshold"],
        "inference_ms": inference_ms, "total_ms": (time.perf_counter() - start) * 1000,
        "laterality": laterality, "laterality_detected": {"L": "Izquierda", "R": "Derecha"}.get(viewer.laterality),
        "laterality_source": viewer.laterality_source, "laterality_issue": viewer.laterality_issue}
    persist_analysis(identity, record_id, analysis)
    return analysis


# ---------------------------------------------------------------------- #
#  Acceso autenticado (panel admin y revisión radiológica)
# ---------------------------------------------------------------------- #

def login_form(required_roles=("admin",), key_prefix="login") -> Optional[Dict[str, Any]]:
    """
    Formulario de acceso con MFA (TOTP) para páginas restringidas.

    Args:
        required_roles: Roles autorizados a entrar en la página.
        key_prefix: Prefijo de claves de los widgets del formulario.

    Returns:
        Diccionario del usuario autenticado, o ``None`` si aún no hay
        sesión válida (la página debe llamar a ``st.stop()``).
    """
    bootstrap()
    from src.setup_inicial import needs_first_admin, needs_superadmin
    if needs_superadmin():
        setup_superadmin_form()
        return None
    session_user = st.session_state.get("mammoai_user")
    if session_user:
        from src.clinical_workflow import require_user
        from src.database import SessionLocal, role_allowed
        try:
            if time.time() - st.session_state.get("authenticated_at", 0) > 8 * 3600:
                raise PermissionError("La sesión ha expirado.")
            with SessionLocal() as db:
                current = require_user(db, session_user)
                st.session_state["mammoai_user"] = current.to_dict()
            if current.role == "superadmin" and needs_first_admin():
                setup_first_admin_form(current.to_dict())
                return None
            with SessionLocal() as db:
                current = require_user(db, session_user)
                if not role_allowed(current.role, required_roles):
                    st.error("Esta cuenta no tiene acceso a esta sección.")
                    logout_button("denied")
                    return None
                if st.session_state.pop("setup_done", False):
                    st.success("Configuración inicial completa. Ya puedes crear médicos, operadores, auditores y "
                               "pacientes desde Administración → Usuarios y accesos.", icon=":material/task_alt:")
                return current.to_dict()
        except PermissionError:
            clear_session()
            st.warning("Tu sesión terminó. Inicia sesión de nuevo.")

    patient = tuple(required_roles) == ("paciente",)
    if patient:
        head = ("favorite", "TU CUENTA", "Entra para ver tu estudio",
                "Usa el usuario y la contraseña de tu cuenta. Aquí verás tus estudios y lo que tu profesional revisó para ti.")
    else:
        head = ("lock", "MAMMOAI · ACCESO PROFESIONAL", "Acceso restringido",
                "Ingresa tus credenciales. Si tu cuenta tiene verificación en dos pasos, escribe el código de tu app autenticadora.")
    st.markdown(
        f"""
        <div class="lmd-login-head">
          <div class="lmd-login-icon"><span class="material-symbols-rounded notranslate" translate="no">{head[0]}</span></div>
          <div class="lmd-eyebrow">{head[1]}</div>
          <h2>{head[2]}</h2>
          <p>{head[3]}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    _, col_login, _ = st.columns([1, 2, 1])
    with col_login:
        with st.form(key=f"{key_prefix}_form"):
            username = st.text_input("Usuario", key=f"{key_prefix}_user")
            password = st.text_input(
                "Contraseña", type="password", key=f"{key_prefix}_pass"
            )
            if patient:
                with st.expander("¿Usas código de verificación?"):
                    mfa_code = st.text_input(
                        "Código de verificación (6 dígitos)", max_chars=8, key=f"{key_prefix}_mfa"
                    )
            else:
                mfa_code = st.text_input(
                    "Código de verificación (solo si está activado)", max_chars=8, key=f"{key_prefix}_mfa"
                )
            submitted = st.form_submit_button(
                "Ingresar", width="stretch", icon=":material/login:"
            )

    if submitted:
        attempts = st.session_state.get("login_attempts", [])
        attempts = [t for t in attempts if time.time() - t < 300]
        if len(attempts) >= 5:
            st.error("Demasiados intentos. Espera cinco minutos antes de volver a probar.")
            return None
        st.session_state["login_attempts"] = attempts + [time.time()]
        if not username or not password:
            st.error("Ingrese usuario y contraseña.")
            return None
        try:
            from src.auth import (
                lockout_remaining_minutes, register_failed_login,
                reset_failed_logins, verify_password, verify_totp,
            )
            from src.database import SessionLocal, User, log_audit, role_allowed

            with SessionLocal() as db:
                user = db.query(User).filter(User.username == username).first()
                if user is not None and lockout_remaining_minutes(user):
                    st.error(
                        "Cuenta bloqueada temporalmente por intentos fallidos. "
                        f"Intenta de nuevo en {lockout_remaining_minutes(user)} min."
                    )
                    return None
                if user is None or not verify_password(password, user.password_hash):
                    if user is not None:
                        locked = register_failed_login(user)
                        log_audit(db, user.id, "streamlit",
                                  "login_locked" if locked else "login_failed", username)
                    st.error("Usuario o contraseña incorrectos.")
                    return None
                if not user.is_active:
                    st.error("Cuenta desactivada. Contacte al administrador.")
                    return None
                if user.mfa_enabled:
                    if not mfa_code or not verify_totp(user.mfa_secret or "", mfa_code):
                        locked = register_failed_login(user)
                        log_audit(db, user.id, "streamlit",
                                  "login_locked" if locked else "mfa_failed", username)
                        st.error("Código MFA inválido.")
                        return None
                reset_failed_logins(user)
                if not role_allowed(user.role, required_roles):
                    st.error(
                        "Acceso denegado: se requiere rol "
                        + " o ".join(required_roles) + "."
                    )
                    return None
                user.last_login_at = datetime.now()
                log_audit(db, user.id, "streamlit", "login")
                user_dict = user.to_dict()
        except Exception:
            logger.exception("No se pudo verificar el acceso")
            st.error("No se pudo verificar el acceso. Inténtalo de nuevo o contacta a administración.")
            return None

        clear_session()
        st.session_state["mammoai_user"] = user_dict
        st.session_state["authenticated_at"] = time.time()
        st.rerun()
    return None


def _setup_header(step: str, title: str, text: str) -> None:
    st.markdown(
        f"""
        <div class="lmd-login-head">
          <div class="lmd-login-icon"><span class="material-symbols-rounded notranslate" translate="no">shield_person</span></div>
          <div class="lmd-eyebrow">CONFIGURACIÓN INICIAL · {step}</div>
          <h2>{title}</h2>
          <p>{text}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def setup_superadmin_form() -> None:
    """Paso 1 de la configuración inicial: cuenta superadministradora (con código de instalación)."""
    from src.setup_inicial import create_superadmin, ensure_setup_code, setup_code_hint
    ensure_setup_code()
    _setup_header("PASO 1 DE 2", "Crea la cuenta superadministradora",
                  "Esta instalación todavía no tiene cuentas. La superadministradora controla todo el sistema y es la "
                  "única que puede crear administradores.")
    _, col, _ = st.columns([1, 2, 1])
    with col:
        st.info(setup_code_hint(), icon=":material/key:")
        with st.form("setup_superadmin"):
            code = st.text_input("Código de instalación", max_chars=20)
            username = st.text_input("Usuario", max_chars=50, placeholder="p. ej. superadmin")
            full_name = st.text_input("Nombre para mostrar", max_chars=120)
            password = st.text_input("Contraseña", type="password", max_chars=128,
                                     help="12 caracteres o más, con mayúsculas, minúsculas, número y símbolo.")
            confirm = st.text_input("Repite la contraseña", type="password", max_chars=128)
            submitted = st.form_submit_button("Crear superadministrador", type="primary", width="stretch")
    if submitted:
        attempts = [t for t in st.session_state.get("setup_attempts", []) if time.time() - t < 300]
        if len(attempts) >= 5:
            st.error("Demasiados intentos. Espera cinco minutos.")
            return
        st.session_state["setup_attempts"] = attempts + [time.time()]
        if password != confirm:
            st.error("Las contraseñas no coinciden.")
            return
        try:
            user = create_superadmin(code, username, full_name, password)
        except (ValueError, PermissionError) as exc:
            st.error(str(exc))
            return
        clear_session()
        st.session_state["mammoai_user"] = user
        st.session_state["authenticated_at"] = time.time()
        st.rerun()


def setup_first_admin_form(identity: Dict[str, Any]) -> None:
    """Paso 2 de la configuración inicial: primera cuenta administradora."""
    from src.setup_inicial import create_first_admin
    _setup_header("PASO 2 DE 2", "Crea la primera cuenta de administración",
                  "La administración gestiona médicos, operadores, auditores y pacientes, asigna estudios, elige el "
                  "modelo y revisa la auditoría. Después podrás crear más administradores desde Administración.")
    _, col, _ = st.columns([1, 2, 1])
    with col:
        with st.form("setup_first_admin", clear_on_submit=False):
            username = st.text_input("Usuario", max_chars=50, placeholder="p. ej. admin.laura")
            full_name = st.text_input("Nombre para mostrar", max_chars=120)
            password = st.text_input("Contraseña", type="password", max_chars=128,
                                     help="12 caracteres o más, con mayúsculas, minúsculas, número y símbolo.")
            confirm = st.text_input("Repite la contraseña", type="password", max_chars=128)
            submitted = st.form_submit_button("Crear administrador y terminar", type="primary", width="stretch")
    if submitted:
        if password != confirm:
            st.error("Las contraseñas no coinciden.")
            return
        try:
            create_first_admin(identity, username, full_name, password)
        except (ValueError, PermissionError) as exc:
            st.error(str(exc))
            return
        st.session_state["setup_done"] = True
        st.rerun()


def logout_button(key_prefix: str = "logout") -> None:
    """Botón para cerrar la sesión autenticada actual."""
    if st.session_state.get("mammoai_user"):
        if st.button(
            "Cerrar sesión", key=f"{key_prefix}_btn", icon=":material/logout:"
        ):
            from src.database import SessionLocal, log_audit
            try:
                with SessionLocal() as db:
                    log_audit(db, uuid.UUID(st.session_state["mammoai_user"]["id"]), "streamlit", "logout")
            except Exception:
                logger.exception("No se pudo registrar el cierre de sesión")
            finally:
                clear_session()
            st.rerun()


def clear_session() -> None:
    for key in list(st.session_state):
        del st.session_state[key]


@st.cache_resource
def bootstrap() -> bool:
    from src.clinical_workflow import ensure_schema
    ensure_schema()
    return True


@st.cache_resource(show_spinner=False)
def _start_model_warmup() -> bool:
    """Precarga el modelo en segundo plano una vez por proceso (requisito 4.1)."""
    import threading

    def _run() -> None:
        try:
            from src.serving import warmup
            warmup()
            logger.info("Modelo precargado para análisis")
        except Exception:
            logger.exception("No se pudo precargar el modelo; se cargará en el primer análisis")

    threading.Thread(target=_run, name="mammoai-warmup", daemon=True).start()
    return True


def site_gate() -> None:
    """Contraseña general del sitio (solo si MAMMOAI_SITE_PASSWORD está definida, p. ej. en la nube).

    Antes de mostrar cualquier página pide una contraseña compartida con el equipo y el docente.
    Es una capa extra: después cada persona sigue entrando con su propia cuenta y rol.
    """
    import hmac
    import os
    expected = os.environ.get("MAMMOAI_SITE_PASSWORD", "")
    if not expected or st.session_state.get("site_ok"):
        return
    st.markdown(
        """
        <div class="lmd-login-head">
          <div class="lmd-login-icon"><span class="material-symbols-rounded notranslate" translate="no">lock</span></div>
          <div class="lmd-eyebrow">MAMMOAI · ACCESO RESTRINGIDO</div>
          <h2>Sitio privado del proyecto</h2>
          <p>Este prototipo académico solo está disponible para el equipo y el docente. Escribe la contraseña del sitio.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    _, col, _ = st.columns([1, 2, 1])
    with col:
        with st.form("site_gate"):
            value = st.text_input("Contraseña del sitio", type="password", max_chars=128)
            submitted = st.form_submit_button("Entrar", type="primary", width="stretch")
        st.caption("No subas datos reales de pacientes: solo imágenes de prueba (Ley 1581 de 2012).")
    if submitted:
        attempts = [t for t in st.session_state.get("site_attempts", []) if time.time() - t < 300]
        if len(attempts) >= 5:
            st.error("Demasiados intentos. Espera cinco minutos.")
            st.stop()
        st.session_state["site_attempts"] = attempts + [time.time()]
        if hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8")):
            st.session_state["site_ok"] = True
            st.rerun()
        st.error("Contraseña incorrecta.")
    st.stop()


def navigation() -> None:
    site_gate()
    _start_model_warmup()
    with st.sidebar:
        st.markdown("### MammoAI\nCuidado con claridad")
        st.page_link("streamlit_app.py", label="Inicio", icon=":material/home:")
        st.page_link("pages/patient_portal.py", label="Portal del paciente", icon=":material/favorite:")
        user = st.session_state.get("mammoai_user")
        if user and user["role"] != "paciente":
            st.page_link("pages/analysis.py", label="Estación médica", icon=":material/radiology:")
            st.page_link("pages/bilateral.py", label="Comparación bilateral", icon=":material/compare:")
            st.page_link("pages/dashboard.py", label="Actividad y métricas", icon=":material/monitoring:")
            if user["role"] == "medico":
                st.page_link("pages/feedback.py", label="Revisión y publicación", icon=":material/fact_check:")
            st.page_link("pages/tutor.py", label="Tutor de IA", icon=":material/school:")
            if user["role"] in ("admin", "superadmin"):
                st.page_link("pages/admin.py", label="Administración", icon=":material/admin_panel_settings:")
        if user:
            st.caption(f"Sesión: {md_literal(user['username'])} · {md_literal(user['role'])}")
            logout_button("nav")
        st.divider()
        st.caption("Investigación y apoyo profesional. No es un diagnóstico autónomo.")


def empty_state(title: str, text: str, icon: str = "folder_open") -> None:
    st.markdown(f'<div class="clinical-empty"><span class="material-symbols-rounded notranslate" translate="no">{escape(icon)}</span><h3>{escape(title)}</h3><p>{escape(text)}</p></div>', unsafe_allow_html=True)


def private_image(image: np.ndarray, caption: str = "", width: Any = "stretch") -> None:
    import base64
    import io
    from PIL import Image
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    st.markdown(f'<figure style="margin:0"><img src="data:image/png;base64,{encoded}" alt="{escape(caption, quote=True)}" style="max-width:100%;max-height:680px;object-fit:contain;border-radius:12px"><figcaption>{escape(caption)}</figcaption></figure>', unsafe_allow_html=True)


def private_download(label: str, data: bytes, file_name: str, mime: str, **options: Any) -> None:
    import base64
    import streamlit.components.v1 as components
    encoded = base64.b64encode(data).decode("ascii")
    components.html(f'<a download="{escape(file_name, quote=True)}" href="data:{escape(mime, quote=True)};base64,{encoded}" style="display:inline-block;font:600 15px system-ui;padding:12px 18px;background:#0b6b73;color:white;text-decoration:none;border-radius:10px;border:2px solid transparent">{escape(label)}</a>', height=60)


def viewer_controls(image: Any, cam: Optional[np.ndarray], key: str) -> None:
    from src.viewer import PRESETS, window_image, blend_cam
    import plotly.express as px
    revision = st.session_state.get(f"{key}_revision", 0)
    if st.button("Restablecer visor", key=f"{key}_reset", icon=":material/restart_alt:"):
        revision += 1
        st.session_state[f"{key}_revision"] = revision
    control_key = f"{key}_{revision}"
    tools = st.columns([2, 1, 1])
    preset = tools[0].selectbox("Preset de visualización", PRESETS, key=f"{control_key}_preset")
    invert = tools[1].toggle("Invertir imagen", key=f"{control_key}_invert")
    show = tools[2].toggle("Mostrar Grad-CAM", value=False, disabled=cam is None, key=f"{control_key}_show")
    alpha = st.slider("Opacidad Grad-CAM", 0, 100, 40, format="%d %%", disabled=not show, key=f"{control_key}_alpha")
    center = width = None
    with st.expander("Ventana y nivel" if image.is_dicom else "Contraste de imagen rasterizada"):
        manual = st.toggle("Ajuste manual", key=f"{control_key}_manual")
        if manual:
            low, high = float(image.pixels.min()), float(image.pixels.max())
            span = max(1.0, high - low)
            center = st.slider("Nivel", low - span, high + span, float(np.clip(image.center, low - span, high + span)), key=f"{control_key}_center")
            width = st.slider("Ancho", 1.0, max(span * 3, image.width, 2.0), image.width, key=f"{control_key}_width")
        st.caption("La inversión cambia solo la visualización, nunca los píxeles originales ni su tag DICOM." if image.is_dicom else "PNG/JPEG/TIFF: contraste visual; no recupera una ventana DICOM ni profundidad perdida.")
    if preset != PRESETS[0]:
        st.caption("Realce exploratorio de contraste/detalle. No detecta microcalcificaciones ni modifica el análisis.")
    display = blend_cam(window_image(image, center, width, preset, invert), cam, alpha / 100 if show else 0)
    display = _resize_for_display(display, 1200)
    fig = px.imshow(display, binary_string=True, binary_format="png")
    fig.update_layout(height=680, margin=dict(l=0, r=0, t=0, b=0), paper_bgcolor="#0A0D10", plot_bgcolor="#0A0D10",
                      dragmode="pan", uirevision=f"{key}_{st.session_state.get(f'{key}_revision', 0)}")
    fig.update_xaxes(visible=False, constrain="domain")
    fig.update_yaxes(visible=False, scaleanchor="x", scaleratio=1)
    st.plotly_chart(fig, width="stretch", key=f"{key}_canvas", config={"scrollZoom": True, "displaylogo": False, "modeBarButtonsToRemove": ["toImage"]})
    st.caption("Rueda: zoom · Arrastrar: desplazar · Doble clic: encuadrar. Grad-CAM muestra influencia, no una lesión delimitada.")
