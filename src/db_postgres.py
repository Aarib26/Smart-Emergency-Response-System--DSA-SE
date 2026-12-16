"""
db_postgres.py — PostgreSQL drop-in replacement for db.py (SQLite)

WHEN TO USE THIS
────────────────
SQLite (db.py) is correct for the academic prototype — single process,
single machine, no concurrent writes.

Switch to this file when:
  • The system is deployed to a real server with concurrent users
  • Multiple Flask workers (gunicorn) need shared database access
  • Incident records need to survive container rebuilds without a volume mount
  • A DBA needs to run queries directly on a live database

HOW TO ACTIVATE (3 steps)
─────────────────────────
1.  pip install psycopg2-binary

2.  Set the connection string as an environment variable:
        DATABASE_URL=postgresql://sers_user:password@db-host:5432/sers

    In docker-compose.yml add:
        services:
          sers:
            environment:
              - DATABASE_URL=postgresql://sers:sers@postgres:5432/sers
          postgres:
            image: postgres:16
            environment:
              POSTGRES_DB: sers
              POSTGRES_USER: sers
              POSTGRES_PASSWORD: sers
            volumes:
              - pg_data:/var/lib/postgresql/data
        volumes:
          pg_data:

3.  In app.py replace:
        from db import (init_db, create_incident, update_status,
                        create_notification, get_notifications_since,
                        get_active, get_history)
    with:
        from db_postgres import (init_db, create_incident, update_status,
                                 create_notification, get_notifications_since,
                                 get_active, get_history)

    Nothing else in app.py changes — all function signatures are identical.

SCHEMA
──────
Run init_db() once on first start. It creates tables if they do not exist.
The schema is intentionally identical to the SQLite schema in db.py.
"""

import os, time, logging
from contextlib import contextmanager

log = logging.getLogger(__name__)

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://sers:sers@localhost:5432/sers"
)

# ── Connection management ────────────────────────────────────────────────────

@contextmanager
def _conn():
    """
    Yields a psycopg2 connection with auto-commit on success and
    auto-rollback on exception.

    For production, replace this with a connection pool:
        from psycopg2 import pool
        _pool = pool.ThreadedConnectionPool(2, 20, DATABASE_URL)

        @contextmanager
        def _conn():
            conn = _pool.getconn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                _pool.putconn(conn)
    """
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor  # noqa: F401
    except ImportError:
        raise RuntimeError(
            "psycopg2 is not installed. Run: pip install psycopg2-binary"
        )

    conn = psycopg2.connect(DATABASE_URL)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── Schema ───────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id              SERIAL PRIMARY KEY,
    kind            TEXT    NOT NULL,
    severity        TEXT    NOT NULL DEFAULT 'medium',
    lat             REAL    NOT NULL,
    lon             REAL    NOT NULL,
    responder       TEXT    NOT NULL,
    distance_m      REAL,
    eta_min         REAL,
    status          TEXT    NOT NULL DEFAULT 'Reported',
    created         REAL    NOT NULL,
    updated         REAL    NOT NULL,
    emergency_type  TEXT    NOT NULL DEFAULT 'general',
    hospital_name   TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS notifications (
    id          SERIAL PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    kind        TEXT    NOT NULL,
    responder   TEXT    NOT NULL,
    status      TEXT    NOT NULL,
    created     REAL    NOT NULL,
    UNIQUE(incident_id, status)
);

CREATE TABLE IF NOT EXISTS fleet_units (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    plate           TEXT NOT NULL,
    tier            TEXT NOT NULL DEFAULT 'standard',
    equipment       TEXT NOT NULL DEFAULT '',
    condition       TEXT NOT NULL DEFAULT 'Ready',
    trips_completed INTEGER NOT NULL DEFAULT 0,
    created         REAL NOT NULL
);
"""


# ── Public API — identical signatures to db.py ───────────────────────────────

def init_db():
    """Creates tables if they do not exist. Safe to call on every startup."""
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_SCHEMA)
    log.info("PostgreSQL schema ready at %s", DATABASE_URL.split("@")[-1])


def create_incident(kind, severity, lat, lon, responder,
                    distance_m, eta_min,
                    emergency_type="general", hospital_name="",
                    reported_by="", vehicle_label=""):
    now = time.time()
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE incidents
                ADD COLUMN IF NOT EXISTS reported_by TEXT NOT NULL DEFAULT '',
                ADD COLUMN IF NOT EXISTS vehicle_label TEXT NOT NULL DEFAULT ''
                """
            )
            cur.execute(
                """
                INSERT INTO incidents
                  (kind, severity, lat, lon, responder, distance_m, eta_min,
                   status, created, updated, emergency_type, hospital_name,
                   reported_by, vehicle_label)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'Reported',%s,%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (kind, severity, lat, lon, responder, distance_m, eta_min,
                 now, now, emergency_type, hospital_name,
                 reported_by or "", vehicle_label or "")
            )
            return cur.fetchone()[0]


def update_status(incident_id, status):
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE incidents SET status=%s, updated=%s WHERE id=%s",
                (status, time.time(), incident_id)
            )


def create_notification(incident_id, kind, responder, status):
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO notifications (incident_id, kind, responder, status, created)
                VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (incident_id, status) DO NOTHING
                """,
                (incident_id, kind, responder, status, time.time())
            )


def get_notifications_since(since: float):
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM notifications WHERE created > %s ORDER BY created DESC LIMIT 20",
                (since,)
            )
            return [dict(r) for r in cur.fetchall()]


def get_active():
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                ALTER TABLE incidents
                ADD COLUMN IF NOT EXISTS reported_by TEXT NOT NULL DEFAULT '',
                ADD COLUMN IF NOT EXISTS vehicle_label TEXT NOT NULL DEFAULT ''
                """
            )
            cur.execute(
                "SELECT * FROM incidents WHERE status != 'Resolved' ORDER BY created DESC"
            )
            return [dict(r) for r in cur.fetchall()]


def has_active_incident_of_kind(username: str, kind: str) -> bool:
    if not username or not kind:
        return False
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE incidents
                ADD COLUMN IF NOT EXISTS reported_by TEXT NOT NULL DEFAULT ''
                """
            )
            cur.execute(
                """
                SELECT 1 FROM incidents
                WHERE reported_by = %s AND kind = %s AND status != 'Resolved'
                LIMIT 1
                """,
                (username, kind)
            )
            return cur.fetchone() is not None


def get_history(limit=20):
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM incidents ORDER BY created DESC LIMIT %s",
                (limit,)
            )
            return [dict(r) for r in cur.fetchall()]


# ── Users (identical signatures to db.py) ─────────────────────────────────────

_DEMO_USERS = [
    ("citizen1",    "citizen123",  "citizen",
     "Ali Khan",        "ali@sers.demo",     "03001234567",
     "House 42, Block 7, Korangi, Karachi",   "42201-1234567-1"),
    ("dispatcher1", "dispatch123", "dispatcher",
     "Sara Ahmed",      "sara@sers.demo",    "03111234567",
     "SERS Control Room, Korangi Industrial", "42201-7654321-9"),
    ("admin",       "admin123",    "admin",
     "Admin User",      "admin@sers.demo",   "03211234567",
     "SERS HQ, Korangi",                     "42201-9999999-9"),
]

_USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    password_hash TEXT        NOT NULL,
    role          TEXT        NOT NULL DEFAULT 'citizen',
    name          TEXT        NOT NULL DEFAULT '',
    email         TEXT        UNIQUE,
    phone         TEXT,
    address       TEXT,
    cnic          TEXT,
    created       REAL        NOT NULL
);
"""


def _seed_demo_users(conn):
    from werkzeug.security import generate_password_hash
    import time
    with conn.cursor() as cur:
        for u, pw, role, name, email, phone, address, cnic in _DEMO_USERS:
            cur.execute("SELECT 1 FROM users WHERE username=%s", (u,))
            if not cur.fetchone():
                cur.execute(
                    """INSERT INTO users
                       (username,password_hash,role,name,email,phone,address,cnic,created)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (u, generate_password_hash(pw), role, name, email, phone, address, cnic, time.time())
                )


# Patch init_db to also create users table and seed demo users
_orig_init_db = init_db


def init_db():
    _orig_init_db()
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_USERS_SCHEMA)
        _seed_demo_users(conn)


def create_user(username, password, role="citizen",
                name="", email="", phone="", address="", cnic=""):
    from werkzeug.security import generate_password_hash
    import time
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO users
                   (username,password_hash,role,name,email,phone,address,cnic,created)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (username, generate_password_hash(password),
                 role, name, email or None, phone, address, cnic, time.time())
            )


def get_user(username: str):
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM users WHERE username=%s", (username,))
            row = cur.fetchone()
            return dict(row) if row else None


def get_all_users():
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id,username,role,name,email,phone,address,cnic,created "
                "FROM users ORDER BY created DESC"
            )
            return [dict(r) for r in cur.fetchall()]
# ── Fleet Units ───────────────────────────────────────────────────────────────

def get_fleet_units():
    from psycopg2.extras import RealDictCursor
    with _conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM fleet_units ORDER BY kind ASC, id ASC")
            return [dict(r) for r in cur.fetchall()]


def add_fleet_unit(unit: dict):
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO fleet_units
                   (id,kind,provider,model,plate,tier,equipment,condition,trips_completed,created)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (unit["id"], unit["kind"], unit["provider"], unit["model"],
                 unit["plate"], unit.get("tier", "standard"),
                 unit.get("equipment", ""), unit.get("condition", "Ready"),
                 unit.get("trips_completed", 0), time.time())
            )


def update_fleet_unit(unit_id: str, **fields):
    allowed = {"provider", "model", "plate", "tier", "equipment", "condition", "trips_completed"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    cols = ", ".join(f"{k}=%s" for k in updates)
    vals = list(updates.values()) + [unit_id]
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE fleet_units SET {cols} WHERE id=%s", vals)
            return cur.rowcount > 0


def delete_fleet_unit(unit_id: str) -> bool:
    with _conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM fleet_units WHERE id=%s", (unit_id,))
            return cur.rowcount > 0
