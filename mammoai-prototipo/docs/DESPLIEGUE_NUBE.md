# Publicar MammoAI en la nube (Hugging Face Spaces + Neon)

Sitio **privado**: pide una contraseña general antes de mostrar cualquier página, y luego cada persona
entra con su cuenta y rol. Las imágenes del tutor van en un dataset **privado**. No se suben datos reales de
pacientes (Ley 1581 de 2012).

| Pieza | Servicio | Qué guarda |
|---|---|---|
| Aplicación (Docker, 16 GB RAM, HTTPS) | Hugging Face Space | El código; el modelo se descarga solo del Release `modelo-v1` |
| Base de datos PostgreSQL | Neon | Cuentas, estudios, auditoría, esquema oficial `mammo_ai` |
| Imágenes del tutor (48, ~40 MB) | Dataset privado de Hugging Face | `tutor_imagenes.zip` |

Limitaciones del plan gratuito: el Space se duerme tras 48 h sin visitas (despierta en ~1 minuto al abrirlo) y
los archivos de los estudios que se suban se borran al reiniciarse; los registros en la base se conservan.

## 1. Crear las cuentas (una sola vez)

1. **Hugging Face:** <https://huggingface.co/join>. Verifica el correo.
2. **Neon:** <https://neon.tech> → *Sign up* (puedes entrar con GitHub). Crea un proyecto llamado `mammoai`,
   región más cercana (p. ej. *AWS US East*), PostgreSQL 18 (o la versión más nueva que ofrezca).
3. **Token de lectura de Hugging Face:** *Settings → Access Tokens → Create new token* → tipo **Read** →
   nombre `mammoai-space`.

## 2. Preparar los archivos (en el equipo del proyecto)

```powershell
.\.venv\Scripts\python scripts\preparar_space.py
.\.venv\Scripts\python scripts\secretos_nube.py
```

- `preparar_space.py` crea `..\MammoAI_nube\space\` (lo que se sube al Space) y
  `..\MammoAI_nube\tutor_imagenes.zip`.
- `secretos_nube.py` pide la *Connection string* de Neon (en Neon: **Connect**) y el token, y escribe
  `config\secretos_nube.local.txt` con todos los valores. Nada de eso pasa por el chat ni por git.

## 3. Dataset privado con las imágenes del tutor

Hugging Face → *New → Dataset* → nombre **`mammoai-datos`** → **Private** → *Create*. En *Files → Add file →
Upload files* sube `tutor_imagenes.zip` y confirma con *Commit*.

## 4. Crear el Space

Hugging Face → *New → Space* → nombre **`mammoai`** → SDK **Docker** (plantilla *Blank*) → hardware
**CPU basic (free)** → visibilidad **Public** (la contraseña del sitio protege el acceso; así el docente no
necesita cuenta de Hugging Face) → *Create Space*.

En el Space: *Settings → Variables and secrets*: agrega cada línea de `config\secretos_nube.local.txt`
(las de *SECRETS* con **New secret**, las de *VARIABLES* con **New variable**).

## 5. Subir el código al Space

*Files → Add file → Upload files* → arrastra **todo el contenido** de `..\MammoAI_nube\space\` (incluye las
carpetas) → *Commit*. El Space se construye solo (5–10 minutos la primera vez). En *Logs* verás:

```
[arranque] descargando el modelo (148 MB)…
[arranque] modelo verificado
[arranque] creando el esquema oficial mammo_ai…
[arranque] catálogo listo
[arranque] imágenes del tutor listas
```

## 6. Primer uso

1. Abre `https://<usuario>-mammoai.hf.space` (o el Space en huggingface.co).
2. Escribe la **contraseña del sitio**.
3. Ve a **Administración** → configuración inicial: usa el **código de instalación** de
   `secretos_nube.local.txt`, crea el superadministrador y luego el primer administrador.
4. Desde Administración crea las cuentas del equipo (médicos) y del docente.

## Actualizar más adelante

Vuelve a ejecutar `preparar_space.py` y sube de nuevo el contenido de `..\MammoAI_nube\space\` al Space.
La base de Neon y las cuentas se conservan.
