"""
integrations/emergency_dispatch.py — Official Emergency CAD System Link
STATUS: [STUB] — SERS operates as a standalone coordination system

WHAT THIS ADDS
──────────────
In a full deployment SERS would operate alongside official emergency
control rooms (Rescue 1122, Edhi Foundation, Police 15) rather than
replacing them. This module provides bidirectional integration:

  OUTBOUND: SERS forwards every new incident to the official CAD system
            so control room operators have visibility.

  INBOUND:  The CAD system sends back unit status updates which SERS
            then reflects on the dispatcher dashboard.

REAL-WORLD ARCHITECTURE
────────────────────────
Citizen submits report → SERS dispatches → EmergencyDispatch.forward_incident()
    └─ POST to CAD API → CAD assigns official unit → CAD sends status webhook
         └─ /api/cad/webhook (new route) → update_status() → notifications

KNOWN INTEGRATION POINTS
────────────────────────
  • Rescue 1122 Punjab CAD — contact Punjab Emergency Service IT Department
  • Sindh Emergency Service (Edhi / Chhipa) — no public API; direct integration
    requires MoU and VPN access to their control room network
  • NADRA Verisys API — for citizen identity verification at report time
  • Pakistan Post GIS API — for address-to-coordinate resolution

HOW TO ACTIVATE
───────────────
1.  pip install httpx

2.  Set environment variables:
        CAD_API_URL=https://cad.rescue1122.gov.pk/api/v1
        CAD_API_KEY=your_api_key
        CAD_WEBHOOK_SECRET=your_webhook_signing_secret

3.  Add a webhook route to app.py to receive inbound status updates:
        @app.post("/api/cad/webhook")
        def cad_webhook():
            from integrations.emergency_dispatch import EmergencyDispatch
            return EmergencyDispatch().receive_webhook(request)

4.  In the /api/report endpoint, after create_incident(), add:
        # from integrations.emergency_dispatch import EmergencyDispatch
        # EmergencyDispatch().forward_incident(inc_id, kind, lat, lon,
        #                                      severity, description)
        # ↑ uncomment to activate
"""

import os, hashlib, hmac, logging

log = logging.getLogger(__name__)

CAD_API_URL          = os.environ.get("CAD_API_URL",          "")
CAD_API_KEY          = os.environ.get("CAD_API_KEY",          "")
CAD_WEBHOOK_SECRET   = os.environ.get("CAD_WEBHOOK_SECRET",   "")


class EmergencyDispatch:
    """
    Bidirectional integration with an official emergency CAD system.
    Forwards SERS incidents outbound and receives status updates inbound
    via signed webhook.
    """

    # ── Outbound ─────────────────────────────────────────────────────────────

    def forward_incident(self, incident_id: int, kind: str,
                          lat: float, lon: float,
                          severity: str, description: str) -> str | None:
        """
        Forwards a SERS incident to the official CAD system.

        Returns:
            The CAD system's own incident reference string, or None if
            the integration is not configured.

        STUB: logs and returns None when CAD_API_URL not set.
        """
        if not CAD_API_URL:
            log.info(
                "[CAD STUB] Would forward incident #%d (%s/%s) to control room.",
                incident_id, kind, severity
            )
            return None

        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        import httpx                                              # noqa: F401
        r = httpx.post(
            f"{CAD_API_URL}/incidents",
            json={
                "source":       "SERS",
                "source_id":    str(incident_id),
                "type":         kind,
                "severity":     severity,
                "lat":          lat,
                "lon":          lon,
                "description":  description,
            },
            headers={"Authorization": f"Bearer {CAD_API_KEY}"},
            timeout=8,
        )
        r.raise_for_status()
        cad_ref = r.json().get("cad_incident_id")
        log.info("[CAD] Incident #%d forwarded → CAD ref %s", incident_id, cad_ref)
        return cad_ref
        # ────────────────────────────────────────────────────────────────────

    # ── Inbound webhook ──────────────────────────────────────────────────────

    def receive_webhook(self, flask_request) -> dict:
        """
        Handles an inbound status update from the CAD system.

        Expected by Flask route:
            @app.post("/api/cad/webhook")
            def cad_webhook():
                return EmergencyDispatch().receive_webhook(request)

        Verifies the HMAC signature on the request, then calls update_status()
        to advance the SERS incident to the status the CAD system reported.

        STUB: returns 501 when CAD_WEBHOOK_SECRET not set.
        """
        if not CAD_WEBHOOK_SECRET:
            log.warning("[CAD] Webhook received but CAD_WEBHOOK_SECRET not set — ignoring.")
            return {"ok": False, "error": "Webhook not configured"}, 501

        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        sig_header = flask_request.headers.get("X-CAD-Signature", "")
        body       = flask_request.get_data()
        expected   = hmac.new(
            CAD_WEBHOOK_SECRET.encode(), body, hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(sig_header, expected):
            log.warning("[CAD] Webhook signature mismatch — rejected.")
            return {"ok": False, "error": "Invalid signature"}, 403

        data        = flask_request.get_json(force=True)
        source_id   = int(data["source_id"])     # SERS incident ID
        new_status  = str(data["status"])         # CAD status string

        # Map CAD status strings to SERS lifecycle states
        status_map = {
            "DISPATCHED":   "Assigned",
            "EN_ROUTE":     "En Route",
            "ON_SCENE":     "Arrived",
            "CLEARED":      "Resolved",
        }
        sers_status = status_map.get(new_status.upper())
        if sers_status:
            from db import update_status, create_notification
            update_status(source_id, sers_status)
            create_notification(source_id, data.get("kind",""), data.get("unit","CAD"), sers_status)
            log.info("[CAD] Incident #%d → %s (from CAD: %s)", source_id, sers_status, new_status)

        return {"ok": True}, 200
        # ────────────────────────────────────────────────────────────────────
