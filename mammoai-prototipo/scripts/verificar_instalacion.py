"""Verifica que una instalación de MammoAI esté completa y lista para usarse.

Revisa, en orden, y dice qué falta y cómo arreglarlo:
  1. Python 3.12 y entorno virtual (.venv)
  2. Dependencias de requirements.txt
  3. Modelo (models/*.pth) y su huella SHA-256 contra el manifiesto
  4. Imágenes (data/processed y data/raw) y que las listas data/splits las encuentren
  5. PostgreSQL portable y conexión de la app (.env)
  6. Configuración inicial (superadministrador y primer administrador)
  7. Pruebas automáticas (opcional, --pruebas)

Opciones que reparan (solo si se piden):
  --descargar-modelo   baja el modelo del Release modelo-v1 de GitHub y verifica la huella
  --extraer-imagenes   busca mammoai_imagenes.zip dentro del proyecto y lo descomprime donde va

Uso:
    .venv\\Scripts\\python scripts\\verificar_instalacion.py [--descargar-modelo] [--extraer-imagenes] [--pruebas]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "best_model_1024_scratch.pth"
MANIFEST = ROOT / "models" / "best_model_1024_scratch.serving.json"
RELEASE = "https://github.com/Buu1210/MAMMO-AI/releases/download/modelo-v1/"
RESULTS: list[tuple[str, str, str]] = []   # (estado, punto, detalle)


def report(ok: bool | None, item: str, detail: str = "") -> None:
    RESULTS.append(("OK" if ok else ("AVISO" if ok is None else "FALTA"), item, detail))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_python() -> None:
    v = sys.version_info
    report(v[:2] == (3, 12), "Python 3.12", f"versión actual {v.major}.{v.minor}.{v.micro}")
    in_venv = sys.prefix != sys.base_prefix and Path(sys.prefix).resolve() == (ROOT / ".venv").resolve()
    report(in_venv or None, "Entorno virtual .venv",
           "" if in_venv else "ejecuta con .venv\\Scripts\\python (crea el entorno: python -m venv .venv)")


def check_requirements() -> None:
    modules = {"torch": "torch", "timm": "timm", "streamlit": "streamlit", "fastapi": "fastapi", "cv2": "opencv",
               "pydicom": "pydicom", "sqlalchemy": "sqlalchemy", "psycopg": "psycopg", "reportlab": "reportlab",
               "albumentations": "albumentations", "dotenv": "python-dotenv", "jwt": "PyJWT", "plotly": "plotly"}
    missing = [name for mod, name in modules.items() if importlib.util.find_spec(mod) is None]
    report(not missing, "Dependencias instaladas",
           "faltan: " + ", ".join(missing) + " → .venv\\Scripts\\pip install -r requirements.txt" if missing else "")
    if not missing:
        import streamlit
        ok = tuple(int(x) for x in streamlit.__version__.split(".")[:2]) >= (1, 67)
        report(ok, "Streamlit >= 1.67", f"instalada {streamlit.__version__}")
        import torch
        gpu = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "sin GPU NVIDIA (funciona en CPU)"
        report(True, "PyTorch", f"{torch.__version__} · {gpu}")


def check_model(download: bool) -> None:
    if not MANIFEST.exists():
        report(False, "Manifiesto del modelo", f"falta {MANIFEST.relative_to(ROOT)}")
        return
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))["sha256"]
    if not MODEL.exists() and download:
        print("Descargando el modelo (148 MB) del Release modelo-v1…")
        try:  # usa los certificados de Windows (antivirus o proxies que inspeccionan HTTPS)
            from pip._vendor import truststore
            truststore.inject_into_ssl()
        except Exception:
            pass
        tmp = MODEL.with_suffix(".part")
        urllib.request.urlretrieve(RELEASE + MODEL.name, tmp)
        tmp.replace(MODEL)
    if not MODEL.exists():
        report(False, "Modelo", f"falta {MODEL.relative_to(ROOT)} → usa --descargar-modelo o bájalo de {RELEASE[:-1]}")
        return
    digest = sha256(MODEL)
    report(digest == expected, "Modelo íntegro (SHA-256)",
           "coincide con el manifiesto" if digest == expected else "NO coincide: vuelve a descargarlo")


def find_zip() -> Path | None:
    for path in ROOT.rglob("mammoai_imagenes.zip"):
        if ".venv" not in path.parts:
            return path
    return None


def check_images(extract: bool) -> None:
    processed = ROOT / "data" / "processed"
    n_proc = sum(1 for _ in processed.rglob("*.png")) if processed.exists() else 0
    if n_proc < 3425 and extract:
        z = find_zip()
        if z:
            print(f"Descomprimiendo {z.relative_to(ROOT)} en la raíz del proyecto…")
            with zipfile.ZipFile(z) as zf:
                zf.extractall(ROOT)
            n_proc = sum(1 for _ in processed.rglob("*.png"))
    if n_proc < 3425:
        z = find_zip()
        hint = (f"encontré {z.relative_to(ROOT)}: usa --extraer-imagenes" if z
                else "descomprime mammoai_imagenes.zip dentro de la carpeta del proyecto")
        report(False, "Imágenes procesadas (data/processed)", f"{n_proc}/3425 → {hint}")
    else:
        report(True, "Imágenes procesadas (data/processed)", f"{n_proc} PNG")
    import pandas as pd
    total = found = 0
    raw_ok = 0
    for split in ("train", "val", "test"):
        csv = ROOT / "data" / "splits" / f"{split}.csv"
        if not csv.exists():
            report(False, f"Lista data/splits/{split}.csv", "falta (viene en el repositorio)")
            return
        paths = pd.read_csv(csv)["image_path"]
        total += len(paths)
        found += sum((ROOT / p).exists() for p in paths)
        if split == "test":
            for p in paths:
                rel = Path(p.split("processed/")[1])
                raw_ok += any((ROOT / "data" / "raw" / rel.with_suffix(e)).exists() for e in (".jpg", ".pgm", ".png"))
    report(found == total, "Listas de datos encuentran sus imágenes", f"{found}/{total}")
    report(raw_ok == 507 or None, "Originales del conjunto de prueba (data/raw)",
           f"{raw_ok}/507 (solo necesarios para cargar los datos de demostración)")


def check_database() -> None:
    env = ROOT / ".env"
    pg = ROOT / "tools" / "pgsql" / "bin"
    if not env.exists():
        report(False, "Base de datos (.env)",
               "no existe → .venv\\Scripts\\python scripts\\pg_portable.py setup")
        return
    report(pg.exists() or None, "PostgreSQL portable (tools/pgsql)", "" if pg.exists() else "no está; la .env apunta a otro servidor")
    sys.path.insert(0, str(ROOT))
    try:
        from dotenv import load_dotenv
        load_dotenv(env, override=False)
        import sqlalchemy as sa
        engine = sa.create_engine(os.environ["MAMMOAI_DATABASE_URL"], connect_args={"connect_timeout": 5})
        with engine.connect() as c:
            version = c.execute(sa.text("select version()")).scalar().split(",")[0]
            tablas = c.execute(sa.text("select count(*) from information_schema.tables where table_schema='mammo_ai'")).scalar()
        report(tablas >= 12, "Conexión a PostgreSQL y esquema oficial", f"{version} · {tablas} tablas/vistas en mammo_ai")
        with engine.connect() as c:
            activos = c.execute(sa.text("select count(*) from mammo_ai.modelo where activo")).scalar()
            escenarios = c.execute(sa.text("select count(*) from mammo_ai.escenario where activo")).scalar()
        report(activos >= 1 and escenarios > 0, "Catálogo (modelo activo y escenarios del tutor)",
               f"{activos} modelo(s) activo(s) · {escenarios} escenarios" if activos and escenarios
               else r"vacío → .venv\Scripts\python scripts\pg_portable.py catalogo")
    except Exception as exc:
        report(False, "Conexión a PostgreSQL",
               f"{type(exc).__name__} → inicia la base: .venv\\Scripts\\python scripts\\pg_portable.py start")
        return
    try:
        from src.setup_inicial import needs_first_admin, needs_superadmin
        pending = needs_superadmin() or needs_first_admin()
        report(None if pending else True, "Configuración inicial (superadmin + primer admin)",
               "pendiente: abre la web y completa los 2 pasos (código en config/codigo_instalacion.local.txt)"
               if pending else "completa")
    except Exception as exc:
        report(None, "Configuración inicial", f"no se pudo comprobar ({type(exc).__name__}); la app crea las tablas al abrirse")


def run_tests() -> None:
    r = subprocess.run([sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
                       cwd=ROOT, capture_output=True, text=True)
    last = (r.stdout.strip().splitlines() or ["sin salida"])[-1]
    report(r.returncode == 0, "Pruebas automáticas", last)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--descargar-modelo", action="store_true")
    ap.add_argument("--extraer-imagenes", action="store_true")
    ap.add_argument("--pruebas", action="store_true")
    args = ap.parse_args()
    print(f"Verificando MammoAI en {ROOT}\n")
    check_python()
    check_requirements()
    check_model(args.descargar_modelo)
    check_images(args.extraer_imagenes)
    check_database()
    if args.pruebas:
        run_tests()
    width = max(len(i) for _, i, _ in RESULTS)
    for status, item, detail in RESULTS:
        print(f"[{status:5}] {item:<{width}}  {detail}")
    faltan = sum(s == "FALTA" for s, _, _ in RESULTS)
    print("\nTodo listo para usar MammoAI." if not faltan else f"\nHay {faltan} punto(s) por resolver (ver FALTA arriba).")
    sys.exit(1 if faltan else 0)


if __name__ == "__main__":
    main()
