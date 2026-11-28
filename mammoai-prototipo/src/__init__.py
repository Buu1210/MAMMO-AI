"""
MammoAI - Sistema de Inteligencia Artificial para Análisis de Mamografías.

Módulo principal del paquete MammoAI que provee herramientas para el
pre-diagnóstico automatizado de mamografías usando aprendizaje profundo.

Componentes principales:
    - config: Carga de configuración del proyecto.
    - preprocessing: Pipeline de preprocesamiento de imágenes.
    - dataset: Manejo de datos y DataLoaders de PyTorch.
    - model: Arquitectura MammoAIModel con doble cabeza.
    - train: Bucle de entrenamiento con soporte multi-fase.
    - evaluate: Suite completa de métricas de evaluación.
    - gradcam: Visualización de mapas de activación Grad-CAM.
    - dicom_handler: Lectura y conversión de archivos DICOM.
    - bilateral_analysis: Análisis bilateral de asimetría.
    - database: Persistencia de resultados con SQLAlchemy.
    - auth: Autenticación JWT, MFA (TOTP) y RBAC.
    - deidentify: Desidentificación DICOM PS 3.15 (perfil básico).
    - feedback: Revisión radiológica y concordancia con la IA.
    - dicom_server: Servidor DICOM C-STORE (integración hospitalaria).
    - dicom_export: Exportación de resultados a DICOM SC y SR.
    - utils: Utilidades generales del proyecto.
"""

__version__ = "1.0.0"
__author__ = "MammoAI Team"
__project__ = "MammoAI"

from src.config import Config
from src.utils import setup_logging, set_seed

__all__ = [
    "__version__",
    "__author__",
    "__project__",
    "Config",
    "setup_logging",
    "set_seed",
]
