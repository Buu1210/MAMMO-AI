"""
Módulo de entrenamiento para MammoAI.

Implementa ``Trainer`` con:

  * Entrenamiento en 2 fases:
      - Fase 1: backbone congelado, solo cabezas entrenables.
      - Fase 2: fine-tuning de las últimas capas del backbone.
  * Mixed precision (``torch.amp.autocast`` + ``GradScaler``) en CUDA.
  * Scheduler ``CosineAnnealingWarmRestarts`` por fase.
  * ``EarlyStopping`` sobre la métrica de monitorización.
  * Loss combinada Clasificación + Densidad con pesos configurables.
  * Guardado del mejor checkpoint (``models/best_model.pth``) evaluado
    por AUC/F1 (prioridad clínica: AUC maligno vs resto).

Uso:
    python -m src.train [--config ...] [--train-csv ...] [--val-csv ...] [--resume ...]
    python main.py train
"""

from __future__ import annotations

import argparse
import json
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from loguru import logger
from tqdm import tqdm

from src.config import Config
from src.dataset import get_dataloaders
from src.model import get_model, load_checkpoint, save_checkpoint
from src.utils import ensure_dir, set_seed, setup_logging

MONITOR_METRICS = ("auc_maligno", "auc", "f1_macro")


# ====================================================================== #
#  Función de pérdida combinada
# ====================================================================== #

def focal_loss(
    logits: torch.Tensor,
    targets: torch.Tensor,
    weight: Optional[torch.Tensor] = None,
    gamma: float = 2.0,
    label_smoothing: float = 0.0,
) -> torch.Tensor:
    """
    Focal Loss para clasificación multiclase.

    Penaliza de forma dinámica las muestras bien clasificadas y enfoca el
    gradiente en las difíciles (falsos negativos en clases minoritarias),
    lo que mejora la sensibilidad en la clase clínica prioritaria.

    Args:
        logits: Logits ``(B, C)``.
        targets: Etiquetas ``(B,)``.
        weight: Pesos por clase ``(C,)`` (opcional).
        gamma: Factor de enfoque; ``gamma=0`` equivale a cross-entropy.
        label_smoothing: Suavizado de etiquetas (opcional).

    Returns:
        Pérdida escalar (media del batch).
    """
    ce = F.cross_entropy(
        logits, targets, weight=weight, reduction="none",
        label_smoothing=label_smoothing,
    )
    p_t = torch.exp(-ce)
    focal = ((1.0 - p_t) ** gamma) * ce
    return focal.mean()


def combined_loss(
    outputs: Dict[str, torch.Tensor],
    labels: torch.Tensor,
    density: torch.Tensor,
    cls_weights: torch.Tensor,
    den_weights: torch.Tensor,
    w_cls: float = 1.0,
    w_den: float = 0.5,
    gamma: float = 0.0,
    label_smoothing: float = 0.0,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """
    Calcula la pérdida combinada Clasificación + Densidad.

    La pérdida de clasificación usa Focal Loss si ``gamma > 0``; en caso
    contrario es cross-entropy estándar. La pérdida de densidad se computa
    únicamente sobre muestras con etiqueta de densidad válida
    (``density >= 0``).

    Args:
        outputs: Salida del modelo (claves ``classification`` y ``density``).
        labels: Etiquetas de clasificación ``(B,)``.
        density: Etiquetas de densidad ``(B,)``; ``-1`` indica ausente.
        cls_weights: Pesos por clase para la clasificación.
        den_weights: Pesos por clase para la densidad.
        w_cls: Peso de la pérdida de clasificación.
        w_den: Peso de la pérdida de densidad.
        gamma: Factor de enfoque de Focal Loss (0 = cross-entropy).
        label_smoothing: Suavizado de etiquetas (opcional).

    Returns:
        Tupla ``(loss_total, loss_cls, loss_den)`` (las dos últimas
        desacopladas del grafo).
    """
    logits_cls = outputs["classification"]
    if gamma > 0:
        loss_cls = focal_loss(
            logits_cls, labels, weight=cls_weights,
            gamma=gamma, label_smoothing=label_smoothing,
        )
    else:
        loss_cls = F.cross_entropy(
            logits_cls, labels, weight=cls_weights,
            label_smoothing=label_smoothing,
        )

    logits_den = outputs["density"]
    valid = density >= 0
    if valid.any():
        loss_den = F.cross_entropy(
            logits_den[valid], density[valid], weight=den_weights
        )
    else:
        loss_den = logits_den.sum() * 0.0

    loss = w_cls * loss_cls + w_den * loss_den
    return loss, loss_cls.detach(), loss_den.detach()


@torch.no_grad()
def update_bn_stats(model: torch.nn.Module, loader: Any, device: torch.device) -> None:
    """
    Recalcula las estadísticas de BatchNorm con una pasada por ``loader``.

    Igual que ``torch.optim.swa_utils.update_bn`` pero acepta lotes en
    forma de diccionario (``batch["image"]``) o de tensor.
    """
    bns = [m for m in model.modules() if isinstance(m, torch.nn.modules.batchnorm._BatchNorm)]
    if not bns:
        return
    momenta = {}
    for bn in bns:
        bn.reset_running_stats()
        momenta[bn] = bn.momentum
        bn.momentum = None  # media acumulativa exacta
    was_training = model.training
    model.train()
    for batch in loader:
        images = batch["image"] if isinstance(batch, dict) else (batch[0] if isinstance(batch, (list, tuple)) else batch)
        model(images.to(device))
    for bn in bns:
        bn.momentum = momenta[bn]
    model.train(was_training)


# ====================================================================== #
#  EarlyStopping
# ====================================================================== #

class EarlyStopping:
    """
    Detención temprana del entrenamiento por estancamiento de una métrica.

    Args:
        patience: Número de evaluaciones sin mejora antes de detener.
        min_delta: Mejora mínima requerida para considerar progreso.
    """

    def __init__(self, patience: int = 7, min_delta: float = 1e-4) -> None:
        self.patience = max(int(patience), 1)
        self.min_delta = float(min_delta)
        self.counter = 0
        self.best_score: Optional[float] = None

    def reset(self) -> None:
        """Reinicia el contador (útil al cambiar de fase)."""
        self.counter = 0
        self.best_score = None

    def step(self, score: float) -> bool:
        """
        Registra una evaluación y decide si detener el entrenamiento.

        Args:
            score: Valor actual de la métrica monitorizada.

        Returns:
            ``True`` si se debe detener el entrenamiento.
        """
        if self.best_score is None or score > self.best_score + self.min_delta:
            self.best_score = score
            self.counter = 0
            return False
        self.counter += 1
        return self.counter >= self.patience


# ====================================================================== #
#  Métricas de validación
# ====================================================================== #

def compute_val_metrics(
    y_true: np.ndarray,
    y_score: np.ndarray,
    y_pred: np.ndarray,
    density_true: Optional[np.ndarray] = None,
    density_pred: Optional[np.ndarray] = None,
    class_names: Optional[List[str]] = None,
) -> Dict[str, float]:
    """
    Calcula las métricas de validación de clasificación (y densidad).

    Args:
        y_true: Etiquetas reales ``(N,)``.
        y_score: Probabilidades predichas ``(N, C)``.
        y_pred: Clases predichas ``(N,)``.
        density_true: Etiquetas reales de densidad (opcional).
        density_pred: Predicciones de densidad (opcional).
        class_names: Nombres de clase para las claves del diccionario.

    Returns:
        Diccionario con accuracy, F1, AUC (multiclase y maligno vs resto),
        sensibilidad/especificidad por clase y accuracy de densidad.
    """
    from sklearn.metrics import (
        accuracy_score,
        confusion_matrix,
        f1_score,
        recall_score,
        roc_auc_score,
    )

    eps = 1e-8
    n_classes = y_score.shape[1]
    names = class_names or [f"clase_{i}" for i in range(n_classes)]

    metrics: Dict[str, float] = {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "f1_macro": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
        "f1_weighted": float(
            f1_score(y_true, y_pred, average="weighted", zero_division=0)
        ),
    }

    # --- AUC ---------------------------------------------------------- #
    try:
        metrics["auc"] = float(
            roc_auc_score(
                y_true, y_score, multi_class="ovr", average="macro",
                labels=list(range(n_classes)),
            )
        )
    except (ValueError, TypeError):
        metrics["auc"] = np.nan

    # AUC clínico: maligno (índice 2) vs resto — prioridad de detección
    try:
        y_bin = (y_true == n_classes - 1).astype(int)
        metrics["auc_maligno"] = float(roc_auc_score(y_bin, y_score[:, n_classes - 1]))
    except (ValueError, TypeError):
        metrics["auc_maligno"] = np.nan

    # --- Sensibilidad / Especificidad por clase ------------------------ #
    cm = confusion_matrix(y_true, y_pred, labels=list(range(n_classes)))
    tp = np.diag(cm).astype(np.float64)
    fn = cm.sum(axis=1) - tp
    fp = cm.sum(axis=0) - tp
    tn = cm.sum() - (tp + fp + fn)
    sensitivity = tp / (tp + fn + eps)
    specificity = tn / (tn + fp + eps)

    for i, name in enumerate(names):
        metrics[f"sensitivity_{name.lower()}"] = float(sensitivity[i])
        metrics[f"specificity_{name.lower()}"] = float(specificity[i])

    # Alias explícitos con prioridad clínica
    metrics["sensitivity_maligno"] = float(sensitivity[n_classes - 1])
    metrics["specificity_maligno"] = float(specificity[n_classes - 1])

    # --- Densidad ------------------------------------------------------ #
    if density_true is not None and density_pred is not None and len(density_true):
        metrics["density_accuracy"] = float(accuracy_score(density_true, density_pred))
    else:
        metrics["density_accuracy"] = np.nan

    return metrics


# ====================================================================== #
#  Trainer
# ====================================================================== #

class Trainer:
    """
    Orquestador del entrenamiento en dos fases del modelo MammoAI.

    Args:
        config: Instancia de ``Config``, ruta al YAML o ``None`` (singleton).
        train_csv: CSV de entrenamiento. Por defecto ``data/splits/train.csv``.
        val_csv: CSV de validación. Por defecto ``data/splits/val.csv``.
        test_csv: CSV de prueba (opcional, no se usa durante el ajuste).
        data_root: Raíz para resolver rutas relativas de imágenes.
        resume_from: Checkpoint desde el que reanudar el entrenamiento.
        checkpoint_path: Ruta de guardado del mejor checkpoint
                         (por defecto ``models/best_model.pth``).
        model: Modelo opcional ya construido; si es ``None`` se crea
               desde la configuración.
    """

    def __init__(
        self,
        config: Optional[Union[Config, str, Path]] = None,
        train_csv: Optional[Union[str, Path]] = None,
        val_csv: Optional[Union[str, Path]] = None,
        test_csv: Optional[Union[str, Path]] = None,
        data_root: Optional[Union[str, Path]] = None,
        resume_from: Optional[Union[str, Path]] = None,
        checkpoint_path: Optional[Union[str, Path]] = None,
        model: Optional[torch.nn.Module] = None,
    ) -> None:
        self.config = self._resolve_config(config)
        self.device = self.config.device

        splits_dir = self.config.get_path("data_splits")
        self.train_csv = Path(train_csv) if train_csv else splits_dir / "train.csv"
        self.val_csv = Path(val_csv) if val_csv else splits_dir / "val.csv"
        self.test_csv = None
        if test_csv is not None:
            self.test_csv = Path(test_csv)
        elif (splits_dir / "test.csv").exists():
            self.test_csv = splits_dir / "test.csv"

        self.data_root = Path(data_root) if data_root else None
        self.resume_from = Path(resume_from) if resume_from else None
        self.checkpoint_path = (
            Path(checkpoint_path)
            if checkpoint_path
            else self.config.get_path("models")
            / str(self.config.training_cfg.get("checkpoint_name", "best_model.pth"))
        )
        self.stopped_for_time = False
        self.model = model

        self.loaders: Optional[Dict[str, Any]] = None
        self.history: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    #  Configuración
    # ------------------------------------------------------------------ #
    @staticmethod
    def _resolve_config(config: Optional[Union[Config, str, Path]]) -> Config:
        if config is None:
            return Config()
        if isinstance(config, Config):
            return config
        if isinstance(config, (str, Path)):
            return Config(str(config))
        raise TypeError(
            "El parámetro 'config' debe ser una instancia de Config, "
            f"una ruta al YAML o None (recibido: {type(config).__name__})"
        )

    def _build_phases(self, tcfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Construye la lista de fases de entrenamiento desde la configuración.

        Returns:
            Lista de diccionarios con nombre, épocas, lr y política de
            congelación del backbone.
        """
        phases: List[Dict[str, Any]] = []
        for key, default_name in (("phase1", "Fase 1"), ("phase2", "Fase 2")):
            p = tcfg.get(key, {}) or {}
            epochs = int(p.get("epochs", 0))
            if epochs <= 0:
                continue
            phases.append({
                "key": key,
                "name": p.get("name", default_name),
                "epochs": epochs,
                "lr": float(p.get("learning_rate", 1e-4)),
                "freeze_backbone": bool(p.get("freeze_backbone", key == "phase1")),
                "unfreeze_layers": p.get("unfreeze_layers"),
            })
        if not phases:
            raise ValueError(
                "La configuración no define ninguna fase con epochs > 0 "
                "(revisa 'training.phase1' y 'training.phase2' en config.yaml)"
            )
        return phases

    def _build_optimizer(
        self,
        model: torch.nn.Module,
        lr: float,
        tcfg: Dict[str, Any],
    ) -> torch.optim.Optimizer:
        opt_name = str(tcfg.get("optimizer", "adamw")).lower()
        weight_decay = float(tcfg.get("weight_decay", 1e-4))
        params = [p for p in model.parameters() if p.requires_grad]

        if opt_name == "adamw":
            return torch.optim.AdamW(params, lr=lr, weight_decay=weight_decay)
        if opt_name == "adam":
            return torch.optim.Adam(params, lr=lr, weight_decay=weight_decay)
        if opt_name == "sgd":
            return torch.optim.SGD(
                params, lr=lr, weight_decay=weight_decay, momentum=0.9, nesterov=True
            )
        raise ValueError(
            f"Optimizador no soportado: '{opt_name}' (usa adamw, adam o sgd)"
        )

    def _build_scheduler(
        self,
        optimizer: torch.optim.Optimizer,
        phase: Dict[str, Any],
        tcfg: Dict[str, Any],
    ) -> Any:
        scheduler_name = str(tcfg.get("scheduler", "cosine_annealing")).lower()
        epochs = phase["epochs"]
        lr = phase["lr"]
        eta_min = lr * float(tcfg.get("scheduler_eta_min_factor", 0.01))

        if scheduler_name in ("cosine_annealing", "cosine_warm_restarts", "cosine"):
            main = torch.optim.lr_scheduler.CosineAnnealingWarmRestarts(
                optimizer, T_0=epochs, T_mult=1, eta_min=eta_min
            )
        elif scheduler_name in ("cosine_flat", "cosineannealinglr"):
            main = torch.optim.lr_scheduler.CosineAnnealingLR(
                optimizer, T_max=epochs, eta_min=eta_min
            )
        elif scheduler_name in ("step", "steplr"):
            main = torch.optim.lr_scheduler.StepLR(
                optimizer, step_size=max(epochs // 3, 1), gamma=0.5
            )
        else:
            raise ValueError(f"Scheduler no soportado: '{scheduler_name}'")

        warmup_epochs = int(tcfg.get("warmup_epochs", 0))
        if warmup_epochs <= 0:
            return main

        def _warmup(epoch: int) -> float:
            return float(epoch + 1) / float(max(warmup_epochs, 1))

        warmup = torch.optim.lr_scheduler.LambdaLR(optimizer, _warmup)
        return torch.optim.lr_scheduler.SequentialLR(
            optimizer, [warmup, main], milestones=[warmup_epochs]
        )

    # ------------------------------------------------------------------ #
    #  Época de entrenamiento
    # ------------------------------------------------------------------ #
    def _train_epoch(
        self,
        model: torch.nn.Module,
        phase: Dict[str, Any],
        optimizer: torch.optim.Optimizer,
        scheduler: Any,
        scaler: Optional[torch.amp.GradScaler],
        cls_weights: torch.Tensor,
        den_weights: torch.Tensor,
        w_cls: float,
        w_den: float,
        grad_clip: float,
        accum_steps: int = 1,
        gamma: float = 0.0,
        label_smoothing: float = 0.0,
    ) -> Tuple[float, float, float]:
        """
        Ejecuta una época completa de entrenamiento.

        ``accum_steps > 1`` acumula gradientes de varios batches antes de
        actualizar los pesos (batch efectivo = batch_size * accum_steps),
        necesario en GPUs de poca VRAM.

        Returns:
            Tupla ``(loss_total, loss_cls, loss_den)`` promediadas.
        """
        model.train()
        device = self.device
        loader = self.loaders["train"]

        if scaler is not None:
            amp_ctx = torch.amp.autocast(device_type=device.type, enabled=True)
        else:
            amp_ctx = nullcontext()

        total_loss = total_cls = total_den = 0.0
        n_batches = 0
        last_batch = len(loader)

        pbar = tqdm(loader, desc=f"{phase['name']} · train", leave=False)
        optimizer.zero_grad(set_to_none=True)

        for batch_idx, batch in enumerate(pbar):
            images = batch["image"].to(device, non_blocking=True)
            labels = batch["label"].to(device, non_blocking=True)
            density = batch["density"].to(device, non_blocking=True)

            with amp_ctx:
                outputs = model(images)
                loss, loss_cls, loss_den = combined_loss(
                    outputs, labels, density,
                    cls_weights, den_weights, w_cls, w_den,
                    gamma=gamma, label_smoothing=label_smoothing,
                )

            loss = loss / accum_steps

            if scaler is not None:
                scaler.scale(loss).backward()
            else:
                loss.backward()

            if (batch_idx + 1) % accum_steps == 0 or (batch_idx + 1) == last_batch:
                if scaler is not None:
                    if grad_clip > 0:
                        scaler.unscale_(optimizer)
                        torch.nn.utils.clip_grad_norm_(model.parameters(), grad_clip)
                    scaler.step(optimizer)
                    scaler.update()
                else:
                    if grad_clip > 0:
                        torch.nn.utils.clip_grad_norm_(model.parameters(), grad_clip)
                    optimizer.step()
                optimizer.zero_grad(set_to_none=True)

            total_loss += loss.item() * accum_steps
            total_cls += loss_cls.item()
            total_den += loss_den.item()
            n_batches += 1
            pbar.set_postfix(loss=f"{loss.item() * accum_steps:.4f}")

        scheduler.step()
        return (
            total_loss / max(n_batches, 1),
            total_cls / max(n_batches, 1),
            total_den / max(n_batches, 1),
        )

    # ------------------------------------------------------------------ #
    #  Validación
    # ------------------------------------------------------------------ #
    @torch.no_grad()
    def _validate(self, model: torch.nn.Module) -> Dict[str, float]:
        """
        Evalúa el modelo sobre el conjunto de validación.

        Returns:
            Diccionario con las métricas calculadas por ``compute_val_metrics``.
        """
        model.eval()
        device = self.device
        val_ds = self.loaders["val"].dataset

        y_true: List[int] = []
        y_score: List[np.ndarray] = []
        y_pred: List[int] = []
        d_true: List[int] = []
        d_pred: List[int] = []

        for batch in self.loaders["val"]:
            images = batch["image"].to(device, non_blocking=True)
            outputs = model(images)

            probs = F.softmax(outputs["classification"], dim=1).cpu().numpy()
            y_true.extend(batch["label"].tolist())
            y_score.append(probs)
            y_pred.extend(np.argmax(probs, axis=1).tolist())

            den = batch["density"]
            if (den >= 0).any():
                den_probs = F.softmax(outputs["density"], dim=1).cpu().numpy()
                d_true.extend(den.tolist())
                d_pred.extend(np.argmax(den_probs, axis=1).tolist())

        n_classes = len(val_ds.class_names)
        y_true_arr = np.asarray(y_true)
        y_score_arr = np.vstack(y_score) if y_score else np.zeros((0, n_classes))
        y_pred_arr = np.asarray(y_pred)

        metrics = compute_val_metrics(
            y_true_arr,
            y_score_arr,
            y_pred_arr,
            density_true=np.asarray(d_true) if d_true else None,
            density_pred=np.asarray(d_pred) if d_pred else None,
            class_names=val_ds.class_names,
        )
        return metrics

    # ------------------------------------------------------------------ #
    #  Entrenamiento completo
    # ------------------------------------------------------------------ #
    def fit(self) -> List[Dict[str, Any]]:
        """
        Ejecuta el entrenamiento completo en dos fases.

        Returns:
            Lista de diccionarios con el historial por época.
        """
        cfg = self.config
        tcfg = cfg.training_cfg
        device = self.device

        for csv_path in (self.train_csv, self.val_csv):
            if not csv_path.exists():
                raise FileNotFoundError(
                    f"CSV de datos no encontrado: {csv_path}\n"
                    "Genera los splits con el script de descarga/preparación "
                    "del dataset o pásalos con --train-csv / --val-csv."
                )

        set_seed(int(tcfg.get("seed", 42)))

        self.loaders = get_dataloaders(
            train_csv=self.train_csv,
            val_csv=self.val_csv,
            test_csv=self.test_csv,
            config=cfg,
            data_root=self.data_root,
        )

        model = self.model if self.model is not None else get_model(cfg)
        model.to(device)
        model.summary()

        train_ds = self.loaders["train"].dataset
        cls_weights = train_ds.get_class_weights().to(device)
        den_weights = train_ds.get_density_weights().to(device)

        # Sobreescritura opcional de pesos de clase (prioridad clínica)
        override = tcfg.get("class_weight_override")
        if override:
            cls_weights = torch.tensor(
                [float(x) for x in override], dtype=torch.float32, device=device
            )
            logger.info("Pesos de clase sobreescritos: {w}", w=cls_weights.tolist())

        loss_weights = tcfg.get("loss_weights", {}) or {}
        w_cls = float(loss_weights.get("classification", 1.0))
        w_den = float(loss_weights.get("density", 0.5))

        loss_cfg = tcfg.get("loss", {}) or {}
        gamma = float(loss_cfg.get("focal_gamma", 0.0))
        label_smoothing = float(loss_cfg.get("label_smoothing", 0.0))

        patience = int(tcfg.get("early_stopping_patience", 7))
        grad_clip = float(tcfg.get("grad_clip_norm", 1.0))
        monitor_name = str(tcfg.get("monitor_metric", "auc_maligno"))
        if monitor_name not in MONITOR_METRICS:
            raise ValueError(
                f"Métrica de monitorización no válida: '{monitor_name}'. "
                f"Opciones: {', '.join(MONITOR_METRICS)}"
            )

        phases = self._build_phases(tcfg)

        use_amp = device.type == "cuda"
        scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None
        accum_steps = max(1, int(tcfg.get("gradient_accumulation_steps", 1)))

        best_path = self.checkpoint_path
        ensure_dir(best_path.parent)
        # Checkpoint de "última época": permite reanudar tras un corte
        # (p. ej. el límite de 12 h de Kaggle) sin perder progreso.
        last_path = best_path.with_name(best_path.stem + "_last.pth")
        max_hours = float(tcfg.get("max_hours", 0) or 0)
        t_start = time.time()

        early = EarlyStopping(patience=patience)
        best_monitor = float("-inf")
        global_epoch = 0
        start_phase = 0
        start_epoch = 1
        resume_state: Optional[Dict[str, Any]] = None
        if self.resume_from is not None:
            if not self.resume_from.exists():
                raise FileNotFoundError(f"Checkpoint no encontrado: {self.resume_from}")
            ckpt = load_checkpoint(self.resume_from, model=model, device=device)
            meta = ckpt.get("metrics", {}) or {}
            start_phase = int(meta.get("phase_index", 0))
            if "epoch_in_phase" in meta:
                # Reanudación exacta desde un checkpoint "_last"
                resume_state = ckpt
                start_epoch = int(meta["epoch_in_phase"]) + 1
                best_monitor = float(meta.get("best_monitor", best_monitor))
                global_epoch = int(meta.get("global_epoch", 0))
                self.history = list(meta.get("history", []))
                early.counter = int(meta.get("early_counter", 0))
                early.best_score = meta.get("early_best")
                if start_epoch > phases[min(start_phase, len(phases) - 1)]["epochs"] or meta.get("early_stopped"):
                    start_phase, start_epoch, resume_state = start_phase + 1, 1, None
                    early.reset()
            start_phase = max(start_phase, 0)
            logger.info(
                "Reanudando entrenamiento desde {p} → fase {f}, época {e}",
                p=self.resume_from, f=start_phase + 1, e=start_epoch,
            )

        logger.info(
            "Entrenamiento iniciado | fases={nf} | batch={bs} | acum={acc} | dispositivo={d} "
            "| AMP={amp} | métrica={m}",
            nf=len(phases) - start_phase,
            bs=tcfg.get("batch_size", 16),
            acc=accum_steps,
            d=device,
            amp=use_amp,
            m=monitor_name,
        )

        for phase_idx in range(start_phase, len(phases)):
            phase = phases[phase_idx]

            if phase["freeze_backbone"]:
                model.freeze_backbone()
            else:
                model.unfreeze_backbone(last_n_layers=phase.get("unfreeze_layers"))

            optimizer = self._build_optimizer(model, phase["lr"], tcfg)
            scheduler = self._build_scheduler(optimizer, phase, tcfg)
            first_epoch = 1
            if resume_state is not None and phase_idx == start_phase:
                if "optimizer_state_dict" in resume_state:
                    optimizer.load_state_dict(resume_state["optimizer_state_dict"])
                if "scheduler_state_dict" in resume_state:
                    scheduler.load_state_dict(resume_state["scheduler_state_dict"])
                first_epoch = start_epoch
            else:
                early.reset()

            logger.info(
                "━━━ {name}: {epochs} épocas, lr={lr} (desde la época {f}) ━━━",
                name=phase["name"],
                epochs=phase["epochs"],
                lr=phase["lr"],
                f=first_epoch,
            )

            for epoch in range(first_epoch, phase["epochs"] + 1):
                global_epoch += 1

                tr_loss, tr_cls, tr_den = self._train_epoch(
                    model, phase, optimizer, scheduler, scaler,
                    cls_weights, den_weights, w_cls, w_den, grad_clip,
                    accum_steps, gamma, label_smoothing,
                )
                val = self._validate(model)

                monitor = float(val.get(monitor_name, np.nan))
                if not np.isfinite(monitor):
                    monitor = float(val.get("f1_macro", 0.0))
                    if monitor_name != "f1_macro":
                        logger.warning(
                            "Métrica '{m}' no computable; se usa f1_macro como "
                            "criterio de guardado",
                            m=monitor_name,
                        )

                improved = monitor > best_monitor + 1e-4
                if improved:
                    best_monitor = monitor
                    save_checkpoint(
                        model, optimizer, global_epoch,
                        {**val, "phase_index": phase_idx, "phase": phase["key"]},
                        best_path, scheduler=scheduler,
                    )
                    logger.success(
                        "Mejor modelo guardado ({m}={v:.4f}) → {p}",
                        m=monitor_name, v=monitor, p=best_path,
                    )

                stop = early.step(monitor)

                entry: Dict[str, Any] = {
                    "phase": phase["key"],
                    "epoch": global_epoch,
                    "train_loss": round(tr_loss, 6),
                    "train_loss_cls": round(tr_cls, 6),
                    "train_loss_den": round(tr_den, 6),
                    **{f"val_{k}": v for k, v in val.items()},
                }
                self.history.append(entry)

                logger.info(
                    "[{name} · {e}/{E}] loss={l:.4f} (cls={lc:.4f}, den={ld:.4f}) | "
                    "acc={a:.4f} | f1={f:.4f} | auc_mal={am:.4f} | dens={d:.4f}"
                    + (" | ← mejor" if improved else ""),
                    name=phase["name"], e=epoch, E=phase["epochs"],
                    l=tr_loss, lc=tr_cls, ld=tr_den,
                    a=val.get("accuracy", 0.0),
                    f=val.get("f1_macro", 0.0),
                    am=val.get("auc_maligno", 0.0),
                    d=val.get("density_accuracy", 0.0),
                )

                save_checkpoint(
                    model, optimizer, global_epoch,
                    {"phase_index": phase_idx, "phase": phase["key"], "epoch_in_phase": epoch,
                     "global_epoch": global_epoch, "best_monitor": best_monitor,
                     "early_counter": early.counter, "early_best": early.best_score,
                     "early_stopped": bool(stop), "history": self.history},
                    last_path, scheduler=scheduler,
                )

                if stop:
                    logger.warning(
                        "Early stopping en {name} (época {e}): sin mejora durante "
                        "{p} evaluaciones",
                        name=phase["name"], e=epoch, p=patience,
                    )
                    break

                hours = (time.time() - t_start) / 3600
                if max_hours and hours >= max_hours:
                    self.stopped_for_time = True
                    logger.warning(
                        "Tope de tiempo alcanzado ({h:.1f} h ≥ {m} h). Progreso guardado en {p}; "
                        "reanuda con resume_from={p}",
                        h=hours, m=max_hours, p=last_path,
                    )
                    break

            if self.stopped_for_time:
                break

            # Restaurar el mejor estado antes de la siguiente fase
            if best_path.exists():
                load_checkpoint(best_path, model=model, device=device)

        swa_cfg = tcfg.get("swa", {}) or {}
        if not self.stopped_for_time and swa_cfg.get("enabled"):
            self._run_swa(
                model, swa_cfg, tcfg, best_path, scaler, cls_weights, den_weights,
                w_cls, w_den, grad_clip, accum_steps, gamma, label_smoothing,
            )

        self._save_history()
        self._plot_history()
        logger.success(
            "Entrenamiento {estado}. Mejor {m}={v:.4f} → {p}",
            estado="pausado por tiempo" if self.stopped_for_time else "finalizado",
            m=monitor_name, v=best_monitor, p=best_path,
        )
        return self.history

    # ------------------------------------------------------------------ #
    #  SWA (Stochastic Weight Averaging)
    # ------------------------------------------------------------------ #
    @torch.no_grad()
    def _update_bn(self, model: torch.nn.Module) -> None:
        """
        Recalcula las estadísticas de BatchNorm del modelo promediado.

        Equivale a ``torch.optim.swa_utils.update_bn``, pero el DataLoader
        del proyecto devuelve diccionarios (``batch["image"]``).
        """
        update_bn_stats(model, self.loaders["train"], self.device)

    def _run_swa(
        self, model, swa_cfg, tcfg, best_path, scaler, cls_weights, den_weights,
        w_cls, w_den, grad_clip, accum_steps, gamma, label_smoothing,
    ) -> Optional[Path]:
        """
        Entrena unas épocas extra con lr constante y promedia los pesos.

        Parte del mejor checkpoint, con todo el backbone descongelado.
        Guarda el promedio como ``<checkpoint>_swa.pth`` con la misma
        estructura que el resto de checkpoints, para que ``src.serving``
        lo cargue sin cambios. No reemplaza al mejor checkpoint.
        """
        from torch.optim.swa_utils import SWALR, AveragedModel

        epochs = int(swa_cfg.get("epochs", 5))
        lr = float(swa_cfg.get("lr", 2.0e-5))
        if epochs <= 0:
            return None
        if best_path.exists():
            load_checkpoint(best_path, model=model, device=self.device)
        model.unfreeze_backbone(last_n_layers=None)
        optimizer = self._build_optimizer(model, lr, tcfg)
        swa_model = AveragedModel(model)
        swa_scheduler = SWALR(optimizer, swa_lr=lr, anneal_epochs=1)
        phase = {"key": "swa", "name": "SWA", "epochs": epochs, "lr": lr}
        logger.info("━━━ SWA: {e} épocas, lr={lr} ━━━", e=epochs, lr=lr)

        for epoch in range(1, epochs + 1):
            tr_loss, tr_cls, tr_den = self._train_epoch(
                model, phase, optimizer, swa_scheduler, scaler,
                cls_weights, den_weights, w_cls, w_den, grad_clip,
                accum_steps, gamma, label_smoothing,
            )
            swa_model.update_parameters(model)
            logger.info("[SWA · {e}/{E}] loss={l:.4f}", e=epoch, E=epochs, l=tr_loss)

        averaged = swa_model.module
        self._update_bn(averaged)
        val = self._validate(averaged)
        swa_path = best_path.with_name(best_path.stem + "_swa.pth")
        save_checkpoint(averaged, optimizer, epochs, {**val, "phase": "swa"}, swa_path)
        last_epoch = max((int(h["epoch"]) for h in self.history if isinstance(h.get("epoch"), int)), default=0)
        self.history.append({"phase": "swa", "epoch": last_epoch + epochs,
                             **{f"val_{k}": v for k, v in val.items()}})
        logger.success(
            "SWA guardado → {p} (auc_maligno={a:.4f})", p=swa_path, a=val.get("auc_maligno", float("nan")),
        )
        return swa_path

    # ------------------------------------------------------------------ #
    #  Historial y curvas
    # ------------------------------------------------------------------ #
    def _save_history(self) -> Path:
        outputs_dir = self.config.get_path("outputs")
        df = pd.DataFrame(self.history)
        csv_path = outputs_dir / "training_history.csv"
        df.to_csv(csv_path, index=False)

        json_path = outputs_dir / "training_history.json"
        json_path.write_text(
            json.dumps(self.history, indent=2, default=str),
            encoding="utf-8",
        )
        logger.info("Historial guardado en {p}", p=csv_path)
        return csv_path

    def _plot_history(self) -> None:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except ImportError:
            logger.warning("matplotlib no disponible; se omite la gráfica de curvas")
            return

        df = pd.DataFrame(self.history)
        if df.empty:
            return

        fig, axes = plt.subplots(1, 2, figsize=(14, 5))

        axes[0].plot(df["epoch"], df["train_loss"], label="Loss total", color="#0ea5e9")
        axes[0].plot(df["epoch"], df["train_loss_cls"], label="Loss clasificación",
                     color="#f59e0b", alpha=0.8)
        axes[0].plot(df["epoch"], df["train_loss_den"], label="Loss densidad",
                     color="#10b981", alpha=0.8)
        axes[0].set_xlabel("Época")
        axes[0].set_ylabel("Loss")
        axes[0].set_title("Curvas de pérdida")
        axes[0].legend()
        axes[0].grid(alpha=0.3)

        for col, label in (
            ("val_accuracy", "Accuracy"),
            ("val_f1_macro", "F1 (macro)"),
            ("val_auc_maligno", "AUC maligno"),
        ):
            if col in df.columns:
                axes[1].plot(df["epoch"], df[col], label=label, marker="o", ms=3)
        axes[1].set_xlabel("Época")
        axes[1].set_ylabel("Métrica")
        axes[1].set_title("Métricas de validación")
        axes[1].legend()
        axes[1].grid(alpha=0.3)

        fig.tight_layout()
        out_path = self.config.get_path("outputs") / "training_curves.png"
        fig.savefig(out_path, dpi=130)
        plt.close(fig)
        logger.info("Curvas de entrenamiento guardadas en {p}", p=out_path)


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para el entrenamiento."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Entrenamiento en 2 fases (EfficientNet-B3)"
    )
    parser.add_argument("--config", default=None, help="Ruta al config.yaml")
    parser.add_argument("--train-csv", default=None, help="CSV de entrenamiento")
    parser.add_argument("--val-csv", default=None, help="CSV de validación")
    parser.add_argument("--test-csv", default=None, help="CSV de prueba (opcional)")
    parser.add_argument("--data-root", default=None, help="Raíz de las imágenes")
    parser.add_argument("--resume", default=None, help="Checkpoint para reanudar")
    parser.add_argument("--output", default=None,
                        help="Ruta del checkpoint (default models/best_model.pth)")
    args = parser.parse_args()

    setup_logging()
    trainer = Trainer(
        config=args.config,
        train_csv=args.train_csv,
        val_csv=args.val_csv,
        test_csv=args.test_csv,
        data_root=args.data_root,
        resume_from=args.resume,
        checkpoint_path=args.output,
    )
    trainer.fit()


if __name__ == "__main__":
    main()
