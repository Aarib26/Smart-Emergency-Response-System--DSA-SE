"""
integrations/gps_feed.py — Live Vehicle GPS Position Feed
STATUS: [STUB] — simulator.py handles positions in the current prototype

WHAT THIS REPLACES
──────────────────
simulator.py animates units moving node-by-node along the calculated route
at a fixed speed. This is a demonstration mechanism only.

In a real deployment each emergency vehicle carries a GPS tracker that
broadcasts its coordinates continuously. This module connects SERS to that
feed so the map shows actual vehicle positions instead of simulated ones.

REAL-WORLD ARCHITECTURE
────────────────────────
Vehicle GPS tracker
    └─ publishes lat/lon every 2–5 s via MQTT or HTTP
         └─ MQTT broker (Mosquitto / AWS IoT / Azure IoT Hub)
              └─ GPSFeed.start() subscribes here
                   └─ calls sim.update_position(vehicle_id, lat, lon)
                        └─ /api/positions returns real coordinates

HOW TO ACTIVATE
───────────────
1.  pip install paho-mqtt

2.  Set environment variables:
        GPS_BROKER_HOST=mqtt.yourgpsprovider.com
        GPS_BROKER_PORT=8883
        GPS_TOPIC=sers/vehicles/+/position    (+ = any vehicle ID)
        GPS_API_KEY=your_api_key

3.  In app.py, below the simulator thread line, add:
        from integrations.gps_feed import GPSFeed
        gps = GPSFeed()
        # gps.start(callback=sim.update_position)   ← uncomment to activate

4.  Implement sim.update_position(vehicle_id, lat, lon) in simulator.py
    to accept external position updates instead of computing them.

MQTT MESSAGE FORMAT (expected)
──────────────────────────────
Topic:   sers/vehicles/AMB-1/position
Payload: {"vehicle_id": "AMB-1", "lat": 24.8300, "lon": 67.1300, "speed_kmh": 60}
"""

import os, json, logging

log = logging.getLogger(__name__)

GPS_BROKER_HOST = os.environ.get("GPS_BROKER_HOST", "")
GPS_BROKER_PORT = int(os.environ.get("GPS_BROKER_PORT", 8883))
GPS_TOPIC       = os.environ.get("GPS_TOPIC", "sers/vehicles/+/position")
GPS_API_KEY     = os.environ.get("GPS_API_KEY", "")


class GPSFeed:
    """
    Subscribes to an MQTT broker and fires a callback for every vehicle
    position update received.

    Instantiate and call .start(callback) to activate.
    callback signature: (vehicle_id: str, lat: float, lon: float) -> None
    """

    def __init__(self):
        self._client  = None
        self._running = False

    # ── Public API ───────────────────────────────────────────────────────────

    def start(self, callback):
        """
        Opens the MQTT connection and begins delivering position updates.
        Runs the MQTT loop in a background thread — non-blocking.

        STUB: logs a warning and raises NotImplementedError.
        Set GPS_BROKER_HOST to activate.
        """
        if not GPS_BROKER_HOST:
            log.warning(
                "[GPSFeed] GPS_BROKER_HOST not set — using simulator.py instead. "
                "See integrations/gps_feed.py HOW TO ACTIVATE."
            )
            raise NotImplementedError("GPS_BROKER_HOST not configured.")

        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        import paho.mqtt.client as mqtt                           # noqa: F401

        def on_connect(client, userdata, flags, rc):
            log.info("[GPSFeed] Connected to broker %s (rc=%s)", GPS_BROKER_HOST, rc)
            client.subscribe(GPS_TOPIC)

        def on_message(client, userdata, msg):
            self._handle(msg, callback)

        self._client = mqtt.Client()
        if GPS_API_KEY:
            self._client.username_pw_set("sers", GPS_API_KEY)
        self._client.on_connect = on_connect
        self._client.on_message = on_message
        self._client.connect(GPS_BROKER_HOST, GPS_BROKER_PORT, keepalive=60)
        self._client.loop_start()          # background thread
        self._running = True
        log.info("[GPSFeed] Listening for vehicle positions on %s", GPS_TOPIC)
        # ────────────────────────────────────────────────────────────────────

    def stop(self):
        """Disconnects from the broker cleanly."""
        if self._client and self._running:
            self._client.loop_stop()
            self._client.disconnect()
            self._running = False
            log.info("[GPSFeed] Disconnected.")

    # ── Internal ─────────────────────────────────────────────────────────────

    def _handle(self, msg, callback):
        try:
            data = json.loads(msg.payload.decode())
            callback(
                str(data["vehicle_id"]),
                float(data["lat"]),
                float(data["lon"])
            )
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            log.error("[GPSFeed] Bad message on %s: %s — %s", msg.topic, msg.payload, exc)
