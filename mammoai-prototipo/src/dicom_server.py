"""
Servidor DICOM C-STORE SCP para integración hospitalaria (MammoAI).

Permite que un PACS o una modalidad de mamografía envíe estudios al
sistema mediante DICOM C-STORE (``pynetdicom``). Cada objeto recibido:

  1. Se desidentifica automáticamente conforme a DICOM PS 3.15
     (perfil básico) si ``dicom_server.auto_deidentify`` está activo.
  2. Se almacena en ``paths.dicom_incoming`` con el SOP Instance UID
     como nombre de archivo.
  3. Opcionalmente se analiza con el modelo MammoAI
     (``dicom_server.auto_analyze``): clasificación Normal/Benigno/
     Maligno, densidad ACR, BI-RADS y riesgo, guardando el resultado
     en ``<uid>_analysis.json`` y un DICOM Structured Report (SR) si
     ``dicom_server.export_sr`` está activo.

El análisis automático requiere un checkpoint elegible y nunca simula predicciones.

Uso:
    python main.py dicom
    python -m src.dicom_server --port 4242
"""

from __future__ import annotations

import argparse
import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from loguru import logger

from src.config import Config
from src.utils import ensure_dir, setup_logging

CLASS_LABELS = ["Normal", "Benigno", "Maligno"]
DENSITY_LABELS = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]


# ====================================================================== #
#  Estado del modelo (singleton perezoso y thread-safe)
# ====================================================================== #

def _get_model_state() -> Dict[str, Any]:
    from src.serving import get_state
    return get_state()


# ====================================================================== #
#  Utilidades de análisis automático
# ====================================================================== #

def _assign_birads(prediction: int, confidence: float, cfg: Config) -> str:
    thresholds = cfg.birads_cfg.get("thresholds", {}) or {}
    if prediction == 0:
        t1 = thresholds.get("birads_1", {}).get("min_confidence", 0.90)
        return "BI-RADS 1" if confidence >= t1 else "BI-RADS 0"
    if prediction == 1:
        t2 = thresholds.get("birads_2", {}).get("min_confidence", 0.80)
        t3 = thresholds.get("birads_3", {}).get("min_confidence", 0.50)
        if confidence >= t2:
            return "BI-RADS 2"
        if confidence >= t3:
            return "BI-RADS 3"
        return "BI-RADS 0"
    t5 = thresholds.get("birads_5", {}).get("min_confidence", 0.75)
    t4 = thresholds.get("birads_4", {}).get("min_confidence", 0.50)
    if confidence >= t5:
        return "BI-RADS 5"
    if confidence >= t4:
        return "BI-RADS 4"
    return "BI-RADS 0"


def _analyze_stored_file(path: Path, cfg: Config) -> Dict[str, Any]:
    """Analiza el archivo con la selección activa de investigación."""
    import numpy as np
    import torch

    from src.serving import LOCK, input_tensor
    with LOCK:
        state = _get_model_state()
        tensor = input_tensor(path, state["descriptor"]).to(state["device"])
        with torch.no_grad():
            outputs = state["model"](tensor)

    probs = torch.softmax(outputs["classification"], dim=1)[0].cpu().numpy()
    density_probs = torch.softmax(outputs["density"], dim=1)[0].cpu().numpy()
    pred = int(np.argmax(probs))
    density = int(np.argmax(density_probs))
    return {
        "prediction": {"label": CLASS_LABELS[pred], "index": pred},
        "confidence": float(probs[pred]),
        "class_probabilities": {
            CLASS_LABELS[i]: round(float(probs[i]), 4) for i in range(len(CLASS_LABELS))
        },
        "density": {"label": DENSITY_LABELS[density], "index": density},
        "is_demo": False,
        "model_version": state["descriptor"]["name"],
        "model_hash": state["descriptor"]["sha256"],
        "threshold": state["descriptor"]["threshold"],
        "alert_flag": float(probs[2]) >= state["descriptor"]["threshold"],
    }


def _laterality_from_ds(ds: Any) -> Optional[str]:
    for attr in ("ImageLaterality", "Laterality"):
        val = str(getattr(ds, attr, "") or "").strip().upper()
        if val.startswith("L"):
            return "L"
        if val.startswith("R"):
            return "R"
    return None


def _run_auto_analysis(
    path: Path,
    cfg: Config,
    export_sr: bool,
    source: Optional[Dict[str, Optional[str]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Ejecuta el análisis automático sobre un estudio recibido.

    Guarda ``<stem>_analysis.json`` y, si ``export_sr``, un DICOM SR.
    Nunca lanza excepciones hacia el bucle C-STORE.
    """
    source = source or {}
    try:
        result = _analyze_stored_file(path, cfg)
    except Exception as exc:
        logger.warning("DICOM: análisis automático falló para {p}: {e}", p=path, e=exc)
        return None

    result["birads"] = _assign_birads(
        result["prediction"]["index"], result["confidence"], cfg
    )
    p_maligno = float(result["class_probabilities"].get("Maligno", 0.0))
    density_factor = float(result["density"]["index"]) / 3.0
    result["risk_score"] = round(
        float(min(max(0.70 * p_maligno + 0.30 * density_factor, 0.0), 1.0)), 4
    )
    result["risk_level"] = (
        "Alto" if result["risk_score"] >= 0.6 else
        "Moderado" if result["risk_score"] >= 0.3 else "Bajo"
    )
    result["file"] = str(path)
    result["analyzed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    summary_path = path.with_suffix(path.suffix + "_analysis.json")
    try:
        summary_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info("DICOM: análisis guardado en {p}", p=summary_path)
    except OSError as exc:
        logger.warning("DICOM: no se pudo guardar el análisis: {e}", e=exc)

    if export_sr:
        try:
            from src.dicom_export import export_structured_report

            sr_path = path.with_suffix(path.suffix + "_report.dcm")
            export_structured_report(
                {
                    "prediction_label": result["prediction"]["label"],
                    "confidence": result["confidence"],
                    "density_label": result["density"]["label"],
                    "birads_category": result["birads"],
                    "risk_level": result["risk_level"],
                    "risk_score": result["risk_score"],
                    "is_demo": bool(result["is_demo"]),
                },
                output_path=sr_path,
                patient_id=source.get("patient_id"),
                laterality=source.get("laterality"),
                source_study_uid=source.get("study_uid"),
                source_series_uid=source.get("series_uid"),
                source_sop_class_uid=source.get("sop_class_uid"),
                source_sop_instance_uid=source.get("sop_instance_uid"),
                config=cfg,
            )
            logger.info("DICOM: SR exportado en {p}", p=sr_path)
        except Exception as exc:
            logger.warning("DICOM: exportación SR falló: {e}", e=exc)

    return result


# ====================================================================== #
#  Servidor C-STORE
# ====================================================================== #

class DICOMStoreServer:
    """
    Servidor DICOM C-STORE SCP (AE título configurable).

    Args:
        config: Instancia de ``Config`` (o ``None`` para el singleton).
        ae_title: Título AE; por defecto ``dicom_server.ae_title``.
        host: Interfaz de escucha; por defecto ``dicom_server.host``.
        port: Puerto; por defecto ``dicom_server.port`` (4242).
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        ae_title: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
    ) -> None:
        self.config = config or Config()
        self.ae_title = ae_title or str(
            self.config.get("dicom_server", "ae_title", default="MAMMOAI")
        )
        self.host = host or str(
            self.config.get("dicom_server", "host", default="0.0.0.0")
        )
        self.port = int(
            port or self.config.get("dicom_server", "port", default=4242)
        )
        self.storage_dir = Path(self.config.get_path("dicom_incoming"))
        self.auto_deidentify = bool(
            self.config.get("dicom_server", "auto_deidentify", default=True)
        )
        self.auto_analyze = bool(
            self.config.get("dicom_server", "auto_analyze", default=False)
        )
        self.export_sr = bool(
            self.config.get("dicom_server", "export_sr", default=True)
        )
        self._stats: Dict[str, int] = {"received": 0, "stored": 0, "failed": 0}

    # --- Manejo de C-STORE ---------------------------------------------- #

    def _on_c_store(self, event: Any) -> int:
        """
        Recibe un objeto DICOM: desidentifica, almacena y analiza.

        Returns:
            Código de estado DICOM (0x0000 = Success).
        """
        ds = event.dataset
        ds.file_meta = event.file_meta
        self._stats["received"] += 1

        try:
            if self.auto_deidentify:
                try:
                    from src.deidentify import deidentify_dataset

                    deidentify_dataset(ds, config=self.config)
                    logger.debug(
                        "DICOM: objeto desidentificado ({})",
                        getattr(ds, "PatientID", "?"),
                    )
                except Exception as exc:
                    raise ValueError("Falló la desidentificación; se rechaza el objeto sin almacenar el original.") from exc

            from pydicom.uid import UID
            sop_uid = str(getattr(ds, "SOPInstanceUID", "") or "")
            if not UID(sop_uid).is_valid:
                raise ValueError("SOP Instance UID inválido.")
            filename = f"{sop_uid}.dcm"
            ensure_dir(self.storage_dir)
            dest = self.storage_dir / filename

            ds.save_as(str(dest), write_like_original=False)
            self._stats["stored"] += 1
            logger.info(
                "DICOM: recibido y almacenado {p} "
                "(desde {a})",
                p=dest,
                a=getattr(getattr(event.assoc, "requestor", None), "ae_title", "?"),
            )

            if self.auto_analyze:
                source = {
                    "patient_id": str(getattr(ds, "PatientID", "") or "") or None,
                    "laterality": _laterality_from_ds(ds),
                    "study_uid": str(getattr(ds, "StudyInstanceUID", "") or "") or None,
                    "series_uid": str(getattr(ds, "SeriesInstanceUID", "") or "") or None,
                    "sop_class_uid": str(getattr(ds, "SOPClassUID", "") or "") or None,
                    "sop_instance_uid": sop_uid,
                }
                _run_auto_analysis(dest, self.config, self.export_sr, source=source)

            return 0x0000  # Success
        except Exception as exc:
            self._stats["failed"] += 1
            logger.exception("DICOM: error procesando objeto C-STORE: {e}", e=exc)
            return 0xC211  # Processing Failure

    # --- Arranque -------------------------------------------------------- #

    def run(self, block: bool = True) -> Any:
        """
        Inicia el AE y atiende asociaciones entrantes.

        Args:
            block: Si ``True`` queda en bucle infinito (Ctrl+C para salir).

        Returns:
            La instancia del AE en ejecución.
        """
        try:
            from pynetdicom import AE, evt
            from pynetdicom.presentation import StoragePresentationContexts
        except ImportError as exc:
            raise ImportError(
                "pynetdicom es necesario para el servidor DICOM. "
                "Instálalo con: pip install pynetdicom"
            ) from exc

        ensure_dir(self.storage_dir)
        ae = AE(ae_title=self.ae_title)
        ae.supported_contexts = StoragePresentationContexts
        ae.maximum_pdu_size = 0  # sin límite de PDU

        self.handlers = [(evt.EVT_C_STORE, self._on_c_store)]

        logger.info(
            "DICOM: AE '{t}' escuchando en {h}:{p} (almacén: {d})",
            t=self.ae_title,
            h=self.host,
            p=self.port,
            d=self.storage_dir,
        )
        ae.start_server(
            (self.host, self.port),
            block=block,
            evt_handlers=self.handlers,
        )
        return ae


def run_server(
    ae_title: Optional[str] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
) -> None:
    """Inicia el servidor C-STORE con configuración por defecto."""
    setup_logging()
    server = DICOMStoreServer(ae_title=ae_title, host=host, port=port)
    try:
        server.run(block=True)
    except KeyboardInterrupt:
        logger.info(
            "DICOM: servidor detenido (recibidos={r}, almacenados={s}, fallos={f})",
            r=server._stats["received"],
            s=server._stats["stored"],
            f=server._stats["failed"],
        )


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI del servidor DICOM C-STORE."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Servidor DICOM C-STORE SCP (integración hospitalaria)"
    )
    parser.add_argument("--ae-title", default=None, help="Título AE (por defecto MAMMOAI)")
    parser.add_argument("--host", default=None, help="Interfaz de escucha")
    parser.add_argument("--port", type=int, default=None, help="Puerto (por defecto 4242)")
    args = parser.parse_args()

    run_server(ae_title=args.ae_title, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
