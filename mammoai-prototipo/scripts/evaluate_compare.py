"""
Evaluación comparativa de modelos sobre test.csv (con TTA y umbrales).

Para cada modelo indicado, calcula métricas sobre ``data/splits/test.csv``
con test-time augmentation y ajuste de umbrales sobre ``data/splits/val.csv``,
guarda un JSON limpio por modelo en ``outputs/evaluation/`` e imprime una
tabla comparativa.

Uso:
    python scripts/evaluate_compare.py [--model ruta] [--model ruta] ...

    Sin argumentos usa los modelos del proyecto:
        best_model_512.pth, best_model_768.pth, best_model_1024.pth,
        best_model_1024_scratch.pth
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np

from src.config import Config
from src.evaluate import Evaluator
from src.utils import ensure_console_utf8

DEFAULT_MODELS = [
    "models/best_model_512.pth",
    "models/best_model_768.pth",
    "models/best_model_1024.pth",
    "models/best_model_1024_scratch.pth",
]


def main() -> int:
    ensure_console_utf8()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", dest="models", default=None,
                        help="Ruta al checkpoint (repetible)")
    parser.add_argument("--config", default="config/config.train_1024.yaml",
                        help="Config a usar (determina resolución de eval)")
    parser.add_argument("--no-tta", action="store_true", help="Desactiva TTA")
    args = parser.parse_args()

    Config.reset()
    cfg = Config(str(PROJECT_ROOT / args.config))

    model_paths = [PROJECT_ROOT / p for p in (args.models or DEFAULT_MODELS)]
    model_paths = [p for p in model_paths if p.exists()]

    if not model_paths:
        print("No se encontraron modelos a evaluar.")
        return 1

    out_dir = cfg.get_path("outputs") / "evaluation"
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = {}
    for mp in model_paths:
        print(f"\n{'=' * 66}\nEvaluando: {mp.name}\n{'=' * 66}")
        evaluator = Evaluator(
            config=cfg,
            model_path=mp,
            csv_path=PROJECT_ROOT / "data" / "splits" / "test.csv",
            tta=not args.no_tta,
            tune_csv=PROJECT_ROOT / "data" / "splits" / "val.csv",
        )
        results = evaluator.evaluate()

        # Guardar JSON limpio específico por modelo
        serializable = {
            k: (v.tolist() if isinstance(v, np.ndarray) else v)
            for k, v in results.items()
            if k != "artifacts"
        }
        json_path = out_dir / f"metrics_{mp.stem}.json"
        json_path.write_text(
            json.dumps(serializable, indent=2, default=str), encoding="utf-8"
        )

        summary[mp.name] = {
            "accuracy": results["accuracy"],
            "f1_macro": results["f1_macro"],
            "auc_maligno": results.get("auc_maligno"),
            "sens_maligno": results["per_class"]["Maligno"]["sensitivity"],
            "spec_maligno": results["per_class"]["Maligno"]["specificity"],
            "density_acc": results.get("density_accuracy"),
            "thresholds": results.get("thresholds"),
        }
        print(f"JSON guardado en {json_path.name}")

    print(f"\n{'=' * 90}\nRESUMEN COMPARATIVO (test, TTA={'off' if args.no_tta else 'on'})\n{'=' * 90}")
    header = f"{'Modelo':<28} {'Acc':>6} {'F1m':>6} {'AUCmal':>7} {'SensMal':>8} {'SpecMal':>8} {'DensAcc':>7}"
    print(header)
    print("-" * len(header))
    for name, m in summary.items():
        auc = f"{m['auc_maligno']:.4f}" if m["auc_maligno"] is not None else "N/D"
        dens = f"{m['density_acc']:.4f}" if m["density_acc"] is not None else "N/D"
        print(
            f"{name:<28} {m['accuracy']:>6.4f} {m['f1_macro']:>6.4f} {auc:>7} "
            f"{m['sens_maligno']:>8.4f} {m['spec_maligno']:>8.4f} {dens:>7}"
        )
    print(f"\nUmbrales (por clase):")
    for name, m in summary.items():
        print(f"  {name:<28} {m['thresholds']}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
