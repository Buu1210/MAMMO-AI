"""
Arma ``kaggle_upload/mammoai-code-v2/``: la carpeta que se sube a Kaggle
como dataset PRIVADO con el código del reentrenamiento.

Incluye solo código y los splits actuales (rutas y etiquetas, sin imágenes).
Nunca incluye pesos (.pth), bases de datos, imágenes, credenciales ni .venv.

Uso:
    python scripts/build_kaggle_package.py [--usuario TU_USUARIO_KAGGLE]
"""

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESTINO = ROOT / "kaggle_upload" / "mammoai-code-v2"
INCLUIR = ["src", "config", "kaggle", "main.py", "requirements.txt",
           "scripts/build_serving_manifest.py", "scripts/bias_source_analysis.py"]
PROHIBIDO = (".pth", ".pt", ".db", ".sqlite", ".sqlite3", ".dcm", ".png", ".jpg", ".jpeg", ".zip", ".env")
EXCLUIR_NOMBRES = {"__pycache__"}  # además, nunca *.local.* (credenciales)


def _copiar(origen: Path, destino: Path) -> None:
    if origen.is_dir():
        shutil.copytree(origen, destino, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.local.*", ".env"),
                        dirs_exist_ok=True)
    else:
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origen, destino)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--usuario", default="TU_USUARIO_KAGGLE",
                    help="Tu usuario de Kaggle (para dataset-metadata.json)")
    args = ap.parse_args()

    if DESTINO.exists():
        shutil.rmtree(DESTINO)
    DESTINO.mkdir(parents=True)
    for item in INCLUIR:
        _copiar(ROOT / item, DESTINO / item)
    _copiar(ROOT / "data" / "splits", DESTINO / "splits_originales")

    malos = [p for p in DESTINO.rglob("*") if p.is_file() and (p.suffix.lower() in PROHIBIDO or p.name in EXCLUIR_NOMBRES or ".local." in p.name)]
    if malos:
        raise SystemExit(f"El paquete contiene archivos que no deben subirse: {malos[:5]}")

    (DESTINO / "dataset-metadata.json").write_text(json.dumps({
        "title": "MammoAI code v2",
        "id": f"{args.usuario}/mammoai-code-v2",
        "licenses": [{"name": "other"}],
    }, indent=2), encoding="utf-8")

    archivos = [p for p in DESTINO.rglob("*") if p.is_file()]
    peso = sum(p.stat().st_size for p in archivos) / 1e6
    print(f"Paquete listo: {DESTINO} ({len(archivos)} archivos, {peso:.1f} MB)")
    print("Súbelo a Kaggle como dataset PRIVADO llamado 'mammoai-code-v2' (ver kaggle/GUIA_KAGGLE.md).")


if __name__ == "__main__":
    main()
