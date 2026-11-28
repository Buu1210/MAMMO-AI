from __future__ import annotations

import sys
import socket
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
for path in (APP_DIR.parent, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import pandas as pd
import streamlit as st
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
import app_utils as au
from src.auth import hash_password, password_problems
from src.clinical_workflow import backup_database, require_user
from src.config import Config
from src.database import (AnalysisRecord, AuditLog, PRIVILEGED_ROLES, ROLES, SessionLocal, SystemSetting, User,
                          assignable_roles, can_manage_account, get_engine, log_audit)
from src.serving import inventory, selection, activate

st.set_page_config(page_title="MammoAI · Administración", page_icon=":material/admin_panel_settings:", layout="wide")
au.inject_css()
au.navigation()
identity = au.login_form(("admin",), "admin")
if identity is None:
    st.stop()
au.page_header_html("Administración y auditoría", "admin_panel_settings", "Accesos, trazabilidad y configuración · Cada cambio importante requiere confirmación")
au.support_notice()
with SessionLocal() as db:
    require_user(db, identity, ("admin",))
    users = db.query(User).order_by(User.username).all()
    metrics = (len(users), db.query(AnalysisRecord).count(), db.query(AnalysisRecord).filter_by(reviewed=False).count(),
               db.query(AuditLog).filter(AuditLog.created_at >= datetime.now(timezone.utc) - timedelta(hours=24)).count())
for col, label, value in zip(st.columns(4), ["Cuentas", "Estudios recibidos", "Sin revisión", "Eventos · 24 h"], metrics):
    col.metric(label, value)
accounts_tab, studies_tab, settings_tab, audit_tab = st.tabs(["Usuarios y accesos", "Asignación de estudios", "Configuración del sistema", "Auditoría"])

with accounts_tab:
    st.subheader("Accesos con responsabilidad")
    st.dataframe(pd.DataFrame([{"Usuario": u.username, "Nombre": u.full_name or "—", "Rol": u.role,
                                "Activo": u.is_active, "MFA": u.mfa_enabled} for u in users]), hide_index=True, width="stretch")
    left, right = st.columns(2, gap="large")
    with left, st.container(border=True):
        st.markdown("#### Crear cuenta")
        with st.form("create_account", clear_on_submit=True):
            username = st.text_input("Usuario nuevo", max_chars=50)
            full_name = st.text_input("Nombre para mostrar", max_chars=120)
            password = st.text_input("Contraseña inicial", type="password", max_chars=128)
            creatable = assignable_roles(identity["role"])
            role = st.selectbox("Rol de la cuenta", creatable, index=creatable.index("paciente"))
            confirm = st.checkbox("He comprobado la identidad y autorizo este acceso.")
            save = st.form_submit_button("Crear cuenta", type="primary")
        if save:
            problems = password_problems(password, username.strip())
            valid_name = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,49}", username.strip()) is not None  # PARCHE-11
            if not confirm or not valid_name or problems:
                st.error("Confirma la identidad y usa un usuario de 3 a 50 caracteres (letras, números, punto, guion o guion bajo). "
                         + ("La contraseña debe tener: " + ", ".join(problems) + "." if problems else ""))
            else:
                try:
                    with SessionLocal() as db:
                        admin = require_user(db, identity, ("admin",))
                        if role not in assignable_roles(admin.role):
                            raise PermissionError("Solo el superadministrador puede crear cuentas administradoras.")
                        account = User(username=username.strip(), full_name=full_name.strip() or None, password_hash=hash_password(password), role=role)
                        db.add(account)
                        db.flush()
                        log_audit(db, admin.id, "streamlit", "user_create", str(account.id), {"role": role}, commit=False)
                        db.commit()
                    st.rerun()
                except PermissionError as exc:
                    st.error(str(exc))
                except IntegrityError:
                    st.error("Ese usuario ya existe.")
                except Exception:
                    st.error("No se pudo crear la cuenta. No se guardaron cambios parciales.")
    with right, st.container(border=True):
        st.markdown("#### Modificar acceso")
        if users:
            options = {str(u.id): f"{u.username} · {u.role}" for u in users if can_manage_account(identity["role"], u.role)}
            target_id = st.selectbox("Cuenta", list(options), format_func=options.get)
            selected = next(u for u in users if str(u.id) == target_id)
            role_choices = assignable_roles(identity["role"])
            if selected.role not in role_choices:
                role_choices = (selected.role, *role_choices)
            if identity["role"] != "superadmin":
                st.caption("Las cuentas administradoras solo las gestiona el superadministrador.")
            with st.form(f"edit_account_{target_id}"):
                role = st.selectbox("Rol", role_choices, index=role_choices.index(selected.role))
                active = st.checkbox("Cuenta activa", value=selected.is_active)
                reset_mfa = st.checkbox("Restablecer MFA (requiere verificar identidad)")
                new_password = st.text_input("Nueva contraseña (vacío = conservar)", type="password", max_chars=128)
                confirm = st.checkbox("Confirmo el cambio de acceso de esta cuenta.")
                save = st.form_submit_button("Guardar permisos")
            if save:
                try:
                    if not confirm or (new_password and password_problems(new_password, selected.username)):
                        raise ValueError("Confirma el cambio. Si cambias la contraseña, debe tener: "
                                         + ", ".join(password_problems(new_password or "", selected.username) or ["—"]) + ".")
                    with SessionLocal() as db:
                        admin = require_user(db, identity, ("admin",))
                        target = db.get(User, uuid.UUID(target_id))
                        if not can_manage_account(admin.role, target.role) or (role != target.role and role not in assignable_roles(admin.role)):
                            raise PermissionError("Solo el superadministrador puede gestionar cuentas administradoras.")
                        if target.id == admin.id and (not active or role != admin.role):
                            raise ValueError("No puedes revocar tu propia administración desde esta sesión.")
                        if target.role == "superadmin" and (role != "superadmin" or not active) and db.query(User).filter_by(role="superadmin", is_active=True).count() <= 1:
                            raise ValueError("Debe quedar al menos una cuenta superadministradora activa.")
                        target.role, target.is_active = role, active
                        if reset_mfa:
                            target.mfa_enabled, target.mfa_secret = False, None
                        if new_password:
                            target.password_hash = hash_password(new_password)
                        log_audit(db, admin.id, "streamlit", "user_update", target_id,
                                  {"role": role, "active": active, "mfa_reset": reset_mfa, "password_reset": bool(new_password)}, commit=False)
                        db.commit()
                    st.rerun()
                except (ValueError, PermissionError) as exc:
                    st.error(str(exc))
                except Exception:
                    st.error("No se pudo actualizar la cuenta.")
    st.caption("Administrar el sistema no otorga permiso para firmar o publicar una revisión radiológica. El registro público solo permite cuentas paciente.")
    if st.button("Preparar exportación de revisiones"):
        from src.feedback import export_feedback_csv
        from src.clinical_workflow import storage_root
        with SessionLocal() as db:
            admin = require_user(db, identity, ("admin",))
            path = export_feedback_csv(db, storage_root() / "exports" / f"feedback_{uuid.uuid4().hex}.csv")
            log_audit(db, admin.id, "streamlit", "feedback_export_prepared", "feedback")
        au.private_download("Descargar revisiones CSV", path.read_bytes(), "revisiones.csv", "text/csv")

with studies_tab:
    st.subheader("Vincular y asignar estudios")
    st.write("Comprueba la identidad antes de vincular una cuenta. No se deduce propiedad por nombre de archivo ni por correo.")
    with SessionLocal() as db:
        studies = db.query(AnalysisRecord).filter(AnalysisRecord.published_at.is_(None)).order_by(AnalysisRecord.created_at.desc()).all()
    choices = {r.id: f"#{r.id} · {au.local_time(r.created_at)} · {au.status_label(r.status)}" for r in studies}
    if not choices:
        st.info("No hay estudios pendientes de asignación o publicación.")
    else:
        study_id = st.selectbox("Estudio a asignar", list(choices), format_func=choices.get)
        record = next(r for r in studies if r.id == study_id)
        patients = {None: "No vincular", **{str(u.id): u.full_name or u.username for u in users if u.role == "paciente" and u.is_active}}
        doctors = {None: "Sin asignación", **{str(u.id): u.full_name or u.username for u in users if u.role == "medico" and u.is_active}}
        with st.form(f"assign_{study_id}"):
            owner = st.selectbox("Paciente", list(patients), format_func=patients.get,
                                 index=list(patients).index(str(record.owner_id)) if str(record.owner_id) in patients else 0)
            doctor = st.selectbox("Profesional", list(doctors), format_func=doctors.get,
                                  index=list(doctors).index(str(record.assigned_to)) if str(record.assigned_to) in doctors else 0)
            confirm = st.checkbox("He verificado la identidad y la autorización para compartir este estudio.")
            save = st.form_submit_button("Guardar asignación")
        if save:
            try:
                if not confirm:
                    raise ValueError("Confirma la verificación de identidad.")
                with SessionLocal() as db:
                    admin = require_user(db, identity, ("admin",))
                    record = db.get(AnalysisRecord, study_id)
                    if record.published_at:
                        raise ValueError("No se puede reasignar un informe publicado.")
                    for account_id, expected_role in ((owner, "paciente"), (doctor, "medico")):
                        if account_id:
                            account = db.get(User, uuid.UUID(account_id))
                            if account is None or not account.is_active or account.role != expected_role:
                                raise ValueError("La cuenta seleccionada ya no está disponible; actualiza la página.")
                    record.owner_id = uuid.UUID(owner) if owner else None
                    record.assigned_to = uuid.UUID(doctor) if doctor else None
                    log_audit(db, admin.id, "streamlit", "study_assigned", f"analysis:{study_id}",
                              {"owner_id": owner, "assigned_to": doctor}, commit=False)
                    db.commit()
                st.success("Asignación guardada.")
            except (ValueError, PermissionError) as exc:
                st.error(str(exc))
            except Exception:
                st.error("No se guardó la asignación.")

with settings_tab:
    st.subheader("Modelo y punto operativo")
    state = selection()
    catalog = inventory()
    st.info(f"Modelo servido para investigación: {state['name']} · Umbral de Maligno: {state['threshold']:.2f}")
    st.dataframe(pd.DataFrame([{"Checkpoint": item["name"], "Entrada": item["input_size"], "Elegible": item["eligible"],
                                "Estado": item["reason"], "SHA-256": item["sha256"]} for item in catalog]), hide_index=True, width="stretch")
    eligible = [item["name"] for item in catalog if item["eligible"]]
    if eligible:
        selected_name = st.selectbox("Modelo activo de investigación", eligible, index=eligible.index(state["name"]) if state["name"] in eligible else 0)
        item = next(item for item in catalog if item["name"] == selected_name)
        points = item["operating_points"]
        threshold = st.slider("Umbral de Maligno", .01, .99, float(state["threshold"]), .01, disabled=not bool(points))
        if item.get("class_thresholds"):
            ct = item["class_thresholds"]
            st.caption(
                f"Regla de decisión (igual que la evaluación): clase = argmax(p / umbral), con Normal {ct['Normal']:.4f}, "
                f"Benigno {ct['Benigno']:.4f} y Maligno según este control. La alerta se activa cuando la clase decidida es Maligno."
                + (" Incluye TTA (promedio con el reflejo horizontal)." if item.get("tta") else "")
            )
        else:
            st.caption("Regla de alerta: P(Maligno) ≥ umbral.")
        if points:
            st.dataframe(pd.DataFrame(points), hide_index=True, width="stretch")
            point = next((p for p in points if abs(p["threshold"] - threshold) < 1e-8), None)
            if point:
                st.info(f"Validación: sensibilidad {point['sensitivity']:.1%} · especificidad {point['specificity']:.1%} · n={point['n']}")
                if point["sensitivity"] < .85:
                    st.warning("Este punto no alcanza la meta del proyecto (sensibilidad de Maligno ≥ 85 %) en la validación registrada.")
            else:
                st.warning("El umbral seleccionado no tiene un punto de validación registrado y no se puede guardar.")
        else:
            st.caption("Calibración bloqueada: faltan puntos operativos válidos sobre validación; no se infiere sensibilidad moviendo un control.")
        with st.form("activate_model"):
            reason = st.text_input("Motivo del cambio", max_chars=250)
            confirm = st.checkbox("Confirmo el cambio para futuras inferencias; los resultados históricos no cambiarán.")
            apply = st.form_submit_button("Validar carga y aplicar", type="primary")
        if apply:
            try:
                if not confirm:
                    raise ValueError("Confirma el cambio de configuración.")
                with st.spinner("Validando checkpoint en CPU antes de aplicar…"):
                    activate(identity, selected_name, threshold, reason, state["revision"])
                st.success("Configuración registrada. Los servicios consultan la nueva identidad antes de cada inferencia.")
            except (ValueError, PermissionError) as exc:
                st.error(str(exc))
            except Exception:
                st.error("No se aplicó el cambio. El servicio conserva su selección anterior.")
    st.caption("Los checkpoints futuros requieren manifiesto .serving.json con hash, preprocesamiento, clases y evidencia de validación, además del registro de modelo. El modelo 1024 scratch cuenta con manifiesto validado; 768 permanece descartado.")
    st.divider()
    st.subheader("Recepción DICOM")
    cfg = Config()
    host = str(cfg.get("dicom_server", "host", default="0.0.0.0"))
    port = int(cfg.get("dicom_server", "port", default=4242))
    ae = str(cfg.get("dicom_server", "ae_title", default="MAMMOAI"))
    a, b, c = st.columns(3)
    a.metric("AE Title configurado", ae)
    b.metric("Puerto configurado", port)
    c.metric("Recepción", "No verificada")
    if st.button("Comprobar puerto local", icon=":material/network_check:"):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                st.info("Puerto TCP accesible. Esto no confirma identidad del listener ni recepción C-STORE.")
        except OSError:
            st.warning("No se observa un servicio TCP en ese puerto local.")
        st.caption(f"Comprobación: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC")
    st.caption(f"Interfaz configurada: {host}. Consultar esta página no inicia ni detiene el servidor y no envía imágenes.")
    st.divider()
    st.subheader("Base de datos y conservación")
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        st.success(f"Conexión comprobada · {get_engine().dialect.name} · esquema clínico B")
    except Exception:
        st.error("No se pudo verificar la conexión.")
    with SessionLocal() as db:
        last_backup = db.get(SystemSetting, "last_backup")
        st.caption(f"Última copia registrada: {last_backup.value['at']}" if last_backup else "No hay una copia registrada por este panel.")
    confirm_backup = st.checkbox("Autorizo crear una copia local que contiene información sensible.")
    if st.button("Crear copia de seguridad SQLite", disabled=not confirm_backup or get_engine().dialect.name != "sqlite"):
        try:
            with SessionLocal() as db:
                admin = require_user(db, identity, ("admin",))
                target = backup_database()
                value = {"at": datetime.now(timezone.utc).isoformat(), "filename": target.name}
                setting = db.get(SystemSetting, "last_backup")
                if setting:
                    setting.value, setting.updated_by = value, admin.id
                else:
                    db.add(SystemSetting(key="last_backup", value=value, updated_by=admin.id))
                log_audit(db, admin.id, "streamlit", "database_backup", target.name, commit=False)
                db.commit()
            st.success("Copia SQLite creada y registrada en almacenamiento local protegido.")
        except Exception:
            st.error("No se pudo completar o registrar la copia. Verifica almacenamiento y auditoría antes de repetir.")
    st.caption("Restauración, borrado y migración a PostgreSQL no se ejecutan desde esta pantalla para evitar pérdida accidental de datos.")

with audit_tab:
    st.subheader("Registro de auditoría")
    st.info("Eventos de solo inserción: protegidos contra UPDATE/DELETE en ORM y SQLite. Esto no equivale a almacenamiento WORM ni demuestra cumplimiento HIPAA; el administrador del sistema operativo aún controla el archivo.")
    with SessionLocal() as db:
        actions = [row[0] for row in db.query(AuditLog.action_type).distinct().all()]
    cols = st.columns(3)
    actions_selected = cols[0].multiselect("Acciones", sorted(actions))
    since = cols[1].date_input("Desde (UTC)", datetime.now(timezone.utc).date() - timedelta(days=30))
    amount = cols[2].selectbox("Eventos a mostrar", [50, 100, 250, 500])
    with SessionLocal() as db:
        require_user(db, identity, ("admin",))
        query = db.query(AuditLog).filter(AuditLog.created_at >= datetime.combine(since, datetime.min.time()))
        if actions_selected:
            query = query.filter(AuditLog.action_type.in_(actions_selected))
        total = query.count()
        logs = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(amount).all()
    export = pd.DataFrame([{"Evento": row.id, "Fecha UTC": str(row.created_at), "Acción": row.action_type,
                            "Actor": str(row.user_id) if row.user_id else "Servicio / legado", "Recurso": row.resource_affected or "—"} for row in logs])
    st.caption(f"Mostrando {len(logs)} de {total} eventos coincidentes. No se muestran contraseñas, secretos ni contenido clínico.")
    st.dataframe(export, hide_index=True, width="stretch")
    if not export.empty and st.button("Preparar exportación de auditoría"):
        with SessionLocal() as db:
            admin = require_user(db, identity, ("admin",))
            log_audit(db, admin.id, "streamlit", "audit_export_prepared", "audit", {"rows": len(export)})
        safe = export.map(lambda value: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value)
        au.private_download("Descargar eventos CSV", safe.to_csv(index=False).encode("utf-8-sig"), file_name="auditoria.csv", mime="text/csv", on_click="ignore")
