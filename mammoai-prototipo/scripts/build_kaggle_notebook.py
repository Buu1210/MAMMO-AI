"""
Genera ``kaggle/mammoai_kaggle_v2.ipynb`` (el notebook que se sube a Kaggle).

Se escribe desde aquí para que las celdas queden versionadas como código.
Uso:
    python scripts/build_kaggle_notebook.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CELDAS = [
    ("markdown", """# MammoAI · Reentrenamiento v2 (Kaggle)

Sigue `kaggle/GUIA_KAGGLE.md`. Antes de correr:

1. **Settings → Accelerator: GPU T4** (no P100: no aprovecha fp16).
2. **Settings → Internet: On** (descarga los pesos ImageNet y librerías).
3. **Inputs**: `rsna-breast-cancer-detection` (competición), `mammoai-processed-1024` (imágenes CBIS/Mini-MIAS) y `mammoai-code-v2` (código).
4. Para **continuar** una sesión: agrega como input la salida (*Output*) de la versión anterior de este notebook.

Corre con **Save Version → Save & Run All (Commit)**: así sigue aunque cierres el navegador y la salida queda guardada.
El modelo desplegado (`best_model_1024_scratch.pth`) **no se toca**: todo se guarda como `best_model_1024_v2*`."""),
    ("code", """# Ajustes (cámbialos solo si hace falta)
N_NORMAL, N_BENIGNO, N_MALIGNO = 1200, 600, 900   # imágenes RSNA aprox. por clase
WORKERS = 4                                      # procesos para convertir DICOM
EVALUAR_Y_EMPAQUETAR = True                      # al terminar el entrenamiento"""),
    ("code", """!pip install -q loguru pylibjpeg pylibjpeg-openjpeg pylibjpeg-libjpeg"""),
    ("code", """import sys
from pathlib import Path

pipeline = next(p for d in Path('/kaggle/input').iterdir() if 'rsna' not in d.name for p in d.rglob('kaggle_pipeline.py'))
sys.path.insert(0, str(pipeline.parent))
import kaggle_pipeline as kp

work = kp.preparar_proyecto(codigo=pipeline.parent.parent)
cfg = kp.cargar_config(work)          # primera Config del kernel: la v2
import torch; print('GPU:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NO HAY GPU')"""),
    ("code", """# ¿Hay una sesión anterior como input? Entonces se continúa desde ahí.
reanudar = kp.restaurar_sesion_anterior(work)"""),
    ("code", """# Datos: RSNA (las 3 clases, para que la fuente no delate la clase) + splits v2
splits_v2 = work / 'data/splits_v2'
if not (splits_v2 / 'train.csv').exists():
    seleccion = kp.seleccionar_rsna(kp.rsna_dir() / 'train.csv', N_NORMAL, N_BENIGNO, N_MALIGNO)
    rsna = kp.preparar_rsna(seleccion, Path('/kaggle/working/rsna_png'), work, workers=WORKERS)
    processed_root = kp.encontrar('cbis-ddsm').parent       # carpeta que contiene cbis-ddsm y mini-mias
    splits_orig = kp.encontrar('splits_originales')        # splits actuales (vienen en el dataset de código)
    kp.construir_splits_v2(splits_orig, processed_root, rsna)
else:
    print('Splits v2 ya existen (sesión anterior): se reutilizan.')"""),
    ("code", """# Entrenamiento (se detiene solo a las ~11 h y guarda *_last.pth para continuar)
codigo = kp.entrenar(work, reanudar_desde=reanudar)
print('código de salida:', codigo)"""),
    ("code", """# Evaluación y veredicto (solo si el entrenamiento terminó, incluido SWA)
listo = (work / 'models/best_model_1024_v2_swa.pth').exists()
if EVALUAR_Y_EMPAQUETAR and listo:
    veredicto = kp.evaluar(work)
    kp.empaquetar(work)
else:
    print('Aún no terminó: guarda esta versión, agrega su Output como input y vuelve a correr para continuar.')"""),
]


def main() -> None:
    nb = {
        "cells": [
            {"cell_type": t, "metadata": {}, "source": s.splitlines(keepends=True),
             **({"outputs": [], "execution_count": None} if t == "code" else {})}
            for t, s in CELDAS
        ],
        "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                     "language_info": {"name": "python"}},
        "nbformat": 4, "nbformat_minor": 5,
    }
    out = ROOT / "kaggle" / "mammoai_kaggle_v2.ipynb"
    out.write_text(json.dumps(nb, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Notebook escrito en {out}")


if __name__ == "__main__":
    main()
