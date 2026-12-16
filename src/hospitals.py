"""
hospitals.py — Real Karachi/Korangi hospital data, keyword matching,
               runtime availability toggling, and multi-option chooser.
"""
import copy
import re

_HOSPITAL_DEFAULTS = [
    {"name":"Indus Hospital (Korangi Campus)",
     "address":"Plot C-76, Sector 31/5, Korangi Crossing, Karachi",
     "lat":24.8338,"lon":67.1272,
     "capabilities":["general","cardiac","pediatric","trauma",
                     "maternity","burns","stroke","oncology"],
     "beds":1350,"free":True,"emoji":"🏥"},
    {"name":"Chiniot General Hospital",
     "address":"Korangi Township, Karachi",
     "lat":24.8200,"lon":67.1400,
     "capabilities":["general"],"beds":100,"free":False,"emoji":"🏥"},
    {"name":"Korangi Landhi Medical Centre",
     "address":"Sector E-35, Main Road, Korangi-5, Karachi",
     "lat":24.8100,"lon":67.1500,
     "capabilities":["general"],"beds":50,"free":False,"emoji":"🏥"},
    {"name":"NICVD",
     "address":"Rafiqui Shaheed Road, Karachi",
     "lat":24.8697,"lon":67.0218,
     "capabilities":["cardiac"],"beds":750,"free":False,"emoji":"❤️"},
    {"name":"Tabba Heart Institute",
     "address":"Stadium Road, Karachi",
     "lat":24.8954,"lon":67.0578,
     "capabilities":["cardiac"],"beds":150,"free":False,"emoji":"❤️"},
    {"name":"Liaquat National Hospital",
     "address":"Stadium Road, Karachi",
     "lat":24.8966,"lon":67.0579,
     "capabilities":["general","trauma","cardiac","stroke","poisoning"],
     "beds":700,"free":False,"emoji":"🏥"},
    {"name":"Civil Hospital Karachi",
     "address":"M.A. Jinnah Road, Karachi",
     "lat":24.8608,"lon":67.0104,
     "capabilities":["general","burns","trauma","renal","poisoning"],
     "beds":1900,"free":True,"emoji":"🏥"},
    {"name":"JPMC",
     "address":"Rafiqui Shaheed Road, Karachi",
     "lat":24.8640,"lon":67.0157,
     "capabilities":["general","trauma","burns","poisoning"],
     "beds":900,"free":True,"emoji":"🏥"},
]

# Runtime state — dispatcher can mark hospitals full/available.
# Resets on app restart (Cycle 5 adds persistence).
HOSPITALS = [dict(h, available=True) for h in _HOSPITAL_DEFAULTS]

EMERGENCY_KEYWORDS = {
    "cardiac":   ["chest pain","heart attack","cardiac arrest","palpitation",
                  "angina","heart failure","shortness of breath","myocardial","ecg"],
    "trauma":    ["accident","fracture","broken bone","bleeding","gunshot",
                  "stabbing","head injury","crush","fall","collision","road accident","wound"],
    "burns":     ["burn","fire","scalding","chemical burn","explosion","smoke inhalation"],
    "maternity": ["labor","delivery","pregnant","contractions","water broke",
                  "miscarriage","prenatal","giving birth"],
    "pediatric": ["child","infant","baby","newborn","toddler","kid","paediatric"],
    "stroke":    ["stroke","paralysis","facial droop","sudden weakness",
                  "slurred speech","unconscious","unresponsive","seizure"],
    "poisoning": ["poisoning","overdose","toxic","swallowed","ingested","carbon monoxide"],
    "renal":     ["kidney failure","dialysis","renal failure","urinary"],
}

# Human-readable labels for emergency types shown in the chooser
EMERGENCY_LABELS = {
    "cardiac":   "🫀 Cardiac",
    "trauma":    "🩹 Trauma",
    "burns":     "🔥 Burns",
    "maternity": "🤰 Maternity",
    "pediatric": "👶 Pediatric",
    "stroke":    "🧠 Stroke / Neuro",
    "poisoning": "☠️ Poisoning",
    "renal":     "🫘 Renal",
    "general":   "🏥 General",
}


def classify_emergency(description: str) -> str:
    if not description:
        return "general"
    desc = description.lower()
    for etype, kws in EMERGENCY_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(kw)}s?\b", desc) for kw in kws):
            return etype
    return "general"


def required_ambulance_tier(severity: str, emergency_type: str) -> str:
    """Determine equipment readiness needed for an ambulance call.
    - 'icu_als': critical severity or high-acuity specialist emergencies (cardiac/trauma/burns/stroke)
    - 'bls_or_any': standard/lower-acuity calls that any ready ambulance can take
    """
    sev = (severity or "medium").lower()
    high_acuity_types = {"cardiac", "trauma", "burns", "stroke", "maternity", "poisoning"}
    if sev == "critical" or (sev == "high" and emergency_type in high_acuity_types):
        return "icu_als"
    return "bls_or_any"

def assign_hospital(haversine_fn, lat: float, lon: float,
                    emergency_type: str) -> dict | None:
    """Nearest available hospital with the required capability (auto-assign)."""
    eligible = [h for h in HOSPITALS
                if h["available"] and emergency_type in h["capabilities"]]
    if not eligible:
        eligible = [h for h in HOSPITALS if h["available"]]
    if not eligible:
        return None
    best = min(eligible,
               key=lambda h: haversine_fn(lat, lon, h["lat"], h["lon"]))
    dist = haversine_fn(lat, lon, best["lat"], best["lon"])
    return {**best, "distance_to_hospital_m": round(dist)}


def get_hospital_options(haversine_fn, lat: float, lon: float,
                         emergency_type: str, n: int = 4) -> list:
    """Return up to n hospital options ranked by relevance + proximity.

    Priority order:
      1. Specialist hospitals that match emergency_type, sorted by distance.
      2. Nearest available hospitals regardless of specialty (fill up to n).

    Each entry is the hospital dict plus:
      - distance_to_hospital_m (int)
      - is_specialist (bool)
      - emergency_label (str, human-readable type label)
    """
    label = EMERGENCY_LABELS.get(emergency_type, "🏥 General")
    result = []
    seen   = set()

    # ── Specialist options first ──────────────────────────────────────────────
    if emergency_type != "general":
        specialists = [h for h in HOSPITALS
                       if h["available"] and emergency_type in h["capabilities"]]
        specialists.sort(key=lambda h: haversine_fn(lat, lon, h["lat"], h["lon"]))
        for h in specialists[:2]:
            dist = haversine_fn(lat, lon, h["lat"], h["lon"])
            result.append({
                **h,
                "distance_to_hospital_m": round(dist),
                "is_specialist":          True,
                "emergency_label":        label,
            })
            seen.add(h["name"])

    # ── Fill remaining slots with nearest available ───────────────────────────
    nearest = sorted(
        [h for h in HOSPITALS if h["available"]],
        key=lambda h: haversine_fn(lat, lon, h["lat"], h["lon"])
    )
    for h in nearest:
        if len(result) >= n:
            break
        if h["name"] in seen:
            continue
        dist = haversine_fn(lat, lon, h["lat"], h["lon"])
        result.append({
            **h,
            "distance_to_hospital_m": round(dist),
            "is_specialist":          False,
            "emergency_label":        label,
        })
        seen.add(h["name"])

    return result


def toggle_availability(name: str) -> dict | None:
    """Flip a hospital's available flag. Returns updated hospital or None."""
    for h in HOSPITALS:
        if h["name"] == name:
            h["available"] = not h["available"]
            return h
    return None


def all_hospitals_state() -> list:
    """Return full hospital list with current availability."""
    return copy.deepcopy(HOSPITALS)
