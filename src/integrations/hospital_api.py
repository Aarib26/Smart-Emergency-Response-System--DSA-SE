"""
integrations/hospital_api.py — Live Hospital Bed & Availability Feed
STATUS: [STUB] — hospitals.py static list handles availability in the current prototype

WHAT THIS REPLACES
──────────────────
hospitals.py maintains a static in-memory list of 8 Karachi hospitals.
Availability is toggled manually by the dispatcher. This is a demonstration
mechanism — it does not reflect real bed or department status.

In a real deployment this module would poll a Hospital Information System
(HIS) or a national health data platform every 60 seconds to keep
availability accurate without dispatcher intervention.

REAL-WORLD ARCHITECTURE
────────────────────────
Hospital HIS (each facility)
    └─ exposes REST or HL7 FHIR API
         └─ HospitalAPI.get_all_availability() polls every 60 s
              └─ hospitals.py HOSPITAL_LIST availability flags updated
                   └─ /api/hospitals returns fresh status

KNOWN PAKISTANI PLATFORMS TO INTEGRATE WITH
────────────────────────────────────────────
  • NHSRC (National Health Services Regulation and Coordination)
  • EDHI Foundation coordination centre
  • Individual hospital HIS: TrakCare (Aga Khan, Indus), i.Link (others)
  • If none expose APIs: a shared Google Sheet / Airtable as a fallback

HOW TO ACTIVATE
───────────────
1.  pip install httpx

2.  Set environment variables:
        HOSPITAL_API_URL=https://api.hospital-system.pk/v1
        HOSPITAL_API_KEY=your_api_key
        HOSPITAL_POLL_INTERVAL=60      (seconds between refreshes)

3.  In app.py add a background polling thread after init_db():
        from integrations.hospital_api import HospitalAPI, start_polling
        # start_polling()    ← uncomment to activate

4.  In hospitals.py, have assign_hospital() call get_live_availability()
    before filtering, or let the polling thread update HOSPITAL_LIST in-place.
"""

import os, time, logging, threading

log = logging.getLogger(__name__)

HOSPITAL_API_URL      = os.environ.get("HOSPITAL_API_URL", "")
HOSPITAL_API_KEY      = os.environ.get("HOSPITAL_API_KEY", "")
HOSPITAL_POLL_INTERVAL = int(os.environ.get("HOSPITAL_POLL_INTERVAL", 60))


class HospitalAPI:
    """
    Fetches real-time bed availability and emergency department status
    from a connected Hospital Information System (HIS).

    All methods raise NotImplementedError when HOSPITAL_API_URL is not set.
    """

    # ── Public API ───────────────────────────────────────────────────────────

    def get_availability(self, hospital_name: str) -> dict:
        """
        Returns current availability for a single hospital.

        Returns:
            {
              "available":  bool,
              "beds":       int,     # ICU/emergency beds available
              "ed_status":  str,     # "Open" | "Diversion" | "Closed"
            }

        STUB: raises NotImplementedError when HOSPITAL_API_URL not set.
        """
        if not HOSPITAL_API_URL:
            raise NotImplementedError(
                "HOSPITAL_API_URL not configured. "
                "See integrations/hospital_api.py HOW TO ACTIVATE."
            )
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        import httpx                                              # noqa: F401
        r = httpx.get(
            f"{HOSPITAL_API_URL}/hospitals/{hospital_name}/availability",
            headers={"Authorization": f"Bearer {HOSPITAL_API_KEY}"},
            timeout=5,
        )
        r.raise_for_status()
        data = r.json()
        return {
            "available": data["beds_available"] > 0,
            "beds":      data["beds_available"],
            "ed_status": data.get("emergency_department_status", "Open"),
        }
        # ────────────────────────────────────────────────────────────────────

    def get_all_availability(self) -> list:
        """
        Returns availability for all configured hospitals in one call.

        Returns:
            [{"name": str, "available": bool, "beds": int, "ed_status": str}, ...]

        STUB: raises NotImplementedError when HOSPITAL_API_URL not set.
        """
        if not HOSPITAL_API_URL:
            raise NotImplementedError(
                "HOSPITAL_API_URL not configured. "
                "See integrations/hospital_api.py HOW TO ACTIVATE."
            )
        # ── REAL IMPLEMENTATION ──────────────────────────────────────────────
        import httpx                                              # noqa: F401
        r = httpx.get(
            f"{HOSPITAL_API_URL}/hospitals/availability",
            headers={"Authorization": f"Bearer {HOSPITAL_API_KEY}"},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()["hospitals"]
        # ────────────────────────────────────────────────────────────────────


def start_polling(hospital_list: list):
    """
    Starts a background thread that refreshes hospital availability every
    HOSPITAL_POLL_INTERVAL seconds by updating HOSPITAL_LIST in-place.

    Pass the same list object that hospitals.py uses so changes are
    immediately visible to assign_hospital() without a restart.

    STUB: logs a warning and returns immediately if HOSPITAL_API_URL not set.
    """
    if not HOSPITAL_API_URL:
        log.warning(
            "[HospitalAPI] HOSPITAL_API_URL not set — availability is managed "
            "manually by the dispatcher. See integrations/hospital_api.py."
        )
        return

    api = HospitalAPI()

    def _poll():
        while True:
            try:
                fresh = api.get_all_availability()
                name_map = {h["name"]: h for h in fresh}
                for hospital in hospital_list:
                    if hospital["name"] in name_map:
                        hospital["available"] = name_map[hospital["name"]]["available"]
                        hospital["beds"]      = name_map[hospital["name"]]["beds"]
                log.debug("[HospitalAPI] Availability refreshed for %d hospitals.", len(fresh))
            except Exception as exc:
                log.error("[HospitalAPI] Poll failed: %s — retrying in %ds.", exc, HOSPITAL_POLL_INTERVAL)
            time.sleep(HOSPITAL_POLL_INTERVAL)

    t = threading.Thread(target=_poll, daemon=True, name="hospital-api-poll")
    t.start()
    log.info("[HospitalAPI] Polling hospital availability every %ds.", HOSPITAL_POLL_INTERVAL)
