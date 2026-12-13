"""Database access layer for the DefectRadar Streamlit app.

Connection settings, first match wins:
  1. a [postgres] section in Streamlit secrets (.streamlit/secrets.toml or the
     hosting platform's secrets settings), used when the app is deployed. It
     holds either url = "postgresql://..." or host/port/user/password/dbname;
  2. DATABASE_URL, then the standard PG* environment variables, with the
     project's .env file loaded first (the same convention as scripts/db.py).
No credentials are stored in code.

Every read runs in its own short transaction. Every write runs in ONE
transaction that first sets app.actor, so the audit trigger fn_audit()
records who made the change. Errors are rolled back and turned into a short
message that names the constraint or trigger that rejected the write.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg2
from psycopg2 import pool
from psycopg2.extensions import AsIs, register_adapter

# Values read into pandas come back as numpy scalars; let psycopg2 send them as parameters.
register_adapter(np.integer, lambda v: AsIs(int(v)))
register_adapter(np.floating, lambda v: AsIs(float(v)))
register_adapter(np.bool_, lambda v: AsIs(bool(v)))

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def connection_params() -> dict:
    """Return keyword arguments for psycopg2.connect (no secrets are logged)."""
    try:
        import streamlit as st
        if "postgres" in st.secrets:
            section = dict(st.secrets["postgres"])
            return {"dsn": section["url"]} if "url" in section else section
    except Exception:  # no secrets file, or not running under Streamlit
        pass
    _load_env_file()
    if os.environ.get("DATABASE_URL"):
        return {"dsn": os.environ["DATABASE_URL"]}
    # libpq reads PGHOST, PGPORT, PGUSER, PGPASSWORD itself
    return {"dbname": os.environ.get("PGDATABASE", "defectradar")}


_POOL: pool.ThreadedConnectionPool | None = None


def get_pool() -> pool.ThreadedConnectionPool:
    global _POOL
    if _POOL is None or _POOL.closed:
        _POOL = pool.ThreadedConnectionPool(1, 8, **connection_params(),
                                            application_name="defectradar_app")
    return _POOL


def reset_pool() -> None:
    global _POOL
    if _POOL is not None and not _POOL.closed:
        _POOL.closeall()
    _POOL = None


@contextmanager
def connection():
    """Borrow a pooled connection; broken connections are discarded, not reused."""
    p = get_pool()
    conn = p.getconn()
    if conn.closed:
        p.putconn(conn, close=True)
        conn = p.getconn()
    broken = False
    try:
        yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        raise
    finally:
        p.putconn(conn, close=broken or bool(conn.closed))


# Set per transaction (not per session) so it also works through a transaction-mode
# connection pooler such as Neon's or Supabase's.
_TX_SETUP = "SET LOCAL search_path TO dr, public; SET LOCAL statement_timeout = 60000"


def _to_frame(cur) -> pd.DataFrame:
    cols = [d.name for d in cur.description]
    df = pd.DataFrame(cur.fetchall(), columns=cols)
    for col in df.columns:  # NUMERIC arrives as Decimal; charts need floats
        if df[col].dtype == object:
            sample = df[col].dropna()
            if not sample.empty and isinstance(sample.iloc[0], Decimal):
                df[col] = df[col].astype(float)
    return df


def query(sql: str, params: dict | tuple | None = None) -> pd.DataFrame:
    """Run a read-only query and return a DataFrame."""
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(_TX_SETUP)
                cur.execute(sql, params)
                df = _to_frame(cur)
        finally:
            conn.rollback()  # end the read transaction
    return df


def scalar(sql: str, params: dict | tuple | None = None):
    df = query(sql, params)
    if df.empty:
        return None
    value = df.iat[0, 0]
    return value.item() if isinstance(value, np.generic) else value


def execute(sql: str, params: dict | tuple | None = None, *, actor: str) -> pd.DataFrame | int:
    """Run one write statement in its own transaction, as `actor` (for the audit log).

    Returns the RETURNING rows as a DataFrame, or the affected row count.
    Any error rolls back the whole transaction and is re-raised.
    """
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(_TX_SETUP)
                cur.execute("SELECT set_config('app.actor', %s, true)", (actor,))
                cur.execute(sql, params)
                result = _to_frame(cur) if cur.description else cur.rowcount
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------------------------
# Readable error messages
# ---------------------------------------------------------------------------
SQLSTATE_LABELS = {
    "23514": "Rejected by a database rule (CHECK constraint or trigger)",
    "23505": "Rejected: this would create a duplicate",
    "23503": "Rejected: it refers to something that does not exist, or is still in use",
    "23502": "Rejected: a required value is missing",
    "22001": "Rejected: text is too long",
    "22003": "Rejected: number is out of range",
    "22007": "Rejected: invalid date",
    "22008": "Rejected: invalid date",
    "22P02": "Rejected: invalid value",
    "57014": "The query took too long and was cancelled",
}


def explain_error(exc: Exception) -> str:
    """Turn a database error into one line that says what rejected the write."""
    if isinstance(exc, psycopg2.Error) and exc.pgcode:
        label = SQLSTATE_LABELS.get(exc.pgcode, "Database error")
        detail = (exc.diag.message_primary or str(exc)).strip()
        constraint = exc.diag.constraint_name
        where = f" · constraint `{constraint}`" if constraint else ""
        return f"{label}: {detail}{where} · SQLSTATE {exc.pgcode}"
    if isinstance(exc, psycopg2.OperationalError):
        return f"Cannot reach the database: {str(exc).strip().splitlines()[0]}"
    return f"{type(exc).__name__}: {exc}"


def run_rejection_checks(cases: list[tuple[str, str, dict | None, bool]]) -> pd.DataFrame:
    """Try each write inside ONE transaction that is always rolled back.

    cases: (label, sql, params, should_succeed). Each case runs under its own
    SAVEPOINT so one rejection does not abort the others. Nothing is kept.
    """
    rows = []
    with connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(_TX_SETUP)
                cur.execute("SELECT set_config('app.actor', 'integrity_check', true)")
                for label, sql, params, should_succeed in cases:
                    cur.execute("SAVEPOINT sp")
                    try:
                        cur.execute(sql, params)
                        outcome = "accepted"
                        code = constraint = message = ""
                        cur.execute("RELEASE SAVEPOINT sp")
                    except psycopg2.Error as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp")
                        outcome = "rejected"
                        code = e.pgcode or ""
                        constraint = e.diag.constraint_name or ""
                        message = (e.diag.message_primary or str(e)).strip()
                    expected = "accepted" if should_succeed else "rejected"
                    rows.append({"check": label, "expected": expected, "outcome": outcome,
                                 "result": "PASS" if outcome == expected else "FAIL",
                                 "sqlstate": code, "constraint": constraint, "message": message})
        finally:
            conn.rollback()
    return pd.DataFrame(rows)
