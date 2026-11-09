import argparse
from contextlib import closing
import getpass
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn, parse_dsn
from dotenv import load_dotenv, set_key, unset_key

ROOT = Path(__file__).resolve().parent
ROLE = "tsun_controller_app"
TABLE_COLUMNS = {
    "history": ("id", "ts", "uid", "server", "player", "likes_before", "likes_after",
                "given", "ok", "source", "job_id", "ip", "detail"),
    "jobs": ("id", "name", "uid", "server", "kind", "interval_minutes", "daily_time",
             "max_runs", "runs_done", "enabled", "created_at", "last_run", "last_ok",
             "last_given", "next_run", "note"),
    "job_logs": ("id", "job_id", "ts", "ok", "given", "duration_s", "detail"),
}


def connection_options(dsn, project_ref):
    if not re.fullmatch(r"[a-z]{20}", project_ref):
        raise ValueError("Use the project reference shown in the Supabase dashboard.")
    try:
        options = parse_dsn(dsn)
    except psycopg2.Error:
        raise ValueError("Invalid PostgreSQL connection string.") from None
    host = options.get("host", "")
    user = options.get("user", "")
    direct = host == f"db.{project_ref}.supabase.co" and user == "postgres"
    pooled = host.endswith(".pooler.supabase.com") and user == f"postgres.{project_ref}"
    if not (direct or pooled):
        raise ValueError("The setup connection must be the approved project's postgres connection.")
    if options.get("sslmode", "require") not in ("require", "verify-ca", "verify-full"):
        raise ValueError("SSL is required for Supabase connections.")
    options.setdefault("sslmode", "require")
    options["connect_timeout"] = "10"
    return options


def read_sqlite_snapshot(path):
    if not path.is_file():
        raise ValueError("The SQLite database does not exist; omit --import-sqlite for a new install.")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source, source:
        source.execute("BEGIN")
        return {table: source.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
        ).fetchall() for table, columns in TABLE_COLUMNS.items()}


def copy_snapshot(cur, snapshot):
    cur.execute("LOCK TABLE tsun_controller.history, tsun_controller.jobs, "
                "tsun_controller.job_logs IN SHARE ROW EXCLUSIVE MODE")
    for table in TABLE_COLUMNS:
        cur.execute(sql.SQL("SELECT COUNT(*) FROM tsun_controller.{}").format(sql.Identifier(table)))
        if cur.fetchone()[0]:
            raise ValueError("Import requires empty destination tables; existing Supabase data was not changed.")
    for table, columns in TABLE_COLUMNS.items():
        statement = sql.SQL("INSERT INTO tsun_controller.{} ({}) VALUES ({})").format(
            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        )
        cur.executemany(statement, snapshot[table])
        cur.execute(sql.SQL(
            "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
            "COALESCE(MAX(id), 1), COUNT(*) > 0) FROM tsun_controller.{}"
        ).format(sql.Identifier(table)), (f"tsun_controller.{table}",))
        cur.execute(sql.SQL("SELECT COUNT(*) FROM tsun_controller.{}").format(sql.Identifier(table)))
        if cur.fetchone()[0] != len(snapshot[table]):
            raise ValueError("Imported row counts do not match; the import was rolled back.")


def configure(admin_dsn, project_ref, snapshot=None, env_path=None):
    options = connection_options(admin_dsn, project_ref)
    env_path = env_path or ROOT / ".env"
    password = secrets.token_urlsafe(36)
    runtime_options = dict(options)
    runtime_options["user"] = ROLE + (f".{project_ref}" if options["user"].startswith("postgres.") else "")
    runtime_options["password"] = password
    runtime_dsn = make_dsn(**runtime_options)
    with closing(psycopg2.connect(**options, application_name="tsun-controller-setup")) as conn, conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '60s'")
            cur.execute("SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (ROLE,))
            role = cur.fetchone()
            if role is None:
                raise ValueError("Apply the controller_storage migration before configuring the login.")
            if role[0]:
                raise ValueError("The app login is already configured; keep the existing SUPABASE_DB_URL.")
            if role[1] or role[2]:
                raise ValueError("The app role must not be privileged or bypass RLS.")
            if snapshot is not None:
                copy_snapshot(cur, snapshot)
            cur.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(ROLE), sql.Literal(password),
            ))
            cur.execute("INSERT INTO tsun_controller.events (ts, level, msg, src) VALUES (%s, %s, %s, %s)",
                        (time.time(), "info", "Supabase controller storage configured", "app"))
    set_key(str(env_path), "SUPABASE_DB_URL", runtime_dsn)
    unset_key(str(env_path), "SUPABASE_SETUP_DB_URL")
    with closing(psycopg2.connect(runtime_dsn, application_name="tsun-controller-verify")) as conn, conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_user")
            if cur.fetchone()[0] != ROLE:
                raise ValueError("Runtime connection did not use the restricted app role.")
            for table in (*TABLE_COLUMNS, "events"):
                cur.execute(sql.SQL("SELECT COUNT(*) FROM tsun_controller.{}").format(sql.Identifier(table)))
                cur.fetchone()
    return {table: len(rows) for table, rows in (snapshot or {}).items()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--import-sqlite", action="store_true")
    parser.add_argument("--workers-stopped", action="store_true")
    args = parser.parse_args()
    if args.import_sqlite and not args.workers_stopped:
        parser.error("Stop the old app and its workers, then pass --workers-stopped before copying SQLite data.")
    load_dotenv(ROOT / ".env")
    dsn = os.getenv("SUPABASE_SETUP_DB_URL", "").strip()
    if not dsn:
        dsn = getpass.getpass("Supabase postgres connection string (hidden): ").strip()
    try:
        snapshot = read_sqlite_snapshot(ROOT / "data" / "controller.db") if args.import_sqlite else None
        counts = configure(dsn, args.project_ref, snapshot)
    except ValueError as exc:
        parser.exit(1, f"Setup stopped: {exc}\n")
    except (psycopg2.Error, OSError) as exc:
        parser.exit(1, f"Setup failed ({type(exc).__name__}); verify connection, SSL and local file permissions.\n")
    print("Supabase runtime connection verified and saved to .env; setup credentials removed.")
    if counts:
        print("SQLite rows copied:", counts)
    print("Restart the app only after setup succeeds. The original SQLite file is unchanged.")


if __name__ == "__main__":
    main()
