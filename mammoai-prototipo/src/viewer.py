from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

MAX_BYTES = 100 * 1024 * 1024
MAX_PIXELS = 32_000_000
EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".dcm", ".dicom"}
PRESETS = ("Estándar", "Tejido denso", "Microcalcificaciones · realce de detalle")


@dataclass
class ViewerImage:
    pixels: np.ndarray
    default: np.ndarray
    is_dicom: bool = False
    monochrome1: bool = False
    center: float = 127.5
    width: float = 255.0
    laterality: str | None = None
    view: str | None = None
    laterality_source: str | None = None
    laterality_issue: str | None = None


def _dicom_laterality(dataset: Any) -> tuple[str | None, str | None, str | None]:
    values = []
    image_side = str(getattr(dataset, "ImageLaterality", "") or "").strip().upper()
    if image_side:
        values.append(("DICOM · ImageLaterality", image_side))
    for group_name in ("SharedFunctionalGroupsSequence", "PerFrameFunctionalGroupsSequence"):
        for group in getattr(dataset, group_name, []):
            for anatomy in getattr(group, "FrameAnatomySequence", []):
                side = str(getattr(anatomy, "FrameLaterality", "") or "").strip().upper()
                if side:
                    values.append((f"DICOM · {group_name}/FrameLaterality", side))
    study_side = str(getattr(dataset, "Laterality", "") or "").strip().upper()
    # Una serie bilateral puede contener una imagen unilateral bien identificada.
    if study_side and (not values or study_side != "B"):
        values.append(("DICOM · Laterality", study_side))
    if not values:
        return None, None, None
    sources = " / ".join(dict.fromkeys(source for source, _ in values))
    sides = {side for _, side in values}
    if not sides <= {"L", "R", "B", "U"}:
        return None, sources, "El archivo contiene un valor de lateralidad no compatible. Confirma el lado manualmente."
    if len(sides) > 1:
        return None, sources, "Los metadatos DICOM de lateralidad son contradictorios. Confirma el lado manualmente."
    side = next(iter(sides))
    if side not in {"L", "R"}:
        return None, sources, "El archivo no identifica una mama unilateral (bilateral o no especificada). Confirma el lado manualmente."
    return side, sources, None


def laterality_metadata(content: bytes, filename: str) -> tuple[str | None, str | None, str | None]:
    if Path(filename).suffix.lower() in {".dcm", ".dicom"}:
        import pydicom

        try:
            dataset = pydicom.dcmread(io.BytesIO(content), stop_before_pixels=True)
        except (pydicom.errors.InvalidDicomError, OSError, ValueError, EOFError):
            return None, None, "No se pudieron leer los metadatos DICOM. Confirma el lado manualmente."
        return _dicom_laterality(dataset)
    from src.metadata_lookup import lookup_laterality_by_hash

    try:
        side = lookup_laterality_by_hash(hashlib.md5(content).hexdigest())
    except (OSError, ValueError, TypeError, AttributeError):
        return None, None, "El índice local de lateralidad no está disponible. Confirma el lado manualmente."
    if side in ("L", "R"):
        return side, "Índice local CBIS-DDSM · coincidencia de contenido", None
    return None, None, None


def _byte_scale(pixels: np.ndarray) -> np.ndarray:
    low, high = float(pixels.min()), float(pixels.max())
    if high <= low:
        return np.zeros(pixels.shape, dtype=np.uint8)
    return np.clip((pixels - low) / (high - low) * 255, 0, 255).round().astype(np.uint8)


def decode_upload(content: bytes, filename: str) -> ViewerImage:
    suffix = Path(filename).suffix.lower()
    if suffix not in EXTENSIONS or not content or len(content) > MAX_BYTES:
        raise ValueError("Usa una imagen PNG, JPEG, TIFF o DICOM de hasta 100 MB.")
    try:
        if suffix in {".dcm", ".dicom"}:
            import pydicom
            from pydicom.pixels import apply_modality_lut, apply_voi_lut

            ds = pydicom.dcmread(io.BytesIO(content))
            if int(getattr(ds, "NumberOfFrames", 1)) != 1:
                raise ValueError("Este visor admite DICOM de una sola imagen, no tomosíntesis.")
            if int(ds.Rows) * int(ds.Columns) > MAX_PIXELS or int(getattr(ds, "SamplesPerPixel", 1)) != 1:
                raise ValueError("DICOM demasiado grande o no monocromático.")
            photo = str(getattr(ds, "PhotometricInterpretation", ""))
            if photo not in {"MONOCHROME1", "MONOCHROME2"}:
                raise ValueError("La interpretación fotométrica no es compatible.")
            pixels = np.asarray(apply_modality_lut(ds.pixel_array, ds), dtype=np.float32)
            if pixels.ndim != 2 or not np.isfinite(pixels).all():
                raise ValueError("Los píxeles DICOM no son válidos.")
            default = _byte_scale(np.asarray(apply_voi_lut(pixels, ds), dtype=np.float32))
            mono1 = photo == "MONOCHROME1"
            if mono1:
                default = 255 - default
            center = getattr(ds, "WindowCenter", (float(pixels.max()) + float(pixels.min())) / 2)
            width = getattr(ds, "WindowWidth", max(1.0, float(np.ptp(pixels))))
            if hasattr(center, "__len__") and not isinstance(center, str):
                center = center[0]
            if hasattr(width, "__len__") and not isinstance(width, str):
                width = width[0]
            laterality, source, issue = _dicom_laterality(ds)
            return ViewerImage(pixels, default, True, mono1, float(center), max(1.0, float(width)),
                               laterality, str(getattr(ds, "ViewPosition", "")) or None,
                               laterality_source=source, laterality_issue=issue)
        with Image.open(io.BytesIO(content)) as image:
            if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Usa una imagen de un solo cuadro y hasta 32 megapíxeles.")
            expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}
            if image.format != expected[suffix]:
                raise ValueError("El contenido no coincide con la extensión del archivo.")
            image.load()
            values = np.asarray(image)
            if values.ndim == 3:
                values = np.asarray(image.convert("L"))
            pixels = values.astype(np.float32)
            if pixels.ndim != 2 or not np.isfinite(pixels).all():
                raise ValueError("La imagen no contiene píxeles válidos.")
            default = values.astype(np.uint8) if values.dtype == np.uint8 else _byte_scale(pixels)
            laterality, source, issue = laterality_metadata(content, filename)
            return ViewerImage(pixels, default, center=(float(pixels.max()) + float(pixels.min())) / 2,
                               width=max(1.0, float(np.ptp(pixels))), laterality=laterality,
                               laterality_source=source, laterality_issue=issue)
    except (ValueError, Image.DecompressionBombError):
        raise
    except Exception as exc:
        raise ValueError("No se pudo decodificar la imagen. Comprueba el archivo y, para DICOM, su códec.") from exc


def window_image(image: ViewerImage, center: float | None = None, width: float | None = None,
                 preset: str = "Estándar", invert: bool = False) -> np.ndarray:
    if center is None and width is None:
        gray = image.default.copy()
    else:
        c = image.center if center is None else float(center)
        w = image.width if width is None else float(width)
        if not np.isfinite(c) or not np.isfinite(w) or w < 1:
            raise ValueError("Nivel finito y ancho de ventana de al menos 1 requeridos.")
        if w == 1:
            gray = (image.pixels > c - 0.5).astype(np.uint8) * 255
        else:
            gray = np.clip(((image.pixels - (c - 0.5)) / (w - 1) + 0.5) * 255, 0, 255).round().astype(np.uint8)
        if image.monochrome1:
            gray = 255 - gray
    if preset == PRESETS[1]:
        gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    elif preset == PRESETS[2]:
        blurred = cv2.GaussianBlur(gray, (0, 0), 1.2)
        gray = cv2.addWeighted(gray, 1.8, blurred, -0.8, 0)
    elif preset != PRESETS[0]:
        raise ValueError("Preset desconocido.")
    if invert:
        gray = 255 - gray
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)


def blend_cam(rgb: np.ndarray, cam: np.ndarray | None, alpha: float) -> np.ndarray:
    if not np.isfinite(alpha) or not 0 <= alpha <= 1:
        raise ValueError("La opacidad debe estar entre 0 y 1.")
    if cam is None or alpha == 0:
        return rgb.copy()
    if cam.ndim != 2 or not np.isfinite(cam).all():
        raise ValueError("Mapa de activación inválido.")
    if cam.shape != rgb.shape[:2]:
        cam = cv2.resize(cam, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)
    heat = cv2.applyColorMap((np.clip(cam, 0, 1) * 255).round().astype(np.uint8), cv2.COLORMAP_JET)
    heat = cv2.cvtColor(heat, cv2.COLOR_BGR2RGB)
    return ((1 - alpha) * rgb.astype(np.float32) + alpha * heat.astype(np.float32)).round().astype(np.uint8)
