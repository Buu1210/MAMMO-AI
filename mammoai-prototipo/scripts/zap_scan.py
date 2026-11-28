"""Escaneo de seguridad con OWASP ZAP 2.17 (modo automatizado, sin interfaz).

Levanta la API (FastAPI, :8000) y la app web (Streamlit, :8501) contra una base
SQLite TEMPORAL y un almacenamiento temporal, para que el escaneo activo no toque
la base real. Crea una cuenta superadmin temporal, obtiene su token y ejecuta ZAP:

  * API: importa /openapi.json y hace escaneo ACTIVO autenticado.
  * Web: spider + escaneo PASIVO (Streamlit funciona por websocket).

Requisitos (portables, en tools/, ignorados por git):
  tools/jre/<jre 21>/bin/java.exe   y   tools/zap/ZAP_2.17.0/zap-2.17.0.jar

Uso:
    python scripts/zap_scan.py --etiqueta antes
    python scripts/zap_scan.py --etiqueta despues

Reportes: security/zap/zap_<etiqueta>.html y .json
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
JAVA = next((ROOT / "tools" / "jre").glob("*/bin/java.exe"), None)
ZAP_JAR = next((ROOT / "tools" / "zap").glob("*/zap-*.jar"), None)
OUT = ROOT / "security" / "zap"


def wait_for(url: str, seconds: int = 120) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=3)
            return
        except Exception:
            time.sleep(2)
    raise TimeoutError(url)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--etiqueta", default="scan")
    ap.add_argument("--minutos-activo", type=int, default=10)
    args = ap.parse_args()
    if not JAVA or not ZAP_JAR:
        sys.exit("Faltan tools/jre o tools/zap (ver docstring).")
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="mammoai_zap_"))
    env = {**os.environ, "MAMMOAI_DATABASE_URL": f"sqlite:///{(tmp / 'zap.sqlite').as_posix()}",
           "MAMMOAI_ARTIFACT_ROOT": str(tmp / "artifacts"), "MAMMOAI_RATE_LIMIT": "100000",
           "MAMMOAI_SECRET_KEY": secrets.token_urlsafe(48), "PYTHONIOENCODING": "utf-8"}
    password = secrets.token_urlsafe(18) + "Aa1!"
    setup = (
        "import sys; sys.path.insert(0, '.');"
        "from src.clinical_workflow import ensure_schema; ensure_schema();"
        "from src.database import SessionLocal, User; from src.auth import hash_password;"
        "db = SessionLocal();"
        f"db.add(User(username='zap.superadmin', password_hash=hash_password({password!r}), role='superadmin'));"
        "db.add(User(username='zap.paciente', password_hash=hash_password('x'), role='paciente')); db.commit()"
    )
    subprocess.run([PY, "-c", setup], cwd=ROOT, env=env, check=True, capture_output=True)
    logs = open(OUT / f"servidores_{args.etiqueta}.log", "w", encoding="utf-8")
    api = subprocess.Popen([PY, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", "8000"],
                           cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
    web = subprocess.Popen([PY, "app/run_web.py", "--server.headless", "true",
                            "--server.port", "8501"], cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
    try:
        wait_for("http://127.0.0.1:8000/health")
        wait_for("http://127.0.0.1:8501")
        req = urllib.request.Request("http://127.0.0.1:8000/api/v1/auth/login",
                                     data=json.dumps({"username": "zap.superadmin", "password": password}).encode(),
                                     headers={"Content-Type": "application/json"})
        token = json.loads(urllib.request.urlopen(req).read())["access_token"]
        plan = f"""
env:
  contexts:
    - name: api
      urls: ["http://127.0.0.1:8000"]
    - name: web
      urls: ["http://127.0.0.1:8501"]
  parameters:
    failOnError: false
    progressToStdout: true
jobs:
  - type: replacer
    rules:
      - description: token
        url: "http://127.0.0.1:8000/.*"
        matchType: req_header
        matchString: Authorization
        replacementString: "Bearer {token}"
  - type: openapi
    parameters:
      apiUrl: "http://127.0.0.1:8000/openapi.json"
      context: api
  - type: spider
    parameters:
      context: web
      maxDuration: 2
  - type: spider
    parameters:
      context: api
      maxDuration: 2
  - type: passiveScan-wait
  - type: activeScan
    parameters:
      context: api
      maxScanDurationInMins: {args.minutos_activo}
  - type: passiveScan-wait
  - type: report
    parameters:
      template: traditional-html
      reportDir: "{OUT.as_posix()}"
      reportFile: "zap_{args.etiqueta}.html"
      reportTitle: "MammoAI - OWASP ZAP ({args.etiqueta})"
  - type: report
    parameters:
      template: traditional-json
      reportDir: "{OUT.as_posix()}"
      reportFile: "zap_{args.etiqueta}.json"
"""
        plan_file = tmp / "plan.yaml"
        plan_file.write_text(plan, encoding="utf-8")
        zap_home = tmp / "zaphome"
        subprocess.run([str(JAVA), "-Xmx2g", "-jar", str(ZAP_JAR), "-cmd", "-dir", str(zap_home),
                        "-autorun", str(plan_file)], cwd=ZAP_JAR.parent, check=False)
    finally:
        for proc in (api, web):
            proc.terminate()
        for proc in (api, web):
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
        logs.close()
        shutil.rmtree(tmp, ignore_errors=True)
    report = OUT / f"zap_{args.etiqueta}.json"
    if report.exists():
        data = json.loads(report.read_text(encoding="utf-8"))
        risk = {"3": "Alto", "2": "Medio", "1": "Bajo", "0": "Informativo"}
        alerts = sorted({(a["riskcode"], a["name"], site["@name"]) for site in data["site"] for a in site["alerts"]}, reverse=True)
        for code, name, site in alerts:
            print(f"[{risk[code]}] {name} · {site}")


if __name__ == "__main__":
    main()
