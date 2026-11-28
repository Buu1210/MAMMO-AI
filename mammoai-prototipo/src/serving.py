from __future__ import annotations

import hashlib
import json
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import torch

from src.config import Config
from src.database import SessionLocal, SystemSetting, log_audit

LOCK = threading.RLock()
_STATE: dict[str, Any] | None = None


@lru_cache(maxsize=32)
def _digest(path: str, size: int, modified: int) -> str:
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def file_digest(path: Path) -> str:
    stat = path.stat()
    return _digest(str(path.resolve()), stat.st_size, stat.st_mtime_ns)


def inventory() -> list[dict[str, Any]]:
    folder = Config().get_path("models").resolve()
    baseline = folder / "best_model_512.pth"
    baseline_hash = file_digest(baseline) if baseline.is_file() else None
    rows = []
    for path in sorted(folder.glob("best_model*.pth")):
        if path.resolve().parent != folder:
            continue
        digest = file_digest(path)
        base = path.name in ("best_model.pth", "best_model_512.pth") and digest == baseline_hash
        row = {"name": path.name, "sha256": digest, "input_size": 512, "eligible": base,
               "reason": "Base 512 de investigación; no aprobación clínica" if base else "Sin evidencia validada",
               "preprocessing": dict(Config().preprocessing_cfg), "operating_points": []}
        manifest = path.with_suffix(".serving.json")
        if manifest.is_file() and "768" not in path.name:
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                if data["sha256"] != digest or data["architecture"] != "efficientnet_b3" or data["classes"] != ["Normal", "Benigno", "Maligno"]:
                    raise ValueError("La evidencia no corresponde al checkpoint.")
                if data["validated"] is not True or data["input_size"] not in (512, 768, 1024):
                    raise ValueError("La versión no ha sido validada.")
                pp = data["preprocessing"]
                if pp != {**dict(Config().preprocessing_cfg), "resize": [data["input_size"]] * 2}:
                    raise ValueError("Preprocesamiento incompatible con este servicio.")
                points = data.get("operating_points", [])
                for point in points:
                    if point["split"] != "validation" or point["n"] <= 0 or not point.get("dataset_hash"):
                        raise ValueError("Punto operativo sin procedencia de validación.")
                    if any(not 0 <= float(point[key]) <= 1 for key in ("threshold", "sensitivity", "specificity")):
                        raise ValueError("Métricas fuera de rango.")
                class_thresholds = data.get("class_thresholds")
                if class_thresholds is not None and (
                    set(class_thresholds) != {"Normal", "Benigno"}
                    or any(not 0 < float(v) < 1 for v in class_thresholds.values())
                ):
                    raise ValueError("Umbrales por clase inválidos.")
                row.update(input_size=data["input_size"], preprocessing=pp, eligible=True,
                           reason="Evidencia técnica registrada; requiere confirmación de administración", operating_points=points,
                           class_thresholds=class_thresholds, tta=bool(data.get("tta", False)),
                           decision_rule=data.get("decision_rule", "p_maligno_ge_umbral"))
            except (ValueError, TypeError, KeyError, OSError) as exc:
                row.update(eligible=False, reason="Manifiesto de validación inválido")
        if "768" in path.name:
            row.update(eligible=False, reason="Descartado: deterioro respecto a 512")
        rows.append(row)
    return rows


def selection() -> dict[str, Any]:
    with SessionLocal() as db:
        setting = db.get(SystemSetting, "serving")
        return dict(setting.value) if setting else {"name": "best_model_1024_scratch.pth", "threshold": 0.34, "revision": 0}


def descriptor() -> dict[str, Any]:
    selected = selection()
    row = next((item for item in inventory() if item["name"] == selected["name"]), None)
    if row is None or not row["eligible"] or (selected.get("sha256") and selected["sha256"] != row["sha256"]):
        raise RuntimeError("El modelo seleccionado no está disponible o su integridad cambió.")
    return {**row, "threshold": selected["threshold"], "revision": selected["revision"]}


def _load(desc: dict[str, Any], device: torch.device) -> torch.nn.Module:
    from src.model import MammoAIModel
    model = MammoAIModel(architecture="efficientnet_b3", num_classes=3, num_density_classes=4,
                         pretrained=False, dropout_rate=Config().model_cfg.get("dropout_rate", 0.3))
    checkpoint = torch.load(Config().get_path("models") / desc["name"], map_location="cpu", weights_only=True)
    model.load_state_dict(checkpoint["model_state_dict"], strict=True)
    return model.to(device).eval()


def get_state() -> dict[str, Any]:
    global _STATE
    with LOCK:
        desc = descriptor()
        if _STATE is None or _STATE["descriptor"]["sha256"] != desc["sha256"]:
            model = _load(desc, Config().device)
            _STATE = {"model": model, "device": Config().device, "demo": False, "cfg": Config(), "descriptor": desc}
        else:
            _STATE["descriptor"] = desc
        return dict(_STATE)


def warmup() -> None:
    """Carga el modelo y hace una pasada en vacío para que el primer análisis no pague el arranque."""
    with LOCK:
        state = get_state()
        size = state["descriptor"].get("preprocessing", {}).get("resize", [1024, 1024])
        dummy = torch.zeros(1, 3, int(size[0]), int(size[1]), device=state["device"])
        predict(state["model"], dummy, state["descriptor"])


CLASS_ORDER = ("Normal", "Benigno", "Maligno")


@torch.no_grad()
def predict(model: torch.nn.Module, tensor: torch.Tensor, desc: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """
    Probabilidades de clase y de densidad para un tensor ``(1, C, H, W)``.

    Si el manifiesto declara ``tta``, promedia la imagen y su reflejo
    horizontal, igual que ``Evaluator._collect_scores``.
    """
    outputs = model(tensor)
    probs = outputs["classification"].softmax(1)
    density = outputs["density"].softmax(1)
    if desc.get("tta"):
        flipped = model(torch.flip(tensor, dims=[3]))
        probs = (probs + flipped["classification"].softmax(1)) / 2.0
        density = (density + flipped["density"].softmax(1)) / 2.0
    return probs[0].cpu().numpy(), density[0].cpu().numpy()


def class_thresholds(desc: dict[str, Any]) -> dict[str, float] | None:
    """Umbrales por clase activos; el de Maligno es el elegido por administración."""
    base = desc.get("class_thresholds")
    if not base:
        return None
    return {"Normal": float(base["Normal"]), "Benigno": float(base["Benigno"]),
            "Maligno": float(desc["threshold"])}


def decide(probs: np.ndarray, desc: dict[str, Any]) -> int:
    """
    Clase predicha.

    Con umbrales por clase usa la misma regla que ``Evaluator._apply_thresholds``:
    ``argmax_c (p_c / umbral_c)``. Sin ellos (checkpoints antiguos), ``argmax``.
    """
    thresholds = class_thresholds(desc)
    if thresholds is None:
        return int(np.argmax(probs))
    from src.evaluate import Evaluator
    return int(Evaluator._apply_thresholds(np.asarray(probs)[None, :], thresholds, list(CLASS_ORDER))[0])


def is_alert(probs: np.ndarray, pred: int, desc: dict[str, Any]) -> bool:
    """Alerta de sospecha: la clase decidida es Maligno (o P(Maligno) >= umbral sin umbrales por clase)."""
    if class_thresholds(desc) is None:
        return bool(probs[2] >= desc["threshold"])
    return pred == 2


def input_tensor(path: Path, desc: dict[str, Any]) -> torch.Tensor:
    from src.preprocessing import normalize_image, dicom_to_png
    import cv2
    gray = dicom_to_png(path) if path.suffix.lower() in (".dcm", ".dicom") else cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if gray is None:
        raise ValueError("No se pudo preparar la imagen.")
    pp = desc["preprocessing"]
    image = normalize_image(gray, target_size=tuple(pp["resize"]), apply_clahe_flag=pp.get("apply_clahe", True),
                            clahe_clip=pp.get("clahe_clip_limit", 2), clahe_grid=tuple(pp.get("clahe_tile_grid", [8, 8])))
    mean = np.asarray(pp.get("normalize_mean", [0.485, 0.456, 0.406]), dtype=np.float32)
    std = np.asarray(pp.get("normalize_std", [0.229, 0.224, 0.225]), dtype=np.float32)
    return torch.from_numpy(((image - mean) / std).transpose(2, 0, 1)).unsqueeze(0)


def activate(identity: dict[str, Any], name: str, threshold: float, reason: str, expected_revision: int) -> None:
    from src.clinical_workflow import require_user
    if len(reason.strip()) < 8:
        raise ValueError("Describe el motivo del cambio (mínimo 8 caracteres).")
    with LOCK, SessionLocal() as db:
        user = require_user(db, identity, ("admin",))
        previous = selection()
        if previous["revision"] != expected_revision:
            raise ValueError("La configuración cambió. Recarga antes de guardar.")
        row = next((item for item in inventory() if item["name"] == name and item["eligible"]), None)
        if row is None:
            raise ValueError("Modelo no elegible.")
        if not 0 < threshold < 1:
            raise ValueError("Umbral inválido.")
        if threshold != 0.5 and not any(abs(p["threshold"] - threshold) < 1e-8 for p in row["operating_points"]):
            raise ValueError("El umbral requiere un punto operativo validado.")
        from src.repository import Modelo, MODELO_VERSION_512
        registered = db.query(Modelo).filter_by(version=MODELO_VERSION_512).first() if name in ("best_model.pth", "best_model_512.pth") else db.query(Modelo).filter_by(ruta_pesos=f"models/{name}").first()
        if registered is None:
            raise ValueError("Registra primero el modelo y sus métricas en el catálogo.")
        candidate = _load(row, torch.device("cpu"))
        with torch.no_grad():
            output = candidate(torch.zeros(1, 3, row["input_size"], row["input_size"]))
        if output["classification"].shape != (1, 3) or not torch.isfinite(output["classification"]).all():
            raise ValueError("Falló la prueba de carga del modelo.")
        del candidate
        value = {"name": name, "sha256": row["sha256"], "threshold": threshold, "revision": expected_revision + 1}
        setting = db.get(SystemSetting, "serving")
        if setting:
            changed = db.query(SystemSetting).filter(SystemSetting.key == "serving", SystemSetting.value == setting.value).update(
                {"value": value, "updated_by": user.id}, synchronize_session=False)
            if changed != 1:
                raise ValueError("Cambio concurrente: vuelve a cargar la configuración.")
        else:
            db.add(SystemSetting(key="serving", value=value, updated_by=user.id))
        log_audit(db, user.id, "streamlit", "serving_changed", name,
                  {"previous": previous, "current": value, "reason": reason.strip()}, commit=False)
        db.commit()
