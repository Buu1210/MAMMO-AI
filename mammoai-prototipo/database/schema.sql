-- ============================================
-- MammoAI Enterprise v2.0 — Esquema PostgreSQL
-- ============================================
-- DDL equivalente a los modelos ORM de src/database.py.
-- El sembrado del usuario administrador lo realiza init_db()
-- (contraseña con scrypt), no se incluye INSERT de ejemplo.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ── Usuarios con RBAC ──────────────────────
CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username        VARCHAR(50) UNIQUE NOT NULL,
    email           VARCHAR(255) UNIQUE,
    full_name       VARCHAR(120),
    password_hash   VARCHAR(255) NOT NULL,
    role            VARCHAR(20) NOT NULL DEFAULT 'medico'
                    CHECK (role IN ('admin', 'medico', 'operador', 'auditor')),
    mfa_secret      VARCHAR(64),
    mfa_enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    last_login_at   TIMESTAMP WITH TIME ZONE
);

-- ── Registro de análisis clínicos (revisables) ──
CREATE TABLE analysis_records (
    id                  BIGSERIAL PRIMARY KEY,
    report_id           VARCHAR(24),
    patient_id_anon     VARCHAR(64),
    image_path          VARCHAR(500),
    prediction_label    VARCHAR(20),
    birads_category     VARCHAR(16),
    risk_level          VARCHAR(16),
    density_label       VARCHAR(48),
    is_demo             BOOLEAN NOT NULL DEFAULT FALSE,
    reviewed            BOOLEAN NOT NULL DEFAULT FALSE,
    reviewed_by         UUID REFERENCES users(id),
    reviewed_at         TIMESTAMP WITH TIME ZONE,
    feedback_label      VARCHAR(20),
    feedback_density    VARCHAR(48),
    feedback_birads     VARCHAR(16),
    feedback_comment    VARCHAR(500),
    agreement           BOOLEAN,
    created_by          UUID REFERENCES users(id),
    created_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- ── Pistas de Auditoría Inmutables (Audit Logs) ──
CREATE TABLE audit_logs (
    id                  BIGSERIAL PRIMARY KEY,
    user_id             UUID REFERENCES users(id),
    ip_address          VARCHAR(45) NOT NULL DEFAULT 'unknown',
    action_type         VARCHAR(50) NOT NULL,
    resource_affected   VARCHAR(100),
    details             JSONB,
    created_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- ── Índices ─────────────────────────────────
CREATE INDEX idx_audit_created       ON audit_logs(created_at);
CREATE INDEX idx_audit_action        ON audit_logs(action_type);
CREATE INDEX idx_analysis_created    ON analysis_records(created_at);
CREATE INDEX idx_analysis_birads     ON analysis_records(birads_category);
CREATE INDEX idx_users_role          ON users(role);
