"""
Tarea A · Ensemble finetune (best_model_1024.pth) + scratch (best_model_1024_scratch.pth).

Solo inferencia. Promedia softmax (con TTA) de ambos modelos y aplica la
regla oficial ``argmax_c (p_c / umbral_c)`` (``Evaluator._apply_thresholds``).

Umbrales, elegidos SOLO con validación:
  * Normal y Benigno: índice J de Youden (igual que ``Evaluator._tune_thresholds``).
  * Maligno: el MAYOR umbral cuya sensibilidad de Maligno en validación es >= 0.85
    (más especificidad sin bajar de la meta).
Luego se reporta test una sola vez. Se compara con el scratch solo bajo el
mismo procedimiento. No cambia el modelo desplegado.

Uso:
    python scripts/ensemble_eval.py
Salida: outputs/evaluation/ensemble_1024.json
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch
from sklearn.metrics import roc_auc_score, roc_curve
from torch.utils.data import DataLoader

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import Config  # noqa: E402
from src.dataset import MammographyDataset, get_val_transforms  # noqa: E402
from src.evaluate import Evaluator  # noqa: E402
from src.serving import _load  # noqa: E402

CLASSES = ["Normal", "Benigno", "Maligno"]
MODELS = ["best_model_1024.pth", "best_model_1024_scratch.pth"]
TARGET_SENS = 0.85


@torch.no_grad()
def probs_for(model, csv_path, cfg, device):
    ds = MammographyDataset(csv_path=csv_path, transform=get_val_transforms(cfg))
    out, labels = [], []
    for b in DataLoader(ds, batch_size=4, shuffle=False, num_workers=0):
        x = b["image"].to(device)
        p = (model(x)["classification"].softmax(1) + model(torch.flip(x, dims=[3]))["classification"].softmax(1)) / 2
        out.append(p.cpu().numpy())
        labels.extend(b["label"].tolist())
    return np.vstack(out), np.asarray(labels)


def youden(y_bin, score):
    fpr, tpr, thr = roc_curve(y_bin, score)
    return float(thr[int(np.argmax(tpr - fpr))])


def tune(probs, labels):
    thr = {CLASSES[i]: youden((labels == i).astype(int), probs[:, i]) for i in (0, 1)}
    best = None
    for t in np.round(np.arange(0.05, 0.96, 0.01), 2):
        s, _ = sens_spec(probs, labels, {**thr, "Maligno": float(t)})
        if s >= TARGET_SENS:
            best = float(t)
    thr["Maligno"] = best if best is not None else 0.05
    return thr


def sens_spec(probs, labels, thr):
    pred = Evaluator._apply_thresholds(probs, thr, CLASSES)
    pos, neg = labels == 2, labels != 2
    return float(((pred == 2) & pos).sum() / pos.sum()), float(((pred != 2) & neg).sum() / neg.sum())


def report(name, vp, vl, tp, tl):
    thr = tune(vp, vl)
    vs, vsp = sens_spec(vp, vl, thr)
    ts, tsp = sens_spec(tp, tl, thr)
    pred = Evaluator._apply_thresholds(tp, thr, CLASSES)
    cm = np.zeros((3, 3), dtype=int)
    for y, p in zip(tl, pred):
        cm[y, p] += 1
    r = {"thresholds": thr, "val_sens_maligno": vs, "val_spec_maligno": vsp,
         "test_auc_maligno": float(roc_auc_score((tl == 2).astype(int), tp[:, 2])),
         "test_sens_maligno": ts, "test_spec_maligno": tsp,
         "test_accuracy": float((pred == tl).mean()), "test_confusion_matrix": cm.tolist()}
    print(f"\n{name}\n  umbrales {thr}\n  val sens={vs:.4f} spec={vsp:.4f}\n"
          f"  test AUC={r['test_auc_maligno']:.4f} sens={ts:.4f} spec={tsp:.4f} acc={r['test_accuracy']:.4f}\n  matriz {cm.tolist()}")
    return r


def main() -> int:
    cfg = Config()
    cfg.preprocessing_cfg["resize"] = [1024, 1024]
    device = cfg.device
    splits = {s: PROJECT_ROOT / "data" / "splits" / f"{s}.csv" for s in ("val", "test")}
    per_model = {}
    for name in MODELS:
        model = _load({"name": name}, device)
        per_model[name] = {s: probs_for(model, p, cfg, device) for s, p in splits.items()}
        del model
        torch.cuda.empty_cache()
        print(f"listo {name}", flush=True)

    vl = per_model[MODELS[0]]["val"][1]
    tl = per_model[MODELS[0]]["test"][1]
    results = {}
    for name in MODELS:
        results[name] = report(name, per_model[name]["val"][0], vl, per_model[name]["test"][0], tl)
    ens_v = sum(per_model[m]["val"][0] for m in MODELS) / len(MODELS)
    ens_t = sum(per_model[m]["test"][0] for m in MODELS) / len(MODELS)
    results["ensemble"] = report("ENSEMBLE (promedio)", ens_v, vl, ens_t, tl)

    out = PROJECT_ROOT / "outputs" / "evaluation" / "ensemble_1024.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGuardado {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
