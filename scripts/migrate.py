"""Checksum-verified, transactional SQL migrations, then provision the runtime role."""
import argparse
import hashlib
import os
from pathlib import Path
import psycopg2 as psycopg
from psycopg2 import sql
from app.db import connect

ROOT = Path(__file__).resolve().parents[1]


def migrate(until=None):
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(72401, 0)')
        db.execute('CREATE TABLE IF NOT EXISTS public.schema_migrations '
                   '(name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz DEFAULT now())')
        for path in sorted((ROOT / 'migrations').glob('*.sql')):
            if until and path.name > until:
                break
            content = path.read_text()
            checksum = hashlib.sha256(content.encode()).hexdigest()
            previous = db.execute('SELECT checksum FROM public.schema_migrations WHERE name=%s', (path.name,)).fetchone()
            if previous:
                if previous['checksum'] != checksum:
                    raise RuntimeError(f'Migration was modified after applying: {path.name}')
                continue
            db.execute(content)
            db.execute('INSERT INTO public.schema_migrations(name,checksum) VALUES (%s,%s)', (path.name, checksum))
            print('Applied', path.name)
    if until:
        return
    password = os.environ.get('APP_DB_PASSWORD')
    if not password or len(password) < 10:
        raise RuntimeError('Set APP_DB_PASSWORD (at least 10 characters)')
    with connect() as db:
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='clinic_app'").fetchone():
            db.execute('CREATE ROLE clinic_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT')
        db.execute(sql.SQL('ALTER ROLE clinic_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {}').format(sql.Literal(password)))
        db.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        db.execute('REVOKE ALL ON SCHEMA clinic FROM PUBLIC')
        db.execute('GRANT USAGE ON SCHEMA clinic TO clinic_app')
        db.execute('REVOKE ALL ON ALL TABLES IN SCHEMA clinic FROM clinic_app')
        db.execute('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic FROM PUBLIC, clinic_app')
        # Trusted API needs SELECT for explicit projections; staff roles are enforced by the API.
        db.execute('GRANT SELECT ON ALL TABLES IN SCHEMA clinic TO clinic_app')
        db.execute('GRANT INSERT, DELETE ON clinic.auth_sessions TO clinic_app')
        db.execute('GRANT EXECUTE ON FUNCTION clinic.execute(text,jsonb), clinic.refresh_reports() TO clinic_app')
        db.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA clinic REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC')
    print('Runtime role provisioned')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--until', help='Apply through this filename, without runtime-role provisioning')
    migrate(parser.parse_args().until)
