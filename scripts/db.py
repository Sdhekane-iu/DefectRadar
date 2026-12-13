"""Database connection helper for DefectRadar scripts.

Connection settings come from the standard PostgreSQL environment variables
(PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE). If a .env file exists in the
project root, its KEY=VALUE lines are loaded first (real environment variables win).
No credentials are stored in code.
"""
import os
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = ROOT / "sql"
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs"


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
os.environ.setdefault("PGDATABASE", "defectradar")


def db_name() -> str:
    return os.environ["PGDATABASE"]


def database_url() -> str | None:
    """A full connection string (e.g. from Neon) in DATABASE_URL takes precedence over PG* variables."""
    return os.environ.get("DATABASE_URL") or None


def connect(dbname: str | None = None):
    """Connect using DATABASE_URL if set, otherwise the PG* environment variables."""
    if database_url() and dbname is None:
        return psycopg2.connect(database_url())
    return psycopg2.connect(dbname=dbname or db_name())


def ensure_database() -> None:
    """Create the target database if it does not exist yet."""
    if database_url():
        print("using DATABASE_URL; the database must already exist")
        return
    name = db_name()
    try:
        conn = psycopg2.connect(dbname="postgres")
    except psycopg2.OperationalError:
        # Hosted services (e.g. Neon, Supabase) may not expose a "postgres" database;
        # there the target database is created in the provider's console instead.
        print(f"could not open the 'postgres' database; assuming '{name}' already exists")
        return
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if cur.fetchone() is None:
            cur.execute(f'CREATE DATABASE "{name}" ENCODING \'UTF8\'')
            print(f"created database {name}")
    conn.close()


def run_sql_file(conn, filename: str) -> None:
    path = SQL_DIR / filename
    with conn.cursor() as cur:
        cur.execute(path.read_text(encoding="utf-8"))
    conn.commit()
    print(f"ran {filename}")
