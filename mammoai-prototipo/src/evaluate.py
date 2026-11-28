"""
Módulo de evaluación clínica para MammoAI.

Implementa ``Evaluator`` con:

  * AUC-ROC multiclase (One-vs-Rest) y AUC clínico maligno vs resto.
  * Sensibilidad (recall) por clase con prioridad clínica en la
    detección de casos malignos, y especificidad por clase.
  * Matriz de confusión y reporte de clasificación por clase.
  * Accuracy de densidad mamaria (ACR) cuando hay etiquetas.
  * Gráficos ROC y Precision-Recall (matplotlib/seaborn) y métricas
    en JSON, guardados en ``outputs/evaluation/``.

Uso:
    python -m src.evaluate [--model models/best_model_1024_scratch.pth] [--csv data/splits/test.csv]
    python main.py evaluate
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from loguru import logger
from torch.utils.data import DataLoader
from tqdm import tqdm

from src.config import Config
from src.dataset import MammographyDataset, get_val_transforms
from src.model import get_model, load_checkpoint
from src.utils import ensure_dir, setup_logging


# ====================================================================== #
#  Evaluator
# ====================================================================== #

class Evaluator:
    """
    Evaluador del modelo entrenado sobre un CSV de datos.

    Args:
        config: Instancia de ``Config``, ruta al YAML o ``None`` (singleton).
        model_path: Ruta al checkpoint. Por defecto ``models/best_model_1024_scratch.pth``.
        csv_path: CSV con las muestras a evaluar. Por defecto se busca
                  ``test.csv``, luego ``val.csv`` y luego ``train.csv``
                  dentro de ``data/splits/``.
        data_root: Raíz para resolver rutas relativas de imágenes.
        device: Dispositivo de cómputo (por defecto el de la configuración).
    """

    def __init__(
        self,
        config: Optional[Union[Config, str, Path]] = None,
        model_path: Optional[Union[str, Path]] = None,
        csv_path: Optional[Union[str, Path]] = None,
        data_root: Optional[Union[str, Path]] = None,
        device: Optional[Union[str, torch.device]] = None,
        tta: Optional[bool] = None,
        tune_csv: Optional[Union[str, Path]] = None,
    ) -> None:
        self.config = self._resolve_config(config)

        if device is None:
            self.device = self.config.device
        else:
            self.device = torch.device(device)

        eval_cfg = self.config.data.get("evaluation", {}) or {}
        self.tta = bool(eval_cfg.get("tta", False)) if tta is None else bool(tta)
        self.tune_csv = Path(tune_csv) if tune_csv else None
        self.data_root = Path(data_root) if data_root else None

        self.model_path = (
            Path(model_path)
            if model_path
            else self.config.get_path("models") / "best_model_1024_scratch.pth"
        )
        if not self.model_path.exists():
            raise FileNotFoundError(
                f"Modelo no encontrado: {self.model_path}\n"
                "Entrena el modelo primero (python main.py train) o indícalo "
                "con --model."
            )

        self.csv_path = Path(csv_path) if csv_path else self._find_eval_csv()
        if not self.csv_path.exists():
            raise FileNotFoundError(
                f"CSV de evaluación no encontrado: {self.csv_path}\n"
                "Genera los splits del dataset o pásalo con --csv."
            )

        self.model = get_model(self.config)
        load_checkpoint(self.model_path, model=self.model, device=self.device)
        self.model.to(self.device)
        self.model.eval()

        tcfg = self.config.training_cfg
        dataset = MammographyDataset(
            csv_path=self.csv_path,
            transform=get_val_transforms(self.config),
            data_root=self.data_root,
        )
        self.dataset = dataset
        self.class_names: List[str] = list(dataset.class_names)
        self.density_names: List[str] = list(dataset.density_names)
        self.loader = DataLoader(
            dataset,
            batch_size=int(tcfg.get("batch_size", 16)),
            shuffle=False,
            num_workers=int(tcfg.get("num_workers", 4)),
            pin_memory=(self.device.type == "cuda"),
        )
        self.output_dir = self.config.get_path("outputs") / "evaluation"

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

    def _find_eval_csv(self) -> Path:
        splits_dir = self.config.get_path("data_splits")
        for name in ("test.csv", "val.csv", "train.csv"):
            candidate = splits_dir / name
            if candidate.exists():
                logger.info(
                    "CSV de evaluación seleccionado automáticamente: {p}", p=candidate
                )
                return candidate
        return splits_dir / "test.csv"

    # ------------------------------------------------------------------ #
    #  Evaluación
    # ------------------------------------------------------------------ #
    @torch.no_grad()
    def evaluate(self) -> Dict[str, Any]:
        """
        Ejecuta la evaluación completa y guarda métricas y gráficos.

        Returns:
            Diccionario con las métricas calculadas, la matriz de
            confusión y las rutas de los artefactos generados.
        """
        logger.info(
            "Evaluando {samples} muestras de {csv} con el modelo {model} (TTA={tta})",
            samples=len(self.dataset),
            csv=self.csv_path,
            model=self.model_path,
            tta=self.tta,
        )

        y_true_arr, y_score_arr, d_true_arr, d_pred_arr = self._collect_scores(
            self.loader, desc="Evaluación"
        )

        # Ajuste de umbrales de decisión por clase sobre un CSV independiente
        thresholds: Optional[Dict[str, float]] = None
        if self.tune_csv is not None:
            if not self.tune_csv.exists():
                raise FileNotFoundError(f"CSV de tuning no encontrado: {self.tune_csv}")
            tune_dataset = MammographyDataset(
                csv_path=self.tune_csv,
                transform=get_val_transforms(self.config),
                data_root=self.data_root,
            )
            tune_loader = DataLoader(
                tune_dataset,
                batch_size=int(self.config.training_cfg.get("batch_size", 16)),
                shuffle=False,
                num_workers=int(self.config.training_cfg.get("num_workers", 4)),
                pin_memory=(self.device.type == "cuda"),
            )
            t_true, t_score, _, _ = self._collect_scores(
                tune_loader, desc="Ajuste de umbral"
            )
            thresholds = self._tune_thresholds(t_true, t_score)
            logger.info("Umbrales óptimos por clase: {t}", t=thresholds)

        if thresholds is not None:
            y_pred_arr = self._apply_thresholds(
                y_score_arr, thresholds, self.class_names
            )
        else:
            y_pred_arr = np.argmax(y_score_arr, axis=1)

        results: Dict[str, Any] = self._compute_metrics(
            y_true_arr, y_score_arr, y_pred_arr,
            d_true_arr, d_pred_arr,
        )
        results.update({
            "n_samples": int(len(y_true_arr)),
            "model_path": str(self.model_path),
            "csv_path": str(self.csv_path),
            "tta": bool(self.tta),
        })
        if thresholds is not None:
            results["thresholds"] = thresholds

        results["artifacts"] = self._save_artifacts(
            y_true_arr, y_score_arr, results
        )
        return results

    # ------------------------------------------------------------------ #
    #  Recolección de scores (con TTA opcional)
    # ------------------------------------------------------------------ #
    @torch.no_grad()
    def _collect_scores(
        self, loader: DataLoader, desc: str = "Evaluación"
    ) -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
        """
        Recolecta etiquetas y probabilidades de un DataLoader.

        Si ``self.tta`` está activo, promedia la probabilidad de la imagen
        original y su reflejo horizontal para mejorar la robustez.

        Returns:
            Tupla ``(y_true, y_score, density_true, density_pred)``; las dos
            últimas son ``None`` si no hay etiquetas de densidad.
        """
        y_true: List[int] = []
        y_score: List[np.ndarray] = []
        d_true: List[int] = []
        d_pred: List[int] = []

        for batch in tqdm(loader, desc=desc, leave=False):
            images = batch["image"].to(self.device, non_blocking=True)
            outputs = self.model(images)

            probs = F.softmax(outputs["classification"], dim=1)
            if self.tta:
                outputs_flip = self.model(torch.flip(images, dims=[3]))
                probs = (probs + F.softmax(outputs_flip["classification"], dim=1)) / 2.0

            y_true.extend(batch["label"].tolist())
            y_score.append(probs.cpu().numpy())

            den = batch["density"]
            if (den >= 0).any():
                den_probs = F.softmax(outputs["density"], dim=1).cpu().numpy()
                d_true.extend(den.tolist())
                d_pred.extend(np.argmax(den_probs, axis=1).tolist())

        n_classes = self.model.num_classes
        y_true_arr = np.asarray(y_true, dtype=np.int64)
        y_score_arr = np.vstack(y_score) if y_score else np.zeros((0, n_classes))
        d_true_arr = np.asarray(d_true, dtype=np.int64) if d_true else None
        d_pred_arr = np.asarray(d_pred, dtype=np.int64) if d_pred else None
        return y_true_arr, y_score_arr, d_true_arr, d_pred_arr

    def _tune_thresholds(
        self, y_true: np.ndarray, y_score: np.ndarray
    ) -> Dict[str, float]:
        """
        Calcula el umbral de decisión óptimo por clase (índice J de Youden).

        Args:
            y_true: Etiquetas reales ``(N,)``.
            y_score: Probabilidades ``(N, C)``.

        Returns:
            Diccionario ``{nombre_clase: umbral}``.
        """
        from sklearn.metrics import roc_curve

        n_classes = y_score.shape[1]
        thresholds: Dict[str, float] = {}
        default = 1.0 / max(n_classes, 1)
        for i, name in enumerate(self.class_names):
            y_bin = (y_true == i).astype(int)
            if y_bin.sum() == 0 or (y_bin == 0).all():
                thresholds[name] = default
                continue
            fpr, tpr, thr = roc_curve(y_bin, y_score[:, i])
            j = tpr - fpr
            best = int(np.argmax(j))
            thresholds[name] = float(thr[best]) if best < len(thr) else default
        return thresholds

    @staticmethod
    def _apply_thresholds(
        y_score: np.ndarray,
        thresholds: Dict[str, float],
        class_names: List[str],
    ) -> np.ndarray:
        """
        Aplica umbrales por clase: predice ``argmax_c (p_c / umbral_c)``.

        Args:
            y_score: Probabilidades ``(N, C)``.
            thresholds: Umbrales por clase.
            class_names: Orden de las clases.

        Returns:
            Vector de clases predichas ``(N,)``.
        """
        thrs = np.asarray(
            [thresholds[n] for n in class_names], dtype=np.float64
        )
        thrs = np.maximum(thrs, 1e-6)
        scaled = y_score / thrs
        return np.argmax(scaled, axis=1)

    # ------------------------------------------------------------------ #
    #  Métricas
    # ------------------------------------------------------------------ #
    def _compute_metrics(
        self,
        y_true: np.ndarray,
        y_score: np.ndarray,
        y_pred: np.ndarray,
        density_true: Optional[np.ndarray],
        density_pred: Optional[np.ndarray],
    ) -> Dict[str, Any]:
        from sklearn.metrics import (
            accuracy_score,
            classification_report,
            confusion_matrix,
            f1_score,
            precision_recall_curve,
            recall_score,
            roc_auc_score,
        )

        n_classes = y_score.shape[1]
        eps = 1e-8

        metrics: Dict[str, Any] = {
            "accuracy": float(accuracy_score(y_true, y_pred)),
            "f1_macro": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
            "f1_weighted": float(
                f1_score(y_true, y_pred, average="weighted", zero_division=0)
            ),
        }

        # --- AUC-ROC ---------------------------------------------------- #
        try:
            metrics["auc_macro"] = float(
                roc_auc_score(
                    y_true, y_score, multi_class="ovr", average="macro",
                    labels=list(range(n_classes)),
                )
            )
        except ValueError:
            metrics["auc_macro"] = None

        # AUC clínico: maligno (última clase) vs resto
        y_bin = (y_true == n_classes - 1).astype(int)
        try:
            metrics["auc_maligno"] = float(roc_auc_score(y_bin, y_score[:, n_classes - 1]))
        except ValueError:
            metrics["auc_maligno"] = None

        # --- Sensibilidad / Especificidad por clase --------------------- #
        cm = confusion_matrix(y_true, y_pred, labels=list(range(n_classes)))
        tp = np.diag(cm).astype(np.float64)
        fn = cm.sum(axis=1) - tp
        fp = cm.sum(axis=0) - tp
        tn = cm.sum() - (tp + fp + fn)
        sensitivity = tp / (tp + fn + eps)
        specificity = tn / (tn + fp + eps)

        report = classification_report(
            y_true, y_pred, labels=list(range(n_classes)),
            target_names=self.class_names, output_dict=True, zero_division=0,
        )

        per_class: Dict[str, Dict[str, float]] = {}
        for i, name in enumerate(self.class_names):
            per_class[name] = {
                "sensitivity": float(sensitivity[i]),
                "specificity": float(specificity[i]),
                "precision": float(report[name]["precision"]),
                "f1_score": float(report[name]["f1-score"]),
                "support": int(report[name]["support"]),
            }

        metrics.update({
            "sensitivity_maligno": float(sensitivity[n_classes - 1]),
            "specificity_maligno": float(specificity[n_classes - 1]),
            "per_class": per_class,
            "confusion_matrix": cm,
        })

        # --- Densidad ACR ------------------------------------------------ #
        if density_true is not None and density_pred is not None and len(density_true):
            metrics["density_accuracy"] = float(
                accuracy_score(density_true, density_pred)
            )
        else:
            metrics["density_accuracy"] = None

        return metrics

    # ------------------------------------------------------------------ #
    #  Artefactos (gráficos + JSON)
    # ------------------------------------------------------------------ #
    def _save_artifacts(
        self,
        y_true: np.ndarray,
        y_score: np.ndarray,
        results: Dict[str, Any],
    ) -> Dict[str, str]:
        ensure_dir(self.output_dir)
        artifacts: Dict[str, str] = {}

        artifacts["roc_curve"] = self._plot_roc(y_true, y_score)
        artifacts["pr_curve"] = self._plot_pr(y_true, y_score)
        artifacts["confusion_matrix"] = self._plot_confusion(
            results["confusion_matrix"]
        )

        serializable = {
            k: (v.tolist() if isinstance(v, np.ndarray) else v)
            for k, v in results.items()
            if k != "artifacts"
        }
        json_path = self.output_dir / "metrics.json"
        json_path.write_text(
            json.dumps(serializable, indent=2, default=str), encoding="utf-8"
        )
        artifacts["metrics_json"] = str(json_path.resolve())
        return artifacts

    def _plot_roc(self, y_true: np.ndarray, y_score: np.ndarray) -> str:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from sklearn.metrics import auc, roc_curve

        n_classes = y_score.shape[1]
        fig, ax = plt.subplots(figsize=(8, 8))
        colors = plt.cm.tab10(np.linspace(0, 1, max(n_classes, 1)))

        for i in range(n_classes):
            y_bin = (y_true == i).astype(int)
            fpr, tpr, _ = roc_curve(y_bin, y_score[:, i])
            roc_auc = auc(fpr, tpr)
            label = (
                f"{self.class_names[i]} (AUC={roc_auc:.3f})"
                + (" ★ clínica" if i == n_classes - 1 else "")
            )
            ax.plot(fpr, tpr, color=colors[i], lw=2.2, label=label)

        ax.plot([0, 1], [0, 1], color="gray", ls="--", lw=1.2, label="Azar")
        ax.set_xlabel("Tasa de falsos positivos (1 - Especificidad)")
        ax.set_ylabel("Tasa de verdaderos positivos (Sensibilidad)")
        ax.set_title("Curvas ROC por clase (One-vs-Rest)")
        ax.legend(loc="lower right", fontsize=9)
        ax.grid(alpha=0.3)
        fig.tight_layout()

        out = self.output_dir / "roc_curves.png"
        fig.savefig(out, dpi=140)
        plt.close(fig)
        logger.info("Curvas ROC guardadas en {p}", p=out)
        return str(out.resolve())

    def _plot_pr(self, y_true: np.ndarray, y_score: np.ndarray) -> str:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from sklearn.metrics import average_precision_score, precision_recall_curve

        n_classes = y_score.shape[1]
        fig, ax = plt.subplots(figsize=(8, 8))
        colors = plt.cm.tab10(np.linspace(0, 1, max(n_classes, 1)))

        for i in range(n_classes):
            y_bin = (y_true == i).astype(int)
            precision, recall, _ = precision_recall_curve(y_bin, y_score[:, i])
            ap = average_precision_score(y_bin, y_score[:, i])
            label = (
                f"{self.class_names[i]} (AP={ap:.3f})"
                + (" ★ clínica" if i == n_classes - 1 else "")
            )
            ax.plot(recall, precision, color=colors[i], lw=2.2, label=label)

        prevalence = float((y_true == n_classes - 1).mean())
        ax.axhline(prevalence, color="gray", ls="--", lw=1.2,
                   label=f"Prevalencia maligno ({prevalence:.2f})")
        ax.set_xlabel("Sensibilidad (Recall)")
        ax.set_ylabel("Precisión")
        ax.set_title("Curvas Precision-Recall por clase")
        ax.legend(loc="lower left", fontsize=9)
        ax.grid(alpha=0.3)
        fig.tight_layout()

        out = self.output_dir / "precision_recall_curves.png"
        fig.savefig(out, dpi=140)
        plt.close(fig)
        logger.info("Curvas Precision-Recall guardadas en {p}", p=out)
        return str(out.resolve())

    def _plot_confusion(self, cm: np.ndarray) -> str:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import seaborn as sns

        fig, ax = plt.subplots(figsize=(7, 6))
        sns.heatmap(
            cm, annot=True, fmt="d", cmap="Blues", cbar=False, ax=ax,
            xticklabels=self.class_names, yticklabels=self.class_names,
            annot_kws={"size": 14},
        )
        ax.set_xlabel("Predicción")
        ax.set_ylabel("Real")
        ax.set_title("Matriz de confusión")
        fig.tight_layout()

        out = self.output_dir / "confusion_matrix.png"
        fig.savefig(out, dpi=140)
        plt.close(fig)
        logger.info("Matriz de confusión guardada en {p}", p=out)
        return str(out.resolve())

    # ------------------------------------------------------------------ #
    #  Reporte en consola
    # ------------------------------------------------------------------ #
    def print_report(self, results: Dict[str, Any]) -> None:
        """
        Imprime un resumen legible de los resultados de la evaluación.

        Args:
            results: Diccionario devuelto por ``evaluate()``.
        """
        line = "═" * 66
        print(f"\n{line}")
        print("  RESULTADOS DE EVALUACIÓN · MammoAI")
        print(line)
        print(f"  Muestras evaluadas : {results['n_samples']}")
        print(f"  Modelo             : {results['model_path']}")
        print(f"  CSV                : {results['csv_path']}")
        print(f"{line}")
        print("  Métricas globales:")
        print(f"    Accuracy              : {results['accuracy']:.4f}")
        print(f"    F1 (macro)            : {results['f1_macro']:.4f}")
        print(f"    F1 (weighted)         : {results['f1_weighted']:.4f}")
        print(f"    AUC-ROC (multiclase)  : {self._fmt(results['auc_macro'])}")
        print(f"    AUC maligno vs resto  : {self._fmt(results['auc_maligno'])}  ★ clínica")
        print(f"    Accuracy densidad ACR : {self._fmt(results['density_accuracy'])}")
        print(f"{line}")
        print("  Sensibilidad / Especificidad por clase:")
        print(f"    {'Clase':<10} {'Sensibilidad':>14} {'Especificidad':>15} {'F1':>8} {'Soporte':>8}")
        for name, stats in results["per_class"].items():
            flag = " ★ prioridad clínica" if name == self.class_names[-1] else ""
            print(
                f"    {name:<10} {stats['sensitivity']:>14.4f} "
                f"{stats['specificity']:>15.4f} {stats['f1_score']:>8.4f} "
                f"{stats['support']:>8}{flag}"
            )
        print(f"{line}")
        print("  Matriz de confusión (filas = real, columnas = predicción):")
        cm_df = pd.DataFrame(
            results["confusion_matrix"],
            index=[f"Real: {n}" for n in self.class_names],
            columns=[f"Pred: {n}" for n in self.class_names],
        )
        print(cm_df.to_string())
        print(f"{line}")
        print("  Artefactos generados:")
        for key, path in results["artifacts"].items():
            print(f"    - {key:<18}: {path}")
        print(line)
        print("  ⚠️ Resultados de apoyo a la investigación: no sustituyen la")
        print("     evaluación de un radiólogo certificado.\n")

    @staticmethod
    def _fmt(value: Optional[float]) -> str:
        return "N/D" if value is None else f"{value:.4f}"


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para la evaluación."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Evaluación clínica del modelo"
    )
    parser.add_argument("--config", default=None, help="Ruta al config.yaml")
    parser.add_argument("--model", default=None,
                        help="Ruta al checkpoint (default models/best_model_1024_scratch.pth)")
    parser.add_argument("--csv", default=None, help="CSV de evaluación")
    parser.add_argument("--data-root", default=None, help="Raíz de las imágenes")
    parser.add_argument("--tta", action="store_true",
                        help="Aplica test-time augmentation (flip horizontal)")
    parser.add_argument("--tune-csv", default=None,
                        help="CSV para ajustar umbrales de decisión por clase")
    args = parser.parse_args()

    setup_logging()
    evaluator = Evaluator(
        config=args.config,
        model_path=args.model,
        csv_path=args.csv,
        data_root=args.data_root,
        tta=args.tta,
        tune_csv=args.tune_csv,
    )
    results = evaluator.evaluate()
    evaluator.print_report(results)


if __name__ == "__main__":
    main()
