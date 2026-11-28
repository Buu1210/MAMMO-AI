"""
Análisis del trade-off sensibilidad/especificidad para la clase Maligno.

Para cada modelo indicado, recolecta las probabilidades sobre test.csv
(con TTA) y reporta el punto de operación necesario para alcanzar
distintas sensibilidades objetivo (80%, 85%, 90%, 95%), junto con la
especificidad resultante y el umbral. También muestra el punto de Youden.

Uso:
    python scripts/sensitivity_tradeoff.py
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
from sklearn.metrics import roc_curve

from src.config import Config
from src.evaluate import Evaluator
from src.utils import ensure_console_utf8

MODELS = [
    "models/best_model_1024.pth",
    "models/best_model_1024_scratch.pth",
]


def main() -> int:
    ensure_console_utf8()
    Config.reset()
    cfg = Config(str(PROJECT_ROOT / "config" / "config.train_1024.yaml"))

    for rel in MODELS:
        model_path = PROJECT_ROOT / rel
        evaluator = Evaluator(
            config=cfg,
            model_path=model_path,
            csv_path=PROJECT_ROOT / "data" / "splits" / "test.csv",
            tta=True,
        )
        y_true, y_score, _, _ = evaluator._collect_scores(
            evaluator.loader, desc=f"Scores {model_path.name}"
        )
        mal_idx = evaluator.class_names.index("Maligno")
        y_bin = (y_true == mal_idx).astype(int)
        scores = y_score[:, mal_idx]

        fpr, tpr, thresholds = roc_curve(y_bin, scores)
        spec = 1.0 - fpr
        n_thr = len(thresholds)

        print(f"\n{'=' * 66}\n{model_path.name}  (Maligno: {int(y_bin.sum())}/{len(y_bin)})\n{'=' * 66}")
        print(f"{'Objetivo':<12} {'Sens.':>8} {'Espec.':>8} {'Umbral':>8}")

        for target in (0.80, 0.85, 0.90, 0.95):
            idx = np.where(tpr >= target)[0]
            if len(idx) == 0:
                print(f"{target:>8.0%}    no alcanzable")
                continue
            i = int(idx[0])
            thr = thresholds[i] if i < n_thr else 0.0
            print(f"{target:>8.0%}    {tpr[i]:>8.4f} {spec[i]:>8.4f} {thr:>8.4f}")

        j = tpr - fpr
        yi = int(np.argmax(j))
        thr_y = thresholds[yi] if yi < n_thr else 0.0
        print(f"{'Youden':<12} {tpr[yi]:>8.4f} {spec[yi]:>8.4f} {thr_y:>8.4f}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
