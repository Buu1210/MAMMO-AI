"""Prepara lo necesario para publicar MammoAI en Hugging Face Spaces.

Genera, fuera del proyecto (por defecto en ../MammoAI_nube):
  space/                 carpeta lista para subir al repositorio del Space (código + README con la
                         cabecera que pide Hugging Face). No incluye datos, pesos ni secretos.
  tutor_imagenes.zip     solo las imágenes de los escenarios ACTIVOS del tutor (~40 MB), para subir
                         a un dataset PRIVADO de Hugging Face.

Uso:
    python scripts/preparar_space.py [--destino ../MammoAI_nube]
"""

from __future__ import annotations

import argparse
import shutil
import zipfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent

SPACE_README = """---
title: MammoAI
emoji: 🩺
colorFrom: green
colorTo: blue
sdk: docker
app_port: 8501
pinned: false
short_description: Prototipo académico de apoyo para mamografías
---

# MammoAI · prototipo académico (Universidad Santiago de Cali)

Herramienta académica de **apoyo**: sus resultados son preliminares, **no son un diagnóstico médico** y siempre
los revisa un profesional. Sitio privado del proyecto: pide una contraseña general y luego una cuenta con rol.

No subas datos reales de pacientes (Ley 1581 de 2012): solo imágenes de prueba.

Código y documentación completa: https://github.com/Buu1210/MAMMO-AI/tree/main/mammoai-prototipo
"""

EXCLUDE = {".venv", ".git", ".claude", ".pytest_cache", "__pycache__", "tools", "backups", "logs", "data",
           "security", "kaggle", "outputs", "docs"}


def build_space(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    import os
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rel_dir = Path(dirpath).relative_to(ROOT)
        top = rel_dir.parts[0] if rel_dir.parts else ""
        if top in EXCLUDE and not rel_dir.as_posix().startswith("data/splits"):
            dirnames[:] = [d for d in dirnames if top == "data" and d == "splits"] if top == "data" and rel_dir == Path("data") else []
            if not rel_dir.as_posix().startswith("data/splits"):
                continue
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".pytest_cache")]
        if not rel_dir.parts:
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE or d == "data"]
        files += [(rel_dir / f).as_posix() for f in filenames]
    for rel in files:
        name = Path(rel).name
        if (".local." in name or name in (".env", "docker.env") or name.endswith((".pth", ".pt", ".crt", ".db",
                                                                                 ".sqlite", ".sqlite3", ".log"))):
            continue
        src = ROOT / rel
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    # Archivos pequeños de data/ que usa la app.
    for rel in ("data/laterality_by_hash.json", "data/tutor_predictions_val.csv"):
        if (ROOT / rel).exists():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dest / rel)
    (dest / "docker" / "certs").mkdir(parents=True, exist_ok=True)
    (dest / "README.md").write_text(SPACE_README, encoding="utf-8")
    n = sum(1 for p in dest.rglob("*") if p.is_file())
    big = [p for p in dest.rglob("*") if p.is_file() and p.stat().st_size > 10_000_000]
    print(f"Space: {dest} · {n} archivos" + (f" · ATENCIÓN >10 MB: {big}" if big else ""))


def build_tutor_zip(dest: Path) -> None:
    esc = pd.read_csv(ROOT / "database" / "seed" / "escenario.csv")
    img = pd.read_csv(ROOT / "database" / "seed" / "imagen_referencia.csv")
    paths = esc[esc.activo == 1].merge(img, on="id_imagen").ruta_archivo.unique()
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_STORED) as zf:
        for rel in paths:
            zf.write(ROOT / rel, rel)
    print(f"Tutor: {dest} · {len(paths)} imágenes · {dest.stat().st_size / 1e6:.1f} MB")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--destino", default=str(ROOT.parent / "MammoAI_nube"))
    args = ap.parse_args()
    out = Path(args.destino)
    out.mkdir(parents=True, exist_ok=True)
    build_space(out / "space")
    build_tutor_zip(out / "tutor_imagenes.zip")


if __name__ == "__main__":
    main()
