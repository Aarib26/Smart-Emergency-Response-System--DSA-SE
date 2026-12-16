"""
db_router.py — Auto-selects SQLite or PostgreSQL based on environment.

  python app.py               → DATABASE_URL not set → uses db.py (SQLite)
  docker-compose up --build   → DATABASE_URL set     → uses db_postgres.py

Nothing else in the codebase needs to change when switching databases.
Import everything from here instead of db.py or db_postgres.py directly.
"""
import os

if os.environ.get("DATABASE_URL"):
    from db_postgres import (
        init_db, create_incident, update_status,
        create_notification, get_notifications_since,
        get_active, get_history,
        create_user, get_user, get_all_users,
        has_active_incident_of_kind,
        get_fleet_units, add_fleet_unit, update_fleet_unit, delete_fleet_unit,
    )
else:
    from db import (
        init_db, create_incident, update_status,
        create_notification, get_notifications_since,
        get_active, get_history,
        create_user, get_user, get_all_users,
        has_active_incident_of_kind,
        get_fleet_units, add_fleet_unit, update_fleet_unit, delete_fleet_unit,
    )
def update_hospital_name(incident_id: int, hospital_name: str):
    """Update the hospital assignment on an already-created incident."""
    import time as _time
    if os.environ.get("DATABASE_URL"):
        from db_postgres import _conn
        with _conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE incidents SET hospital_name=%s, updated=%s WHERE id=%s",
                    (hospital_name, _time.time(), incident_id)
                )
    else:
        from db import get_conn
        with get_conn() as c:
            c.execute(
                "UPDATE incidents SET hospital_name=?, updated=? WHERE id=?",
                (hospital_name, _time.time(), incident_id)
            )
            c.commit()