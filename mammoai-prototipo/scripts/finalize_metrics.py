"""
Regenera los JSON de métricas de evaluación del proyecto.

1. Modelo activo (best_model_1024_scratch.pth): recalcula las métricas de
   test aplicando la regla de decisión desplegada (``argmax_c(p_c/umbral_c)``)
   con un umbral para Maligno elegido sobre val.csv para alcanzar >=85% de
   sensibilidad (objetivo clínico). Normal/Benigno mantienen Youden.
   Escribe ``outputs/evaluation/metrics.json``.

2. Modelo legacy 512 (best_model_512.pth): regenera ``metrics_512.json``
   (que quedó truncado/corrupto) con la regla original (argmax, sin umbrales),
   sin tocar los artefactos (gráficos) del modelo activo.

Uso:
    python scripts/finalize_metrics.py
"""

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
from sklearn.metrics import confusion_matrix
from torch.utils.data import DataLoader

from src.config import Config
from src.dataset import MammographyDataset, get_val_transforms
from src.evaluate import Evaluator
from src.utils import ensure_console_utf8, ensure_dir

TARGET_SENS = 0.85
MALIGNO = "Maligno"
TEST_CSV = PROJECT_ROOT / "data" / "splits" / "test.csv"
VAL_CSV = PROJECT_ROOT / "data" / "splits" / "val.csv"


def _collect(ev: Evaluator, csv_path: Path):
    ds = MammographyDataset(
        csv_path=csv_path,
        transform=get_val_transforms(ev.config),
        data_root=ev.data_root,
    )
    tcfg = ev.config.training_cfg
    loader = DataLoader(
        ds,
        batch_size=int(tcfg.get("batch_size", 16)),
        shuffle=False,
        num_workers=int(tcfg.get("num_workers", 2)),
        pin_memory=(ev.device.type == "cuda"),
    )
    return ev._collect_scores(loader, desc=csv_path.name)


def _metrics_only(ev: Evaluator, y_true, y_score, y_pred, d_true, d_pred):
    res = ev._compute_metrics(y_true, y_score, y_pred, d_true, d_pred)
    res.update({
        "n_samples": int(len(y_true)),
        "model_path": str(ev.model_path),
        "csv_path": str(ev.csv_path),
        "tta": bool(ev.tta),
    })
    return res


def _sens_spec_maligno(y_true, y_pred, mal_idx):
    cm = confusion_matrix(y_true, y_pred, labels=list(range(3)))
    tp = cm[mal_idx, mal_idx]
    fn = cm[mal_idx].sum() - tp
    fp = cm[:, mal_idx].sum() - tp
    tn = cm.sum() - tp - fp - fn
    return float(tp / (tp + fn + 1e-9)), float(tn / (tn + fp + 1e-9))


def _save(res: dict, path: Path):
    serializable = {
        k: (v.tolist() if isinstance(v, np.ndarray) else v)
        for k, v in res.items()
    }
    path.write_text(
        json.dumps(serializable, indent=2, default=str), encoding="utf-8"
    )


def regenerate_scratch(cfg: Config, out_dir: Path):
    ev = Evaluator(
        config=cfg,
        model_path=PROJECT_ROOT / "models" / "best_model_1024_scratch.pth",
        csv_path=TEST_CSV,
        tta=True,
    )
    mal_idx = ev.class_names.index(MALIGNO)
    v_true, v_score, _, _ = _collect(ev, VAL_CSV)
    base = ev._tune_thresholds(v_true, v_score)

    # Barrido del umbral Maligno (descendente) bajo la regla desplegada.
    chosen = None
    for u in np.arange(0.52, 0.04, -0.02):
        thr = dict(base)
        thr[MALIGNO] = float(round(u, 4))
        v_pred = ev._apply_thresholds(v_score, thr, ev.class_names)
        vs, vsp = _sens_spec_maligno(v_true, v_pred, mal_idx)
        if vs >= TARGET_SENS:
            chosen = (thr[MALIGNO], vs, vsp)
            break

    if chosen is None:
        raise SystemExit("No se alcanzó 85% de sensibilidad en val.")

    mal_thr, val_sens, val_spec = chosen
    thresholds = dict(base)
    thresholds[MALIGNO] = mal_thr

    y_true, y_score, d_true, d_pred = ev._collect_scores(ev.loader, desc="test")
    y_pred = ev._apply_thresholds(y_score, thresholds, ev.class_names)
    res = _metrics_only(ev, y_true, y_score, y_pred, d_true, d_pred)
    res.update({
        "thresholds": thresholds,
        "umbral_maligno_objetivo_sens": TARGET_SENS,
        "val_sens_maligno_umbral": val_sens,
        "val_spec_maligno_umbral": val_spec,
    })
    _save(res, out_dir / "metrics.json")
    print("metrics.json  ->", {k: res[k] for k in (
        "accuracy", "f1_macro", "auc_maligno", "sensitivity_maligno",
        "specificity_maligno", "density_accuracy",
    )})
    print("thresholds    ->", thresholds)
    print(f"val (umbral Maligno={mal_thr}) sens/spec -> {val_sens:.4f} / {val_spec:.4f}")


def regenerate_512(cfg: Config, out_dir: Path):
    ev = Evaluator(
        config=cfg,
        model_path=PROJECT_ROOT / "models" / "best_model_512.pth",
        csv_path=TEST_CSV,
        tta=True,
    )
    y_true, y_score, d_true, d_pred = ev._collect_scores(ev.loader, desc="test")
    y_pred = np.argmax(y_score, axis=1)
    res = _metrics_only(ev, y_true, y_score, y_pred, d_true, d_pred)
    _save(res, out_dir / "metrics_512.json")
    print("metrics_512.json ->", {k: res[k] for k in (
        "accuracy", "f1_macro", "auc_maligno", "sensitivity_maligno",
        "specificity_maligno",
    )})


def main() -> int:
    ensure_console_utf8()
    out_dir = PROJECT_ROOT / "outputs" / "evaluation"
    ensure_dir(out_dir)

    Config.reset()
    cfg_1024 = Config(str(PROJECT_ROOT / "config" / "config.train_1024.yaml"))
    regenerate_scratch(cfg_1024, out_dir)

    Config.reset()
    cfg_512 = Config(str(PROJECT_ROOT / "config" / "config.yaml"))
    regenerate_512(cfg_512, out_dir)

    print("\nListo. JSONs regenerados en", out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
