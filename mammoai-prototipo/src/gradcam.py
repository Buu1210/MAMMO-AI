"""
Grad-CAM y Grad-CAM++ para MammoAI.

Implementa ``GradCAMVisualizer`` sobre la última capa convolucional del
backbone EfficientNet-B3 (``model.get_target_layer()``), con:

  * Grad-CAM estándar (promedio global de gradientes).
  * Grad-CAM++ (pesos con derivadas de segundo orden, más fiel en
    imágenes con lesiones múltiples o difusas).
  * Superposición del heatmap con colormaps "jet" / "inferno" / "hot" /
    "viridis" / "plasma" y transparencia configurable.
  * Exportación lado a lado: imagen original | mapa de activación |
    superposición.

Uso:
    python -m src.gradcam --image data/raw/ejemplo.dcm [--model models/best_model_1024_scratch.pth]
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from loguru import logger

from src.config import Config
from src.model import get_model, load_checkpoint
from src.preprocessing import dicom_to_png
from src.utils import ensure_dir, setup_logging

DICOM_EXTENSIONS = {".dcm", ".dicom"}
COLORMAP_IDS = {
    "jet": cv2.COLORMAP_JET,
    "hot": cv2.COLORMAP_HOT,
    "inferno": cv2.COLORMAP_INFERNO,
    "viridis": cv2.COLORMAP_VIRIDIS,
    "plasma": cv2.COLORMAP_PLASMA,
    "bone": cv2.COLORMAP_BONE,
}
SUPPORTED_METHODS = ("gradcam", "gradcam++", "gradcam_pp", "gradcam_plusplus")


# ====================================================================== #
#  Utilidades de imagen
# ====================================================================== #

def _imwrite(path: Union[str, Path], image_bgr: np.ndarray) -> None:
    """Guarda una imagen BGR de forma segura ante rutas con caracteres especiales."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix if p.suffix else ".png"
    ok, buf = cv2.imencode(ext, image_bgr)
    if not ok:
        raise IOError(f"No se pudo codificar la imagen: {p}")
    buf.tofile(str(p))


def apply_colormap(cam: np.ndarray, colormap: str = "jet") -> np.ndarray:
    """
    Aplica un colormap a un mapa de activación normalizado.

    Args:
        cam: Mapa de activación ``(H, W)`` con valores en ``[0, 1]``.
        colormap: Nombre del colormap (jet, hot, inferno, viridis, plasma, bone).

    Returns:
        Imagen RGB ``uint8`` de forma ``(H, W, 3)``.
    """
    cam_u = np.clip(np.asarray(cam, dtype=np.float32), 0.0, 1.0)
    cam_u = (cam_u * 255.0).round().astype(np.uint8)
    cmap_id = COLORMAP_IDS.get(colormap.lower(), cv2.COLORMAP_JET)
    colored = cv2.applyColorMap(cam_u, cmap_id)
    return cv2.cvtColor(colored, cv2.COLOR_BGR2RGB)


def _load_rgb_uint8(image: Union[str, Path]) -> np.ndarray:
    """Carga una imagen (DICOM o estándar) como RGB ``uint8`` (H, W, 3)."""
    path = Path(image)
    if not path.exists():
        raise FileNotFoundError(f"Imagen no encontrada: {path}")
    if path.suffix.lower() in DICOM_EXTENSIONS:
        gray = dicom_to_png(path)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"No se pudo leer la imagen: {path}")
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def _to_rgb_uint8(
    image: Union[str, Path, np.ndarray, torch.Tensor]
) -> np.ndarray:
    """
    Normaliza cualquier entrada de imagen a RGB ``uint8`` ``(H, W, 3)``.

    Acepta rutas, arrays NumPy (gris o RGB) y tensores (C,H,W) uint8.
    """
    if isinstance(image, (str, Path)):
        return _load_rgb_uint8(image)

    if isinstance(image, torch.Tensor):
        t = image.detach().cpu()
        if t.ndim == 4:
            t = t[0]
        if t.ndim != 3 or t.shape[0] != 3:
            raise ValueError("Tensor de imagen debe tener forma (C, H, W) o (1, C, H, W)")
        if t.dtype == torch.uint8:
            arr = t.permute(1, 2, 0).numpy()
        else:
            arr = (t.permute(1, 2, 0).float().clamp(0, 1) * 255).round().numpy()
        return arr.astype(np.uint8)

    if isinstance(image, np.ndarray):
        arr = image
        if arr.ndim == 2:
            return cv2.cvtColor(arr.astype(np.uint8), cv2.COLOR_GRAY2RGB)
        if arr.ndim == 3 and arr.shape[2] == 1:
            return cv2.cvtColor(arr[:, :, 0].astype(np.uint8), cv2.COLOR_GRAY2RGB)
        if arr.ndim == 3 and arr.shape[2] == 3:
            if arr.dtype != np.uint8:
                arr = (np.clip(arr, 0, 1) * 255).round().astype(np.uint8)
            return arr.copy()
        raise ValueError(f"Array de imagen no soportado (forma {arr.shape})")

    raise TypeError(f"Tipo de imagen no soportado: {type(image).__name__}")


def _find_last_conv(module: nn.Module) -> Optional[nn.Module]:
    """Busca la última capa convolucional de un módulo (fallback genérico)."""
    last: Optional[nn.Module] = None
    for m in module.modules():
        if isinstance(m, nn.Conv2d):
            last = m
    return last


# ====================================================================== #
#  GradCAMVisualizer
# ====================================================================== #

class GradCAMVisualizer:
    """
    Generador de mapas de activación Grad-CAM / Grad-CAM++.

    Registra hooks sobre la última capa convolucional del backbone y
    propaga el gradiente de la clase objetivo para ponderar los mapas
    de características.

    Args:
        model: Modelo ``MammoAIModel`` (o ``nn.Module`` genérico) ya
               cargado con pesos y en el dispositivo correcto.
        config: Instancia de ``Config`` (o ``None`` para el singleton).
        target_layer: Capa objetivo; si es ``None`` se usa
                      ``model.get_target_layer()``.
        method: Método de explicabilidad ("gradcam" o "gradcam++").
                Si es ``None`` se toma de la configuración.
    """

    def __init__(
        self,
        model: nn.Module,
        config: Optional[Config] = None,
        target_layer: Optional[nn.Module] = None,
        method: Optional[str] = None,
    ) -> None:
        self.config = config or Config()
        gcfg = self.config.gradcam_cfg

        self.model = model
        self.device = next(model.parameters()).device

        self.method = (method or gcfg.get("method", "gradcam")).lower()
        if self.method in ("gradcam_pp", "gradcam_plusplus"):
            self.method = "gradcam++"
        if self.method not in SUPPORTED_METHODS:
            raise ValueError(
                f"Método no soportado: '{self.method}'. Usa 'gradcam' o 'gradcam++'"
            )

        self.colormap = str(gcfg.get("colormap", "jet")).lower()
        if self.colormap not in COLORMAP_IDS:
            logger.warning(
                "Colormap '{c}' no reconocido; se usa 'jet'", c=self.colormap
            )
            self.colormap = "jet"

        self.alpha = float(gcfg.get("alpha", 0.4))

        pp = self.config.preprocessing_cfg
        self._input_size = tuple(pp.get("resize", [384, 384]))
        self._mean = np.asarray(
            pp.get("normalize_mean", [0.485, 0.456, 0.406]), dtype=np.float32
        )
        self._std = np.asarray(
            pp.get("normalize_std", [0.229, 0.224, 0.225]), dtype=np.float32
        )

        if target_layer is not None:
            self.target_layer = target_layer
        elif hasattr(model, "get_target_layer"):
            self.target_layer = model.get_target_layer()
        else:
            self.target_layer = _find_last_conv(model)
        if self.target_layer is None:
            raise ValueError(
                "No se encontró una capa convolucional objetivo para Grad-CAM"
            )
        logger.debug(
            "Grad-CAM sobre capa objetivo: {name} (método={m})",
            name=type(self.target_layer).__name__,
            m=self.method,
        )

        self._activations: Optional[torch.Tensor] = None
        self._gradients: Optional[torch.Tensor] = None
        self._handles: list = []
        self._register_hooks()
        self.model.eval()

    # ------------------------------------------------------------------ #
    #  Hooks
    # ------------------------------------------------------------------ #
    def _register_hooks(self) -> None:
        def forward_hook(module, inputs, output):  # noqa: ANN001
            self._activations = output

        def backward_hook(module, grad_input, grad_output):  # noqa: ANN001
            self._gradients = grad_output[0]

        self._handles.append(self.target_layer.register_forward_hook(forward_hook))
        self._handles.append(
            self.target_layer.register_full_backward_hook(backward_hook)
        )

    def remove_hooks(self) -> None:
        """Elimina los hooks registrados (libera referencias del modelo)."""
        for handle in self._handles:
            handle.remove()
        self._handles.clear()
        self._activations = None
        self._gradients = None

    # ------------------------------------------------------------------ #
    #  Preparación de entrada
    # ------------------------------------------------------------------ #
    def _prepare_input(
        self, image: Union[str, Path, np.ndarray, torch.Tensor]
    ) -> Tuple[torch.Tensor, Optional[Tuple[int, int]]]:
        """
        Convierte la entrada al tensor normalizado esperado por el modelo.

        Returns:
            Tupla ``(tensor (1, C, H, W), tamaño_original (H, W) o None)``.
        """
        if isinstance(image, torch.Tensor):
            t = image.detach()
            if t.ndim == 4:
                t = t[0]
            if t.ndim != 3 or t.shape[0] != 3:
                raise ValueError("Tensor de imagen debe tener forma (C, H, W) o (1, C, H, W)")
            if t.dtype == torch.uint8:
                rgb = t.permute(1, 2, 0).numpy()
                orig_size: Optional[Tuple[int, int]] = (rgb.shape[0], rgb.shape[1])
            elif t.max() <= 1.0 and t.min() >= 0.0:
                rgb = (t.permute(1, 2, 0).numpy() * 255).round().astype(np.uint8)
                orig_size = (rgb.shape[0], rgb.shape[1])
            else:
                # Tensor ya normalizado (ImageNet): se usa directamente.
                return t.unsqueeze(0).to(self.device), None
        else:
            rgb = _to_rgb_uint8(image)
            orig_size = (rgb.shape[0], rgb.shape[1])

        resized = cv2.resize(
            rgb, (self._input_size[1], self._input_size[0]),
            interpolation=cv2.INTER_LINEAR,
        )
        x = resized.astype(np.float32) / 255.0
        x = (x - self._mean) / self._std
        tensor = torch.from_numpy(x.transpose(2, 0, 1)).unsqueeze(0).to(self.device)
        return tensor, orig_size

    # ------------------------------------------------------------------ #
    #  Cálculo del mapa de activación
    # ------------------------------------------------------------------ #
    def _compute_cam(
        self, input_tensor: torch.Tensor, class_idx: Optional[int]
    ) -> torch.Tensor:
        """
        Calcula el mapa de activación (1, 1, H', W') para la clase objetivo.

        Args:
            input_tensor: Tensor de entrada ``(1, C, H, W)`` normalizado.
            class_idx: Clase objetivo; si es ``None`` se usa la predicción.

        Returns:
            Tensor con el mapa de activación sin normalizar.
        """
        self._activations = None
        self._gradients = None
        self.model.zero_grad(set_to_none=True)

        outputs = self.model(input_tensor)
        logits = (
            outputs["classification"]
            if isinstance(outputs, dict) and "classification" in outputs
            else outputs
        )
        if class_idx is None:
            class_idx = int(logits.argmax(dim=1)[0].item())
        score = logits[0, class_idx]

        if self._activations is None:
            raise RuntimeError(
                "No se capturaron activaciones de la capa objetivo; "
                "verifica que la capa pertenezca al grafo del forward"
            )

        if self.method == "gradcam":
            grads = torch.autograd.grad(score, self._activations)[0]
            weights = grads.mean(dim=(2, 3))                       # (1, C)
            cam = F.relu(
                (weights[..., None, None] * self._activations).sum(dim=1, keepdim=True)
            )
        else:  # Grad-CAM++
            grads = torch.autograd.grad(
                score, self._activations, create_graph=True
            )[0]
            g2 = grads.pow(2)
            g3 = grads.pow(3)
            # Coeficiente pixel-wise alpha de Grad-CAM++
            denom = 2.0 * g2 + (self._activations * g3).sum(dim=(2, 3), keepdim=True)
            alpha = g2 / (denom + 1e-8)
            alpha = alpha / (alpha.sum(dim=(2, 3), keepdim=True) + 1e-8)
            weights = (alpha * F.relu(grads)).sum(dim=(2, 3))      # (1, C)
            cam = F.relu(
                (weights[..., None, None] * self._activations).sum(dim=1, keepdim=True)
            )
            self.model.zero_grad(set_to_none=True)

        self._gradients = grads.detach()
        return cam  # (1, 1, H', W')

    # ------------------------------------------------------------------ #
    #  API pública
    # ------------------------------------------------------------------ #
    def generate_heatmap(
        self,
        image: Union[str, Path, np.ndarray, torch.Tensor],
        class_idx: Optional[int] = None,
    ) -> np.ndarray:
        """
        Genera el mapa de activación normalizado para una imagen.

        Args:
            image: Ruta, array NumPy o tensor de la imagen.
            class_idx: Clase objetivo (0=Normal, 1=Benigno, 2=Maligno).

        Returns:
            Array ``float32`` ``(H, W)`` con valores en ``[0, 1]``,
            reescalado al tamaño de la imagen original si está disponible.
        """
        input_tensor, orig_size = self._prepare_input(image)
        cam = self._compute_cam(input_tensor, class_idx)

        cam_np = cam.squeeze().detach().cpu().numpy().astype(np.float32)
        cam_min, cam_max = float(cam_np.min()), float(cam_np.max())
        cam_np = (cam_np - cam_min) / (cam_max - cam_min + 1e-8)

        if orig_size is not None:
            cam_np = cv2.resize(
                cam_np, (orig_size[1], orig_size[0]),
                interpolation=cv2.INTER_LINEAR,
            )
        return cam_np

    def generate_from_tensor(
        self, tensor: torch.Tensor, class_idx: int, original_size: Tuple[int, int]
    ) -> np.ndarray:
        with torch.enable_grad():
            cam = self._compute_cam(tensor.detach().to(self.device), class_idx)
        values = cam.squeeze().detach().cpu().numpy().astype(np.float32)
        values = (values - values.min()) / (float(np.ptp(values)) + 1e-8)
        return cv2.resize(values, (original_size[1], original_size[0]), interpolation=cv2.INTER_LINEAR)

    def overlay(
        self,
        image: Union[str, Path, np.ndarray, torch.Tensor],
        cam: np.ndarray,
        alpha: Optional[float] = None,
    ) -> np.ndarray:
        """
        Superpone el heatmap coloreado sobre la imagen original.

        Args:
            image: Imagen original (ruta, array o tensor).
            cam: Mapa de activación ``(H, W)`` en ``[0, 1]``.
            alpha: Transparencia del heatmap; ``None`` usa la configuración.

        Returns:
            Imagen RGB ``uint8`` ``(H, W, 3)`` con la superposición.
        """
        rgb = _to_rgb_uint8(image)
        h, w = rgb.shape[:2]
        if cam.shape[:2] != (h, w):
            cam = cv2.resize(
                cam.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR
            )
        heat = apply_colormap(cam, self.colormap)
        a = self.alpha if alpha is None else float(alpha)
        blended = rgb.astype(np.float32) * (1.0 - a) + heat.astype(np.float32) * a
        return np.clip(blended, 0, 255).round().astype(np.uint8)

    def visualize(
        self,
        image: Union[str, Path, np.ndarray, torch.Tensor],
        class_idx: Optional[int] = None,
        alpha: Optional[float] = None,
    ) -> Dict[str, np.ndarray]:
        """
        Calcula original, heatmap coloreado y superposición en memoria.

        Returns:
            Diccionario con claves ``"original"``, ``"heatmap"`` y
            ``"overlay"`` (todas RGB ``uint8`` ``(H, W, 3)``).
        """
        rgb = _to_rgb_uint8(image)
        cam = self.generate_heatmap(image, class_idx)
        h, w = rgb.shape[:2]
        if cam.shape[:2] != (h, w):
            cam = cv2.resize(
                cam.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR
            )
        return {
            "original": rgb,
            "heatmap": apply_colormap(cam, self.colormap),
            "overlay": self.overlay(rgb, cam, alpha),
        }

    def save_visualization(
        self,
        image_path: Union[str, Path],
        heatmap: np.ndarray,
        output_path: Union[str, Path],
        alpha: Optional[float] = None,
    ) -> str:
        """
        Guarda la superposición del heatmap sobre la imagen original.

        Args:
            image_path: Ruta a la imagen original.
            heatmap: Mapa de activación ``(H, W)`` en ``[0, 1]``.
            output_path: Ruta de salida del PNG.
            alpha: Transparencia (opcional).

        Returns:
            Ruta absoluta del archivo guardado.
        """
        overlay_img = self.overlay(image_path, heatmap, alpha)
        out = Path(output_path)
        ensure_dir(out.parent)
        _imwrite(out, cv2.cvtColor(overlay_img, cv2.COLOR_RGB2BGR))
        logger.info("Superposición Grad-CAM guardada en {p}", p=out)
        return str(out.resolve())

    def export_comparison(
        self,
        image: Union[str, Path, np.ndarray, torch.Tensor],
        output_path: Union[str, Path],
        class_idx: Optional[int] = None,
        alpha: Optional[float] = None,
    ) -> str:
        """
        Exporta original | heatmap | superposición lado a lado en un PNG.

        Args:
            image: Imagen de entrada (ruta, array o tensor).
            output_path: Ruta de salida del PNG.
            class_idx: Clase objetivo del Grad-CAM.
            alpha: Transparencia del overlay.

        Returns:
            Ruta absoluta del archivo guardado.
        """
        views = self.visualize(image, class_idx, alpha)
        h, w, _ = views["original"].shape
        gap = np.full((h, 10, 3), 255, dtype=np.uint8)
        panel = np.hstack([views["original"], gap, views["heatmap"], gap, views["overlay"]])
        out = Path(output_path)
        ensure_dir(out.parent)
        _imwrite(out, cv2.cvtColor(panel, cv2.COLOR_RGB2BGR))
        logger.info("Comparación lado a lado guardada en {p}", p=out)
        return str(out.resolve())


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para generar Grad-CAM de una imagen."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Grad-CAM / Grad-CAM++ sobre una mamografía"
    )
    parser.add_argument("--image", required=True, help="Imagen de entrada (DICOM/PNG/JPG/TIFF)")
    parser.add_argument("--model", default=None, help="Ruta al checkpoint (default models/best_model_1024_scratch.pth)")
    parser.add_argument("--class-idx", type=int, default=None,
                        help="Clase objetivo (0=Normal, 1=Benigno, 2=Maligno)")
    parser.add_argument("--method", default=None, choices=["gradcam", "gradcam++"],
                        help="Método de explicabilidad (default: configuración)")
    parser.add_argument("--alpha", type=float, default=None, help="Transparencia del overlay")
    parser.add_argument("--output-dir", default=None, help="Directorio de salida (default outputs/heatmaps)")
    args = parser.parse_args()

    setup_logging()
    cfg = Config()
    device = cfg.device

    model_path = Path(args.model) if args.model else cfg.get_path("models") / "best_model_1024_scratch.pth"
    if not model_path.exists():
        raise SystemExit(
            f"Modelo no encontrado: {model_path}. "
            "Entrena el modelo (python main.py train) o pásalo con --model."
        )

    model = get_model(cfg)
    load_checkpoint(model_path, model=model, device=device)
    model.to(device)
    model.eval()

    out_dir = Path(args.output_dir) if args.output_dir else cfg.get_path("heatmaps")
    ensure_dir(out_dir)

    visualizer = GradCAMVisualizer(model, config=cfg, method=args.method)
    image_path = Path(args.image)
    stem = image_path.stem

    cam = visualizer.generate_heatmap(image_path, args.class_idx)
    heat_rgb = visualizer.visualize(image_path, args.class_idx, args.alpha)["heatmap"]

    heat_path = out_dir / f"{stem}_heatmap.png"
    _imwrite(heat_path, cv2.cvtColor(heat_rgb, cv2.COLOR_RGB2BGR))

    overlay_path = out_dir / f"{stem}_overlay.png"
    visualizer.save_visualization(image_path, cam, overlay_path, alpha=args.alpha)

    comparison_path = out_dir / f"{stem}_comparison.png"
    visualizer.export_comparison(
        image_path, comparison_path, class_idx=args.class_idx, alpha=args.alpha
    )

    visualizer.remove_hooks()
    print(f"Heatmap:   {heat_path.resolve()}")
    print(f"Overlay:   {overlay_path.resolve()}")
    print(f"Comparación: {comparison_path.resolve()}")


if __name__ == "__main__":
    main()
