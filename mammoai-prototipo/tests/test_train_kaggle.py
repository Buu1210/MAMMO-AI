"""
Pruebas de las opciones de entrenamiento para Kaggle (src/train.py):
checkpoint "_last" por época, reanudación exacta, tope de horas y SWA.

Usan un modelo diminuto en CPU y datos sintéticos en memoria: no
entrenan el modelo real ni tocan models/.
"""

from pathlib import Path

import pytest
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

import src.train as train_mod
from src.config import Config
from src.train import Trainer, update_bn_stats


class FakeConfig(Config):
    """Config independiente del singleton, con rutas en un directorio temporal."""

    def __new__(cls, *args, **kwargs):
        return object.__new__(cls)

    def __init__(self, root: Path, training: dict) -> None:
        self._root = root
        self.data = {"training": training}
        self.device = torch.device("cpu")
        self._initialized = True

    @property
    def training_cfg(self):
        return self.data["training"]

    def get_path(self, name: str) -> Path:
        p = self._root / name
        p.mkdir(parents=True, exist_ok=True)
        return p


class TinyModel(nn.Module):
    architecture = "tiny"
    num_classes = 3
    num_density_classes = 4

    def __init__(self) -> None:
        super().__init__()
        self.backbone = nn.Sequential(nn.Conv2d(3, 4, 3, padding=1), nn.BatchNorm2d(4), nn.ReLU(),
                                      nn.AdaptiveAvgPool2d(1), nn.Flatten())
        self.cls = nn.Linear(4, 3)
        self.den = nn.Linear(4, 4)

    def forward(self, x):
        f = self.backbone(x)
        return {"classification": self.cls(f), "density": self.den(f)}

    def freeze_backbone(self):
        for p in self.backbone.parameters():
            p.requires_grad = False

    def unfreeze_backbone(self, last_n_layers=None):
        for p in self.backbone.parameters():
            p.requires_grad = True

    def summary(self):
        return None


class TinyData(Dataset):
    class_names = ["Normal", "Benigno", "Maligno"]

    def __init__(self, n: int = 12) -> None:
        g = torch.Generator().manual_seed(0)
        self.x = torch.randn(n, 3, 16, 16, generator=g)
        self.y = torch.arange(n) % 3

    def __len__(self):
        return len(self.y)

    def __getitem__(self, i):
        return {"image": self.x[i], "label": self.y[i], "density": torch.tensor(-1), "path": str(i)}

    def get_class_weights(self):
        return torch.ones(3)

    def get_density_weights(self):
        return torch.ones(4)


def _training(**extra):
    base = {
        "phase1": {"name": "F1", "epochs": 2, "learning_rate": 1e-3, "freeze_backbone": True},
        "phase2": {"name": "F2", "epochs": 1, "learning_rate": 1e-4, "freeze_backbone": False},
        "batch_size": 4, "scheduler": "cosine_annealing", "monitor_metric": "f1_macro",
        "early_stopping_patience": 10, "loss_weights": {"classification": 1.0, "density": 0.0},
    }
    base.update(extra)
    return base


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    def fake_loaders(**kwargs):
        ds = TinyData()
        return {"train": DataLoader(ds, batch_size=4), "val": DataLoader(ds, batch_size=4), "test": None}

    monkeypatch.setattr(train_mod, "get_dataloaders", fake_loaders)
    splits = tmp_path / "data_splits"
    splits.mkdir()
    for name in ("train.csv", "val.csv"):
        (splits / name).write_text("image_path,label\n", encoding="utf-8")

    def make(**extra):
        cfg = FakeConfig(tmp_path, _training(**extra))
        return Trainer(cfg, model=TinyModel(), checkpoint_path=tmp_path / "models" / "m.pth")

    return tmp_path, make


def test_por_defecto_sin_swa_ni_corte(setup):
    tmp, make = setup
    trainer = make()
    history = trainer.fit()
    assert len(history) == 3
    assert (tmp / "models" / "m.pth").exists()
    assert (tmp / "models" / "m_last.pth").exists()
    assert not (tmp / "models" / "m_swa.pth").exists()
    assert trainer.stopped_for_time is False


def test_tope_de_horas_y_reanudacion_exacta(setup):
    tmp, make = setup
    first = make(max_hours=1e-9)
    first.fit()
    assert first.stopped_for_time is True
    last = tmp / "models" / "m_last.pth"
    meta = torch.load(last, map_location="cpu", weights_only=False)["metrics"]
    assert meta["phase_index"] == 0 and meta["epoch_in_phase"] == 1

    second = make()
    second.resume_from = last
    history = second.fit()
    assert second.stopped_for_time is False
    # 1 época antes del corte + 1 restante de la fase 1 + 1 de la fase 2
    assert [h["epoch"] for h in history] == [1, 2, 3]


def test_swa_guarda_checkpoint_cargable(setup):
    tmp, make = setup
    trainer = make(swa={"enabled": True, "epochs": 2, "lr": 1e-4})
    trainer.fit()
    swa = tmp / "models" / "m_swa.pth"
    assert swa.exists()
    state = torch.load(swa, map_location="cpu", weights_only=False)["model_state_dict"]
    TinyModel().load_state_dict(state, strict=True)


def test_update_bn_stats_con_lotes_diccionario():
    model = TinyModel()
    bn = model.backbone[1]
    assert torch.all(bn.running_mean == 0)
    update_bn_stats(model, DataLoader(TinyData(), batch_size=4), torch.device("cpu"))
    assert not torch.all(bn.running_mean == 0)
    assert bn.momentum == 0.1
