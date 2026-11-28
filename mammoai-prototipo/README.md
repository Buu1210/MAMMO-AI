# MammoAI — prototipo del proyecto MAMMO-AI

Aplicación web académica de **apoyo** para el análisis preliminar de mamografías. Clasifica cada imagen como
**normal o sospechosa** con un nivel de confianza, muestra un **mapa de calor Grad-CAM** con las zonas que más
influyeron y ofrece un **tutor con IA** para practicar la lectura crítica de los resultados.

> **Aviso.** MammoAI es una herramienta académica de apoyo. Sus resultados son preliminares, **no son un
> diagnóstico médico**, no confirman ni descartan cáncer y no recomiendan conductas clínicas. Siempre los revisa y
> decide un profesional de la salud. Los datos personales se tratan conforme a la Ley 1581 de 2012.

Este directorio es el prototipo funcional del repositorio [MAMMO-AI](../README.md): implementa los entregables
de modelo, aplicativo web, visualizador explicable y tutor que allí figuran como "pendientes de construcción", y
usa el diseño de base de datos aprobado (`database/mammo_ai_bd.sql`, PostgreSQL).

---

## Contenido

1. [La historia del proyecto](#1-la-historia-del-proyecto)
2. [El modelo que quedó y por qué](#2-el-modelo-que-quedó-y-por-qué)
3. [En qué acierta y en qué se equivoca la IA](#3-en-qué-acierta-y-en-qué-se-equivoca-la-ia)
4. [Cumplimiento de los requisitos del repositorio](#4-cumplimiento-de-los-requisitos-del-repositorio)
5. [Qué hace la aplicación](#5-qué-hace-la-aplicación)
6. [Arquitectura y carpetas](#6-arquitectura-y-carpetas)
7. [Base de datos PostgreSQL 18 portable](#7-base-de-datos-postgresql-18-portable)
8. [Seguridad](#8-seguridad)
9. [Instalación y ejecución](#9-instalación-y-ejecución)
10. [Datos de prueba](#10-datos-de-prueba)
11. [Pruebas automáticas](#11-pruebas-automáticas)
12. [Limitaciones conocidas](#12-limitaciones-conocidas)
13. [Datos, licencias y créditos](#13-datos-licencias-y-créditos)

---

## 1. La historia del proyecto

### 1.1 El punto de partida

El acta del proyecto pedía un clasificador de mamografías basado en *deep learning*, entrenado solo con datos
públicos, con una **sensibilidad de al menos 85 %** para detectar casos sospechosos, un visualizador Grad-CAM, un
aplicativo web y un tutor para fomentar el uso crítico de la IA.

Se trabajó con dos conjuntos públicos:

- **CBIS-DDSM**: mamografías con lesiones benignas y malignas verificadas por biopsia.
- **Mini-MIAS**: mamografías normales y con hallazgos.

Las imágenes se convirtieron a escala de grises, se mejoró el contraste con **CLAHE** y se dividieron en
entrenamiento, validación y prueba **por paciente**, para que ninguna paciente aparezca en dos conjuntos.

### 1.2 Primer modelo: GTX 1650, 512 px

El primer modelo se entrenó en el equipo del proyecto, con una **NVIDIA GTX 1650 de 4 GB**. La memoria obligó a
trabajar con imágenes de **512 × 512 px** y lotes pequeños (4 imágenes con acumulación de gradiente).

- Arquitectura: **EfficientNet-B3** preentrenada (aprendizaje por transferencia) con atención **CBAM** y dos
  salidas: clase (Normal, Benigno, Maligno) y densidad mamaria.
- Resultado en prueba: **sensibilidad para Maligno 76,4 %**, especificidad 54 %, AUC 0,729.

No alcanzaba la meta del 85 %. Con 512 px se pierde detalle fino (microcalcificaciones), y la GPU no daba para
más resolución.

### 1.3 Segundo paso: RTX 3060, 1024 px

Después tuvimos la oportunidad de entrenar en un equipo con **NVIDIA RTX 3060**, lo que permitió subir a
**1024 × 1024 px**. Se probaron dos caminos con el mismo protocolo de evaluación:

| Modelo (prueba, 507 imágenes) | Sensibilidad Maligno | Especificidad Maligno | AUC Maligno |
|---|---|---|---|
| 512 px re-evaluado con el mismo protocolo | 79,2 % | 55,3 % | 0,737 |
| 1024 px **ajustando el modelo de 512** (fine-tune) | 75,0 % | 77,3 % | 0,834 |
| 1024 px **entrenado desde el modelo base** (scratch) | 74,1 % | 78,7 % | **0,848** |

Con el punto de corte por defecto ninguno llegaba al 85 %. La clave fue **elegir el umbral en el conjunto de
validación** (nunca en el de prueba) con la regla de decisión `argmax_c(p_c / umbral_c)` y promediar la imagen con
su reflejo horizontal (TTA). Así, el modelo **1024 scratch** quedó en:

- **Sensibilidad Maligno 85,6 %** (cumple la meta), especificidad 63,9 %, AUC 0,848, en prueba.

También se evaluó un **ensamble** de los dos modelos de 1024: llegó a AUC 0,860 y 89,8 % de sensibilidad, con
62,5 % de especificidad. Se descartó para producción porque usa dos modelos (el doble de memoria y tiempo) para
una mejora pequeña, y la aplicación debía responder en menos de 10 segundos también en equipos sin GPU.

### 1.4 El sesgo que descubrimos

Al revisar los errores apareció un problema de los datos: **todas las imágenes Normal provienen de Mini-MIAS**,
y las de CBIS-DDSM son todas benignas o malignas. El modelo puede aprender a reconocer *la fuente* de la imagen y
no solo la patología. La evidencia:

- En prueba, de 22 estudios **anormales de Mini-MIAS**, el modelo predijo **Normal en 19**.
- Dentro de Mini-MIAS, la AUC normal vs. anormal es solo **0,62**.

Lo documentamos como limitación y la aplicación lo advierte cada vez que la IA sugiere Normal.

### 1.5 Tercer intento: Kaggle con RSNA

Para romper ese sesgo se preparó un reentrenamiento en **Kaggle** (GPU T4 × 2) agregando casos del concurso
**RSNA Screening Mammography** de las tres clases, divididos por paciente y sin tocar los conjuntos originales
de validación y prueba. Se usó la misma arquitectura a 1024 px, con SWA (promedio de pesos) y puntos de control
para poder reanudar.

Antes de entrenar se fijaron los criterios para aceptar el modelo nuevo: sensibilidad ≥ 85 %, especificidad
mayor que la del modelo de la 3060 y AUC dentro de Mini-MIAS ≥ 0,75. El resultado (prueba original):

| Modelo | Sensibilidad | Especificidad | AUC | Mini-MIAS anormales → Normal | AUC dentro de Mini-MIAS |
|---|---|---|---|---|---|
| **RTX 3060 (actual)** | 85,6 % | **63,9 %** | 0,848 | 19/22 | 0,62 |
| Kaggle v2 | 92,6 % | 52,6 % | 0,875 | 19/22 | 0,66 |
| Kaggle v2 + SWA | 97,2 % | 30,2 % | 0,875 | 14/22 | 0,70 |

El modelo de Kaggle detectaba más casos malignos, pero a costa de **muchas más falsas alarmas**, y **no corrigió
el sesgo de Mini-MIAS**, que era su objetivo. No cumplió los criterios, así que **no se adoptó**.

### 1.6 Por qué quedó el modelo de la RTX 3060 y qué pasó con los demás

| Modelo | Decisión | Motivo |
|---|---|---|
| 512 px (GTX 1650) | Retirado | No llega al 85 % de sensibilidad; superado en todas las métricas por los de 1024. Sus métricas se conservan como evidencia. |
| 1024 fine-tune (RTX 3060) | Retirado | AUC menor que el scratch y no llega al 85 % con el umbral elegido en validación. |
| Ensamble 1024 | No desplegado | Mejora pequeña a cambio del doble de memoria y tiempo de respuesta. |
| Kaggle v2 y v2 + SWA | Rechazados | Más falsas alarmas y el sesgo de Mini-MIAS sin resolver. |
| **1024 scratch (RTX 3060)** | **En uso** | Único que cumple la meta de sensibilidad con la mejor especificidad y un tiempo de respuesta bajo. |

Los pesos de los modelos retirados se eliminaron del proyecto para no confundir cuál es el oficial. Sus métricas
siguen en `outputs/evaluation/` (`metrics_512.json`, `metrics_best_model_1024.json`, `ensemble_1024.json`).

### 1.7 De modelo a aplicación

Con el modelo definido se construyó el sistema completo: estación médica con visor, Grad-CAM y pre-reporte;
flujo de revisión y publicación por el profesional; portal del paciente; tutor gamificado; administración con
auditoría; API autenticada; base de datos PostgreSQL con el diseño aprobado; y una revisión de seguridad con
**OWASP ZAP** cuyos hallazgos se corrigieron con parches documentados (sección 8).

---

## 2. El modelo que quedó y por qué

| Característica | Valor |
|---|---|
| Archivo | `models/best_model_1024_scratch.pth` (no se sube a git) + `best_model_1024_scratch.serving.json` (manifiesto con SHA-256) |
| Arquitectura | EfficientNet-B3 (timm) + CBAM, cabezas de clase (3) y densidad (4) |
| Entrada | 1024 × 1024 px, CLAHE, normalización ImageNet |
| Decisión | `argmax_c(p_c / umbral_c)` con umbrales Normal 0,3783 · Benigno 0,4585 · Maligno 0,34 (elegidos en validación) |
| TTA | Promedio de la imagen y su reflejo horizontal |
| Prueba (507 imágenes) | Sensibilidad Maligno **85,6 %** · especificidad 63,9 % · AUC 0,848 · F1 macro 0,716 |
| Clasificación preliminar | **Sospechosa** si la clase decidida es Benigno o Maligno; confianza = 1 − P(Normal) |
| Tiempo de respuesta | Mediana 1,5 s en GPU GTX 1650; p95 4,4 s solo con CPU (`outputs/evaluation/latencia_analisis*.json`) |

## 3. En qué acierta y en qué se equivoca la IA

Matriz de confusión en prueba (filas = realidad, columnas = predicción de la IA):

| Real \ IA | Normal | Benigno | Maligno |
|---|---|---|---|
| **Normal** (31) | **31** | 0 | 0 |
| **Benigno** (260) | 16 | **139** | 105 |
| **Maligno** (216) | 3 | 28 | **185** |

**Le va bien:**

- **Detecta la mayoría de los malignos:** 185 de 216 (85,6 %). Solo 3 malignos se clasificaron como Normal.
- **Separa lo anormal de lo normal en CBIS-DDSM:** nunca llamó Normal a un caso de CBIS-DDSM.
- **Mapa Grad-CAM:** señala en general la región de la lesión, útil para orientar la lectura.

**Se equivoca:**

- **Benigno contra Maligno:** 105 de 260 benignos se marcaron como malignos. Es una consecuencia buscada del umbral
  (priorizar no perder malignos), pero genera falsas alarmas que el profesional debe descartar.
- **Anormales de Mini-MIAS:** casi siempre los llama Normal (19 de 22) por el sesgo de fuente. Una predicción Normal
  **no descarta** hallazgos.
- **Densidad mamaria:** la estimación acierta cerca del azar; se muestra como experimental y no se usa en decisiones.

En los datos de prueba sembrados en la aplicación (30 estudios revisados con la etiqueta verificada del conjunto
público), la IA coincidió en 22. Los 8 desacuerdos fueron justamente de esos tipos: 4 normales para casos benignos
de Mini-MIAS, 3 malignos que eran benignos y 1 benigno que era maligno.

## 4. Cumplimiento de los requisitos del repositorio

Requisitos de la [matriz de trazabilidad](../docs/matriz-trazabilidad.md):

| Req. | Qué pide | Cómo se cumple | Evidencia |
|---|---|---|---|
| 1.1 | Clasificar con deep learning, sensibilidad ≥ 85 % en prueba | EfficientNet-B3 + CBAM, 85,6 % | `outputs/evaluation/metrics.json` |
| 2.1 | Cargar imágenes y ver una de dos categorías con confianza | Carga PNG/JPG/TIFF/DICOM; bloque "Normal / Sospechosa" con confianza | `tests/test_requisitos_repo.py` |
| 3.1 | Mapa Grad-CAM | Visor con opacidad ajustable y pre-reporte | Estación médica |
| 4.1 | Resultado en menos de 10 s | Mediana 1,5 s (GPU), p95 4,4 s (CPU); la vista `v_tiempo_respuesta` da 100 % < 10 s | `scripts/benchmark_latency.py` |
| 5.1 | Tutor gamificado con casos en los que la IA falla | 102 escenarios (de validación, no del test), retroalimentación y puntaje | Página Tutor |
| 6.1 | Solo datos públicos | CBIS-DDSM y Mini-MIAS; RSNA solo se usó en Kaggle y no está en el modelo final | Sección 13 |
| 7.1 | Herramienta de apoyo, no diagnóstico | Avisos en todas las páginas y en el PDF; sin recomendaciones clínicas automáticas | `tests/test_requisitos_repo.py` |
| 8.1 | Documentación y repositorio versionado | Este README, manual de usuario, diagramas, historial en git | `docs/` |
| 9.1 | Requisitos con evidencia de prueba | 107 pruebas automáticas + escaneo ZAP | Sección 11 |

## 5. Qué hace la aplicación

| Rol | Puede |
|---|---|
| **Superadministrador** | Se crea en la configuración inicial. Puede todo lo de administración y es el único que crea, edita, desactiva o cambia la contraseña de cuentas administradoras (y de otros superadministradores) |
| **Administrador** | Gestionar cuentas no administradoras, asignar estudios, elegir modelo y umbral, copias, auditoría |
| **Médico** | Leer estudios, revelar la IA, ver Grad-CAM, generar el pre-reporte, revisar y publicar el resumen para la paciente |
| **Operador** | Cargar estudios y usar el visor (no firma ni publica) |
| **Auditor** | Consultar actividad y métricas sin modificar nada |
| **Paciente** | Enviar su estudio, aprender sobre la mamografía y leer el resumen que publicó su profesional |

Páginas: **Inicio**, **Portal del paciente**, **Estación médica**, **Revisión y publicación**, **Comparación bilateral**,
**Actividad y métricas**, **Tutor de IA** y **Administración**.

Flujo de un estudio: llega (portal o estación) → la IA lo analiza (oculta hasta que el médico la revela) → el médico
lee la imagen y registra su revisión → publica un resumen en lenguaje claro → la paciente lo ve en su portal. Cada
paso queda en la auditoría, que es de solo inserción.

La guía paso a paso de cada página está en [`docs/MANUAL_USUARIO.md`](docs/MANUAL_USUARIO.md); los diagramas de
flujo (importables en draw.io o Lucidchart) en [`docs/diagramas/`](docs/diagramas/) y una versión ilustrada en
[`docs/flujos_mammoai.html`](docs/flujos_mammoai.html).

## 6. Arquitectura y carpetas

Arquitectura en capas: **presentación** (Streamlit), **servicios** (FastAPI + lógica clínica), **modelo** (PyTorch)
y **datos** (PostgreSQL + almacenamiento de archivos; la base solo guarda rutas y huellas SHA-256).

```
app/                 Interfaz web (Streamlit) y API (FastAPI)
  run_web.py         Arranque seguro de la web (cabeceras de seguridad)
  api.py             API REST autenticada (JWT + roles)
  pages/             Portal, estación médica, revisión, bilateral, métricas, tutor, administración
src/                 Lógica: modelo, entrenamiento, evaluación, Grad-CAM, flujo clínico, auth, BD, reportes
database/            mammo_ai_bd.sql (diseño oficial), schema.sql (tablas de la app), seed/ (escenarios del tutor)
config/              config.yaml (base) y configuraciones de entrenamiento 1024 y Kaggle
kaggle/              Pipeline y guía del reentrenamiento en Kaggle
scripts/             Utilidades: PostgreSQL portable, siembra, latencia, escaneo ZAP, evaluación, manifiestos
security/            Parches de seguridad y reportes de OWASP ZAP
tests/               Pruebas automáticas (pytest)
docs/                Manual de usuario, diagramas y guía ilustrada
main.py              CLI de entrenamiento y evaluación
```

No se suben a git: datos (`data/`), pesos (`models/*.pth`), base de datos (`data/pgdata/`), estudios
(`outputs/clinical/`), herramientas portables (`tools/`), `.env` ni credenciales (`config/*.local.*`).

## 7. Base de datos PostgreSQL 18 portable

- PostgreSQL **18.7** con los binarios oficiales de EnterpriseDB, sin instalador ni permisos de administrador.
- Escucha solo en `127.0.0.1:5433`.
- Esquema `mammo_ai`: el diseño aprobado del repositorio (12 tablas y 3 vistas), aplicado tal cual.
- Esquema `public`: tablas propias de la aplicación (cuentas, estudios, auditoría, configuración).
- La aplicación se conecta con el rol `mammo_app` (mínimo privilegio); la auditoría no admite cambios ni borrados.

```powershell
python scripts\pg_portable.py setup     # primera vez: binarios, clúster, BD y esquema oficial
python scripts\pg_portable.py start     # iniciar  (stop | status | backup | psql)
```

## 8. Seguridad

Se escaneó la API y la web con **OWASP ZAP 2.17** (escaneo activo autenticado de la API a partir de su OpenAPI y
escaneo pasivo de la web), se auditó el código y las dependencias (`pip-audit`), y cada brecha se cerró con un
parche con nombre propio. El detalle, con antes y después, está en
[`security/PARCHES_SEGURIDAD.md`](security/PARCHES_SEGURIDAD.md).

Controles principales: contraseñas con scrypt y política única, bloqueo tras 5 intentos, MFA opcional (TOTP),
sesión de 8 h, roles verificados en cada página y cada acción, JWT con clave obligatoria por entorno, CORS
cerrado, cabeceras de seguridad (CSP, anti-clickjacking, nosniff), auditoría de solo inserción, desidentificación
DICOM y rutas de archivos confinadas al almacenamiento protegido.

## 9. Instalación y ejecución

### 9.1 Qué descargar además del código

El repositorio tiene el código, la documentación y las listas de datos (`data/splits/`), pero **no** el modelo
ni las imágenes, por tamaño y por las licencias de los conjuntos de datos.

| Qué | Dónde | Dónde ponerlo |
|---|---|---|
| Modelo (148 MB) y su manifiesto | [Release `modelo-v1`](https://github.com/Buu1210/MAMMO-AI/releases/tag/modelo-v1) | `mammoai-prototipo/models/` |
| Imágenes (3,9 GB: 3.425 PNG procesados + 507 originales del conjunto de prueba) | Carpeta compartida del equipo (`mammoai_imagenes.zip`) | Descomprimir dentro de `mammoai-prototipo/` (crea `data/processed` y `data/raw`) |
| Imágenes desde la fuente oficial (alternativa) | [CBIS-DDSM](https://www.cancerimagingarchive.net/collection/cbis-ddsm/) y [Mini-MIAS](http://peipa.essex.ac.uk/info/mias.html) | `data/raw/`; luego `python main.py preprocess` |

Sin las imágenes la app funciona para analizar estudios nuevos, pero el tutor y los datos de demostración
necesitan `data/processed` y `data/raw`. El zip se arma con `python scripts/empaquetar_imagenes.py`.

### 9.2 Verificar la instalación

Un solo comando revisa Python, dependencias, modelo (con su huella SHA-256), imágenes, base de datos y
configuración inicial, y dice qué falta y cómo arreglarlo:

```powershell
.\.venv\Scripts\python scripts\verificar_instalacion.py --descargar-modelo --extraer-imagenes --pruebas
```

`--descargar-modelo` baja el modelo del Release si falta; `--extraer-imagenes` busca `mammoai_imagenes.zip`
en cualquier carpeta del proyecto y lo descomprime donde corresponde; `--pruebas` corre las 107 pruebas.

### 9.3 Si la página de Inicio muestra "This app has encountered an error"

Le pasa a una base creada antes de la corrección del 28/11/2026: el catálogo de modelos y escenarios del
tutor quedó vacío (lo registra el dueño de la base, no la app). Se arregla sin perder nada:

```powershell
git pull
.\.venv\Scripts\python scripts\pg_portable.py catalogo
```

Luego reinicia la web. Las credenciales de PostgreSQL de **cada equipo** están en su propio
`config/postgres.local.txt`; para probarlas: `.\.venv\Scripts\python scripts\pg_portable.py psql`.

### 9.4 Requisitos y pasos

**Requisitos:** Windows 10/11 de 64 bits, **Python 3.12** y el **Visual C++ Redistributable 2015-2022** (lo
necesita PostgreSQL). Una GPU NVIDIA es opcional: sin ella todo funciona en CPU.

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

Primera vez en un equipo nuevo (instalación desde cero):

```powershell
.\.venv\Scripts\python scripts\pg_portable.py setup
.\.venv\Scripts\python app\run_web.py
```

Al abrir la web con la base vacía aparece la **configuración inicial**:

1. **Paso 1 – Superadministrador.** Pide el *código de instalación* que la app genera en
   `config/codigo_instalacion.local.txt` (solo lo puede leer quien tiene acceso al equipo; se borra al usarse),
   un usuario y una contraseña segura (12+ caracteres, mayúsculas, minúsculas, número y símbolo).
2. **Paso 2 – Primer administrador.** Con la sesión del superadministrador se crea la primera cuenta de
   administración.

Después, la aplicación funciona normalmente: médicos, operadores, auditores y pacientes se crean desde
**Administración → Usuarios y accesos** (los pacientes también pueden registrarse por la API).

Opcional, solo para demostraciones: `.\.venv\Scripts\python scripts\seed_demo.py` carga cuentas, estudios y
sesiones del tutor de prueba (sección 10).

Uso diario:

```powershell
.\.venv\Scripts\python scripts\pg_portable.py start
.\.venv\Scripts\python app\run_web.py
```

La web queda en <http://localhost:8501>. La API (opcional) se inicia con
`.\.venv\Scripts\python -m uvicorn app.api:app --port 8000`.

Para presentar en otro equipo con los mismos datos, basta copiar la carpeta completa (sin `.venv`), crear el
entorno virtual como arriba y ejecutar `pg_portable.py start`. Las rutas de los estudios son relativas, así que la
carpeta puede estar en cualquier unidad.

### 9.5 Con Docker (alternativa sin instalar Python ni PostgreSQL)

Requiere Docker Desktop. Levanta tres contenedores: **db** (PostgreSQL 18 oficial con `database/mammo_ai_bd.sql`),
**init** (registra el catálogo de modelos y escenarios) y **web** (la aplicación, inferencia en CPU). El modelo y
las imágenes no van dentro de la imagen: se leen de `models/` y `data/` del equipo (descárgalos como en 9.1).

```powershell
python scripts\docker_env.py
docker compose --env-file docker\docker.env up -d --build
```

La web queda en <http://localhost:8501> (solo en este equipo). Comandos útiles:

| Para | Comando |
|---|---|
| Ver el código de instalación (configuración inicial) | `docker compose --env-file docker\docker.env exec web cat config/codigo_instalacion.local.txt` |
| Cargar los datos de demostración | `docker compose --env-file docker\docker.env exec web python scripts/seed_demo.py` |
| Ver los registros | `docker compose --env-file docker\docker.env logs -f web` |
| Encender también la API | `docker compose --env-file docker\docker.env --profile api up -d` |
| Apagar (conserva los datos) | `docker compose --env-file docker\docker.env down` |
| Borrar todo, incluida la base | `docker compose --env-file docker\docker.env down -v` |

`docker/docker.env` guarda las contraseñas generadas al azar y no se sube a git. La base de Docker es
independiente de la base portable de `pg_portable.py`.

Si la construcción falla con `CERTIFICATE_VERIFY_FAILED`, el antivirus o la red inspeccionan HTTPS: deja su
certificado raíz en `docker/certs/` (ver `docker/certs/LEEME.txt`). Si Docker Desktop se cierra solo al
construir, limita su memoria con `%USERPROFILE%\.wslconfig` (`[wsl2]`, `memory=4GB`, `swap=8GB`) y ejecuta
`wsl --shutdown`.

### 9.6 En la nube (Hugging Face Spaces + Neon)

Sitio privado (contraseña general + cuentas con rol) con la app en un Space de Docker y la base en Neon. Al
arrancar descarga el modelo del Release, crea el esquema oficial, registra el catálogo y trae las imágenes del
tutor desde un dataset privado (`scripts/arranque_nube.py`). Guía paso a paso:
[`docs/DESPLIEGUE_NUBE.md`](docs/DESPLIEGUE_NUBE.md).

## 10. Datos de prueba

`scripts/seed_demo.py` crea, usando el flujo real de la aplicación y el modelo de verdad: 1 superadministrador,
5 administradores, 10 médicos, 30 pacientes, 45 estudios (pendientes, analizados, revisados y publicados) y
sesiones del tutor. Las cuentas son ficticias (`@mammoai-demo.test`) y las imágenes salen del conjunto de prueba
público. Las contraseñas se generan al azar y se guardan solo en `config/credenciales_demo.local.md`, que no se
sube al repositorio.

## 11. Pruebas automáticas

```powershell
.\.venv\Scripts\python -m pytest tests -q
```

107 pruebas: preprocesamiento, modelo, pipeline de Kaggle, flujo clínico, roles, bloqueo de cuentas, requisitos
2.1 / 4.1 / 7.1, superadministrador, rutas portables, configuración inicial y parches de seguridad.

## 12. Limitaciones conocidas

- Sesgo de fuente: las imágenes Normal provienen solo de Mini-MIAS (sección 1.4).
- Muchas falsas alarmas entre benignos (sección 3).
- La densidad estimada es experimental.
- La equivalencia BI-RADS que muestra la app es una regla heurística, no una evaluación radiológica.
- El modelo no se ha validado con población colombiana ni en un entorno clínico real.

## 13. Datos, licencias y créditos

- **CBIS-DDSM** — The Cancer Imaging Archive, licencia CC BY 3.0.
- **Mini-MIAS** — Mammographic Image Analysis Society, uso académico.
- **RSNA Screening Mammography** — usado solo dentro de Kaggle para el experimento descartado; no se distribuye.

Las imágenes no se incluyen en el repositorio; cada conjunto mantiene sus propias condiciones de uso.

Universidad Santiago de Cali · Gestión de Proyectos de TI (GPT01) · 2026B · Equipo MAMMO-AI.
