"""
Arquitectura del modelo MammoAI.

Implementa ``MammoAIModel`` con backbone EfficientNet-B3 (vía timm),
módulo de atención personalizado y dos cabezas de salida:
  - Clasificación: Normal / Benigno / Maligno (3 clases).
  - Densidad mamaria: ACR a / b / c / d (4 clases).

También provee funciones factoría, resumen del modelo y
utilidades de checkpoint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import timm
import torch
import torch.nn as nn
import torch.nn.functional as F
from loguru import logger

from src.config import Config
from src.utils import ensure_dir


# ====================================================================== #
#  Módulo de Atención (Channel + Spatial)
# ====================================================================== #

class ChannelAttention(nn.Module):
    """
    Mecanismo de atención por canal tipo SE (Squeeze-and-Excitation).

    Comprime la información espacial y aprende pesos por canal que
    realzan las características más relevantes.

    Args:
        in_channels: Número de canales de entrada.
        reduction: Factor de reducción para el cuello de botella.
    """

    def __init__(self, in_channels: int, reduction: int = 16) -> None:
        super().__init__()
        mid = max(in_channels // reduction, 8)
        self.fc = nn.Sequential(
            nn.AdaptiveAvgPool2d(1),
            nn.Flatten(),
            nn.Linear(in_channels, mid),
            nn.ReLU(inplace=True),
            nn.Linear(mid, in_channels),
            nn.Sigmoid(),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Aplica atención por canal.

        Args:
            x: Tensor de entrada ``(B, C, H, W)``.

        Returns:
            Tensor ponderado por canal ``(B, C, H, W)``.
        """
        w = self.fc(x).unsqueeze(-1).unsqueeze(-1)  # (B, C, 1, 1)
        return x * w


class SpatialAttention(nn.Module):
    """
    Mecanismo de atención espacial.

    Calcula mapas de atención promediando y maximizando a lo largo
    de los canales, para resaltar regiones espaciales relevantes.

    Args:
        kernel_size: Tamaño del kernel de la convolución de atención.
    """

    def __init__(self, kernel_size: int = 7) -> None:
        super().__init__()
        padding = kernel_size // 2
        self.conv = nn.Conv2d(2, 1, kernel_size=kernel_size, padding=padding, bias=False)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Aplica atención espacial.

        Args:
            x: Tensor de entrada ``(B, C, H, W)``.

        Returns:
            Tensor con atención espacial ``(B, C, H, W)``.
        """
        avg_out = torch.mean(x, dim=1, keepdim=True)
        max_out, _ = torch.max(x, dim=1, keepdim=True)
        combined = torch.cat([avg_out, max_out], dim=1)
        attention = self.sigmoid(self.conv(combined))
        return x * attention


class DualAttention(nn.Module):
    """
    Módulo de atención dual (canal + espacial) tipo CBAM.

    Combina ``ChannelAttention`` y ``SpatialAttention`` secuencialmente
    para aprender qué canales y qué regiones son más informativos.

    Args:
        in_channels: Número de canales de entrada.
        reduction: Factor de reducción de la atención por canal.
    """

    def __init__(self, in_channels: int, reduction: int = 16) -> None:
        super().__init__()
        self.channel_attn = ChannelAttention(in_channels, reduction)
        self.spatial_attn = SpatialAttention(kernel_size=7)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Aplica atención dual: canal primero, luego espacial.

        Args:
            x: Tensor de entrada ``(B, C, H, W)``.

        Returns:
            Tensor con atención dual aplicada ``(B, C, H, W)``.
        """
        x = self.channel_attn(x)
        x = self.spatial_attn(x)
        return x


# ====================================================================== #
#  Cabeza de Clasificación
# ====================================================================== #

class ClassificationHead(nn.Module):
    """
    Cabeza de clasificación con capas fully-connected y dropout.

    Args:
        in_features: Dimensión de la representación de entrada.
        num_classes: Número de clases de salida.
        dropout_rate: Tasa de dropout.
    """

    def __init__(
        self, in_features: int, num_classes: int, dropout_rate: float = 0.3
    ) -> None:
        super().__init__()
        self.head = nn.Sequential(
            nn.Linear(in_features, 512),
            nn.BatchNorm1d(512),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout_rate),
            nn.Linear(512, 256),
            nn.BatchNorm1d(256),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout_rate * 0.5),
            nn.Linear(256, num_classes),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Computa logits de clasificación.

        Args:
            x: Features pooled ``(B, in_features)``.

        Returns:
            Logits ``(B, num_classes)``.
        """
        return self.head(x)


# ====================================================================== #
#  Modelo Principal: MammoAIModel
# ====================================================================== #

class MammoAIModel(nn.Module):
    """
    Modelo principal de MammoAI con doble cabeza de clasificación.

    Arquitectura:
      1. **Backbone**: EfficientNet-B3 (pretrained vía timm).
      2. **Atención dual (CBAM)**: entre backbone y cabezas.
      3. **Global Average Pooling**: agrega la información espacial.
      4. **Cabeza 1 (clasificación)**: Normal / Benigno / Maligno.
      5. **Cabeza 2 (densidad)**: ACR a / b / c / d.

    Args:
        architecture: Nombre del modelo timm (default ``"efficientnet_b3"``).
        num_classes: Número de clases de clasificación.
        num_density_classes: Número de clases de densidad.
        pretrained: Si ``True`` carga pesos pre-entrenados de ImageNet.
        dropout_rate: Tasa de dropout en las cabezas.
    """

    def __init__(
        self,
        architecture: str = "efficientnet_b3",
        num_classes: int = 3,
        num_density_classes: int = 4,
        pretrained: bool = True,
        dropout_rate: float = 0.3,
    ) -> None:
        super().__init__()

        self.architecture = architecture
        self.num_classes = num_classes
        self.num_density_classes = num_density_classes

        # 1) Backbone (sin cabeza clasificadora)
        self.backbone = timm.create_model(
            architecture,
            pretrained=pretrained,
            num_classes=0,           # sin FC final
            global_pool="",          # sin pooling global
        )

        # Detectar dimensión del feature map
        with torch.no_grad():
            dummy = torch.randn(1, 3, 384, 384)
            feat = self.backbone(dummy)
            self._feature_channels: int = feat.shape[1]

        logger.debug(
            "Backbone {arch}: {ch} canales de features",
            arch=architecture,
            ch=self._feature_channels,
        )

        # 2) Módulo de atención dual (CBAM)
        self.attention = DualAttention(
            in_channels=self._feature_channels, reduction=16
        )

        # 3) Global Average Pooling
        self.global_pool = nn.AdaptiveAvgPool2d(1)

        # 4) Cabeza de clasificación
        self.classification_head = ClassificationHead(
            in_features=self._feature_channels,
            num_classes=num_classes,
            dropout_rate=dropout_rate,
        )

        # 5) Cabeza de densidad
        self.density_head = ClassificationHead(
            in_features=self._feature_channels,
            num_classes=num_density_classes,
            dropout_rate=dropout_rate,
        )

        logger.info(
            "MammoAIModel creado: {arch} | clases={nc} | densidad={nd}",
            arch=architecture,
            nc=num_classes,
            nd=num_density_classes,
        )

    # ------------------------------------------------------------------ #
    #  Forward
    # ------------------------------------------------------------------ #

    def forward(
        self, x: torch.Tensor
    ) -> Dict[str, torch.Tensor]:
        """
        Propagación hacia adelante.

        Args:
            x: Tensor de imágenes ``(B, 3, H, W)``.

        Returns:
            Diccionario con:
              - ``"classification"``: logits ``(B, num_classes)``
              - ``"density"``: logits ``(B, num_density_classes)``
              - ``"features"``: features post-atención ``(B, C, H', W')``
        """
        features = self.backbone(x)         # (B, C, H', W')
        attended = self.attention(features)  # (B, C, H', W')
        pooled = self.global_pool(attended)  # (B, C, 1, 1)
        pooled = pooled.flatten(1)           # (B, C)

        cls_logits = self.classification_head(pooled)
        den_logits = self.density_head(pooled)

        return {
            "classification": cls_logits,
            "density": den_logits,
            "features": attended,
        }

    # ------------------------------------------------------------------ #
    #  Congelación / Descongelación del Backbone
    # ------------------------------------------------------------------ #

    def freeze_backbone(self) -> None:
        """Congela todos los parámetros del backbone (sin gradiente)."""
        for param in self.backbone.parameters():
            param.requires_grad = False
        logger.info("Backbone congelado")

    def unfreeze_backbone(self, last_n_layers: Optional[int] = None) -> None:
        """
        Descongela el backbone completa o parcialmente.

        Args:
            last_n_layers: Si se especifica, descongela solo los últimos
                           ``last_n_layers`` bloques del backbone.
                           Si es ``None`` descongela todo.
        """
        if last_n_layers is None:
            for param in self.backbone.parameters():
                param.requires_grad = True
            logger.info("Backbone completamente descongelado")
            return

        # Congelar todo el backbone primero
        for param in self.backbone.parameters():
            param.requires_grad = False

        n = max(int(abs(last_n_layers)), 1)

        # Descongelar los últimos N bloques MBConv. En timm/EfficientNet el
        # stack convolucional vive en ``backbone.blocks`` (Sequential de
        # stages). Descongelar ``children()[-N:]`` no servía porque esos hijos
        # de nivel superior son solo conv_stem/bn1/act1/blocks/conv_head/bn2/act2:
        # con -3 se dejaba congelado todo el stack MBConv y solo se entrenaba
        # la última conv 1x1 (conv_head + bn2 + act2).
        blocks = getattr(self.backbone, "blocks", None)
        if blocks is not None:
            stages = list(blocks.children())
            n_stages = min(n, len(stages))
            for stage in stages[-n_stages:]:
                for param in stage.parameters():
                    param.requires_grad = True
        else:
            # Fallback: últimos N hijos de nivel superior
            children = list(self.backbone.children())
            for child in children[-min(n, len(children)):]:
                for param in child.parameters():
                    param.requires_grad = True

        # Descongelar siempre el head convolucional final (conv 1x1 + BN + act)
        for name in ("conv_head", "bn2", "act2"):
            module = getattr(self.backbone, name, None)
            if module is not None:
                for param in module.parameters():
                    param.requires_grad = True

        logger.info(
            "Backbone: últimos {n} bloques MBConv + head conv descongelados",
            n=n,
        )

    # ------------------------------------------------------------------ #
    #  Capa objetivo para Grad-CAM
    # ------------------------------------------------------------------ #

    def get_target_layer(self) -> nn.Module:
        """
        Devuelve la última capa convolucional del backbone para Grad-CAM.

        Returns:
            Módulo ``nn.Module`` que es la última capa conv del backbone.
        """
        # Para EfficientNet de timm: la última capa es 'conv_head' o el
        # último bloque de 'blocks'
        if hasattr(self.backbone, "conv_head"):
            return self.backbone.conv_head
        # Alternativa: último módulo hijo
        children = list(self.backbone.children())
        return children[-1]

    # ------------------------------------------------------------------ #
    #  Resumen
    # ------------------------------------------------------------------ #

    def summary(self) -> Dict[str, Any]:
        """
        Genera un resumen del modelo con conteo de parámetros.

        Returns:
            Diccionario con información del modelo.
        """
        total = sum(p.numel() for p in self.parameters())
        trainable = sum(p.numel() for p in self.parameters() if p.requires_grad)
        frozen = total - trainable

        info = {
            "architecture": self.architecture,
            "num_classes": self.num_classes,
            "num_density_classes": self.num_density_classes,
            "feature_channels": self._feature_channels,
            "total_params": total,
            "trainable_params": trainable,
            "frozen_params": frozen,
            "total_params_M": round(total / 1e6, 2),
            "trainable_params_M": round(trainable / 1e6, 2),
        }
        logger.info(
            "📐 Modelo: {total_M}M params ({train_M}M entrenables)",
            total_M=info["total_params_M"],
            train_M=info["trainable_params_M"],
        )
        return info


# ====================================================================== #
#  Función Factoría
# ====================================================================== #

def get_model(config: Optional[Config] = None) -> MammoAIModel:
    """
    Crea y devuelve una instancia de ``MammoAIModel`` usando la configuración.

    Args:
        config: Instancia de ``Config``. Si es ``None`` se usa el singleton.

    Returns:
        Modelo ``MammoAIModel`` listo para entrenamiento o inferencia.
    """
    cfg = config or Config()
    mcfg = cfg.model_cfg

    density_cfg = mcfg.get("density_head", {})
    num_density = density_cfg.get("num_classes", 4) if density_cfg.get("enabled", True) else 0

    model = MammoAIModel(
        architecture=mcfg.get("architecture", "efficientnet_b3"),
        num_classes=mcfg.get("num_classes", 3),
        num_density_classes=num_density,
        pretrained=mcfg.get("pretrained", True),
        dropout_rate=mcfg.get("dropout_rate", 0.3),
    )
    return model


# ====================================================================== #
#  Checkpoint helpers
# ====================================================================== #

def save_checkpoint(
    model: MammoAIModel,
    optimizer: torch.optim.Optimizer,
    epoch: int,
    metrics: Dict[str, float],
    path: Union[str, Path],
    scheduler: Optional[Any] = None,
) -> Path:
    """
    Guarda un checkpoint completo del entrenamiento.

    Args:
        model: Modelo a guardar.
        optimizer: Optimizador con su estado.
        epoch: Número de la época actual.
        metrics: Diccionario de métricas (e.g. ``{"val_auc": 0.95}``).
        path: Ruta de destino del checkpoint.
        scheduler: Scheduler de learning rate (opcional).

    Returns:
        ``Path`` del checkpoint guardado.
    """
    p = Path(path)
    ensure_dir(p.parent)

    checkpoint = {
        "epoch": epoch,
        "model_state_dict": model.state_dict(),
        "optimizer_state_dict": optimizer.state_dict(),
        "metrics": metrics,
        "architecture": model.architecture,
        "num_classes": model.num_classes,
        "num_density_classes": model.num_density_classes,
    }
    if scheduler is not None:
        checkpoint["scheduler_state_dict"] = scheduler.state_dict()

    torch.save(checkpoint, p)
    logger.info("Checkpoint guardado en {p} (época {e})", p=p, e=epoch)
    return p


def load_checkpoint(
    path: Union[str, Path],
    model: Optional[MammoAIModel] = None,
    optimizer: Optional[torch.optim.Optimizer] = None,
    scheduler: Optional[Any] = None,
    device: Optional[torch.device] = None,
) -> Dict[str, Any]:
    """
    Carga un checkpoint y restaura estados del modelo/optimizador.

    Si no se pasa un modelo, solo devuelve el diccionario del checkpoint.

    Args:
        path: Ruta al archivo del checkpoint.
        model: Modelo en el que restaurar los pesos (opcional).
        optimizer: Optimizador en el que restaurar el estado (opcional).
        scheduler: Scheduler en el que restaurar el estado (opcional).
        device: Dispositivo al que mapear los tensores.

    Returns:
        Diccionario completo del checkpoint.

    Raises:
        FileNotFoundError: Si el checkpoint no existe.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Checkpoint no encontrado: {p}")

    map_loc = device or torch.device("cpu")
    checkpoint = torch.load(p, map_location=map_loc, weights_only=False)

    if model is not None:
        model.load_state_dict(checkpoint["model_state_dict"])
        logger.info("Pesos del modelo restaurados desde {p}", p=p)

    if optimizer is not None and "optimizer_state_dict" in checkpoint:
        optimizer.load_state_dict(checkpoint["optimizer_state_dict"])
        logger.info("Estado del optimizador restaurado")

    if scheduler is not None and "scheduler_state_dict" in checkpoint:
        scheduler.load_state_dict(checkpoint["scheduler_state_dict"])
        logger.info("Estado del scheduler restaurado")

    return checkpoint
