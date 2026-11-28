# ============================================================
# MammoAI - Construye el índice MD5 -> lateralidad (una sola vez)
# ============================================================
# Recorre las imágenes procesadas de CBIS-DDSM, calcula el MD5
# del contenido y lo asocia a la lateralidad publicada en
# dicom_info.csv. El resultado se guarda en
# data/laterality_by_hash.json y lo usa la webapp para
# auto-detectar la lateralidad de imágenes subidas (que se
# guardan renombradas a su hash).
#
# Uso:
#   .venv/Scripts/python.exe scripts/build_laterality_lookup.py
# ============================================================
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.metadata_lookup import file_md5, lookup_laterality

PROCESSED_CBIS = PROJECT / "data" / "processed" / "cbis-ddsm"
OUT_JSON = PROJECT / "data" / "laterality_by_hash.json"


def main() -> None:
    pngs = sorted(PROCESSED_CBIS.rglob("*.png")) if PROCESSED_CBIS.exists() else []
    if not pngs:
        print("No se encontraron PNGs en", PROCESSED_CBIS)
        return
    index: dict[str, str] = {}
    con_dato = 0
    for i, p in enumerate(pngs, 1):
        lat = lookup_laterality(p)
        if lat:
            index[file_md5(p)] = lat
            con_dato += 1
        if i % 500 == 0:
            print(f"  {i}/{len(pngs)} procesados...", flush=True)
    OUT_JSON.write_text(
        json.dumps(index, ensure_ascii=False, indent=0),
        encoding="utf-8",
    )
    print(
        f"Listo: {len(pngs)} PNGs revisados, {con_dato} con lateralidad. "
        f"Índice guardado en {OUT_JSON}"
    )


if __name__ == "__main__":
    main()
