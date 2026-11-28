"""
Desidentificación de archivos DICOM conforme a DICOM PS 3.15.

Implementa el **Perfil de Confidencialidad de Aplicación Básica**
(Basic Application Level Confidentiality Profile, tabla E.1-1):

  * Sustituye identificadores del paciente (nombre, ID, teléfonos, etc.)
    por valores anónimos o cadenas vacías.
  * Pseudonimiza ``PatientID`` de forma determinista (hash con la clave
    de instalación) para conservar la trazabilidad entre estudios.
  * Regenera los UID de estudio/serie/instancia de forma determinista
    (prefijo ``2.25.`` + hash del UID original).
  * Elimina todos los tags privados de fabricante.
  * Marca el estudio con ``PatientIdentityRemoved=YES`` y el método
    de desidentificación empleado.

Los píxeles no se modifican: la desidentificación solo afecta a la
metadata, por lo que es segura antes de la inferencia o el almacenamiento.

Uso:
    python -m src.deidentify estudio.dcm --output anonimizado.dcm
"""

from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
from typing import Any, Optional, Union

from loguru import logger

from src.config import Config
from src.utils import ensure_dir, setup_logging

PROFILE_LABEL = (
    "DICOM PS 3.15 Basic Application Level Confidentiality Profile (MammoAI)"
)

DUMMY_NAME = "ANONYMOUS"

# Atributos del perfil básico con sus valores de sustitución (acción Z/D).
# La cadena vacía elimina el valor conservando el tag.
REPLACE_TAGS = {
    "PatientName": DUMMY_NAME,
    "OtherPatientIDs": DUMMY_NAME,
    "OtherPatientNames": DUMMY_NAME,
    "PatientBirthDate": "19000101",
    "PatientBirthTime": "",
    "PatientAddress": "",
    "PatientTelephoneNumbers": "",
    "PatientMotherBirthName": "",
    "PatientComments": "",
    "PatientReligiousPreference": "",
    "EthnicGroup": "",
    "Occupation": "",
    "AdditionalPatientHistory": "",
    "InstitutionName": DUMMY_NAME,
    "InstitutionAddress": "",
    "InstitutionalDepartmentName": "",
    "ReferringPhysicianName": DUMMY_NAME,
    "ReferringPhysicianTelephoneNumbers": "",
    "ReferringPhysicianAddress": "",
    "PhysiciansOfRecord": DUMMY_NAME,
    "PerformingPhysicianName": DUMMY_NAME,
    "NameOfPhysiciansReadingStudy": DUMMY_NAME,
    "OperatorsName": DUMMY_NAME,
    "RequestingPhysician": DUMMY_NAME,
    "RequestingService": "",
    "StationName": DUMMY_NAME,
    "DeviceSerialNumber": "000000",
    "AccessionNumber": "",
    "StudyID": "",
    "StudyComments": "",
    "MedicalRecordLocator": "",
    "AdmittingDiagnosesDescription": "",
    "IssuerOfPatientID": "",
    "PatientSize": "",
    "PatientWeight": "",
}

# Tags que se eliminan por completo (acción X)
REMOVE_TAGS = (
    "RequestAttributesSequence",
    "ScheduledProcedureStepID",
    "RequestedProcedureID",
    "OtherPatientIDsSequence",
    "PatientAddressOther",
)

# UID regenerados de forma determinista
UID_TAGS = (
    "StudyInstanceUID",
    "SeriesInstanceUID",
    "SOPInstanceUID",
    "FrameOfReferenceUID",
    "SynchronizationFrameOfReferenceUID",
)


# ====================================================================== #
#  Utilidades de pseudonimización
# ====================================================================== #

def _installation_key(config: Optional[Config] = None) -> str:
    cfg = config or Config()
    return str(
        cfg.get("auth", "secret_key", default="mammoai-dev-cambiar-en-produccion")
    )


def pseudonymize(value: str, config: Optional[Config] = None) -> str:
    """
    Genera un pseudónimo determinista para un identificador original.

    El mismo identificador de entrada produce siempre el mismo pseudónimo
    en la misma instalación (permite correlacionar estudios sin exponer
    la identidad real).
    """
    digest = hashlib.sha256(
        f"{value}:{_installation_key(config)}".encode("utf-8")
    ).hexdigest()[:16].upper()
    return f"MAM-{digest}"


def _new_uid(original_uid: str, config: Optional[Config] = None) -> str:
    """Genera un UID determinista y válido (prefijo 2.25) desde el original."""
    digest = hashlib.sha256(
        f"{original_uid}:{_installation_key(config)}".encode("utf-8")
    ).hexdigest()[:32]
    return f"2.25.{int(digest, 16)}"


# ====================================================================== #
#  Desidentificación de datasets
# ====================================================================== #

def deidentify_dataset(ds: Any, config: Optional[Config] = None) -> Any:
    """
    Desidentifica un ``Dataset`` de pydicom in-place.

    Args:
        ds: ``Dataset`` DICOM cargado.
        config: Instancia de ``Config`` (o ``None`` para el singleton).

    Returns:
        El mismo ``Dataset`` desidentificado.
    """
    # Sustituir identificadores por valores ficticios o vacíos
    for tag_name, value in REPLACE_TAGS.items():
        if not hasattr(ds, tag_name):
            continue
        try:
            setattr(ds, tag_name, value)
        except (TypeError, ValueError):
            try:
                delattr(ds, tag_name)
            except Exception:
                logger.debug("No se pudo sustituir el tag {t}", t=tag_name)

    # Eliminar secuencias y tags no permitidos
    for tag_name in REMOVE_TAGS:
        if hasattr(ds, tag_name):
            try:
                delattr(ds, tag_name)
            except Exception:
                logger.debug("No se pudo eliminar el tag {t}", t=tag_name)

    # Pseudonimizar PatientID (trazabilidad interna sin identidad real)
    if hasattr(ds, "PatientID") and ds.PatientID:
        ds.PatientID = pseudonymize(str(ds.PatientID), config=config)

    # Regenerar UIDs de forma determinista
    for tag_name in UID_TAGS:
        if hasattr(ds, tag_name) and ds.__getattr__(tag_name):
            try:
                setattr(ds, tag_name, _new_uid(str(ds.__getattr__(tag_name)), config))
            except (TypeError, ValueError):
                logger.debug("No se pudo regenerar el UID {t}", t=tag_name)

    # Eliminar tags privados de fabricante
    try:
        ds.remove_private_tags()
    except Exception as exc:
        logger.debug("remove_private_tags no disponible: {e}", e=exc)

    # Marcar como desidentificado
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = PROFILE_LABEL

    return ds


# ====================================================================== #
#  API de archivos y bytes
# ====================================================================== #

def deidentify_file(
    src_path: Union[str, Path],
    dst_path: Optional[Union[str, Path]] = None,
    config: Optional[Config] = None,
) -> Path:
    """
    Desidentifica un archivo DICOM y lo guarda en disco.

    Args:
        src_path: Ruta del DICOM original.
        dst_path: Ruta de salida; por defecto ``<stem>_anon.dcm`` junto
                  al archivo original.
        config: Instancia de ``Config`` (o ``None``).

    Returns:
        ``Path`` del archivo desidentificado.
    """
    try:
        import pydicom
    except ImportError as exc:
        raise ImportError(
            "pydicom es necesario para la desidentificación DICOM. "
            "Instálalo con: pip install pydicom"
        ) from exc

    src = Path(src_path)
    if not src.exists():
        raise FileNotFoundError(f"Archivo DICOM no encontrado: {src}")

    ds = pydicom.dcmread(str(src))
    deidentify_dataset(ds, config=config)

    dst = Path(dst_path) if dst_path else src.with_name(f"{src.stem}_anon.dcm")
    ensure_dir(dst.parent)
    ds.save_as(str(dst))
    logger.info("DICOM desidentificado guardado en {p}", p=dst)
    return dst


def deidentify_bytes(data: bytes, config: Optional[Config] = None) -> bytes:
    """
    Desidentifica un DICOM en memoria y devuelve los bytes resultantes.

    Útil para desidentificar antes de almacenar un archivo subido por
    la API o la aplicación web.

    Raises:
        ValueError: Si los bytes no corresponden a un DICOM válido.
    """
    try:
        import pydicom
    except ImportError as exc:
        raise ImportError(
            "pydicom es necesario para la desidentificación DICOM. "
            "Instálalo con: pip install pydicom"
        ) from exc

    try:
        ds = pydicom.dcmread(BytesIO(data), force=True)
    except Exception as exc:
        raise ValueError(f"El archivo no es un DICOM válido: {exc}") from exc

    deidentify_dataset(ds, config=config)

    buffer = BytesIO()
    try:
        ds.save_as(buffer)
    except Exception:
        # Fallback: pydicom.dcmwrite tolera datasets sin meta de archivo
        buffer = BytesIO()
        pydicom.dcmwrite(buffer, ds)
    return buffer.getvalue()


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    """Punto de entrada CLI para desidentificar un DICOM."""
    parser = argparse.ArgumentParser(
        description="MammoAI · Desidentificación DICOM (PS 3.15, perfil básico)"
    )
    parser.add_argument("dicom", help="Archivo DICOM de entrada")
    parser.add_argument("--output", default=None, help="Archivo DICOM de salida")
    args = parser.parse_args()

    setup_logging()
    out = deidentify_file(args.dicom, args.output)
    print(f"DICOM desidentificado: {out.resolve()}")


if __name__ == "__main__":
    main()
