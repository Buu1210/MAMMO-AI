"""
C-4 · Sesgo de fuente Normal/Mini-MIAS.

Todas las imágenes Normal provienen de Mini-MIAS; CBIS-DDSM solo aporta
Benigno/Maligno. Riesgo: que el modelo aprenda "parece Mini-MIAS → Normal"
en lugar de la patología.

Prueba: Mini-MIAS también contiene casos Benigno y Maligno. Si el modelo
usara la fuente como atajo, clasificaría como Normal a esos casos anormales
de Mini-MIAS. Se mide, con la misma regla/TTA/preprocesamiento que la app:
  * Matriz de confusión por fuente.
  * Dentro de Mini-MIAS: tasa de anormales predichos Normal y AUC de
    P(Normal) para separar Normal vs anormal (discriminación sin atajo de fuente).

Uso:
    python scripts/bias_source_analysis.py [--splits val test]
Salida: outputs/evaluation/bias_mini_mias.json
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from torch.utils.data import DataLoader

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import Config  # noqa: E402
from src.dataset import MammographyDataset, get_val_transforms  # noqa: E402
from src.serving import _load, decide, descriptor  # noqa: E402

CLASSES = ["Normal", "Benigno", "Maligno"]


@torch.no_grad()
def scores(model, csv_path, cfg, device, tta):
    ds = MammographyDataset(csv_path=csv_path, transform=get_val_transforms(cfg))
    out = []
    for b in DataLoader(ds, batch_size=4, shuffle=False, num_workers=0):
        x = b["image"].to(device)
        p = model(x)["classification"].softmax(1)
        if tta:
            p = (p + model(torch.flip(x, dims=[3]))["classification"].softmax(1)) / 2.0
        out.append(p.cpu().numpy())
    return np.vstack(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--splits", nargs="+", default=["val", "test"])
    args = ap.parse_args()

    cfg = Config()
    desc = descriptor()
    cfg.preprocessing_cfg["resize"] = [int(desc["input_size"])] * 2
    model = _load(desc, cfg.device)

    report = {"model": desc["name"], "decision_rule": desc.get("decision_rule"),
              "tta": bool(desc.get("tta")), "splits": {}}
    for split in args.splits:
        csv_path = PROJECT_ROOT / "data" / "splits" / f"{split}.csv"
        df = pd.read_csv(csv_path)
        probs = scores(model, csv_path, cfg, cfg.device, bool(desc.get("tta")))
        df["fuente"] = np.where(df.image_path.str.contains("mini-mias", case=False), "MIAS", "CBIS")
        df["pred"] = [decide(p, desc) for p in probs]
        df["p_normal"] = probs[:, 0]

        res = {}
        for fuente, g in df.groupby("fuente"):
            cm = pd.crosstab(g.label, g.pred).reindex(index=[0, 1, 2], columns=[0, 1, 2], fill_value=0)
            res[fuente] = {"n": int(len(g)), "confusion_matrix": cm.values.tolist()}
        mias = df[df.fuente == "MIAS"]
        abn = mias[mias.label > 0]
        res["MIAS_anormales_predichos_Normal"] = {
            "n_anormales": int(len(abn)),
            "predichos_normal": int((abn.pred == 0).sum()),
            "tasa": float((abn.pred == 0).mean()) if len(abn) else None,
        }
        y = (mias.label == 0).astype(int)
        res["MIAS_auc_normal_vs_anormal"] = float(roc_auc_score(y, mias.p_normal)) if y.nunique() == 2 else None
        cbis = df[df.fuente == "CBIS"]
        res["CBIS_predichos_normal"] = {"n": int(len(cbis)), "predichos_normal": int((cbis.pred == 0).sum())}
        report["splits"][split] = res

        print(f"\n== {split} ==")
        for fuente in ("CBIS", "MIAS"):
            print(f"{fuente} (n={res[fuente]['n']}) matriz filas=real N/B/M: {res[fuente]['confusion_matrix']}")
        a = res["MIAS_anormales_predichos_Normal"]
        print(f"Mini-MIAS anormales predichos Normal: {a['predichos_normal']}/{a['n_anormales']}")
        print(f"AUC dentro de Mini-MIAS (Normal vs anormal, P(Normal)): {res['MIAS_auc_normal_vs_anormal']}")
        print(f"CBIS predichos Normal: {res['CBIS_predichos_normal']['predichos_normal']}/{res['CBIS_predichos_normal']['n']}")

    out = PROJECT_ROOT / "outputs" / "evaluation" / "bias_mini_mias.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nGuardado {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
