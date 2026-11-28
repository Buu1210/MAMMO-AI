"""
Módulo de configuración para MammoAI.

Provee un cargador Singleton de la configuración YAML del proyecto,
resolución de rutas y detección automática del dispositivo de cómputo.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import torch
import yaml
from loguru import logger

# Variables locales (.env, ignorado por git): URL de PostgreSQL y clave JWT.
# No sobrescribe variables ya definidas en el entorno (útil en despliegue).
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:  # python-dotenv es opcional
    pass


class Config:
    """
    Singleton de configuración del proyecto MammoAI.

    Carga la configuración desde ``config/config.yaml`` y provee
    acceso uniforme a todos los parámetros, resolución de rutas
    absolutas y detección del dispositivo de cómputo.

    Attributes:
        data: Diccionario completo con la configuración cargada.
        project_root: Raíz absoluta del proyecto.
        device: Dispositivo de cómputo detectado (cuda / mps / cpu).
    """

    _instance: Optional[Config] = None
    _lock: threading.Lock = threading.Lock()

    # ------------------------------------------------------------------ #
    #  Singleton
    # ------------------------------------------------------------------ #
    def __new__(cls, config_path: Optional[str] = None) -> Config:
        """Devuelve la instancia única de Config, creándola si es necesario."""
        with cls._lock:
            if cls._instance is None:
                instance = super().__new__(cls)
                instance._initialized = False
                cls._instance = instance
            return cls._instance

    def __init__(self, config_path: Optional[str] = None) -> None:
        """
        Inicializa la configuración cargando el archivo YAML.

        Args:
            config_path: Ruta al archivo YAML de configuración. Si es ``None``
                         se usa ``config/config.yaml`` relativo a la raíz del
                         proyecto.
        """
        if self._initialized:
            return

        self.project_root: Path = Path(__file__).resolve().parent.parent
        if config_path is None:
            config_path = str(self.project_root / "config" / "config.yaml")

        self._config_path: Path = Path(config_path)
        self.data: Dict[str, Any] = self._load_yaml(self._config_path)
        self.device: torch.device = self._detect_device()

        # Crear directorios de trabajo si no existen
        self._create_directories()

        self._initialized = True
        logger.info(
            "Configuración cargada desde {path} | dispositivo={device}",
            path=self._config_path,
            device=self.device,
        )

    # ------------------------------------------------------------------ #
    #  Carga YAML
    # ------------------------------------------------------------------ #
    @staticmethod
    def _load_yaml(path: Path) -> Dict[str, Any]:
        """
        Lee y parsea un archivo YAML.

        Args:
            path: Ruta absoluta al archivo YAML.

        Returns:
            Diccionario con el contenido del archivo.

        Raises:
            FileNotFoundError: Si el archivo no existe.
            yaml.YAMLError: Si el archivo tiene errores de sintaxis.
        """
        if not path.exists():
            raise FileNotFoundError(f"Archivo de configuración no encontrado: {path}")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = yaml.safe_load(fh)
            return data
        except yaml.YAMLError as exc:
            logger.error("Error al parsear el archivo YAML: {exc}", exc=exc)
            raise

    # ------------------------------------------------------------------ #
    #  Detección de dispositivo
    # ------------------------------------------------------------------ #
    @staticmethod
    def _detect_device() -> torch.device:
        """
        Detecta el mejor dispositivo de cómputo disponible.

        Prioridad: CUDA → MPS (Apple Silicon) → CPU.

        Returns:
            ``torch.device`` con el dispositivo seleccionado.
        """
        if torch.cuda.is_available():
            device = torch.device("cuda")
            gpu_name = torch.cuda.get_device_name(0)
            vram = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            logger.info(
                "GPU detectada: {name} ({vram:.1f} GB VRAM)",
                name=gpu_name,
                vram=vram,
            )
        elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            device = torch.device("mps")
            logger.info("Dispositivo MPS (Apple Silicon) detectado")
        else:
            device = torch.device("cpu")
            logger.warning("No se detectó GPU; se usará CPU")
        return device

    # ------------------------------------------------------------------ #
    #  Resolución de rutas
    # ------------------------------------------------------------------ #
    def resolve_path(self, relative_path: str) -> Path:
        """
        Convierte una ruta relativa (del YAML) en absoluta.

        Args:
            relative_path: Ruta relativa respecto a la raíz del proyecto.

        Returns:
            ``Path`` absoluto.
        """
        return (self.project_root / relative_path).resolve()

    def get_path(self, key: str) -> Path:
        """
        Obtiene una ruta absoluta a partir de la clave en ``paths``.

        Args:
            key: Clave dentro de la sección ``paths`` del YAML
                 (por ejemplo ``"data_raw"``).

        Returns:
            ``Path`` absoluto correspondiente.

        Raises:
            KeyError: Si la clave no existe en la sección ``paths``.
        """
        paths_section: Dict[str, str] = self.data.get("paths", {})
        if key not in paths_section:
            raise KeyError(f"Clave '{key}' no encontrada en la sección 'paths'")
        return self.resolve_path(paths_section[key])

    # ------------------------------------------------------------------ #
    #  Acceso a secciones
    # ------------------------------------------------------------------ #
    def get(self, *keys: str, default: Any = None) -> Any:
        """
        Accede a un valor anidado en la configuración usando claves sucesivas.

        Args:
            *keys: Secuencia de claves de acceso anidado.
            default: Valor por defecto si la ruta no existe.

        Returns:
            Valor encontrado o ``default``.

        Ejemplo::

            cfg.get("model", "input_size")  # 384
        """
        node: Any = self.data
        for k in keys:
            if isinstance(node, dict):
                node = node.get(k, default)
            else:
                return default
        return node

    @property
    def model_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``model`` de la configuración."""
        return self.data.get("model", {})

    def __getitem__(self, key: str) -> Any:
        """Acceso tipo diccionario a las secciones de primer nivel."""
        return self.data[key]

    def __contains__(self, key: str) -> bool:
        """Permite comprobar ``"seccion" in config``."""
        return key in self.data

    @property
    def training_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``training`` de la configuración."""
        return self.data.get("training", {})

    @property
    def preprocessing_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``preprocessing`` de la configuración."""
        return self.data.get("preprocessing", {})

    @property
    def augmentation_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``augmentation`` de la configuración."""
        return self.data.get("augmentation", {})

    @property
    def gradcam_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``gradcam`` de la configuración."""
        return self.data.get("gradcam", {})

    @property
    def risk_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``risk_assessment`` de la configuración."""
        return self.data.get("risk_assessment", {})

    @property
    def database_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``database`` de la configuración."""
        return self.data.get("database", {})

    @property
    def auth_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``auth`` de la configuración (JWT/MFA/RBAC)."""
        return self.data.get("auth", {})

    @property
    def birads_cfg(self) -> Dict[str, Any]:
        """Devuelve la sección ``birads`` de la configuración."""
        return self.data.get("birads", {})

    # ------------------------------------------------------------------ #
    #  Creación de directorios
    # ------------------------------------------------------------------ #
    def _create_directories(self) -> None:
        """Crea todos los directorios definidos en la sección ``paths``."""
        paths_section: Dict[str, str] = self.data.get("paths", {})
        for key, rel in paths_section.items():
            abs_path = self.resolve_path(rel)
            abs_path.mkdir(parents=True, exist_ok=True)
            logger.debug("Directorio asegurado: {p}", p=abs_path)

    # ------------------------------------------------------------------ #
    #  Representación
    # ------------------------------------------------------------------ #
    def __repr__(self) -> str:
        return (
            f"Config(project='{self.get('project', 'name')}', "
            f"version='{self.get('project', 'version')}', "
            f"device={self.device})"
        )

    # ------------------------------------------------------------------ #
    #  Recarga
    # ------------------------------------------------------------------ #
    def reload(self) -> None:
        """Recarga la configuración desde disco."""
        self.data = self._load_yaml(self._config_path)
        logger.info("Configuración recargada desde {p}", p=self._config_path)

    @classmethod
    def reset(cls) -> None:
        """Destruye la instancia singleton (útil para pruebas)."""
        with cls._lock:
            cls._instance = None


def get_config(config_path: Optional[str] = None) -> Config:
    """
    Devuelve la instancia singleton de configuración.

    Alias funcional de ``Config(config_path)`` para compatibilidad con
    ``main.py`` y los tests del proyecto.

    Args:
        config_path: Ruta opcional al archivo YAML de configuración.

    Returns:
        Instancia ``Config`` del singleton.
    """
    return Config(config_path)
