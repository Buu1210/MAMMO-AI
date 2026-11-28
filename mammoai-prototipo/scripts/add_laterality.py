# ============================================================
# MammoAI - Añade columna laterality a los splits (idempotente)
# ============================================================
# Enriquece data/splits/{train,val,test}.csv con la columna
# 'laterality' ('L'/'R' desde dicom_info.csv de CBIS-DDSM;
# '' para Mini-MIAS, que no publica el dato).
#
# Uso:
#   .venv/Scripts/python.exe scripts/add_laterality.py
# ============================================================
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import pandas as pd

from src.metadata_lookup import lookup_laterality

SPLITS_DIR = PROJECT / "data" / "splits"


def main() -> None:
    for name in ("train.csv", "val.csv", "test.csv"):
        csv_path = SPLITS_DIR / name
        if not csv_path.exists():
            print(f"{name}: no existe, se omite")
            continue
        df = pd.read_csv(csv_path)
        df["laterality"] = df["image_path"].map(
            lambda p: lookup_laterality(p) or ""
        )
        df.to_csv(csv_path, index=False)
        conteo = df["laterality"].value_counts().to_dict()
        vacios = int((df["laterality"] == "").sum())
        print(f"{name}: L={conteo.get('L', 0)} R={conteo.get('R', 0)} "
              f"sin_dato={vacios}")


if __name__ == "__main__":
    main()
