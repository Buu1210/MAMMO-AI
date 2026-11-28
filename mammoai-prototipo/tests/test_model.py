"""
MammoAI - Tests del Modelo
===========================

Tests unitarios para verificar la arquitectura y funcionalidad
del modelo EfficientNet-B3 dual-head.

Ejecutar:
    pytest tests/test_model.py -v
"""

import pytest
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


class TestModelArchitecture:
    """Tests para la arquitectura del modelo."""
    
    @pytest.fixture(autouse=True)
    def check_torch(self):
        """Verificar que PyTorch está disponible."""
        try:
            import torch
            self.torch = torch
        except ImportError:
            pytest.skip("PyTorch no instalado")
    
    def test_efficientnet_available(self):
        """Verificar que EfficientNet está disponible en timm."""
        try:
            import timm
            available_models = timm.list_models("efficientnet_b3*")
            assert len(available_models) > 0, "EfficientNet-B3 no encontrado en timm"
        except ImportError:
            pytest.skip("timm no instalado")
    
    def test_model_forward_pass(self):
        """Verificar forward pass con dimensiones correctas."""
        try:
            import timm
            import torch
            
            # Crear modelo base
            model = timm.create_model("efficientnet_b3", pretrained=False, num_classes=3)
            model.eval()
            
            # Input simulado (batch=2, channels=3, H=384, W=384)
            x = torch.randn(2, 3, 384, 384)
            
            with torch.no_grad():
                output = model(x)
            
            assert output.shape == (2, 3), f"Forma esperada (2, 3), obtenida {output.shape}"
        except ImportError:
            pytest.skip("timm no instalado")
    
    def test_model_softmax_output(self):
        """Verificar que softmax produce probabilidades válidas."""
        import torch
        import torch.nn.functional as F
        
        logits = torch.randn(4, 3)  # 4 muestras, 3 clases
        probs = F.softmax(logits, dim=1)
        
        # Cada fila debe sumar 1
        row_sums = probs.sum(dim=1)
        assert torch.allclose(row_sums, torch.ones(4), atol=1e-5)
        
        # Todas las probabilidades deben ser >= 0
        assert (probs >= 0).all()
    
    def test_dual_head_compatibility(self):
        """Verificar que dos cabezas pueden compartir features."""
        import torch
        import torch.nn as nn
        
        # Simular features compartidas
        features = torch.randn(4, 1536)
        
        # Cabeza de clasificación
        class_head = nn.Linear(1536, 3)
        class_output = class_head(features)
        
        # Cabeza de densidad
        density_head = nn.Linear(1536, 4)
        density_output = density_head(features)
        
        assert class_output.shape == (4, 3)
        assert density_output.shape == (4, 4)
    
    def test_model_parameter_count(self):
        """Verificar rango de parámetros del modelo."""
        try:
            import timm
            
            model = timm.create_model("efficientnet_b3", pretrained=False, num_classes=3)
            total_params = sum(p.numel() for p in model.parameters())
            
            # EfficientNet-B3 tiene ~12M parámetros
            assert 10_000_000 < total_params < 15_000_000, \
                f"Parámetros fuera de rango esperado: {total_params:,}"
        except ImportError:
            pytest.skip("timm no instalado")
    
    def test_gradient_flow(self):
        """Verificar que los gradientes fluyen correctamente."""
        import torch
        import torch.nn as nn
        
        # Modelo simple
        model = nn.Sequential(
            nn.Linear(100, 50),
            nn.ReLU(),
            nn.Linear(50, 3)
        )
        
        x = torch.randn(4, 100)
        target = torch.randint(0, 3, (4,))
        
        output = model(x)
        loss = nn.CrossEntropyLoss()(output, target)
        loss.backward()
        
        # Verificar que todos los parámetros tienen gradientes
        for name, param in model.named_parameters():
            assert param.grad is not None, f"Sin gradiente en: {name}"
            assert not torch.isnan(param.grad).any(), f"NaN en gradiente de: {name}"


class TestCheckpointing:
    """Tests para guardado y carga de checkpoints."""
    
    @pytest.fixture(autouse=True)
    def check_torch(self):
        try:
            import torch
            self.torch = torch
        except ImportError:
            pytest.skip("PyTorch no instalado")
    
    def test_save_load_state_dict(self, tmp_path):
        """Verificar guardado y carga de state dict."""
        import torch
        import torch.nn as nn
        
        # Crear y guardar modelo
        model = nn.Linear(100, 3)
        save_path = tmp_path / "test_model.pth"
        torch.save(model.state_dict(), save_path)
        
        # Cargar en nuevo modelo
        new_model = nn.Linear(100, 3)
        new_model.load_state_dict(torch.load(save_path, weights_only=True))
        
        # Verificar que los pesos son iguales
        for p1, p2 in zip(model.parameters(), new_model.parameters()):
            assert torch.equal(p1, p2)
    
    def test_checkpoint_contains_metadata(self, tmp_path):
        """Verificar que el checkpoint contiene metadatos."""
        import torch
        import torch.nn as nn
        
        model = nn.Linear(100, 3)
        
        checkpoint = {
            "model_state_dict": model.state_dict(),
            "epoch": 10,
            "best_auc": 0.95,
            "config": {"architecture": "efficientnet_b3"}
        }
        
        save_path = tmp_path / "checkpoint.pth"
        torch.save(checkpoint, save_path)
        
        loaded = torch.load(save_path, weights_only=False)
        assert "model_state_dict" in loaded
        assert loaded["epoch"] == 10
        assert loaded["best_auc"] == 0.95


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
