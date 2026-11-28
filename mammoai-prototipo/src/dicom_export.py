"""
Exportación de resultados MammoAI a objetos DICOM.

Genera dos tipos de objetos interoperables con PACS:

  * **Secondary Capture Image Storage** (SOP 1.2.840.10008.5.1.4.1.1.7):
    imagen derivada (p. ej. la mamografía con el mapa de calor Grad-CAM
    superpuesto) con metadata mamográfica (lateralidad, vista).
  * **Basic Text Structured Report** (SOP 1.2.840.10008.5.1.4.1.1.88.11):
    pre-reporte estructurado con clasificación IA, densidad ACR, BI-RADS,
    riesgo y recomendación. Se emite con ``VerificationFlag=UNVERIFIED``
    porque requiere la validación de un radiólogo.

Ambos tipos salen desidentificados (``PatientIdentityRemoved=YES``,
``PatientID`` pseudonimizado si se proporciona el original) y con UIDs
nuevos bajo la raíz MammoAI (``2.25.`` no aplica aquí: son objetos
nuevos, no derivados de un estudio original).

Uso:
    python -m src.dicom_export sc overlay.png --output overlay.dcm
    python -m src.dicom_export sr --prediction 2 --confidence 0.93 ...
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Union

from loguru import logger

from src.config import Config
from src.utils import ensure_dir, setup_logging

# SOP Classes de salida
SECONDARY_CAPTURE_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.7"
BASIC_TEXT_SR_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.88.11"

# Raíz UID propia (bajo 1.2.826.0.1.3680043 = raíz de pydicom)
MAMMOAI_UID_ROOT = "1.2.826.0.1.3680043.10.741"

MAMMOAI_MODEL_NAME = "MammoAI SC Export"
MAMMOAI_VERSION = "1.0.0"


# ====================================================================== #
#  Utilidades internas
# ====================================================================== #

def _pydicom():
    try:
        import pydicom
    except ImportError as exc:
        raise ImportError(
            "pydicom es necesario para la exportación DICOM. "
            "Instálalo con: pip install pydicom"
        ) from exc
    return pydicom


def _new_uid(pydicom: Any) -> str:
    return pydicom.uid.generate_uid(prefix=MAMMOAI_UID_ROOT)


def _file_meta(pydicom: Any, sop_class: str, sop_instance: str) -> Any:
    """Construye el File Meta Information para guardar con ``save_as``."""
    meta = pydicom.dataset.FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = sop_instance
    meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
    meta.ImplementationClassUID = pydicom.uid.PYDICOM_IMPLEMENTATION_UID
    meta.ImplementationVersionName = "MAMMOAI_" + MAMMOAI_VERSION
    return meta


def _code_item(value: str, scheme: str, meaning: str) -> Any:
    """Crea un ítem de ConceptNameCodeSequence."""
    pydicom = _pydicom()
    item = pydicom.dataset.Dataset()
    item.CodeValue = value
    item.CodingSchemeDesignator = scheme
    item.CodeMeaning = meaning
    return item


def _get(report: Any, key: str, default: Any = None) -> Any:
    """Lee un campo de un ``ReportData`` (atributos) o de un dict."""
    if isinstance(report, dict):
        return report.get(key, default)
    return getattr(report, key, default)


def _profile_label() -> str:
    from src.deidentify import PROFILE_LABEL

    return PROFILE_LABEL


# ====================================================================== #
#  Secondary Capture
# ====================================================================== #

def export_secondary_capture(
    image: Any,
    output_path: Union[str, Path],
    patient_id: Optional[str] = None,
    laterality: Optional[str] = None,
    view: Optional[str] = None,
    series_description: str = "MammoAI Secondary Capture",
    config: Optional[Config] = None,
) -> Path:
    """
    Exporta una imagen como DICOM Secondary Capture (8 bits).

    Args:
        image: Array numpy ``(H, W)`` (grises) o ``(H, W, 3)`` (RGB) uint8.
        output_path: Ruta del archivo ``.dcm`` de salida.
        patient_id: Identificador de paciente (se emite tal cual; el
                    llamante debe pasar un valor ya anonimizado).
        laterality: Lateralidad mamográfica (``"L"`` / ``"R"``).
        view: Vista radiológica (``"CC"`` / ``"MLO"``).
        series_description: Descripción de la serie DICOM.
        config: Instancia de ``Config`` (no usada directamente; se acepta
                por compatibilidad con el resto de módulos).

    Returns:
        ``Path`` del objeto DICOM creado.
    """
    import numpy as np

    pydicom = _pydicom()
    arr = np.asarray(image)
    if arr.ndim == 2:
        arr = arr[..., None]
    if arr.ndim != 3 or arr.shape[2] not in (1, 3):
        raise ValueError(
            "La imagen debe ser (H, W) en grises o (H, W, 3) en RGB"
        )
    arr = np.asarray(arr, dtype=np.uint8)

    is_rgb = arr.shape[2] == 3
    rows, cols = arr.shape[0], arr.shape[1]

    sop_instance = _new_uid(pydicom)
    now = datetime.now()

    ds = pydicom.dataset.Dataset()
    ds.file_meta = _file_meta(pydicom, SECONDARY_CAPTURE_SOP_CLASS, sop_instance)
    ds.is_little_endian = True
    ds.is_implicit_VR = False

    ds.SOPClassUID = SECONDARY_CAPTURE_SOP_CLASS
    ds.SOPInstanceUID = sop_instance
    ds.StudyInstanceUID = _new_uid(pydicom)
    ds.SeriesInstanceUID = _new_uid(pydicom)

    ds.StudyDate = now.strftime("%Y%m%d")
    ds.StudyTime = now.strftime("%H%M%S")
    ds.SeriesDate = now.strftime("%Y%m%d")
    ds.SeriesTime = now.strftime("%H%M%S")
    ds.ContentDate = now.strftime("%Y%m%d")
    ds.ContentTime = now.strftime("%H%M%S")
    ds.AccessionNumber = ""

    ds.Modality = "OT"
    ds.ConversionType = "WSD"
    ds.StudyDescription = "MammoAI Secondary Capture"
    ds.SeriesDescription = series_description
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1

    # Paciente desidentificado
    ds.PatientName = "ANONYMOUS"
    ds.PatientID = patient_id or "MAM-ANON"
    ds.PatientBirthDate = "19000101"
    ds.PatientSex = "O"
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = _profile_label()

    # Contexto mamográfico (si se conoce)
    if laterality:
        ds.ImageLaterality = laterality
    if view:
        ds.ViewPosition = view

    ds.DateOfSecondaryCapture = now.strftime("%Y%m%d")
    ds.TimeOfSecondaryCapture = now.strftime("%H%M%S")

    ds.Manufacturer = "MammoAI"
    ds.ManufacturerModelName = MAMMOAI_MODEL_NAME
    ds.SoftwareVersions = MAMMOAI_VERSION
    ds.ImageType = ["DERIVED", "SECONDARY"]

    ds.SamplesPerPixel = 3 if is_rgb else 1
    ds.PhotometricInterpretation = "RGB" if is_rgb else "MONOCHROME2"
    ds.Rows = int(rows)
    ds.Columns = int(cols)
    ds.BitsAllocated = 8
    ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    if is_rgb:
        ds.PlanarConfiguration = 0
        ds.PixelData = arr.tobytes()
    else:
        gray = arr[..., 0]
        p_low, p_high = np.percentile(gray, (2.0, 98.0))
        ds.WindowCenter = int(round((float(p_low) + float(p_high)) / 2.0))
        ds.WindowWidth = max(int(round(float(p_high) - float(p_low))), 1)
        ds.PixelData = gray.tobytes()

    out = Path(output_path)
    ensure_dir(out.parent)
    ds.save_as(str(out), write_like_original=False)
    logger.info(
        "DICOM Secondary Capture exportado en {p} ({w}x{h}, {ph})",
        p=out,
        w=cols,
        h=rows,
        ph=ds.PhotometricInterpretation,
    )
    return out


# ====================================================================== #
#  Structured Report (Basic Text)
# ====================================================================== #

def export_structured_report(
    report: Any,
    output_path: Union[str, Path],
    patient_id: Optional[str] = None,
    laterality: Optional[str] = None,
    source_study_uid: Optional[str] = None,
    source_series_uid: Optional[str] = None,
    source_sop_class_uid: Optional[str] = None,
    source_sop_instance_uid: Optional[str] = None,
    config: Optional[Config] = None,
) -> Path:
    """
    Exporta un pre-reporte como DICOM Structured Report (Basic Text).

    Args:
        report: ``ReportData`` de ``src.report_generator`` o un dict con
                las claves ``prediction_label``, ``confidence``,
                ``density_label``, ``birads_category``, ``risk_level``,
                ``risk_score``, ``recomendacion_clinica`` e ``is_demo``.
        output_path: Ruta del archivo ``.dcm`` de salida.
        patient_id: Identificador de paciente ya anonimizado.
        laterality: Lateralidad (``"L"`` / ``"R"``).
        source_*: Referencia al objeto original del que deriva el SR
                  (SOP Instance Reference). Opcional; si se omite el
                  documento no referencia evidencia.
        config: Instancia de ``Config`` (reservado).

    Returns:
        ``Path`` del objeto DICOM creado.
    """
    pydicom = _pydicom()
    sop_instance = _new_uid(pydicom)
    now = datetime.now()

    label = str(_get(report, "prediction_label", "Normal"))
    confidence = float(_get(report, "confidence", 0.0) or 0.0)
    density_label = str(_get(report, "density_label", ""))
    birads = str(_get(report, "birads_category", ""))
    risk_level = str(_get(report, "risk_level", ""))
    risk_score = float(_get(report, "risk_score", 0.0) or 0.0)
    recomendacion = str(_get(report, "recomendacion_clinica", "") or "")

    ds = pydicom.dataset.Dataset()
    ds.file_meta = _file_meta(pydicom, BASIC_TEXT_SR_SOP_CLASS, sop_instance)
    ds.is_little_endian = True
    ds.is_implicit_VR = False

    ds.SOPClassUID = BASIC_TEXT_SR_SOP_CLASS
    ds.SOPInstanceUID = sop_instance
    ds.StudyInstanceUID = _new_uid(pydicom)
    ds.SeriesInstanceUID = _new_uid(pydicom)

    ds.StudyDate = now.strftime("%Y%m%d")
    ds.StudyTime = now.strftime("%H%M%S")
    ds.SeriesDate = now.strftime("%Y%m%d")
    ds.SeriesTime = now.strftime("%H%M%S")
    ds.AccessionNumber = ""

    ds.Modality = "SR"
    ds.SpecificCharacterSet = "ISO_IR 192"  # UTF-8 (acentos en español)
    ds.SeriesDescription = "MammoAI Pre-Report"
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1

    ds.CompletionFlag = "PARTIAL"
    ds.VerificationFlag = "UNVERIFIED"  # requiere validación de un radiólogo
    ds.ContentDate = now.strftime("%Y%m%d")
    ds.ContentTime = now.strftime("%H%M%S")
    ds.InstanceCreationDate = now.strftime("%Y%m%d")
    ds.InstanceCreationTime = now.strftime("%H%M%S")

    # Paciente desidentificado
    ds.PatientName = "ANONYMOUS"
    ds.PatientID = patient_id or "MAM-ANON"
    ds.PatientBirthDate = "19000101"
    ds.PatientSex = "O"
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = _profile_label()
    if laterality:
        ds.Laterality = laterality

    ds.Manufacturer = "MammoAI"
    ds.ManufacturerModelName = "MammoAI SR Export"
    ds.SoftwareVersions = MAMMOAI_VERSION

    # --- Árbol de contenido ------------------------------------------- #
    root = pydicom.dataset.Dataset()
    root.ValueType = "CONTAINER"
    root.ContinuityOfContent = "SEPARATE"
    root.ConceptNameCodeSequence = [
        _code_item("55111", "IHE", "Current Procedure Descriptions")
    ]

    findings = pydicom.dataset.Dataset()
    findings.RelationshipType = "CONTAINS"
    findings.ValueType = "CONTAINER"
    findings.ContinuityOfContent = "SEPARATE"
    findings.ConceptNameCodeSequence = [
        _code_item("121070", "DCM", "Findings")
    ]

    texts = [
        f"Clasificación IA: {label} (confianza {confidence * 100:.1f}%)",
        f"Densidad mamaria: {density_label}" if density_label else "",
        f"Categoría BI-RADS: {birads}" if birads else "",
        f"Riesgo: {risk_level} (puntuación {risk_score:.2f})",
    ]
    if recomendacion:
        texts.append(f"Recomendación: {recomendacion}")
    texts.append(
        "Pre-reporte generado automáticamente por MammoAI; "
        "requiere validación de un radiólogo."
    )

    items = []
    for text in texts:
        if not text:
            continue
        item = pydicom.dataset.Dataset()
        item.RelationshipType = "CONTAINS"
        item.ValueType = "TEXT"
        item.ConceptNameCodeSequence = [_code_item("121071", "DCM", "Finding")]
        item.TextValue = text
        items.append(item)

    findings.ContentSequence = items
    root.ContentSequence = [findings]

    ds.ValueType = "CONTAINER"
    ds.ContinuityOfContent = "SEPARATE"
    ds.ConceptNameCodeSequence = root.ConceptNameCodeSequence
    ds.ContentSequence = [root]

    # --- Referencia al objeto original (opcional) ---------------------- #
    if source_sop_class_uid and source_sop_instance_uid and source_study_uid:
        ref_sop = pydicom.dataset.Dataset()
        ref_sop.ReferencedSOPClassUID = source_sop_class_uid
        ref_sop.ReferencedSOPInstanceUID = source_sop_instance_uid

        ref_series = pydicom.dataset.Dataset()
        ref_series.SeriesInstanceUID = source_series_uid or _new_uid(pydicom)
        ref_series.ReferencedSOPSequence = [ref_sop]

        ref_study = pydicom.dataset.Dataset()
        ref_study.StudyInstanceUID = source_study_uid
        ref_study.ReferencedSeriesSequence = [ref_series]

        ds.CurrentRequestedProcedureEvidenceSequence = [ref_study]

    out = Path(output_path)
    ensure_dir(out.parent)
    ds.save_as(str(out), write_like_original=False)
    logger.info("DICOM SR exportado en {p}", p=out)
    return out


# ====================================================================== #
#  CLI
# ====================================================================== #

def _read_image(path: Path) -> Any:
    """Lee una imagen tolerando rutas no ASCII en Windows."""
    import cv2
    import numpy as np

    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError(f"No se pudo leer la imagen: {path}")
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB) if img.ndim == 3 else img


def main() -> None:
    """Punto de entrada CLI para exportar resultados a DICOM."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Exportación de resultados a DICOM "
                    "(Secondary Capture / Structured Report)"
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    p_sc = sub.add_parser("sc", help="Exportar imagen como Secondary Capture")
    p_sc.add_argument("image", help="Imagen PNG/JPG (p. ej. overlay Grad-CAM)")
    p_sc.add_argument("--output", required=True, help="Archivo .dcm de salida")
    p_sc.add_argument("--patient-id", default=None, help="PatientID anonimizado")
    p_sc.add_argument("--laterality", default=None, help="Lateralidad (L/R)")
    p_sc.add_argument("--view", default=None, help="Vista (CC/MLO)")

    p_sr = sub.add_parser("sr", help="Exportar pre-reporte como DICOM SR")
    p_sr.add_argument("--output", required=True, help="Archivo .dcm de salida")
    p_sr.add_argument("--prediction", type=int, default=0,
                      help="Clase: 0=Normal 1=Benigno 2=Maligno")
    p_sr.add_argument("--confidence", type=float, default=0.0)
    p_sr.add_argument("--density", type=int, default=0, help="ACR: 0..3")
    p_sr.add_argument("--birads", default="BI-RADS 0")
    p_sr.add_argument("--risk-score", type=float, default=0.0)
    p_sr.add_argument("--risk-level", default="Bajo")
    p_sr.add_argument("--recommendation", default="")
    p_sr.add_argument("--patient-id", default=None)
    p_sr.add_argument("--laterality", default=None)

    args = parser.parse_args()
    setup_logging()

    if args.mode == "sc":
        image = _read_image(Path(args.image))
        out = export_secondary_capture(
            image,
            args.output,
            patient_id=args.patient_id,
            laterality=args.laterality,
            view=args.view,
        )
    else:
        labels = ["Normal", "Benigno", "Maligno"]
        densities = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]
        out = export_structured_report(
            {
                "prediction_label": labels[args.prediction],
                "confidence": args.confidence,
                "density_label": densities[args.density],
                "birads_category": args.birads,
                "risk_level": args.risk_level,
                "risk_score": args.risk_score,
                "recomendacion_clinica": args.recommendation,
                "is_demo": False,
            },
            args.output,
            patient_id=args.patient_id,
            laterality=args.laterality,
        )

    print(f"✅ DICOM exportado: {out.resolve()}")


if __name__ == "__main__":
    main()
