"""Siembra de datos de demostración de MammoAI (cuentas, estudios, revisiones y tutor).

Todo pasa por las funciones reales de la aplicación, así que cada estudio queda
registrado igual que si se hiciera desde la interfaz:

  submit_study -> perform_analysis (modelo real + Grad-CAM) -> record_feedback
  -> publish_summary, y sesiones del tutor con responder_escenario.

Las cuentas son ficticias (correos @mammoai-demo.test). Las "lecturas" de los
médicos de prueba usan la etiqueta verificada del conjunto público (CBIS-DDSM /
Mini-MIAS), así que la concordancia IA vs. revisión es una medida real del modelo.
Las imágenes salen del split de prueba en su versión original (sin CLAHE), como
las subiría un usuario.

Uso (con PostgreSQL portable en marcha):
    python scripts/seed_demo.py            # siembra si la BD está vacía
    python scripts/seed_demo.py --force    # siembra aunque ya existan cuentas demo

Credenciales generadas: config/credenciales_demo.local.md (ignorado por git).
"""

from __future__ import annotations

import argparse
import random
import secrets
import string
import sys
import time
import uuid
from datetime import date
from pathlib import Path

import cv2
import pandas as pd
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))

DOMAIN = "mammoai-demo.test"
CRED_FILE = ROOT / "config" / "credenciales_demo.local.md"
SEED_DIR = ROOT / "database" / "seed"   # escenarios del tutor (generados con scripts/build_tutor_scenarios.py)
RNG = random.Random(2026)

ADMINS = ["Laura Benítez", "Andrés Quintero", "Natalia Ospina", "Felipe Cárdenas", "Mónica Restrepo"]
DOCTORS = ["Dra. Valentina Ríos", "Dr. Santiago Mejía", "Dra. Camila Torres", "Dr. Julián Herrera",
           "Dra. Daniela Rojas", "Dr. Mateo Castaño", "Dra. Paula Salazar", "Dr. Sebastián Muñoz",
           "Dra. Juliana Vélez", "Dr. Alejandro Gómez"]
PATIENT_FIRST = ["María", "Luz", "Ana", "Carmen", "Gloria", "Martha", "Sandra", "Patricia", "Claudia", "Rosa",
                 "Diana", "Marcela", "Adriana", "Liliana", "Beatriz", "Elena", "Teresa", "Isabel", "Lucía", "Olga",
                 "Pilar", "Yolanda", "Esperanza", "Nubia", "Gladys", "Amparo", "Cecilia", "Rocío", "Alba", "Inés"]
PATIENT_LAST = ["Gómez", "Rodríguez", "López", "Martínez", "García", "Hernández", "Pérez", "Sánchez", "Ramírez",
                "Torres", "Flórez", "Vargas", "Moreno", "Jiménez", "Rojas", "Díaz", "Castro", "Ortiz", "Rubio",
                "Mora", "Suárez", "Cruz", "Reyes", "Guerrero", "Muñoz", "Álvarez", "Romero", "Navarro", "Ruiz", "Peña"]

SUMMARIES = {
    "Normal": ("En la revisión de este estudio no se identificaron hallazgos que requieran estudios adicionales.",
               "Continúa con tus controles de rutina según te indique tu profesional. Consulta antes si notas cambios."),
    "Benigno": ("La revisión identificó un hallazgo que el profesional considera de aspecto benigno.",
                "Tu profesional te explicará si necesitas control y cuándo. Lleva este resumen a tu consulta."),
    "Maligno": ("Tu estudio necesita una valoración especializada adicional.",
                "Tu profesional te contactará para explicarte los siguientes pasos. Si no recibes la llamada, comunícate con tu centro."),
}
BIRADS_REVISADO = {"Normal": "BI-RADS 1", "Benigno": "BI-RADS 2", "Maligno": "BI-RADS 4"}


def strong_password(n: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "#%+-_=!"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
                and any(c in "#%+-_=!" for c in pw)):
            return pw


def slug(name: str) -> str:
    import unicodedata
    base = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return ".".join(p.lower() for p in base.replace("Dra. ", "").replace("Dr. ", "").split())


def owner_engine(database: str | None = None) -> sa.Engine:
    """Conexión como dueño del clúster (postgres) para tablas que la app no puede escribir.

    En Docker la URL llega por MAMMOAI_OWNER_DATABASE_URL; en local se lee config/postgres.local.txt.
    """
    import os
    if os.environ.get("MAMMOAI_OWNER_DATABASE_URL"):
        return sa.create_engine(os.environ["MAMMOAI_OWNER_DATABASE_URL"],
                                connect_args={"options": "-c search_path=mammo_ai,public"})
    secrets_file = ROOT / "config" / "postgres.local.txt"
    s = dict(l.split("=", 1) for l in secrets_file.read_text(encoding="utf-8").splitlines() if "=" in l and not l.startswith("#"))
    url = f"postgresql+psycopg://postgres:{s['POSTGRES_PASSWORD']}@{s['HOST']}:{s['PORT']}/{database or s['DATABASE']}"
    return sa.create_engine(url, connect_args={"options": "-c search_path=mammo_ai,public"})


def seed_catalog(engine: sa.Engine) -> None:
    """Modelos (512 histórico inactivo y 1024 activo) e imágenes/escenarios del tutor."""
    from src.repository import MODELO_512_METRICAS, MODELO_512_RUTA, MODELO_VERSION_512
    with engine.begin() as c:
        ids = dict(c.execute(sa.text("SELECT nombre, id_conjunto FROM conjunto_datos")).all())
        def add_model(version, hiper, ruta, sens, spec, auc, umbral, fecha, activo):
            if c.execute(sa.text("SELECT 1 FROM modelo WHERE version=:v"), {"v": version}).first():
                return
            mid = c.execute(sa.text(
                "INSERT INTO modelo (version, arquitectura, hiperparametros, ruta_pesos, sensibilidad, especificidad,"
                " auc, umbral_decision, fecha_entrenamiento, activo) VALUES (:v, 'EfficientNet-B3 (timm)', CAST(:h AS jsonb),"
                " :r, :s, :e, :a, :u, :f, :act) RETURNING id_modelo"),
                {"v": version, "h": hiper, "r": ruta, "s": sens, "e": spec, "a": auc, "u": umbral,
                 "f": date.fromisoformat(fecha), "act": activo}).scalar()
            for nombre in ("CBIS-DDSM", "MIAS"):
                c.execute(sa.text("INSERT INTO modelo_conjunto (id_modelo, id_conjunto) VALUES (:m, :c)"),
                          {"m": mid, "c": ids[nombre]})
        add_model(MODELO_VERSION_512, '{"image_size": 512, "batch_size": 4, "gradient_accumulation_steps": 2, "opt": "AdamW"}',
                  MODELO_512_RUTA, MODELO_512_METRICAS["sensibilidad"], MODELO_512_METRICAS["especificidad"],
                  MODELO_512_METRICAS["auc"], MODELO_512_METRICAS["umbral_decision"], MODELO_512_METRICAS["fecha_entrenamiento"], False)
        add_model("effb3-1024-v1",
                  '{"image_size": 1024, "batch_size": 8, "opt": "AdamW", "fases": ["cabezas_congeladas", "fine_tuning_total"],'
                  ' "loss": "focal_loss", "tta": true, "regla": "argmax(p/umbral)"}',
                  "models/best_model_1024_scratch.pth", 0.8565, 0.6392, 0.8482, 0.34, "2026-11-24", True)

        if c.execute(sa.text("SELECT count(*) FROM escenario")).scalar():
            return
        imgs = pd.read_csv(SEED_DIR / "imagen_referencia.csv", keep_default_na=False)
        escs = pd.read_csv(SEED_DIR / "escenario.csv", keep_default_na=False)
        c.execute(sa.text("INSERT INTO imagen_referencia (id_imagen, id_conjunto, ruta_archivo, etiqueta_real, particion, lateralidad, vista)"
                          " VALUES (:i, :c, :r, :e, :p, :l, :v)"),
                  [{"i": int(r.id_imagen), "c": ids[r.conjunto], "r": r.ruta_archivo, "e": r.etiqueta_real, "p": r.particion,
                    "l": r.lateralidad or None, "v": r.vista or None} for r in imgs.itertuples()])
        c.execute(sa.text("INSERT INTO escenario (id_escenario, id_imagen, titulo, descripcion, dificultad, prediccion_mostrada,"
                          " retroalimentacion, puntaje_maximo, activo) VALUES (:i, :im, :t, :d, :di, :p, :r, :pm, :a)"),
                  [{"i": int(r.id_escenario), "im": int(r.id_imagen), "t": r.titulo, "d": r.descripcion, "di": int(r.dificultad),
                    "p": r.prediccion_mostrada, "r": r.retroalimentacion, "pm": int(r.puntaje_maximo), "a": bool(int(r.activo))}
                   for r in escs.itertuples()])
        for table, col in (("imagen_referencia", "id_imagen"), ("escenario", "id_escenario")):
            c.execute(sa.text(f"SELECT setval(pg_get_serial_sequence('{table}', '{col}'), (SELECT max({col}) FROM {table}))"))
        print(f"Tutor: {len(imgs)} imágenes de referencia y {len(escs)} escenarios ({int(escs.activo.sum())} activos)")


def raw_image(processed: str) -> tuple[bytes, str]:
    rel = Path(processed.replace("\\", "/").split("processed/")[1])
    for ext in (".jpg", ".pgm", ".png"):
        candidate = ROOT / "data" / "raw" / rel.with_suffix(ext)
        if candidate.exists():
            img = cv2.imread(str(candidate), cv2.IMREAD_UNCHANGED)
            ok, buf = cv2.imencode(".png", img)
            return buf.tobytes(), rel.with_suffix(".png").name
    raise FileNotFoundError(rel)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--studies", type=int, default=45)
    args = ap.parse_args()

    import app_utils as au
    from src.auth import hash_password
    from src.clinical_workflow import ensure_schema, publish_summary, require_user, submit_study
    from src.database import SessionLocal, User, get_engine, log_audit
    from src.feedback import VALID_DENSITIES, record_feedback
    from src.repository import crear_sesion_simulacion, finalizar_sesion_simulacion, listar_escenarios_activos, responder_escenario

    engine = get_engine()
    print(f"Base de datos: {engine.dialect.name} · {engine.url.render_as_string(hide_password=True)}")
    if engine.dialect.name == "postgresql":
        seed_catalog(owner_engine())
    ensure_schema()

    with SessionLocal() as db:
        if db.query(User).filter(User.email.like(f"%@{DOMAIN}")).count() and not args.force:
            sys.exit("Ya hay cuentas demo. Usa --force para sembrar otra vez.")

    creds: list[tuple[str, str, str, str]] = []

    def create(role: str, full_name: str, username: str) -> dict:
        pw = strong_password()
        with SessionLocal() as db:
            user = User(username=username, full_name=full_name, email=f"{username}@{DOMAIN}",
                        password_hash=hash_password(pw), role=role, is_active=True)
            db.add(user)
            db.flush()
            log_audit(db, user.id, "seed_demo", "user_create", str(user.id), {"role": role, "origen": "seed_demo"}, commit=False)
            db.commit()
            creds.append((role, username, full_name, pw))
            return user.to_dict()

    print("Creando cuentas…")
    superadmin = create("superadmin", "Superadministrador MammoAI", "superadmin")
    admins = [create("admin", n, f"admin.{slug(n)}") for n in ADMINS]
    doctors = [create("medico", n, f"dr.{slug(n)}") for n in DOCTORS]
    patients = [create("paciente", f"{f} {l}", f"{slug(f)}.{slug(l)}") for f, l in zip(PATIENT_FIRST, PATIENT_LAST)]
    with SessionLocal() as db:  # registro de quién creó las cuentas administradoras
        for a in admins:
            log_audit(db, uuid.UUID(superadmin["id"]), "seed_demo", "user_create", a["id"], {"role": "admin"}, commit=False)
        db.commit()

    # Estudios: mezcla de clases y fuentes del split de prueba (imágenes originales).
    test = pd.read_csv(ROOT / "data" / "splits" / "test.csv")
    test["fuente"] = test.image_path.str.contains("mini-mias").map({True: "MIAS", False: "CBIS"})
    plan = {(0, "MIAS"): 13, (1, "MIAS"): 4, (2, "MIAS"): 3, (1, "CBIS"): 12, (2, "CBIS"): 13}
    picks = pd.concat([test[(test.label == k[0]) & (test.fuente == k[1])].sample(n=v, random_state=7) for k, v in plan.items()])
    picks = picks.sample(frac=1, random_state=3).head(args.studies).reset_index(drop=True)
    labels = ("Normal", "Benigno", "Maligno")

    tiempos, resumen = [], {"pendiente": 0, "analizado": 0, "revisado": 0, "publicado": 0, "acuerdo": 0, "desacuerdo": 0}
    for i, row in picks.iterrows():
        patient = patients[i % len(patients)]
        doctor = doctors[i % len(doctors)]
        content, filename = raw_image(row.image_path)
        lat = {"L": "Izquierda", "R": "Derecha"}.get(str(row.laterality), "N/A")
        via_portal = i % 2 == 0
        submitter = patient if via_portal else doctor
        record_id = submit_study(content, filename, submitter, uuid.uuid4().hex, doctor_id=doctor["id"],
                                 owner_id=None if via_portal else patient["id"])
        stage = i % 9  # 0 = queda pendiente; 1-2 = analizado sin revisar; 3-4 = revisado; resto publicado
        if stage == 0:
            resumen["pendiente"] += 1
            continue
        t0 = time.perf_counter()
        analysis = au.perform_analysis(content, filename, lat, RNG.randint(40, 74), record_id, doctor)
        tiempos.append(time.perf_counter() - t0)
        resumen["analizado"] += 1
        if stage in (1, 2):
            continue
        truth = labels[int(row.label)]
        density = VALID_DENSITIES[int(row.density)] if int(row.density) in range(4) else None
        agree = analysis["result"]["prediction_label"] == truth
        resumen["acuerdo" if agree else "desacuerdo"] += 1
        with SessionLocal() as db:
            reviewer = require_user(db, doctor, ("medico",))
            record_feedback(db, record_id, reviewer, truth, density, BIRADS_REVISADO[truth],
                            "Lectura de prueba con la etiqueta verificada del conjunto público "
                            f"({'Mini-MIAS' if row.fuente == 'MIAS' else 'CBIS-DDSM'}).")
        resumen["revisado"] += 1
        if stage in (3, 4):
            continue
        publish_summary(doctor, record_id, *SUMMARIES[truth])
        resumen["publicado"] += 1
        print(f"  estudio #{record_id}: IA {analysis['result']['prediction_label']:<8} revisión {truth:<8} "
              f"{'✓' if agree else '✗'} · {tiempos[-1]:.1f} s")

    # Tutor: sesiones de práctica de los médicos.
    print("Sesiones del tutor…")
    respuestas = 0
    for doctor in doctors:
        for _ in range(RNG.randint(1, 2)):
            sid = crear_sesion_simulacion(doctor)
            for esc in listar_escenarios_activos(limit=RNG.randint(5, 8)):
                ia = esc["prediccion_mostrada"]
                # Médico de prueba: acierta ~80 % y a veces sigue a la IA.
                with SessionLocal() as db:
                    real = db.execute(sa.text("SELECT etiqueta_real FROM imagen_referencia ir JOIN escenario e ON e.id_imagen = ir.id_imagen"
                                              " WHERE e.id_escenario = :i"), {"i": esc["id_escenario"]}).scalar()
                r = RNG.random()
                decision = real if r < 0.8 else ia if r < 0.92 else ("normal" if real == "sospechosa" else "sospechosa")
                responder_escenario(id_sesion=sid, id_escenario=esc["id_escenario"], decision_usuario=decision,
                                    justificacion="Práctica de lectura crítica (cuenta de prueba).",
                                    tiempo_respuesta_s=RNG.randint(8, 75))
                respuestas += 1
            finalizar_sesion_simulacion(sid)

    CRED_FILE.write_text(
        "# Credenciales de prueba de MammoAI (LOCAL, no subir a git)\n\n"
        "Cuentas ficticias creadas por `scripts/seed_demo.py`. Cambia estas contraseñas antes de mostrar la app fuera "
        "del equipo y no las compartas por chat.\n\n| Rol | Usuario | Nombre | Contraseña |\n|---|---|---|---|\n"
        + "\n".join(f"| {r} | `{u}` | {n} | `{p}` |" for r, u, n, p in creds)
        + "\n\nBase de datos PostgreSQL: ver `config/postgres.local.txt`.\n", encoding="utf-8")
    import numpy as np
    print(f"Listo: {len(creds)} cuentas · estudios {resumen} · respuestas tutor {respuestas}")
    if tiempos:
        print(f"Tiempo de análisis: mediana {np.median(tiempos):.1f} s · máximo {max(tiempos):.1f} s")
    print(f"Credenciales en {CRED_FILE}")


if __name__ == "__main__":
    main()
