# ============================================================
# MammoAI - Siembra de la BD del repositorio MAMMO-AI
# ============================================================
# Carga las imágenes de referencia (imagen_referencia) desde los
# splits locales (data/splits/*.csv) con su etiqueta real, partición
# y lateralidad, conforme al esquema del repositorio MAMMO-AI.
#
# Uso:
#   .venv/Scripts/python.exe scripts/seed_repo_db.py
# ============================================================
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select

from src.database import SessionLocal
from src.repository import (
    PARTICION_REPO,
    ConjuntoDatos,
    ImagenReferencia,
    etiqueta_a_binaria,
    init_repo_schema,
    lateralidad_a_repo,
    ruta_relativa,
)

SPLITS = {
    "train": "entrenamiento",
    "val": "validacion",
    "test": "prueba",
}


def _conjunto_de(ruta: str) -> str:
    return "CBIS-DDSM" if "cbis-ddsm" in ruta.lower() else "MIAS"


def main() -> None:
    init_repo_schema()

    with SessionLocal() as db:
        conjuntos = {
            c.nombre: c
            for c in db.execute(select(ConjuntoDatos)).scalars().all()
        }
        existentes = {
            r for (r,) in db.execute(select(ImagenReferencia.ruta_archivo)).all()
        }

        filas: list[ImagenReferencia] = []
        totales = 0
        por_particion = {}
        for split, particion in SPLITS.items():
            csv_path = PROJECT_ROOT / "data" / "splits" / f"{split}.csv"
            if not csv_path.exists():
                print(f"AVISO: no existe {csv_path}, se omite.")
                continue
            df = pd.read_csv(csv_path)
            n_part = 0
            for row in df.itertuples(index=False):
                ruta = str(getattr(row, "image_path", "") or "")
                if not ruta:
                    continue
                rel = ruta_relativa(ruta)
                if rel in existentes:
                    continue
                lat = lateralidad_a_repo(
                    getattr(row, "laterality", None) or None
                )
                etiqueta = etiqueta_a_binaria(getattr(row, "label", 1))
                nombre_conjunto = _conjunto_de(ruta)
                conjunto = conjuntos.get(nombre_conjunto)
                if conjunto is None:
                    print(f"AVISO: conjunto '{nombre_conjunto}' no sembrado.")
                    continue
                filas.append(
                    ImagenReferencia(
                        id_conjunto=conjunto.id_conjunto,
                        ruta_archivo=rel[:300],
                        etiqueta_real=etiqueta,
                        particion=particion,
                        lateralidad=lat,
                        vista=None,  # CBIS-DDSM no publica la vista en sus metadatos
                    )
                )
                existentes.add(rel)
                n_part += 1
                if len(filas) >= 500:
                    db.add_all(filas)
                    db.commit()
                    filas = []
            totales += n_part
            por_particion[particion] = n_part
            print(f"  {split:5s} -> {n_part} imágenes de referencia")
        if filas:
            db.add_all(filas)
            db.commit()

    print(f"Imagenes de referencia insertadas: {totales} ({por_particion})")


if __name__ == "__main__":
    main()
