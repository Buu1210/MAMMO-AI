"""
Manejo de archivos DICOM nativos para MammoAI.

Proporciona:

  * Lectura de archivos DICOM con ``pydicom``.
  * Extracción de lateralidad (L/R) y vista (CC/MLO) desde los tags
    estándar de mamografía.
  * Normalización de la ventana radiológica: RescaleSlope/Intercept,
    WindowCenter/WindowWidth (VOI LUT) y corrección de inversión
    fotométrica MONOCHROME1.
  * Conversión a imagen ``uint8`` lista para visualización o inferencia.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import cv2
import numpy as np
from loguru import logger

from src.config import Config
from src.utils import setup_logging

DICOM_EXTENSIONS = {".dcm", ".dicom"}


# ====================================================================== #
#  Metadatos
# ====================================================================== #

@dataclass
class DICOMMetadata:
    """Metadatos relevantes extraídos de un archivo DICOM de mamografía."""

    laterality: Optional[str] = None        # "L" | "R"
    view: Optional[str] = None              # "CC" | "MLO" | otro
    patient_id: Optional[str] = None
    study_date: Optional[str] = None
    modality: Optional[str] = None
    manufacturer: Optional[str] = None
    rows: int = 0
    cols: int = 0
    bits_stored: int = 0
    pixel_spacing: Optional[Tuple[float, float]] = None
    photometric: Optional[str] = None
    window_center: Optional[float] = None
    window_width: Optional[float] = None
    rescale_slope: float = 1.0
    rescale_intercept: float = 0.0
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "laterality": self.laterality,
            "view": self.view,
            "patient_id": self.patient_id,
            "study_date": self.study_date,
            "modality": self.modality,
            "manufacturer": self.manufacturer,
            "rows": self.rows,
            "cols": self.cols,
            "bits_stored": self.bits_stored,
            "pixel_spacing": self.pixel_spacing,
            "photometric": self.photometric,
            "window_center": self.window_center,
            "window_width": self.window_width,
            "rescale_slope": self.rescale_slope,
            "rescale_intercept": self.rescale_intercept,
        }


@dataclass
class DicomImage:
    """Imagen DICOM decodificada con su metadata asociada."""

    pixel_array: np.ndarray
    metadata: DICOMMetadata

    def to_rgb(self) -> np.ndarray:
        """Convierte la imagen en escala de grises a RGB ``uint8``."""
        gray = np.asarray(self.pixel_array, dtype=np.uint8)
        if gray.ndim == 3:
            gray = gray.squeeze()
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)


# ====================================================================== #
#  Extracción de metadatos
# ====================================================================== #

def load_dicom(path: Union[str, Path]) -> Any:
    """
    Lee un archivo DICOM y devuelve el ``Dataset`` de pydicom.

    Raises:
        ImportError: Si ``pydicom`` no está instalado.
        FileNotFoundError: Si el archivo no existe.
    """
    try:
        import pydicom
    except ImportError as exc:
        raise ImportError(
            "pydicom es necesario para leer archivos DICOM. "
            "Instálalo con: pip install pydicom"
        ) from exc

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Archivo DICOM no encontrado: {p}")
    return pydicom.dcmread(str(p))


def _normalize_laterality(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = str(value).strip().upper()
    if v.startswith("L"):
        return "L"
    if v.startswith("R"):
        return "R"
    return None


def extract_laterality(ds: Any) -> Optional[str]:
    """
    Extrae la lateralidad (L/R) del DICOM.

    Consulta los tags ``ImageLaterality`` (0x0020,0x0062) y
    ``Laterality`` (0x0020,0x0060), normalizando a ``"L"`` o ``"R"``.
    Devuelve ``None`` si la información no está disponible (p. ej.
    estudios bilaterales).
    """
    for attr in ("ImageLaterality", "Laterality"):
        val = getattr(ds, attr, None)
        result = _normalize_laterality(str(val) if val else None)
        if result:
            return result
    return None


def extract_view(ds: Any) -> Optional[str]:
    """
    Extrae la vista radiológica (CC/MLO) del DICOM.

    Consulta el tag ``ViewPosition`` (0x0018,0x5101) y normaliza
    valores comunes ("CC", "MLO", "ML", "LM", "MLO-LM", …).
    """
    view = getattr(ds, "ViewPosition", None)
    if not view:
        return None
    v = str(view).strip().upper()
    if "MLO" in v or v in ("ML", "LM", "XCCL", "LMO"):
        return "MLO"
    if "CC" in v:
        return "CC"
    return v


def _first_value(value: Any) -> Optional[float]:
    """Obtiene el primer elemento de un valor (incluye MultiValue de pydicom)."""
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        try:
            return float(value)
        except ValueError:
            return None
    try:
        first = value[0]
    except (TypeError, IndexError, KeyError):
        first = value
    try:
        return float(first)
    except (TypeError, ValueError):
        return None


def read_metadata(ds: Any) -> DICOMMetadata:
    """
    Extrae los metadatos relevantes de un ``Dataset`` DICOM.

    Args:
        ds: ``Dataset`` de pydicom.

    Returns:
        Instancia de ``DICOMMetadata`` poblada.
    """
    pixel_spacing = getattr(ds, "PixelSpacing", None)
    spacing: Optional[Tuple[float, float]] = None
    if pixel_spacing is not None and len(pixel_spacing) >= 2:
        try:
            spacing = (float(pixel_spacing[0]), float(pixel_spacing[1]))
        except (TypeError, ValueError):
            spacing = None

    return DICOMMetadata(
        laterality=extract_laterality(ds),
        view=extract_view(ds),
        patient_id=str(getattr(ds, "PatientID", "") or "") or None,
        study_date=str(getattr(ds, "StudyDate", "") or "") or None,
        modality=str(getattr(ds, "Modality", "") or "") or None,
        manufacturer=str(getattr(ds, "Manufacturer", "") or "") or None,
        rows=int(getattr(ds, "Rows", 0) or 0),
        cols=int(getattr(ds, "Columns", 0) or 0),
        bits_stored=int(getattr(ds, "BitsStored", 0) or 0),
        pixel_spacing=spacing,
        photometric=str(getattr(ds, "PhotometricInterpretation", "") or "") or None,
        window_center=_first_value(getattr(ds, "WindowCenter", None)),
        window_width=_first_value(getattr(ds, "WindowWidth", None)),
        rescale_slope=float(getattr(ds, "RescaleSlope", 1.0) or 1.0),
        rescale_intercept=float(getattr(ds, "RescaleIntercept", 0.0) or 0.0),
    )


# ====================================================================== #
#  Normalización de ventana radiológica
# ====================================================================== #

def apply_windowing(
    pixel_array: np.ndarray,
    ds: Any,
    out_bits: int = 8,
    percentile_range: Tuple[float, float] = (2.0, 98.0),
) -> np.ndarray:
    """
    Normaliza los píxeles DICOM a una ventana de visualización de 8/16 bits.

    Pasos:
      1. Aplica ``RescaleSlope`` / ``RescaleIntercept``.
      2. Invierte valores si la interpretación fotométrica es MONOCHROME1.
      3. Si existen ``WindowCenter``/``WindowWidth`` aplica la VOI LUT
         lineal; en caso contrario usa un recorte por percentiles.

    Args:
        pixel_array: Array crudo de píxeles ``(H, W)``.
        ds: ``Dataset`` DICOM con la metadata de ventana.
        out_bits: Profundidad de salida (8 o 16).
        percentile_range: Percentiles (bajo, alto) para el fallback
                          sin ventana DICOM.

    Returns:
        Array normalizado ``uint8`` (o ``uint16`` si ``out_bits=16``).
    """
    arr = pixel_array.astype(np.float64)

    slope = float(getattr(ds, "RescaleSlope", 1.0) or 1.0)
    intercept = float(getattr(ds, "RescaleIntercept", 0.0) or 0.0)
    arr = arr * slope + intercept

    photometric = str(getattr(ds, "PhotometricInterpretation", "MONOCHROME2"))
    if photometric == "MONOCHROME1":
        arr = arr.max() - arr

    window_center = _first_value(getattr(ds, "WindowCenter", None))
    window_width = _first_value(getattr(ds, "WindowWidth", None))

    if window_center is not None and window_width is not None and window_width > 1e-6:
        low = window_center - window_width / 2.0
        high = window_center + window_width / 2.0
        arr = np.clip((arr - low) / (high - low), 0.0, 1.0)
    else:
        p_low, p_high = np.percentile(arr, percentile_range)
        if p_high - p_low > 1e-6:
            arr = np.clip((arr - p_low) / (p_high - p_low), 0.0, 1.0)
        else:
            arr = np.zeros_like(arr)

    if out_bits == 8:
        return np.round(arr * 255.0).clip(0, 255).astype(np.uint8)
    return np.round(arr * (2 ** out_bits - 1)).clip(0, 2 ** out_bits - 1).astype(np.uint16)


# ====================================================================== #
#  Handler principal
# ====================================================================== #

class DicomHandler:
    """
    Lector de archivos DICOM de mamografía con normalización radiológica.

    Args:
        config: Instancia de ``Config`` (o ``None`` para el singleton).
        apply_window: Si ``True`` aplica la VOI LUT / ventana radiológica.
        output_bits: Profundidad de salida de la imagen normalizada.
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        apply_window: bool = True,
        output_bits: int = 8,
    ) -> None:
        self.config = config or Config()
        self.apply_window = apply_window
        self.output_bits = output_bits

    def read(self, path: Union[str, Path]) -> DicomImage:
        """
        Lee un archivo DICOM y devuelve la imagen normalizada con metadata.

        Args:
            path: Ruta al archivo DICOM.

        Returns:
            Instancia de ``DicomImage`` con ``pixel_array`` normalizado.
        """
        ds = load_dicom(path)
        metadata = read_metadata(ds)

        raw = ds.pixel_array
        if raw is None:
            raise ValueError(f"El DICOM no contiene píxeles: {path}")

        if self.apply_window:
            image = apply_windowing(raw, ds, out_bits=self.output_bits)
        else:
            image = raw

        metadata.raw["sop_instance_uid"] = str(
            getattr(ds, "SOPInstanceUID", "") or ""
        )
        return DicomImage(pixel_array=image, metadata=metadata)

    def read_as_png(
        self, path: Union[str, Path], output_path: Optional[Union[str, Path]] = None
    ) -> np.ndarray:
        """
        Lee un DICOM y opcionalmente guarda la versión normalizada como PNG.

        Returns:
            Array ``uint8`` ``(H, W)`` con la imagen normalizada.
        """
        result = self.read(path)
        gray = np.asarray(result.pixel_array, dtype=np.uint8)
        if output_path is not None:
            out = Path(output_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(out), gray)
            logger.info("DICOM convertido a PNG en {p}", p=out)
        return gray


def read_dicom_image(
    path: Union[str, Path], apply_window: bool = True
) -> Tuple[np.ndarray, DICOMMetadata]:
    """
    Función de conveniencia: lee un DICOM y devuelve imagen + metadata.

    Args:
        path: Ruta al archivo DICOM.
        apply_window: Si ``True`` normaliza con la ventana radiológica.

    Returns:
        Tupla ``(pixel_array uint8, DICOMMetadata)``.
    """
    handler = DicomHandler(apply_window=apply_window)
    result = handler.read(path)
    return result.pixel_array, result.metadata


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para inspeccionar un archivo DICOM."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Lectura e inspección de archivos DICOM"
    )
    parser.add_argument("dicom", help="Ruta al archivo DICOM")
    parser.add_argument("--output", default=None, help="PNG de salida (opcional)")
    args = parser.parse_args()

    setup_logging()
    handler = DicomHandler()
    result = handler.read(args.dicom)
    md = result.metadata

    print(f"Archivo       : {args.dicom}")
    print(f"Lateralidad   : {md.laterality or 'N/D'}")
    print(f"Vista         : {md.view or 'N/D'}")
    print(f"Modalidad     : {md.modality or 'N/D'}")
    print(f"Dimensiones   : {md.rows} x {md.cols} ({md.bits_stored} bits)")
    print(f"Pixel spacing : {md.pixel_spacing or 'N/D'}")
    print(f"Ventana       : C={md.window_center} W={md.window_width}")
    print(f"Fotométrica   : {md.photometric or 'N/D'}")

    if args.output:
        handler.read_as_png(args.dicom, args.output)
        print(f"PNG guardado  : {Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
