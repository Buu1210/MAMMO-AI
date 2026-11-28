"""
Servicio de inferencia unificado para MammoAI.

Encapsula el flujo completo de análisis de una mamografía:
preprocesamiento, inferencia (o simulación en modo demo), Grad-CAM,
evaluación de riesgo compuesto y generación de reporte clínico.

Es consumido tanto por la API REST (``app/api.py``) como por la
interfaz Streamlit (``app/streamlit_app.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np
import torch
import torch.nn.functional as F
from loguru import logger

from src.config import Config
from src.dataset import MammographyDataset, get_val_transforms
from src.dicom_handler import DICOMHandler
from src.gradcam import GradCAMVisualizer, load_display_image
from src.model import get_model, load_checkpoint
from src.preprocessing import preprocess_image
from src.report_generator import ReportGenerator
from src.risk_assessment import RiskAssessor

CLASS_NAMES = MammographyDataset.CLASS_NAMES
DENSITY_NAMES = MammographyDataset.DENSITY_NAMES
DICOM_EXTENSIONS = {".dcm", ".dicom"}


# ====================================================================== #
#  Analizador unificado
# ====================================================================== #

class MammoAnalyzer:
    """
    Servicio de análisis de mamografías con inferencia real o demo.

    Si ``models/best_model_1024_scratch.pth`` existe, carga el modelo entrenado y
    produce predicciones reales con Grad-CAM. En caso contrario opera
    en modo demo con resultados simulados claramente marcados.

    Args:
        config: Instancia de ``Config``. Si es ``None`` se usa el singleton.
        model_path: Ruta explícita al checkpoint. Por defecto
                    ``models/best_model_1024_scratch.pth``.
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        model_path: Optional[str] = None,
    ) -> None:
        self.config = config or Config()
        self.device = self.config.device

        self.model_path = (
            Path(model_path)
            if model_path
            else self.config.get_path("models") / "best_model_1024_scratch.pth"
        )
        self.demo_mode = not self.model_path.exists()

        self.model = None
        self.visualizer: Optional[GradCAMVisualizer] = None

        if self.demo_mode:
            logger.warning(
                "MODO DEMO: no se encontró {p}; se usarán resultados simulados",
                p=self.model_path,
            )
        else:
            self.model = get_model(self.config)
            load_checkpoint(self.model_path, model=self.model, device=self.device)
            self.model.to(self.device)
            self.model.eval()
            self.visualizer = GradCAMVisualizer(self.model, self.config)
            logger.info("Modelo cargado desde {p}", p=self.model_path)

        self.risk_assessor = RiskAssessor(self.config)
        self.report_generator = ReportGenerator()
        self.model_version = str(
            self.config.get("project", "version", default="1.0.0")
        )

    # ------------------------------------------------------------------ #
    #  Propiedades de estado
    # ------------------------------------------------------------------ #

    @property
    def model_available(self) -> bool:
        """``True`` si hay un modelo entrenado cargado para inferencia real."""
        return not self.demo_mode

    def status(self) -> Dict[str, Any]:
        """Estado del servicio para endpoints de salud / dashboards."""
        return {
            "model_available": self.model_available,
            "model_path": str(self.model_path),
            "device": str(self.device),
            "model_version": self.model_version,
            "class_names": CLASS_NAMES,
            "density_names": DENSITY_NAMES,
        }

    # ------------------------------------------------------------------ #
    #  Análisis principal
    # ------------------------------------------------------------------ #

    def analyze(
        self,
        image_path: str,
        patient_id: str = "ANON-0000",
        patient_age: Optional[int] = None,
        method: Optional[str] = None,
        save_outputs: bool = True,
        seed: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Analiza una mamografía y genera todos los artefactos del flujo.

        Args:
            image_path: Ruta a la mamografía (DICOM, PNG, JPG, TIFF).
            patient_id: Identificador anonimizado de la paciente.
            patient_age: Edad de la paciente (opcional).
            method: Método Grad-CAM (``"gradcam"`` / ``"gradcam++"``).
            save_outputs: Si ``True`` guarda heatmaps y PDF en ``outputs/``.
            seed: Semilla para resultados simulados (modo demo).

        Returns:
            Diccionario con predicción, probabilidades, densidad, riesgo,
            BI-RADS, rutas de heatmap/reporte y flag de modo demo.
        """
        image_path = Path(image_path)
        if not image_path.exists():
            raise FileNotFoundError(f"Imagen no encontrada: {image_path}")

        # ── Metadatos DICOM ──
        laterality, view_position = "N/A", "N/A"
        if image_path.suffix.lower() in DICOM_EXTENSIONS:
            try:
                meta = DICOMHandler.extract_metadata_from_file(image_path)
                laterality = meta.get("laterality") or "N/A"
                view_position = meta.get("view_position") or "N/A"
                logger.debug(
                    "DICOM: laterality={l}, view={v}",
                    l=laterality,
                    v=view_position,
                )
            except Exception as exc:
                logger.warning(
                    "No se pudieron leer metadatos DICOM de {f}: {e}",
                    f=image_path.name,
                    e=exc,
                )

        # ── Preprocesamiento ──
        processed = preprocess_image(image_path, config=self.config)
        input_tensor = (
            get_val_transforms(self.config)(image=processed)["image"]
            .unsqueeze(0)
            .to(self.device)
        )

        heatmap_path = overlay_path = side_by_side_path = None

        # ── Inferencia (real o demo) ──
        if not self.demo_mode:
            with torch.no_grad():
                outputs = self.model(input_tensor)

            probs = F.softmax(outputs["classification"], dim=1)[0].cpu().numpy()
            density_probs = F.softmax(outputs["density"], dim=1)[0].cpu().numpy()
            prediction = int(probs.argmax())
            confidence = float(probs.max())
            density_pred = int(density_probs.argmax())

            if save_outputs:
                paths = self.visualizer.export_comparison(
                    image_path, target_class=prediction, method=method
                )
                heatmap_path = str(paths["heatmap"])
                overlay_path = str(paths["overlay"])
                side_by_side_path = str(paths["side_by_side"])

            risk = self.risk_assessor.assess(
                classification_probs=probs,
                density_probs=density_probs,
            )
        else:
            rng = np.random.default_rng(seed)
            probs = rng.dirichlet([3.0, 3.0, 3.0])
            density_probs = rng.dirichlet([2.0, 2.0, 2.0, 2.0])
            prediction = int(probs.argmax())
            confidence = float(probs.max())
            density_pred = int(density_probs.argmax())

            if save_outputs:
                heatmap_path, overlay_path = self._demo_heatmaps(image_path, rng)

            risk = self.risk_assessor.assess(
                classification_probs=probs,
                density_class=density_pred,
                asymmetry_score=float(rng.uniform(0.05, 0.4)),
            )

        logger.info(
            "Análisis {f}: {cls} ({conf:.2%}) | riesgo={score:.1f}/100 [{mode}]",
            f=image_path.name,
            cls=CLASS_NAMES[prediction],
            conf=confidence,
            score=risk["score"],
            mode="DEMO" if self.demo_mode else "real",
        )

        # ── Reporte clínico ──
        report = self.report_generator.generate_report(
            prediction=prediction,
            confidence=confidence,
            heatmap_path=heatmap_path,
            overlay_path=overlay_path,
            density=density_pred,
            risk_score=risk.get("normalized_score", 0.0) or 0.0,
            original_image_path=str(image_path),
            patient_id=patient_id,
            patient_age=patient_age,
            laterality=laterality,
            class_probabilities={
                name: float(p) for name, p in zip(CLASS_NAMES, probs)
            },
            is_demo=self.demo_mode,
        )

        report_path = None
        if save_outputs:
            report_path = (
                self.config.get_path("reports") / f"{image_path.stem}_reporte.pdf"
            )
            self.report_generator.generate_pdf(report, output_path=str(report_path))

        return {
            "demo": self.demo_mode,
            "model_available": self.model_available,
            "model_path": str(self.model_path),
            "timestamp": report.timestamp,
            "image_path": str(image_path),
            "patient_id": patient_id,
            "patient_age": patient_age,
            "laterality": laterality,
            "view_position": view_position,
            "prediction": prediction,
            "prediction_label": CLASS_NAMES[prediction],
            "confidence": confidence,
            "class_probabilities": {
                name: float(p) for name, p in zip(CLASS_NAMES, probs)
            },
            "density": density_pred,
            "density_label": DENSITY_NAMES[density_pred],
            "density_probabilities": {
                name: float(p) for name, p in zip(DENSITY_NAMES, density_probs)
            },
            "risk": risk,
            "birads": {
                "category": report.birads_category,
                "titulo": report.birads_titulo,
                "descripcion": report.birads_descripcion,
                "color": report.birads_color,
                "urgencia": report.urgencia,
                "recomendacion": report.recomendacion_clinica,
                "explicacion_paciente": report.explicacion_paciente,
            },
            "heatmap_path": heatmap_path,
            "overlay_path": overlay_path,
            "side_by_side_path": side_by_side_path,
            "report_pdf_path": str(report_path) if report_path else None,
            "model_version": self.model_version,
        }

    # ------------------------------------------------------------------ #
    #  Heatmaps simulados (modo demo)
    # ------------------------------------------------------------------ #

    def _demo_heatmaps(
        self, image_path: Path, rng: np.random.Generator
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Genera un heatmap sintético con forma de lóbulo gaussiano.

        Permite visualizar el flujo completo de la interfaz aunque no
        exista modelo entrenado; los artefactos quedan marcados como
        simulados por el reporte (``is_demo=True``).

        Args:
            image_path: Ruta de la imagen original.
            rng: Generador aleatorio para posicionar el lóbulo.

        Returns:
            Tupla ``(heatmap_path, overlay_path)`` o ``(None, None)``
            si falla la generación.
        """
        try:
            original = load_display_image(image_path)
            h, w = original.shape[:2]

            cx = int(w * rng.uniform(0.35, 0.65))
            cy = int(h * rng.uniform(0.35, 0.65))
            radius = float(min(h, w) * rng.uniform(0.15, 0.30))

            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            hm = np.exp(
                -((xx - cx) ** 2 + (yy - cy) ** 2) / (2.0 * radius ** 2)
            ).astype(np.float32)
            hm = (hm - hm.min()) / (hm.max() - hm.min() + 1e-8)

            heat_u8 = (hm * 255.0).astype(np.uint8)
            colored = cv2.applyColorMap(heat_u8, cv2.COLORMAP_JET)
            overlay = cv2.addWeighted(original, 0.6, colored, 0.4, 0.0)

            out_dir = self.config.get_path("heatmaps")
            heatmap_path = out_dir / f"{image_path.stem}_heatmap.png"
            overlay_path = out_dir / f"{image_path.stem}_overlay.png"
            if not cv2.imwrite(str(heatmap_path), colored):
                raise IOError(f"No se pudo guardar: {heatmap_path}")
            if not cv2.imwrite(str(overlay_path), overlay):
                raise IOError(f"No se pudo guardar: {overlay_path}")
            return str(heatmap_path), str(overlay_path)
        except Exception as exc:
            logger.warning("No se pudo generar heatmap demo: {e}", e=exc)
            return None, None


# ====================================================================== #
#  Singleton del servicio
# ====================================================================== #

_ANALYZER: Optional[MammoAnalyzer] = None


def get_analyzer(
    config: Optional[Config] = None,
    model_path: Optional[str] = None,
    force: bool = False,
) -> MammoAnalyzer:
    """
    Devuelve la instancia única de ``MammoAnalyzer``.

    Evita recargar el modelo en cada petición HTTP o rerun de Streamlit.

    Args:
        config: Instancia de ``Config`` (solo se usa la primera vez).
        model_path: Ruta al checkpoint (solo se usa la primera vez).
        force: Si ``True`` recrea la instancia.

    Returns:
        Instancia ``MammoAnalyzer`` compartida.
    """
    global _ANALYZER
    if _ANALYZER is None or force:
        _ANALYZER = MammoAnalyzer(config=config, model_path=model_path)
    return _ANALYZER
