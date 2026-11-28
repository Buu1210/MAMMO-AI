# MammoAI · Manual de uso de la plataforma web

> **Qué es MammoAI.** Una herramienta de **investigación y apoyo** para leer mamografías. La IA sugiere; **el profesional
> interpreta y decide**. No es un diagnóstico autónomo, no confirma ni descarta cáncer y la paciente solo ve lo que su
> profesional revisó y publicó.

Diagramas de estos flujos: carpeta [`docs/diagramas/`](diagramas/) (código Mermaid importable en Lucidchart y draw.io;
ver [`docs/diagramas/COMO_IMPORTAR.md`](diagramas/COMO_IMPORTAR.md)).

---

## 1. Roles y qué puede hacer cada uno

| Rol | Para qué existe | Páginas a las que entra |
|---|---|---|
| **Paciente** | Enviar su estudio y leer el resumen que publica su profesional | Inicio · Portal del paciente |
| **Médico** | Leer estudios con apoyo de la IA, firmar su dictamen y publicar un resumen para la paciente | Estación médica · Comparación bilateral · Actividad y métricas · **Revisión y publicación** · Tutor de IA |
| **Operador** | Cargar y analizar estudios (técnico/apoyo); no firma ni publica | Estación médica · Comparación bilateral · Actividad y métricas · Tutor de IA |
| **Auditor** | Revisar actividad y calidad sin tocar estudios | Actividad y métricas · Tutor de IA |
| **Administrador** | Cuentas, asignación de estudios, modelo de IA activo, copias de seguridad y auditoría | Estación médica · Comparación bilateral · Actividad y métricas · Tutor de IA · **Administración** |

Reglas que aplican a todos:

- Cada página comprueba tu rol **en cada clic**, no solo al entrar. Si tu rol cambia o tu cuenta se desactiva, pierdes el acceso al instante.
- La sesión dura **8 horas**; después vuelve a pedir usuario y contraseña.
- **5 intentos fallidos** de contraseña o código bloquean la cuenta **15 minutos** (también desde otra pestaña o la API).
- Todo lo importante (entrar, salir, analizar, revisar, publicar, descargar, cambiar permisos o modelo) queda en la **auditoría**, que no se puede editar ni borrar.

---

## 2. Entrar a la plataforma

**Primer arranque (instalación nueva).** Si la base de datos está vacía, cualquier página privada muestra la
*Configuración inicial*:

1. **Paso 1 – Superadministrador:** escribe el *código de instalación* que está en
   `config/codigo_instalacion.local.txt` del equipo donde corre la app, elige usuario y una contraseña segura
   (12+ caracteres con mayúsculas, minúsculas, número y símbolo). El código se borra al usarse.
2. **Paso 2 – Primer administrador:** con la sesión del superadministrador, crea la primera cuenta de administración.

Desde ahí la plataforma funciona normalmente. Solo el superadministrador puede crear o modificar cuentas
administradoras; la administración crea las de médicos, operadores, auditores y pacientes.

**Uso diario:**

1. Abre la página de **Inicio**. Elige tu puerta: *Portal del paciente*, *Estación médica* o *Administración*.
2. Escribe **usuario** y **contraseña**.
3. Si tu cuenta tiene **verificación en dos pasos**, escribe el código de 6 dígitos de tu app autenticadora
   (en el portal del paciente está dentro de *¿Usas código de verificación?*).
4. El menú lateral muestra solo las páginas de tu rol. Abajo ves *Sesión: usuario · rol* y el botón **Cerrar sesión**.

Las cuentas profesionales las crea **administración**. Las de paciente también se crean desde administración (o por la API de registro, que solo permite rol paciente).

---

## 3. Paciente · Portal del paciente

**Para qué:** enviar tu mamografía a un profesional y leer, en lenguaje claro, lo que él revisó.

### Pestaña *Aprender y resolver dudas* (sin iniciar sesión)
- **Densidad mamaria**: un selector A–D explica cada tipo. Es educativo: **no calcula tu densidad**.
- **Preguntas frecuentes**: qué significa "requiere valoración", qué es un hallazgo benigno, cada cuánto repetir el control, quién ve tu estudio, por qué tu resultado está pendiente.

### Pestaña *Mi estudio* (con tu cuenta)
**Enviar un estudio**
1. Arrastra tu mamografía (PNG, JPG, TIFF o DICOM, hasta 100 MB).
2. Revisa la vista previa.
3. Elige el **profesional que la revisará**.
4. Marca *Este estudio es mío y autorizo su almacenamiento y revisión*. La imagen puede tener datos personales y se guarda en el servidor.
5. **Enviar para revisión**. Verás *Estudio #N recibido*.

**Mis estudios**
- Elige el estudio en la lista (fecha en hora de Colombia).
- **Pendiente de revisión profesional**: aún no hay resumen. La IA **nunca** se publica sola.
- **Revisado y publicado**: un recuadro de color con el titular (*Sin hallazgos sospechosos*, *Hallazgo benigno* o *Tu estudio necesita valoración especializada*), el resumen y **Tu siguiente paso**, firmado por tu profesional.
- **Preparar resumen de una página** → **Descargar PDF**: para llevarlo a tu consulta. Si aún está pendiente, descargas un **comprobante de recepción**.
- **Actualizar mis estudios** para ver cambios recientes.

---

## 4. Médico y operador · Estación médica

**Para qué:** abrir un estudio, explorarlo en el visor, correr la IA y obtener mapa de activación y pre-reporte.

### Abrir o cargar un estudio (panel *Bandeja de estudios / nueva imagen*)
- **Estudios asignados**: elige uno y **Abrir en el visor**.
- **Cargar nueva imagen**:
  1. Sube la mamografía.
  2. **Cuenta paciente**: vincula la paciente (verifica su identidad) o deja *Sin cuenta paciente vinculada*.
  3. **Profesional responsable** (el médico queda asignado a sí mismo).
  4. Marca *Tengo autorización para almacenar y analizar esta imagen*.
  5. **Guardar y abrir estudio**.

### Visor (columna izquierda)
| Control | Para qué |
|---|---|
| **Preset de visualización** | *Estándar*, *Tejido denso* o *Microcalcificaciones · realce de detalle* |
| **Ajuste manual** → *Nivel* y *Ancho* | Ventana fina (como en un visor DICOM) |
| **Invertir imagen** | Ver la imagen en negativo |
| **Mostrar Grad-CAM** + *Opacidad* | Superponer el **mapa de activación**: dónde se fijó la IA (no es una marca de lesión) |
| **Restablecer visor** | Volver a la vista inicial |

Para DICOM se muestran lateralidad, proyección y fotometría leídas del archivo.

### Asistencia de IA (columna derecha)
1. Confirma la **lateralidad** (izquierda/derecha) y, si la sabes, la **edad**.
2. **Analizar imagen**. Tarda unos segundos: preprocesa, infiere, genera el mapa y el pre-reporte.
3. Por defecto **la IA queda oculta** para que hagas una primera lectura independiente. Actívala con **Revelar resultados de IA**:
   - **Predicción** (Normal / Benigno / Maligno) y barras de probabilidad. Son probabilidades sin calibrar, no certeza clínica.
   - **BI-RADS estimado**: heurístico; debe revisarse.
   - **Densidad estimada**: limitación conocida, acierta ~33 % (azar). **No usar como dato clínico.**
   - **Score compuesto**: 70 % P(Maligno) + 30 % densidad. No es riesgo absoluto de cáncer.
   - **Alerta de investigación**: se activa cuando la clase decidida es Maligno. La regla es la misma de la evaluación oficial: `argmax(probabilidad / umbral)`, con TTA (promedio con el reflejo horizontal).
   - Si la predicción es **Normal**, verás la limitación de fuente: todas las imágenes Normal del entrenamiento vienen de Mini-MIAS, así que un "Normal" no descarta hallazgos.
4. **Preparar reporte médico** → **Descargar pre-reporte PDF**.
5. (Médico) **Revisar y publicar resumen** lleva a la página de revisión.

---

## 5. Médico · Revisión y publicación

**Para qué:** registrar **tu** dictamen y publicar un resumen claro para la paciente. Solo el médico puede hacerlo; la IA no firma informes.

1. Elige el **Estudio** (estado *Analizado*, *Publicado*…).
2. La **predicción de la IA está oculta**; *Revelar predicción de la IA* solo si la necesitas después de tu lectura.
3. **Dictamen profesional**: *Clasificación revisada* (obligatoria), *Densidad revisada*, *BI-RADS revisado*, *Comentario profesional*.
   Marca *He revisado la imagen y confirmo…* → **Guardar revisión**.
4. **Resumen para la paciente** (si el estudio tiene cuenta paciente vinculada):
   - *Qué muestra el estudio*: lenguaje claro, sin copiar probabilidades ni siglas sin explicar.
   - *Próximos pasos indicados por ti*.
   - Marca *Autorizo compartir…* → **Publicar para la paciente**.
5. Lo publicado **no se sobrescribe**. Solo quien revisó puede publicar.

---

## 6. Médico y operador · Comparación bilateral

**Para qué:** comparar la **misma vista** (CC o MLO) de la mama izquierda y la derecha para detectar asimetrías.

1. Sube **Mama izquierda** y **Mama derecha**.
2. Deja marcado *Reflejar la mama derecha* (recomendado) para alinearlas.
3. **Comparar asimetría**:
   - **Score de asimetría** (0–1) con su interpretación; avisa si conviene revisar.
   - Métricas: SSIM, correlación de histogramas, Bhattacharyya, Dice de tejido, MAE y PSNR.
   - **Mapa de diferencias** (zonas brillantes = más diferencia) y **Descargar mapa de diferencias**.

Es una ayuda visual; no clasifica lesiones.

---

## 7. Todos los profesionales · Actividad y métricas

**Para qué:** ver la actividad y la calidad dentro de tu ámbito (el médico ve sus estudios; administración ve todo).

- **Actualizar métricas**.
- Filtros: **Intervalo** de fechas, **Modelo**, **Predicción**.
- Indicadores: *Análisis completados*, *Predicciones sospechosas* (Benigno o Maligno), *Preproceso + inferencia* (ms), *Concordancia de clasificación* (IA frente a revisión médica).
- Gráficos de distribución por clase y por fecha, y tabla de estudios.

Las demostraciones y el historial antiguo sin cuenta asociada **no** cuentan en los indicadores.

---

## 8. Profesionales y auditor · Tutor de IA

**Para qué:** practicar la lectura y aprender a **no seguir a la IA a ciegas**.

1. **Iniciar sesión de práctica**: 5 casos (2 fáciles, 2 intermedios, 1 difícil donde la IA se equivoca).
2. En cada caso: mira la imagen, la sugerencia **IA SUGIERE: NORMAL/SOSPECHOSA**, elige **Normal** o **Sospechosa**, justifica (opcional) y **Enviar decisión**.
3. Ves si acertaste, la etiqueta real, tu puntaje y si **la IA se equivocó**.
4. Al final: aciertos, puntaje, en cuántos casos falló la IA y si **la seguiste en su error**.

Importante: el tutor es una tarea **binaria** (normal frente a sospechosa) con imágenes de **validación**; su porcentaje no es la exactitud del clasificador. La partición de prueba no se muestra para que siga siendo una medición independiente.

---

## 9. Administrador · Administración y auditoría

**Para qué:** dar y quitar accesos con responsabilidad, asignar estudios, controlar el modelo de IA y la trazabilidad.

### Pestaña *Usuarios y accesos*
- **Crear cuenta**: usuario, nombre, contraseña inicial, rol; marca *He comprobado la identidad y autorizo este acceso*.
- **Modificar acceso**: cambiar rol, activar/desactivar, **restablecer MFA** (verifica identidad), nueva contraseña.
- **Preparar exportación de revisiones** (CSV de las revisiones médicas).
- Administrar **no** da permiso para firmar ni publicar revisiones.

### Pestaña *Asignación de estudios*
- Elige el **estudio**, la **paciente** y el **profesional**; confirma que verificaste identidad y autorización → **Guardar asignación**.

### Pestaña *Configuración del sistema*
- **Modelo y punto operativo**
  - Tabla de checkpoints: tamaño de entrada, si es **elegible** y por qué. Solo son elegibles los que tienen manifiesto de validación (`.serving.json`) y registro en el catálogo.
  - **Modelo activo de investigación** y **Umbral de Maligno**. Debajo se ve la tabla de puntos operativos medidos en validación (sensibilidad/especificidad) y un aviso si no se alcanza la meta del proyecto (sensibilidad de Maligno ≥ 85 %).
  - Escribe el **motivo**, confirma y **Validar carga y aplicar**: el modelo se prueba antes de activarse; los resultados ya guardados no cambian. Para volver atrás, se elige el modelo anterior aquí mismo.
  - Hoy: `best_model_1024_scratch.pth`, umbral 0.34.
- **Recepción DICOM**: estado del puerto para recibir estudios de un PACS (**Comprobar puerto local**). No inicia ni detiene el servidor.
- **Base de datos y conservación**: **Crear copia de seguridad** (contiene información sensible; requiere confirmación).

### Pestaña *Auditoría*
- Registro de eventos: fecha (UTC), acción, actor y recurso. Filtra y **Preparar exportación de auditoría**.
- Los eventos no se pueden modificar ni borrar.

---

## 10. API REST (integraciones)

Documentación interactiva en `/docs` cuando la API está corriendo (`python main.py api`). Todas las rutas clínicas exigen token y rol.

| Ruta | Quién | Para qué |
|---|---|---|
| `POST /api/v1/auth/login` | todos | Obtener token (o reto MFA) |
| `POST /api/v1/auth/mfa/setup`, `/mfa/confirm`, `/mfa/verify` | todos | Activar y usar verificación en dos pasos |
| `GET /api/v1/auth/me` | todos | Datos de la cuenta |
| `POST /api/v1/auth/register` | público | Crear cuenta **paciente** |
| `POST /api/v1/analyze` | admin, médico, operador | Analizar una imagen |
| `POST /api/v1/batch` | admin, médico, operador | Analizar hasta 20 imágenes |
| `GET /api/v1/analyses/{id}/report` y `/overlay` | admin, médico, operador | Descargar pre-reporte o mapa |
| `GET /api/v1/feedback/pending`, `POST /api/v1/feedback/{id}`, `GET /api/v1/feedback/summary` | médico, admin | Revisión médica por API |
| `GET /api/v1/feedback/export` | admin | Exportar revisiones |
| `GET /api/v1/admin/users`, `PATCH /api/v1/admin/users/{id}`, `GET /api/v1/admin/audit` | admin | Cuentas y auditoría |
| `GET /api/v1/health` | público | Estado y modelo activo |

---

## 11. Flujo completo de un estudio (resumen)

1. **Llega el estudio**: la paciente lo envía desde su portal, un profesional lo carga en la estación médica o llega por DICOM desde un PACS.
2. **Asignación**: queda asignado a un médico (o administración lo asigna).
3. **Análisis**: médico u operador abre el estudio, revisa la imagen y pulsa *Analizar imagen* (IA + mapa + pre-reporte).
4. **Lectura**: el médico lee primero sin IA y luego la revela si lo necesita.
5. **Revisión**: el médico registra su dictamen en *Revisión y publicación*.
6. **Publicación**: el médico escribe y publica un resumen claro.
7. **Paciente**: lo ve en *Mis estudios* y descarga su PDF de una página.
8. **Trazabilidad**: cada paso queda en la auditoría; las métricas muestran concordancia IA–médico.

---

## 12. Límites conocidos (léelos antes de usar resultados)

- Sensibilidad de Maligno en test **85.65 %** (meta ≥ 85 %), especificidad **63.92 %**: produce falsos positivos de benignos.
- **Sesgo de fuente**: todos los Normal del entrenamiento vienen de Mini-MIAS; el modelo marcó como Normal 19 de 22 anormales de esa fuente. Un "Normal" no descarta hallazgos.
- **Densidad** al nivel del azar (~33 %).
- Probabilidades **no calibradas**; BI-RADS y score son heurísticos.
- Uso **investigacional**; no sustituye la lectura de un especialista.
