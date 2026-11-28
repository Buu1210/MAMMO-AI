# -*- coding: utf-8 -*-
"""
MammoAI - Generador de pre-reportes de apoyo.

Genera pre-reportes en PDF y HTML con la salida del modelo (clasificación
preliminar, probabilidades, equivalencia BI-RADS orientativa y Grad-CAM).
No emite diagnósticos ni recomendaciones clínicas (requisito 7.1).
"""

from __future__ import annotations

import io
import os
import uuid
import base64
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from jinja2 import Environment, FileSystemLoader, BaseLoader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, inch, mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image as RLImage,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# ────────────────────────────────────────────────
# Constantes
# ────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "config.yaml"

CLASS_LABELS: Dict[int, str] = {0: "Normal", 1: "Benigno", 2: "Maligno"}
DENSITY_LABELS: Dict[int, str] = {
    0: "ACR-a (Predominantemente graso)",
    1: "ACR-b (Densidades fibroglandulares dispersas)",
    2: "ACR-c (Heterogéneamente denso)",
    3: "ACR-d (Extremadamente denso)",
}

# Requisito 7.1 (matriz de trazabilidad): MammoAI es una herramienta de apoyo.
# Estos textos NO emiten diagnóstico ni recomiendan conductas (biopsia,
# controles, tratamientos): solo describen la salida del modelo y remiten
# siempre a la lectura del profesional. La categoría es una equivalencia
# heurística calculada a partir de clase + confianza, no una evaluación BI-RADS.
_CONDUCTA_PROFESIONAL = (
    "MammoAI no emite recomendaciones clínicas automáticas. La conducta a seguir "
    "(controles, estudios complementarios o procedimientos) la define el profesional "
    "de la salud después de su propia lectura del estudio."
)
_EXPLICACION_PACIENTE = (
    "Este documento es un pre-reporte de apoyo generado por inteligencia artificial "
    "y no es un diagnóstico. Tu resultado es el que revisa y publica tu profesional "
    "de la salud; consulta con él o ella cualquier duda sobre los siguientes pasos."
)

BIRADS_DESCRIPTIONS: Dict[str, Dict[str, str]] = {
    "BI-RADS 0": {
        "titulo": "Equivalencia no determinada",
        "descripcion": (
            "La confianza del modelo es baja para su clase sugerida; la herramienta no "
            "propone una equivalencia. Requiere lectura completa del profesional."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#FFC107",
        "urgencia": "revision",
    },
    "BI-RADS 1": {
        "titulo": "Equivalencia orientativa: sin hallazgos sugeridos por la IA",
        "descripcion": (
            "El modelo sugiere la clase Normal con confianza alta. No descarta hallazgos: "
            "las imágenes Normal del entrenamiento provienen de una sola fuente (Mini-MIAS)."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#4CAF50",
        "urgencia": "revision",
    },
    "BI-RADS 2": {
        "titulo": "Equivalencia orientativa: patrón compatible con hallazgo benigno",
        "descripcion": (
            "El modelo sugiere la clase Benigno con confianza alta. La naturaleza de "
            "cualquier hallazgo solo la determina el profesional."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#8BC34A",
        "urgencia": "revision",
    },
    "BI-RADS 3": {
        "titulo": "Equivalencia orientativa: patrón compatible con hallazgo benigno (confianza media)",
        "descripcion": (
            "El modelo sugiere la clase Benigno con confianza media. Requiere lectura "
            "del profesional."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#FF9800",
        "urgencia": "revision",
    },
    "BI-RADS 4": {
        "titulo": "Equivalencia orientativa: patrón sospechoso según la IA",
        "descripcion": (
            "El modelo sugiere la clase Maligno con confianza media. Es una señal para "
            "priorizar la lectura, no una confirmación de malignidad."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#F44336",
        "urgencia": "prioritaria",
    },
    "BI-RADS 5": {
        "titulo": "Equivalencia orientativa: patrón sospechoso según la IA (confianza alta)",
        "descripcion": (
            "El modelo sugiere la clase Maligno con confianza alta. Es una señal para "
            "priorizar la lectura, no una confirmación de malignidad."
        ),
        "recomendacion": _CONDUCTA_PROFESIONAL,
        "explicacion_paciente": _EXPLICACION_PACIENTE,
        "color": "#B71C1C",
        "urgencia": "prioritaria",
    },
}

AVISO_APOYO = (
    "AVISO: Pre-reporte generado por inteligencia artificial (MammoAI), herramienta "
    "académica de apoyo. NO es un diagnóstico médico, no confirma ni descarta cáncer y "
    "no recomienda conductas clínicas. Todo resultado es preliminar y debe ser revisado "
    "por un profesional de la salud, que es quien decide."
)


def binary_summary(class_probabilities: Dict[str, float], prediction_label: str) -> Tuple[str, float]:
    """Clasificación preliminar binaria del repositorio (requisito 2.1).

    ``Sospechosa`` = la regla oficial decidió Benigno o Maligno. La confianza
    binaria es ``1 - P(Normal)`` si es sospechosa y ``P(Normal)`` si es normal.
    """
    p_normal = float(class_probabilities.get("Normal", 0.0))
    if prediction_label == "Normal":
        return "Normal", p_normal
    return "Sospechosa", 1.0 - p_normal


# ────────────────────────────────────────────────
# Modelo de datos del reporte
# ────────────────────────────────────────────────
@dataclass
class ReportData:
    """Modelo de datos completo para un reporte clínico de mamografía."""

    # Identificadores
    report_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12].upper())
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    # Información de paciente (anonimizada)
    patient_id: str = "ANON-0000"
    patient_age: Optional[int] = None
    laterality: str = "N/A"  # Izquierda / Derecha / Bilateral

    # Resultados de clasificación
    prediction: int = 0
    prediction_label: str = "Normal"
    confidence: float = 0.0
    class_probabilities: Dict[str, float] = field(default_factory=dict)
    binary_label: str = "Normal"          # requisito 2.1: normal / sospechosa
    binary_confidence: float = 0.0

    # BI-RADS
    birads_category: str = "BI-RADS 0"
    birads_titulo: str = ""
    birads_descripcion: str = ""
    birads_color: str = "#FFC107"

    # Densidad mamaria
    density: int = 0
    density_label: str = "ACR-a (Predominantemente graso)"

    # Evaluación de riesgo
    risk_score: float = 0.0
    risk_level: str = "Bajo"
    risk_color: str = "#4CAF50"

    # Recomendación clínica
    recomendacion_clinica: str = ""
    explicacion_paciente: str = ""
    urgencia: str = "baja"

    # Rutas de imágenes
    original_image_path: Optional[str] = None
    heatmap_path: Optional[str] = None
    overlay_path: Optional[str] = None

    # Imágenes en base64 (para HTML/PDF)
    original_image_b64: str = ""
    heatmap_b64: str = ""
    overlay_b64: str = ""

    # Metadatos
    model_version: str = "1.0.0"
    is_demo: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convierte el reporte a diccionario."""
        return {
            "report_id": self.report_id,
            "timestamp": self.timestamp,
            "patient_id": self.patient_id,
            "patient_age": self.patient_age,
            "laterality": self.laterality,
            "prediction": self.prediction,
            "prediction_label": self.prediction_label,
            "confidence": self.confidence,
            "class_probabilities": self.class_probabilities,
            "binary_label": self.binary_label,
            "binary_confidence": self.binary_confidence,
            "birads_category": self.birads_category,
            "birads_titulo": self.birads_titulo,
            "birads_descripcion": self.birads_descripcion,
            "density": self.density,
            "density_label": self.density_label,
            "risk_score": self.risk_score,
            "risk_level": self.risk_level,
            "recomendacion_clinica": self.recomendacion_clinica,
            "explicacion_paciente": self.explicacion_paciente,
            "urgencia": self.urgencia,
            "model_version": self.model_version,
            "is_demo": self.is_demo,
        }


# ────────────────────────────────────────────────
# Generador de Reportes
# ────────────────────────────────────────────────
class ReportGenerator:
    """
    Generador de reportes clínicos para análisis de mamografías.

    Genera reportes en formato PDF y HTML con categorización BI-RADS,
    recomendaciones clínicas y explicaciones accesibles para la paciente.
    """

    def __init__(self, config_path: Optional[Path] = None) -> None:
        """
        Inicializa el generador de reportes.

        Args:
            config_path: Ruta al archivo de configuración YAML.
        """
        self._config_path = config_path or CONFIG_PATH
        self._config = self._load_config()
        self._output_dir = PROJECT_ROOT / self._config.get("paths", {}).get("reports", "outputs/reports")
        self._output_dir.mkdir(parents=True, exist_ok=True)

    # ── Configuración ──────────────────────────
    def _load_config(self) -> Dict[str, Any]:
        """Carga la configuración del proyecto desde el archivo YAML."""
        try:
            with open(self._config_path, "r", encoding="utf-8") as fh:
                return yaml.safe_load(fh) or {}
        except FileNotFoundError:
            return {}

    # ── Asignación BI-RADS ─────────────────────
    def _assign_birads(self, prediction: int, confidence: float) -> str:
        """
        Asigna categoría BI-RADS basada en la predicción y la confianza.

        Args:
            prediction: Clase predicha (0=Normal, 1=Benigno, 2=Maligno).
            confidence: Nivel de confianza de la predicción (0.0 - 1.0).

        Returns:
            Cadena con la categoría BI-RADS asignada.
        """
        thresholds = self._config.get("birads", {}).get("thresholds", {})

        if prediction == 0:  # Normal
            t1 = thresholds.get("birads_1", {}).get("min_confidence", 0.90)
            if confidence >= t1:
                return "BI-RADS 1"
            return "BI-RADS 0"

        elif prediction == 1:  # Benigno
            t2 = thresholds.get("birads_2", {}).get("min_confidence", 0.80)
            t3 = thresholds.get("birads_3", {}).get("min_confidence", 0.50)
            if confidence >= t2:
                return "BI-RADS 2"
            elif confidence >= t3:
                return "BI-RADS 3"
            return "BI-RADS 0"

        elif prediction == 2:  # Maligno
            t5 = thresholds.get("birads_5", {}).get("min_confidence", 0.75)
            t4 = thresholds.get("birads_4", {}).get("min_confidence", 0.50)
            if confidence >= t5:
                return "BI-RADS 5"
            elif confidence >= t4:
                return "BI-RADS 4"
            return "BI-RADS 0"

        return "BI-RADS 0"

    # ── Nivel de riesgo ────────────────────────
    def _evaluate_risk_level(self, risk_score: float) -> Tuple[str, str]:
        """
        Evalúa el nivel de riesgo y devuelve etiqueta y color.

        Args:
            risk_score: Puntuación de riesgo (0.0 - 1.0).

        Returns:
            Tupla (nivel_de_riesgo, color_hex).
        """
        levels = self._config.get("risk_assessment", {}).get("risk_levels", {})
        low = levels.get("low", [0, 0.3])
        moderate = levels.get("moderate", [0.3, 0.6])
        high = levels.get("high", [0.6, 0.8])

        if risk_score < low[1]:
            return "Bajo", "#4CAF50"
        elif risk_score < moderate[1]:
            return "Moderado", "#FF9800"
        elif risk_score < high[1]:
            return "Alto", "#F44336"
        else:
            return "Muy Alto", "#B71C1C"

    # ── Codificación Base64 ────────────────────
    @staticmethod
    def _image_to_b64(image_path: Optional[str]) -> str:
        """
        Convierte una imagen a cadena base64 para embeber en HTML/PDF.

        Args:
            image_path: Ruta de la imagen en disco.

        Returns:
            Cadena base64 de la imagen, o cadena vacía si no existe.
        """
        if not image_path or not Path(image_path).exists():
            return ""
        with open(image_path, "rb") as fh:
            data = fh.read()
        ext = Path(image_path).suffix.lower().lstrip(".")
        if ext in ("jpg", "jpeg"):
            mime = "image/jpeg"
        elif ext == "png":
            mime = "image/png"
        else:
            mime = "image/png"
        return f"data:{mime};base64,{base64.b64encode(data).decode()}"

    # ── Generación del reporte ─────────────────
    def generate_report(
        self,
        prediction: int,
        confidence: float,
        heatmap_path: Optional[str] = None,
        density: int = 0,
        risk_score: float = 0.0,
        original_image_path: Optional[str] = None,
        overlay_path: Optional[str] = None,
        patient_id: str = "ANON-0000",
        patient_age: Optional[int] = None,
        laterality: str = "N/A",
        class_probabilities: Optional[Dict[str, float]] = None,
        is_demo: bool = False,
    ) -> ReportData:
        """
        Genera un reporte clínico completo a partir de los resultados del análisis.

        Args:
            prediction: Clase predicha (0=Normal, 1=Benigno, 2=Maligno).
            confidence: Confianza de la predicción (0.0 - 1.0).
            heatmap_path: Ruta al mapa de calor Grad-CAM.
            density: Densidad mamaria (0-3, ACR a-d).
            risk_score: Puntuación de riesgo compuesta (0.0 - 1.0).
            original_image_path: Ruta a la imagen original.
            overlay_path: Ruta a la imagen con overlay del heatmap.
            patient_id: Identificador anonimizado de la paciente.
            patient_age: Edad de la paciente (opcional).
            laterality: Lateralidad (Izquierda/Derecha/Bilateral).
            class_probabilities: Probabilidades por clase.
            is_demo: Indicador de modo demo.

        Returns:
            Objeto ReportData con toda la información del reporte.
        """
        # Clasificación
        prediction_label = CLASS_LABELS.get(prediction, "Desconocido")

        # BI-RADS
        birads_category = self._assign_birads(prediction, confidence)
        birads_info = BIRADS_DESCRIPTIONS.get(birads_category, BIRADS_DESCRIPTIONS["BI-RADS 0"])

        # Riesgo
        risk_level, risk_color = self._evaluate_risk_level(risk_score)

        # Densidad
        density_label = DENSITY_LABELS.get(density, DENSITY_LABELS[0])

        # Probabilidades por clase
        if class_probabilities is None:
            class_probabilities = {
                "Normal": round(1.0 - confidence, 3) if prediction != 0 else round(confidence, 3),
                "Benigno": round(confidence, 3) if prediction == 1 else 0.0,
                "Maligno": round(confidence, 3) if prediction == 2 else 0.0,
            }

        binary_label, binary_confidence = binary_summary(class_probabilities, prediction_label)

        # Imágenes a base64
        original_b64 = self._image_to_b64(original_image_path)
        heatmap_b64 = self._image_to_b64(heatmap_path)
        overlay_b64 = self._image_to_b64(overlay_path)

        report = ReportData(
            patient_id=patient_id,
            patient_age=patient_age,
            laterality=laterality,
            prediction=prediction,
            prediction_label=prediction_label,
            confidence=round(confidence, 4),
            class_probabilities=class_probabilities,
            binary_label=binary_label,
            binary_confidence=round(binary_confidence, 4),
            birads_category=birads_category,
            birads_titulo=birads_info["titulo"],
            birads_descripcion=birads_info["descripcion"],
            birads_color=birads_info["color"],
            density=density,
            density_label=density_label,
            risk_score=round(risk_score, 4),
            risk_level=risk_level,
            risk_color=risk_color,
            recomendacion_clinica=birads_info["recomendacion"],
            explicacion_paciente=birads_info["explicacion_paciente"],
            urgencia=birads_info["urgencia"],
            original_image_path=original_image_path,
            heatmap_path=heatmap_path,
            overlay_path=overlay_path,
            original_image_b64=original_b64,
            heatmap_b64=heatmap_b64,
            overlay_b64=overlay_b64,
            model_version=self._config.get("project", {}).get("version", "1.0.0"),
            is_demo=is_demo,
        )

        return report

    # ── Generación PDF ─────────────────────────
    def generate_pdf(
        self,
        report: ReportData,
        output_path: Optional[str] = None,
    ) -> str:
        """
        Genera un reporte clínico en formato PDF con reportlab.

        Args:
            report: Datos del reporte a generar.
            output_path: Ruta de salida del PDF. Si es None, se usa directorio por defecto.

        Returns:
            Ruta absoluta del archivo PDF generado.
        """
        if output_path is None:
            output_path = str(self._output_dir / f"reporte_{report.report_id}.pdf")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        doc = SimpleDocTemplate(
            output_path,
            pagesize=letter,
            rightMargin=1.5 * cm,
            leftMargin=1.5 * cm,
            topMargin=2 * cm,
            bottomMargin=2 * cm,
        )

        styles = getSampleStyleSheet()
        elements: List[Any] = []

        # Estilos personalizados
        title_style = ParagraphStyle(
            "ReportTitle",
            parent=styles["Title"],
            fontSize=22,
            textColor=colors.HexColor("#0D47A1"),
            spaceAfter=6,
            alignment=TA_CENTER,
        )
        subtitle_style = ParagraphStyle(
            "ReportSubtitle",
            parent=styles["Normal"],
            fontSize=11,
            textColor=colors.HexColor("#546E7A"),
            alignment=TA_CENTER,
            spaceAfter=12,
        )
        section_style = ParagraphStyle(
            "SectionHeader",
            parent=styles["Heading2"],
            fontSize=14,
            textColor=colors.HexColor("#0D47A1"),
            spaceBefore=16,
            spaceAfter=8,
            borderWidth=1,
            borderColor=colors.HexColor("#0D47A1"),
            borderPadding=4,
        )
        body_style = ParagraphStyle(
            "BodyText2",
            parent=styles["Normal"],
            fontSize=10,
            leading=14,
            alignment=TA_JUSTIFY,
            spaceAfter=6,
        )
        warning_style = ParagraphStyle(
            "WarningText",
            parent=styles["Normal"],
            fontSize=10,
            leading=14,
            textColor=colors.HexColor("#B71C1C"),
            backColor=colors.HexColor("#FFEBEE"),
            borderWidth=1,
            borderColor=colors.HexColor("#F44336"),
            borderPadding=8,
            alignment=TA_JUSTIFY,
            spaceAfter=6,
        )
        patient_style = ParagraphStyle(
            "PatientExplanation",
            parent=styles["Normal"],
            fontSize=11,
            leading=16,
            textColor=colors.HexColor("#1B5E20"),
            backColor=colors.HexColor("#E8F5E9"),
            borderWidth=1,
            borderColor=colors.HexColor("#4CAF50"),
            borderPadding=10,
            alignment=TA_JUSTIFY,
            spaceAfter=8,
        )
        disclaimer_style = ParagraphStyle(
            "Disclaimer",
            parent=styles["Normal"],
            fontSize=7,
            leading=9,
            textColor=colors.HexColor("#9E9E9E"),
            alignment=TA_JUSTIFY,
            spaceAfter=4,
        )

        # ── Encabezado ──
        elements.append(Paragraph("MammoAI", title_style))
        elements.append(Paragraph(
            "Pre-reporte de apoyo generado por IA · No es un diagnóstico",
            subtitle_style,
        ))

        if report.is_demo:
            demo_style = ParagraphStyle(
                "DemoBanner",
                parent=styles["Normal"],
                fontSize=12,
                textColor=colors.white,
                backColor=colors.HexColor("#FF6F00"),
                alignment=TA_CENTER,
                borderPadding=6,
                spaceAfter=12,
            )
            elements.append(Paragraph(
                "MODO DEMO — Resultados generados con datos simulados",
                demo_style,
            ))

        elements.append(Paragraph(AVISO_APOYO, warning_style))
        elements.append(Spacer(1, 8))

        # ── Información del Reporte ──
        elements.append(Paragraph("Información del pre-reporte", section_style))
        info_data = [
            ["ID del Reporte:", report.report_id, "Fecha:", report.timestamp],
            ["ID Paciente:", report.patient_id, "Edad:", str(report.patient_age or "N/A")],
            ["Lateralidad:", report.laterality, "Versión Modelo:", report.model_version],
        ]
        info_table = Table(info_data, colWidths=[3 * cm, 5 * cm, 3 * cm, 5 * cm])
        info_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#E3F2FD")),
            ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#E3F2FD")),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#212121")),
            ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
            ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#BBDEFB")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(info_table)
        elements.append(Spacer(1, 10))

        # ── Resultados de Clasificación ──
        elements.append(Paragraph("Clasificación preliminar de la IA", section_style))

        pred_color = {"Normal": "#4CAF50", "Benigno": "#FF9800", "Maligno": "#F44336"}.get(
            report.prediction_label, "#757575"
        )
        bin_color = "#F44336" if report.binary_label == "Sospechosa" else "#4CAF50"
        elements.append(Paragraph(
            f'Clasificación preliminar: <font color="{bin_color}"><b>{report.binary_label}</b></font>'
            f' &nbsp;|&nbsp; Confianza: <b>{report.binary_confidence * 100:.1f}%</b>',
            body_style,
        ))
        elements.append(Paragraph(
            f'Detalle en 3 clases: <font color="{pred_color}"><b>{report.prediction_label}</b></font>'
            f' (probabilidad {report.confidence * 100:.1f}%). Probabilidades softmax no calibradas: '
            "no representan certeza clínica.",
            body_style,
        ))

        # Tabla de probabilidades
        prob_header = ["Clase", "Probabilidad", "Barra"]
        prob_rows = [prob_header]
        for cls_name, prob in report.class_probabilities.items():
            bar_width = max(int(prob * 30), 0)
            bar = "█" * bar_width + "░" * (30 - bar_width)
            prob_rows.append([cls_name, f"{prob * 100:.1f}%", bar])

        prob_table = Table(prob_rows, colWidths=[4 * cm, 3 * cm, 9 * cm])
        prob_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0D47A1")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#BBDEFB")),
            ("ALIGN", (1, 0), (1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("FONTNAME", (2, 1), (2, -1), "Courier"),
        ]))
        elements.append(prob_table)
        elements.append(Spacer(1, 10))

        # ── Evaluación BI-RADS ──
        elements.append(Paragraph("Equivalencia BI-RADS orientativa (heurística, no es evaluación radiológica)", section_style))
        elements.append(Paragraph(
            f'Equivalencia: <font color="{report.birads_color}"><b>{report.birads_category}'
            f" — {report.birads_titulo}</b></font>",
            body_style,
        ))
        elements.append(Paragraph(report.birads_descripcion, body_style))
        elements.append(Spacer(1, 6))

        # ── Densidad Mamaria ──
        elements.append(Paragraph("Densidad estimada (experimental)", section_style))
        elements.append(Paragraph(f"<b>{report.density_label}</b> — la estimación de densidad acierta cerca del nivel de azar; no usar como dato clínico.", body_style))
        elements.append(Spacer(1, 6))

        # ── Evaluación de Riesgo ──
        elements.append(Paragraph("Score compuesto (no es riesgo de cáncer)", section_style))
        elements.append(Paragraph(
            f'Score: <b>{report.risk_score * 100:.1f}%</b> &nbsp;|&nbsp; '
            f'Nivel del score: <font color="{report.risk_color}"><b>{report.risk_level}</b></font> '
            '(70 % P(Maligno) + 30 % densidad estimada)',
            body_style,
        ))
        elements.append(Spacer(1, 6))

        # ── Recomendaciones Clínicas ──
        elements.append(Paragraph("Conducta clínica", section_style))
        elements.append(Paragraph(report.recomendacion_clinica, body_style))
        elements.append(Spacer(1, 10))

        # ── Explicación para la Paciente ──
        elements.append(Paragraph("Información para la paciente", section_style))
        elements.append(Paragraph(report.explicacion_paciente, patient_style))
        elements.append(Spacer(1, 10))

        # ── Imágenes (si hay) ──
        has_images = False
        img_data = []
        for label, path_attr in [
            ("Imagen Original", report.original_image_path),
            ("Mapa de Calor (Grad-CAM)", report.heatmap_path),
            ("Superposición", report.overlay_path),
        ]:
            if path_attr and Path(path_attr).exists():
                has_images = True
                try:
                    img = RLImage(path_attr, width=5 * cm, height=5 * cm, kind="proportional")
                    img_data.append((label, img))
                except Exception:
                    pass

        if has_images:
            elements.append(Paragraph("Imágenes del análisis", section_style))
            if len(img_data) >= 2:
                row_imgs = [img for _, img in img_data]
                row_labels = [Paragraph(f"<b>{lbl}</b>", ParagraphStyle(
                    "ImgLabel", fontSize=8, alignment=TA_CENTER
                )) for lbl, _ in img_data]
                img_table = Table(
                    [row_imgs, row_labels],
                    colWidths=[5.5 * cm] * len(img_data),
                )
                img_table.setStyle(TableStyle([
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]))
                elements.append(img_table)
            else:
                for lbl, img in img_data:
                    elements.append(Paragraph(f"<b>{lbl}</b>", body_style))
                    elements.append(img)

            elements.append(Spacer(1, 10))

        # ── Disclaimer legal ──
        elements.append(Spacer(1, 20))
        elements.append(Paragraph("─" * 80, disclaimer_style))
        elements.append(Paragraph(
            f"<b>{AVISO_APOYO}</b> Los datos personales se tratan conforme a la Ley 1581 de 2012.",
            warning_style,
        ))
        elements.append(Paragraph(
            f"Generado por MammoAI v{report.model_version} | "
            f"{report.timestamp} | "
            f"ID: {report.report_id}",
            disclaimer_style,
        ))

        # Construir PDF
        doc.build(elements)
        return os.path.abspath(output_path)

    # ── Generación HTML ────────────────────────
    def generate_html(
        self,
        report: ReportData,
        output_path: Optional[str] = None,
        template_path: Optional[str] = None,
    ) -> str:
        """
        Genera un reporte clínico en formato HTML usando plantilla Jinja2.

        Args:
            report: Datos del reporte.
            output_path: Ruta de salida del HTML.
            template_path: Ruta a la plantilla Jinja2.

        Returns:
            Ruta absoluta del archivo HTML generado, o cadena HTML si output_path es None.
        """
        if template_path and Path(template_path).exists():
            template_dir = str(Path(template_path).parent)
            template_name = Path(template_path).name
            env = Environment(loader=FileSystemLoader(template_dir), autoescape=True)
            template = env.get_template(template_name)
        else:
            # Plantilla embebida de respaldo
            template_str = self._get_fallback_template()
            env = Environment(loader=BaseLoader(), autoescape=True)
            template = env.from_string(template_str)

        html_content = template.render(report=report, aviso=AVISO_APOYO)

        if output_path is None:
            output_path = str(self._output_dir / f"reporte_{report.report_id}.html")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as fh:
            fh.write(html_content)

        return os.path.abspath(output_path)

    @staticmethod
    def _get_fallback_template() -> str:
        """Devuelve una plantilla HTML de respaldo embebida en el código."""
        return """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<title>Reporte MammoAI - {{ report.report_id }}</title>
<style>
body{font-family:Arial,sans-serif;margin:0;padding:20px;background:#fafafa;color:#212121}
.container{max-width:900px;margin:0 auto;background:#fff;padding:40px;box-shadow:0 2px 8px rgba(0,0,0,.1)}
.header{text-align:center;border-bottom:3px solid #0D47A1;padding-bottom:20px;margin-bottom:30px}
.header h1{color:#0D47A1;margin:0;font-size:28px}
.header p{color:#546E7A;margin:5px 0 0}
.section{margin-bottom:25px}
.section h2{color:#0D47A1;border-left:4px solid #0D47A1;padding-left:10px;font-size:18px}
.badge{display:inline-block;padding:6px 16px;border-radius:4px;color:#fff;font-weight:bold;font-size:14px}
.info-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.info-item{background:#f5f5f5;padding:10px;border-radius:4px}
.info-item label{font-weight:bold;color:#546E7A;font-size:12px;display:block}
.patient-box{background:#E8F5E9;border:1px solid #4CAF50;border-radius:8px;padding:20px;margin:15px 0}
.disclaimer{background:#FFEBEE;border:1px solid #F44336;border-radius:4px;padding:15px;font-size:11px;color:#B71C1C;margin-top:30px}
.footer{text-align:center;color:#9E9E9E;font-size:11px;margin-top:20px;padding-top:15px;border-top:1px solid #eee}
.demo-banner{background:#FF6F00;color:#fff;text-align:center;padding:10px;font-weight:bold;border-radius:4px;margin-bottom:20px}
</style>
</head>
<body>
<div class="container">
<div class="header">
<h1>MammoAI</h1>
<p>Pre-reporte de apoyo generado por IA · No es un diagnóstico</p>
</div>
{% if report.is_demo %}<div class="demo-banner">MODO DEMO — Resultados simulados</div>{% endif %}
<div class="section">
<h2>Información del pre-reporte</h2>
<div class="info-grid">
<div class="info-item"><label>ID Reporte</label>{{ report.report_id }}</div>
<div class="info-item"><label>Fecha</label>{{ report.timestamp }}</div>
<div class="info-item"><label>Paciente</label>{{ report.patient_id }}</div>
<div class="info-item"><label>Lateralidad</label>{{ report.laterality }}</div>
</div>
</div>
<div class="section">
<h2>Clasificación preliminar de la IA</h2>
<p><span class="badge" style="background:{{ '#F44336' if report.binary_label == 'Sospechosa' else '#4CAF50' }}">{{ report.binary_label }} — {{ '%.1f' % (report.binary_confidence * 100) }}%</span></p>
<p>Detalle en 3 clases: {{ report.prediction_label }} ({{ '%.1f' % (report.confidence * 100) }}%). Probabilidades no calibradas.</p>
<p><b>{{ report.birads_category }}</b> (equivalencia orientativa) — {{ report.birads_titulo }}</p>
<p>{{ report.birads_descripcion }}</p>
</div>
<div class="section">
<h2>Densidad estimada (experimental)</h2><p>{{ report.density_label }}</p>
</div>
<div class="section">
<h2>Score compuesto (no es riesgo de cáncer)</h2>
<p>Puntuación: <b>{{ report.risk_score | round(2) | float * 100 }}%</b> — Nivel: <span style="color:{{ report.risk_color }};font-weight:bold">{{ report.risk_level }}</span></p>
</div>
<div class="section">
<h2>Conducta clínica</h2><p>{{ report.recomendacion_clinica }}</p>
</div>
<div class="section">
<h2>Para la paciente</h2>
<div class="patient-box">{{ report.explicacion_paciente }}</div>
</div>
<div class="disclaimer">
<b>{{ aviso }}</b>
</div>
<div class="footer">MammoAI v{{ report.model_version }} | {{ report.timestamp }} | ID: {{ report.report_id }}</div>
</div>
</body>
</html>"""

    # ── Generación PDF en memoria ──────────────
    def generate_pdf_bytes(self, report: ReportData) -> bytes:
        """
        Genera un PDF en memoria y devuelve los bytes.

        Args:
            report: Datos del reporte.

        Returns:
            Bytes del archivo PDF generado.
        """
        buffer = io.BytesIO()
        temp_path = str(self._output_dir / f"_tmp_{report.report_id}.pdf")
        self.generate_pdf(report, output_path=temp_path)
        with open(temp_path, "rb") as fh:
            pdf_bytes = fh.read()
        try:
            os.remove(temp_path)
        except OSError:
            pass
        return pdf_bytes

    # ── Generación HTML en memoria ─────────────
    def generate_html_string(self, report: ReportData, template_path: Optional[str] = None) -> str:
        """
        Genera el HTML del reporte como cadena en memoria.

        Args:
            report: Datos del reporte.
            template_path: Ruta a la plantilla Jinja2.

        Returns:
            Cadena HTML del reporte.
        """
        if template_path and Path(template_path).exists():
            template_dir = str(Path(template_path).parent)
            template_name = Path(template_path).name
            env = Environment(loader=FileSystemLoader(template_dir), autoescape=True)
            template = env.get_template(template_name)
        else:
            template_str = self._get_fallback_template()
            env = Environment(loader=BaseLoader(), autoescape=True)
            template = env.from_string(template_str)

        return template.render(report=report, aviso=AVISO_APOYO)
