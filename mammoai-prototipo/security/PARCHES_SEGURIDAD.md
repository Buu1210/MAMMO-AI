# Parches de seguridad de MammoAI

Cada parche lleva el nombre de la **brecha que cierra**. Se encontraron con tres fuentes:

1. **OWASP ZAP 2.17** (`scripts/zap_scan.py`): escaneo **activo y autenticado** de la API a partir de su OpenAPI
   (20 rutas, más de 6.000 peticiones de ataque) y escaneo pasivo de la aplicación web.
2. **Revisión manual del código** según OWASP Top 10 (2021).
3. **pip-audit** sobre las dependencias instaladas.

Los escaneos se hacen contra una base de datos temporal, nunca contra la base real.

## Resultado de OWASP ZAP

| Escaneo | Alto | Medio | Bajo | Informativo |
|---|---|---|---|---|
| Antes de los parches (`zap/zap_antes.html`) | 0 | 2 | 4 | 4 |
| Después de los parches (`zap/zap_final.html`) | 0 | 3* | 1** | 4 |

\* Los 3 avisos medios del final no son brechas nuevas: ZAP califica la *calidad* de la CSP que agregó el
PARCHE-12 (`unsafe-inline` y `unsafe-eval`). Antes no había CSP. Ver "Riesgos aceptados".
\** "Timestamp Disclosure" aparece en el JavaScript empaquetado de Streamlit; son números de versión, no datos.

Alertas de ZAP corregidas:

| Alerta de ZAP | Riesgo | Parche |
|---|---|---|
| Missing Anti-clickjacking Header (web) | Medio | PARCHE-12 |
| Content Security Policy (CSP) Header Not Set (web) | Medio | PARCHE-12 |
| X-Content-Type-Options Header Missing (web) | Bajo | PARCHE-12 |
| X-Content-Type-Options Header Missing (API) | Bajo | PARCHE-03 |
| Cross Site Scripting Weakness (Persistent in JSON Response) (API) | Bajo | PARCHE-11 y PARCHE-13 |
| CSP: Wildcard Directive (apareció con la primera CSP) | Medio | PARCHE-12 (`connect-src 'self'`) |

## Parches

| Parche | Brecha que cierra | OWASP 2021 | Dónde | Qué se hizo |
|---|---|---|---|---|
| **PARCHE-01** | Secreto JWT por defecto | A02 Fallas criptográficas | `src/auth.py`, `config/config.yaml` | Se eliminó la clave fija del YAML. La clave sale de `MAMMOAI_SECRET_KEY` (≥ 32 caracteres, en `.env`). Sin ella, en desarrollo se usa una aleatoria por proceso y en producción la API no arranca. Solo se aceptan algoritmos HS256/384/512. |
| **PARCHE-02** | CORS abierto a cualquier origen (`*`) | A05 Configuración insegura | `app/api.py`, `config/config.yaml` | Lista explícita de orígenes (localhost:8501) o `MAMMOAI_CORS_ORIGINS`; `*` se descarta siempre; sin credenciales cruzadas. |
| **PARCHE-03** | Cabeceras de seguridad ausentes en la API | A05 | `app/api.py` | Middleware con CSP `default-src 'none'`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store`, COOP/CORP, HSTS bajo HTTPS y sin cabecera `Server` propia. |
| **PARCHE-04** | Documentación interactiva expuesta | A05 | `app/api.py` | `/docs`, `/redoc` y `/openapi.json` se desactivan con `MAMMOAI_ENV=production`. |
| **PARCHE-05** | Política de contraseñas débil (registro con 8 caracteres, sin complejidad) | A07 Fallas de identificación | `src/auth.py`, `app/auth_routes.py`, `app/pages/admin.py` | Una sola política en registro, alta y cambio de clave: 12+ caracteres, mayúsculas, minúsculas, número, símbolo y sin contener el usuario. |
| **PARCHE-06** | Enumeración de cuentas | A07 | `app/auth_routes.py` | El registro responde igual si el usuario o el correo ya existen, y el bloqueo por intentos no revela cuánto falta ni si la cuenta existe. |
| **PARCHE-07** | Divulgación de información en `/health` | A05 / A01 | `app/api.py` | Sin autenticación solo responde `{"status": "ok"}`; ya no revela modelo, versión ni hardware. |
| **PARCHE-08** | Dependencia vulnerable: setuptools 78.1.0 (PYSEC-2025-49, PYSEC-2026-3447, GHSA-xmj3-9gf7-h52w) | A06 Componentes vulnerables | `requirements.txt` | Actualizado a 84.2.1 y fijado `setuptools>=84.1.0`. pip-audit: 0 vulnerabilidades pendientes. |
| **PARCHE-09** | HTML sin escapar en el tutor (XSS almacenado) | A03 Inyección | `app/pages/tutor.py` | El título del escenario se escapa antes de insertarlo en HTML. |
| **PARCHE-10** | Trazas de error visibles y configuración implícita de Streamlit | A05 | `.streamlit/config.toml` | `showErrorDetails = "none"`, XSRF y CORS activos de forma explícita, carga máxima de 100 MB, sin telemetría. |
| **PARCHE-11** | Nombres de usuario con HTML o caracteres de control | A03 | `app/auth_routes.py`, `app/pages/admin.py` | Usuario restringido a `[A-Za-z0-9._-]`, de 3 a 50 caracteres. |
| **PARCHE-12** | Cabeceras de seguridad ausentes en la web (clickjacking, CSP, nosniff) | A05 | `app/run_web.py` | Streamlit no permite cabeceras; el lanzador agrega un middleware ASGI con CSP, `X-Frame-Options`, `nosniff`, `Referrer-Policy`, `Permissions-Policy` y COOP. La web se inicia con `python app/run_web.py`. |
| **PARCHE-13** | Datos no confiables guardados y devueltos por la auditoría | A03 / A09 | `src/database.py` | El texto del recurso auditado se sanea (solo caracteres seguros, 100 como máximo) antes de guardarse. |

| **PARCHE-14** | Toma de control en la instalación inicial (contraseña de administrador por defecto o primera cuenta creada por cualquiera) | A07 | `src/setup_inicial.py`, `app/app_utils.py`, `src/database.py` | Ya no se crea ninguna cuenta con contraseña fija. La primera cuenta (superadministrador) se crea con un asistente que exige un **código de instalación de un solo uso** guardado solo en el equipo (`config/codigo_instalacion.local.txt`), con intentos limitados y comparación en tiempo constante; el paso no se puede repetir una vez completado. |

Cada parche tiene su prueba automática en `tests/test_seguridad_parches.py`, `tests/test_setup_inicial.py` y `tests/test_requisitos_repo.py`.

## Controles que ya existían y se verificaron

- Contraseñas con **scrypt** (sal aleatoria por cuenta).
- **Bloqueo** de la cuenta tras 5 intentos fallidos durante 15 minutos (web y API).
- **MFA** opcional con TOTP.
- Sesión web de 8 horas.
- **Roles** verificados en cada página y en cada acción; el superadministrador es el único que gestiona administradores.
- **Auditoría de solo inserción**: la base rechaza modificar o borrar registros (trigger en PostgreSQL y SQLite).
- **Desidentificación DICOM**; si falla, el archivo se rechaza sin guardar el original.
- Archivos confinados al almacenamiento protegido (sin recorrido de rutas).
- Pesos del modelo cargados con `weights_only=True`, y mapas guardados sin `pickle`.
- Base de datos con el rol `mammo_app` de mínimo privilegio, escuchando solo en 127.0.0.1.
- Límite de peticiones por minuto en la API.

## Riesgos aceptados (con su mitigación)

| Riesgo | Por qué se acepta | Mitigación |
|---|---|---|
| CSP con `unsafe-inline` / `unsafe-eval` en la web | Streamlit y Plotly generan scripts y estilos en línea; sin ellos la interfaz no funciona. | La CSP bloquea objetos, marcos externos, formularios a otros sitios y conexiones a otros orígenes; las entradas de usuario se escapan. |
| La web no tiene HTTPS en local | Solo escucha en `localhost`. | En un despliegue público debe ir detrás de un proxy con HTTPS y HSTS. |
| MFA opcional | Es un prototipo académico. | Se recomienda activarlo para administradores al desplegar. |

## Cómo repetir la revisión

```powershell
.\.venv\Scripts\python scripts\zap_scan.py --etiqueta nueva
```

Requiere `tools/jre` (Java 21 portable) y `tools/zap` (ZAP 2.17 multiplataforma), que no se suben al repositorio.
Los reportes quedan en `security/zap/`.
