"""
Dataset y DataLoaders para MammoAI.

Proporciona ``MammographyDataset`` (subclase de ``torch.utils.data.Dataset``)
con soporte multi-etiqueta (clasificación + densidad), augmentación basada
en Albumentations y una función factoría ``get_dataloaders`` que devuelve
DataLoaders de entrenamiento, validación y prueba con muestreo ponderado.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
from typing import Any, Dict, List, Optional, Tuple, Union

import albumentations as A
import cv2
import numpy as np
import pandas as pd
import torch
from albumentations.pytorch import ToTensorV2
from loguru import logger
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler

from src.config import Config
from src.preprocessing import preprocess_image


# ====================================================================== #
#  Transforms (Albumentations)
# ====================================================================== #

def get_train_transforms(cfg: Config) -> A.Compose:
    """
    Devuelve el pipeline de augmentación para entrenamiento.

    Incluye flips, rotaciones, ajustes de brillo/contraste,
    zoom (ShiftScaleRotate) y normalización ImageNet.

    Args:
        cfg: Instancia de ``Config`` del proyecto.

    Returns:
        Pipeline ``A.Compose`` de Albumentations.
    """
    aug = cfg.augmentation_cfg
    pp = cfg.preprocessing_cfg
    size = pp.get("resize", [384, 384])
    mean = pp.get("normalize_mean", [0.485, 0.456, 0.406])
    std = pp.get("normalize_std", [0.229, 0.224, 0.225])

    zoom = aug.get("zoom_range", [0.9, 1.1])
    scale_low = zoom[0] - 1.0   # e.g. -0.1
    scale_high = zoom[1] - 1.0  # e.g.  0.1

    transforms_list: list[Any] = [
        A.Resize(height=size[0], width=size[1]),
    ]

    if aug.get("horizontal_flip", True):
        transforms_list.append(A.HorizontalFlip(p=0.5))

    if aug.get("vertical_flip", False):
        transforms_list.append(A.VerticalFlip(p=0.5))

    transforms_list.extend([
        A.Rotate(limit=aug.get("rotation_limit", 15), p=0.5),
        A.Affine(
            translate_percent={"x": (-0.05, 0.05), "y": (-0.05, 0.05)},
            scale=(1 + scale_low, 1 + scale_high),
            rotate=0,
            p=0.5,
        ),
        A.RandomBrightnessContrast(
            brightness_limit=aug.get("brightness_limit", 0.1),
            contrast_limit=aug.get("contrast_limit", 0.1),
            p=0.5,
        ),
        A.GaussianBlur(blur_limit=(3, 5), p=0.2),
        A.GaussNoise(p=0.2),
        A.CoarseDropout(
            num_holes_range=(1, 4),
            hole_height_range=(0.02, 0.05),
            hole_width_range=(0.02, 0.05),
            p=0.3,
        ),
        A.Normalize(mean=mean, std=std),
        ToTensorV2(),
    ])

    return A.Compose(transforms_list)


def get_val_transforms(cfg: Config) -> A.Compose:
    """
    Devuelve el pipeline de transformación para validación/prueba.

    Solo incluye redimensionado y normalización (sin augmentación).

    Args:
        cfg: Instancia de ``Config`` del proyecto.

    Returns:
        Pipeline ``A.Compose`` de Albumentations.
    """
    pp = cfg.preprocessing_cfg
    size = pp.get("resize", [384, 384])
    mean = pp.get("normalize_mean", [0.485, 0.456, 0.406])
    std = pp.get("normalize_std", [0.229, 0.224, 0.225])

    return A.Compose([
        A.Resize(height=size[0], width=size[1]),
        A.Normalize(mean=mean, std=std),
        ToTensorV2(),
    ])


# ====================================================================== #
#  Dataset
# ====================================================================== #

class MammographyDataset(Dataset):
    """
    Dataset de PyTorch para mamografías con soporte multi-etiqueta.

    Carga imágenes desde rutas listadas en un CSV y devuelve tensores
    con dos etiquetas: clasificación (Normal/Benigno/Maligno) y densidad
    mamaria (ACR a/b/c/d).

    El CSV debe contener al menos las columnas:
      - ``image_path``: ruta relativa o absoluta a la imagen.
      - ``label``: etiqueta de clasificación (entero 0-2).
      - ``density`` (opcional): etiqueta de densidad (entero 0-3).

    Attributes:
        dataframe: DataFrame de pandas con las muestras.
        transform: Pipeline de transformación de Albumentations.
        class_names: Nombres de las clases de clasificación.
        density_names: Nombres de las clases de densidad.
    """

    CLASS_NAMES: List[str] = ["Normal", "Benigno", "Maligno"]
    DENSITY_NAMES: List[str] = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]

    def __init__(
        self,
        csv_path: Union[str, Path],
        transform: Optional[A.Compose] = None,
        image_col: str = "image_path",
        label_col: str = "label",
        density_col: str = "density",
        data_root: Optional[Union[str, Path]] = None,
    ) -> None:
        """
        Inicializa el dataset leyendo el CSV de anotaciones.

        Args:
            csv_path: Ruta al archivo CSV con las anotaciones.
            transform: Pipeline de augmentación/normalización.
            image_col: Nombre de la columna con las rutas de imagen.
            label_col: Nombre de la columna con la etiqueta de clasificación.
            density_col: Nombre de la columna con la etiqueta de densidad.
            data_root: Directorio raíz para resolver rutas relativas de imágenes.
        """
        csv_path = Path(csv_path)
        if not csv_path.exists():
            raise FileNotFoundError(f"CSV no encontrado: {csv_path}")

        self.dataframe: pd.DataFrame = pd.read_csv(csv_path)
        self.transform = transform
        self.image_col = image_col
        self.label_col = label_col
        self.density_col = density_col
        self.data_root = Path(data_root) if data_root else csv_path.parent
        self.class_names = self.CLASS_NAMES
        self.density_names = self.DENSITY_NAMES
        self.has_density = density_col in self.dataframe.columns

        logger.info(
            "MammographyDataset inicializado: {n} muestras | "
            "densidad={has_d}",
            n=len(self.dataframe),
            has_d=self.has_density,
        )

    # ------------------------------------------------------------------ #
    #  Protocolo Dataset
    # ------------------------------------------------------------------ #

    def __len__(self) -> int:
        """Devuelve el número total de muestras."""
        return len(self.dataframe)

    def __getitem__(self, index: int) -> Dict[str, Any]:
        """
        Obtiene una muestra por índice.

        Args:
            index: Índice de la muestra en el DataFrame.

        Returns:
            Diccionario con:
              - ``image``: Tensor ``(C, H, W)`` de la imagen.
              - ``label``: Tensor escalar con la etiqueta de clasificación.
              - ``density``: Tensor escalar con la etiqueta de densidad
                             (-1 si no disponible).
              - ``path``: Ruta al archivo de imagen (str).
        """
        row = self.dataframe.iloc[index]
        img_path = self._resolve_image_path(row[self.image_col])
        label = int(row[self.label_col])
        density = int(row[self.density_col]) if self.has_density else -1

        # Cargar imagen
        image = self._load_image(img_path)

        # Aplicar transformaciones
        if self.transform is not None:
            transformed = self.transform(image=image)
            image_tensor = transformed["image"]
        else:
            # Fallback: convertir a tensor manualmente
            image_tensor = torch.from_numpy(
                image.transpose(2, 0, 1).astype(np.float32)
            )

        return {
            "image": image_tensor,
            "label": torch.tensor(label, dtype=torch.long),
            "density": torch.tensor(density, dtype=torch.long),
            "path": str(img_path),
        }

    # ------------------------------------------------------------------ #
    #  Helpers internos
    # ------------------------------------------------------------------ #

    def _resolve_image_path(self, raw_path: str) -> Path:
        """
        Resuelve la ruta de la imagen, absoluta o relativa al data_root.

        Args:
            raw_path: Ruta tal como aparece en el CSV.

        Returns:
            ``Path`` absoluto a la imagen.

        Raises:
            FileNotFoundError: Si la imagen no existe.
        """
        p = Path(raw_path)
        candidates = [p] if p.is_absolute() else [self.data_root / p]
        # Rutas portables: "data/processed/..." relativas a la raíz del proyecto, y rutas
        # absolutas de otro equipo reubicadas bajo el data/ local.
        candidates.append(PROJECT_ROOT / p)
        parts = Path(str(raw_path).replace("\\", "/")).parts
        if "data" in parts:
            candidates.append(PROJECT_ROOT.joinpath(*parts[len(parts) - 1 - parts[::-1].index("data"):]))
        for candidate in candidates:
            if candidate.exists():
                return candidate
        raise FileNotFoundError(f"Imagen no encontrada: {p}")

    def _load_image(self, path: Path) -> np.ndarray:
        """
        Carga una imagen en formato RGB como array NumPy ``uint8``.

        Soporta archivos DICOM y formatos estándar.

        Args:
            path: Ruta a la imagen.

        Returns:
            Array ``uint8`` de forma ``(H, W, 3)``.
        """
        suffix = path.suffix.lower()
        if suffix in {".dcm", ".dicom"}:
            from src.preprocessing import dicom_to_png
            gray = dicom_to_png(path)
            return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)

        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError(f"No se pudo cargar la imagen: {path}")
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

    # ------------------------------------------------------------------ #
    #  Estadísticas de clase
    # ------------------------------------------------------------------ #

    def get_class_weights(self) -> torch.Tensor:
        """
        Calcula pesos inversamente proporcionales a la frecuencia de cada clase.

        Útil para compensar el desbalance de clases en la función de pérdida.

        Returns:
            Tensor con el peso de cada clase (tamaño ``num_classes``).
        """
        labels = self.dataframe[self.label_col].values
        counts = np.bincount(labels, minlength=len(self.CLASS_NAMES))
        total = counts.sum()
        weights = total / (len(counts) * counts.astype(np.float64) + 1e-8)
        logger.debug("Pesos de clase: {w}", w=weights)
        return torch.tensor(weights, dtype=torch.float32)

    def get_density_weights(self) -> torch.Tensor:
        """
        Calcula pesos de clase para la tarea de densidad mamaria.

        Returns:
            Tensor con el peso de cada categoría de densidad.
        """
        if not self.has_density:
            return torch.ones(len(self.DENSITY_NAMES), dtype=torch.float32)
        labels = self.dataframe[self.density_col].values
        valid = labels[labels >= 0]
        counts = np.bincount(valid, minlength=len(self.DENSITY_NAMES))
        total = counts.sum()
        weights = total / (len(counts) * counts.astype(np.float64) + 1e-8)
        return torch.tensor(weights, dtype=torch.float32)

    def get_sample_weights(self) -> torch.Tensor:
        """
        Genera pesos por muestra para ``WeightedRandomSampler``.

        Returns:
            Tensor de longitud ``len(self)`` con el peso de cada muestra.
        """
        class_weights = self.get_class_weights()
        labels = self.dataframe[self.label_col].values
        sample_weights = class_weights[labels]
        return sample_weights

    def class_distribution(self) -> Dict[str, int]:
        """
        Devuelve la distribución de clases de clasificación.

        Returns:
            Diccionario ``{nombre_clase: conteo}``.
        """
        labels = self.dataframe[self.label_col].values
        counts = np.bincount(labels, minlength=len(self.CLASS_NAMES))
        return {name: int(c) for name, c in zip(self.CLASS_NAMES, counts)}


# ====================================================================== #
#  Función factoría de DataLoaders
# ====================================================================== #

def get_dataloaders(
    train_csv: Union[str, Path],
    val_csv: Union[str, Path],
    test_csv: Optional[Union[str, Path]] = None,
    config: Optional[Config] = None,
    data_root: Optional[Union[str, Path]] = None,
) -> Dict[str, DataLoader]:
    """
    Crea DataLoaders de entrenamiento, validación y opcionalmente prueba.

    El DataLoader de entrenamiento usa ``WeightedRandomSampler`` para
    manejar el desbalance de clases.

    Args:
        train_csv: CSV con las muestras de entrenamiento.
        val_csv: CSV con las muestras de validación.
        test_csv: CSV con las muestras de prueba (opcional).
        config: Instancia de ``Config``. Si es ``None`` se usa el singleton.
        data_root: Raíz de datos para resolver rutas relativas.

    Returns:
        Diccionario con claves ``"train"``, ``"val"`` y opcionalmente
        ``"test"``, cada una con su ``DataLoader``.
    """
    cfg = config or Config()
    tcfg = cfg.training_cfg
    batch_size: int = tcfg.get("batch_size", 16)
    num_workers: int = tcfg.get("num_workers", 4)

    train_transform = get_train_transforms(cfg)
    val_transform = get_val_transforms(cfg)

    # Datasets
    train_ds = MammographyDataset(
        csv_path=train_csv,
        transform=train_transform,
        data_root=data_root,
    )
    val_ds = MammographyDataset(
        csv_path=val_csv,
        transform=val_transform,
        data_root=data_root,
    )

    # Sampler ponderado para entrenamiento
    sample_weights = train_ds.get_sample_weights()
    sampler = WeightedRandomSampler(
        weights=sample_weights.tolist(),
        num_samples=len(train_ds),
        replacement=True,
    )

    loaders: Dict[str, DataLoader] = {
        "train": DataLoader(
            train_ds,
            batch_size=batch_size,
            sampler=sampler,
            num_workers=num_workers,
            pin_memory=True,
            drop_last=True,
        ),
        "val": DataLoader(
            val_ds,
            batch_size=batch_size,
            shuffle=False,
            num_workers=num_workers,
            pin_memory=True,
        ),
    }

    if test_csv is not None:
        test_ds = MammographyDataset(
            csv_path=test_csv,
            transform=val_transform,
            data_root=data_root,
        )
        loaders["test"] = DataLoader(
            test_ds,
            batch_size=batch_size,
            shuffle=False,
            num_workers=num_workers,
            pin_memory=True,
        )

    logger.info(
        "DataLoaders creados → train={t}, val={v}, test={te}",
        t=len(train_ds),
        v=len(val_ds),
        te=len(loaders.get("test", {}).dataset) if "test" in loaders else 0,
    )
    return loaders
