"""
integrations/ — External System Connection Layer

Each module in this package is a ready-to-activate stub for a real-world
service that SERS would connect to in a production deployment.

STATUS KEY
  [STUB]   Written and documented — requires credentials/infra to activate
  [ACTIVE] Running in the current deployment

Module              Status    Replaces / Augments
──────────────────  ────────  ───────────────────────────────────────────────
gps_feed.py         [STUB]    simulator.py — real GPS tracker positions
hospital_api.py     [STUB]    hospitals.py static list — live bed availability
sms_gateway.py      [STUB]    browser toasts — SMS alerts to citizen phones
websocket_notifier  [STUB]    /api/notifications polling — push delivery
emergency_dispatch  [STUB]    standalone prototype — 1122/Edhi CAD link

Activation: set the required environment variables listed in each module's
HOW TO ACTIVATE section and change the one import line in app.py as shown.
"""
