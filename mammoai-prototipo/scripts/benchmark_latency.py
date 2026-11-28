"""Mide el tiempo de respuesta del análisis por etapas (requisito 4.1: < 10 s).

Solo hace inferencia (no entrena). Recorre N imágenes del test y reporta, por
etapa, la mediana y el p95 en ms. El resultado se guarda en
outputs/evaluation/latencia_analisis.json como evidencia del requisito.

Uso:
    python scripts/benchmark_latency.py --n 20
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--csv", default="data/splits/test.csv")
    args = ap.parse_args()

    import app_utils as au
    from src.gradcam import GradCAMVisualizer
    from src.report_generator import ReportGenerator
    from src.serving import decide, get_state, input_tensor, predict
    from src.config import Config
    from src.viewer import blend_cam, decode_upload, window_image

    t = time.perf_counter()
    state = get_state()
    load_ms = (time.perf_counter() - t) * 1000
    desc, model = state["descriptor"], state["model"]

    df = pd.read_csv(ROOT / args.csv).sample(n=args.n, random_state=0)
    stages: dict[str, list[float]] = {k: [] for k in
        ("decodificar", "inferencia_tta", "gradcam", "imagenes", "reporte_datos", "pdf", "total_sin_pdf", "total_con_pdf")}
    tmp = Path(tempfile.mkdtemp())
    for i, row in enumerate(df.itertuples()):
        path = Path(row.image_path)
        if not path.is_absolute():
            path = ROOT / "data" / Path(row.image_path).as_posix().split("data/", 1)[-1] if "data/" in Path(row.image_path).as_posix() else ROOT / path
        content = path.read_bytes()
        t0 = time.perf_counter()
        viewer = decode_upload(content, path.name)
        original = window_image(viewer)
        t1 = time.perf_counter()
        tensor = input_tensor(path, desc).to(state["device"])
        probs, dens = predict(model, tensor, desc)
        pred = decide(probs, desc)
        if state["device"].type == "cuda":
            torch.cuda.synchronize()
        t2 = time.perf_counter()
        vis = GradCAMVisualizer(model, config=Config())
        cam = vis.generate_from_tensor(tensor, pred, original.shape[:2])
        vis.remove_hooks()
        t3 = time.perf_counter()
        overlay = blend_cam(original, cam, 0.4)
        ov = au.save_rgb_image(tmp / f"{i}_overlay.png", overlay)
        np.save(tmp / f"{i}_cam.npy", cam, allow_pickle=False)
        orig = au.save_rgb_image(tmp / f"{i}_preview.png", original)
        t4 = time.perf_counter()
        probs_d = dict(zip(["Normal", "Benigno", "Maligno"], map(float, probs)))
        gen = ReportGenerator()
        report = gen.generate_report(prediction=pred, confidence=float(probs[pred]), density=int(dens.argmax()),
                                     risk_score=0.0, heatmap_path=ov, original_image_path=orig, overlay_path=ov,
                                     class_probabilities=probs_d)
        t5 = time.perf_counter()
        gen.generate_pdf_bytes(report)
        t6 = time.perf_counter()
        for k, v in zip(stages, (t1 - t0, t2 - t1, t3 - t2, t4 - t3, t5 - t4, t6 - t5, t5 - t0, t6 - t0)):
            stages[k].append(v * 1000)
    resumen = {k: {"mediana_ms": round(float(np.median(v)), 1), "p95_ms": round(float(np.percentile(v, 95)), 1),
                   "max_ms": round(float(np.max(v)), 1)} for k, v in stages.items()}
    out = {
        "requisito": "4.1 tiempo desde el envío hasta el resultado < 10 s",
        "condiciones": {"gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU",
                        "cpu": platform.processor(), "modelo": desc["name"], "tta": bool(desc.get("tta")),
                        "imagenes": args.n, "fuente": args.csv, "carga_modelo_ms_una_vez": round(load_ms, 1)},
        "etapas": resumen,
        "cumple_10s_p95": resumen["total_sin_pdf"]["p95_ms"] < 10000,
        "nota": "El PDF se genera bajo demanda (botón o API), fuera del tiempo de respuesta del análisis.",
    }
    dest = ROOT / "outputs/evaluation/latencia_analisis.json"
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
