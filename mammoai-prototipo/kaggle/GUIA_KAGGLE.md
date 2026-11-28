# Guía: reentrenar MammoAI v2 en Kaggle

Esta guía deja listo el reentrenamiento **sin tocar el modelo desplegado** (`best_model_1024_scratch.pth`).
El modelo nuevo se llama `best_model_1024_v2*.pth` y solo reemplaza al actual si cumple los criterios del final.

**Qué mejora:** agrega mamografías de **RSNA** de las tres clases (normal, benigno, maligno) para que el modelo deje de usar
la fuente Mini-MIAS como atajo para "Normal" (hoy marca como Normal 19 de 22 anormales de Mini-MIAS), quita el peso de la
cabeza de densidad (33 %, azar) y promedia los pesos al final (SWA).

**Tiempo estimado:** 1 sesión para preparar datos y empezar, y 1–2 sesiones más de entrenamiento
(Kaggle da 30 h de GPU por semana y cada sesión dura máximo 12 h; el notebook se detiene solo a las 11 h y guarda su progreso).

---

## 0. Una sola vez: preparar tu cuenta de Kaggle

1. Entra a <https://www.kaggle.com> con tu cuenta.
2. **Verifica tu teléfono** (Settings → Phone verification). Sin esto no hay GPU ni Internet en los notebooks.
3. Abre la competición **RSNA Screening Mammography Breast Cancer Detection**
   (<https://www.kaggle.com/competitions/rsna-breast-cancer-detection>) → pestaña **Data** → **Join competition / I understand and accept**.
   Tienes que aceptar sus reglas tú mismo; sin eso el notebook no ve los datos.
   Las reglas permiten usar los datos para investigación no comercial: **no publiques ni compartas las imágenes RSNA** fuera de Kaggle.

## 1. En tu PC: armar el paquete de código

En `F:\proyect IA cancer`:

```powershell
.\.venv\Scripts\python.exe scripts\build_kaggle_package.py --usuario TU_USUARIO_KAGGLE
```

Crea `kaggle_upload\mammoai-code-v2\` (≈1 MB): código, config v2, el notebook y los splits actuales.
**No** contiene pesos, imágenes, la base de datos ni credenciales (el script lo verifica y se detiene si encuentra alguno).

## 2. En Kaggle: subir los dos datasets (privados)

**a) Código** → *Datasets → New Dataset* → arrastra **la carpeta** `kaggle_upload\mammoai-code-v2` →
título `mammoai-code-v2` → **Private** → *Create*.

**b) Imágenes CBIS-DDSM / Mini-MIAS (1024 px)**
- Primero mira *Your Work → Datasets*: si ya existe **`mammoai-processed-1024`** (se subió en noviembre), **úsalo, no lo subas otra vez**.
- Si no existe: *New Dataset* → sube `F:\proyect IA cancer\outputs\kaggle_pkg\mammoai_kaggle_data.zip` (2.9 GB) →
  título `mammoai-processed-1024` → **Private**. Kaggle lo descomprime solo.

## 3. En Kaggle: crear el notebook

1. *Code → New Notebook → File → Import Notebook* → sube `kaggle_upload\mammoai-code-v2\kaggle\mammoai_kaggle_v2.ipynb`.
2. Panel derecho **Session options / Settings**:
   - **Accelerator: GPU T4 x2** (o T4). No uses P100: es más lenta para esta red.
   - **Internet: On.**
   - **Persistence: Files only** (opcional; ayuda si se reinicia).
3. **Add Input** (panel derecho):
   - Competición `rsna-breast-cancer-detection`.
   - Tu dataset `mammoai-processed-1024`.
   - Tu dataset `mammoai-code-v2`.

## 4. Correr la primera sesión

Arriba a la derecha: **Save Version → Save & Run All (Commit) → Save**.
Así corre en segundo plano aunque cierres el navegador, y la salida queda guardada.

Qué hace (lo ves en el log de la versión):
1. Copia el código y carga la config v2.
2. Elige ~2 700 imágenes RSNA (1 200 normales, 600 benignas, 900 malignas, por paciente) y las convierte
   con **el mismo preprocesamiento de la app** (≈30–60 min).
3. Arma los splits v2: CBIS/Mini-MIAS **en su split original** (el test original sigue siendo comparable) + RSNA dividido por paciente.
4. Entrena hasta ~11 h y guarda `best_model_1024_v2_last.pth`.

## 5. Continuar en otra sesión (si no terminó)

El log dirá **"Entrenamiento PAUSADO"**. Entonces:
1. En el notebook: **Add Input → Your Work / Notebook Output** → elige **la salida de la última versión de este mismo notebook**.
2. **Save Version → Save & Run All** otra vez.

El notebook encuentra el progreso, **no vuelve a convertir RSNA** y sigue desde la época exacta en que se detuvo.
Repite hasta que el log diga **"Entrenamiento COMPLETO (SWA listo)"**.

## 6. Resultado y veredicto

Al terminar, la última celda evalúa y escribe en el log, para `best_model_1024_v2.pth` y `best_model_1024_v2_swa.pth`:

- Sensibilidad / especificidad / AUC de Maligno en validación, en el test v2 y en el **test original**
  (comparable con el modelo actual: 85.65 % / 63.92 % / 0.848).
- Sesgo Mini-MIAS: anormales predichos Normal (antes 19/22) y AUC dentro de Mini-MIAS (antes 0.62).
- **ACEPTADO** solo si cumple **todo**:
  - sensibilidad de Maligno ≥ 85 % en validación, test v2 y test original;
  - especificidad en el test original mayor que 63.92 %;
  - AUC dentro de Mini-MIAS ≥ 0.75.

Si dice **NO ACEPTADO**, no hagas nada más: el modelo actual se queda.

## 7. Traer el modelo a tu PC (solo si fue ACEPTADO)

1. En la versión terminada: pestaña **Output** → descarga **`entrega_v2.zip`** (modelos v2, métricas, veredicto, historial y splits; sin imágenes).
2. Descomprímelo en una carpeta temporal y copia:
   - el modelo aceptado (`models\best_model_1024_v2_swa.pth` o `models\best_model_1024_v2.pth`) a `F:\proyect IA cancer\models\`;
   - su `outputs\evaluation\metrics_best_model_1024_v2*.json` a `F:\proyect IA cancer\outputs\evaluation\`.
3. Genera su manifiesto (solo inferencia en la GTX 1650; verifica contra el test original local):

   ```powershell
   .\.venv\Scripts\python.exe scripts\build_serving_manifest.py --model best_model_1024_v2_swa.pth --size 1024 --metrics outputs\evaluation\metrics_best_model_1024_v2_swa.json --verify-test
   ```

   La línea *Verificación test* debe coincidir con lo que dijo Kaggle.
4. Regístralo en el catálogo de modelos (el panel no deja activar un modelo sin registro):

   ```powershell
   .\.venv\Scripts\python.exe scripts\update_db_model.py --version effnet-b3-1024-v2-swa --pesos models/best_model_1024_v2_swa.pth --metrics outputs\evaluation\metrics_best_model_1024_v2_swa.json
   ```

5. Entra a la app como admin → **Administración → Configuración del sistema** → elige el modelo v2,
   el umbral que dio Kaggle, escribe el motivo y aplica. Queda registrado en la auditoría y se puede volver atrás desde el mismo panel.

## Problemas frecuentes

| Mensaje | Qué hacer |
|---|---|
| `No se encontró 'cbis-ddsm'` | Falta el dataset de imágenes como input (paso 3.3). |
| `No se encontró 'splits_originales'` | Falta el dataset de código como input, o lo subiste sin regenerarlo (paso 1). |
| `.../rsna-breast-cancer-detection/train.csv` no existe | No aceptaste las reglas de la competición (paso 0.3) o no la agregaste como input. |
| `NO HAY GPU` | Settings → Accelerator → GPU T4. Verifica tu teléfono si no aparece. |
| Error al descargar pesos / `pip` | Settings → Internet: On. |
| `CUDA out of memory` | En `config/config.train_1024_v2.yaml` baja `batch_size: 8` a `4` y pon `gradient_accumulation_steps: 2`; regenera el paquete (paso 1) y sube una nueva versión del dataset de código. |
| `La Config ya estaba cargada con otro archivo` | *Run → Restart & clear outputs* y corre de nuevo desde arriba. |
