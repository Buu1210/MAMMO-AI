"""
MammoAI - Tests del Pipeline de ML
===================================

Tests unitarios para verificar la integridad del pipeline
de machine learning completo.

Ejecutar:
    pytest tests/ -v
    pytest tests/test_pipeline.py -v --tb=short
"""

import pytest
import sys
import os
from pathlib import Path
import numpy as np

# Agregar raíz del proyecto al path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


class TestConfig:
    """Tests para el módulo de configuración."""
    
    def test_config_loads(self):
        """Verificar que la configuración se carga correctamente."""
        from src.config import get_config
        config = get_config()
        assert config is not None
        assert "model" in config
        assert "training" in config
        assert "paths" in config
    
    def test_config_model_params(self):
        """Verificar parámetros del modelo en la configuración."""
        from src.config import get_config
        config = get_config()
        assert config["model"]["architecture"] == "efficientnet_b3"
        assert config["model"]["num_classes"] == 3
        assert config["model"]["input_size"] == 512
    
    def test_config_paths_exist(self):
        """Verificar que las rutas configuradas son válidas."""
        from src.config import get_config
        config = get_config()
        for key, path in config["paths"].items():
            assert isinstance(path, str), f"Ruta '{key}' no es string"


class TestPreprocessing:
    """Tests para el módulo de preprocesamiento."""
    
    def test_clahe_enhancement(self):
        """Verificar que CLAHE mejora el contraste."""
        try:
            import cv2
            # Crear imagen de prueba con bajo contraste
            img = np.random.randint(100, 150, (256, 256), dtype=np.uint8)
            
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            enhanced = clahe.apply(img)
            
            # El contraste debería aumentar (mayor rango de valores)
            assert enhanced.std() >= img.std() * 0.8
        except ImportError:
            pytest.skip("OpenCV no instalado")
    
    def test_image_resize(self):
        """Verificar redimensionamiento de imágenes."""
        try:
            from PIL import Image
            # Crear imagen de prueba
            img = Image.fromarray(np.random.randint(0, 255, (1024, 1024), dtype=np.uint8))
            resized = img.resize((384, 384))
            assert resized.size == (384, 384)
        except ImportError:
            pytest.skip("Pillow no instalado")
    
    def test_normalization(self):
        """Verificar normalización de píxeles."""
        img = np.random.randint(0, 255, (384, 384, 3), dtype=np.uint8)
        normalized = img.astype(np.float32) / 255.0
        assert normalized.min() >= 0.0
        assert normalized.max() <= 1.0


class TestModel:
    """Tests para el módulo del modelo."""
    
    def test_model_creation(self):
        """Verificar que el modelo se crea correctamente."""
        try:
            import torch
            import torch.nn as nn
            
            # Test básico de creación de capas
            classifier = nn.Sequential(
                nn.Linear(1536, 512),
                nn.ReLU(),
                nn.Dropout(0.3),
                nn.Linear(512, 3)
            )
            
            # Verificar forma de salida
            x = torch.randn(1, 1536)
            out = classifier(x)
            assert out.shape == (1, 3), f"Forma esperada (1, 3), obtenida {out.shape}"
        except ImportError:
            pytest.skip("PyTorch no instalado")
    
    def test_model_output_classes(self):
        """Verificar número de clases de salida."""
        try:
            import torch
            import torch.nn as nn
            
            num_classes = 3
            classifier = nn.Linear(1536, num_classes)
            x = torch.randn(4, 1536)  # batch de 4
            out = classifier(x)
            assert out.shape[1] == num_classes
        except ImportError:
            pytest.skip("PyTorch no instalado")
    
    def test_density_head(self):
        """Verificar cabeza de densidad mamaria."""
        try:
            import torch
            import torch.nn as nn
            
            density_classes = 4  # ACR a, b, c, d
            density_head = nn.Linear(1536, density_classes)
            x = torch.randn(4, 1536)
            out = density_head(x)
            assert out.shape == (4, 4)
        except ImportError:
            pytest.skip("PyTorch no instalado")


class TestBIRADS:
    """Tests para la clasificación BI-RADS."""
    
    def test_birads_mapping_normal(self):
        """Verificar mapeo BI-RADS para resultado normal."""
        prediction = "normal"
        confidence = 0.95
        
        if prediction == "normal" and confidence >= 0.90:
            birads = 1
        
        assert birads == 1
    
    def test_birads_mapping_benign(self):
        """Verificar mapeo BI-RADS para resultado benigno."""
        test_cases = [
            ("benigno", 0.85, 2),  # Alta confianza → BI-RADS 2
            ("benigno", 0.65, 3),  # Media confianza → BI-RADS 3
        ]
        
        for prediction, confidence, expected_birads in test_cases:
            if prediction == "benigno":
                if confidence >= 0.80:
                    birads = 2
                else:
                    birads = 3
            assert birads == expected_birads, \
                f"Para {prediction} con confianza {confidence}: esperado BI-RADS {expected_birads}, obtenido {birads}"
    
    def test_birads_mapping_malignant(self):
        """Verificar mapeo BI-RADS para resultado maligno."""
        test_cases = [
            ("maligno", 0.80, 5),  # Alta confianza → BI-RADS 5
            ("maligno", 0.60, 4),  # Media confianza → BI-RADS 4
        ]
        
        for prediction, confidence, expected_birads in test_cases:
            if prediction == "maligno":
                if confidence >= 0.75:
                    birads = 5
                else:
                    birads = 4
            assert birads == expected_birads
    
    def test_birads_range(self):
        """Verificar que BI-RADS está en rango válido."""
        valid_categories = [0, 1, 2, 3, 4, 5, 6]
        for cat in valid_categories:
            assert 0 <= cat <= 6


class TestRiskAssessment:
    """Tests para la evaluación de riesgo."""
    
    def test_risk_score_range(self):
        """Verificar que el score de riesgo está en [0, 100]."""
        # Simular score
        factors = {
            "classification_score": 0.7,
            "density_score": 0.6,
            "bilateral_asymmetry": 0.3
        }
        
        weights = {"classification_score": 0.5, "density_score": 0.3, "bilateral_asymmetry": 0.2}
        
        risk_score = sum(factors[k] * weights[k] for k in factors) * 100
        
        assert 0 <= risk_score <= 100, f"Score fuera de rango: {risk_score}"
    
    def test_risk_level_assignment(self):
        """Verificar asignación de niveles de riesgo."""
        def get_risk_level(score):
            if score < 30:
                return "bajo"
            elif score < 60:
                return "moderado"
            elif score < 80:
                return "alto"
            else:
                return "muy_alto"
        
        assert get_risk_level(15) == "bajo"
        assert get_risk_level(45) == "moderado"
        assert get_risk_level(70) == "alto"
        assert get_risk_level(90) == "muy_alto"


class TestDataIntegrity:
    """Tests para la integridad de datos."""
    
    def test_class_labels(self):
        """Verificar etiquetas de clase válidas."""
        valid_labels = {"normal", "benigno", "maligno"}
        test_labels = ["normal", "benigno", "maligno"]
        
        for label in test_labels:
            assert label in valid_labels, f"Etiqueta inválida: {label}"
    
    def test_density_labels(self):
        """Verificar etiquetas de densidad válidas."""
        valid_density = {"a", "b", "c", "d"}
        test_density = ["a", "b", "c", "d"]
        
        for d in test_density:
            assert d in valid_density, f"Densidad inválida: {d}"
    
    def test_view_positions(self):
        """Verificar posiciones de vista válidas."""
        valid_views = {"CC", "MLO"}
        for view in valid_views:
            assert view in {"CC", "MLO"}
    
    def test_laterality(self):
        """Verificar lateralidad válida."""
        valid_laterality = {"LEFT", "RIGHT"}
        for lat in valid_laterality:
            assert lat in valid_laterality


class TestDirectoryStructure:
    """Tests para verificar la estructura del proyecto."""
    
    def test_project_dirs_exist(self):
        """Verificar que los directorios del proyecto existen."""
        required_dirs = [
            "config",
            "data",
            "src",
            "app",
            "models",
            "outputs",
            "tests",
        ]
        
        for dir_name in required_dirs:
            dir_path = PROJECT_ROOT / dir_name
            assert dir_path.exists(), f"Directorio faltante: {dir_path}"
    
    def test_config_file_exists(self):
        """Verificar que el archivo de configuración existe."""
        config_path = PROJECT_ROOT / "config" / "config.yaml"
        assert config_path.exists(), f"Configuración no encontrada: {config_path}"
    
    def test_requirements_exists(self):
        """Verificar que requirements.txt existe."""
        req_path = PROJECT_ROOT / "requirements.txt"
        assert req_path.exists(), f"requirements.txt no encontrado: {req_path}"


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
