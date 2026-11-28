"""
MammoAI - Descarga y preparación de datasets
=============================================

Automatiza la obtención de datasets de mamografía y la generación de
los splits de entrenamiento (Train 70% / Val 15% / Test 15%, con
estratificación a nivel de PACIENTE para evitar fugas de datos entre
particiones).

Datasets soportados:
    - CBIS-DDSM  (Kaggle, requiere credenciales)
    - Mini-MIAS  (Kaggle, requiere credenciales)
    - VinDr-Mammo (PhysioNet, requiere aprobación manual - solo guía)

Requisitos previos (una sola vez):
    1. Crear cuenta gratuita en https://www.kaggle.com
    2. Kaggle → Settings → API → "Create New Token"
    3. Colocar kaggle.json en %USERPROFILE%/.kaggle/kaggle.json
       o exportar KAGGLE_USERNAME y KAGGLE_API_KEY

Uso:
    python scripts/download_dataset.py --dataset cbis-ddsm
    python scripts/download_dataset.py --dataset mini-mias
    python scripts/download_dataset.py --all   # fusiona ambos en un único split

Nota: CBIS-DDSM solo tiene clases Benigno/Maligno. Mini-MIAS aporta la
clase Normal. Con ``--all`` ambos manifiestos se fusionan y se particiona
una sola vez (70/15/15), de modo que el modelo aprende las 3 clases.

Salidas generadas:
    data/processed/<dataset>/...      Imágenes 1024x1024 normalizadas (PNG)
    data/splits/train.csv             Partición de entrenamiento (70%)
    data/splits/val.csv               Partición de validación (15%)
    data/splits/test.csv              Partición de prueba (15%)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Directorio raíz del proyecto
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
SPLITS_DIR = DATA_DIR / "splits"

KAGGLE_API_URL = "https://www.kaggle.com/api/v1/datasets/download/{ref}"
CBIS_DATASET = "awsaf49/cbis-ddsm-breast-cancer-image-dataset"
MIAS_DATASET = "kmader/mias-mammography"

CBIS_LABELS = {
    "BENIGN": 1,
    "BENIGN_WITHOUT_CALLBACK": 1,
    "MALIGNANT": 2,
}

MIAS_LABELS = {
    "NORM": 0,
    "B": 1,
    "M": 2,
}

SEED = 42
TRAIN_RATIO = 0.70
VAL_RATIO = 0.15
TEST_RATIO = 0.15

# Resolución a la que se almacenan las imágenes procesadas (una sola vez).
# 1024 preserva el máximo detalle (microcalcificaciones); el entrenamiento
# por etapas las reescala al vuelo (512 → 768) y deja margen para un
# futuro fine-tune a 1024 en una GPU con más VRAM (RTX 3060).
PREPROCESS_SIZE = [1024, 1024]


def _console_utf8() -> None:
    """Fuerza UTF-8 en la consola de Windows para poder imprimir emojis."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding not in ("utf8", "utf_8"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


def load_kaggle_credentials() -> Optional[Tuple[str, str]]:
    """
    Obtiene credenciales de Kaggle desde variables de entorno o kaggle.json.

    Returns:
        Tupla ``(username, api_key)`` o ``None`` si no hay credenciales.
    """
    username = os.environ.get("KAGGLE_USERNAME")
    api_key = os.environ.get("KAGGLE_API_KEY")
    if username and api_key:
        return username, api_key

    kaggle_json = Path.home() / ".kaggle" / "kaggle.json"
    if kaggle_json.exists():
        try:
            data = json.loads(kaggle_json.read_text(encoding="utf-8"))
            if data.get("username") and data.get("key"):
                return data["username"], data["key"]
        except (OSError, json.JSONDecodeError):
            pass
    return None


def print_kaggle_help() -> None:
    """Imprime instrucciones para configurar las credenciales de Kaggle."""
    print("\n❌ No se encontraron credenciales de Kaggle.")
    print("   Configura UNA de estas opciones:")
    print("   1. Crea el archivo: %USERPROFILE%\\.kaggle\\kaggle.json")
    print('      con el contenido: {"username":"TU_USUARIO","key":"TU_API_KEY"}')
    print("      (Kaggle → Settings → API → Create New Token)")
    print("   2. O define variables de entorno:")
    print("      set KAGGLE_USERNAME=TU_USUARIO")
    print("      set KAGGLE_API_KEY=TU_API_KEY")


def _prepare_network_env() -> None:
    """
    Prepara el entorno de red para httpx en equipos con antivirus (AVG).

      * ``NO_PROXY`` con literales IPv6 (``[::1]``) rompe el parser de
        proxies de httpx 0.28 (``Invalid port: ':1]'``) → se elimina;
        en este equipo no hay proxy configurado, así que no se pierde nada.
      * AVG intercepta HTTPS con su propio certificado raíz, que no está
        en el bundle ``certifi`` → se usa el almacén de confianza del
        sistema Windows (igual que los navegadores).
    """
    os.environ.pop("NO_PROXY", None)
    os.environ.pop("no_proxy", None)
    try:
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass


def download_kaggle_dataset(dataset_ref: str, dest_zip: Path, force: bool = False) -> bool:
    """
    Descarga un dataset de Kaggle usando la API pública (Basic Auth).

    Args:
        dataset_ref: Referencia ``owner/dataset``.
        dest_zip: Ruta destino del archivo ZIP.
        force: Re-descargar aunque el ZIP ya exista.

    Returns:
        ``True`` si el ZIP quedó disponible en ``dest_zip``.
    """
    if dest_zip.exists() and not force:
        print(f"   ⏩ ZIP ya descargado: {dest_zip.name} (usa --force para repetir)")
        return True

    creds = load_kaggle_credentials()
    if creds is None:
        print_kaggle_help()
        print(f"\n   📋 Descarga manual alternativa:")
        print(f"   https://www.kaggle.com/datasets/{dataset_ref}")
        return False

    print(f"📥 Descargando {dataset_ref} ... (puede tardar varios minutos)")
    try:
        _prepare_network_env()
        import httpx

        username, api_key = creds
        dest_zip.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_zip.with_suffix(".zip.part")

        with httpx.stream(
            "GET",
            KAGGLE_API_URL.format(ref=dataset_ref),
            auth=(username, api_key),
            follow_redirects=True,
            timeout=httpx.Timeout(3600.0, connect=30.0),
        ) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            downloaded = 0
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1 << 20):
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if total:
                        pct = 100.0 * downloaded / total
                        print(f"\r   ⏳ {downloaded / (1 << 20):.0f} / "
                              f"{total / (1 << 20):.0f} MB ({pct:.0f}%)", end="")
                print()

        tmp.replace(dest_zip)
        print(f"✅ Descarga completada: {dest_zip}")
        return True
    except Exception as exc:
        print(f"❌ Error descargando desde Kaggle: {exc}")
        if "401" in str(exc) or "403" in str(exc):
            print("   Verifica que las credenciales (username/api key) sean válidas.")
        return False


def extract_zips_recursive(root: Path) -> int:
    """
    Extrae todos los ZIP (y ZIP anidados) bajo ``root`` y elimina los
    archivos comprimidos tras extraerlos para ahorrar espacio en disco.
    """
    extracted = 0
    while True:
        zips = sorted(root.rglob("*.zip"))
        if not zips:
            break
        for zp in zips:
            target = zp.parent
            print(f"🗜️  Extrayendo {zp.name} ...")
            try:
                with zipfile.ZipFile(zp) as zf:
                    zf.extractall(target)
                zp.unlink()
                extracted += 1
            except (zipfile.BadZipFile, OSError) as exc:
                print(f"⚠️  No se pudo extraer {zp.name}: {exc}")
    return extracted


def _find_csvs(root: Path) -> List[Path]:
    """Localiza los CSV de metadatos de CBIS-DDSM dentro del árbol extraído."""
    patterns = (
        "calc_case_description_train_set.csv",
        "calc_case_description_test_set.csv",
        "mass_case_description_train_set.csv",
        "mass_case_description_test_set.csv",
    )
    found: List[Path] = []
    for pat in patterns:
        matches = sorted(root.rglob(pat))
        found.extend(matches)
    return found


def _build_jpeg_index(dataset_dir: Path) -> Dict[str, Path]:
    """
    Construye un índice ``SeriesInstanceUID → primer JPG`` del árbol jpeg/.

    Las carpetas de ``jpeg/`` usan el SeriesInstanceUID (3er componente
    de la ruta DICOM en los CSV de casos); la serie completa contiene la
    mamografía entera.
    """
    index: Dict[str, Path] = {}
    jpeg_root = dataset_dir / "jpeg"
    if not jpeg_root.is_dir():
        return index
    for d in jpeg_root.iterdir():
        if not d.is_dir():
            continue
        jpgs = sorted(d.glob("*.jpg"))
        if jpgs:
            index[d.name] = jpgs[0]
    return index


def _resolve_full_image(row: Dict[str, object], dataset_dir: Path,
                        jpeg_index: Dict[str, Path]) -> Path:
    """
    Resuelve la imagen completa de una fila de metadatos vía el índice
    de series JPEG (rápido y sin colisiones entre pacientes).

    Si no hay coincidencia, devuelve la ruta DICOM original (que el
    preprocesamiento puede convertir si existe).
    """
    raw_path = str(row.get("image file path") or row.get("image_path") or "")
    parts = raw_path.replace("\\", "/").split("/")
    if len(parts) >= 4:
        series_uid = parts[2]
        if series_uid in jpeg_index:
            return jpeg_index[series_uid]
    return dataset_dir / raw_path


def _preprocess_config() -> "Config":
    """
    Devuelve la Config del proyecto con la resolución de almacenamiento
    ``PREPROCESS_SIZE`` aplicada (sin tocar config.yaml en disco).
    """
    from src.config import Config

    cfg = Config()
    cfg.data["preprocessing"]["resize"] = list(PREPROCESS_SIZE)
    return cfg


def _preprocess_to_processed(
    src: Path, dataset_name: str, cfg: "Config"
) -> Optional[Path]:
    """
    Convierte una imagen fuente a PNG (PREPROCESS_SIZE) en ``data/processed``.

    Reutiliza el pipeline del proyecto (DICOM→PNG, CLAHE, normalización).
    """
    from src.preprocessing import preprocess_image
    from src.utils import ensure_dir

    import cv2
    import numpy as np

    rel = src.relative_to(RAW_DIR / dataset_name)
    dest = PROCESSED_DIR / dataset_name / rel.with_suffix(".png")
    if dest.exists():
        return dest
    ensure_dir(dest.parent)
    processed = preprocess_image(src, config=cfg)
    img_save = (processed * 255).clip(0, 255).astype(np.uint8)
    cv2.imwrite(str(dest), cv2.cvtColor(img_save, cv2.COLOR_RGB2BGR))
    return dest


def _patient_stratified_split(df: "pd.DataFrame") -> Tuple["pd.DataFrame", "pd.DataFrame", "pd.DataFrame"]:
    """
    Divide el dataframe en train/val/test 70/15/15 estratificando por
    paciente y por combinación (clase, densidad), con semilla fija.
    """
    import numpy as np
    import pandas as pd
    from sklearn.model_selection import train_test_split

    patients = (
        df[["patient_id", "label", "density"]]
        .groupby("patient_id", as_index=False)
        .agg(label=("label", "max"), density=("density", "max"))
    )
    patients["stratum"] = (
        patients["label"].astype(str) + "_" + patients["density"].astype(str)
    )

    def split_once(sub: pd.DataFrame, test_size: float) -> Tuple[pd.DataFrame, pd.DataFrame]:
        try:
            return train_test_split(
                sub, test_size=test_size, random_state=SEED,
                stratify=sub["stratum"],
            )
        except ValueError:
            print("⚠️  Estratificación exacta imposible; usando partición aleatoria.")
            return train_test_split(sub, test_size=test_size, random_state=SEED)

    rest, test_pat = split_once(patients, TEST_RATIO)
    val_frac = VAL_RATIO / (TRAIN_RATIO + VAL_RATIO)
    train_pat, val_pat = split_once(rest, val_frac)

    def rows_for(pat: pd.DataFrame) -> pd.DataFrame:
        return df[df["patient_id"].isin(pat["patient_id"])].reset_index(drop=True)

    return rows_for(train_pat), rows_for(val_pat), rows_for(test_pat)


def _write_splits(train: "pd.DataFrame", val: "pd.DataFrame", test: "pd.DataFrame") -> None:
    """Escribe los CSV de partición con el formato esperado por el Dataset."""
    import pandas as pd

    SPLITS_DIR.mkdir(parents=True, exist_ok=True)
    columns = ["image_path", "label", "density", "patient_id"]
    for name, part in (("train", train), ("val", val), ("test", test)):
        out = SPLITS_DIR / f"{name}.csv"
        part[columns].to_csv(out, index=False)
        print(f"   ✅ {out.name}: {len(part)} imágenes de "
              f"{part['patient_id'].nunique()} pacientes")


def split_and_write(dfs: List["pd.DataFrame"]) -> None:
    """
    Fusiona los manifiestos de todos los datasets preparados y genera un
    ÚNICO particionado 70/15/15 estratificado por paciente, de modo que
    las clases de distintos datasets (p. ej. Normal de Mini-MIAS +
    Benigno/Maligno de CBIS-DDSM) convivan en el mismo entrenamiento.
    """
    import pandas as pd

    combined = pd.concat(dfs, ignore_index=True)
    combined = (
        combined.sort_values("label", ascending=False)
        .groupby(["image_path", "patient_id"], as_index=False)
        .agg(label=("label", "max"), density=("density", "max"))
    )

    print("\n" + "=" * 60)
    print(f"🔀 Particionando {len(combined)} imágenes combinadas "
          f"({combined['patient_id'].nunique()} pacientes)")
    dist = combined["label"].value_counts().sort_index()
    names = {0: "Normal", 1: "Benigno", 2: "Maligno"}
    for lbl, cnt in dist.items():
        print(f"   • {names.get(lbl, lbl)}: {cnt}")
    print("=" * 60)

    train, val, test = _patient_stratified_split(combined)
    _write_splits(train, val, test)


# ====================================================================== #
#  CBIS-DDSM
# ====================================================================== #

def prepare_cbis_ddsm(force: bool = False) -> Optional["pd.DataFrame"]:
    """Descarga, extrae y preprocesa CBIS-DDSM; devuelve su manifiesto."""
    import numpy as np
    import pandas as pd

    print("\n" + "=" * 60)
    print("📥 CBIS-DDSM (Curated Breast Imaging Subset of DDSM)")
    print("=" * 60)

    dataset_dir = RAW_DIR / "cbis-ddsm"
    dataset_dir.mkdir(parents=True, exist_ok=True)
    # El ZIP vive DENTRO del dataset_dir para que la extracción recursiva
    # lo encuentre y deje csv/ y jpeg/ bajo data/raw/cbis-ddsm/.
    dest_zip = dataset_dir / "cbis-ddsm.zip"

    if not force and _find_csvs(dataset_dir):
        print("   ⏩ CBIS-DDSM ya extraído (CSV de metadatos presentes); "
              "se omite la descarga.")
    else:
        if not download_kaggle_dataset(CBIS_DATASET, dest_zip, force=force):
            return None
        extract_zips_recursive(dataset_dir)

    csvs = _find_csvs(dataset_dir)
    if not csvs:
        print("❌ No se encontraron los CSV de metadatos de CBIS-DDSM.")
        print("   Verifica la estructura extraída en:", dataset_dir)
        return None
    print(f"   Metadatos encontrados: {len(csvs)} CSV")

    frames = []
    for csv_path in csvs:
        try:
            part = pd.read_csv(csv_path)
            part["_source_csv"] = csv_path.name
            frames.append(part)
        except Exception as exc:
            print(f"⚠️  No se pudo leer {csv_path.name}: {exc}")
    if not frames:
        return None
    meta = pd.concat(frames, ignore_index=True)
    print(f"   Filas de metadatos: {len(meta)}")

    density_col = next(
        (c for c in meta.columns if c.strip().lower() in ("breast_density", "breast density")),
        None,
    )
    pathology_col = next(
        (c for c in meta.columns if c.strip().lower() == "pathology"), None
    )
    patient_col = next(
        (c for c in meta.columns if c.strip().lower() == "patient_id"), None
    )
    if not pathology_col or not patient_col:
        print("❌ Columnas esperadas (patient_id, pathology) no encontradas.")
        return None

    jpeg_index = _build_jpeg_index(dataset_dir)
    print(f"   Índice JPEG construido: {len(jpeg_index)} series")
    manifest: List[Dict[str, object]] = []
    for _, row in meta.iterrows():
        pathology = str(row[pathology_col]).strip().upper()
        label = CBIS_LABELS.get(pathology)
        if label is None:
            continue  # filas sin patología anotada (p. ej. casos benignos de prueba)
        density_raw = row[density_col] if density_col else np.nan
        try:
            density = int(float(density_raw)) - 1  # 1-4 → 0-3
            if not 0 <= density <= 3:
                density = -1
        except (TypeError, ValueError):
            density = -1
        src = _resolve_full_image(row, dataset_dir, jpeg_index)
        manifest.append({
            "patient_id": str(row[patient_col]),
            "src": src,
            "label": label,
            "density": density,
        })

    if not manifest:
        print("❌ No se pudo construir el manifiesto de imágenes.")
        return None

    # Preprocesar imágenes únicas (salta las ya convertidas)
    size_txt = "x".join(str(s) for s in PREPROCESS_SIZE)
    print(f"🖼️  Preprocesando {len(manifest)} imágenes a {size_txt} ...")
    cfg = _preprocess_config()
    done = 0
    for item in manifest:
        if not item["src"].exists():
            continue
        dest = _preprocess_to_processed(item["src"], "cbis-ddsm", cfg)
        if dest is not None:
            item["image_path"] = str(dest)
            done += 1
        if done % 100 == 0 and done:
            print(f"   ... {done} procesadas")

    rows = [m for m in manifest if "image_path" in m]
    df = pd.DataFrame(rows)
    if df.empty:
        print("❌ Ninguna imagen pudo preprocesarse.")
        return None

    # Deduplicar por imagen (varias anomalías pueden compartir imagen completa)
    df = (
        df.sort_values("label", ascending=False)
        .groupby(["image_path", "patient_id"], as_index=False)
        .agg(label=("label", "max"), density=("density", "max"))
    )
    print(f"   Imágenes únicas: {len(df)} | pacientes: {df['patient_id'].nunique()}")

    return df


# ====================================================================== #
#  Mini-MIAS
# ====================================================================== #

def prepare_mini_mias(force: bool = False) -> Optional["pd.DataFrame"]:
    """Descarga, extrae y preprocesa Mini-MIAS; devuelve su manifiesto."""
    import pandas as pd

    print("\n" + "=" * 60)
    print("📥 Mini-MIAS (Mammographic Image Analysis Society)")
    print("=" * 60)

    dataset_dir = RAW_DIR / "mini-mias"
    dataset_dir.mkdir(parents=True, exist_ok=True)
    dest_zip = dataset_dir / "mini-mias.zip"

    info_files = sorted(dataset_dir.rglob("Info.txt"))
    if not force and info_files:
        print("   ⏩ Mini-MIAS ya extraído (Info.txt presente); se omite la descarga.")
    else:
        if not download_kaggle_dataset(MIAS_DATASET, dest_zip, force=force):
            return None
        extract_zips_recursive(dataset_dir)
        info_files = sorted(dataset_dir.rglob("Info.txt"))

    if not info_files:
        print("❌ No se encontró Info.txt (metadatos de Mini-MIAS).")
        return None

    manifest: List[Dict[str, object]] = []
    seen_lines: Set[str] = set()
    for info in info_files:
        for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
            # Mini-MIAS tiene 2 copias de Info.txt (raíz y all-mias/):
            # deduplicar líneas para no contar cada caso dos veces.
            if line in seen_lines:
                continue
            seen_lines.add(line)
            parts = line.split()
            if len(parts) < 3:
                continue
            refnum = parts[0]
            if not refnum.lower().startswith("mdb"):
                continue
            # Normales: "mdb003 D NORM" (3 columnas).
            # Anómalas: "mdb001 G CIRC B 535 425 197" (clase + severidad).
            cls = parts[2]
            severity = parts[3] if len(parts) > 3 else ""
            label = MIAS_LABELS.get(cls.upper(), MIAS_LABELS.get(severity.upper()))
            if label is None:
                continue
            img = next(dataset_dir.rglob(f"{refnum}.pgm"), None)
            if img is None:
                continue
            manifest.append({
                "patient_id": refnum,
                "src": img,
                "label": label,
                "density": -1,  # Mini-MIAS no incluye densidad ACR
            })

    if not manifest:
        print("❌ No se pudo construir el manifiesto de Mini-MIAS.")
        return None

    size_txt = "x".join(str(s) for s in PREPROCESS_SIZE)
    print(f"🖼️  Preprocesando {len(manifest)} imágenes a {size_txt} ...")
    cfg = _preprocess_config()
    for item in manifest:
        if item["src"].exists():
            dest = _preprocess_to_processed(item["src"], "mini-mias", cfg)
            if dest is not None:
                item["image_path"] = str(dest)

    rows = [m for m in manifest if "image_path" in m]
    df = pd.DataFrame(rows)
    print(f"   Imágenes: {len(df)} | pacientes: {df['patient_id'].nunique()}")

    return df


# ====================================================================== #
#  VinDr-Mammo (solo guía: PhysioNet exige aprobación manual)
# ====================================================================== #

def guide_vindr_mammo() -> None:
    """Instrucciones para VinDr-Mammo (PhysioNet, no automatizable)."""
    print("\n" + "=" * 60)
    print("📥 VinDr-Mammo (solo guía - requiere aprobación en PhysioNet)")
    print("=" * 60)
    print("""
   1. Crear cuenta en: https://physionet.org/register/
   2. Completar el entrenamiento CITI (ética de investigación)
   3. Ir a: https://physionet.org/content/vindr-mammo/1.0.0/
   4. Aceptar la licencia y descargar (~150 GB)
   5. Extraer en: data/raw/vindr-mammo/
   ⚠️  La aprobación de credenciales tarda 1-3 días.
""")


# ====================================================================== #
#  Resumen
# ====================================================================== #

def print_summary() -> None:
    """Imprime resumen y próximos pasos."""
    print("\n" + "=" * 60)
    print("📊 RESUMEN Y PRÓXIMOS PASOS")
    print("=" * 60)
    print("""
    Particiones generadas en data/splits/ (Train 70% / Val 15% / Test 15%,
    estratificadas por paciente). Para entrenar:

        python main.py train

    Verificación rápida de CUDA antes de entrenar:

        python main.py demo
""")


def main() -> None:
    """Punto de entrada principal del script de descarga."""
    _console_utf8()

    parser = argparse.ArgumentParser(
        description="Descarga y preparación de datasets de mamografía para MammoAI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ejemplos de uso:
    python scripts/download_dataset.py --dataset cbis-ddsm
    python scripts/download_dataset.py --dataset mini-mias
    python scripts/download_dataset.py --all
        """,
    )
    parser.add_argument(
        "--dataset",
        choices=["cbis-ddsm", "mini-mias", "vindr-mammo"],
        help="Dataset a descargar y preparar",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Descargar CBIS-DDSM + Mini-MIAS y fusionarlos en un único split 70/15/15",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-descargar los ZIP aunque ya existan",
    )

    args = parser.parse_args()

    print("🏥 MammoAI - Descarga y preparación de Datasets")
    print("=" * 60)

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    dfs = []
    if args.dataset == "cbis-ddsm" or args.all:
        df = prepare_cbis_ddsm(force=args.force)
        if df is not None:
            dfs.append(df)
    if args.dataset == "mini-mias" or args.all:
        df = prepare_mini_mias(force=args.force)
        if df is not None:
            dfs.append(df)
    if args.dataset == "vindr-mammo":
        guide_vindr_mammo()

    if dfs:
        split_and_write(dfs)

    print_summary()


if __name__ == "__main__":
    main()
