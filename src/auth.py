"""auth.py — DB-backed auth. Users stored in users table, not hardcoded."""
from functools import wraps
from flask import redirect, url_for, abort
from flask_login import LoginManager, UserMixin, login_required, current_user
from werkzeug.security import check_password_hash

login_manager = LoginManager()


class User(UserMixin):
    def __init__(self, username: str, data: dict):
        self.id      = username
        self.role    = data["role"]
        self.name    = data["name"]
        self.phone   = data.get("phone") or ""
        self.email   = data.get("email") or ""
        self.address = data.get("address") or ""
        self.cnic    = data.get("cnic") or ""


def _db_get_user(username: str):
    """Lazy import avoids circular dependency at module load time."""
    from db_router import get_user
    return get_user(username)


def verify_password(username: str, password: str) -> bool:
    data = _db_get_user(username)
    pw_hash = data.get("password_hash") if data else None
    if not pw_hash:
        return False
    return check_password_hash(pw_hash, password)


@login_manager.user_loader
def load_user(user_id):
    data = _db_get_user(user_id)
    return User(user_id, data) if data else None


@login_manager.unauthorized_handler
def unauthorized():
    return redirect(url_for("login_get"))


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        @login_required
        def decorated(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return decorated
    return decorator
