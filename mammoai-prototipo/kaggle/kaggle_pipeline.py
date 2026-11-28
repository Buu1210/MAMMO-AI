"""
MammoAI · Pipeline de reentrenamiento v2 para Kaggle.

Se usa desde el notebook ``kaggle/mammoai_kaggle_v2.ipynb``. Cada función
es una etapa; el notebook las llama en orden y se puede reanudar.

Etapas:
  1. ``preparar_proyecto``   copia el código a /kaggle/working/mammoai.
  2. ``preparar_rsna``       elige estudios RSNA (normal / benigno / maligno)
                             y los preprocesa con el MISMO pipeline de la app
                             (``src.preprocessing.preprocess_image``).
  3. ``construir_splits_v2`` splits originales CBIS/Mini-MIAS SIN CAMBIOS
                             + RSNA dividido por paciente (70/15/15).
                             Así el test original sigue siendo comparable.
  4. ``entrenar``            ``python main.py train`` en un proceso nuevo
                             (con tope de horas y reanudación).
  5. ``evaluar``             umbrales solo con validación, métricas en el
                             test v2 y en el test ORIGINAL, sesgo de fuente
                             y veredicto de aceptación.
  6. ``empaquetar``          zip con lo que hay que traer al equipo local.

Reglas: nunca toca ``best_model_1024_scratch.pth`` y la regla de decisión
es la oficial ``argmax_c (p_c / umbral_c)`` (``Evaluator._apply_thresholds``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------- #
#  Rutas por defecto en Kaggle
# --------------------------------------------------------------------------- #
INPUT = Path("/kaggle/input")
WORK = Path("/kaggle/working/mammoai")
RSNA_DIR = INPUT / "rsna-breast-cancer-detection"
CONFIG_V2 = "config/config.train_1024_v2.yaml"

# Línea base: modelo desplegado (best_model_1024_scratch.pth) en el test original.
BASELINE = {"sens_maligno": 0.8565, "spec_maligno": 0.6392, "auc_maligno": 0.8482,
            "mias_anormales_pred_normal": "19/22", "mias_auc": 0.62}
META_SENS = 0.85
MIAS_AUC_MIN = 0.75
CLASSES = ["Normal", "Benigno", "Maligno"]


# --------------------------------------------------------------------------- #
#  1. Proyecto
# --------------------------------------------------------------------------- #
def _es_rsna(d: Path) -> bool:
    return "rsna" in d.name.lower() or (d / "train_images").is_dir()


def rsna_dir(raiz: Path = INPUT) -> Path:
    """Carpeta de la competición RSNA (la que tiene train.csv y train_images/), donde sea que Kaggle la monte."""
    candidatos = [RSNA_DIR, raiz / "competitions" / RSNA_DIR.name]
    candidatos += [p.parent for p in raiz.glob("*/train_images")] + [p.parent for p in raiz.glob("*/*/train_images")]
    for c in candidatos:
        if (c / "train.csv").is_file() and (c / "train_images").is_dir():
            return c
    raise FileNotFoundError("No encuentro la competición RSNA en /kaggle/input. "
                            "¿Aceptaste sus reglas y la agregaste como input?")


def buscar(patron: str, raiz: Path = INPUT) -> List[Path]:
    """``rglob`` en los inputs, sin recorrer RSNA (54 000 archivos)."""
    hallados: List[Path] = []
    if not raiz.exists():
        return hallados
    for d in sorted(raiz.iterdir()):
        if not d.is_dir() or _es_rsna(d):
            continue
        if d.name == "competitions":
            continue
        hallados += [p for p in sorted(d.rglob(patron))
                     if not any(_es_rsna(raiz / rel) for rel in list(p.relative_to(raiz).parents)[:-1])]
    return hallados


def encontrar(nombre: str, raiz: Path = INPUT) -> Path:
    """Primer directorio llamado ``nombre`` en los inputs (los zips de Kaggle anidan carpetas)."""
    for p in buscar(nombre, raiz):
        if p.is_dir():
            return p
    raise FileNotFoundError(f"No se encontró '{nombre}' en {raiz}. ¿Agregaste el dataset como input?")


def preparar_proyecto(codigo: Optional[Path] = None, work: Path = WORK) -> Path:
    """Copia el código (src, config, scripts, main.py) al directorio de trabajo."""
    codigo = codigo or encontrar("src").parent
    work.mkdir(parents=True, exist_ok=True)
    for item in ("src", "config", "scripts", "kaggle", "main.py", "requirements.txt"):
        origen = codigo / item
        if not origen.exists():
            continue
        destino = work / item
        if origen.is_dir():
            shutil.copytree(origen, destino, dirs_exist_ok=True)
        else:
            shutil.copy2(origen, destino)
    for sub in ("models", "outputs/evaluation", "data/splits_v2", "logs"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    if str(work) not in sys.path:
        sys.path.insert(0, str(work))
    os.chdir(work)
    print(f"Proyecto listo en {work}")
    return work


def cargar_config(work: Path = WORK):
    """Instancia la Config v2. Debe ser la PRIMERA Config del kernel (es un singleton)."""
    from src.config import Config
    cfg = Config(str(work / CONFIG_V2))
    if Path(cfg._config_path).name != Path(CONFIG_V2).name:
        raise RuntimeError("La Config ya estaba cargada con otro archivo: reinicia el kernel y vuelve a correr.")
    return cfg


# --------------------------------------------------------------------------- #
#  2. RSNA
# --------------------------------------------------------------------------- #
def seleccionar_rsna(csv: Path, n_normal: int = 1200, n_benigno: int = 600, n_maligno: int = 900,
                     seed: int = 42) -> pd.DataFrame:
    """
    Elige imágenes RSNA de las tres clases, para que la fuente no delate la clase.

    * Maligno: ``cancer == 1``.
    * Benigno: ``cancer == 0`` y ``biopsy == 1`` (biopsiado, no canceroso).
    * Normal:  ``cancer == 0`` y ``biopsy == 0``.

    Se elige por paciente (todas las vistas del paciente o ninguna) hasta
    llegar aproximadamente al número de imágenes pedido.
    """
    df = pd.read_csv(csv)
    df["label"] = np.select(
        [df["cancer"] == 1, (df["cancer"] == 0) & (df["biopsy"] == 1)], [2, 1], default=0
    )
    rng = np.random.default_rng(seed)
    elegidas = []
    for label, n in ((2, n_maligno), (1, n_benigno), (0, n_normal)):
        sub = df[df["label"] == label]
        pacientes = sub["patient_id"].unique()
        rng.shuffle(pacientes)
        total = 0
        for pid in pacientes:
            filas = sub[sub["patient_id"] == pid]
            elegidas.append(filas)
            total += len(filas)
            if total >= n:
                break
    out = pd.concat(elegidas, ignore_index=True)
    # Un paciente no puede quedar con dos etiquetas de paciente distintas en clases distintas:
    # se conserva todo, pero el split se hace por paciente más abajo.
    out["density"] = out["density"].map({"A": 0, "B": 1, "C": 2, "D": 3}).fillna(-1).astype(int)
    out["laterality"] = out["laterality"].astype(str)
    out["patient_id"] = "RSNA_" + out["patient_id"].astype(str)
    base = Path(csv).parent
    out["dicom"] = [str(base / "train_images" / str(p).replace("RSNA_", "") / f"{i}.dcm")
                    for p, i in zip(out["patient_id"], out["image_id"])]
    print("RSNA elegido por clase:", out["label"].value_counts().sort_index().to_dict(),
          "| pacientes:", out["patient_id"].nunique())
    return out


def _procesar_una(args) -> Optional[str]:
    dicom, destino, config_path = args
    destino = Path(destino)
    if destino.exists():
        return str(destino)
    try:
        import cv2
        import yaml
        from src.preprocessing import dicom_to_png, normalize_image
        # Los mismos pasos que src.preprocessing.preprocess_image (y que la app),
        # leyendo el preprocesamiento de la config v2 sin depender del singleton Config.
        pp = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))["preprocessing"]
        img = normalize_image(
            image=dicom_to_png(dicom),
            target_size=tuple(pp["resize"]),
            apply_clahe_flag=pp.get("apply_clahe", True),
            clahe_clip=pp.get("clahe_clip_limit", 2.0),
            clahe_grid=tuple(pp.get("clahe_tile_grid", [8, 8])),
        )
        destino.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(destino), cv2.cvtColor((img * 255).clip(0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR))
        return str(destino)
    except Exception as exc:  # una imagen dañada no detiene el lote
        print(f"  omitida {dicom}: {exc}")
        return None


def preparar_rsna(seleccion: pd.DataFrame, salida: Path, work: Path = WORK, workers: int = 4) -> pd.DataFrame:
    """Convierte los DICOM elegidos a PNG 1024 (CLAHE incluido). Reanudable: salta los ya hechos."""
    salida.mkdir(parents=True, exist_ok=True)
    config_path = str(work / CONFIG_V2)
    tareas = [(d, str(salida / f"{pid}_{iid}.png"), config_path)
              for d, pid, iid in zip(seleccion["dicom"], seleccion["patient_id"], seleccion["image_id"])]
    rutas: List[Optional[str]] = [None] * len(tareas)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futuros = {ex.submit(_procesar_una, t): k for k, t in enumerate(tareas)}
        for n, fut in enumerate(as_completed(futuros), 1):
            rutas[futuros[fut]] = fut.result()
            if n % 200 == 0:
                print(f"  {n}/{len(tareas)} imágenes RSNA")
    out = seleccion.copy()
    out["image_path"] = rutas
    out = out.dropna(subset=["image_path"])
    print(f"RSNA preprocesado: {len(out)}/{len(seleccion)} imágenes en {salida}")
    return out


# --------------------------------------------------------------------------- #
#  3. Splits v2
# --------------------------------------------------------------------------- #
def reescribir_rutas(csv: Path, processed_root: Path) -> pd.DataFrame:
    """Cambia las rutas F:\\...\\processed\\... de los splits originales al dataset de Kaggle."""
    df = pd.read_csv(csv)

    def nueva(p: str) -> str:
        rel = str(p).replace("\\", "/").split("processed/", 1)[-1]  # absoluta o relativa
        return str(processed_root / rel)

    df["image_path"] = df["image_path"].map(nueva)
    df["fuente"] = np.where(df["image_path"].str.contains("mini-mias", case=False), "MIAS", "CBIS")
    return df


def dividir_por_paciente(df: pd.DataFrame, seed: int = 42, ratios=(0.70, 0.15, 0.15)) -> Dict[str, pd.DataFrame]:
    """Divide por paciente, estratificando por la clase más grave del paciente."""
    from sklearn.model_selection import train_test_split
    pac = df.groupby("patient_id", as_index=False)["label"].max()
    tr, resto = train_test_split(pac, train_size=ratios[0], stratify=pac["label"], random_state=seed)
    va, te = train_test_split(resto, test_size=ratios[2] / (ratios[1] + ratios[2]),
                              stratify=resto["label"], random_state=seed)
    return {n: df[df["patient_id"].isin(p["patient_id"])] for n, p in (("train", tr), ("val", va), ("test", te))}


def construir_splits_v2(splits_orig: Path, processed_root: Path, rsna: pd.DataFrame,
                        salida: Path = WORK / "data/splits_v2", seed: int = 42) -> Dict[str, pd.DataFrame]:
    """
    CBIS/Mini-MIAS quedan EXACTAMENTE en el split original (sin fuga hacia
    el test original). RSNA se divide por paciente y se agrega a cada split.
    """
    salida.mkdir(parents=True, exist_ok=True)
    rsna = rsna.assign(fuente="RSNA")
    partes = dividir_por_paciente(rsna, seed=seed)
    cols = ["image_path", "label", "density", "patient_id", "laterality", "fuente"]
    res = {}
    for nombre in ("train", "val", "test"):
        orig = reescribir_rutas(splits_orig / f"{nombre}.csv", processed_root)
        faltan = (~orig["image_path"].map(lambda p: Path(p).exists())).sum()
        if faltan:
            raise FileNotFoundError(f"{faltan} imágenes de {nombre}.csv no están en {processed_root}")
        df = pd.concat([orig[cols], partes[nombre][cols]], ignore_index=True)
        df.to_csv(salida / f"{nombre}.csv", index=False)
        orig[cols].to_csv(salida / f"{nombre}_original.csv", index=False)
        res[nombre] = df
        print(f"{nombre}: {len(df)} imágenes ·", df.groupby(["fuente", "label"]).size().to_dict())
    pac = [set(res[n]["patient_id"]) for n in ("train", "val", "test")]
    assert not (pac[0] & pac[1] or pac[0] & pac[2] or pac[1] & pac[2]), "Hay pacientes en más de un split"
    return res


def restaurar_sesion_anterior(work: Path = WORK, rsna_png: Path = Path("/kaggle/working/rsna_png")) -> Optional[Path]:
    """
    Si agregaste como input la salida de una versión anterior de este
    notebook, copia su progreso (checkpoints, splits, PNG de RSNA) y
    devuelve el checkpoint ``_last`` para reanudar. Si no hay, devuelve None.
    """
    lasts = buscar("best_model_1024_v2_last.pth")
    if not lasts:
        print("No hay sesión anterior como input: se empieza desde cero.")
        return None
    previo = lasts[-1].parent.parent  # .../mammoai
    for patron in ("models/best_model_1024_v2*.pth", "data/splits_v2/*.csv", "outputs/training_history.*"):
        for f in previo.glob(patron):
            destino = work / f.relative_to(previo)
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, destino)
    png_previos = [p for p in buscar("rsna_png") if p.is_dir()]
    if png_previos and not rsna_png.exists():
        shutil.copytree(png_previos[0], rsna_png)
        # Los CSV apuntan a /kaggle/working/rsna_png: misma ruta, nada que reescribir.
    print(f"Sesión anterior restaurada desde {previo}")
    return work / "models" / "best_model_1024_v2_last.pth"


# --------------------------------------------------------------------------- #
#  4. Entrenamiento
# --------------------------------------------------------------------------- #
def entrenar(work: Path = WORK, reanudar_desde: Optional[Path] = None) -> int:
    """Entrena en un proceso nuevo (la Config es un singleton). Devuelve el código de salida."""
    cmd = [sys.executable, "main.py", "train", "--config", CONFIG_V2]
    if reanudar_desde:
        cmd += ["--resume", str(reanudar_desde)]
    print("Ejecutando:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=work)
    last = work / "models" / "best_model_1024_v2_last.pth"
    if last.exists():
        import torch
        meta = torch.load(last, map_location="cpu", weights_only=False).get("metrics", {})
        print(f"Progreso: fase {meta.get('phase_index', 0) + 1}, época {meta.get('epoch_in_phase')} "
              f"| mejor AUC maligno en validación: {meta.get('best_monitor')}")
    swa = work / "models" / "best_model_1024_v2_swa.pth"
    print("Entrenamiento COMPLETO (SWA listo)." if swa.exists() else
          "Entrenamiento PAUSADO o sin SWA: vuelve a correr con reanudar_desde=<..._last.pth>.")
    return proc.returncode


# --------------------------------------------------------------------------- #
#  5. Evaluación y veredicto
# --------------------------------------------------------------------------- #
def _probs(model, csv: Path, cfg, device, tta: bool = True) -> np.ndarray:
    import torch
    from torch.utils.data import DataLoader
    from src.dataset import MammographyDataset, get_val_transforms
    ds = MammographyDataset(csv_path=csv, transform=get_val_transforms(cfg))
    out = []
    with torch.no_grad():
        for b in DataLoader(ds, batch_size=8, shuffle=False, num_workers=2):
            x = b["image"].to(device)
            p = model(x)["classification"].softmax(1)
            if tta:
                p = (p + model(torch.flip(x, dims=[3]))["classification"].softmax(1)) / 2
            out.append(p.cpu().numpy())
    return np.vstack(out)


def _umbrales(probs: np.ndarray, y: np.ndarray) -> Dict[str, float]:
    """Normal/Benigno por Youden; Maligno = mayor umbral con sensibilidad >= 85 % en validación."""
    from sklearn.metrics import roc_curve
    thr = {}
    for i in (0, 1):
        fpr, tpr, t = roc_curve((y == i).astype(int), probs[:, i])
        thr[CLASSES[i]] = float(t[int(np.argmax(tpr - fpr))])
    mejor = 0.05
    for t in np.round(np.arange(0.05, 0.96, 0.01), 2):
        if _metricas(probs, y, {**thr, "Maligno": float(t)})["sensitivity_maligno"] >= META_SENS:
            mejor = float(t)
    thr["Maligno"] = mejor
    return thr


def _metricas(probs: np.ndarray, y: np.ndarray, thr: Dict[str, float]) -> Dict:
    from sklearn.metrics import roc_auc_score
    from src.evaluate import Evaluator
    pred = Evaluator._apply_thresholds(probs, thr, CLASSES)
    pos, neg = y == 2, y != 2
    cm = np.zeros((3, 3), dtype=int)
    for a, b in zip(y, pred):
        cm[a, b] += 1
    return {
        "sensitivity_maligno": float(((pred == 2) & pos).sum() / max(pos.sum(), 1)),
        "specificity_maligno": float(((pred != 2) & neg).sum() / max(neg.sum(), 1)),
        "auc_maligno": float(roc_auc_score(pos.astype(int), probs[:, 2])) if 0 < pos.sum() < len(y) else None,
        "accuracy": float((pred == y).mean()),
        "confusion_matrix": cm.tolist(),
        "pred": pred,
    }


def _sesgo_mias(probs: np.ndarray, df: pd.DataFrame, pred: np.ndarray) -> Dict:
    from sklearn.metrics import roc_auc_score
    m = (df["fuente"] == "MIAS").to_numpy()
    y = df["label"].to_numpy()[m]
    abn = y > 0
    return {
        "mias_anormales_pred_normal": f"{int((pred[m][abn] == 0).sum())}/{int(abn.sum())}",
        "mias_auc": float(roc_auc_score((y == 0).astype(int), probs[m][:, 0])) if 0 < (y == 0).sum() < len(y) else None,
    }


def evaluar(work: Path = WORK, candidatos: Optional[List[str]] = None) -> Dict:
    """
    Evalúa cada checkpoint candidato con la regla oficial y TTA.

    Escribe ``outputs/evaluation/metrics_<modelo>.json`` en el formato que
    usa ``scripts/build_serving_manifest.py`` (métricas sobre el test
    ORIGINAL) y ``outputs/evaluation/veredicto_v2.json``.
    """
    import torch
    from src.model import get_model, load_checkpoint
    cfg = cargar_config(work)
    device = cfg.device
    sp = work / "data/splits_v2"
    val = pd.read_csv(sp / "val.csv")
    test = pd.read_csv(sp / "test.csv")
    test_orig = pd.read_csv(sp / "test_original.csv")
    candidatos = candidatos or [n for n in ("best_model_1024_v2.pth", "best_model_1024_v2_swa.pth")
                                if (work / "models" / n).exists()]
    if not candidatos:
        raise FileNotFoundError("No hay checkpoints v2 en models/. ¿Terminó el entrenamiento?")

    veredicto = {"linea_base": BASELINE, "modelos": {}}
    for nombre in candidatos:
        model = get_model(cfg)
        load_checkpoint(work / "models" / nombre, model=model, device=device)
        model.to(device).eval()
        pv = _probs(model, sp / "val.csv", cfg, device)
        thr = _umbrales(pv, val["label"].to_numpy())
        mv = _metricas(pv, val["label"].to_numpy(), thr)
        pt = _probs(model, sp / "test.csv", cfg, device)
        mt = _metricas(pt, test["label"].to_numpy(), thr)
        po = _probs(model, sp / "test_original.csv", cfg, device)
        mo = _metricas(po, test_orig["label"].to_numpy(), thr)
        sesgo = _sesgo_mias(po, test_orig, mo["pred"])
        criterios = {
            "sens_val_>=85": mv["sensitivity_maligno"] >= META_SENS,
            "sens_test_v2_>=85": mt["sensitivity_maligno"] >= META_SENS,
            "sens_test_original_>=85": mo["sensitivity_maligno"] >= META_SENS,
            "spec_test_original_>_linea_base": mo["specificity_maligno"] > BASELINE["spec_maligno"],
            "mias_auc_>=0.75": (sesgo["mias_auc"] or 0) >= MIAS_AUC_MIN,
        }
        r = {"umbrales": thr,
             "val": {k: v for k, v in mv.items() if k != "pred"},
             "test_v2": {k: v for k, v in mt.items() if k != "pred"},
             "test_original": {k: v for k, v in mo.items() if k != "pred"},
             "sesgo_mini_mias_test_original": sesgo,
             "criterios": criterios, "aceptado": all(criterios.values())}
        veredicto["modelos"][nombre] = r
        # Formato compatible con metrics.json / build_serving_manifest.py (test original)
        (work / "outputs/evaluation" / f"metrics_{Path(nombre).stem}.json").write_text(json.dumps({
            "model_path": nombre, "csv_path": "data/splits/test.csv", "tta": True,
            "thresholds": thr, "sensitivity_maligno": mo["sensitivity_maligno"],
            "specificity_maligno": mo["specificity_maligno"], "auc_maligno": mo["auc_maligno"],
            "accuracy": mo["accuracy"], "confusion_matrix": mo["confusion_matrix"],
            "n_samples": int(len(test_orig)), "umbral_maligno_objetivo_sens": META_SENS,
            "val_sens_maligno_umbral": mv["sensitivity_maligno"],
            "val_spec_maligno_umbral": mv["specificity_maligno"],
        }, indent=2), encoding="utf-8")
        print(f"\n== {nombre} ==\n umbrales {thr}"
              f"\n val:  sens {mv['sensitivity_maligno']:.3f} spec {mv['specificity_maligno']:.3f}"
              f"\n test v2:  sens {mt['sensitivity_maligno']:.3f} spec {mt['specificity_maligno']:.3f} AUC {mt['auc_maligno']}"
              f"\n test original: sens {mo['sensitivity_maligno']:.3f} spec {mo['specificity_maligno']:.3f} "
              f"AUC {mo['auc_maligno']} (línea base 0.857 / 0.639 / 0.848)"
              f"\n Mini-MIAS anormales predichos Normal {sesgo['mias_anormales_pred_normal']} (antes 19/22), "
              f"AUC dentro de Mini-MIAS {sesgo['mias_auc']} (antes 0.62)"
              f"\n criterios {criterios}\n => {'ACEPTADO' if r['aceptado'] else 'NO ACEPTADO: el modelo desplegado se queda'}")
        del model
        torch.cuda.empty_cache()

    (work / "outputs/evaluation/veredicto_v2.json").write_text(json.dumps(veredicto, indent=2), encoding="utf-8")
    return veredicto


# --------------------------------------------------------------------------- #
#  6. Entrega
# --------------------------------------------------------------------------- #
def empaquetar(work: Path = WORK, destino: Path = Path("/kaggle/working/entrega_v2.zip")) -> Path:
    """Zip con modelos v2, métricas, veredicto, historial, splits y config (sin imágenes)."""
    incluir = [*work.glob("models/best_model_1024_v2*.pth"), *work.glob("outputs/evaluation/*.json"),
               *work.glob("outputs/training_history.*"), work / "outputs/training_curves.png",
               *work.glob("data/splits_v2/*.csv"), work / CONFIG_V2, *work.glob("logs/*.log")]
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as z:
        for f in incluir:
            if f.exists() and not f.name.endswith("_last.pth"):
                z.write(f, f.relative_to(work))
    print(f"Entrega lista: {destino} ({destino.stat().st_size / 1e6:.0f} MB). Descárgala desde Output.")
    return destino
