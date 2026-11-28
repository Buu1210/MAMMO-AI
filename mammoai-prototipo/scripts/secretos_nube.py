"""Genera los secretos y variables para publicar MammoAI en Hugging Face Spaces + Neon.

Pide (sin mostrarlos) la cadena de conexión de Neon y el token de lectura de Hugging Face, genera al
azar el resto de contraseñas y escribe todo en config/secretos_nube.local.txt (no se sube a git), listo
para copiar en Settings → Variables and secrets del Space.

Uso:
    python scripts/secretos_nube.py
"""

from __future__ import annotations

import getpass
import secrets
import string
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

DEST = Path(__file__).resolve().parent.parent / "config" / "secretos_nube.local.txt"


def strong(n: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "#%+-_="
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw) \
                and any(c in "#%+-_=" for c in pw):
            return pw


def main() -> None:
    print("1) En Neon → Connect: copia la 'Connection string' (empieza por postgresql://).")
    neon = getpass.getpass("   Pégala aquí (no se mostrará): ").strip()
    parts = urlsplit(neon)
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname:
        raise SystemExit("No parece una cadena de conexión de PostgreSQL.")
    host = parts.hostname.replace("-pooler", "")          # conexión directa (sin el pooler)
    netloc_owner = f"{quote(parts.username or '')}:{quote(parts.password or '', safe='')}@{host}"
    if parts.port:
        netloc_owner += f":{parts.port}"
    owner_url = urlunsplit(("postgresql+psycopg", netloc_owner, parts.path, parts.query, ""))
    app_password = strong(24)
    app_url = urlunsplit(("postgresql+psycopg", f"mammo_app:{quote(app_password, safe='')}@{host}"
                          + (f":{parts.port}" if parts.port else ""), parts.path, parts.query, ""))
    hf_user = input("2) Tu usuario de Hugging Face (p. ej. buu1210): ").strip()
    hf_token = getpass.getpass("3) Token de LECTURA de Hugging Face (hf_..., no se mostrará): ").strip()
    site = input("4) Contraseña del sitio para el equipo y el docente (vacío = generar una): ").strip() or strong(14)
    setup_code = "-".join(secrets.token_hex(3).upper() for _ in range(3))
    DEST.write_text(
        "# Secretos de MammoAI en la nube (LOCAL, no subir a git). Cópialos en el Space:\n"
        "# Settings → Variables and secrets → New secret / New variable\n\n"
        "## SECRETS (New secret)\n"
        f"MAMMOAI_OWNER_DATABASE_URL={owner_url}\n"
        f"MAMMO_APP_PASSWORD={app_password}\n"
        f"MAMMOAI_DATABASE_URL={app_url}\n"
        f"MAMMOAI_SECRET_KEY={secrets.token_urlsafe(48)}\n"
        f"MAMMOAI_SITE_PASSWORD={site}\n"
        f"MAMMOAI_SETUP_CODE={setup_code}\n"
        f"HF_TOKEN={hf_token}\n\n"
        "## VARIABLES (New variable)\n"
        "MAMMOAI_FRAME_ANCESTORS=https://huggingface.co\n"
        f"MAMMOAI_HF_DATASET={hf_user}/mammoai-datos\n"
        "MAMMOAI_ARTIFACT_ROOT=/app/storage\n\n"
        "## Para compartir con el equipo y el docente\n"
        f"Contraseña del sitio: {site}\n"
        f"Código de instalación (para crear el superadministrador): {setup_code}\n",
        encoding="utf-8")
    print(f"\nListo: {DEST}\nÁbrelo y copia cada línea en el Space (nombre = valor).")


if __name__ == "__main__":
    main()
