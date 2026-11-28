"""
Utilidades generales para MammoAI.

Incluye configuración de logging, decoradores de temporización,
utilidades de visualización, semilla de reproducibilidad y monitoreo
de memoria GPU.
"""

from __future__ import annotations

import functools
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar, Union

import numpy as np
import torch
from loguru import logger

F = TypeVar("F", bound=Callable[..., Any])


def ensure_console_utf8() -> None:
    """Fuerza UTF-8 en la consola de Windows (cp1252 rompe emojis y tildes)."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding not in ("utf8", "utf_8"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


# ====================================================================== #
#  Logging
# ====================================================================== #

def setup_logging(
    log_dir: Optional[Union[str, Path]] = None,
    level: str = "INFO",
    rotation: str = "10 MB",
    retention: str = "30 days",
) -> None:
    """
    Configura el sistema de logging con loguru.

    Elimina los manejadores por defecto y crea:
      * Salida a consola con color.
      * Archivo rotado en ``log_dir/mammoai.log``.

    Args:
        log_dir: Directorio para archivos de log. Si es ``None`` se usa
                 ``logs/`` relativo a la raíz del proyecto.
        level: Nivel mínimo de logging (DEBUG, INFO, WARNING, …).
        rotation: Criterio de rotación del archivo (tamaño o tiempo).
        retention: Tiempo de retención de logs antiguos.
    """
    logger.remove()

    # Consola
    logger.add(
        sys.stderr,
        level=level,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        ),
        colorize=True,
    )

    # Archivo
    if log_dir is None:
        project_root = Path(__file__).resolve().parent.parent
        log_dir = project_root / "logs"
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)

    logger.add(
        str(log_path / "mammoai.log"),
        level=level,
        rotation=rotation,
        retention=retention,
        encoding="utf-8",
        format=(
            "{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | "
            "{name}:{function}:{line} - {message}"
        ),
    )
    logger.info("Sistema de logging configurado (nivel={level})", level=level)


# ====================================================================== #
#  Reproducibilidad
# ====================================================================== #

def set_seed(seed: int = 42) -> None:
    """
    Fija la semilla aleatoria para reproducibilidad total.

    Afecta a ``random``, ``numpy``, ``torch`` (CPU y CUDA).
    Habilita el modo determinístico de cuDNN.

    Args:
        seed: Valor entero de la semilla.
    """
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed(seed)
        torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    os.environ["PYTHONHASHSEED"] = str(seed)
    logger.info("Semilla de reproducibilidad fijada a {seed}", seed=seed)


# ====================================================================== #
#  Decoradores de temporización
# ====================================================================== #

def timer(func: F) -> F:
    """
    Decorador que mide y registra el tiempo de ejecución de una función.

    El tiempo se imprime con loguru al nivel ``INFO``.

    Args:
        func: Función a medir.

    Returns:
        Función envuelta con temporización.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        result = func(*args, **kwargs)
        elapsed = time.perf_counter() - start
        logger.info(
            "⏱ {name} ejecutada en {t:.4f}s",
            name=func.__qualname__,
            t=elapsed,
        )
        return result

    return wrapper  # type: ignore[return-value]


def profiler(func: F) -> F:
    """
    Decorador más detallado que reporta tiempo, uso de memoria y
    pico de memoria GPU (si está disponible).

    Args:
        func: Función a perfilar.

    Returns:
        Función envuelta.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        gpu_available = torch.cuda.is_available()
        if gpu_available:
            torch.cuda.reset_peak_memory_stats()
            mem_before = torch.cuda.memory_allocated() / (1024 ** 2)

        start = time.perf_counter()
        result = func(*args, **kwargs)
        elapsed = time.perf_counter() - start

        msg = f"📊 {func.__qualname__}: {elapsed:.4f}s"
        if gpu_available:
            mem_after = torch.cuda.memory_allocated() / (1024 ** 2)
            peak = torch.cuda.max_memory_allocated() / (1024 ** 2)
            msg += (
                f" | GPU mem: {mem_before:.1f}→{mem_after:.1f} MB"
                f" (pico {peak:.1f} MB)"
            )
        logger.info(msg)
        return result

    return wrapper  # type: ignore[return-value]


# ====================================================================== #
#  Monitoreo de GPU
# ====================================================================== #

def gpu_memory_info() -> Dict[str, float]:
    """
    Obtiene estadísticas de memoria GPU en megabytes.

    Returns:
        Diccionario con ``allocated``, ``reserved``, ``peak`` y ``free``.
        Si CUDA no está disponible, devuelve valores en cero.
    """
    if not torch.cuda.is_available():
        return {"allocated": 0.0, "reserved": 0.0, "peak": 0.0, "free": 0.0}

    allocated = torch.cuda.memory_allocated() / (1024 ** 2)
    reserved = torch.cuda.memory_reserved() / (1024 ** 2)
    peak = torch.cuda.max_memory_allocated() / (1024 ** 2)
    total = torch.cuda.get_device_properties(0).total_memory / (1024 ** 2)
    free = total - allocated

    return {
        "allocated": round(allocated, 2),
        "reserved": round(reserved, 2),
        "peak": round(peak, 2),
        "free": round(free, 2),
    }


def log_gpu_memory(tag: str = "") -> None:
    """
    Registra el estado actual de la memoria GPU en el log.

    Args:
        tag: Etiqueta descriptiva para identificar el punto de medición.
    """
    info = gpu_memory_info()
    if info["allocated"] > 0:
        logger.info(
            "🖥 GPU [{tag}] alloc={alloc:.1f} MB | reserv={res:.1f} MB | "
            "pico={peak:.1f} MB | libre={free:.1f} MB",
            tag=tag or "snapshot",
            alloc=info["allocated"],
            res=info["reserved"],
            peak=info["peak"],
            free=info["free"],
        )


# ====================================================================== #
#  Utilidades de imagen
# ====================================================================== #

def tensor_to_numpy(tensor: torch.Tensor) -> np.ndarray:
    """
    Convierte un tensor de imagen PyTorch a array NumPy para visualización.

    Maneja tensores con forma ``(C, H, W)`` y ``(H, W)``.

    Args:
        tensor: Tensor de imagen. Puede estar en GPU.

    Returns:
        Array NumPy ``(H, W, C)`` con valores en ``[0, 255]`` y tipo ``uint8``.
    """
    img = tensor.detach().cpu()
    if img.ndim == 3:
        img = img.permute(1, 2, 0)  # C,H,W → H,W,C
    arr = img.numpy()
    if arr.max() <= 1.0:
        arr = (arr * 255).clip(0, 255)
    return arr.astype(np.uint8)


def denormalize(
    tensor: torch.Tensor,
    mean: List[float] = (0.485, 0.456, 0.406),
    std: List[float] = (0.229, 0.224, 0.225),
) -> torch.Tensor:
    """
    Desnormaliza un tensor de imagen dado media y desviación estándar.

    Args:
        tensor: Tensor normalizado ``(C, H, W)``.
        mean: Media utilizada en la normalización (por canal).
        std: Desviación estándar utilizada en la normalización (por canal).

    Returns:
        Tensor desnormalizado con valores en ``[0, 1]``.
    """
    t = tensor.clone()
    mean_t = torch.tensor(mean, device=t.device).view(-1, 1, 1)
    std_t = torch.tensor(std, device=t.device).view(-1, 1, 1)
    t = t * std_t + mean_t
    return t.clamp(0, 1)


# ====================================================================== #
#  Utilidades de archivos
# ====================================================================== #

def ensure_dir(path: Union[str, Path]) -> Path:
    """
    Crea un directorio (y sus padres) si no existe.

    Args:
        path: Ruta al directorio.

    Returns:
        ``Path`` absoluto del directorio creado o existente.
    """
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def list_files(
    directory: Union[str, Path],
    extensions: Optional[List[str]] = None,
    recursive: bool = False,
) -> List[Path]:
    """
    Lista archivos en un directorio, opcionalmente filtrando por extensión.

    Args:
        directory: Directorio a explorar.
        extensions: Lista de extensiones permitidas (con punto, e.g. ``['.png']``).
                    Si es ``None`` se devuelven todos los archivos.
        recursive: Si ``True`` busca recursivamente en subdirectorios.

    Returns:
        Lista ordenada de rutas ``Path`` a los archivos encontrados.
    """
    d = Path(directory)
    if not d.is_dir():
        logger.warning("Directorio no encontrado: {d}", d=d)
        return []

    pattern = "**/*" if recursive else "*"
    files = [
        f
        for f in d.glob(pattern)
        if f.is_file()
        and (extensions is None or f.suffix.lower() in [e.lower() for e in extensions])
    ]
    return sorted(files)


def safe_save(data: Any, path: Union[str, Path]) -> Path:
    """
    Guarda datos con ``torch.save`` asegurando que el directorio exista.

    Args:
        data: Objeto a serializar.
        path: Ruta de destino.

    Returns:
        ``Path`` del archivo guardado.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    torch.save(data, p)
    logger.debug("Datos guardados en {p}", p=p)
    return p


def safe_load(path: Union[str, Path], map_location: Optional[str] = None) -> Any:
    """
    Carga datos con ``torch.load`` de forma segura.

    Args:
        path: Ruta al archivo ``*.pt`` / ``*.pth``.
        map_location: Dispositivo de mapeo (e.g. ``'cpu'``).

    Returns:
        Objeto deserializado.

    Raises:
        FileNotFoundError: Si el archivo no existe.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Archivo no encontrado: {p}")
    return torch.load(p, map_location=map_location, weights_only=False)
