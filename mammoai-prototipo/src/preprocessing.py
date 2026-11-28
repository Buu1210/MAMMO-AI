"""
Módulo de preprocesamiento de imágenes para MammoAI.

Proporciona conversión DICOM→PNG, mejora de contraste CLAHE,
normalización y un pipeline completo de preprocesamiento por lotes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import cv2
import numpy as np
from loguru import logger

from src.config import Config
from src.utils import ensure_dir, list_files, timer


# ====================================================================== #
#  Conversión DICOM → PNG
# ====================================================================== #

def dicom_to_png(
    dicom_path: Union[str, Path],
    output_path: Optional[Union[str, Path]] = None,
    target_size: Optional[Tuple[int, int]] = None,
) -> np.ndarray:
    """
    Convierte un archivo DICOM a imagen PNG de 8 bits.

    Aplica corrección de inversión fotométrica y reescalado de ventana
    si la metadata correspondiente está presente en el DICOM.

    Args:
        dicom_path: Ruta al archivo DICOM de entrada.
        output_path: Ruta donde guardar el PNG. Si es ``None`` no se guarda.
        target_size: Tamaño ``(ancho, alto)`` al que redimensionar.
                     Si es ``None`` se conserva el tamaño original.

    Returns:
        Array NumPy ``uint8`` con la imagen convertida (escala de grises).

    Raises:
        ImportError: Si ``pydicom`` no está instalado.
        FileNotFoundError: Si el archivo DICOM no existe.
    """
    try:
        import pydicom
    except ImportError as exc:
        raise ImportError(
            "pydicom es necesario para la conversión DICOM. "
            "Instálalo con: pip install pydicom"
        ) from exc

    dicom_path = Path(dicom_path)
    if not dicom_path.exists():
        raise FileNotFoundError(f"Archivo DICOM no encontrado: {dicom_path}")

    ds = pydicom.dcmread(str(dicom_path))
    pixel_array = ds.pixel_array.astype(np.float64)

    # Aplicar RescaleSlope / RescaleIntercept si existen
    slope = getattr(ds, "RescaleSlope", 1.0)
    intercept = getattr(ds, "RescaleIntercept", 0.0)
    pixel_array = pixel_array * float(slope) + float(intercept)

    # Inversión fotométrica (MONOCHROME1 → valores invertidos)
    photometric = getattr(ds, "PhotometricInterpretation", "MONOCHROME2")
    if photometric == "MONOCHROME1":
        pixel_array = pixel_array.max() - pixel_array

    # Normalizar a 0-255
    p_min, p_max = pixel_array.min(), pixel_array.max()
    if p_max - p_min > 0:
        pixel_array = (pixel_array - p_min) / (p_max - p_min) * 255.0
    else:
        pixel_array = np.zeros_like(pixel_array)

    image = pixel_array.astype(np.uint8)

    # Redimensionar si se solicita
    if target_size is not None:
        image = cv2.resize(image, target_size, interpolation=cv2.INTER_LANCZOS4)

    # Guardar si se indica ruta de salida
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), image)
        logger.debug("DICOM convertido y guardado en {p}", p=out)

    return image


# ====================================================================== #
#  CLAHE (Contrast Limited Adaptive Histogram Equalization)
# ====================================================================== #

def apply_clahe(
    image: np.ndarray,
    clip_limit: float = 2.0,
    tile_grid_size: Tuple[int, int] = (8, 8),
) -> np.ndarray:
    """
    Aplica CLAHE para mejorar el contraste de una imagen médica.

    Si la imagen es a color (3 canales), se convierte a espacio L*a*b
    y se aplica CLAHE solo al canal de luminancia.

    Args:
        image: Imagen de entrada (escala de grises o BGR, ``uint8``).
        clip_limit: Umbral de recorte para el contraste adaptativo.
        tile_grid_size: Tamaño de la cuadrícula de tiles.

    Returns:
        Imagen con contraste mejorado (mismo número de canales que la entrada).
    """
    clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=tile_grid_size)

    if image.ndim == 2 or (image.ndim == 3 and image.shape[2] == 1):
        gray = image.squeeze() if image.ndim == 3 else image
        result = clahe.apply(gray)
        if image.ndim == 3:
            result = result[:, :, np.newaxis]
        return result

    # Imagen a color: aplicar CLAHE al canal L de L*a*b
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = clahe.apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# ====================================================================== #
#  Normalización
# ====================================================================== #

def normalize_image(
    image: np.ndarray,
    target_size: Tuple[int, int] = (384, 384),
    apply_clahe_flag: bool = True,
    clahe_clip: float = 2.0,
    clahe_grid: Tuple[int, int] = (8, 8),
) -> np.ndarray:
    """
    Pipeline de normalización de una sola imagen.

    Pasos:
      1. Conversión a escala de grises (si es necesario).
      2. Redimensionado al tamaño objetivo.
      3. Mejora de contraste CLAHE (opcional).
      4. Conversión a 3 canales (réplica).
      5. Normalización a ``float32`` en rango ``[0, 1]``.

    Args:
        image: Imagen de entrada ``uint8``.
        target_size: ``(ancho, alto)`` deseado.
        apply_clahe_flag: Si ``True`` se aplica CLAHE.
        clahe_clip: Parámetro ``clip_limit`` de CLAHE.
        clahe_grid: Tamaño de cuadrícula para CLAHE.

    Returns:
        Imagen normalizada ``float32`` de forma ``(H, W, 3)`` con valores
        en ``[0, 1]``.
    """
    # Paso 1: escala de grises
    if image.ndim == 3 and image.shape[2] == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    elif image.ndim == 3 and image.shape[2] == 1:
        gray = image.squeeze()
    else:
        gray = image

    # Paso 2: redimensionar
    gray = cv2.resize(gray, target_size, interpolation=cv2.INTER_LANCZOS4)

    # Paso 3: CLAHE
    if apply_clahe_flag:
        gray = apply_clahe(gray, clip_limit=clahe_clip, tile_grid_size=clahe_grid)

    # Paso 4: replicar a 3 canales
    rgb = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)

    # Paso 5: normalizar a [0, 1]
    normalized = rgb.astype(np.float32) / 255.0
    return normalized


# ====================================================================== #
#  Pipeline completo
# ====================================================================== #

def preprocess_image(
    image_path: Union[str, Path],
    config: Optional[Config] = None,
) -> np.ndarray:
    """
    Aplica el pipeline completo de preprocesamiento a una imagen.

    Soporta tanto archivos DICOM como formatos estándar (PNG, JPEG, TIFF).
    Usa parámetros de la configuración del proyecto.

    Args:
        image_path: Ruta a la imagen de entrada.
        config: Instancia de ``Config``. Si es ``None`` se crea/obtiene
                la instancia singleton.

    Returns:
        Imagen preprocesada ``float32`` de forma ``(H, W, 3)``.

    Raises:
        FileNotFoundError: Si la imagen no existe.
        ValueError: Si el formato no es soportado.
    """
    cfg = config or Config()
    pp = cfg.preprocessing_cfg

    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Imagen no encontrada: {path}")

    suffix = path.suffix.lower()
    dicom_extensions = {".dcm", ".dicom"}
    standard_extensions = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".pgm"}

    if suffix in dicom_extensions:
        image = dicom_to_png(path)
    elif suffix in standard_extensions:
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if image is None:
            raise ValueError(f"No se pudo leer la imagen: {path}")
    else:
        raise ValueError(
            f"Formato de imagen no soportado: '{suffix}'. "
            f"Formatos válidos: {dicom_extensions | standard_extensions}"
        )

    target_size = tuple(pp.get("resize", [384, 384]))
    result = normalize_image(
        image=image,
        target_size=target_size,
        apply_clahe_flag=pp.get("apply_clahe", True),
        clahe_clip=pp.get("clahe_clip_limit", 2.0),
        clahe_grid=tuple(pp.get("clahe_tile_grid", [8, 8])),
    )
    return result


# ====================================================================== #
#  Preprocesamiento por lotes
# ====================================================================== #

@timer
def batch_preprocess(
    input_dir: Union[str, Path],
    output_dir: Union[str, Path],
    config: Optional[Config] = None,
    extensions: Optional[List[str]] = None,
) -> Dict[str, int]:
    """
    Preprocesa un directorio completo de imágenes y guarda los resultados.

    Recorre todos los archivos con extensiones válidas, aplica el pipeline
    de preprocesamiento y guarda las imágenes resultantes como PNG.

    Args:
        input_dir: Directorio de entrada con imágenes crudas.
        output_dir: Directorio de salida para imágenes procesadas.
        config: Instancia de ``Config``.
        extensions: Extensiones a procesar. Por defecto incluye DICOM
                    y formatos estándar.

    Returns:
        Diccionario con conteo de resultados::

            {"processed": N, "failed": M, "skipped": K}
    """
    cfg = config or Config()
    if extensions is None:
        extensions = [".dcm", ".dicom", ".png", ".jpg", ".jpeg", ".tiff"]

    in_path = Path(input_dir)
    out_path = ensure_dir(output_dir)

    files = list_files(in_path, extensions=extensions, recursive=True)
    stats: Dict[str, int] = {"processed": 0, "failed": 0, "skipped": 0}

    logger.info(
        "Iniciando preprocesamiento por lotes: {n} archivos en {d}",
        n=len(files),
        d=in_path,
    )

    for file_path in files:
        # Ruta de salida manteniendo la estructura relativa
        relative = file_path.relative_to(in_path)
        dest = out_path / relative.with_suffix(".png")

        if dest.exists():
            stats["skipped"] += 1
            continue

        try:
            processed = preprocess_image(file_path, config=cfg)
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Convertir a uint8 para guardar
            img_save = (processed * 255).clip(0, 255).astype(np.uint8)
            cv2.imwrite(str(dest), cv2.cvtColor(img_save, cv2.COLOR_RGB2BGR))
            stats["processed"] += 1
        except Exception as exc:
            logger.error(
                "Error al procesar {f}: {e}",
                f=file_path.name,
                e=str(exc),
            )
            stats["failed"] += 1

    logger.info(
        "Preprocesamiento completado: {p} procesadas, {f} fallidas, {s} omitidas",
        p=stats["processed"],
        f=stats["failed"],
        s=stats["skipped"],
    )
    return stats
