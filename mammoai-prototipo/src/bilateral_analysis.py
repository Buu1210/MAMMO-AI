"""
Análisis bilateral de mamografías para MammoAI.

Compara las imágenes de mama izquierda y derecha para cuantificar la
asimetría entre ambas, combinando:

  * SSIM (similaridad estructural).
  * Correlación y distancia de Bhattacharyya entre histogramas.
  * Error absoluto/cuadrático medio y PSNR.
  * Coeficiente Dice entre máscaras de tejido (umbral de Otsu).

Genera un score compuesto de asimetría ``[0, 1]`` con interpretación
clínica y un mapa de diferencias para revisión visual.

Uso:
    python -m src.bilateral_analysis --left img_L.dcm --right img_R.dcm [--output outputs/]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import cv2
import numpy as np
from loguru import logger

from src.config import Config
from src.dicom_handler import DICOM_EXTENSIONS, DicomHandler
from src.utils import ensure_dir, setup_logging


def _imwrite(path: Union[str, Path], image_bgr: np.ndarray) -> None:
    """Guarda una imagen BGR de forma segura ante rutas con caracteres especiales."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix if p.suffix else ".png"
    ok, buf = cv2.imencode(ext, image_bgr)
    if not ok:
        raise IOError(f"No se pudo codificar la imagen: {p}")
    buf.tofile(str(p))


def _apply_colormap(cam: np.ndarray, colormap: str = "inferno") -> np.ndarray:
    """Aplica un colormap de OpenCV a un mapa ``(H, W)`` en ``[0, 1]``."""
    cmap_ids = {
        "jet": cv2.COLORMAP_JET,
        "inferno": cv2.COLORMAP_INFERNO,
        "hot": cv2.COLORMAP_HOT,
    }
    cam_u = (np.clip(np.asarray(cam, dtype=np.float32), 0, 1) * 255).round().astype(np.uint8)
    colored = cv2.applyColorMap(cam_u, cmap_ids.get(colormap, cv2.COLORMAP_INFERNO))
    return cv2.cvtColor(colored, cv2.COLOR_BGR2RGB)


# ====================================================================== #
#  Resultado del análisis
# ====================================================================== #

@dataclass
class BilateralResult:
    """Resultado de la comparación bilateral de dos mamografías."""

    left_path: str
    right_path: str
    ssim: float = 0.0
    hist_correlation: float = 0.0
    bhattacharyya: float = 0.0
    mae: float = 0.0
    mse: float = 0.0
    psnr: float = 0.0
    dice_tissue: float = 0.0
    asymmetry_score: float = 0.0
    interpretation: str = ""
    flag_review: bool = False
    difference_map: Optional[np.ndarray] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "left_path": self.left_path,
            "right_path": self.right_path,
            "ssim": round(self.ssim, 4),
            "hist_correlation": round(self.hist_correlation, 4),
            "bhattacharyya": round(self.bhattacharyya, 4),
            "mae": round(self.mae, 4),
            "mse": round(self.mse, 4),
            "psnr": round(self.psnr, 4),
            "dice_tissue": round(self.dice_tissue, 4),
            "asymmetry_score": round(self.asymmetry_score, 4),
            "interpretation": self.interpretation,
            "flag_review": self.flag_review,
        }


# ====================================================================== #
#  Métricas de comparación
# ====================================================================== #

def _ssim(a: np.ndarray, b: np.ndarray) -> float:
    """
    Índice de similaridad estructural (SSIM) con ventana gaussiana 11×11.

    Args:
        a, b: Imágenes ``uint8`` de igual tamaño.

    Returns:
        Valor SSIM medio en ``[0, 1]``.
    """
    from scipy.ndimage import gaussian_filter

    fa = a.astype(np.float64) / 255.0
    fb = b.astype(np.float64) / 255.0
    k1, k2 = 0.01, 0.03
    c1, c2 = k1 ** 2, k2 ** 2

    mu_a = gaussian_filter(fa, sigma=1.5)
    mu_b = gaussian_filter(fb, sigma=1.5)
    sigma_a2 = gaussian_filter(fa * fa, sigma=1.5) - mu_a ** 2
    sigma_b2 = gaussian_filter(fb * fb, sigma=1.5) - mu_b ** 2
    sigma_ab = gaussian_filter(fa * fb, sigma=1.5) - mu_a * mu_b

    num = (2.0 * mu_a * mu_b + c1) * (2.0 * sigma_ab + c2)
    den = (mu_a ** 2 + mu_b ** 2 + c1) * (sigma_a2 + sigma_b2 + c2)
    ssim_map = num / (den + 1e-8)
    return float(np.clip(ssim_map.mean(), 0.0, 1.0))


def _tissue_mask(image: np.ndarray, clahe: bool = True) -> np.ndarray:
    """
    Segmenta la máscara de tejido mamario con umbral de Otsu.

    Aplica CLAHE opcionalmente para estabilizar el umbral ante
    diferencias de exposición entre adquisiciones.

    Returns:
        Máscara binaria ``bool`` ``(H, W)``.
    """
    img = image
    if clahe:
        clahe_obj = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        img = clahe_obj.apply(img)
    _, mask = cv2.threshold(
        img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )
    return mask > 0


def _dice(mask_a: np.ndarray, mask_b: np.ndarray) -> float:
    inter = float(np.logical_and(mask_a, mask_b).sum())
    total = float(mask_a.sum()) + float(mask_b.sum())
    return 2.0 * inter / (total + 1e-8)


def _interpret(score: float) -> Tuple[str, bool]:
    if score < 0.15:
        return "Diferencia técnica baja entre ambas imágenes (métrica de imagen, no hallazgo clínico)", False
    if score < 0.30:
        return "Diferencia técnica leve entre ambas imágenes; la interpretación es del profesional", False
    if score < 0.50:
        return "Diferencia técnica moderada: conviene priorizar la revisión profesional", True
    return "Diferencia técnica marcada: conviene priorizar la revisión profesional", True


# ====================================================================== #
#  Analizador bilateral
# ====================================================================== #

class BilateralAnalyzer:
    """
    Comparador de asimetría entre mama izquierda y derecha.

    Args:
        config: Instancia de ``Config`` (o ``None`` para el singleton).
        apply_clahe_mask: Si ``True`` aplica CLAHE antes del umbral
                          de Otsu para las máscaras de tejido.
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        apply_clahe_mask: bool = True,
    ) -> None:
        self.config = config or Config()
        self.apply_clahe_mask = apply_clahe_mask
        self._dicom_handler = DicomHandler(config=self.config)

    # ------------------------------------------------------------------ #
    #  Carga de imágenes
    # ------------------------------------------------------------------ #
    def load_image(self, path: Union[str, Path]) -> np.ndarray:
        """
        Carga una imagen (DICOM o formato estándar) como gris ``uint8``.

        Los DICOM se normalizan con la ventana radiológica.
        """
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Imagen no encontrada: {p}")

        if p.suffix.lower() in DICOM_EXTENSIONS:
            return self._dicom_handler.read(p).pixel_array

        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise ValueError(f"No se pudo leer la imagen: {p}")
        return img

    def _resize_pair(
        self, left: np.ndarray, right: np.ndarray, target_size: Tuple[int, int]
    ) -> Tuple[np.ndarray, np.ndarray]:
        return (
            cv2.resize(left, target_size, interpolation=cv2.INTER_AREA),
            cv2.resize(right, target_size, interpolation=cv2.INTER_AREA),
        )

    # ------------------------------------------------------------------ #
    #  Comparación
    # ------------------------------------------------------------------ #
    def compare(
        self,
        left_image: np.ndarray,
        right_image: np.ndarray,
        mirror: bool = True,
        target_size: Tuple[int, int] = (512, 512),
    ) -> BilateralResult:
        """
        Compara dos imágenes de mama y calcula las métricas de asimetría.

        Las mamas izquierda y derecha son imágenes especulares entre sí;
        con ``mirror=True`` la imagen derecha se refleja horizontalmente
        antes de comparar.

        Args:
            left_image: Imagen de la mama izquierda (``uint8``).
            right_image: Imagen de la mama derecha (``uint8``).
            mirror: Si ``True`` refleja la derecha antes de comparar.
            target_size: Tamaño ``(ancho, alto)`` común de comparación.

        Returns:
            Instancia de ``BilateralResult`` con métricas, score,
            interpretación y mapa de diferencias.
        """
        left = np.asarray(left_image, dtype=np.uint8)
        right = np.asarray(right_image, dtype=np.uint8)
        if left.ndim == 3:
            left = cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
        if right.ndim == 3:
            right = cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)

        left, right = self._resize_pair(left, right, target_size)
        if mirror:
            right = cv2.flip(right, 1)

        result = BilateralResult(left_path="", right_path="")

        # Similaridad estructural
        result.ssim = _ssim(left, right)

        # Histogramas (256 bins)
        hist_left = cv2.calcHist([left], [0], None, [256], [0, 256])
        hist_right = cv2.calcHist([right], [0], None, [256], [0, 256])
        cv2.normalize(hist_left, hist_left)
        cv2.normalize(hist_right, hist_right)
        result.hist_correlation = float(
            cv2.compareHist(hist_left, hist_right, cv2.HISTCMP_CORREL)
        )
        result.bhattacharyya = float(
            cv2.compareHist(hist_left, hist_right, cv2.HISTCMP_BHATTACHARYYA)
        )

        # Errores por píxel
        f_left = left.astype(np.float64)
        f_right = right.astype(np.float64)
        diff = np.abs(f_left - f_right)
        result.mae = float(diff.mean())
        result.mse = float((diff ** 2).mean())
        result.psnr = float(
            10.0 * np.log10((255.0 ** 2) / (result.mse + 1e-8))
        )

        # Similitud de máscaras de tejido
        mask_left = _tissue_mask(left, clahe=self.apply_clahe_mask)
        mask_right = _tissue_mask(right, clahe=self.apply_clahe_mask)
        result.dice_tissue = _dice(mask_left, mask_right)

        # Score compuesto de asimetría [0, 1]
        hist_corr_norm = (result.hist_correlation + 1.0) / 2.0
        score = (
            0.45 * (1.0 - result.ssim)
            + 0.25 * float(np.clip(result.bhattacharyya, 0.0, 1.0))
            + 0.15 * (1.0 - float(np.clip(hist_corr_norm, 0.0, 1.0)))
            + 0.15 * (1.0 - result.dice_tissue)
        )
        result.asymmetry_score = float(np.clip(score, 0.0, 1.0))
        result.interpretation, result.flag_review = _interpret(
            result.asymmetry_score
        )

        # Mapa de diferencias normalizado
        diff_norm = np.clip(diff / (diff.max() + 1e-8), 0.0, 1.0)
        result.difference_map = diff_norm.astype(np.float32)

        logger.info(
            "Asimetría bilateral: score={s:.3f} | ssim={ssim:.3f} | "
            "dice={dice:.3f} | interpretación='{interp}'",
            s=result.asymmetry_score,
            ssim=result.ssim,
            dice=result.dice_tissue,
            interp=result.interpretation,
        )
        return result

    def compare_files(
        self,
        left_path: Union[str, Path],
        right_path: Union[str, Path],
        mirror: bool = True,
        target_size: Tuple[int, int] = (512, 512),
    ) -> BilateralResult:
        """
        Carga y compara dos archivos de mamografía (izquierda y derecha).

        Returns:
            Instancia de ``BilateralResult`` con las rutas de origen.
        """
        left = self.load_image(left_path)
        right = self.load_image(right_path)
        result = self.compare(left, right, mirror=mirror, target_size=target_size)
        result.left_path = str(Path(left_path).resolve())
        result.right_path = str(Path(right_path).resolve())
        return result

    # ------------------------------------------------------------------ #
    #  Exportación
    # ------------------------------------------------------------------ #
    def save_difference_map(
        self, result: BilateralResult, output_path: Union[str, Path]
    ) -> str:
        """
        Guarda el mapa de diferencias con colormap 'inferno' como PNG.

        Returns:
            Ruta absoluta del archivo guardado.
        """
        if result.difference_map is None:
            raise ValueError("El resultado no contiene un mapa de diferencias")
        colored = _apply_colormap(result.difference_map, colormap="inferno")
        out = Path(output_path)
        ensure_dir(out.parent)
        _imwrite(out, cv2.cvtColor(colored, cv2.COLOR_RGB2BGR))
        logger.info("Mapa de diferencias guardado en {p}", p=out)
        return str(out.resolve())


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para el análisis bilateral."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Comparación de asimetría bilateral"
    )
    parser.add_argument("--left", required=True, help="Imagen de mama izquierda")
    parser.add_argument("--right", required=True, help="Imagen de mama derecha")
    parser.add_argument("--no-mirror", action="store_true",
                        help="No reflejar la imagen derecha")
    parser.add_argument("--output-dir", default=None,
                        help="Directorio de salida (default outputs/)")
    args = parser.parse_args()

    setup_logging()
    cfg = Config()
    analyzer = BilateralAnalyzer(config=cfg)
    result = analyzer.compare_files(
        args.left, args.right, mirror=not args.no_mirror
    )

    print("\n" + "═" * 60)
    print("  ANÁLISIS BILATERAL · MammoAI")
    print("═" * 60)
    for key, value in result.to_dict().items():
        if key not in ("left_path", "right_path"):
            print(f"  {key:<20}: {value}")
    print("═" * 60)
    if result.flag_review:
        print("  ⚠️ Se recomienda revisión radiológica de la asimetría.")
    print()

    out_dir = Path(args.output_dir) if args.output_dir else cfg.get_path("outputs")
    diff_path = analyzer.save_difference_map(
        result, out_dir / "bilateral_difference.png"
    )
    print(f"Mapa de diferencias: {diff_path}")


if __name__ == "__main__":
    main()
