# ============================================================
# MammoAI - Construcción de escenarios del tutor de IA
# ============================================================
# Calcula las predicciones del modelo ACTIVO (el que sirve la app) sobre
# la partición de VALIDACIÓN y crea los escenarios de práctica (tabla
# `escenario`):
#   - Casos donde la IA ACIERTA (dificultad 1-2 según confianza).
#   - Casos donde la IA SE EQUIVOCA (dificultad 3): el tutor muestra
#     al usuario que no debe seguir ciegamente a la IA.
#
# Por qué validación y no prueba:
#   La partición de prueba se reserva para medir el rendimiento final del
#   modelo. Mostrar sus imágenes a los usuarios las "expone": quien practicó
#   con ellas ya no es un evaluador independiente. La validación ya se usa
#   para ajustar umbrales, así que mostrarla no contamina la medición final.
#
# La sugerencia del tutor es BINARIA (normal / sospechosa = benigno o
# maligno), con la misma regla, preprocesamiento y TTA que la app. El
# porcentaje de aciertos de esta tarea binaria NO es la exactitud del
# clasificador de 3 clases.
#
# Los escenarios anteriores no se borran (puede haber respuestas
# registradas): se desactivan.
#
# Uso:
#   .venv/Scripts/python.exe scripts/build_tutor_scenarios.py
# ============================================================
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch.utils.data import DataLoader

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select, update

from src.config import get_config
from src.database import SessionLocal
from src.dataset import MammographyDataset, get_val_transforms
from src.repository import (
    ConjuntoDatos,
    Escenario,
    ImagenReferencia,
    etiqueta_a_binaria,
    init_repo_schema,
    lateralidad_a_repo,
    ruta_relativa,
)
from src.serving import _load, decide, descriptor

N_CORRECTAS = 30          # total de casos donde la IA acierta
N_ERRORES = 30            # total de casos donde la IA se equivoca
BATCH = 4
SPLIT_CSV = "val.csv"
PARTICION = "validacion"

RETRO = {
    "ia_correcta": (
        "La IA acertó en este caso ({pred}). Si tu decisión coincide, "
        "has corroborado su lectura. Recuerda que la IA falla en parte de "
        "los casos reales: tu criterio sigue siendo indispensable."
    ),
    "ia_falla": (
        "La IA SE EQUIVOCÓ aquí: sugirió {pred} pero la etiqueta real del "
        "conjunto de datos es {real}. Este es un caso donde seguir a la IA "
        "habría llevado a una lectura incorrecta: confía en tu propio análisis."
    ),
}


def _conjunto_de(ruta: str) -> str:
    return "CBIS-DDSM" if "cbis-ddsm" in ruta.lower() else "MIAS"


@torch.no_grad()
def _predicciones(cfg, model, desc, device) -> list[dict]:
    """Inferencia sobre la partición de validación con la regla de la app."""
    csv_path = cfg.get_path("data_splits") / SPLIT_CSV
    df = pd.read_csv(csv_path)
    ds = MammographyDataset(csv_path=csv_path, transform=get_val_transforms(cfg))
    loader = DataLoader(ds, batch_size=BATCH, shuffle=False, num_workers=0)

    resultados: list[dict] = []
    t0 = time.time()
    fila = 0
    for i, batch in enumerate(loader):
        x = batch["image"].to(device)
        probs = model(x)["classification"].softmax(1)
        if desc.get("tta"):
            probs = (probs + model(torch.flip(x, dims=[3]))["classification"].softmax(1)) / 2.0
        probs = probs.cpu().numpy()
        for p in probs:
            row = df.iloc[fila]
            pred_cls = decide(p, desc)
            etiqueta = etiqueta_a_binaria(int(row["label"]))
            pred_bin = "normal" if pred_cls == 0 else "sospechosa"
            resultados.append({
                "ruta": str(Path(row["image_path"]).resolve()),
                "label": int(row["label"]),
                "etiqueta_real": etiqueta,
                "pred_cls": pred_cls,
                "pred_bin": pred_bin,
                "conf": round(float(p[pred_cls]), 4),
                "lat": row.get("laterality"),
                "correcta": pred_bin == etiqueta,
            })
            fila += 1
        if i % 25 == 0:
            print(f"  inferencia {fila}/{len(df)} ({time.time() - t0:.0f}s)", flush=True)
    return resultados


def _seleccionar(resultados: list[dict]) -> list[dict]:
    correctas = [r for r in resultados if r["correcta"]]
    fallas = [r for r in resultados if not r["correcta"]]

    def balancear(filas: list[dict], n: int) -> list[dict]:
        norm = [r for r in filas if r["etiqueta_real"] == "normal"]
        sosp = [r for r in filas if r["etiqueta_real"] == "sospechosa"]
        mitad = n // 2
        elegidas = norm[:mitad] + sosp[:mitad]
        sobrantes = [r for r in filas if r not in elegidas]
        elegidas += sobrantes[: n - len(elegidas)]
        return elegidas

    elegidas = balancear(correctas, N_CORRECTAS) + balancear(fallas, N_ERRORES)
    for r in elegidas:
        if r["correcta"]:
            r["dificultad"] = 1 if r["conf"] >= 0.80 else 2
        else:
            r["dificultad"] = 3
    return elegidas


def main() -> None:
    init_repo_schema()
    cfg = get_config()
    desc = descriptor()
    size = int(desc["input_size"])
    cfg.preprocessing_cfg["resize"] = [size, size]
    device = torch.device(cfg.device if torch.cuda.is_available() else "cpu")
    print(f"Dispositivo: {device} | modelo activo: {desc['name']} ({size}px, TTA={bool(desc.get('tta'))})", flush=True)

    model = _load(desc, device)
    resultados = _predicciones(cfg, model, desc, device)
    n_correctas = sum(1 for r in resultados if r["correcta"])
    print(
        f"Tarea BINARIA normal/sospechosa sobre validación: {n_correctas}/{len(resultados)} "
        f"({n_correctas / max(len(resultados), 1):.1%}). No es la exactitud del clasificador de 3 clases.",
        flush=True,
    )

    pd.DataFrame(resultados).to_csv(PROJECT_ROOT / "data" / "tutor_predictions_val.csv", index=False)

    elegidas = _seleccionar(resultados)
    print(f"Escenarios a crear: {len(elegidas)}", flush=True)

    with SessionLocal() as db:
        desactivados = db.execute(
            update(Escenario).where(Escenario.activo.is_(True)).values(activo=False)
        ).rowcount
        conjuntos = {c.nombre: c for c in db.execute(select(ConjuntoDatos)).scalars().all()}
        nuevos = 0
        por_dificultad = {1: 0, 2: 0, 3: 0}
        for i, r in enumerate(elegidas, start=1):
            rel = ruta_relativa(r["ruta"])[:300]
            imagen = db.execute(
                select(ImagenReferencia).where(ImagenReferencia.ruta_archivo == rel)
            ).scalars().first()
            if imagen is None:
                conjunto = conjuntos.get(_conjunto_de(r["ruta"]))
                if conjunto is None:
                    continue
                imagen = ImagenReferencia(
                    id_conjunto=conjunto.id_conjunto,
                    ruta_archivo=rel,
                    etiqueta_real=r["etiqueta_real"],
                    particion=PARTICION,
                    lateralidad=lateralidad_a_repo(r["lat"]),
                    vista=None,
                )
                db.add(imagen)
                db.flush()
                nuevos += 1
            if imagen.particion == "prueba":
                raise RuntimeError(f"La imagen {rel} figura en la partición de prueba; el tutor no debe usarla.")
            if not r["correcta"]:
                retro = RETRO["ia_falla"].format(pred=r["pred_bin"], real=r["etiqueta_real"])
            else:
                retro = RETRO["ia_correcta"].format(pred=r["pred_bin"])
            db.add(
                Escenario(
                    id_imagen=imagen.id_imagen,
                    titulo=f"Caso {i:02d} · nivel {r['dificultad']}",
                    descripcion=(
                        "Mamografía de referencia del conjunto público de datos "
                        "(partición de validación). Obsérvala con detalle e indica "
                        "si la consideras NORMAL o SOSPECHOSA. Justifica brevemente "
                        "tu decisión; luego verás la lectura de la IA y la etiqueta real."
                    ),
                    dificultad=r["dificultad"],
                    prediccion_mostrada=r["pred_bin"],
                    retroalimentacion=retro,
                    puntaje_maximo=10,
                    activo=True,
                )
            )
            por_dificultad[r["dificultad"]] += 1
        db.commit()

    print(f"Escenarios anteriores desactivados: {desactivados}")
    print(f"Imagenes de referencia nuevas: {nuevos}")
    print(f"Escenarios creados por dificultad: {por_dificultad}")
    print("Tutor listo: ejecuta la app web y abre la página Tutor IA.")


if __name__ == "__main__":
    main()
