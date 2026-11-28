"""Pruebas locales (sin GPU ni Kaggle) de kaggle/kaggle_pipeline.py."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "kaggle"))
import kaggle_pipeline as kp  # noqa: E402


def _rsna_csv(tmp_path: Path) -> Path:
    filas = []
    for pid in range(60):
        cancer = 1 if pid < 15 else 0
        biopsy = 1 if 15 <= pid < 30 else cancer
        for k, (lat, view) in enumerate((("L", "CC"), ("L", "MLO"), ("R", "CC"), ("R", "MLO"))):
            filas.append({"site_id": 1, "patient_id": 1000 + pid, "image_id": 50000 + pid * 10 + k,
                          "laterality": lat, "view": view, "age": 55, "cancer": cancer, "biopsy": biopsy,
                          "density": "ABCD"[pid % 4]})
    p = tmp_path / "train.csv"
    pd.DataFrame(filas).to_csv(p, index=False)
    return p


def test_seleccion_rsna_tiene_las_tres_clases_y_pacientes_completos(tmp_path):
    sel = kp.seleccionar_rsna(_rsna_csv(tmp_path), n_normal=40, n_benigno=20, n_maligno=20)
    assert set(sel["label"]) == {0, 1, 2}
    assert sel.groupby("patient_id").size().eq(4).all()  # todas las vistas del paciente o ninguna
    assert sel["patient_id"].str.startswith("RSNA_").all()
    assert sel["dicom"].str.endswith(".dcm").all()
    assert set(sel["density"]) <= {0, 1, 2, 3}


def test_division_por_paciente_sin_fugas(tmp_path):
    sel = kp.seleccionar_rsna(_rsna_csv(tmp_path), 200, 200, 200)
    partes = kp.dividir_por_paciente(sel)
    pac = [set(partes[n]["patient_id"]) for n in ("train", "val", "test")]
    assert not (pac[0] & pac[1] or pac[0] & pac[2] or pac[1] & pac[2])
    assert sum(len(p) for p in partes.values()) == len(sel)


@pytest.mark.parametrize("ruta", [
    r"F:\proyect IA cancer\data\processed\cbis-ddsm\jpeg\a\1-1.png",
    "processed/cbis-ddsm/jpeg/a/1-1.png",
])
def test_reescribir_rutas_absolutas_y_relativas(tmp_path, ruta):
    csv = tmp_path / "s.csv"
    pd.DataFrame({"image_path": [ruta], "label": [1], "density": [-1], "patient_id": ["P_1"],
                  "laterality": ["L"]}).to_csv(csv, index=False)
    out = kp.reescribir_rutas(csv, Path("/kaggle/input/x/processed"))
    assert Path(out["image_path"][0]) == Path("/kaggle/input/x/processed/cbis-ddsm/jpeg/a/1-1.png")
    assert out["fuente"][0] == "CBIS"


def test_splits_v2_conservan_los_originales(tmp_path):
    proc = tmp_path / "processed"
    orig = tmp_path / "splits_originales"
    orig.mkdir()
    for n, k in (("train", 6), ("val", 3), ("test", 3)):
        filas = []
        for i in range(k):
            rel = f"cbis-ddsm/{n}_{i}.png" if i % 3 else f"mini-mias/{n}_{i}.png"
            (proc / rel).parent.mkdir(parents=True, exist_ok=True)
            (proc / rel).touch()
            filas.append({"image_path": f"processed/{rel}", "label": i % 3, "density": -1,
                          "patient_id": f"P_{n}_{i}", "laterality": "L"})
        pd.DataFrame(filas).to_csv(orig / f"{n}.csv", index=False)
    rsna = kp.seleccionar_rsna(_rsna_csv(tmp_path), 200, 200, 200)
    rsna["image_path"] = [str(tmp_path / f"r{i}.png") for i in range(len(rsna))]
    res = kp.construir_splits_v2(orig, proc, rsna, salida=tmp_path / "v2")
    for n in ("train", "val", "test"):
        o = pd.read_csv(tmp_path / "v2" / f"{n}_original.csv")
        assert len(o) == len(pd.read_csv(orig / f"{n}.csv"))
        assert (res[n]["fuente"] == "RSNA").any()
    assert (pd.read_csv(tmp_path / "v2" / "test_original.csv")["fuente"] != "RSNA").all()


def test_conversion_dicom_monochrome1(tmp_path, monkeypatch):
    pydicom = pytest.importorskip("pydicom")
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1.2"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(str(tmp_path / "x.dcm"), {}, file_meta=meta, preamble=b"\0" * 128)
    arr = np.tile(np.linspace(0, 4000, 64, dtype=np.uint16), (64, 1))
    ds.Rows, ds.Columns = arr.shape
    ds.SamplesPerPixel, ds.BitsAllocated, ds.BitsStored, ds.HighBit = 1, 16, 12, 11
    ds.PixelRepresentation, ds.PhotometricInterpretation = 0, "MONOCHROME1"
    ds.PixelData = arr.tobytes()
    ds.save_as(str(tmp_path / "x.dcm"), enforce_file_format=True)

    destino = tmp_path / "out" / "x.png"
    res = kp._procesar_una((str(tmp_path / "x.dcm"), str(destino), str(ROOT / "config" / "config.train_1024_v2.yaml")))
    assert res == str(destino) and destino.exists()
    import cv2
    img = cv2.imread(str(destino))
    assert img.shape == (1024, 1024, 3)
    assert img[:, :20].mean() > img[:, -20:].mean()  # MONOCHROME1 invertido: izquierda clara


def test_umbrales_y_metricas_con_la_regla_oficial():
    rng = np.random.default_rng(0)
    y = np.repeat([0, 1, 2], 100)
    probs = rng.dirichlet(np.ones(3), size=300)
    probs[np.arange(300), y] += 1.0
    probs /= probs.sum(1, keepdims=True)
    thr = kp._umbrales(probs, y)
    m = kp._metricas(probs, y, thr)
    assert m["sensitivity_maligno"] >= kp.META_SENS
    assert 0 < thr["Maligno"] < 1
    assert np.array(m["confusion_matrix"]).sum() == 300


def test_rsna_dir_y_buscar_en_montajes_distintos(tmp_path):
    for montaje in (tmp_path / "a" / "rsna-breast-cancer-detection",
                    tmp_path / "b" / "competitions" / "rsna-breast-cancer-detection"):
        (montaje / "train_images").mkdir(parents=True)
        (montaje / "train.csv").write_text("x", encoding="utf-8")
        raiz = montaje.parent if montaje.parent.name != "competitions" else montaje.parent.parent
        assert kp.rsna_dir(raiz) == montaje
    codigo = tmp_path / "a" / "datasets" / "usuario" / "mammoai-code-v2" / "kaggle"
    codigo.mkdir(parents=True)
    (codigo / "kaggle_pipeline.py").write_text("", encoding="utf-8")
    hallados = kp.buscar("kaggle_pipeline.py", tmp_path / "a")
    assert hallados == [codigo / "kaggle_pipeline.py"]
