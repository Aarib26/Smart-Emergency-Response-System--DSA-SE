"""db.py — SQLite backend. Auto-selected when DATABASE_URL is not set."""
import sqlite3, time, os
from werkzeug.security import generate_password_hash

DB_FILE = os.environ.get("DB_FILE", "sers.db")

_DEMO_USERS = [
    # (username, password, role, name, email, phone, address, cnic)
    ("citizen1",    "citizen123",  "citizen",
     "Ali Khan",        "ali@sers.demo",        "03001234567",
     "House 42, Block 7, Korangi, Karachi",      "42201-1234567-1"),
    ("dispatcher1", "dispatch123", "dispatcher",
     "Sara Ahmed",      "sara@sers.demo",       "03111234567",
     "SERS Control Room, Korangi Industrial",    "42201-7654321-9"),
    ("admin",       "admin123",    "admin",
     "Admin User",      "admin@sers.demo",      "03211234567",
     "SERS HQ, Korangi",                        "42201-9999999-9"),
]


def get_conn():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        # ── Incidents ──────────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS incidents (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                kind           TEXT    NOT NULL,
                severity       TEXT    NOT NULL DEFAULT 'medium',
                lat            REAL    NOT NULL,
                lon            REAL    NOT NULL,
                responder      TEXT    NOT NULL,
                distance_m     INTEGER,
                eta_min        REAL,
                status         TEXT    NOT NULL DEFAULT 'Reported',
                created        REAL    NOT NULL,
                updated        REAL    NOT NULL,
                emergency_type TEXT    NOT NULL DEFAULT 'general',
                hospital_name  TEXT    NOT NULL DEFAULT ''
            )
        """)
        for col, dflt in [
            ("severity",       "TEXT NOT NULL DEFAULT 'medium'"),
            ("emergency_type", "TEXT NOT NULL DEFAULT 'general'"),
            ("hospital_name",  "TEXT NOT NULL DEFAULT ''"),
            ("reported_by",    "TEXT NOT NULL DEFAULT ''"),
            ("vehicle_label",  "TEXT NOT NULL DEFAULT ''"),
        ]:
            try:
                conn.execute(f"ALTER TABLE incidents ADD COLUMN {col} {dflt}")
            except Exception:
                pass
        # Add unique index on notifications(incident_id, status) if not already present
        # This prevents duplicate status notifications for the same incident
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_notif_inc_status "
                "ON notifications(incident_id, status)"
            )
        except Exception:
            pass

        # ── Notifications ──────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notifications (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                incident_id INTEGER NOT NULL,
                kind        TEXT    NOT NULL,
                responder   TEXT    NOT NULL,
                status      TEXT    NOT NULL,
                created     REAL    NOT NULL
            )
        """)

        # ── Users ──────────────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT UNIQUE NOT NULL,
                password_hash TEXT        NOT NULL,
                role          TEXT        NOT NULL DEFAULT 'citizen',
                name          TEXT        NOT NULL DEFAULT '',
                email         TEXT        UNIQUE,
                phone         TEXT,
                address       TEXT,
                cnic          TEXT,
                created       REAL        NOT NULL
            )
        """)

        # ── Fleet Units ────────────────────────────────────────────────────
        conn.execute("""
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
            )
        """)

        # Seed demo users if they don't already exist
        for u, pw, role, name, email, phone, address, cnic in _DEMO_USERS:
            exists = conn.execute(
                "SELECT 1 FROM users WHERE username=?", (u,)
            ).fetchone()
            if not exists:
                conn.execute(
                    """INSERT INTO users
                       (username,password_hash,role,name,email,phone,address,cnic,created)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (u, generate_password_hash(pw), role, name, email, phone, address, cnic, time.time())
                )
        conn.commit()


# ── Incidents ──────────────────────────────────────────────────────────────────

def create_incident(kind, severity, lat, lon, responder,
                    distance_m, eta_min,
                    emergency_type="general", hospital_name="",
                    reported_by="", vehicle_label=""):
    now = time.time()
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO incidents
               (kind,severity,lat,lon,responder,distance_m,eta_min,
                status,created,updated,emergency_type,hospital_name,
                reported_by,vehicle_label)
               VALUES (?,?,?,?,?,?,?,'Reported',?,?,?,?,?,?)""",
            (kind, severity, lat, lon, responder, distance_m, eta_min,
             now, now, emergency_type, hospital_name,
             reported_by or "", vehicle_label or "")
        )
        conn.commit()
        return cur.lastrowid


def update_status(incident_id, status):
    with get_conn() as conn:
        conn.execute(
            "UPDATE incidents SET status=?, updated=? WHERE id=?",
            (status, time.time(), incident_id)
        )
        conn.commit()


def get_active():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM incidents WHERE status!='Resolved' ORDER BY created DESC"
        )]


def has_active_incident_of_kind(username: str, kind: str) -> bool:
    if not username or not kind:
        return False
    with get_conn() as conn:
        row = conn.execute(
            """SELECT 1 FROM incidents
               WHERE reported_by=? AND kind=? AND status!='Resolved'
               LIMIT 1""",
            (username, kind)
        ).fetchone()
        return row is not None


def get_history(limit=20):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM incidents ORDER BY created DESC LIMIT ?", (limit,)
        )]


# ── Notifications ──────────────────────────────────────────────────────────────

def create_notification(incident_id, kind, responder, status):
    with get_conn() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO notifications
               (incident_id,kind,responder,status,created) VALUES (?,?,?,?,?)""",
            (incident_id, kind, responder, status, time.time())
        )
        conn.commit()


def get_notifications_since(since: float):
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM notifications WHERE created>? ORDER BY created DESC LIMIT 20",
            (since,)
        )]


# ── Users ──────────────────────────────────────────────────────────────────────

def create_user(username, password, role="citizen",
                name="", email="", phone="", address="", cnic=""):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO users
               (username,password_hash,role,name,email,phone,address,cnic,created)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (username, generate_password_hash(password),
             role, name, email or None, phone, address, cnic, time.time())
        )
        conn.commit()


def get_user(username: str):
    """Returns full user dict (including password_hash) or None."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username=?", (username,)
        ).fetchone()
        return dict(row) if row else None


def get_all_users():
    """Returns all users without password_hash — safe for display."""
    with get_conn() as conn:
        return [
            {k: v for k, v in dict(r).items() if k != "password_hash"}
            for r in conn.execute(
                "SELECT * FROM users ORDER BY id ASC"
            )
        ]
# ── Fleet Units ───────────────────────────────────────────────────────────────

def get_fleet_units():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM fleet_units ORDER BY kind ASC, id ASC"
        )]


def add_fleet_unit(unit: dict):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO fleet_units
               (id,kind,provider,model,plate,tier,equipment,condition,trips_completed,created)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (unit["id"], unit["kind"], unit["provider"], unit["model"],
             unit["plate"], unit.get("tier", "standard"),
             unit.get("equipment", ""), unit.get("condition", "Ready"),
             unit.get("trips_completed", 0), time.time())
        )
        conn.commit()


def update_fleet_unit(unit_id: str, **fields):
    allowed = {"provider", "model", "plate", "tier", "equipment", "condition", "trips_completed"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    cols = ", ".join(f"{k}=?" for k in updates)
    vals = list(updates.values()) + [unit_id]
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE fleet_units SET {cols} WHERE id=?", vals)
        conn.commit()
        return cur.rowcount > 0


def delete_fleet_unit(unit_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM fleet_units WHERE id=?", (unit_id,))
        conn.commit()
        return cur.rowcount > 0