"""Empaqueta las imágenes que la aplicación necesita, para copiarlas a otro equipo (p. ej. por Drive).

Incluye:
  data/processed/            3.425 PNG preprocesados (tutor, entrenamiento y evaluación)
  data/raw/... (solo test)   507 imágenes originales del conjunto de prueba (datos de demostración)

Uso:
    python scripts/empaquetar_imagenes.py [--destino F:/MammoAI_para_drive]

En el otro equipo: descomprimir el zip en la carpeta del proyecto (quedan data/processed y data/raw).
Las imágenes son de CBIS-DDSM (CC BY 3.0, TCIA) y Mini-MIAS (uso académico): compártelas solo con el
equipo del proyecto y mantén la atribución.
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--destino", default=str(ROOT.parent / "MammoAI_para_drive"))
    args = ap.parse_args()
    out = Path(args.destino)
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / "mammoai_imagenes.zip"
    files = sorted(p for p in (ROOT / "data" / "processed").rglob("*") if p.is_file())
    test = pd.read_csv(ROOT / "data" / "splits" / "test.csv")
    for rel in test.image_path.str.split("processed/").str[1]:
        for ext in (".jpg", ".pgm", ".png"):
            raw = ROOT / "data" / "raw" / Path(rel).with_suffix(ext)
            if raw.exists():
                files.append(raw)
                break
    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        for i, f in enumerate(files, 1):
            zf.write(f, f.relative_to(ROOT).as_posix())
            if i % 500 == 0:
                print(f"{i}/{len(files)}")
        zf.writestr("LEEME_IMAGENES.txt", (__doc__ or "").strip() + "\n")
    print(f"Listo: {zpath} · {len(files)} archivos · {zpath.stat().st_size / 1e9:.2f} GB")


if __name__ == "__main__":
    main()
