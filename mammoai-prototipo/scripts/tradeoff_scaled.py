"""
Explora el trade-off real del umbral Maligno bajo la regla de decisión
desplegada (``argmax_c(p_c / umbral_c)``, ver ``Evaluator._apply_thresholds``).

Recolecta scores de val.csv y test.csv (TTA) para el modelo scratch y barre
el umbral Maligno (manteniendo Normal/Benigno en Youden), reportando la
sensibilidad/especificidad resultante en val y en test.

Uso:
    python scripts/tradeoff_scaled.py
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
from sklearn.metrics import confusion_matrix

from src.config import Config
from src.dataset import MammographyDataset, get_val_transforms
from src.evaluate import Evaluator
from src.utils import ensure_console_utf8

TEST_CSV = PROJECT_ROOT / "data" / "splits" / "test.csv"
VAL_CSV = PROJECT_ROOT / "data" / "splits" / "val.csv"


def _collect(ev: Evaluator, csv_path: Path):
    from torch.utils.data import DataLoader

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


def sens_spec_maligno(y_true, y_pred, mal_idx):
    cm = confusion_matrix(y_true, y_pred, labels=list(range(3)))
    tp = cm[mal_idx, mal_idx]
    fn = cm[mal_idx].sum() - tp
    fp = cm[:, mal_idx].sum() - tp
    tn = cm.sum() - tp - fp - fn
    sens = tp / (tp + fn + 1e-9)
    spec = tn / (tn + fp + 1e-9)
    return float(sens), float(spec)


def main() -> int:
    ensure_console_utf8()
    Config.reset()
    cfg = Config(str(PROJECT_ROOT / "config" / "config.train_1024.yaml"))
    ev = Evaluator(
        config=cfg,
        model_path=PROJECT_ROOT / "models" / "best_model_1024_scratch.pth",
        csv_path=TEST_CSV,
        tta=True,
    )
    mal_idx = ev.class_names.index("Maligno")

    v_true, v_score, _, _ = _collect(ev, VAL_CSV)
    y_true, y_score, _, _ = _collect(ev, TEST_CSV)

    base = ev._tune_thresholds(v_true, v_score)

    print(f"{'umbral_mal':>10} | {'val_sens':>8} {'val_spec':>8} | {'test_sens':>9} {'test_spec':>9}")
    print("-" * 62)

    best = None  # (umbral, val_sens, val_spec, test_sens, test_spec)
    for umbral in np.arange(0.52, 0.04, -0.02):
        thr = dict(base)
        thr["Maligno"] = float(round(umbral, 4))
        v_pred = ev._apply_thresholds(v_score, thr, ev.class_names)
        vs, vsp = sens_spec_maligno(v_true, v_pred, mal_idx)
        t_pred = ev._apply_thresholds(y_score, thr, ev.class_names)
        ts, tsp = sens_spec_maligno(y_true, t_pred, mal_idx)
        print(f"{thr['Maligno']:>10.4f} | {vs:>8.4f} {vsp:>8.4f} | {ts:>9.4f} {tsp:>9.4f}")
        if vs >= 0.85 and (best is None or thr["Maligno"] > best[0]):
            best = (thr["Maligno"], vs, vsp, ts, tsp)

    print("-" * 62)
    if best:
        print("Primer umbral (más alto) con val_sens >= 0.85:")
        print(f"  umbral={best[0]:.4f}  val(sens={best[1]:.4f}, spec={best[2]:.4f})  "
              f"test(sens={best[3]:.4f}, spec={best[4]:.4f})")
    else:
        print("No se alcanzó 85% de sensibilidad en val con esta regla.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
