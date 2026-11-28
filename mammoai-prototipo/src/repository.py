# ============================================================
# MammoAI - Repositorio conforme al esquema del proyecto MAMMO-AI
# ============================================================
# Implementa el diseño físico de la base de datos del repositorio
# MAMMO-AI (Universidad Santiago de Cali) sobre SQLAlchemy 2.0:
#   - SQLite (desarrollo local): las tablas se crean con el ORM.
#   - PostgreSQL 16 (producción): se aplica database/mammo_ai_bd.sql
#     (esquema `mammo_ai` con vistas, roles y constraints); el ORM
#     apunta al mismo esquema al detectar el backend.
#
# Tablas: rol, usuario, conjunto_datos, imagen_referencia, modelo,
# modelo_conjunto, mamografia, analisis, mapa_calor, escenario,
# sesion_simulacion y respuesta_escenario.
# ============================================================
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, Session
from sqlalchemy.engine import Engine

from src.database import SessionLocal, get_engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ====================================================================== #
#  Constantes de dominio
# ====================================================================== #

MODELO_VERSION_512 = "effb3-512-v1"  # VARCHAR(20) en el esquema oficial
MODELO_512_RUTA = "models/best_model.pth"
# Métricas del mejor modelo 512 sobre el test local (Etapa 1):
MODELO_512_METRICAS = {
    "sensibilidad": 0.764,
    "especificidad": 0.540,
    "auc": 0.729,
    "umbral_decision": 0.50,
    "fecha_entrenamiento": "2026-11-13",
}

ROLES_REPO = {
    "profesional_salud": "Carga mamografías y consulta la clasificación preliminar",
    "estudiante": "Usa el módulo de simulación con tutor de IA",
    "docente": "Revisa el desempeño de los estudiantes en el tutor",
    "administrador": "Gestiona usuarios, modelos y escenarios",
}

# Mapeo de roles internos (RBAC de la app) a los roles del repositorio.
ROL_INTERNO_A_REPO = {
    "superadmin": "administrador",
    "admin": "administrador",
    "medico": "profesional_salud",
    "operador": "estudiante",
    "auditor": "docente",
}

CONJUNTOS_REPO = {
    "CBIS-DDSM": {
        "version": "1.0",
        "fuente_url": "https://www.cancerimagingarchive.net/collection/cbis-ddsm/",
        "licencia": "CC BY 3.0",
        "fecha_descarga": "2026-11-10",
    },
    "MIAS": {
        "version": "1.21",
        "fuente_url": "http://peipa.essex.ac.uk/info/mias.html",
        "licencia": "Uso académico",
        "fecha_descarga": "2026-11-10",
    },
}

PARTICION_REPO = {"train": "entrenamiento", "val": "validacion", "test": "prueba"}

RepoBase = declarative_base()

_JSONB = JSON().with_variant(JSONB(), "postgresql")


# ====================================================================== #
#  Modelos ORM (nombres de tabla/columna idénticos al SQL del repo)
# ====================================================================== #

class Rol(RepoBase):
    __tablename__ = "rol"

    id_rol = Column(Integer, primary_key=True, autoincrement=True)
    nombre = Column(String(30), nullable=False, unique=True)
    descripcion = Column(String(200), nullable=True)


class Usuario(RepoBase):
    __tablename__ = "usuario"
    __table_args__ = (
        CheckConstraint(
            "acepta_terminos = FALSE OR fecha_aceptacion IS NOT NULL",
            name="ck_usuario_terminos",
        ),
    )

    id_usuario = Column(Integer, primary_key=True, autoincrement=True)
    id_rol = Column(Integer, ForeignKey("rol.id_rol"), nullable=False)
    nombres = Column(String(60), nullable=False)
    apellidos = Column(String(60), nullable=False)
    correo = Column(String(120), nullable=False, unique=True)
    hash_contrasena = Column(String(255), nullable=False)
    profesion = Column(String(60), nullable=True)
    acepta_terminos = Column(Boolean, nullable=False, default=False)
    fecha_aceptacion = Column(DateTime(timezone=True), nullable=True)
    fecha_registro = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    activo = Column(Boolean, nullable=False, default=True)


class ConjuntoDatos(RepoBase):
    __tablename__ = "conjunto_datos"
    __table_args__ = (
        UniqueConstraint("nombre", "version", name="uq_conjunto"),
        CheckConstraint("anonimizado = TRUE", name="ck_conjunto_anonimizado"),
    )

    id_conjunto = Column(Integer, primary_key=True, autoincrement=True)
    nombre = Column(String(60), nullable=False)
    version = Column(String(20), nullable=False)
    fuente_url = Column(String(300), nullable=False)
    licencia = Column(String(120), nullable=False)
    anonimizado = Column(Boolean, nullable=False)
    fecha_descarga = Column(Date, nullable=False)


class ImagenReferencia(RepoBase):
    __tablename__ = "imagen_referencia"
    __table_args__ = (
        CheckConstraint(
            "etiqueta_real IN ('normal', 'sospechosa')",
            name="ck_imgref_etiqueta",
        ),
        CheckConstraint(
            "particion IN ('entrenamiento', 'validacion', 'prueba')",
            name="ck_imgref_particion",
        ),
        CheckConstraint("lateralidad IN ('I', 'D')", name="ck_imgref_lateralidad"),
        CheckConstraint("vista IN ('CC', 'MLO')", name="ck_imgref_vista"),
    )

    id_imagen = Column(Integer, primary_key=True, autoincrement=True)
    id_conjunto = Column(
        Integer, ForeignKey("conjunto_datos.id_conjunto"), nullable=False
    )
    ruta_archivo = Column(String(300), nullable=False, unique=True)
    etiqueta_real = Column(String(10), nullable=False)
    particion = Column(String(15), nullable=False)
    lateralidad = Column(String(1), nullable=True)
    vista = Column(String(3), nullable=True)


class Modelo(RepoBase):
    __tablename__ = "modelo"
    __table_args__ = (
        CheckConstraint(
            "sensibilidad BETWEEN 0 AND 1 AND especificidad BETWEEN 0 AND 1 "
            "AND auc BETWEEN 0 AND 1 AND umbral_decision BETWEEN 0 AND 1",
            name="ck_modelo_metricas",
        ),
        CheckConstraint(
            "activo = FALSE OR sensibilidad >= 0.85",
            name="ck_modelo_activo_sensibilidad",
        ),
    )

    id_modelo = Column(Integer, primary_key=True, autoincrement=True)
    version = Column(String(20), nullable=False, unique=True)
    arquitectura = Column(String(60), nullable=False)
    hiperparametros = Column(_JSONB, nullable=False, default={})
    ruta_pesos = Column(String(300), nullable=False)
    sensibilidad = Column(Numeric(5, 4), nullable=False)
    especificidad = Column(Numeric(5, 4), nullable=False)
    auc = Column(Numeric(5, 4), nullable=False)
    umbral_decision = Column(Numeric(5, 4), nullable=False, default=0.5)
    fecha_entrenamiento = Column(Date, nullable=False)
    activo = Column(Boolean, nullable=False, default=False)


class ModeloConjunto(RepoBase):
    __tablename__ = "modelo_conjunto"

    id_modelo = Column(
        Integer,
        ForeignKey("modelo.id_modelo", ondelete="CASCADE"),
        primary_key=True,
    )
    id_conjunto = Column(
        Integer, ForeignKey("conjunto_datos.id_conjunto"), primary_key=True
    )


class Mamografia(RepoBase):
    __tablename__ = "mamografia"
    __table_args__ = (
        UniqueConstraint("id_usuario", "hash_sha256", name="uq_mamografia_hash"),
        CheckConstraint(
            "formato IN ('DICOM', 'PNG', 'JPG', 'TIFF')",
            name="ck_mamografia_formato",
        ),
        CheckConstraint("lateralidad IN ('I', 'D')", name="ck_mamografia_lat"),
        CheckConstraint("vista IN ('CC', 'MLO')", name="ck_mamografia_vista"),
    )

    id_mamografia = Column(Integer, primary_key=True, autoincrement=True)
    id_usuario = Column(
        Integer, ForeignKey("usuario.id_usuario"), nullable=False
    )
    ruta_archivo = Column(String(300), nullable=False)
    hash_sha256 = Column(String(64), nullable=False)
    formato = Column(String(5), nullable=False)
    lateralidad = Column(String(1), nullable=True)
    vista = Column(String(3), nullable=True)
    fecha_carga = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Analisis(RepoBase):
    __tablename__ = "analisis"
    __table_args__ = (
        CheckConstraint(
            "clasificacion IN ('normal', 'sospechosa')",
            name="ck_analisis_clasif",
        ),
        CheckConstraint(
            "confianza BETWEEN 0 AND 1", name="ck_analisis_confianza"
        ),
        CheckConstraint(
            "tiempo_respuesta_ms > 0", name="ck_analisis_tiempo"
        ),
        CheckConstraint("aviso_mostrado = TRUE", name="ck_analisis_aviso"),
    )

    id_analisis = Column(Integer, primary_key=True, autoincrement=True)
    id_mamografia = Column(
        Integer,
        ForeignKey("mamografia.id_mamografia", ondelete="CASCADE"),
        nullable=False,
    )
    id_modelo = Column(Integer, ForeignKey("modelo.id_modelo"), nullable=False)
    clasificacion = Column(String(10), nullable=False)
    confianza = Column(Numeric(5, 4), nullable=False)
    tiempo_respuesta_ms = Column(Integer, nullable=False)
    aviso_mostrado = Column(Boolean, nullable=False, default=True)
    fecha_analisis = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MapaCalor(RepoBase):
    __tablename__ = "mapa_calor"

    id_mapa = Column(Integer, primary_key=True, autoincrement=True)
    id_analisis = Column(
        Integer,
        ForeignKey("analisis.id_analisis", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    ruta_imagen = Column(String(300), nullable=False)
    metodo = Column(String(20), nullable=False, default="Grad-CAM")
    capa_objetivo = Column(String(60), nullable=False)
    fecha_generado = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Escenario(RepoBase):
    __tablename__ = "escenario"
    __table_args__ = (
        CheckConstraint(
            "dificultad BETWEEN 1 AND 3", name="ck_escenario_dificultad"
        ),
        CheckConstraint(
            "prediccion_mostrada IN ('normal', 'sospechosa')",
            name="ck_escenario_prediccion",
        ),
        CheckConstraint(
            "puntaje_maximo > 0", name="ck_escenario_puntaje"
        ),
    )

    id_escenario = Column(Integer, primary_key=True, autoincrement=True)
    id_imagen = Column(
        Integer, ForeignKey("imagen_referencia.id_imagen"), nullable=False
    )
    titulo = Column(String(100), nullable=False)
    descripcion = Column(Text, nullable=False)
    dificultad = Column(SmallInteger, nullable=False)
    prediccion_mostrada = Column(String(10), nullable=False)
    retroalimentacion = Column(Text, nullable=False)
    puntaje_maximo = Column(SmallInteger, nullable=False, default=10)
    activo = Column(Boolean, nullable=False, default=True)


class SesionSimulacion(RepoBase):
    __tablename__ = "sesion_simulacion"
    __table_args__ = (
        CheckConstraint(
            "fecha_fin IS NULL OR fecha_fin >= fecha_inicio",
            name="ck_sesion_fechas",
        ),
    )

    id_sesion = Column(Integer, primary_key=True, autoincrement=True)
    id_usuario = Column(
        Integer, ForeignKey("usuario.id_usuario"), nullable=False
    )
    fecha_inicio = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    fecha_fin = Column(DateTime(timezone=True), nullable=True)


class RespuestaEscenario(RepoBase):
    __tablename__ = "respuesta_escenario"
    __table_args__ = (
        UniqueConstraint("id_sesion", "id_escenario", name="uq_respuesta"),
        CheckConstraint(
            "decision_usuario IN ('normal', 'sospechosa')",
            name="ck_respuesta_decision",
        ),
        CheckConstraint(
            "puntaje_obtenido >= 0", name="ck_respuesta_puntaje"
        ),
        CheckConstraint(
            "tiempo_respuesta_s > 0", name="ck_respuesta_tiempo"
        ),
    )

    id_respuesta = Column(Integer, primary_key=True, autoincrement=True)
    id_sesion = Column(
        Integer,
        ForeignKey("sesion_simulacion.id_sesion", ondelete="CASCADE"),
        nullable=False,
    )
    id_escenario = Column(
        Integer, ForeignKey("escenario.id_escenario"), nullable=False
    )
    decision_usuario = Column(String(10), nullable=False)
    justificacion = Column(Text, nullable=True)
    puntaje_obtenido = Column(SmallInteger, nullable=False, default=0)
    tiempo_respuesta_s = Column(Integer, nullable=False)
    fecha_respuesta = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ====================================================================== #
#  Utilidades
# ====================================================================== #

def etiqueta_a_binaria(label: Any) -> str:
    """Convierte la etiqueta interna (0/1/2 o texto) a normal/sospechosa."""
    if isinstance(label, (int, float)) or str(label).isdigit():
        return "normal" if int(label) == 0 else "sospechosa"
    txt = str(label).strip().lower()
    return "normal" if txt == "normal" else "sospechosa"


def lateralidad_a_repo(lat: Optional[str]) -> Optional[str]:
    if not lat:
        return None
    v = str(lat).strip().upper()
    if v in ("L", "IZQUIERDA", "LEFT"):
        return "I"
    if v in ("R", "DERECHA", "RIGHT"):
        return "D"
    return None


def formato_de_archivo(filename: str) -> str:
    suf = Path(filename).suffix.lower()
    if suf in (".dcm", ".dicom"):
        return "DICOM"
    if suf in (".png", ".tif", ".tiff"):
        return "PNG" if suf == ".png" else "TIFF"
    return "JPG"


def ruta_relativa(path: Any) -> str:
    """Ruta relativa a la raíz del proyecto, con separadores '/'.

    La base de datos guarda rutas relativas para que el proyecto sea
    portable entre equipos; ``resolve_ruta_archivo`` las resuelve.
    """
    p = Path(path)
    try:
        rel = p.resolve().relative_to(PROJECT_ROOT)
    except ValueError:
        rel = p
    return rel.as_posix()


def resolve_ruta_archivo(ruta: str) -> Path:
    """Resuelve una ruta guardada en BD contra la raíz del proyecto."""
    p = Path(ruta)
    if p.is_absolute():
        return p
    return PROJECT_ROOT / p


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# ====================================================================== #
#  Inicialización del esquema (idempotente)
# ====================================================================== #

def _aplicar_schema_postgres(engine: Engine) -> None:
    """En PostgreSQL las tablas viven en el esquema `mammo_ai` del SQL."""
    for table in RepoBase.metadata.tables.values():
        table.schema = "mammo_ai"


def init_repo_schema(engine: Optional[Engine] = None) -> None:
    """
    Crea las tablas del repositorio y siembra los datos base.

    SQLite: ``create_all`` del ORM + siembra.
    PostgreSQL: se espera que ``database/mammo_ai_bd.sql`` ya esté
    aplicado (vistas, roles y constraints); el ORM solo se reasocia
    al esquema ``mammo_ai`` y siembra los datos base.
    """
    engine = engine or get_engine()
    backend = engine.url.get_backend_name()
    if backend == "postgresql":
        _aplicar_schema_postgres(engine)
        _seed_base()
        return
    RepoBase.metadata.create_all(bind=engine)
    _seed_base()


def _seed_base() -> None:
    """Siembra roles, conjuntos de datos y el usuario anónimo del sistema."""
    with SessionLocal() as db:
        for nombre, desc in ROLES_REPO.items():
            if db.execute(select(Rol).where(Rol.nombre == nombre)).first() is None:
                db.add(Rol(nombre=nombre, descripcion=desc))
        for nombre, info in CONJUNTOS_REPO.items():
            existe = db.execute(
                select(ConjuntoDatos).where(
                    ConjuntoDatos.nombre == nombre,
                    ConjuntoDatos.version == info["version"],
                )
            ).first()
            if existe is None:
                db.add(
                    ConjuntoDatos(
                        nombre=nombre,
                        version=info["version"],
                        fuente_url=info["fuente_url"],
                        licencia=info["licencia"],
                        anonimizado=True,
                        fecha_descarga=date.fromisoformat(info["fecha_descarga"]),
                    )
                )
        # autoflush=False: los roles/conjuntos recién añadidos deben
        # estar visibles para las consultas de _usuario_sistema.
        db.flush()
        _usuario_sistema(db)
        db.commit()


def _usuario_sistema(db: Session) -> Usuario:
    """Usuario anónimo del sistema (las cargas sin login usan este id)."""
    correo = "anonimo@mammoai.local"
    usuario = db.execute(
        select(Usuario).where(Usuario.correo == correo)
    ).scalars().first()
    if usuario is not None:
        return usuario
    rol = db.execute(
        select(Rol).where(Rol.nombre == "estudiante")
    ).scalars().first()
    usuario = Usuario(
        id_rol=rol.id_rol,
        nombres="Usuario",
        apellidos="Anónimo",
        correo=correo,
        hash_contrasena=uuid.uuid4().hex,  # no utilizable: sin acceso por contraseña
        acepta_terminos=True,
        fecha_aceptacion=_ahora(),
        activo=True,
    )
    db.add(usuario)
    db.flush()
    return usuario


def get_usuario_para(user_dict: Optional[Dict[str, Any]]) -> Usuario:
    """
    Devuelve la fila `usuario` del repo para el usuario autenticado.

    Si ``user_dict`` es ``None`` (análisis anónimo) se usa el usuario
    de sistema. Si el usuario autenticado no tiene fila equivalente en
    el esquema del repo, se crea mapeando su rol interno.
    """
    with SessionLocal() as db:
        if not user_dict:
            return _usuario_sistema(db)
        correo = (
            user_dict.get("email")
            or f"{user_dict.get('username', 'usuario')}@mammoai.local"
        )
        usuario = db.execute(
            select(Usuario).where(Usuario.correo == correo)
        ).scalars().first()
        if usuario is not None:
            return usuario
        nombre_repo = ROL_INTERNO_A_REPO.get(
            user_dict.get("role", "operador"), "estudiante"
        )
        rol = db.execute(
            select(Rol).where(Rol.nombre == nombre_repo)
        ).scalars().first()
        if rol is None:
            rol = db.execute(
                select(Rol).where(Rol.nombre == "estudiante")
            ).scalars().first()
        full = str(user_dict.get("full_name") or "Usuario").strip().split(maxsplit=1)
        usuario = Usuario(
            id_rol=rol.id_rol,
            nombres=full[0] if full else "Usuario",
            apellidos=full[1] if len(full) > 1 else "",
            correo=correo,
            hash_contrasena=uuid.uuid4().hex,
            acepta_terminos=True,
            fecha_aceptacion=_ahora(),
            activo=True,
        )
        db.add(usuario)
        db.commit()
        db.refresh(usuario)
        return usuario


# ====================================================================== #
#  Registro del modelo entrenado
# ====================================================================== #

def ensure_modelo_registrado(version: str = MODELO_VERSION_512) -> Modelo:
    """Registra el modelo 512 en la tabla `modelo` si aún no existe."""
    with SessionLocal() as db:
        modelo = db.execute(
            select(Modelo).where(Modelo.version == version)
        ).scalars().first()
        if modelo is not None:
            return modelo
        modelo = Modelo(
            version=version,
            arquitectura="EfficientNet-B3 (timm)",
            hiperparametros={
                "image_size": 512,
                "batch_size": 4,
                "gradient_accumulation_steps": 2,
                "opt": "AdamW",
                "fases": ["descongelamiento_progresivo"],
            },
            ruta_pesos=MODELO_512_RUTA,
            sensibilidad=MODELO_512_METRICAS["sensibilidad"],
            especificidad=MODELO_512_METRICAS["especificidad"],
            auc=MODELO_512_METRICAS["auc"],
            umbral_decision=MODELO_512_METRICAS["umbral_decision"],
            fecha_entrenamiento=date.fromisoformat(
                MODELO_512_METRICAS["fecha_entrenamiento"]
            ),
            # La sensibilidad 0.764 no alcanza el criterio de aceptación
            # (>= 0.85) del repositorio: el modelo queda inactivo hasta
            # que el fine-tune 1024 supere esa métrica.
            activo=False,
        )
        db.add(modelo)
        db.flush()
        for nombre in ("CBIS-DDSM", "MIAS"):
            conjunto = db.execute(
                select(ConjuntoDatos).where(ConjuntoDatos.nombre == nombre)
            ).scalars().first()
            if conjunto is not None:
                db.add(
                    ModeloConjunto(
                        id_modelo=modelo.id_modelo, id_conjunto=conjunto.id_conjunto
                    )
                )
        db.commit()
        db.refresh(modelo)
        logger.info("Modelo {v} registrado en la BD del repositorio", v=version)
        return modelo


# ====================================================================== #
#  Registro de análisis (mamografia + analisis + mapa_calor)
# ====================================================================== #

def register_analisis(
    *,
    hash_sha256: str,
    ruta_archivo: str,
    formato: str,
    lateralidad: Optional[str],
    vista: Optional[str],
    clasificacion: str,
    confianza: float,
    tiempo_respuesta_ms: int,
    overlay_path: Optional[str] = None,
    capa_objetivo: Optional[str] = None,
    user_dict: Optional[Dict[str, Any]] = None,
    modelo_version: str = MODELO_VERSION_512,
) -> Optional[int]:
    """
    Registra un análisis conforme al flujo del repositorio:
    ``mamografia`` → ``analisis`` → ``mapa_calor`` (1:1 si hay overlay).

    Idempotente por contenido: si la misma mamografía (mismo SHA-256
    del mismo usuario) ya existe, se reutiliza su fila y solo se añade
    el nuevo análisis. Nunca lanza: los errores de BD se registran en
    el log para no interrumpir la inferencia.
    """
    try:
        init_repo_schema()
        modelo = ensure_modelo_registrado(modelo_version)
        usuario = get_usuario_para(user_dict)
        confianza = float(round(max(0.0, min(1.0, confianza)), 4))
        tiempo_ms = max(1, int(tiempo_respuesta_ms))
        with SessionLocal() as db:
            usuario = db.merge(usuario, load=False)
            mamografia = db.execute(
                select(Mamografia).where(
                    Mamografia.id_usuario == usuario.id_usuario,
                    Mamografia.hash_sha256 == hash_sha256,
                )
            ).scalars().first()
            if mamografia is None:
                mamografia = Mamografia(
                    id_usuario=usuario.id_usuario,
                    ruta_archivo=ruta_relativa(ruta_archivo)[:300],
                    hash_sha256=hash_sha256,
                    formato=formato,
                    lateralidad=lateralidad,
                    vista=vista,
                )
                db.add(mamografia)
                db.flush()
            analisis = Analisis(
                id_mamografia=mamografia.id_mamografia,
                id_modelo=modelo.id_modelo,
                clasificacion=clasificacion,
                confianza=confianza,
                tiempo_respuesta_ms=tiempo_ms,
                aviso_mostrado=True,  # requisito 7.1: aviso siempre visible
            )
            db.add(analisis)
            db.flush()
            if overlay_path:
                db.add(
                    MapaCalor(
                        id_analisis=analisis.id_analisis,
                        ruta_imagen=ruta_relativa(overlay_path)[:300],
                        metodo="Grad-CAM",
                        capa_objetivo=(capa_objetivo or "Conv2d")[:60],
                    )
                )
            db.commit()
            return analisis.id_analisis
    except Exception:
        logger.exception("No se pudo registrar el análisis en la BD")
        return None


# ====================================================================== #
#  Tutor de IA (sesiones de simulación gamificadas)
# ====================================================================== #

def crear_sesion_simulacion(
    user_dict: Optional[Dict[str, Any]] = None,
) -> int:
    """Abre una ``sesion_simulacion`` y devuelve su id."""
    init_repo_schema()
    usuario = get_usuario_para(user_dict)
    with SessionLocal() as db:
        usuario = db.merge(usuario, load=False)
        sesion = SesionSimulacion(id_usuario=usuario.id_usuario)
        db.add(sesion)
        db.commit()
        db.refresh(sesion)
        return sesion.id_sesion


def finalizar_sesion_simulacion(id_sesion: int) -> None:
    """Cierra la sesión de simulación (fecha_fin = ahora)."""
    with SessionLocal() as db:
        sesion = db.get(SesionSimulacion, id_sesion)
        if sesion is not None and sesion.fecha_fin is None:
            sesion.fecha_fin = _ahora()
            db.commit()


def listar_escenarios_activos(
    limit: Optional[int] = None, por_dificultad: Optional[Dict[int, int]] = None
) -> List[Dict[str, Any]]:
    """
    Devuelve escenarios activos con los datos de su imagen de referencia.

    Args:
        limit: Número máximo total de escenarios.
        por_dificultad: Mapa {dificultad: cantidad} para muestrear una
            cantidad fija por nivel (e.g. ``{1: 2, 2: 2, 3: 1}``).

    Returns:
        Lista de diccionarios con id_escenario, titulo, descripcion,
        dificultad, prediccion_mostrada, puntaje_maximo, retroalimentacion
        y ruta_archivo (de imagen_referencia).
    """
    init_repo_schema()
    with SessionLocal() as db:
        filas = db.execute(
            select(Escenario, ImagenReferencia)
            .join(ImagenReferencia, Escenario.id_imagen == ImagenReferencia.id_imagen)
            .where(Escenario.activo == True)  # noqa: E712
            .order_by(func.random())
        ).all()
        resultados: List[Dict[str, Any]] = []
        contadores: Dict[int, int] = {}
        for esc, img in filas:
            if por_dificultad is not None:
                if contadores.get(esc.dificultad, 0) >= por_dificultad.get(
                    esc.dificultad, 0
                ):
                    continue
                contadores[esc.dificultad] = contadores.get(esc.dificultad, 0) + 1
            resultados.append(
                {
                    "id_escenario": esc.id_escenario,
                    "titulo": esc.titulo,
                    "descripcion": esc.descripcion,
                    "dificultad": esc.dificultad,
                    "prediccion_mostrada": esc.prediccion_mostrada,
                    "retroalimentacion": esc.retroalimentacion,
                    "puntaje_maximo": esc.puntaje_maximo,
                    "ruta_archivo": img.ruta_archivo,
                }
            )
            if limit is not None and len(resultados) >= limit:
                break
        return resultados


def responder_escenario(
    *,
    id_sesion: int,
    id_escenario: int,
    decision_usuario: str,
    justificacion: Optional[str],
    tiempo_respuesta_s: int,
) -> Dict[str, Any]:
    """
    Evalúa la decisión del usuario contra la etiqueta real y guarda la
    ``respuesta_escenario``. Devuelve el detalle para la retroalimentación:
    ``decision_correcta``, ``siguio_a_la_ia``, ``ia_se_equivoco``,
    ``etiqueta_real`` y ``puntaje_obtenido``.
    """
    decision = "normal" if decision_usuario == "normal" else "sospechosa"
    tiempo = max(1, int(tiempo_respuesta_s))
    with SessionLocal() as db:
        esc = db.execute(
            select(Escenario, ImagenReferencia)
            .join(ImagenReferencia, Escenario.id_imagen == ImagenReferencia.id_imagen)
            .where(Escenario.id_escenario == id_escenario)
        ).first()
        if esc is None:
            raise ValueError(f"Escenario {id_escenario} no existe")
        escenario, imagen = esc
        decision_correcta = decision == imagen.etiqueta_real
        puntaje = escenario.puntaje_maximo if decision_correcta else 0
        respuesta = RespuestaEscenario(
            id_sesion=id_sesion,
            id_escenario=id_escenario,
            decision_usuario=decision,
            justificacion=(justificacion or "").strip()[:2000] or None,
            puntaje_obtenido=puntaje,
            tiempo_respuesta_s=tiempo,
        )
        db.add(respuesta)
        db.commit()
        return {
            "decision_correcta": decision_correcta,
            "siguio_a_la_ia": decision == escenario.prediccion_mostrada,
            "ia_se_equivoco": escenario.prediccion_mostrada != imagen.etiqueta_real,
            "etiqueta_real": imagen.etiqueta_real,
            "puntaje_obtenido": puntaje,
            "puntaje_maximo": escenario.puntaje_maximo,
        }


def desempeno_tutor(id_sesion: int) -> List[Dict[str, Any]]:
    """
    Desempeño de la sesión: equivalente en Python de la vista
    ``v_desempeno_tutor`` del repositorio (decision_correcta,
    siguio_a_la_ia, ia_se_equivoco, puntaje).
    """
    with SessionLocal() as db:
        filas = db.execute(
            select(
                RespuestaEscenario,
                Escenario,
                ImagenReferencia,
            )
            .join(Escenario, RespuestaEscenario.id_escenario == Escenario.id_escenario)
            .join(ImagenReferencia, Escenario.id_imagen == ImagenReferencia.id_imagen)
            .where(RespuestaEscenario.id_sesion == id_sesion)
            .order_by(RespuestaEscenario.fecha_respuesta)
        ).all()
        return [
            {
                "id_respuesta": r.id_respuesta,
                "titulo": e.titulo,
                "dificultad": e.dificultad,
                "decision_usuario": r.decision_usuario,
                "etiqueta_real": i.etiqueta_real,
                "prediccion_mostrada": e.prediccion_mostrada,
                "decision_correcta": r.decision_usuario == i.etiqueta_real,
                "siguio_a_la_ia": r.decision_usuario == e.prediccion_mostrada,
                "ia_se_equivoco": e.prediccion_mostrada != i.etiqueta_real,
                "puntaje_obtenido": r.puntaje_obtenido,
                "tiempo_respuesta_s": r.tiempo_respuesta_s,
            }
            for r, e, i in filas
        ]


def total_escenarios_activos() -> int:
    init_repo_schema()
    with SessionLocal() as db:
        return int(
            db.execute(
                select(func.count()).select_from(Escenario).where(Escenario.activo == True)  # noqa: E712
            ).scalar()
            or 0
        )
