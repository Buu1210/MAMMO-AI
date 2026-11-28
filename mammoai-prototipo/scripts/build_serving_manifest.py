"""
Genera ``models/<checkpoint>.serving.json`` para que ``src.serving`` pueda
ofrecer el checkpoint como elegible.

Coherencia con la evaluación oficial (``src/evaluate.py``):
  * Mismo preprocesamiento: las imágenes de ``data/processed`` ya traen
    CLAHE + redimensionado, así que se leen con ``get_val_transforms``
    (resize + normalización), que es exactamente lo que la app produce
    a partir de una mamografía cruda (verificado imagen a imagen).
  * Misma TTA: promedio con el reflejo horizontal.
  * Misma regla de decisión: ``argmax_c (p_c / umbral_c)``
    (``Evaluator._apply_thresholds``). Los umbrales de Normal y Benigno
    se toman de ``outputs/evaluation/metrics.json``; el de Maligno es el
    que elige administración entre los puntos operativos registrados.

Los puntos operativos se miden SOLO sobre validación. ``--verify-test``
calcula además las métricas en test con el umbral desplegado, para
comprobar que coinciden con ``metrics.json`` (no se usan para elegir).

Uso:
    python scripts/build_serving_manifest.py --model best_model_1024_scratch.pth --size 1024 --verify-test
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import Config  # noqa: E402
from src.dataset import MammographyDataset, get_val_transforms  # noqa: E402
from src.evaluate import Evaluator  # noqa: E402
from src.serving import _load, file_digest  # noqa: E402

CLASSES = ["Normal", "Benigno", "Maligno"]


@torch.no_grad()
def collect(model, csv_path: Path, cfg: Config, device, tta: bool, batch: int = 4):
    ds = MammographyDataset(csv_path=csv_path, transform=get_val_transforms(cfg))
    loader = DataLoader(ds, batch_size=batch, shuffle=False, num_workers=0)
    probs, labels = [], []
    for i, b in enumerate(loader, 1):
        x = b["image"].to(device)
        p = model(x)["classification"].softmax(1)
        if tta:
            p = (p + model(torch.flip(x, dims=[3]))["classification"].softmax(1)) / 2.0
        probs.append(p.cpu().numpy())
        labels.extend(b["label"].tolist())
        if i % 25 == 0:
            print(f"  {csv_path.name}: {i * batch}/{len(ds)}", flush=True)
    return np.vstack(probs), np.asarray(labels)


def sens_spec(probs, labels, thresholds):
    pred = Evaluator._apply_thresholds(probs, thresholds, CLASSES)
    pos, neg = labels == 2, labels != 2
    sens = float(((pred == 2) & pos).sum() / max(pos.sum(), 1))
    spec = float(((pred != 2) & neg).sum() / max(neg.sum(), 1))
    return sens, spec, pred


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--size", type=int, required=True)
    ap.add_argument("--csv", default="data/splits/val.csv")
    ap.add_argument("--metrics", default="outputs/evaluation/metrics.json")
    ap.add_argument("--no-tta", action="store_true")
    ap.add_argument("--verify-test", action="store_true")
    args = ap.parse_args()

    cfg = Config()
    base_pp = dict(cfg.preprocessing_cfg)
    pp = {**base_pp, "resize": [args.size] * 2}
    cfg.preprocessing_cfg["resize"] = [args.size] * 2  # transformaciones de evaluación al tamaño del modelo
    ckpt = cfg.get_path("models") / args.model
    csv_path = PROJECT_ROOT / args.csv
    if "val" not in csv_path.name:
        raise SystemExit("Los puntos operativos deben salir del split de validación.")
    tta = not args.no_tta

    metrics = json.loads((PROJECT_ROOT / args.metrics).read_text(encoding="utf-8"))
    if Path(metrics.get("model_path", "")).name != args.model:
        raise SystemExit("metrics.json no corresponde a este checkpoint.")
    base_thr = {"Normal": float(metrics["thresholds"]["Normal"]),
                "Benigno": float(metrics["thresholds"]["Benigno"])}

    device = cfg.device
    model = _load({"name": args.model}, device)
    probs, labels = collect(model, csv_path, cfg, device, tta)

    dataset_hash = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    points = []
    for t in np.round(np.arange(0.05, 0.96, 0.01), 2):
        sens, spec, _ = sens_spec(probs, labels, {**base_thr, "Maligno": float(t)})
        points.append({"split": "validation", "n": int(len(labels)), "dataset_hash": dataset_hash,
                       "threshold": float(t), "sensitivity": sens, "specificity": spec})

    manifest = {
        "sha256": file_digest(ckpt),
        "architecture": "efficientnet_b3",
        "classes": CLASSES,
        "validated": True,
        "input_size": args.size,
        "preprocessing": pp,
        "decision_rule": "argmax_p_over_threshold",
        "class_thresholds": base_thr,
        "tta": tta,
        "source_metrics": args.metrics,
        "operating_points": points,
    }
    out_path = ckpt.with_suffix(".serving.json")
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Escrito {out_path} ({len(points)} puntos, n={len(labels)}, TTA={tta})")
    for p in points:
        if p["threshold"] in (0.30, 0.34, 0.40, 0.45, 0.50):
            print(f"  val t={p['threshold']:.2f} sens={p['sensitivity']:.4f} spec={p['specificity']:.4f}")

    if args.verify_test:
        t_deployed = float(metrics["thresholds"]["Maligno"])
        tp, tl = collect(model, PROJECT_ROOT / "data/splits/test.csv", cfg, device, tta)
        sens, spec, pred = sens_spec(tp, tl, {**base_thr, "Maligno": t_deployed})
        cm = np.zeros((3, 3), dtype=int)
        for y, yp in zip(tl, pred):
            cm[y, yp] += 1
        print(f"Verificación test (t={t_deployed}): sens={sens:.4f} spec={spec:.4f} "
              f"(metrics.json: sens={metrics['sensitivity_maligno']:.4f} spec={metrics['specificity_maligno']:.4f})")
        print("Matriz (filas=real):", cm.tolist(), "| metrics.json:", metrics["confusion_matrix"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
