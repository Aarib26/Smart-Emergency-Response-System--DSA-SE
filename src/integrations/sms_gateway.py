"""
integrations/sms_gateway.py — SMS Citizen Notification Gateway
STATUS: [STUB] — browser toasts handle notifications in the current prototype

WHAT THIS ADDS
──────────────
Currently notifications appear as browser toasts only — the citizen must
have the SERS tab open to see them. This module sends an SMS to the
citizen's registered phone number whenever their incident status changes,
so they receive updates even after closing the browser.

REAL-WORLD ARCHITECTURE
────────────────────────
auto_advance() advances incident status
    └─ create_notification() records the event
         └─ SMSGateway().send() fires an SMS to citizen's number
              └─ SMS delivered to citizen's phone within seconds

PAKISTANI SMS PROVIDERS
────────────────────────
  • Jazz Business SMS API  — https://businessapi.jazz.com.pk
  • Telenor Business       — https://tps.telenor.com.pk
  • Zong Bulk SMS          — https://portal.zong.com.pk
  • Twilio (international) — https://www.twilio.com  (supports PK numbers)

HOW TO ACTIVATE
───────────────
1.  pip install twilio         (or use httpx for a local aggregator)

2.  Set environment variables:
        SMS_PROVIDER=twilio          (or jazz / telenor / zong)
        SMS_ACCOUNT_SID=your_sid     (Twilio) or SMS_API_KEY (others)
        SMS_AUTH_TOKEN=your_token
        SMS_FROM_NUMBER=+923001234567

3.  Add phone_number to the report form (new field in the modal) and
    pass it through to create_incident().

4.  In auto_advance() in app.py, below create_notification(), add:
        # from integrations.sms_gateway import SMSGateway
        # SMSGateway().send(inc["phone_number"], inc["id"], nxt, inc["responder"])
        # ↑ uncomment to activate
"""

import os, logging

log = logging.getLogger(__name__)

SMS_PROVIDER    = os.environ.get("SMS_PROVIDER",    "twilio")
SMS_ACCOUNT_SID = os.environ.get("SMS_ACCOUNT_SID", "")
SMS_AUTH_TOKEN  = os.environ.get("SMS_AUTH_TOKEN",  "")
SMS_FROM_NUMBER = os.environ.get("SMS_FROM_NUMBER", "")
SMS_API_KEY     = os.environ.get("SMS_API_KEY",     "")
SMS_API_URL     = os.environ.get("SMS_API_URL",     "")


class SMSGateway:
    """
    Sends a status-change SMS to the citizen who filed the incident.
    Supports Twilio and generic HTTP POST providers (Jazz, Telenor, Zong).
    """

    # ── Public API ───────────────────────────────────────────────────────────

    def send(self, to_number: str, incident_id: int, status: str, responder: str):
        """
        Sends a status update SMS to the citizen.

        Args:
            to_number:   Citizen's phone in E.164 format, e.g. "+923001234567"
            incident_id: SERS incident ID
            status:      New status (En Route / Arrived / Resolved)
            responder:   Unit ID string (e.g. "AMB-1")

        STUB: logs only when credentials are not set.
        """
        message = self._build_message(incident_id, status, responder)

        if not to_number:
            log.debug("[SMS STUB] No phone number on record — skipping.")
            return

        if not SMS_ACCOUNT_SID and not SMS_API_KEY:
            log.info("[SMS STUB] Would send to %s: %s", to_number, message)
            return

        if SMS_PROVIDER == "twilio":
            self._send_twilio(to_number, message)
        else:
            self._send_http(to_number, message)

    # ── Providers ────────────────────────────────────────────────────────────

    def _send_twilio(self, to_number: str, message: str):
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        from twilio.rest import Client                            # noqa: F401
        client = Client(SMS_ACCOUNT_SID, SMS_AUTH_TOKEN)
        msg = client.messages.create(
            to=to_number,
            from_=SMS_FROM_NUMBER,
            body=message,
        )
        log.info("[SMSGateway] Twilio sent SID=%s to %s", msg.sid, to_number)
        # ────────────────────────────────────────────────────────────────────

    def _send_http(self, to_number: str, message: str):
        # ── REAL IMPLEMENTATION (Jazz / Telenor / Zong aggregator) ───────────
        import httpx                                              # noqa: F401
        r = httpx.post(
            SMS_API_URL,
            json={"to": to_number, "message": message, "api_key": SMS_API_KEY},
            timeout=10,
        )
        r.raise_for_status()
        log.info("[SMSGateway] HTTP SMS sent to %s via %s", to_number, SMS_API_URL)
        # ────────────────────────────────────────────────────────────────────

    # ── Helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _build_message(incident_id: int, status: str, responder: str) -> str:
        status_text = {
            "Assigned":  f"{responder} has been assigned to your emergency.",
            "En Route":  f"{responder} is on the way. Clear a path if possible.",
            "Arrived":   f"{responder} has arrived at your location.",
            "Resolved":  "Your emergency has been marked resolved. Stay safe.",
        }.get(status, f"Status updated to: {status}.")

        return (
            f"SERS Emergency #{incident_id}: {status_text} "
            f"Real emergencies: 1122 (Rescue) | 115 (Edhi)"
        )
