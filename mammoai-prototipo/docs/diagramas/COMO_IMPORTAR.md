# Diagramas de MammoAI · cómo abrirlos y editarlos

Cada archivo `.mmd` es un diagrama en **Mermaid** (texto). Se puede importar y editar en varias herramientas.

| Archivo | Qué muestra |
|---|---|
| `01_roles_y_acceso.mmd` | Inicio de sesión, bloqueo por intentos y qué páginas ve cada rol |
| `02_flujo_estudio.mmd` | Vida completa de un estudio: llegada → análisis → lectura → revisión → publicación → paciente |
| `03_estacion_medica.mmd` | Uso de la estación médica: bandeja, visor, análisis, IA oculta, Grad-CAM, pre-reporte |
| `04_portal_paciente.mmd` | Portal del paciente: aprender, enviar estudio y leer el resumen publicado |
| `05_administracion_modelo.mmd` | Administración: cuentas, asignación, modelo activo y umbral, DICOM, copias, auditoría |
| `06_reentrenamiento_kaggle.mmd` | Reentrenamiento en Kaggle y criterio para aceptar o no el modelo nuevo |

## draw.io / diagrams.net (gratis, recomendado)
1. Abre <https://app.diagrams.net> (o la app de escritorio).
2. **Organizar → Insertar → Avanzado → Mermaid** (en inglés: *Arrange → Insert → Advanced → Mermaid*).
3. Pega el contenido del `.mmd` → **Insertar**.
4. Para editarlo como formas sueltas: selecciona el diagrama → clic derecho → **Editar** (o *Edit Data*), o expórtalo y vuelve a importarlo como SVG.

## Lucidchart
1. Abre un documento nuevo.
2. Busca la opción **Diagrama como código / Diagram as code** y elige **Mermaid** (según tu plan aparece en el panel lateral de formas o en *Insertar*).
3. Pega el contenido del `.mmd`.

Si tu plan de Lucidchart no tiene Mermaid: créalo en draw.io, exporta como **.vsdx** (*Archivo → Exportar como → VSDX*) e
impórtalo en Lucidchart (*Archivo → Importar → Visio*).

## Ver o exportar como imagen sin instalar nada
- <https://mermaid.live>: pega el código y descarga **PNG** o **SVG** (botón *Actions*).
- GitHub muestra los bloques Mermaid automáticamente si los pegas en un `.md` dentro de \`\`\`mermaid … \`\`\`.

Todos los archivos se validaron con Mermaid 11 (se renderizan sin errores).
