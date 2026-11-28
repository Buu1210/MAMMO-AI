"""
Auditoría de seguridad OWASP para la API REST de MammoAI (stdlib).

Verifica de forma automatizada los controles principales de la API:

    1. Disponibilidad del servicio (/health).
    2. Autenticación obligatoria: 401 sin token en /auth/me y /admin/users.
    3. Protección contra inyección SQL en el login (el intento debe
       rechazarse con 401, nunca con 500).
    4. RBAC: un usuario ``medico`` recién registrado debe recibir 403 al
       acceder a endpoints de administrador.
    5. Registro duplicado: el segundo alta del mismo usuario debe
       devolver 409 (sin cuentas duplicadas).
    6. Configuración: secretos por defecto (``auth.secret_key``,
       ``MAMMOAI_ADMIN_PASSWORD``) y CORS comodín.
    7. (Opcional) Rate limiting: ráfaga de peticiones debe producir 429.

Uso:
    python scripts/security_audit.py
    python scripts/security_audit.py --url http://localhost:8000
    python scripts/security_audit.py --check-rate-limit

Sin dependencias externas (urllib + json). La salida usa PASS/WARN/FAIL
y el código de salida es 1 si existe al menos un FAIL.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config" / "config.yaml"

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


# ====================================================================== #
#  Utilidades HTTP
# ====================================================================== #

def _request(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
    timeout: float = 15.0,
) -> Tuple[Optional[int], Any]:
    """Petición JSON genérica. Devuelve (estado, cuerpo_parsed|texto)."""
    data = None
    headers: Dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw.decode("utf-8", errors="replace")
    except Exception as exc:
        return None, str(exc)


def _post(url: str, payload: Dict[str, Any], token: Optional[str] = None,
          timeout: float = 15.0) -> Tuple[Optional[int], Any]:
    return _request(url, "POST", payload=payload, token=token, timeout=timeout)


def _get(url: str, token: Optional[str] = None,
         timeout: float = 15.0) -> Tuple[Optional[int], Any]:
    return _request(url, "GET", token=token, timeout=timeout)


# ====================================================================== #
#  Checks individuales
# ====================================================================== #

def check_health(base: str, timeout: float) -> Tuple[str, str]:
    status, body = _get(f"{base}/health", timeout=timeout)
    if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
        demo = "MODO DEMO" if body.get("demo_mode") else "modelo real"
        return PASS, f"/health responde 200 ({demo})"
    return FAIL, f"/health devolvió {status}: {body}"


def check_auth_required(base: str, timeout: float) -> Tuple[str, str]:
    for endpoint in ("/api/v1/auth/me", "/api/v1/admin/users"):
        status, _ = _get(f"{base}{endpoint}", timeout=timeout)
        if status != 401:
            return FAIL, (
                f"{endpoint} sin token devolvió {status}; se esperaba 401"
            )
    return PASS, "/auth/me y /admin/users exigen autenticación (401)"


def check_sql_injection_login(base: str, timeout: float) -> Tuple[str, str]:
    payload = {"username": "' OR 1=1 --", "password": "x"}
    status, _ = _post(f"{base}/api/v1/auth/login", payload, timeout=timeout)
    if status == 401:
        return PASS, "login rechaza la inyección SQL con 401"
    if status == 500:
        return FAIL, "el intento de inyección SQL provocó un error 500"
    return FAIL, f"el intento de inyección SQL devolvió {status} (esperado 401)"


def check_rbac_and_duplicates(base: str, timeout: float) -> Tuple[str, str]:
    username = f"audit_{uuid.uuid4().hex[:8]}"
    password = "AuditPass_1234"

    status, body = _post(
        f"{base}/api/v1/auth/register",
        {"username": username, "password": password, "role": "medico"},
        timeout=timeout,
    )
    if status != 201:
        return FAIL, f"registro de usuario de prueba devolvió {status}: {body}"

    status, body = _post(
        f"{base}/api/v1/auth/register",
        {"username": username, "password": password, "role": "medico"},
        timeout=timeout,
    )
    if status != 409:
        return FAIL, f"registro duplicado devolvió {status} (esperado 409)"

    status, body = _post(
        f"{base}/api/v1/auth/login",
        {"username": username, "password": password},
        timeout=timeout,
    )
    if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
        return FAIL, f"login del usuario de prueba devolvió {status}: {body}"

    token = body["access_token"]
    status, _ = _get(f"{base}/api/v1/admin/users", token=token, timeout=timeout)
    if status == 403:
        return PASS, (
            f"usuario 'medico' bloqueado en /admin/users (403); "
            "registro duplicado rechazado (409)"
        )
    if status == 200:
        return FAIL, (
            "¡un usuario con rol 'medico' pudo listar usuarios admin! "
            "(RBAC roto)"
        )
    return FAIL, f"/admin/users con token 'medico' devolvió {status} (esperado 403)"


def check_config_secrets() -> Tuple[str, str]:
    """Inspecciona el config.yaml local y las variables de entorno."""
    problems: List[str] = []
    text = ""
    if CONFIG_FILE.exists():
        text = CONFIG_FILE.read_text(encoding="utf-8")

    if 'secret_key: "mammoai-dev-cambiar-en-produccion"' in text \
            and not os.environ.get("MAMMOAI_SECRET_KEY"):
        problems.append(
            "auth.secret_key usa el valor por defecto de desarrollo "
            "(define MAMMOAI_SECRET_KEY en producción)"
        )
    if not os.environ.get("MAMMOAI_ADMIN_PASSWORD"):
        problems.append(
            "MAMMOAI_ADMIN_PASSWORD no está definida (se usa la contraseña "
            "de desarrollo del admin)"
        )
    if 'cors_origins: ["*"]' in text:
        problems.append("api.cors_origins permite cualquier origen (\"*\")")

    if not problems:
        return PASS, "configuración sin valores por defecto peligrosos"
    return WARN, "; ".join(problems)


def check_rate_limit(base: str, burst: int, timeout: float) -> Tuple[str, str]:
    """Envía una ráfaga a /health y comprueba que aparezca algún 429."""
    codes: Dict[int, int] = {}
    for _ in range(burst):
        status, _ = _get(f"{base}/health", timeout=timeout)
        codes[status if status is not None else 0] = (
            codes.get(status if status is not None else 0, 0) + 1
        )
    n_429 = codes.get(429, 0)
    summary = ", ".join(f"{c}×{n}" for c, n in sorted(codes.items()))
    if n_429 > 0:
        return PASS, f"rate limiting activo: {n_429} respuestas 429 ({summary})"
    return WARN, f"sin respuestas 429 en {burst} peticiones ({summary}); "
    "revisa api.rate_limit en config.yaml"


# ====================================================================== #
#  Ejecución de la auditoría
# ====================================================================== #

def run_audit(
    base: str,
    timeout: float,
    check_ratelimit: bool,
    burst: int,
) -> List[Tuple[str, str, str]]:
    """Ejecuta todos los checks y devuelve (nombre, resultado, detalle)."""
    results: List[Tuple[str, str, str]] = []
    checks = [
        ("Disponibilidad del servicio", lambda: check_health(base, timeout)),
        ("Autenticación obligatoria (401)",
         lambda: check_auth_required(base, timeout)),
        ("Protección anti-inyección SQL (login)",
         lambda: check_sql_injection_login(base, timeout)),
        ("RBAC: médico sin acceso admin + registro único",
         lambda: check_rbac_and_duplicates(base, timeout)),
        ("Secretos y CORS en configuración", check_config_secrets),
    ]
    for name, fn in checks:
        try:
            result, detail = fn()
        except Exception as exc:
            result, detail = FAIL, f"excepción ejecutando el check: {exc}"
        results.append((name, result, detail))
    if check_ratelimit:
        try:
            result, detail = check_rate_limit(base, burst, timeout)
        except Exception as exc:
            result, detail = FAIL, f"excepción en el check de rate limit: {exc}"
        results.append(("Rate limiting (429)", result, detail))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Auditoría de seguridad OWASP para la API de MammoAI (stdlib)"
    )
    parser.add_argument("--url", default="http://localhost:8000",
                        help="URL base de la API (por defecto http://localhost:8000)")
    parser.add_argument("--timeout", type=float, default=15.0,
                        help="Timeout por petición en segundos")
    parser.add_argument("--check-rate-limit", action="store_true",
                        help="Incluir el check de rate limiting (ráfaga)")
    parser.add_argument("--burst", type=int, default=120,
                        help="Nº de peticiones de la ráfaga (por defecto 120)")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    print(f"🔒 Auditoría de seguridad OWASP → {base}")
    print("-" * 56)

    results = run_audit(base, args.timeout, args.check_rate_limit, args.burst)

    icons = {PASS: "✅", WARN: "⚠️ ", FAIL: "❌"}
    n_pass = n_warn = n_fail = 0
    for name, result, detail in results:
        print(f"{icons[result]} {name}")
        print(f"     {detail}")
        if result == PASS:
            n_pass += 1
        elif result == WARN:
            n_warn += 1
        else:
            n_fail += 1

    print("-" * 56)
    print(f"Resumen: {n_pass} PASS · {n_warn} WARN · {n_fail} FAIL")
    if n_fail:
        print("❌ La auditoría encontró fallos críticos que deben corregirse.")
        sys.exit(1)
    if n_warn:
        print("⚠️  La auditoría terminó con advertencias (recomendable revisar).")
    else:
        print("✅ La auditoría terminó sin hallazgos.")
    sys.exit(0)


if __name__ == "__main__":
    main()
