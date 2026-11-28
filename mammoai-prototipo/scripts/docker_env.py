"""Genera docker/docker.env con contraseñas aleatorias para docker-compose (una sola vez).

El archivo no se sube a git. Si ya existe, no se toca (cambiar las contraseñas de una base
ya creada requiere hacerlo también dentro de PostgreSQL).

Uso:
    python scripts/docker_env.py
"""

from __future__ import annotations

import secrets
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "docker" / "docker.env"


def main() -> None:
    if DEST.exists():
        print(f"Ya existe {DEST} (no se modificó).")
        return
    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(
        "# Secretos de docker-compose de MammoAI (local, NO subir a git)\n"
        f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}\n"
        f"MAMMO_APP_PASSWORD={secrets.token_urlsafe(24)}\n"
        f"MAMMOAI_SECRET_KEY={secrets.token_urlsafe(48)}\n",
        encoding="utf-8")
    print(f"Creado {DEST}")


if __name__ == "__main__":
    main()
