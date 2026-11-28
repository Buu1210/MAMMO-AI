"""Arranque de MammoAI en un contenedor (Docker local o Hugging Face Spaces).

Antes de abrir la web hace, solo si hace falta y según las variables de entorno:

1. Modelo: si falta models/best_model_1024_scratch.pth, lo descarga del Release de GitHub
   (MAMMOAI_MODEL_URL, por defecto modelo-v1) y verifica su SHA-256 contra el manifiesto.
2. Base de datos (si hay MAMMOAI_OWNER_DATABASE_URL): crea el esquema oficial mammo_ai con
   database/mammo_ai_bd.sql si no existe, da al rol mammo_app la contraseña MAMMO_APP_PASSWORD
   y los permisos mínimos, y registra el catálogo (modelos y escenarios del tutor).
3. Imágenes del tutor (si hay MAMMOAI_HF_DATASET y HF_TOKEN): descarga tutor_imagenes.zip de un
   dataset PRIVADO de Hugging Face y lo descomprime en data/processed.

Luego ejecuta app/run_web.py con los argumentos recibidos. Cada paso es idempotente.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "best_model_1024_scratch.pth"
MANIFEST = ROOT / "models" / "best_model_1024_scratch.serving.json"
MODEL_URL = os.environ.get("MAMMOAI_MODEL_URL",
                           "https://github.com/Buu1210/MAMMO-AI/releases/download/modelo-v1/best_model_1024_scratch.pth")


def log(msg: str) -> None:
    print(f"[arranque] {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_model() -> None:
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))["sha256"]
    if MODEL.exists() and sha256(MODEL) == expected:
        return
    log("descargando el modelo (148 MB)…")
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    tmp = MODEL.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    if sha256(tmp) != expected:
        tmp.unlink(missing_ok=True)
        raise SystemExit("El modelo descargado no coincide con la huella del manifiesto.")
    tmp.replace(MODEL)
    log("modelo verificado")


def ensure_database() -> None:
    owner_url = os.environ.get("MAMMOAI_OWNER_DATABASE_URL")
    if not owner_url:
        return
    import psycopg
    import sqlalchemy as sa
    from psycopg import sql
    url = sa.engine.make_url(owner_url).set(drivername="postgresql")
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as conn:
        app_password = os.environ.get("MAMMO_APP_PASSWORD")
        if app_password and not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'mammo_app'").fetchone():
            # Se crea antes que el script oficial con la contraseña real (algunos proveedores, como Neon,
            # rechazan contraseñas débiles como la de ejemplo del script).
            conn.execute(sql.SQL("CREATE ROLE mammo_app LOGIN PASSWORD {}").format(sql.Literal(app_password)))
        exists = conn.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = 'mammo_ai'").fetchone()
        if not exists:
            log("creando el esquema oficial mammo_ai…")
            conn.execute((ROOT / "database" / "mammo_ai_bd.sql").read_text(encoding="utf-8"))
        if app_password:
            conn.execute(sql.SQL("ALTER ROLE mammo_app WITH LOGIN PASSWORD {}").format(sql.Literal(app_password)))
            conn.execute("GRANT USAGE, CREATE ON SCHEMA public TO mammo_app")
            conn.execute("ALTER ROLE mammo_app SET search_path = public, mammo_ai")
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT))
    from seed_demo import owner_engine, seed_catalog
    seed_catalog(owner_engine())
    log("catálogo listo")


def ensure_tutor_images() -> None:
    repo, token = os.environ.get("MAMMOAI_HF_DATASET"), os.environ.get("HF_TOKEN")
    marker = ROOT / "data" / "processed" / ".tutor_ok"
    if not repo or not token or marker.exists():
        return
    log(f"descargando imágenes del tutor desde el dataset privado {repo}…")
    req = urllib.request.Request(f"https://huggingface.co/datasets/{repo}/resolve/main/tutor_imagenes.zip",
                                 headers={"Authorization": f"Bearer {token}"})
    tmp = ROOT / "data" / "tutor_imagenes.zip"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(req, timeout=600) as r, tmp.open("wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    with zipfile.ZipFile(tmp) as zf:
        for name in zf.namelist():
            if not name.startswith("data/processed/") or ".." in Path(name).parts:
                raise SystemExit(f"Entrada no permitida en el zip: {name}")
        zf.extractall(ROOT)
    tmp.unlink(missing_ok=True)
    marker.write_text("ok", encoding="utf-8")
    log("imágenes del tutor listas")


def main() -> None:
    os.chdir(ROOT)
    ensure_model()
    ensure_database()
    try:
        ensure_tutor_images()
    except Exception as exc:  # el tutor es opcional: la app funciona sin sus imágenes
        log(f"no se pudieron descargar las imágenes del tutor ({type(exc).__name__}); se continúa")
    os.execv(sys.executable, [sys.executable, str(ROOT / "app" / "run_web.py"), *sys.argv[1:]])


if __name__ == "__main__":
    main()
