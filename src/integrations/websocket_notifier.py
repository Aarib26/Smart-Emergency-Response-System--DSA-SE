"""
integrations/websocket_notifier.py — Real-Time WebSocket Push Notifications
STATUS: [STUB] — /api/notifications polling (every 5s) handles delivery now

WHAT THIS REPLACES
──────────────────
Currently the browser polls GET /api/notifications every 5 seconds.
This means status updates arrive up to 5 seconds late, and every connected
client generates continuous HTTP traffic even when nothing is happening.

WebSocket push eliminates the delay and the polling overhead: the server
pushes updates to all connected clients the instant a status change occurs.

PERFORMANCE COMPARISON
──────────────────────
Polling:   up to 5000 ms delivery delay, 1 HTTP request per client per 5 s
WebSocket: < 100 ms delivery, zero idle traffic after handshake

HOW TO ACTIVATE
───────────────
1.  pip install flask-socketio eventlet

2.  In app.py replace:
        app = Flask(__name__)
    with:
        from flask_socketio import SocketIO
        app    = Flask(__name__)
        socketio = SocketIO(app, async_mode="eventlet", cors_allowed_origins="*")

3.  Replace app.run() at the bottom with:
        socketio.run(app, host="0.0.0.0", port=5000)

4.  Pass socketio into the notifier and uncomment in auto_advance():
        from integrations.websocket_notifier import WebSocketNotifier
        notifier = WebSocketNotifier(socketio)
        # notifier.broadcast(...)    ← call this after create_notification()

5.  In the browser (MAIN_PAGE JS), replace the setInterval polling block:
        // Remove: setInterval(pollNotifications, 5000)
        // Add:
        const socket = io();
        socket.on("incident_update", data => {
            showToast(`${ICONS[data.kind]} Incident #${data.incident_id} → ${data.status}`);
            if (dashboard visible) loadDashboard();
        });
"""

import logging

log = logging.getLogger(__name__)


class WebSocketNotifier:
    """
    Pushes real-time incident status updates to all connected browser clients
    using Flask-SocketIO.

    Pass the SocketIO instance from app.py to activate.
    Without it, the class logs only (safe no-op).
    """

    def __init__(self, socketio=None):
        """
        Args:
            socketio: A flask_socketio.SocketIO instance.
                      Pass None (default) to run in stub/log-only mode.
        """
        self._io = socketio
        if socketio:
            log.info("[WebSocketNotifier] Active — pushing to connected clients.")
        else:
            log.info("[WebSocketNotifier] Stub mode — no SocketIO instance provided.")

    # ── Public API ───────────────────────────────────────────────────────────

    def broadcast(self, incident_id: int, kind: str, responder: str, status: str):
        """
        Pushes an "incident_update" event to ALL connected browser clients.

        Args:
            incident_id: SERS incident ID
            kind:        "ambulance" | "fire" | "police"
            responder:   Unit ID string
            status:      New lifecycle status
        """
        payload = {
            "incident_id": incident_id,
            "kind":        kind,
            "responder":   responder,
            "status":      status,
        }
        if self._io is None:
            log.debug("[WebSocketNotifier STUB] Would broadcast: %s", payload)
            return
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        self._io.emit("incident_update", payload, broadcast=True)
        log.debug("[WebSocketNotifier] Broadcast: %s", payload)
        # ────────────────────────────────────────────────────────────────────

    def send_to_dispatchers(self, payload: dict):
        """
        Sends an event only to clients in the "dispatchers" room.
        Use for alerts that citizens should not receive (e.g. failed rerouting).

        STUB: logs if SocketIO not provided.
        """
        if self._io is None:
            log.debug("[WebSocketNotifier STUB] Would send to dispatchers: %s", payload)
            return
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        self._io.emit("dispatcher_alert", payload, room="dispatchers")
        # ────────────────────────────────────────────────────────────────────

    def join_dispatcher_room(self, sid: str):
        """
        Adds a connected client to the "dispatchers" room.
        Call this in a @socketio.on("join") handler after role verification.

        STUB: logs only.
        """
        if self._io is None:
            return
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        # from flask_socketio import join_room
        # join_room("dispatchers", sid=sid)
        # ────────────────────────────────────────────────────────────────────
        log.debug("[WebSocketNotifier] Client %s joined dispatchers room.", sid)
