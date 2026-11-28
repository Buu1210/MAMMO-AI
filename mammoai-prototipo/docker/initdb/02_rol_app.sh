#!/bin/bash
# Se ejecuta una sola vez, al crear la base por primera vez (después de 01_mammo_ai_bd.sql).
# Da al rol de la aplicación (mammo_app, mínimo privilegio) su contraseña real y la propiedad
# de la base para que pueda crear sus propias tablas en el esquema public.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v pw="$MAMMO_APP_PASSWORD" <<'EOSQL'
ALTER ROLE mammo_app WITH LOGIN PASSWORD :'pw';
ALTER DATABASE mammo_ai OWNER TO mammo_app;
ALTER ROLE mammo_app SET search_path = public, mammo_ai;
EOSQL
