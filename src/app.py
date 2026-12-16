"""SERS — Flask app (all cycles). Full fixes + UI revamp."""
import sys, time, io, csv, threading
import networkx as nx
from flask import (Flask, jsonify, request, redirect,
                   url_for, Response, abort, render_template_string)
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import check_password_hash, generate_password_hash

from auth      import login_manager, role_required, verify_password, User
from core      import (CENTER, KINDS, SEVERITIES, STATUS_FLOW,
                        DispatchSystem, load_graph, traffic_info)
from db_router import (init_db, create_incident, update_status,
                        create_notification, get_notifications_since,
                        get_active, get_history,
                        create_user, get_user, get_all_users,
                        update_hospital_name, has_active_incident_of_kind)
from simulator import Simulator
from hospitals import (assign_hospital, classify_emergency,
                        toggle_availability, all_hospitals_state)

app = Flask(__name__)
app.secret_key = "sers_cycle4_demo_key"
login_manager.init_app(app)

init_db()
graph, SOURCE = load_graph(use_osm="--offline" not in sys.argv)
system = DispatchSystem(graph)
sim    = Simulator()

# How long (real seconds) a unit stays "Arrived" before auto-resolving
RESOLVE_DWELL_S = 30

_dispatch_legs  = {}   # rid → {phase, incident_id, incident_node, hospital, kind, responder}
_legs_lock      = threading.Lock()
_arrived_at     = {}   # incident_id → timestamp when it reached "Arrived"
_arrived_lock   = threading.Lock()

def _set_status(incident_id, kind, responder, status):
    """Update DB status and fire one notification. Idempotent guard in DB."""
    update_status(incident_id, status)
    create_notification(incident_id, kind, responder, status)

def on_unit_arrive(rid):
    """Called by the simulator thread when a unit finishes its current leg."""
    with _legs_lock:
        leg = _dispatch_legs.get(rid)
        if not leg:
            return

        if leg["phase"] == "to_incident":
            # Unit reached the incident scene → En Route done, now Arrived
            inc_id   = leg["incident_id"]
            kind     = leg["kind"]
            resp     = leg["responder"]
            hosp     = leg.get("hospital")
            inc_node = leg["incident_node"]

            if hosp:
                # Ambulance: go on to hospital
                leg["phase"] = "to_hospital"
            else:
                # Non-ambulance: arrived, will resolve after dwell
                _dispatch_legs.pop(rid, None)

        elif leg["phase"] == "to_hospital":
            inc_id = leg["incident_id"]
            kind   = leg["kind"]
            resp   = leg["responder"]
            _dispatch_legs.pop(rid, None)
            hosp   = None   # signal: hospital leg done
            inc_node = None

        else:
            return

    # Set "Arrived" status
    _set_status(inc_id, kind, resp, "Arrived")
    with _arrived_lock:
        _arrived_at[inc_id] = (time.time(), kind, resp)

    # If ambulance, start hospital leg outside the lock
    if leg.get("phase") == "to_hospital" and inc_node is not None:
        h = leg["hospital"]
        hn, hc, het = system.hospital_route(inc_node, h["lat"], h["lon"])
        with _legs_lock:
            if rid in _dispatch_legs and _dispatch_legs[rid]["phase"] == "to_hospital":
                sim.register(rid, hn, hc, het)


def resolve_watchdog():
    """Lightweight loop: resolves incidents RESOLVE_DWELL_S after they reach Arrived.
    Fires exactly once per incident — no ticker hammering every status step."""
    while True:
        time.sleep(5)
        now = time.time()
        with _arrived_lock:
            to_resolve = [
                (iid, kind, resp)
                for iid, (ts, kind, resp) in list(_arrived_at.items())
                if now - ts >= RESOLVE_DWELL_S
            ]
            for iid, _, _ in to_resolve:
                del _arrived_at[iid]

        for iid, kind, resp in to_resolve:
            _set_status(iid, kind, resp, "Resolved")
            system.free_responder(resp)
            sim.clear(resp)
            with _legs_lock:
                _dispatch_legs.pop(resp, None)


threading.Thread(target=resolve_watchdog, daemon=True).start()
threading.Thread(target=lambda: sim.run(on_arrive=on_unit_arrive), daemon=True).start()

# ─────────────────────────────────────────────────────────────────────────────
# LOGIN PAGE
# ─────────────────────────────────────────────────────────────────────────────
LOGIN_PAGE = """<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SERS — Login</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:linear-gradient(135deg,#0d2137 0%,#1a3a5c 60%,#1f4e79 100%);
       font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
  .card{background:#fff;border-radius:20px;padding:44px 40px;width:100%;max-width:390px;
        box-shadow:0 24px 64px rgba(0,0,0,.4)}
  .logo{text-align:center;margin-bottom:32px}
  .logo-icon{font-size:52px;display:block;margin-bottom:10px}
  .logo h1{font-size:24px;color:#1a3a5c;font-weight:800;letter-spacing:-.5px}
  .logo p{font-size:13px;color:#6b7280;margin-top:5px}
  label{display:block;font-size:12px;font-weight:700;color:#374151;
        margin-bottom:6px;text-transform:uppercase;letter-spacing:.5px}
  input{width:100%;padding:13px 15px;border:2px solid #e5e7eb;border-radius:10px;
        font-size:15px;outline:none;transition:border-color .2s;color:#1a1a2e}
  input:focus{border-color:#1a3a5c}
  .field{margin-bottom:20px}
  .btn{width:100%;padding:15px;background:#c0392b;color:#fff;border:none;
       border-radius:12px;font-size:16px;font-weight:800;cursor:pointer;
       box-shadow:0 6px 20px rgba(192,57,43,.45);transition:all .2s;letter-spacing:.3px}
  .btn:hover{background:#a93226;transform:translateY(-1px);box-shadow:0 8px 24px rgba(192,57,43,.5)}
  .err{background:#fde8e8;color:#922b21;border-radius:10px;padding:12px 16px;
       font-size:13px;margin-bottom:18px;border:1px solid #f5c6c6}
  .hint{margin-top:22px;background:#f8fafc;border-radius:10px;padding:14px 16px;font-size:12px;color:#6b7280;border:1px solid #e5e7eb}
  .hint strong{display:block;margin-bottom:8px;color:#374151;font-size:13px}
  .hint code{background:#e5e7eb;padding:2px 6px;border-radius:4px;font-family:monospace;color:#1a3a5c}
  .new-user{margin-top:16px;text-align:center;font-size:13px;color:#6b7280}
  .new-user a{color:#1a3a5c;font-weight:700;text-decoration:none}
  .footer{margin-top:16px;text-align:center;font-size:11px;color:#9ca3af;line-height:1.7}
</style></head><body>
<div class="card">
  <div class="logo">
    <span class="logo-icon">🚨</span>
    <h1>SERS</h1>
    <p>Smart Emergency &amp; Routing System</p>
  </div>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  <form method="post" action="/login">
    <div class="field">
      <label>Username</label>
      <input name="username" type="text" autocomplete="username" placeholder="Enter username" required>
    </div>
    <div class="field">
      <label>Password</label>
      <input name="password" type="password" autocomplete="current-password" placeholder="Enter password" required>
    </div>
    <button class="btn" type="submit">Sign In →</button>
  </form>
  <div class="hint">
    <strong>Demo Accounts</strong>
    Citizen: <code>citizen1</code> / <code>citizen123</code><br><br>
    Dispatcher: <code>dispatcher1</code> / <code>dispatch123</code><br><br>
    Admin: <code>admin</code> / <code>admin123</code>
  </div>
  <div class="new-user">New user? <a href="/register">Create an account →</a></div>
  <div class="footer">
    SERS — Academic Prototype · Salim Habib University<br>
    Real emergencies: <strong style="color:#374151">1122</strong> (Rescue) ·
    <strong style="color:#374151">115</strong> (Edhi Foundation)
  </div>
</div>
</body></html>"""

# ─────────────────────────────────────────────────────────────────────────────
# REGISTER PAGE
# ─────────────────────────────────────────────────────────────────────────────
REGISTER_PAGE = """<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SERS — Register</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:linear-gradient(135deg,#0d2137 0%,#1a3a5c 60%,#1f4e79 100%);
       font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:20px}
  .card{background:#fff;border-radius:20px;padding:36px;width:100%;max-width:560px;
        box-shadow:0 24px 64px rgba(0,0,0,.4)}
  .logo{text-align:center;margin-bottom:24px}
  .logo-icon{font-size:40px;display:block;margin-bottom:6px}
  .logo h1{font-size:20px;color:#1a3a5c;font-weight:800}
  .logo p{font-size:13px;color:#6b7280;margin-top:3px}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  .full{grid-column:1/-1}
  .field{margin-bottom:0}
  label{display:block;font-size:11px;font-weight:700;color:#374151;
        margin-bottom:5px;text-transform:uppercase;letter-spacing:.5px}
  input,textarea{width:100%;padding:11px 13px;border:2px solid #e5e7eb;
                 border-radius:10px;font-size:14px;outline:none;
                 font-family:inherit;transition:border-color .2s;color:#1a1a2e}
  input:focus,textarea:focus{border-color:#1a3a5c}
  textarea{resize:none;min-height:60px}
  .hint-text{font-size:11px;color:#9ca3af;margin-top:3px}
  .btn{width:100%;padding:14px;background:#c0392b;color:#fff;border:none;
       border-radius:12px;font-size:16px;font-weight:800;cursor:pointer;
       box-shadow:0 6px 20px rgba(192,57,43,.45);margin-top:20px}
  .btn:hover{background:#a93226}
  .err{background:#fde8e8;color:#922b21;border-radius:10px;padding:12px 16px;
       font-size:13px;margin-bottom:16px;border:1px solid #f5c6c6}
  .ok{background:#e9f7ef;color:#1e8449;border-radius:10px;padding:12px 16px;
      font-size:13px;margin-bottom:16px;border:1px solid #a9dfbf}
  .login-link{text-align:center;margin-top:16px;font-size:13px;color:#6b7280}
  .login-link a{color:#1a3a5c;font-weight:700;text-decoration:none}
  .section-label{font-size:11px;font-weight:700;color:#9ca3af;text-transform:uppercase;
                 letter-spacing:.6px;margin:18px 0 12px;grid-column:1/-1;
                 border-top:1px solid #f0f0f0;padding-top:14px}
</style></head><body>
<div class="card">
  <div class="logo">
    <span class="logo-icon">🚨</span>
    <h1>Create SERS Account</h1>
    <p>Smart Emergency &amp; Routing System — Citizen Registration</p>
  </div>
  {% if error %}<div class="err">{{ error }}</div>{% endif %}
  {% if success %}<div class="ok">✅ {{ success }} <a href="/login">Sign in →</a></div>{% endif %}
  {% if not success %}
  <form method="post" action="/register" novalidate>
    <div class="grid">
      <div class="section-label">Personal Information</div>
      <div class="field">
        <label>Full Name *</label>
        <input name="name" type="text" placeholder="Muhammad Ali Khan" required>
      </div>
      <div class="field">
        <label>CNIC *</label>
        <input name="cnic" type="text" placeholder="42201-1234567-1"
               pattern="\\d{5}-\\d{7}-\\d" title="Format: 42201-1234567-1" required>
        <div class="hint-text">Format: XXXXX-XXXXXXX-X</div>
      </div>
      <div class="field">
        <label>Email *</label>
        <input name="email" type="email" placeholder="ali@example.com" required>
      </div>
      <div class="field">
        <label>Phone *</label>
        <input name="phone" type="tel" placeholder="03001234567" required>
        <div class="hint-text">Pakistani mobile number</div>
      </div>
      <div class="field full">
        <label>Home Address *</label>
        <textarea name="address" placeholder="House No, Street, Area, Karachi" required></textarea>
      </div>
      <div class="section-label">Login Credentials</div>
      <div class="field">
        <label>Username *</label>
        <input name="username" type="text" placeholder="ali_khan" autocomplete="username"
               pattern="[A-Za-z0-9_]{3,20}" title="3–20 chars, letters/numbers/underscore" required>
      </div>
      <div class="field"><!-- spacer --></div>
      <div class="field">
        <label>Password *</label>
        <input name="password" type="password" placeholder="Min 6 characters"
               autocomplete="new-password" required>
      </div>
      <div class="field">
        <label>Confirm Password *</label>
        <input name="confirm" type="password" placeholder="Repeat password"
               autocomplete="new-password" required>
      </div>
    </div>
    <button class="btn" type="submit">Create Account →</button>
  </form>
  {% endif %}
  <div class="login-link">Already have an account? <a href="/login">Sign in</a></div>
</div>
</body></html>"""

# ─────────────────────────────────────────────────────────────────────────────
# MAIN PAGE
# ─────────────────────────────────────────────────────────────────────────────
MAIN_PAGE = r"""<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SERS — Live</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
/* ── Variables ─────────────────────────────────────────────────────── */
:root{
  --navy:#1a3a5c; --navy-d:#0d2137; --red:#c0392b; --red-d:#a93226;
  --green:#27ae60; --blue:#2980b9; --orange:#e67e22; --purple:#8e44ad;
  --bg:#f0f4f8; --card:#fff; --text:#1a1a2e; --muted:#6b7280;
  --border:#e5e7eb; --radius:14px;
  --shadow:0 4px 20px rgba(0,0,0,.1);
  --shadow-lg:0 12px 40px rgba(0,0,0,.2);
}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
     display:flex;flex-direction:column;height:100vh;height:100dvh;overflow:hidden;
     background:var(--bg);color:var(--text)}

/* ── Header ────────────────────────────────────────────────────────── */
#header{background:linear-gradient(90deg,var(--navy-d),var(--navy));
        color:#fff;padding:0 14px;height:52px;
        display:flex;align-items:center;gap:10px;flex-shrink:0;
        box-shadow:0 2px 12px rgba(0,0,0,.35);z-index:100;position:relative}
#menuBtn{background:none;border:none;color:#fff;font-size:22px;cursor:pointer;
         padding:6px 8px;border-radius:8px;line-height:1;flex-shrink:0}
#menuBtn:hover{background:rgba(255,255,255,.15)}
#headerTitle{flex:1;font-size:17px;font-weight:800;letter-spacing:-.3px}
.hdr-right{display:flex;align-items:center;gap:10px;flex-shrink:0}
#trafficBadge{padding:3px 10px;border-radius:12px;font-size:11px;
              font-weight:800;color:#fff;background:var(--green);letter-spacing:.3px}
#notifWrap{position:relative;cursor:pointer;padding:4px}
#notifBell{font-size:20px;line-height:1}
#notifCount{position:absolute;top:-2px;right:-3px;background:var(--red);color:#fff;
            border-radius:50%;font-size:9px;padding:1px 4px;display:none;
            font-weight:800;min-width:16px;text-align:center;line-height:1.5;
            pointer-events:none}
.role-pill{padding:3px 10px;border-radius:12px;font-size:11px;font-weight:800;
           color:#fff;text-transform:uppercase;letter-spacing:.5px}
.rp-citizen{background:#27ae60}.rp-dispatcher{background:#2980b9}.rp-admin{background:#8e44ad}

/* ── Sidebar ───────────────────────────────────────────────────────── */
#overlay{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:1400;
         display:none;opacity:0;transition:opacity .25s}
#overlay.show{display:block;opacity:1}
#sidebar{position:fixed;left:-300px;top:0;bottom:0;width:300px;
         background:#fff;z-index:1500;display:flex;flex-direction:column;
         transition:left .28s cubic-bezier(.4,0,.2,1);
         box-shadow:6px 0 30px rgba(0,0,0,.25)}
#sidebar.open{left:0}
.sb-head{background:linear-gradient(135deg,var(--navy-d),var(--navy));
         padding:20px 18px;color:#fff;
         display:flex;justify-content:space-between;align-items:flex-start}
.sb-head-info h3{font-size:16px;font-weight:800;margin-bottom:3px}
.sb-head-info small{font-size:12px;opacity:.75}
.sb-close{background:none;border:none;color:#fff;font-size:24px;cursor:pointer;
          padding:0 4px;line-height:1;opacity:.8}
.sb-close:hover{opacity:1}
.sb-list{flex:1;overflow-y:auto;padding:8px 0}
.sb-item{display:flex;align-items:center;gap:14px;padding:14px 20px;
         font-size:15px;cursor:pointer;color:var(--text);
         transition:background .15s;border:none;background:none;width:100%;text-align:left;
         font-weight:500}
.sb-item:hover{background:#f0f4f8}
.sb-item .sb-icon{font-size:19px;width:28px;text-align:center;flex-shrink:0}
.sb-item.active{background:#e8f0fe;color:var(--navy);font-weight:700}
.sb-item.danger{color:var(--red)}
.sb-item.danger:hover{background:#fde8e8}
.sb-sep{height:1px;background:var(--border);margin:6px 16px}
.sb-section-label{font-size:11px;font-weight:800;color:var(--muted);
                   text-transform:uppercase;letter-spacing:.7px;
                   padding:12px 20px 4px}

/* ── Content ───────────────────────────────────────────────────────── */
#content{flex:1;position:relative;overflow:hidden;display:flex;flex-direction:column}
#map{flex:1;display:block}
#dashboard,#hospitals,#users{display:none;flex:1;overflow-y:auto;padding:16px;
                       background:var(--bg);flex-direction:column}

/* ── Map overlays ──────────────────────────────────────────────────── */
#legend{position:absolute;bottom:36px;right:10px;z-index:1000;
        background:rgba(255,255,255,.97);padding:10px 14px;border-radius:12px;
        font-size:12px;line-height:2.2;border:1px solid var(--border);
        box-shadow:var(--shadow)}
#trafficPanel{position:absolute;top:12px;right:12px;z-index:1000;
              background:rgba(255,255,255,.97);padding:12px 16px;
              border-radius:12px;font-size:12px;border:1px solid var(--border);
              box-shadow:var(--shadow);min-width:150px}
#trafficPanel h4{color:var(--navy);font-size:12px;margin-bottom:5px;font-weight:800}
#tpFactor{color:var(--muted);font-size:11px;margin-top:3px}
#blockBar{display:none;position:absolute;top:10px;left:56px;z-index:1000;gap:8px}

/* ── Bottom bar ────────────────────────────────────────────────────── */
#bottomBar{flex-shrink:0;background:#fff;border-top:2px solid var(--border);
           padding:10px 14px 12px;display:flex;flex-direction:column;gap:8px}
#bottomBar.hidden{display:none}
#msgbar{font-size:13px;color:var(--muted);min-height:18px;
        white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
        padding:0 2px}
/* colored status bar */
#msgbar.msg-ok   {color:#1e8449;font-weight:600}
#msgbar.msg-warn {color:#935116;font-weight:600}
#msgbar.msg-err  {color:#922b21;font-weight:600}
#msgbar.msg-info {color:var(--navy);font-weight:600}

/* ── Report button — pulse ─────────────────────────────────────────── */
@keyframes pulse{0%,100%{box-shadow:0 4px 20px rgba(192,57,43,.45)}
                 50%{box-shadow:0 4px 32px rgba(192,57,43,.75),0 0 0 8px rgba(192,57,43,.12)}}
#reportBtn{background:var(--red);color:#fff;border:none;border-radius:14px;
           padding:16px;font-size:17px;font-weight:800;cursor:pointer;
           display:flex;align-items:center;justify-content:center;gap:10px;
           animation:pulse 2.5s ease-in-out infinite;
           letter-spacing:.2px;transition:background .15s}
#reportBtn:hover{background:var(--red-d);animation:none}
#reportBtn.hidden{display:none}

/* ── Report Modal ──────────────────────────────────────────────────── */
#modalBackdrop{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:1600;
               display:none;align-items:flex-end}
#modalBackdrop.open{display:flex}
#reportSheet{background:var(--card);border-radius:var(--radius) var(--radius) 0 0;
             width:100%;max-width:620px;margin:0 auto;max-height:90vh;overflow-y:auto;
             box-shadow:0 -10px 40px rgba(0,0,0,.25);
             animation:slideUp .3s cubic-bezier(.4,0,.2,1)}
@keyframes slideUp{from{transform:translateY(100%)}to{transform:translateY(0)}}

.sh-header{display:flex;justify-content:space-between;align-items:center;
           padding:18px 20px;border-bottom:1px solid var(--border);
           position:sticky;top:0;background:#fff;z-index:1}
.sh-header h2{font-size:20px;font-weight:800;color:var(--text)}
.sh-close{background:none;border:none;font-size:28px;cursor:pointer;
          color:var(--muted);line-height:1;padding:0 4px;border-radius:8px}
.sh-close:hover{color:var(--text);background:#f0f0f0}
.sh-body{padding:0 20px 8px}
.sh-sec{padding:18px 0 0}
.sh-sec label{display:block;font-size:12px;font-weight:800;color:var(--muted);
              text-transform:uppercase;letter-spacing:.7px;margin-bottom:12px}

/* Type tiles */
.type-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.type-btn{background:#f8fafc;border:2.5px solid transparent;border-radius:14px;
          padding:18px 8px;cursor:pointer;text-align:center;transition:all .15s;
          display:flex;flex-direction:column;align-items:center;gap:6px}
.type-btn .t-emoji{font-size:32px;line-height:1}
.type-btn .t-label{font-size:14px;font-weight:700;color:var(--text)}
.type-btn:hover{background:#e8f0fe;border-color:#aac4e8}
.type-btn.active{border-color:var(--navy);background:#e8f0fe;
                 box-shadow:0 0 0 3px rgba(26,58,92,.12)}
.type-btn.active .t-label{color:var(--navy)}

/* Severity */
.sev-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}
.sev-btn{border:2.5px solid transparent;border-radius:12px;padding:13px 10px;
         font-size:14px;font-weight:700;cursor:pointer;text-align:center;
         background:#f8fafc;transition:all .15s;color:var(--text)}
.sev-btn:hover{filter:brightness(.96)}
.sev-btn[data-sev="critical"].active{border-color:#922b21;background:#fde8e8;color:#922b21}
.sev-btn[data-sev="high"].active    {border-color:#935116;background:#fef0e6;color:#935116}
.sev-btn[data-sev="medium"].active  {border-color:#7d6608;background:#fef9e7;color:#7d6608}
.sev-btn[data-sev="low"].active     {border-color:#1e8449;background:#e9f7ef;color:#1e8449}

/* Location */
#geoBtn{width:100%;padding:14px;background:#e8f4fd;color:#1a5276;
        border:2px solid #aed6f1;border-radius:12px;font-size:15px;
        font-weight:700;cursor:pointer;margin-bottom:8px;
        display:flex;align-items:center;justify-content:center;gap:8px;
        transition:background .15s}
#geoBtn:hover{background:#d1ecf1}
#geoStatus{font-size:12px;color:var(--muted);display:block;text-align:center}
#pinnedCoords{font-size:13px;color:var(--green);font-weight:700;margin-top:8px;
              display:none;padding:9px 14px;background:#e9f7ef;border-radius:10px;
              text-align:center;border:1px solid #a9dfbf}
.map-tap-hint{font-size:12px;color:var(--muted);text-align:center;
              margin-top:8px;padding:9px;background:#f8fafc;border-radius:10px}

/* Description */
#description{width:100%;border:2px solid var(--border);border-radius:12px;
             padding:12px 15px;font-size:14px;resize:none;min-height:80px;
             font-family:inherit;color:var(--text);transition:border-color .2s}
#description:focus{outline:none;border-color:var(--navy)}
#description::placeholder{color:#9ca3af}
.desc-hint{font-size:11px;color:var(--muted);margin-top:5px;
           padding:6px 10px;background:#f8fafc;border-radius:8px}

/* Submit */
#submitBtn{width:100%;padding:17px;background:var(--red);color:#fff;
           border:none;border-radius:14px;font-size:17px;font-weight:800;
           cursor:pointer;margin:22px 0 26px;
           box-shadow:0 6px 20px rgba(192,57,43,.4);
           display:flex;align-items:center;justify-content:center;gap:10px;
           transition:all .2s;letter-spacing:.2px}
#submitBtn:hover{background:var(--red-d)}
#submitBtn:disabled{background:#9ca3af;box-shadow:none;cursor:not-allowed}

/* Reporter bar */
.reporter-bar{background:#f0f4f8;border-radius:12px;padding:11px 15px;
              font-size:13px;margin-top:14px;display:flex;align-items:center;
              gap:8px;flex-wrap:wrap;color:var(--text);border:1px solid var(--border)}
.reporter-bar strong{color:var(--navy)}
.reporter-bar .rb-tag{background:#e8f0fe;color:var(--navy);border-radius:6px;
                       padding:2px 8px;font-size:11px;font-weight:800}

/* ── Hospital Chooser Sheet ─────────────────────────────────────────── */
#hospChooserBackdrop{position:fixed;inset:0;background:rgba(0,0,0,.55);
                     z-index:1800;display:none;align-items:flex-end}
#hospChooserBackdrop.open{display:flex}
#hospChooserSheet{background:#fff;border-radius:var(--radius) var(--radius) 0 0;
                  width:100%;max-width:620px;margin:0 auto;max-height:88vh;
                  overflow-y:auto;box-shadow:0 -10px 40px rgba(0,0,0,.25);
                  animation:slideUp .3s cubic-bezier(.4,0,.2,1)}
.hc-header{display:flex;justify-content:space-between;align-items:center;
           padding:18px 20px;border-bottom:1px solid var(--border);
           position:sticky;top:0;background:#fff;z-index:1}
.hc-title h2{font-size:19px;font-weight:800;color:var(--text)}
.hc-title p{font-size:12px;color:var(--muted);margin-top:3px}
.hc-close{background:none;border:none;font-size:28px;cursor:pointer;
          color:var(--muted);border-radius:8px;padding:0 4px}
.hc-close:hover{color:var(--text);background:#f0f0f0}
#hospOptions{padding:14px 18px 28px;display:flex;flex-direction:column;gap:12px}
.hosp-card{border:2.5px solid var(--border);border-radius:14px;padding:16px;
           cursor:pointer;transition:all .18s;background:#fff;position:relative}
.hosp-card:hover{border-color:var(--navy);box-shadow:var(--shadow);
                 transform:translateY(-2px)}
.hosp-card.recommended{border-color:var(--navy);background:#f0f4ff}
.hosp-card-badges{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px}
.hosp-badge{font-size:11px;font-weight:800;padding:3px 10px;border-radius:20px}
.hb-specialist{background:#e9f7ef;color:#1e8449}
.hb-general   {background:#f4f7fb;color:#6b7280}
.hb-full      {background:#fde8e8;color:#922b21}
.hb-rec       {background:var(--navy);color:#fff}
.hosp-name{font-size:16px;font-weight:800;color:var(--text);margin-bottom:4px}
.hosp-addr{font-size:12px;color:var(--muted);margin-bottom:10px}
.hosp-meta{display:flex;gap:16px;font-size:12px;flex-wrap:wrap}
.hosp-meta span{font-weight:600}
.hosp-dist{color:var(--navy)}
.hosp-beds{color:var(--green)}
.hosp-cap{color:var(--muted)}
.hc-auto-note{font-size:12px;color:var(--muted);text-align:center;
              padding:12px;border-top:1px solid var(--border);margin-top:4px}

/* ── Dashboard / Hospitals panels ───────────────────────────────────── */
.panel-title{font-size:17px;font-weight:800;color:var(--navy);
             margin-bottom:14px;display:flex;align-items:center;gap:8px}
.panel-card{background:#fff;border-radius:var(--radius);
            box-shadow:var(--shadow);overflow:hidden;margin-bottom:20px}
.panel-card-header{background:var(--navy);color:#fff;padding:11px 16px;
                   font-size:13px;font-weight:700}
table{width:100%;border-collapse:collapse;font-size:13px}
th{background:#f8fafc;color:var(--navy);padding:9px 10px;text-align:left;
   font-size:11px;font-weight:800;text-transform:uppercase;letter-spacing:.5px;
   border-bottom:2px solid var(--border)}
td{padding:9px 10px;border-bottom:1px solid #f0f0f0;vertical-align:middle}
tr:last-child td{border-bottom:none}
tr:hover td{background:#fafbff}
.badge{display:inline-block;padding:3px 9px;border-radius:20px;
       font-size:11px;font-weight:800;line-height:1.4}
.sev-critical{background:#fde8e8;color:#922b21}
.sev-high    {background:#fef0e6;color:#935116}
.sev-medium  {background:#fef9e7;color:#7d6608}
.sev-low     {background:#e9f7ef;color:#1e8449}
.st-Reported {background:#fef9e7;color:#7d6608}
.st-Assigned {background:#e8f0fe;color:var(--navy)}
.st-En\ Route{background:#e9f7ef;color:#1e8449}
.st-Arrived  {background:#f3e8ff;color:#6c3483}
.st-Resolved {background:#f0f0f0;color:#555}
.h-avail{color:var(--green);font-weight:700}
.h-full {color:var(--red);font-weight:700}
.ha-row-full td{opacity:.5}
.toggle-btn{padding:5px 12px;border:none;border-radius:8px;cursor:pointer;
            font-size:12px;font-weight:700;color:#fff}

/* ── Toasts ─────────────────────────────────────────────────────────── */
@keyframes toastIn{from{transform:translateX(-50%) translateY(80px);opacity:0}
                   to{transform:translateX(-50%) translateY(0);opacity:1}}
.toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);
       color:#fff;padding:12px 22px;border-radius:12px;font-size:13px;
       z-index:9999;animation:toastIn .3s;min-width:280px;max-width:92vw;
       text-align:center;box-shadow:0 6px 24px rgba(0,0,0,.3);font-weight:700}

/* ── Notification panel ──────────────────────────────────────────────── */
#notifPanel{position:fixed;width:310px;max-height:380px;
            overflow-y:auto;background:#fff;border-radius:12px;
            box-shadow:0 8px 32px rgba(0,0,0,.18);z-index:99999;
            display:none;flex-direction:column}
#notifPanel.open{display:flex}
#notifPanelHead{padding:12px 16px;font-weight:800;font-size:13px;
                border-bottom:1px solid #f0f0f0;display:flex;
                justify-content:space-between;align-items:center;
                position:sticky;top:0;background:#fff;z-index:1}
#notifPanelHead button{background:none;border:none;font-size:11px;
                        color:#2980b9;cursor:pointer;font-weight:700;padding:0}
#notifList{flex:1}
.notif-item{padding:11px 16px;border-bottom:1px solid #f7f7f7;font-size:12px;
            display:flex;gap:10px;align-items:flex-start;line-height:1.4}
.notif-item:last-child{border-bottom:none}
.notif-dot{width:9px;height:9px;border-radius:50%;flex-shrink:0;margin-top:3px}
.notif-item .notif-time{font-size:10px;color:#9ca3af;margin-top:2px}
#notifEmpty{padding:28px 16px;text-align:center;color:#9ca3af;font-size:12px}

/* ── Sync indicator ─────────────────────────────────────────────────── */
#syncDot{position:absolute;bottom:8px;left:8px;z-index:1000;
         font-size:11px;color:#9ca3af;background:rgba(255,255,255,.85);
         padding:2px 8px;border-radius:8px;pointer-events:none}
</style></head><body>

<!-- Header -->
<div id="header">
  <button id="menuBtn" onclick="openSidebar()" title="Menu">&#9776;</button>
  <span id="headerTitle">🚨 SERS</span>
  <div class="hdr-right">
    <span id="trafficBadge">● Normal</span>
    <div id="notifWrap" title="Notifications" onclick="toggleNotifPanel(event)">
      <span id="notifBell">🔔</span>
      <span id="notifCount"></span>
    </div>
    <span class="role-pill rp-__ROLE__">__ROLE__</span>
  </div>
</div>

<!-- Sidebar overlay -->
<div id="overlay" onclick="closeSidebar()"></div>
<nav id="sidebar">
  <div class="sb-head">
    <div class="sb-head-info">
      <h3>__USERNAME__</h3>
      <small>Logged in as __ROLE__</small>
    </div>
    <button class="sb-close" onclick="closeSidebar()">&#10005;</button>
  </div>
  <div class="sb-list">
    <div class="sb-section-label">Views</div>
    <button class="sb-item active" id="nav-map" onclick="showView('map')">
      <span class="sb-icon">🗺</span>Live Map
    </button>
    <button class="sb-item ctrl-disp" id="nav-dashboard" onclick="showView('dashboard')" style="display:none">
      <span class="sb-icon">📋</span>Dispatcher Dashboard
    </button>
    <button class="sb-item ctrl-disp" id="nav-hospitals" onclick="showView('hospitals')" style="display:none">
      <span class="sb-icon">🏥</span>Hospital Status
    </button>
    <button class="sb-item ctrl-disp" id="nav-fleet" onclick="showView('fleet')" style="display:none">
      <span class="sb-icon">🚗</span>Fleet Management
    </button>
    <div class="sb-sep ctrl-disp" style="display:none"></div>
    <div class="sb-section-label ctrl-disp" style="display:none">Dispatcher Tools</div>
    <button class="sb-item ctrl-disp" id="blockNavBtn" onclick="toggleBlock();closeSidebar()" style="display:none">
      <span class="sb-icon">🚧</span>Block Road Mode
    </button>
    <button class="sb-item ctrl-disp" onclick="doReset();closeSidebar()" style="display:none">
      <span class="sb-icon">↺</span>Reset All Units
    </button>
    <button class="sb-item ctrl-admin" id="nav-users" onclick="showView('users')" style="display:none">
      <span class="sb-icon">👥</span>Registered Users
    </button>
    <button class="sb-item ctrl-admin" onclick="exportCSV();closeSidebar()" style="display:none">
      <span class="sb-icon">⬇</span>Export Incidents CSV
    </button>

    <div class="sb-sep"></div>
    <div class="sb-section-label">Account</div>
    <button class="sb-item danger" onclick="location='/logout'">
      <span class="sb-icon">🚪</span>Logout
    </button>
  </div>
</nav>

<!-- Content -->
<div id="content">

  <!-- Map view -->
  <div id="map">
    <!-- Block mode toolbar -->
    <div id="blockBar" style="display:none;position:absolute;top:10px;left:56px;z-index:1000;gap:8px">
      <button onclick="event.stopPropagation();undoBlock()"
              style="padding:9px 14px;border:none;border-radius:10px;background:#fff;
                     color:#922b21;font-weight:700;font-size:13px;cursor:pointer;
                     box-shadow:0 2px 10px rgba(0,0,0,.25)">↩ Undo last</button>
      <button onclick="event.stopPropagation();doReset()"
              style="padding:9px 14px;border:none;border-radius:10px;background:#922b21;
                     color:#fff;font-weight:700;font-size:13px;cursor:pointer;
                     box-shadow:0 2px 10px rgba(0,0,0,.25)">↺ Reset all</button>
    </div>
    <div id="syncDot">🔄 syncing…</div>
    <div id="legend">
      🚑 Ambulance &nbsp;🚒 Fire &nbsp;🚓 Police<br>
      🔴 Critical &nbsp;🟠 High &nbsp;🟡 Med &nbsp;🟢 Low<br>
      <span style="color:#c0392b">──</span> To Emergency &nbsp;<span style="color:#2980b9">──</span> To Hospital<br>
      <span style="color:#e67e22">╌</span> Rerouted &nbsp;🚧 Blocked &nbsp;🏥 Hospital
    </div>
    <div id="trafficPanel">
      <h4>🚦 Live Traffic</h4>
      <div id="tpLabel">Loading…</div>
      <div id="tpFactor"></div>
    </div>
  </div>

  <!-- Dashboard -->
  <div id="dashboard">
    <div class="panel-title">📋 Active Incidents</div>
    <div class="panel-card">
      <div class="panel-card-header">Live Incidents</div>
      <table><thead><tr>
        <th>ID</th><th>Reported By</th><th>Severity</th><th>Type</th><th>Emergency</th>
        <th>Responder &amp; Vehicle</th><th>Hospital</th><th>Est. ETA</th><th>Traffic</th><th>Status</th><th>Time</th>
      </tr></thead><tbody id="activeBody"></tbody></table>
    </div>
    <div class="panel-title">📜 Incident History</div>
    <div class="panel-card">
      <div class="panel-card-header">Last 20 incidents</div>
      <table><thead><tr>
        <th>ID</th><th>Reported By</th><th>Severity</th><th>Type</th><th>Emergency</th>
        <th>Responder &amp; Vehicle</th><th>Hospital</th><th>ETA</th><th>Traffic</th><th>Status</th><th>Time</th>
      </tr></thead><tbody id="histBody"></tbody></table>
    </div>
  </div>

  <!-- Users (admin) -->
  <div id="users">
    <div class="panel-title">👥 Registered Users</div>
    <div class="panel-card">
      <div class="panel-card-header" style="display:flex;justify-content:space-between;align-items:center">
        <span>All accounts in the system</span>
        <button onclick="loadUsers()"
                style="background:rgba(255,255,255,.15);color:#fff;border:1px solid rgba(255,255,255,.4);
                       border-radius:6px;padding:4px 10px;font-size:12px;cursor:pointer">↻ Refresh</button>
      </div>
      <table><thead><tr>
        <th>#</th><th>Name</th><th>Username</th><th>Role</th>
        <th>CNIC</th><th>Phone</th><th>Email</th><th>Address</th><th>Registered</th>
      </tr></thead><tbody id="usersBody"></tbody></table>
    </div>
  </div>

  <!-- Fleet -->
  <div id="fleet" style="display:none;flex:1;overflow-y:auto;padding:16px;background:var(--bg);flex-direction:column">
    <div class="panel-title">🚗 Fleet Management</div>
    <div class="panel-card" style="padding:16px">
      <div style="font-weight:800;color:var(--navy);margin-bottom:10px">Add New Vehicle</div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px">
        <select id="fKind" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
          <option value="ambulance">🚑 Ambulance</option>
          <option value="fire">🚒 Fire</option>
          <option value="police">🚓 Police</option>
        </select>
        <input id="fProvider" placeholder="Provider (e.g. Rescue 1122)" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
        <input id="fModel" placeholder="Model (e.g. Toyota HiAce)" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
        <input id="fPlate" placeholder="Plate (e.g. KHI-9999)" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
        <input id="fTier" placeholder="Tier (icu_als / bls)" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
        <input id="fEquip" placeholder="Equipment" style="padding:9px;border:1.5px solid var(--border);border-radius:8px">
      </div>
      <button onclick="addFleetUnit()" style="margin-top:12px;padding:10px 18px;background:var(--navy);color:#fff;border:none;border-radius:8px;font-weight:700;cursor:pointer">➕ Add Vehicle</button>
    </div>
    <div class="panel-card">
      <div class="panel-card-header">Active Fleet</div>
      <table><thead><tr>
        <th>ID</th><th>Type</th><th>Vehicle</th><th>Tier</th><th>Trips</th><th>Condition</th><th>Action</th>
      </tr></thead><tbody id="fleetBody"></tbody></table>
    </div>
  </div>

  <!-- Hospitals -->
  <div id="hospitals">
    <div class="panel-title">🏥 Hospital Availability</div>
    <div class="panel-card">
      <div class="panel-card-header">Manage hospital status</div>
      <table><thead><tr>
        <th>Hospital</th><th>Capabilities</th><th>Beds</th><th>Status</th>
        <th id="toggleColHead" style="display:none">Action</th>
      </tr></thead><tbody id="hospBody"></tbody></table>
    </div>
  </div>

</div><!-- /content -->

<!-- Bottom bar -->
<div id="bottomBar">
  <div id="msgbar">🗺 Tap the map or the button below to report an emergency.</div>
  <button id="reportBtn" onclick="openModal()">🚨 Report Emergency</button>
</div>

<!-- Report Modal -->
<div id="modalBackdrop">
  <div id="reportSheet">
    <div class="sh-header">
      <h2>🚨 Report Emergency</h2>
      <button class="sh-close" onclick="closeModal()">&#10005;</button>
    </div>
    <div class="sh-body">
      <div class="reporter-bar">
        👤 <strong>__USERNAME__</strong>
        <span class="rb-tag">__ROLE__</span>
        <span>📞 __PHONE__</span>
        <span style="margin-left:auto;font-size:11px;color:var(--muted)">Linked to your account</span>
      </div>

      <div class="sh-sec">
        <label>What type of emergency?</label>
        <div class="type-grid">
          <button class="type-btn active" data-kind="ambulance" onclick="selectType(this)">
            <span class="t-emoji">🚑</span><span class="t-label">Medical</span>
          </button>
          <button class="type-btn" data-kind="fire" onclick="selectType(this)">
            <span class="t-emoji">🚒</span><span class="t-label">Fire</span>
          </button>
          <button class="type-btn" data-kind="police" onclick="selectType(this)">
            <span class="t-emoji">🚓</span><span class="t-label">Police</span>
          </button>
        </div>
      </div>

      <div class="sh-sec">
        <label>How serious is it?</label>
        <div class="sev-grid">
          <button class="sev-btn" data-sev="critical" onclick="selectSev(this)">🔴 Critical — life threatening</button>
          <button class="sev-btn" data-sev="high"     onclick="selectSev(this)">🟠 High — serious injury</button>
          <button class="sev-btn active" data-sev="medium" onclick="selectSev(this)">🟡 Medium — urgent</button>
          <button class="sev-btn" data-sev="low"      onclick="selectSev(this)">🟢 Low — not urgent</button>
        </div>
      </div>

      <div class="sh-sec">
        <label>Where is the emergency?</label>
        <button id="geoBtn" onclick="getLocation()">
          📍 Use My Current Location (GPS)
        </button>
        <div class="map-tap-hint">📌 Or tap anywhere on the map behind this panel</div>
        <small id="geoStatus"></small>
        <div id="pinnedCoords"></div>
      </div>

      <div class="sh-sec">
        <label>Describe the emergency</label>
        <textarea id="description"
          placeholder="e.g. Elderly man, chest pain, difficulty breathing…&#10;e.g. Building fire, ground floor, no one trapped…&#10;e.g. Road accident, two vehicles, injuries visible…"></textarea>
        <div class="desc-hint">💡 Describing symptoms helps assign the right specialist hospital</div>
      </div>

      <button id="submitBtn" onclick="submitReport()" disabled>
        🚨 Report Emergency
      </button>
    </div>
  </div>
</div>

<!-- Hospital Chooser Sheet -->
<div id="hospChooserBackdrop">
  <div id="hospChooserSheet">
    <div class="hc-header">
      <div class="hc-title" style="flex:1;min-width:0">
        <div style="display:flex;align-items:center;gap:10px">
          <h2 style="font-size:18px">🏥 Choose Hospital</h2>
          <span id="hcCountdown" style="font-size:13px;color:#c0392b;font-weight:800;
                white-space:nowrap"></span>
        </div>
        <p id="hcSubtitle" style="font-size:12px;color:#6b7280;margin-top:3px">
          Select the most appropriate hospital for this emergency</p>
        <div style="height:4px;background:#f0f0f0;border-radius:4px;margin-top:8px">
          <div id="hcCountdownBar"
               style="height:100%;background:#c0392b;border-radius:4px;
                      width:100%;transition:width 1s linear"></div>
        </div>
      </div>
      <button class="hc-close" onclick="closeHospChooser()">&#10005;</button>
    </div>
    <div id="hospOptions"></div>
    <div class="hc-auto-note" id="hcAutoNote"></div>
  </div>
</div>

<script>
const ROLE    = "__ROLE__";
const ICONS   = {ambulance:"🚑", fire:"🚒", police:"🚓"};
const SEV_DOT = {critical:"🔴", high:"🟠", medium:"🟡", low:"🟢"};
const TFC_COL = {Heavy:"#c0392b", Moderate:"#e67e22", Normal:"#27ae60", Clear:"#2980b9"};
const ST_COL  = {Resolved:"#27ae60", Arrived:"#8e44ad", "En Route":"#1a3a5c"};

// Role-based UI
if(ROLE!=="citizen"){
  document.querySelectorAll(".ctrl-disp").forEach(el=>el.style.display="");
}
if(ROLE==="admin"){
  document.querySelectorAll(".ctrl-admin").forEach(el=>el.style.display="");
}

// Map
const map=L.map("map").setView([__LAT__,__LON__],14);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
  {maxZoom:19,attribution:"© OpenStreetMap"}).addTo(map);

let unitMarkers={}, routeLayers={}, hospitalLayers={}, blockLayers={};
let pinMarker=null, pinnedLat=null, pinnedLon=null;
let blockMode=false, reportModalOpen=false;
let _lastDispatchRid=null, _lastIncidentId=null;
let _hospTimer=null, _hospSecs=60;
let _hospOptions=[];

// ── Sidebar ──────────────────────────────────────────────────────────
function openSidebar(){
  document.getElementById("sidebar").classList.add("open");
  const ov=document.getElementById("overlay");
  ov.style.display="block";
  setTimeout(()=>ov.classList.add("show"),10);
}
function closeSidebar(){
  document.getElementById("sidebar").classList.remove("open");
  const ov=document.getElementById("overlay");
  ov.classList.remove("show");
  setTimeout(()=>ov.style.display="none",260);
}

// ── View switching ───────────────────────────────────────────────────
function showView(view){
  ["map","dashboard","hospitals","users","fleet"].forEach(v=>{
    const el=document.getElementById(v);
    if(!el) return;
    el.style.display=v===view?(v==="map"?"block":"flex"):"none";
  });
  document.getElementById("bottomBar").classList.toggle("hidden",view!=="map");
  ["map","dashboard","hospitals","users","fleet"].forEach(v=>{
    const btn=document.getElementById("nav-"+v);
    if(btn) btn.classList.toggle("active",v===view);
  });
  if(view==="dashboard") loadDashboard();
  if(view==="hospitals") loadHospitals();
  if(view==="users")     loadUsers();
  if(view==="fleet")     loadFleet();
  closeSidebar();
  if(view==="map") setTimeout(()=>map.invalidateSize(),50);
}

// ── Status bar helpers ───────────────────────────────────────────────
function setMsg(text,cls=""){
  const el=document.getElementById("msgbar");
  el.textContent=text;
  el.className=cls?"msg-"+cls:"";
}

// ── Users ────────────────────────────────────────────────────────────
async function loadUsers(){
  const data=await fetch("/api/users").then(r=>r.json());
  document.getElementById("usersBody").innerHTML=data.length
    ?data.map(u=>`<tr>
        <td><b>#${u.id}</b></td>
        <td>${u.name}</td>
        <td><code>${u.username}</code></td>
        <td><span class="badge rp-${u.role}" style="background:${
          u.role==='admin'?'#8e44ad':u.role==='dispatcher'?'#2980b9':'#27ae60'
        };color:#fff">${u.role}</span></td>
        <td style="font-family:monospace;font-size:12px">${u.cnic||"—"}</td>
        <td>${u.phone||"—"}</td>
        <td>${u.email||"—"}</td>
        <td style="font-size:12px;color:#6b7280">${u.address||"—"}</td>
        <td style="font-size:12px;color:#9ca3af">${new Date(u.created*1000).toLocaleDateString()}</td>
      </tr>`).join("")
    :`<tr><td colspan="9" style="text-align:center;color:#9ca3af;padding:20px">No registered users yet</td></tr>`;
}

// ── Report modal ─────────────────────────────────────────────────────
function openModal(){
  reportModalOpen=true;
  document.getElementById("modalBackdrop").classList.add("open");
  document.getElementById("reportBtn").classList.add("hidden");
  setMsg("📌 Tap the map to pin location, or use GPS button in the form.","info");
}
function closeModal(){
  reportModalOpen=false;
  document.getElementById("modalBackdrop").classList.remove("open");
  document.getElementById("reportBtn").classList.remove("hidden");
  setMsg("🗺 Tap the map or the button below to report an emergency.");
}
document.getElementById("modalBackdrop").addEventListener("click",function(e){
  if(e.target===this) closeModal();
});

// ── Type / severity ──────────────────────────────────────────────────
let selectedKind="ambulance", selectedSev="medium";
function selectType(btn){
  document.querySelectorAll(".type-btn").forEach(b=>b.classList.remove("active"));
  btn.classList.add("active");
  selectedKind=btn.dataset.kind;
}
function selectSev(btn){
  document.querySelectorAll(".sev-btn").forEach(b=>b.classList.remove("active"));
  btn.classList.add("active");
  selectedSev=btn.dataset.sev;
}

// ── Geolocation ──────────────────────────────────────────────────────
function getLocation(){
  const btn=document.getElementById("geoBtn");
  const stat=document.getElementById("geoStatus");
  btn.textContent="⏳ Getting your location…";
  btn.style.opacity=".7"; btn.disabled=true;
  if(!navigator.geolocation){
    stat.textContent="❌ Geolocation not supported by this browser.";
    btn.textContent="📍 Use My Current Location (GPS)";
    btn.style.opacity="1"; btn.disabled=false; return;
  }
  navigator.geolocation.getCurrentPosition(
    pos=>{
      setPin(pos.coords.latitude,pos.coords.longitude);
      const acc=Math.round(pos.coords.accuracy);
      stat.textContent=`✅ GPS location obtained (accuracy ±${acc} m)`;
      btn.textContent="📍 Update My Location";
      btn.style.opacity="1"; btn.disabled=false;
    },
    err=>{
      const msgs={1:"Location access denied. Please allow in browser settings.",
                  2:"Position unavailable. Tap the map to pin location.",
                  3:"Location request timed out. Tap the map to pin location."};
      stat.textContent="⚠ "+(msgs[err.code]||"Unknown error.");
      btn.textContent="📍 Try Again";
      btn.style.opacity="1"; btn.disabled=false;
    },
    {enableHighAccuracy:true,timeout:12000,maximumAge:0}
  );
}

function setPin(lat,lon){
  pinnedLat=lat; pinnedLon=lon;
  if(pinMarker) map.removeLayer(pinMarker);
  pinMarker=L.circleMarker([lat,lon],{
    radius:12,color:"#c0392b",fillColor:"#e74c3c",fillOpacity:.85,weight:3
  }).bindTooltip("📍 Emergency here").addTo(map);
  map.setView([lat,lon],15);
  document.getElementById("pinnedCoords").style.display="block";
  document.getElementById("pinnedCoords").textContent=
    `📍 Location set: ${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  document.getElementById("submitBtn").disabled=false;
}

// ── Map click ────────────────────────────────────────────────────────
map.on("click",async e=>{
  const lat=e.latlng.lat, lon=e.latlng.lng;

  // Block mode
  if(blockMode){
    if(ROLE==="citizen") return;
    setMsg("⏳ Placing road block…","info");
    const res=await fetch("/api/block",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({lat,lon})}).then(r=>r.json());
    if(!res.ok){setMsg("⚠ "+res.error,"err"); return;}
    if(!res.new_block){setMsg("ℹ That road is already blocked."); return;}

    // Draw red dashed line on the actual road segment
    const bid=res.block_id;
    const rc=res.road_coords;
    const line=L.polyline(rc,{color:"#c0392b",weight:8,opacity:.9,dashArray:"14,6"})
      .bindTooltip("🚧 Road blocked — click to remove").addTo(map);
    // 🚧 marker at midpoint
    const mid=[(rc[0][0]+rc[1][0])/2,(rc[0][1]+rc[1][1])/2];
    const mkr=L.marker(mid,{icon:L.divIcon({
      html:'<div style="font-size:22px;cursor:pointer;filter:drop-shadow(0 2px 4px rgba(0,0,0,.4))">🚧</div>',
      className:"",iconAnchor:[11,11]})
    }).bindTooltip("Click to remove this block").addTo(map);
    blockLayers[bid]={line,marker:mkr};
    const rm=()=>confirmRemoveBlock(bid);
    line.on("click",rm); mkr.on("click",rm);

    // Rerouting
    (res.rerouted_routes||[]).forEach(({responder_id,route,phase})=>{
      if(phase==="to_hospital"){
        if(hospitalLayers[responder_id]&&hospitalLayers[responder_id].line){
          map.removeLayer(hospitalLayers[responder_id].line);
          hospitalLayers[responder_id].line=L.polyline(route,{color:"#e67e22",weight:5,dashArray:"10,6"}).addTo(map);
        }
      } else {
        if(routeLayers[responder_id]) map.removeLayer(routeLayers[responder_id]);
        routeLayers[responder_id]=L.polyline(route,{color:"#e67e22",weight:5,dashArray:"10,6"}).addTo(map);
      }
    });
    let bMsg="🚧 Road blocked.";
    if(res.rerouted&&res.rerouted.length) bMsg+=` Rerouted: ${res.rerouted.join(", ")}.`;
    if(res.failed_reroute&&res.failed_reroute.length)
      bMsg+=` ⚠ No alt route for: ${res.failed_reroute.join(", ")}.`;
    setMsg(bMsg,"warn");
    return;
  }

  // Report modal open → update pin
  if(reportModalOpen){
    setPin(lat,lon);
    document.getElementById("geoStatus").textContent="📌 Location pinned from map tap.";
    return;
  }

  // Otherwise open modal + pin
  openModal();
  setPin(lat,lon);
  document.getElementById("geoStatus").textContent="📌 Location pinned. Adjust if needed.";
});

// ── Submit report ────────────────────────────────────────────────────
async function submitReport(){
  if(pinnedLat===null){
    alert("Please set the emergency location first (use GPS or tap the map).");
    return;
  }
  const btn=document.getElementById("submitBtn");
  btn.disabled=true; btn.textContent="⏳ Dispatching…";
  const description=document.getElementById("description").value.trim();
  const res=await fetch("/api/report",{method:"POST",
    headers:{"Content-Type":"application/json"},
    body:JSON.stringify({lat:pinnedLat,lon:pinnedLon,
                         kind:selectedKind,severity:selectedSev,description})
  }).then(r=>r.json());

  if(!res.ok){
    setMsg("⚠ "+res.error,"err");
    btn.disabled=false; btn.textContent="🚨 Report Emergency";
    return;
  }

  // Draw route
  if(routeLayers[res.responder]) map.removeLayer(routeLayers[res.responder]);
  routeLayers[res.responder]=L.polyline(res.route,{color:"#c0392b",weight:5}).addTo(map);
  _lastDispatchRid=res.responder;
  if(res.hospital) drawHospital(res.responder,res.hospital,res.hospital_route);
  const b=routeLayers[res.responder].getBounds();
  if(hospitalLayers[res.responder]&&hospitalLayers[res.responder].line){
    b.extend(hospitalLayers[res.responder].line.getBounds());
  }
  map.fitBounds(b,{padding:[40,40]});
  loadState();

  const vText=res.vehicle_label?` (${res.vehicle_label})`:"";
  setMsg(`✅ #${res.incident_id} | ${res.responder}${vText} dispatched | ${SEV_DOT[selectedSev]} ${selectedSev} | ${res.emergency_type} | Est. ETA ${res.eta_min} min (${res.traffic_label})${res.hospital ? " → 🏥 Recommended: " + res.hospital.name : ""}`,"ok");

  // Show hospital chooser for ambulance
  if(res.kind==="ambulance" && res.hospital_options && res.hospital_options.length>0){
    showHospChooser(res.hospital_options, res.hospital, res.incident_id);
  }

  // Reset modal
  document.getElementById("description").value="";
  document.getElementById("geoStatus").textContent="";
  document.getElementById("pinnedCoords").style.display="none";
  btn.disabled=false; btn.textContent="🚨 Report Emergency";
  pinnedLat=null; pinnedLon=null;
  if(pinMarker){map.removeLayer(pinMarker);pinMarker=null;}
  closeModal();
}

// ── Hospital Chooser ─────────────────────────────────────────────────

function showHospChooser(options, autoHosp, incidentId){
  _lastIncidentId = incidentId || null;
  _hospOptions    = options;          // ← store so selectHospital(idx) can look up

  const container = document.getElementById("hospOptions");
  const subtitle  = document.getElementById("hcSubtitle");
  const autoNote  = document.getElementById("hcAutoNote");

  if(options[0]&&options[0].emergency_label&&options[0].emergency_label!=="🏥 General"){
    subtitle.textContent=`Specialist options for: ${options[0].emergency_label}`;
  } else {
    subtitle.textContent="Closest available hospitals";
  }

  container.innerHTML = options.map((h, idx)=>{
    const isRec    = autoHosp && h.name === autoHosp.name;
    const distKm   = (h.distance_to_hospital_m/1000).toFixed(1);
    const capLabel = h.capabilities.filter(c=>c!=="general").join(", ")||"General";
    const btnColor = isRec ? "#1a3a5c" : "#27ae60";
    const btnLabel = isRec ? "✅ Confirm Recommended" : "✅ Select This Hospital";
    return `<div class="hosp-card${isRec?" recommended":""}">
      <div class="hosp-card-badges">
        ${isRec?'<span class="hosp-badge hb-rec">⭐ Recommended</span>':""}
        ${h.is_specialist
          ?'<span class="hosp-badge hb-specialist">🎯 Specialist</span>'
          :'<span class="hosp-badge hb-general">🏥 General</span>'}
        ${!h.available?'<span class="hosp-badge hb-full">⚠ May be full</span>':""}
      </div>
      <div class="hosp-name">${h.emoji||"🏥"} ${h.name}</div>
      <div class="hosp-addr">${h.address}</div>
      <div class="hosp-meta">
        <span class="hosp-dist">📍 ${distKm} km away</span>
        <span class="hosp-beds">🛏 ${h.beds} beds</span>
        <span class="hosp-cap">${capLabel}</span>
      </div>
      <button onclick="selectHospital(${idx})"
              style="width:100%;margin-top:12px;padding:13px;
                     background:${btnColor};color:#fff;border:none;
                     border-radius:10px;font-size:15px;font-weight:800;
                     cursor:pointer;letter-spacing:.2px">
        ${btnLabel}
      </button>
    </div>`;
  }).join("");

  autoNote.textContent = autoHosp
    ? `Auto-assigned: ${autoHosp.name} — select another or close to keep it.`
    : "Select a hospital below.";

  // 60-second countdown
  if(_hospTimer) clearInterval(_hospTimer);
  _hospSecs = 60;
  _tickCountdown();
  _hospTimer = setInterval(()=>{
    _hospSecs--;
    _tickCountdown();
    if(_hospSecs <= 0){
      clearInterval(_hospTimer); _hospTimer = null;
      closeHospChooser();
      setMsg(`🏥 Auto-kept: ${autoHosp ? autoHosp.name : "nearest hospital"}`, "ok");
    }
  }, 1000);

  document.getElementById("hospChooserBackdrop").classList.add("open");
}


function _tickCountdown(){
  const cd=document.getElementById("hcCountdown");
  const bar=document.getElementById("hcCountdownBar");
  if(cd) cd.textContent=`⏱ ${_hospSecs}s to change`;
  if(bar) bar.style.width=((_hospSecs/60)*100)+"%";
}
function closeHospChooser(){
  if(_hospTimer){clearInterval(_hospTimer);_hospTimer=null;}
  document.getElementById("hospChooserBackdrop").classList.remove("open");
}
async function selectHospital(idx){
  const h=_hospOptions[idx];
  if(!h){setMsg("⚠ Hospital selection error.","err");return;}
  closeHospChooser();
  let hospRoute=null;
  if(_lastIncidentId){
    try{
      const upd=await fetch("/api/update_hospital",{method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({incident_id:_lastIncidentId,hospital_name:h.name,
                             responder_id:_lastDispatchRid,lat:h.lat,lon:h.lon})
      }).then(r=>r.json());
      if(upd&&upd.hospital_route) hospRoute=upd.hospital_route;
    }catch(e){console.warn("hospital update failed",e);}
  }
  if(_lastDispatchRid){
    drawHospital(_lastDispatchRid,h,hospRoute);
    if(hospitalLayers[_lastDispatchRid]&&hospitalLayers[_lastDispatchRid].line&&routeLayers[_lastDispatchRid]){
      const b=routeLayers[_lastDispatchRid].getBounds();
      b.extend(hospitalLayers[_lastDispatchRid].line.getBounds());
      map.fitBounds(b,{padding:[40,40]});
    }
  }
  const distKm=(h.distance_to_hospital_m/1000).toFixed(1);
  setMsg(`🏥 ${h.name} confirmed (${distKm} km) · ${h.is_specialist?"🎯 Specialist":"🏥 General"}`,"ok");
}

// ── Block layer helpers ──────────────────────────────────────────────
function removeBlockLayer(bid){
  const layers=blockLayers[bid];
  if(!layers) return;
  if(layers.line)   map.removeLayer(layers.line);
  if(layers.marker) map.removeLayer(layers.marker);
  delete blockLayers[bid];
}

async function confirmRemoveBlock(bid){
  if(ROLE==="citizen") return;
  if(!confirm("Remove this road block?")) return;
  const res=await fetch("/api/unblock_specific",{method:"POST",
    headers:{"Content-Type":"application/json"},
    body:JSON.stringify({block_id:bid})}).then(r=>r.json());
  if(res.ok){removeBlockLayer(bid);setMsg(`✅ Block removed. ${res.remaining} remaining.`);}
  else setMsg("⚠ Could not remove block.","err");
}

async function undoBlock(){
  const res=await fetch("/api/unblock_last",{method:"POST"}).then(r=>r.json());
  if(!res.ok){setMsg("ℹ No blocked roads to undo."); return;}
  if(res.block_id!=null) removeBlockLayer(res.block_id);
  setMsg(`↩ Last block removed. ${res.remaining} remaining.`);
}

// ── Cross-device block sync ──────────────────────────────────────────
// Poll /api/blocks every 3 s and reconcile with local blockLayers.
async function syncBlocks(){
  try{
    const data=await fetch("/api/blocks").then(r=>r.json());
    const serverIds=new Set(data.blocks.map(b=>b.block_id));

    // Add blocks that are on the server but not drawn locally
    for(const b of data.blocks){
      if(!blockLayers[b.block_id]){
        const rc=b.road_coords;
        const bid=b.block_id;
        const line=L.polyline(rc,{color:"#c0392b",weight:8,opacity:.9,dashArray:"14,6"})
          .bindTooltip("🚧 Road blocked — click to remove").addTo(map);
        const mid=[(rc[0][0]+rc[1][0])/2,(rc[0][1]+rc[1][1])/2];
        const mkr=L.marker(mid,{icon:L.divIcon({
          html:'<div style="font-size:22px;cursor:pointer;filter:drop-shadow(0 2px 4px rgba(0,0,0,.4))">🚧</div>',
          className:"",iconAnchor:[11,11]})
        }).bindTooltip("Click to remove this block").addTo(map);
        blockLayers[bid]={line,marker:mkr};
        const rm=()=>confirmRemoveBlock(bid);
        line.on("click",rm); mkr.on("click",rm);
      }
    }

    // Remove blocks that were cleared on the server
    for(const bid of Object.keys(blockLayers)){
      if(!serverIds.has(Number(bid))){
        removeBlockLayer(Number(bid));
      }
    }
    document.getElementById("syncDot").style.display="none";
  }catch(e){
    document.getElementById("syncDot").textContent="⚠ sync error";
    document.getElementById("syncDot").style.display="block";
  }
}

// ── Block mode toggle ────────────────────────────────────────────────
function toggleBlock(){
  blockMode=!blockMode;
  const navBtn=document.getElementById("blockNavBtn");
  const bar=document.getElementById("blockBar");
  if(blockMode){
    navBtn.style.background="#fde8e8"; navBtn.style.color="#922b21";
    navBtn.firstElementChild.textContent="🚧";
    navBtn.lastChild.textContent=" Block Mode: ON";
    bar.style.display="flex";
    setMsg("🚧 Block Mode ON — tap any road on the map. Click a 🚧 marker to remove.","warn");
  } else {
    navBtn.style.background=""; navBtn.style.color="";
    navBtn.firstElementChild.textContent="🚧";
    navBtn.lastChild.textContent=" Block Road Mode";
    bar.style.display="none";
    setMsg("🗺 Tap the map or the button below to report an emergency.");
  }
}

// ── Map state / positions ────────────────────────────────────────────
// Track the last position we actually placed each unit at.
// This prevents loadState() snapping a unit back to its home node
// the moment it finishes a route and disappears from /api/positions.
const _lastKnownPos = {};

async function loadState(){
  const rs=await fetch("/api/state").then(r=>r.json());
  const activeIds=new Set(rs.map(r=>r.id));
  Object.keys(unitMarkers).forEach(id=>{
    if(!activeIds.has(id)){
      map.removeLayer(unitMarkers[id]);
      delete unitMarkers[id];
      delete _lastKnownPos[id];
    }
  });
  rs.forEach(r=>{
    const op=(r.available&&r.condition==="Ready")?1:.4;
    const icon=L.divIcon({
      html:`<div style="font-size:24px;opacity:${op}">${ICONS[r.kind]}</div>`,
      className:"",iconAnchor:[12,12]});
    const vInfo=r.vehicle_label?` · ${r.vehicle_label} [${r.condition||"Ready"}]`:"";
    const tip=r.id+(r.available?" (free)":" (busy)")+vInfo;
    const pos=_lastKnownPos[r.id]||r.pos;
    if(!unitMarkers[r.id]){
      unitMarkers[r.id]=L.marker(pos,{icon}).bindTooltip(tip).addTo(map);
    } else {
      unitMarkers[r.id].setLatLng(pos).setIcon(icon).setTooltipContent(tip);
    }
    _lastKnownPos[r.id]=pos;
  });
}

async function loadFleet(){
  const data=await fetch("/api/fleet").then(r=>r.json());
  document.getElementById("fleetBody").innerHTML=data.map(u=>`
    <tr>
      <td><b>${u.id}</b></td>
      <td>${ICONS[u.kind]||""} ${u.kind}</td>
      <td>${u.vehicle_label}<br><span style="font-size:11px;color:#6b7280">${u.equipment||"—"}</span></td>
      <td><code>${u.tier}</code></td>
      <td>${u.trips_completed||0}</td>
      <td>
        <select onchange="setUnitCondition('${u.id}',this.value)" style="padding:4px 8px;border-radius:6px;border:1px solid var(--border)">
          ${["Ready","Maintenance","Out of Service"].map(c=>`<option value="${c}" ${u.condition===c?"selected":""}>${c}</option>`).join("")}
        </select>
      </td>
      <td><button class="toggle-btn" style="background:#c0392b" onclick="removeFleetUnit('${u.id}')">Remove</button></td>
    </tr>`).join("");
}

async function addFleetUnit(){
  const body={
    kind:document.getElementById("fKind").value,
    provider:document.getElementById("fProvider").value.trim()||"SERS Fleet",
    model:document.getElementById("fModel").value.trim()||"Standard Unit",
    plate:document.getElementById("fPlate").value.trim()||"KHI-0000",
    tier:document.getElementById("fTier").value.trim()||"standard",
    equipment:document.getElementById("fEquip").value.trim()
  };
  const res=await fetch("/api/fleet",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}).then(r=>r.json());
  if(!res.ok){alert(res.error||"Failed to add unit");return;}
  ["fProvider","fModel","fPlate","fTier","fEquip"].forEach(id=>document.getElementById(id).value="");
  setMsg(`🚗 Added ${res.unit.id} (${res.unit.vehicle_label})`,"ok");
  loadFleet(); loadState();
}

async function setUnitCondition(id,condition){
  const res=await fetch(`/api/fleet/${id}`,{method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify({condition})}).then(r=>r.json());
  if(!res.ok){alert(res.error||"Update failed");return;}
  setMsg(`🔧 ${id} condition set to ${condition}`,"info");
  loadFleet(); loadState();
}

async function removeFleetUnit(id){
  if(!confirm(`Remove ${id} from fleet?`)) return;
  const res=await fetch(`/api/fleet/${id}`,{method:"DELETE"}).then(r=>r.json());
  if(!res.ok){alert(res.error||"Cannot remove unit");return;}
  setMsg(`🗑 Removed ${id} from fleet`,"warn");
  loadFleet(); loadState();
}

async function updatePositions(){
  const data=await fetch("/api/positions").then(r=>r.json());
  Object.entries(data).forEach(([rid,pos])=>{
    // Store every live position so loadState() won't overwrite it
    _lastKnownPos[rid]=pos;
    if(unitMarkers[rid]) unitMarkers[rid].setLatLng(pos);
  });
}

function drawHospital(rid, hospital, hospRoute){
  if(hospitalLayers[rid]){
    if(hospitalLayers[rid].marker) map.removeLayer(hospitalLayers[rid].marker);
    if(hospitalLayers[rid].line)   map.removeLayer(hospitalLayers[rid].line);
  }
  if(!hospital){hospitalLayers[rid]=null;return;}
  const m=L.marker([hospital.lat,hospital.lon],{
    icon:L.divIcon({html:`<div style="font-size:26px">${hospital.emoji||"🏥"}</div>`,
                    className:"",iconAnchor:[13,13]})
  }).bindTooltip(`<b>${hospital.name}</b><br>${hospital.address}<br>`+
    `${Math.round(hospital.distance_to_hospital_m||0)} m from incident`+
    (hospital.free?"<br>🆓 Free beds available":"")).addTo(map);
  let line=null;
  if(hospRoute && hospRoute.length>=2){
    line=L.polyline(hospRoute,{color:"#2980b9",weight:5,opacity:0.9})
      .bindTooltip(`🏥 Route to ${hospital.name}`).addTo(map);
  }
  hospitalLayers[rid]={marker:m,line:line};
}

// ── Traffic ──────────────────────────────────────────────────────────
async function updateTraffic(){
  const t=await fetch("/api/traffic").then(r=>r.json());
  const col=TFC_COL[t.label]||"#888";
  document.getElementById("trafficBadge").textContent=`● ${t.label}`;
  document.getElementById("trafficBadge").style.background=col;
  document.getElementById("tpLabel").innerHTML=
    `<span style="color:${col};font-weight:800">${t.label}</span>`;
  document.getElementById("tpFactor").textContent=`ETA multiplier ×${t.factor.toFixed(2)}`;
}

// ── Dashboard ────────────────────────────────────────────────────────
function fmtTime(ts){return new Date(ts*1000).toLocaleTimeString();}
function incRow(inc){
  const sev=inc.severity||"medium";
  const tfc=inc.traffic_label||"Normal";
  const veh=inc.vehicle_label?`<br><span style="font-size:11px;color:#6b7280">${inc.vehicle_label}</span>`:"";
  return `<tr>
    <td><b>#${inc.id}</b></td>
    <td><code>${inc.reported_by||"—"}</code></td>
    <td><span class="badge sev-${sev}">${SEV_DOT[sev]} ${sev}</span></td>
    <td>${ICONS[inc.kind]||""} ${inc.kind}</td>
    <td>${inc.emergency_type||"general"}</td>
    <td><b>${inc.responder}</b>${veh}</td>
    <td>${inc.hospital_name||"—"}</td>
    <td>Est. ${inc.eta_min} min</td>
    <td style="color:${TFC_COL[tfc]||"#888"};font-weight:700">${tfc}</td>
    <td><span class="badge st-${inc.status}">${inc.status}</span></td>
    <td style="color:#888;font-size:12px">${fmtTime(inc.created)}</td>
  </tr>`;
}
async function loadDashboard(){
  const [active,hist]=await Promise.all([
    fetch("/api/incidents/active").then(r=>r.json()),
    fetch("/api/incidents/history").then(r=>r.json()),
  ]);
  document.getElementById("activeBody").innerHTML=active.length
    ?active.map(incRow).join("")
    :`<tr><td colspan="11" style="text-align:center;color:#9ca3af;padding:20px">No active incidents</td></tr>`;
  document.getElementById("histBody").innerHTML=hist.length
    ?hist.map(incRow).join("")
    :`<tr><td colspan="11" style="text-align:center;color:#9ca3af;padding:20px">No history yet</td></tr>`;
}

// ── Hospitals ────────────────────────────────────────────────────────
async function loadHospitals(){
  const data=await fetch("/api/hospitals").then(r=>r.json());
  const canToggle=(ROLE==="dispatcher"||ROLE==="admin");
  if(canToggle) document.getElementById("toggleColHead").style.display="";
  document.getElementById("hospBody").innerHTML=data.map(h=>`
    <tr class="${h.available?"":"ha-row-full"}">
      <td><b>${h.emoji||"🏥"} ${h.name}</b><br>
          <span style="font-size:12px;color:#9ca3af">${h.address}</span></td>
      <td style="font-size:12px">${h.capabilities.join(", ")}</td>
      <td>${h.beds}</td>
      <td class="${h.available?"h-avail":"h-full"}">${h.available?"✅ Available":"🔴 FULL"}</td>
      ${canToggle?`<td><button class="toggle-btn"
          style="background:${h.available?"#c0392b":"#27ae60"}"
          onclick="toggleHospital('${h.name}')">
          ${h.available?"Mark Full":"Mark Available"}</button></td>`:"<td></td>"}
    </tr>`).join("");
}
async function toggleHospital(name){
  await fetch("/api/hospitals/toggle",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({name})});
  loadHospitals();
}

// ── Reset / Export ───────────────────────────────────────────────────
async function doReset(){
  await fetch("/api/reset",{method:"POST"});
  Object.values(routeLayers).forEach(l=>map.removeLayer(l)); routeLayers={};
  Object.values(hospitalLayers).forEach(h=>{if(h&&h.marker)map.removeLayer(h.marker);if(h&&h.line)map.removeLayer(h.line);}); hospitalLayers={};
  Object.keys(blockLayers).forEach(bid=>removeBlockLayer(Number(bid))); blockLayers={};
  if(pinMarker){map.removeLayer(pinMarker);pinMarker=null;}
  pinnedLat=null; pinnedLon=null;
  if(blockMode) toggleBlock();
  setMsg("✅ Reset done. All units are free.","ok");
  loadState();
}
function exportCSV(){window.location="/api/export/csv";}

// ── Notifications ────────────────────────────────────────────────────
let lastNotifTime=Date.now()/1000-60, notifCount=0;  // 60s window catches clock skew
let notifHistory=[];  // newest first, capped at 50
const seenNotifIds=new Set();

function showToast(msg,color="#1a3a5c"){
  const t=document.createElement("div");
  t.className="toast"; t.style.background=color; t.textContent=msg;
  document.body.appendChild(t);
  setTimeout(()=>t.remove(),4500);
}

function _timeAgo(ts){
  const s=Math.round(Date.now()/1000-ts);
  if(s<60) return "just now";
  if(s<3600) return Math.floor(s/60)+"m ago";
  return Math.floor(s/3600)+"h ago";
}

function renderNotifPanel(){
  const list=document.getElementById("notifList");
  let empty=document.getElementById("notifEmpty");
  if(!empty){
    empty=document.createElement("div");
    empty.id="notifEmpty";
    empty.textContent="No notifications yet";
  }
  if(!notifHistory.length){
    list.innerHTML=""; list.appendChild(empty); empty.style.display="block";
    return;
  }
  empty.style.display="none";
  list.innerHTML=notifHistory.map(n=>{
    const c=ST_COL[n.status]||"#1a3a5c";
    const icon=ICONS[n.kind]||"🚨";
    return `<div class="notif-item">
      <div class="notif-dot" style="background:${c}"></div>
      <div>
        <div>${icon} ${ROLE==="citizen"?"Your emergency":"Incident #"+n.incident_id} → <strong>${n.status}</strong></div>
        <div class="notif-time">${_timeAgo(n.created)}</div>
      </div>
    </div>`;
  }).join("");
}

function toggleNotifPanel(e){
  e.stopPropagation();
  const panel=document.getElementById("notifPanel");
  if(panel.classList.contains("open")){
    panel.classList.remove("open");
  } else {
    // Position panel below the bell button, right-aligned
    const bell=document.getElementById("notifWrap");
    const r=bell.getBoundingClientRect();
    panel.style.top=(r.bottom+6)+"px";
    panel.style.right=(window.innerWidth-r.right)+"px";
    renderNotifPanel();
    panel.classList.add("open");
    notifCount=0;
    document.getElementById("notifCount").style.display="none";
  }
}

function clearAllNotifs(){
  notifHistory=[];
  notifCount=0;
  document.getElementById("notifCount").style.display="none";
  renderNotifPanel();
}

document.addEventListener("click",function(e){
  const wrap=document.getElementById("notifWrap");
  if(wrap && !wrap.contains(e.target))
    document.getElementById("notifPanel").classList.remove("open");
});

async function pollNotifications(){
  const data=await fetch(`/api/notifications?since=${lastNotifTime}`).then(r=>r.json());
  if(data.length){
    // Advance cursor to the highest created timestamp seen — prevents re-fetching
    // the same notification if two polls overlap or clocks drift slightly
    const maxTs = data.reduce((m,n)=>n.created>m?n.created:m, lastNotifTime);
    lastNotifTime = maxTs + 0.001;
    let added=0;
    data.forEach(n=>{
      if(n.id!=null){
        if(seenNotifIds.has(n.id)) return;
        seenNotifIds.add(n.id);
      }
      const c=ST_COL[n.status]||"#1a3a5c";
      const notifLabel=ROLE==="citizen"?"Your emergency":`Incident #${n.incident_id}`;
      showToast(`${ICONS[n.kind]||"🚨"} ${notifLabel} → ${n.status}`,c);
      notifHistory.unshift(n);
      notifCount++;
      added++;
    });
    if(!added) return;
    if(notifHistory.length>50) notifHistory=notifHistory.slice(0,50);
    document.getElementById("notifCount").textContent=notifCount;
    document.getElementById("notifCount").style.display="block";
    if(document.getElementById("notifPanel").classList.contains("open")) renderNotifPanel();
    if(document.getElementById("dashboard").style.display!=="none") loadDashboard();
    loadState();
  }
}

// ── Polling intervals ────────────────────────────────────────────────
setInterval(updatePositions,  2000);
setInterval(pollNotifications,5000);
setInterval(updateTraffic,   60000);
setInterval(loadState,       10000);
setInterval(syncBlocks,       3000);   // cross-device block sync

loadState(); updateTraffic(); syncBlocks(); showView('map');
</script>
<!-- Notification panel — lives on body so it's never clipped by overflow:hidden -->
<div id="notifPanel" onclick="event.stopPropagation()">
  <div id="notifPanelHead">
    <span>Notifications</span>
    <button onclick="clearAllNotifs()">Clear all</button>
  </div>
  <div id="notifList">
    <div id="notifEmpty">No notifications yet</div>
  </div>
</div>
</body></html>"""


def _build_page():
    options = "".join(f'<option value="{k}">{k}</option>' for k in KINDS)
    u = current_user
    return (MAIN_PAGE
            .replace("__OPTIONS__", options)
            .replace("__SOURCE__",  SOURCE)
            .replace("__LAT__",     str(CENTER[0]))
            .replace("__LON__",     str(CENTER[1]))
            .replace("__ROLE__",    u.role)
            .replace("__USERNAME__", u.name or u.id)
            .replace("__PHONE__",   u.phone or ""))


# ─────────────────────────────────────────────────────────────────────────────
# AUTH ROUTES
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/login")
def login_get():
    return render_template_string(LOGIN_PAGE, error=None)


@app.post("/login")
def login_post():
    username = request.form.get("username","").strip()
    password = request.form.get("password","")
    data = get_user(username)
    if not data or not check_password_hash(data["password_hash"], password):
        return render_template_string(LOGIN_PAGE, error="Invalid username or password.")
    login_user(User(username, data))
    return redirect(url_for("index"))


@app.get("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login_get"))


@app.get("/register")
def register_get():
    return render_template_string(REGISTER_PAGE, error=None, success=None)


@app.post("/register")
def register_post():
    def err(msg):
        return render_template_string(REGISTER_PAGE, error=msg, success=None)

    name     = request.form.get("name","").strip()
    cnic     = request.form.get("cnic","").strip()
    email    = request.form.get("email","").strip().lower()
    phone    = request.form.get("phone","").strip()
    address  = request.form.get("address","").strip()
    username = request.form.get("username","").strip()
    password = request.form.get("password","")
    confirm  = request.form.get("confirm","")

    if not all([name, cnic, email, phone, address, username, password]):
        return err("All fields are required.")
    if len(password) < 6:
        return err("Password must be at least 6 characters.")
    if password != confirm:
        return err("Passwords do not match.")
    if get_user(username):
        return err("That username is already taken.")
    try:
        create_user(username, password, role="citizen",
                    name=name, email=email, phone=phone,
                    address=address, cnic=cnic)
    except Exception:
        return err("That email is already registered. Try logging in instead.")

    return render_template_string(REGISTER_PAGE, error=None,
        success="Account created successfully!")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN PAGE
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/")
@login_required
def index():
    return _build_page()


# ─────────────────────────────────────────────────────────────────────────────
# API — read (all roles)
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/state")
@login_required
def state():
    units = system.state()
    live  = sim.positions()          # {rid: [lat, lon]} for moving units
    for u in units:
        if u["id"] in live:
            u["pos"] = live[u["id"]] # override home-node pos with live position
    return jsonify(units)


@app.get("/api/positions")
@login_required
def positions():
    return jsonify(sim.positions())


@app.get("/api/traffic")
@login_required
def traffic():
    return jsonify(traffic_info())


@app.get("/api/hospitals")
@login_required
def hospitals():
    return jsonify(all_hospitals_state())


@app.get("/api/notifications")
@login_required
def notifications():
    since = float(request.args.get("since", time.time() - 30))
    return jsonify(get_notifications_since(since))


@app.get("/api/incidents/history")
@role_required("dispatcher", "admin")
def incident_history():
    return jsonify(get_history())


@app.get("/api/incidents/active")
@role_required("dispatcher", "admin")
def active_incidents():
    return jsonify(get_active())


# ── Cross-device block sync ────────────────────────────────────────────────────
@app.get("/api/blocks")
@login_required
def get_blocks():
    """Returns all current road blocks with their coordinates.
    Polled by every client every 3 s to keep maps in sync.
    """
    return jsonify({"blocks": system.all_blocks()})


# ─────────────────────────────────────────────────────────────────────────────
# API — dispatcher + admin
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/block")
@role_required("dispatcher", "admin")
def block_road():
    before = system.blocked_count
    data = request.get_json(force=True, silent=True) or {}
    try:
        lat = float(data["lat"]); lon = float(data["lon"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"ok": False, "error": "lat and lon required"}), 400
    node_a, node_b, block_id, road_coords = system.block_road(lat, lon)
    if node_a is None:
        return jsonify({"ok": False, "error": "no road near that point"})
    # blocked_key matches both undirected (frozenset) and directed (tuple) graphs
    blocked_pairs   = {(node_a, node_b), (node_b, node_a)}
    rerouted_routes = []
    failed_reroute  = []
    for rid, (curr, remaining) in sim.active_routes().items():
        if any((remaining[i], remaining[i+1]) in blocked_pairs
               for i in range(len(remaining)-1)):
            with _legs_lock:
                leg   = _dispatch_legs.get(rid)
                phase = leg["phase"] if leg else "to_incident"
                hosp  = leg.get("hospital") if leg else None
            if phase == "to_hospital" and hosp:
                try:
                    np_, nc, re_edge_times = system.hospital_route(
                        curr, hosp["lat"], hosp["lon"]
                    )
                    sim.update_route(rid, np_, nc, re_edge_times)
                    rerouted_routes.append({"responder_id": rid, "route": nc, "phase": phase})
                except nx.NetworkXNoPath:
                    failed_reroute.append(rid)
            else:
                dest = remaining[-1]
                try:
                    np_ = nx.shortest_path(system.G, curr, dest, weight="travel_time")
                    nc  = [system.coords(n) for n in np_]
                    re_edge_times = [
                        system.G[np_[i]][np_[i + 1]].get("travel_time", 2.0)
                        for i in range(len(np_) - 1)
                    ]
                    sim.update_route(rid, np_, nc, re_edge_times)
                    rerouted_routes.append({"responder_id": rid, "route": nc, "phase": phase})
                except nx.NetworkXNoPath:
                    failed_reroute.append(rid)
    return jsonify({
        "ok":             True,
        "new_block":      system.blocked_count > before,
        "block_id":       block_id,
        "road_coords":    road_coords,
        "rerouted":       [r["responder_id"] for r in rerouted_routes],
        "rerouted_routes": rerouted_routes,
        "failed_reroute": failed_reroute,
    })


@app.post("/api/unblock_last")
@role_required("dispatcher", "admin")
def unblock_last():
    result = system.unblock_last()
    if not result:
        return jsonify({"ok": False, "remaining": system.blocked_count})
    return jsonify({
        "ok":       True,
        "block_id": result if isinstance(result, int) else None,
        "remaining": system.blocked_count,
    })


@app.post("/api/unblock_specific")
@role_required("dispatcher", "admin")
def unblock_specific():
    data = request.get_json(force=True, silent=True) or {}
    try:
        block_id = int(data["block_id"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"ok": False, "error": "block_id required"}), 400
    ok = system.unblock_by_id(block_id)
    return jsonify({"ok": ok, "remaining": system.blocked_count})


@app.post("/api/reset")
@role_required("dispatcher", "admin")
def reset():
    system.reset(); sim.clear_all()
    with _legs_lock:
        _dispatch_legs.clear()
    with _arrived_lock:
        _arrived_at.clear()
    return jsonify({"ok": True})


@app.post("/api/hospitals/toggle")
@role_required("dispatcher", "admin")
def hospital_toggle():
    data = request.get_json(force=True, silent=True) or {}
    name = data.get("name", "")
    h = toggle_availability(name)
    if not h:
        return jsonify({"ok": False, "error": "hospital not found"}), 404
    return jsonify({"ok": True, "name": h["name"], "available": h["available"]})


# ─────────────────────────────────────────────────────────────────────────────
# API — admin only
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/users")
@role_required("admin")
def users_list():
    return jsonify(get_all_users())


@app.get("/api/export/csv")
@role_required("admin")
def export_csv():
    rows   = get_history(limit=10000)
    fields = ["id","kind","severity","emergency_type","hospital_name",
              "lat","lon","responder","distance_m","eta_min",
              "status","created","updated"]
    out = io.StringIO()
    w   = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    w.writeheader(); w.writerows(rows)
    return Response(
        out.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition":"attachment;filename=incidents_export.csv"}
    )


# ─────────────────────────────────────────────────────────────────────────────
# DISPATCH
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/report")
@login_required
def report():
    data = request.get_json(force=True, silent=True) or {}
    try:
        lat         = float(data["lat"])
        lon         = float(data["lon"])
        kind        = str(data["kind"])
        severity    = str(data.get("severity", "medium"))
        description = str(data.get("description", ""))
    except (KeyError, ValueError, TypeError):
        return jsonify({"ok": False, "error": "lat, lon, kind required"}), 400

    reporter_username = getattr(current_user, "id", "") or getattr(current_user, "username", "")
    if getattr(current_user, "role", "") == "citizen" and has_active_incident_of_kind(reporter_username, kind):
        return jsonify({
            "ok": False,
            "error": f"You already have an active {kind} unit dispatched. You can only have one active {kind} at a time."
        }), 409

    result = system.report(lat, lon, kind, severity, description)
    if result["ok"]:
        route_nodes = result.pop("_route_nodes")
        edge_times = [
            system.G[route_nodes[i]][route_nodes[i + 1]].get("travel_time", 2.0)
            for i in range(len(route_nodes) - 1)
        ]
        sim.register(result["responder"], route_nodes, result["route"], edge_times)
        h_name = result["hospital"]["name"] if result.get("hospital") else ""
        inc_id = create_incident(
            kind, severity, lat, lon,
            result["responder"],
            result["distance_m"],
            result["eta_min"],
            result.get("emergency_type", "general"),
            h_name,
            reported_by=reporter_username,
            vehicle_label=result.get("vehicle_label", "")
        )
        result["incident_id"] = inc_id
        # Immediately mark as Assigned — a responder has been chosen
        _set_status(inc_id, kind, result["responder"], "Assigned")
        # Register a dispatch leg for every unit so on_unit_arrive can
        # fire "Arrived" status when the simulator finishes the route.
        with _legs_lock:
            _dispatch_legs[result["responder"]] = {
                "incident_id":   inc_id,
                "incident_node": route_nodes[-1],
                "hospital":      result["hospital"] if kind == "ambulance" else None,
                "phase":         "to_incident",
                "kind":          kind,
                "responder":     result["responder"],
            }
        # Mark En Route immediately — unit is moving
        _set_status(inc_id, kind, result["responder"], "En Route")
    else:
        result.pop("_route_nodes", None)
    return jsonify(result)

@app.post("/api/update_hospital")
@login_required
def update_hospital_route():
    """Let the citizen reassign the hospital and update the blue route + active leg."""
    data = request.get_json(force=True, silent=True) or {}
    try:
        inc_id = int(data["incident_id"])
        h_name = str(data.get("hospital_name", ""))
    except (KeyError, ValueError, TypeError):
        return jsonify({"ok": False, "error": "incident_id required"}), 400
    update_hospital_name(inc_id, h_name)

    hosp = next((h for h in all_hospitals_state() if h["name"] == h_name), None)
    h_lat = hosp["lat"] if hosp and "lat" in hosp else data.get("lat")
    h_lon = hosp["lon"] if hosp and "lon" in hosp else data.get("lon")
    hospital_route = []

    if h_lat is not None and h_lon is not None:
        h_lat, h_lon = float(h_lat), float(h_lon)
        hosp_obj = {**(hosp or {}), "name": h_name, "lat": h_lat, "lon": h_lon}
        with _legs_lock:
            rid = data.get("responder_id")
            if not rid or rid not in _dispatch_legs:
                rid = next((k for k, v in _dispatch_legs.items()
                            if v.get("incident_id") == inc_id), None)
            leg = _dispatch_legs.get(rid) if rid else None
            if leg:
                leg["hospital"] = hosp_obj
                if leg["phase"] == "to_hospital":
                    active = sim.active_routes().get(rid)
                    start_node = active[0] if active else leg["incident_node"]
                    hn, hc, het = system.hospital_route(start_node, h_lat, h_lon)
                    sim.update_route(rid, hn, hc, het)
                    hospital_route = hc
                else:
                    _, hc, _ = system.hospital_route(leg["incident_node"], h_lat, h_lon)
                    hospital_route = hc

    return jsonify({"ok": True, "hospital_route": hospital_route})
@app.get("/api/fleet")
@role_required("dispatcher", "admin")
def fleet_list():
    return jsonify(system.state())


@app.post("/api/fleet")
@role_required("dispatcher", "admin")
def fleet_add():
    data = request.get_json(force=True, silent=True) or {}
    unit, err = system.add_unit(
        kind=str(data.get("kind", "")).strip(),
        provider=str(data.get("provider", "SERS Fleet")).strip(),
        model=str(data.get("model", "Standard Unit")).strip(),
        plate=str(data.get("plate", "KHI-0000")).strip(),
        tier=str(data.get("tier", "standard")).strip(),
        equipment=str(data.get("equipment", "")).strip(),
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "unit": unit})


@app.patch("/api/fleet/<unit_id>")
@role_required("dispatcher", "admin")
def fleet_update(unit_id):
    data = request.get_json(force=True, silent=True) or {}
    u = system.update_unit(unit_id, **data)
    if not u:
        return jsonify({"ok": False, "error": "Unit not found"}), 404
    return jsonify({"ok": True, "unit": u})


@app.delete("/api/fleet/<unit_id>")
@role_required("dispatcher", "admin")
def fleet_delete(unit_id):
    ok, err = system.remove_unit(unit_id)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True})

if __name__ == "__main__":
    print("Map source:", SOURCE)
    print("Login at http://127.0.0.1:5000/login")
    app.run(host="0.0.0.0", port=5000, debug=False)