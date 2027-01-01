-- Run once as the PostgreSQL superuser:
--   psql -U postgres -h localhost -f setup\create_database.sql
-- Creates the roles, the database and the TimescaleDB extension.
-- Classroom passwords: change them (and config.py / the EMGDS_* variables) for real use.

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'emg') THEN
    CREATE ROLE emg LOGIN PASSWORD 'emg_password';
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'emg_ro') THEN
    CREATE ROLE emg_ro LOGIN PASSWORD 'emg_ro_password';
  END IF;
END $$;

SELECT 'CREATE DATABASE emg_datastore OWNER emg'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'emg_datastore') \gexec

\connect emg_datastore
CREATE EXTENSION IF NOT EXISTS timescaledb;
GRANT CONNECT ON DATABASE emg_datastore TO emg_ro;
GRANT USAGE ON SCHEMA public TO emg_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE emg IN SCHEMA public GRANT SELECT ON TABLES TO emg_ro;
