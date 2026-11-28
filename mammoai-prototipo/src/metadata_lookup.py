# ============================================================
# MammoAI - Lookup de lateralidad a partir de metadatos DICOM
# ============================================================
# CBIS-DDSM publica dicom_info.csv con los metadatos extraídos
# de los DICOM originales (columna Laterality: L/R). Este módulo
# permite recuperar la lateralidad de una imagen procesada:
#   1) Por ruta completa: (carpeta del paciente, nombre del archivo).
#   2) Por contenido: MD5 del archivo (la webapp guarda los uploads
#      renombrados a su hash, así el lookup sobrevive al renombrado).
# Mini-MIAS no publica lateralidad -> se devuelve None (no se inventa).
# ============================================================
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DICOM_INFO_CSV = (
    _PROJECT_ROOT / "data" / "raw" / "cbis-ddsm" / "csv" / "dicom_info.csv"
)
_HASH_JSON = _PROJECT_ROOT / "data" / "laterality_by_hash.json"


@lru_cache(maxsize=1)
def _load_key_maps() -> Tuple[Dict[Tuple[str, str], str], Dict[str, str]]:
    """Devuelve {(patient, stem): 'L'|'R'} y {stem: 'L'|'R'} (stems únicos)."""
    by_key: Dict[Tuple[str, str], str] = {}
    stem_first: Dict[str, Optional[str]] = {}
    if not _DICOM_INFO_CSV.exists():
        return by_key, {}
    df = pd.read_csv(_DICOM_INFO_CSV)
    for row in df.itertuples(index=False):
        file_path = str(getattr(row, "file_path", "") or "")
        lat = str(getattr(row, "Laterality", "") or "").strip().upper()
        if not file_path or lat not in ("L", "R"):
            continue
        stem = Path(file_path).stem
        patient = Path(file_path).parent.name
        by_key[(patient, stem)] = lat
        prev = stem_first.get(stem)
        stem_first[stem] = None if prev is None or prev != lat else lat
    unique = {stem: lat for stem, lat in stem_first.items() if lat}
    return by_key, unique


@lru_cache(maxsize=1)
def _load_hash_map() -> Dict[str, str]:
    if not _HASH_JSON.exists():
        return {}
    import json

    return json.loads(_HASH_JSON.read_text(encoding="utf-8"))


def lookup_laterality(image_path) -> Optional[str]:
    """Lateralidad ('L'/'R') por ruta completa, o None si no hay dato."""
    p = Path(image_path)
    by_key, unique = _load_key_maps()
    lat = by_key.get((p.parent.name, p.stem))
    if lat:
        return lat
    return unique.get(p.stem)


def file_md5(path) -> str:
    """MD5 hexadecimal del contenido del archivo (lectura por bloques)."""
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for bloque in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(bloque)
    return h.hexdigest()


def lookup_laterality_by_hash(md5_hex: Optional[str]) -> Optional[str]:
    """Lateralidad por MD5 del contenido (para uploads renombrados)."""
    if not md5_hex:
        return None
    return _load_hash_map().get(md5_hex.lower())
