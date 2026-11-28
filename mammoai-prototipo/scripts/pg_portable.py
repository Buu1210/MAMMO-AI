"""PostgreSQL 18 portable para MammoAI (sin instalador ni permisos de administrador).

Todo vive dentro del proyecto y no se sube a git:
  tools/pgsql/        binarios oficiales de EDB (zip de Windows x64)
  data/pgdata/        cluster de datos
  .env                URL de conexión y clave JWT (la app lo lee al iniciar)
  config/postgres.local.txt   credenciales generadas

Comandos:
  python scripts/pg_portable.py setup    # descarga/extrae, initdb, crea BD, aplica database/mammo_ai_bd.sql
  python scripts/pg_portable.py start | stop | status
  python scripts/pg_portable.py psql     # consola SQL como dueño de la BD
  python scripts/pg_portable.py catalogo # registra modelos y escenarios del tutor (lo hace setup; sirve para reparar)
  python scripts/pg_portable.py backup   # copia completa en backups/mammo_ai_<fecha>.dump (pg_dump -Fc)
  python scripts/pg_portable.py reset    # BORRA data/pgdata y vuelve a hacer setup (pide confirmación)

Escucha solo en 127.0.0.1:5433 para no chocar con otro PostgreSQL instalado.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "18.7-2"
ZIP_NAME = f"postgresql-{VERSION}-windows-x64-binaries.zip"
URL = f"https://get.enterprisedb.com/postgresql/{ZIP_NAME}"
SHA256 = "74f3740a2e7844118857f297c2067d226f8f2b0652de96022ce54bb27cd60a79"
TOOLS = ROOT / "tools"
PGHOME = TOOLS / "pgsql"
BIN = PGHOME / "bin"
DATA = ROOT / "data" / "pgdata"
LOG = ROOT / "logs" / "postgres.log"
PORT = int(os.environ.get("MAMMOAI_PG_PORT", "5433"))
DB = "mammo_ai"
APP_ROLE = "mammo_app"
SECRETS_FILE = ROOT / "config" / "postgres.local.txt"
ENV_FILE = ROOT / ".env"


def exe(name: str) -> str:
    path = BIN / (name + (".exe" if os.name == "nt" else ""))
    if not path.exists():
        sys.exit(f"No se encontró {path}. Ejecuta primero: python scripts/pg_portable.py setup")
    return str(path)


def run(args: list[str], env: dict | None = None, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(args, env={**os.environ, **(env or {})}, check=check, text=True,
                          capture_output=capture)


def read_secrets() -> dict[str, str]:
    if not SECRETS_FILE.exists():
        return {}
    out = {}
    for line in SECRETS_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def owner_env() -> dict[str, str]:
    s = read_secrets()
    return {"PGPASSWORD": s.get("POSTGRES_PASSWORD", ""), "PGHOST": "127.0.0.1", "PGPORT": str(PORT),
            "PGUSER": "postgres", "PGCLIENTENCODING": "UTF8"}


def ensure_binaries() -> None:
    if (BIN / "pg_ctl.exe").exists() or (BIN / "pg_ctl").exists():
        return
    archive = TOOLS / "downloads" / ZIP_NAME
    archive.parent.mkdir(parents=True, exist_ok=True)
    if not archive.exists():
        print(f"Descargando {URL} (~390 MB)…")
        urllib.request.urlretrieve(URL, archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != SHA256:
        archive.unlink()
        sys.exit("El checksum del zip no coincide con el publicado por EDB; se borró la descarga.")
    print("Extrayendo binarios (solo bin, lib y share)…")
    with zipfile.ZipFile(archive) as zf:
        members = [m for m in zf.namelist() if m.split("/")[1:2] and m.split("/")[1] in ("bin", "lib", "share")]
        zf.extractall(TOOLS, members)
    if not (BIN / "pg_ctl.exe").exists():
        sys.exit("La extracción no produjo tools/pgsql/bin/pg_ctl.exe")


def is_running() -> bool:
    if not DATA.exists():
        return False
    return run([exe("pg_ctl"), "status", "-D", str(DATA)], check=False, capture=True).returncode == 0


def start() -> None:
    if is_running():
        print(f"PostgreSQL ya está en marcha en 127.0.0.1:{PORT}")
        return
    LOG.parent.mkdir(parents=True, exist_ok=True)
    # Sin heredar la consola: si el servidor hereda stdout, la terminal queda esperando.
    subprocess.run([exe("pg_ctl"), "start", "-D", str(DATA), "-l", str(LOG), "-w", "-t", "60",
                    "-o", f"-p {PORT} -c listen_addresses=127.0.0.1"], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(f"PostgreSQL {VERSION} en marcha en 127.0.0.1:{PORT}")


def stop() -> None:
    if not is_running():
        print("PostgreSQL ya estaba detenido")
        return
    run([exe("pg_ctl"), "stop", "-D", str(DATA), "-m", "fast", "-w"])
    print("PostgreSQL detenido")


def psql(sql: str | None = None, file: Path | None = None, db: str = DB) -> None:
    args = [exe("psql"), "-v", "ON_ERROR_STOP=1", "-q", "-d", db]
    args += ["-c", sql] if sql else ["-f", str(file)]
    run(args, env=owner_env())


def write_env(app_password: str) -> None:
    lines = [] if not ENV_FILE.exists() else [
        l for l in ENV_FILE.read_text(encoding="utf-8").splitlines()
        if not l.startswith(("MAMMOAI_DATABASE_URL=", "MAMMOAI_SECRET_KEY="))]
    lines.append(f"MAMMOAI_DATABASE_URL=postgresql+psycopg://{APP_ROLE}:{app_password}@127.0.0.1:{PORT}/{DB}")
    lines.append(f"MAMMOAI_SECRET_KEY={secrets.token_urlsafe(48)}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def catalogo(database: str | None = None) -> None:
    """Registra (como dueño) el catálogo que la app no puede escribir: modelos y escenarios del tutor."""
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.path.insert(0, str(ROOT))
    from seed_demo import owner_engine, seed_catalog
    engine = owner_engine(database)
    seed_catalog(engine)
    import sqlalchemy as sa
    with engine.connect() as c:
        modelos = c.execute(sa.text("SELECT version, activo FROM mammo_ai.modelo ORDER BY id_modelo")).all()
        escenarios = c.execute(sa.text("SELECT count(*) FROM mammo_ai.escenario WHERE activo")).scalar()
    print(f"Catálogo listo: modelos {[(v, 'activo' if a else 'inactivo') for v, a in modelos]} · {escenarios} escenarios activos del tutor")


def setup() -> None:
    ensure_binaries()
    if DATA.exists() and any(DATA.iterdir()):
        print("El cluster ya existe; solo se inicia.")
        start()
        return
    su_password = secrets.token_urlsafe(24)
    app_password = secrets.token_urlsafe(24)
    DATA.parent.mkdir(parents=True, exist_ok=True)
    pwfile = TOOLS / ".pwfile.tmp"
    pwfile.write_text(su_password, encoding="utf-8")
    try:
        run([exe("initdb"), "-D", str(DATA), "-U", "postgres", "--pwfile", str(pwfile), "-E", "UTF8",
             "--locale=C", "--auth=scram-sha-256"])
    finally:
        pwfile.unlink(missing_ok=True)
    SECRETS_FILE.write_text(
        "# Credenciales de la base PostgreSQL portable de MammoAI (archivo local, NO subir a git)\n"
        f"POSTGRES_USER=postgres\nPOSTGRES_PASSWORD={su_password}\n"
        f"APP_USER={APP_ROLE}\nAPP_PASSWORD={app_password}\nHOST=127.0.0.1\nPORT={PORT}\nDATABASE={DB}\n",
        encoding="utf-8")
    start()
    psql(f"CREATE DATABASE {DB} ENCODING 'UTF8' TEMPLATE template0", db="postgres")
    psql(file=ROOT / "database" / "mammo_ai_bd.sql")
    psql(f"ALTER ROLE {APP_ROLE} WITH LOGIN PASSWORD '{app_password}'")
    # Dueño de la BD: puede crear en el esquema public las tablas propias de la app
    # (users, analysis_records, audit_logs, system_settings).
    psql(f"ALTER DATABASE {DB} OWNER TO {APP_ROLE}")
    psql(f"ALTER ROLE {APP_ROLE} SET search_path = public, mammo_ai")
    write_env(app_password)
    catalogo()
    print("Listo. URL guardada en .env y credenciales en config/postgres.local.txt")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["setup", "start", "stop", "status", "psql", "backup", "catalogo", "reset"])
    args = ap.parse_args()
    if args.command == "setup":
        setup()
    elif args.command == "start":
        start()
    elif args.command == "stop":
        stop()
    elif args.command == "catalogo":
        catalogo()
    elif args.command == "status":
        print(f"PostgreSQL {'en marcha' if is_running() else 'detenido'} · 127.0.0.1:{PORT} · datos en {DATA}")
    elif args.command == "backup":
        from datetime import datetime
        dest = ROOT / "backups" / f"mammo_ai_{datetime.now():%Y%m%d_%H%M%S}.dump"
        dest.parent.mkdir(parents=True, exist_ok=True)
        run([exe("pg_dump"), "-Fc", "-d", DB, "-f", str(dest)], env=owner_env())
        print(f"Copia guardada en {dest} (restaurar con pg_restore -d {DB} --clean <archivo>)")
    elif args.command == "psql":
        os.execve(exe("psql"), [exe("psql"), "-d", DB], {**os.environ, **owner_env()})
    elif args.command == "reset":
        if input("Esto BORRA data/pgdata con todos los datos. Escribe BORRAR para continuar: ") != "BORRAR":
            sys.exit("Cancelado")
        if is_running():
            stop()
        shutil.rmtree(DATA)
        ENV_FILE.unlink(missing_ok=True)
        SECRETS_FILE.unlink(missing_ok=True)
        time.sleep(1)
        setup()


if __name__ == "__main__":
    main()
