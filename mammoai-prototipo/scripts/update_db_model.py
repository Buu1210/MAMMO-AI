"""
Actualiza la tabla ``modelo`` de ``data/mammoai.db``.

Marca todas las filas existentes como inactivas e inserta el modelo activo
(best_model_1024_scratch.pth) con las métricas finales calculadas a su umbral
de decisión para >=85% de sensibilidad en Maligno, leyendo los valores desde
``outputs/evaluation/metrics.json``.

Uso:
    python scripts/update_db_model.py
"""

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DB_PATH = PROJECT_ROOT / "data" / "mammoai.db"
METRICS_PATH = PROJECT_ROOT / "outputs" / "evaluation" / "metrics.json"

VERSION = "effnet-b3-1024-scratch-v1"
ARQUITECTURA = "EfficientNet-B3 (timm)"
RUTA_PESOS = "models/best_model_1024_scratch.pth"

HIPERPARAMETROS = {
    "image_size": 1024,
    "batch_size": 8,
    "gradient_accumulation_steps": 1,
    "opt": "AdamW",
    "fases": ["cabezas_congeladas", "fine_tuning_total"],
    "loss": "focal_loss",
    "focal_gamma": 2.0,
    "label_smoothing": 0.05,
    "class_weight_override": [1.0, 1.0, 1.5],
    "lr_fase1": 1.0e-3,
    "lr_fase2": 5.0e-5,
    "warmup_epochs": 3,
    "mixed_precision": "fp16",
    "tta": True,
}


def main() -> int:
    ap = argparse.ArgumentParser(description="Registra un modelo en la tabla modelo y lo marca activo")
    ap.add_argument("--version", default=VERSION)
    ap.add_argument("--pesos", default=RUTA_PESOS, help="p. ej. models/best_model_1024_v2_swa.pth")
    ap.add_argument("--metrics", default=str(METRICS_PATH))
    args = ap.parse_args()
    metrics = json.loads(Path(args.metrics).read_text(encoding="utf-8"))
    sensibilidad = round(float(metrics["sensitivity_maligno"]), 4)
    especificidad = round(float(metrics["specificity_maligno"]), 4)
    auc = round(float(metrics["auc_maligno"]), 4)
    umbral = round(float(metrics["thresholds"]["Maligno"]), 4)

    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute("UPDATE modelo SET activo = 0")
    cur.execute(
        """
        INSERT INTO modelo
            (version, arquitectura, hiperparametros, ruta_pesos,
             sensibilidad, especificidad, auc, umbral_decision,
             fecha_entrenamiento, activo)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            args.version,
            ARQUITECTURA,
            json.dumps(HIPERPARAMETROS, ensure_ascii=False),
            args.pesos,
            sensibilidad,
            especificidad,
            auc,
            umbral,
            date.today().isoformat(),
        ),
    )
    con.commit()

    cur.execute("SELECT id_modelo, version, sensibilidad, especificidad, auc, umbral_decision, activo FROM modelo ORDER BY id_modelo")
    print("Tabla modelo tras la actualización:")
    for row in cur.fetchall():
        print("  ", row)
    con.close()

    print(f"\nInsertado {args.version} como activo: sens={sensibilidad}, spec={especificidad}, "
          f"auc={auc}, umbral={umbral}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
