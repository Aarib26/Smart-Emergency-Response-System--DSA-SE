"""Smart Emergency & Routing System — core (Cycle 5).

Bugs fixed vs Cycle 4
---------------------
Bug 1 — Geometry parsing: osm_graph() called geom.coords on the value from
  data.get('geometry'), but when the graph is loaded from the .graphml cache
  that value is a WKT string ("LINESTRING (lon lat, ...)"), not a Shapely
  object.  The AttributeError was silently swallowed by the broad
  `except Exception` clause, so ALL edges fell back to straight 2-node lines
  and polyline snapping gave no benefit over the old midpoint heuristic.
  Fix: parse WKT strings directly with _parse_wkt_linestring(); accept Shapely
  objects too so fresh downloads (before caching) still work.

Bug 2 — Repeated clicks wander away: _nearest_edge() used to SKIP blocked
  edges, so a second click at the same map point found the next-nearest edge
  — often a side street or the roundabout further along.
  Fix: _nearest_edge() no longer skips blocked edges.  block_road() already
  handles the "already blocked" case correctly (returns existing block_id).

Bug 3 — MultiDiGraph parallel edge overwrite: osm_graph() iterated
  mg.edges(data=True) without keys=True, so the second of any parallel pair
  silently overwrote the first in the new DiGraph.
  Fix: iterate with keys=True and de-duplicate by keeping the edge with the
  shorter travel time, matching the original intent.

Everything else (rerouting, unblock_last, unblock_all, unblock_by_id,
all_blocks, hospital_route, report, test suite) is unchanged.
"""
import math, os, random, datetime
import networkx as nx

from hospitals import (classify_emergency, assign_hospital,
                       get_hospital_options, required_ambulance_tier)
from db_router import (get_fleet_units, add_fleet_unit,
                       update_fleet_unit, delete_fleet_unit)

_FLEET_CATALOG = {
    "ambulance": [
        {
            "provider":  "Rescue 1122",
            "model":     "Toyota HiAce",
            "plate":     "KHI-1122",
            "tier":      "icu_als",
            "equipment": "ICU Ventilator, Cardiac Monitor, Defibrillator",
            "condition": "Ready",
        },
        {
            "provider":  "Edhi Foundation",
            "model":     "Suzuki Every",
            "plate":     "KHI-1151",
            "tier":      "bls",
            "equipment": "Stretcher, First Aid, Oxygen Cylinder",
            "condition": "Ready",
        },
        {
            "provider":  "Aman Health",
            "model":     "Toyota HiAce",
            "plate":     "KHI-8840",
            "tier":      "icu_als",
            "equipment": "ALS Trauma Kit, ECG, Infusion Pumps",
            "condition": "Ready",
        },
        {
            "provider":  "Chhipa Welfare",
            "model":     "Suzuki Every",
            "plate":     "KHI-4492",
            "tier":      "bls",
            "equipment": "Basic Trauma Bag, Oxygen, Spine Board",
            "condition": "Ready",
        },
    ],
    "fire": [
        {
            "provider":  "KMC Fire Brigade",
            "model":     "Hino FM Fire Tender",
            "plate":     "KHI-FR01",
            "tier":      "heavy_foam",
            "equipment": "3,000L Water Tank, Foam Cannon, Ladder",
            "condition": "Ready",
        },
        {
            "provider":  "Rescue 1122 Fire",
            "model":     "Isuzu Fire Rescue Truck",
            "plate":     "KHI-FR02",
            "tier":      "rescue_hazmat",
            "equipment": "Hydraulic Cutters, Breathing Apparatus",
            "condition": "Ready",
        },
    ],
    "police": [
        {
            "provider":  "Sindh Police Madadgar 15",
            "model":     "Toyota Hilux Vigo",
            "plate":     "SP-1501",
            "tier":      "patrol_rapid",
            "equipment": "Two-Way Radio, First Aid, Crowd/Scene Kit",
            "condition": "Ready",
        },
        {
            "provider":  "Sindh Police Highway Patrol",
            "model":     "Suzuki Vitara / Patrol Unit",
            "plate":     "SP-1502",
            "tier":      "patrol_traffic",
            "equipment": "Siren/Beacon, Traffic Control, Bodycam",
            "condition": "Ready",
        },
    ],
}

CENTER        = (24.8300, 67.1300)
CACHE_FILE    = "korangi.graphml"
MAX_SNAP_M    = 1500   # incident report: reject if farther than this
MAX_BLOCK_SNAP_M = 300 # road block: reject click if no road within 300 m
KINDS         = ("ambulance", "fire", "police")
STATUS_FLOW   = ["Reported", "Assigned", "En Route", "Arrived", "Resolved"]
SEVERITIES    = {"critical": 4, "high": 3, "medium": 2, "low": 1}

SPEED_BY_TYPE = {
    "motorway": 100, "motorway_link": 80,
    "trunk": 80,     "trunk_link":    60,
    "primary": 60,   "primary_link":  50,
    "secondary": 50, "secondary_link":40,
    "tertiary": 40,  "tertiary_link": 30,
    "residential": 30, "living_street": 15,
    "service": 20,   "unclassified":  30, "road": 30,
}
DEFAULT_SPEED = 30

TRAFFIC_PROFILE = [
    ((7,  10), 2.0,  "Heavy",    "#e74c3c"),
    ((10, 16), 1.0,  "Normal",   "#27ae60"),
    ((16, 20), 1.8,  "Heavy",    "#e74c3c"),
    ((20, 24), 1.15, "Moderate", "#e67e22"),
    ((0,   7), 0.85, "Clear",    "#2980b9"),
]


def traffic_factor():
    h = datetime.datetime.now().hour
    for (s, e), factor, _, _ in TRAFFIC_PROFILE:
        if s <= h < e:
            return factor
    return 1.0


def traffic_info():
    h = datetime.datetime.now().hour
    for (s, e), factor, label, color in TRAFFIC_PROFILE:
        if s <= h < e:
            return {"factor": factor, "label": label, "color": color}
    return {"factor": 1.0, "label": "Normal", "color": "#27ae60"}


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2 +
         math.cos(p1) * math.cos(p2) *
         math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def _travel_time(length_m, speed_kmh):
    return (length_m / 1000.0) / speed_kmh * 3600.0


def _parse_wkt_linestring(wkt):
    """Parse a WKT LINESTRING into [(lat, lon), ...].

    Handles the string stored by osmnx in .graphml files:
      'LINESTRING (lon1 lat1, lon2 lat2, ...)'
    Note: WKT stores coordinates as (longitude latitude), so we swap.
    Returns None if parsing fails.
    """
    try:
        s = wkt.strip()
        if not s.upper().startswith("LINESTRING"):
            return None
        inner = s[s.index("(") + 1 : s.rindex(")")]
        pts = []
        for pair in inner.split(","):
            parts = pair.strip().split()
            if len(parts) >= 2:
                lon, lat = float(parts[0]), float(parts[1])
                pts.append((lat, lon))
        return pts if len(pts) >= 2 else None
    except Exception:
        return None


def _extract_waypoints(geom_value, node_u_lat, node_u_lon,
                        node_v_lat, node_v_lon):
    """Return [(lat, lon), ...] from whatever osmnx stored as 'geometry'.

    osmnx stores geometry in two different forms depending on how the graph
    was loaded:
    - Fresh download / ox.graph_from_*: a Shapely LineString object whose
      .coords attribute yields (lon, lat) tuples.
    - Loaded from .graphml cache: a plain string in WKT format,
      e.g. 'LINESTRING (67.1234 24.8765, ...)'.

    Falls back to the two endpoint nodes when neither form is usable.
    """
    if geom_value is None:
        return [(node_u_lat, node_u_lon), (node_v_lat, node_v_lon)]

    # Try Shapely LineString (fresh download)
    if hasattr(geom_value, "coords"):
        try:
            pts = [(lat, lon) for lon, lat in geom_value.coords]
            if len(pts) >= 2:
                return pts
        except Exception:
            pass

    # Try WKT string (loaded from .graphml cache)
    if isinstance(geom_value, str):
        pts = _parse_wkt_linestring(geom_value)
        if pts:
            return pts

    return [(node_u_lat, node_u_lon), (node_v_lat, node_v_lon)]


def _point_to_segment_dist_m(plat, plon, alat, alon, blat, blon):
    """Minimum distance (metres) from point P to segment A→B.

    Uses a flat-Earth approximation in metre-space; accurate to within
    ~0.1 % for segments under 10 km, which is fine for road snapping.
    """
    R = 6_371_000.0
    cos_lat = math.cos(math.radians((alat + blat) / 2))

    bx = math.radians(blon - alon) * R * cos_lat
    by = math.radians(blat - alat) * R
    px = math.radians(plon - alon) * R * cos_lat
    py = math.radians(plat - alat) * R

    seg_len_sq = bx * bx + by * by
    if seg_len_sq == 0.0:
        return haversine_m(plat, plon, alat, alon)

    t = max(0.0, min(1.0, (px * bx + py * by) / seg_len_sq))
    return math.hypot(px - t * bx, py - t * by)


def _edge_polyline(G, u, v):
    """Return the waypoints of edge (u, v) as [(lat, lon), ...].

    Reads from the 'waypoints' attribute set by osm_graph().
    Falls back to the two endpoint nodes for synthetic-grid graphs
    that have no geometry.
    """
    data = G[u][v]
    if "waypoints" in data:
        return data["waypoints"]
    nu, nv = G.nodes[u], G.nodes[v]
    return [(nu["y"], nu["x"]), (nv["y"], nv["x"])]


def _min_dist_to_polyline(lat, lon, waypoints):
    """Minimum haversine-approximate distance from (lat, lon) to a polyline."""
    best = float("inf")
    for i in range(len(waypoints) - 1):
        alat, alon = waypoints[i]
        blat, blon = waypoints[i + 1]
        d = _point_to_segment_dist_m(lat, lon, alat, alon, blat, blon)
        if d < best:
            best = d
    return best


# ── graph loading ──────────────────────────────────────────────────────────────
def synthetic_graph(n=12, step=0.003, seed=7):
    rng  = random.Random(seed)
    G    = nx.Graph()
    lat0 = CENTER[0] - n * step / 2
    lon0 = CENTER[1] - n * step / 2
    for i in range(n):
        for j in range(n):
            G.add_node((i, j), y=lat0 + i * step, x=lon0 + j * step)
    for i in range(n):
        for j in range(n):
            for di, dj in ((0, 1), (1, 0)):
                a, b = (i, j), (i + di, j + dj)
                if b in G and rng.random() > 0.15:
                    d   = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"],
                                      G.nodes[b]["y"], G.nodes[b]["x"])
                    spd = rng.randint(25, 50)
                    G.add_edge(a, b, length=d, speed_kmh=spd,
                               travel_time=_travel_time(d, spd))
    biggest = max(nx.connected_components(G), key=len)
    return G.subgraph(biggest).copy()


def osm_graph():
    """Load the Korangi OSM road network as a directed graph.

    Returns a *directed* nx.DiGraph so the two carriageways of a dual road
    exist as separate directed edges (u→v and v→u) and can be blocked
    independently.

    Each edge carries:
      length      – metres
      speed_kmh   – estimated speed
      travel_time – seconds
      waypoints   – list of (lat, lon) tuples tracing the actual road geometry.
                    Populated from the OSM 'geometry' field whether that field
                    is a Shapely LineString (fresh download) or a WKT string
                    (loaded from the .graphml cache).  Falls back to the two
                    endpoint nodes only when no geometry is available.
    """
    import osmnx as ox
    if os.path.exists(CACHE_FILE):
        mg = ox.load_graphml(CACHE_FILE)
    else:
        try:
            mg = ox.graph_from_place("Korangi, Karachi, Pakistan",
                                     network_type="drive")
        except Exception:
            mg = ox.graph_from_point(CENTER, dist=3000, network_type="drive")
        ox.save_graphml(mg, CACHE_FILE)

    G = nx.DiGraph()

    for n, d in mg.nodes(data=True):
        G.add_node(n, x=float(d["x"]), y=float(d["y"]))

    # Iterate with keys=True so parallel edges don't silently overwrite each other.
    for u, v, _key, data in mg.edges(data=True, keys=True):
        length = float(data.get("length", 1.0))
        hw = data.get("highway", "unclassified")
        if isinstance(hw, list):
            hw = hw[0]
        spd = SPEED_BY_TYPE.get(hw, DEFAULT_SPEED)
        tt  = _travel_time(length, spd)

        nu, nv = mg.nodes[u], mg.nodes[v]
        waypoints = _extract_waypoints(
            data.get("geometry"),
            float(nu["y"]), float(nu["x"]),
            float(nv["y"]), float(nv["x"]),
        )

        edge_attrs = dict(length=length, speed_kmh=spd,
                          travel_time=tt, waypoints=waypoints)

        # Keep the edge with the shorter travel time when duplicates arise.
        if G.has_edge(u, v):
            if tt < G[u][v].get("travel_time", float("inf")):
                G[u][v].update(edge_attrs)
        else:
            G.add_edge(u, v, **edge_attrs)

    biggest = max(nx.weakly_connected_components(G), key=len)
    return G.subgraph(biggest).copy()


def load_graph(use_osm=True):
    if use_osm:
        try:
            return osm_graph(), "OpenStreetMap (Korangi)"
        except Exception as e:
            print(f"[warn] OSM failed ({e}); using synthetic grid")
    return synthetic_graph(), "SYNTHETIC grid (demo fallback)"


# ── dispatch system ────────────────────────────────────────────────────────────
class DispatchSystem:
    def __init__(self, graph, seed=1, per_kind=2):
        self.G            = graph
        self.seed         = seed
        self.per_kind     = per_kind
        self._blocked     = {}          # (u,v) or frozenset(u,v) → (orig_length, orig_tt)
        self._block_id_map = {}         # int id → key
        self._block_counter = 0
        self.reset()

    def _seed_fleet_if_empty(self):
        from db_router import init_db
        init_db()
        existing = get_fleet_units()
        if existing:
            return existing
        for kind in KINDS:
            catalog = _FLEET_CATALOG.get(kind, [])
            for k in range(self.per_kind):
                spec = catalog[k % len(catalog)] if catalog else {
                    "provider": "SERS Fleet",
                    "model": "Standard Unit",
                    "plate": f"{kind[:3].upper()}-00{k + 1}",
                    "tier": "standard",
                    "equipment": "Standard Response Gear",
                    "condition": "Ready",
                }
                add_fleet_unit({
                    "id": f"{kind[:3].upper()}-{k + 1}",
                    "kind": kind,
                    "provider": spec["provider"],
                    "model": spec["model"],
                    "plate": spec["plate"],
                    "tier": spec["tier"],
                    "equipment": spec["equipment"],
                    "condition": spec["condition"],
                    "trips_completed": 0,
                })
        return get_fleet_units()

    def reset(self):
        self.unblock_all()
        rng   = random.Random(self.seed)
        nodes = list(self.G.nodes)
        rows  = self._seed_fleet_if_empty()
        self.responders = []
        for row in rows:
            vehicle_label = f"{row['provider']} · {row['model']} ({row['plate']})"
            self.responders.append({
                "id":              row["id"],
                "kind":            row["kind"],
                "provider":        row["provider"],
                "model":           row["model"],
                "plate":           row["plate"],
                "tier":            row["tier"],
                "equipment":       row["equipment"],
                "condition":       row["condition"],
                "vehicle_label":   vehicle_label,
                "trips_completed": row.get("trips_completed", 0),
                "node":            rng.choice(nodes),
                "available":       True,
            })
        self.log = []

    def add_unit(self, kind, provider, model, plate, tier="standard", equipment=""):
        if kind not in KINDS:
            return None, f"Unknown kind '{kind}'"
        prefix = kind[:3].upper()
        nums = [
            int(r["id"].split("-")[1])
            for r in self.responders
            if r["id"].startswith(prefix + "-") and r["id"].split("-")[1].isdigit()
        ]
        next_num = (max(nums) + 1) if nums else 1
        uid = f"{prefix}-{next_num}"
        unit_db = {
            "id": uid, "kind": kind, "provider": provider, "model": model,
            "plate": plate, "tier": tier or "standard",
            "equipment": equipment, "condition": "Ready", "trips_completed": 0,
        }
        add_fleet_unit(unit_db)
        node = random.choice(list(self.G.nodes))
        unit = {
            **unit_db,
            "vehicle_label": f"{provider} · {model} ({plate})",
            "node": node,
            "available": True,
        }
        self.responders.append(unit)
        return unit, None

    def update_unit(self, responder_id, **fields):
        r = self.get_responder(responder_id)
        if not r:
            return None
        update_fleet_unit(responder_id, **fields)
        for k, v in fields.items():
            if k in r and v is not None:
                r[k] = v
        r["vehicle_label"] = f"{r['provider']} · {r['model']} ({r['plate']})"
        return r

    def remove_unit(self, responder_id):
        r = self.get_responder(responder_id)
        if not r:
            return False, "Unit not found"
        if not r["available"]:
            return False, "Cannot remove a unit while it is dispatched"
        delete_fleet_unit(responder_id)
        self.responders = [u for u in self.responders if u["id"] != responder_id]
        return True, None

    def get_responder(self, responder_id):
        for r in self.responders:
            if r["id"] == responder_id:
                return r
        return None

    def nearest_node(self, lat, lon):
        best, best_d = None, float("inf")
        for n, d in self.G.nodes(data=True):
            dist = haversine_m(lat, lon, d["y"], d["x"])
            if dist < best_d:
                best, best_d = n, dist
        return best, best_d

    def coords(self, node):
        d = self.G.nodes[node]
        return [d["y"], d["x"]]

    def state(self):
        return [{**r, "pos": self.coords(r["node"])} for r in self.responders]

    def free_responder(self, responder_id):
        for r in self.responders:
            if r["id"] == responder_id:
                r["available"] = True
                if r.get("condition", "").startswith("Dispatched"):
                    r["condition"] = "Ready"
                r["trips_completed"] = r.get("trips_completed", 0) + 1
                update_fleet_unit(responder_id, trips_completed=r["trips_completed"])
                break

    # ── road blocking ──────────────────────────────────────────────────────────
    def _nearest_edge(self, lat, lon):
        """Return (u, v, polyline) for the road edge geometrically nearest to
        (lat, lon), using true point-to-polyline distance, or
        (None, None, None) when no road is within MAX_BLOCK_SNAP_M metres.

        Algorithm
        ---------
        1. Find the 20 nearest graph nodes (O(N) scan — fine for <15 k nodes).
        2. For every edge incident to those nodes, compute the minimum
           perpendicular distance from the click to the edge's full polyline
           using the actual OSM geometry waypoints (not just the two
           junction endpoints and not the midpoint).
        3. ALL edges are considered — blocked and unblocked alike.
           Skipping blocked edges caused repeated clicks at the same spot to
           chain outward, eventually blocking the roundabout.
           block_road() handles the already-blocked case by returning the
           existing block_id without double-blocking.
        4. Reject the best match when it exceeds MAX_BLOCK_SNAP_M.

        This correctly handles:
        * Long OSM edges with intermediate shape points (geometry preserved by
          osm_graph() from both Shapely objects and WKT strings in .graphml).
        * Dual carriageways: because the graph is a DiGraph, each direction is
          a separate (u, v) edge with its own polyline.
        * Short synthetic-grid edges (no waypoints): falls back to the
          straight two-node line.
        """
        node_dists = sorted(
            ((haversine_m(lat, lon, d["y"], d["x"]), n)
             for n, d in self.G.nodes(data=True)),
            key=lambda x: x[0]
        )[:20]
        candidates = {n for _, n in node_dists}

        best_edge, best_poly, best_dist = None, None, float("inf")
        is_directed = isinstance(self.G, nx.DiGraph)

        for n in candidates:
            nbrs = (self.G.successors(n) if is_directed
                    else self.G.neighbors(n))
            for nbr in nbrs:
                poly = _edge_polyline(self.G, n, nbr)
                d = _min_dist_to_polyline(lat, lon, poly)
                if d < best_dist:
                    best_dist = d
                    best_edge = (n, nbr)
                    best_poly = poly

        if best_edge is None or best_dist > MAX_BLOCK_SNAP_M:
            return None, None, None

        return best_edge[0], best_edge[1], best_poly

    def block_road(self, lat, lon):
        """Block the road edge nearest to (lat, lon).

        Returns
        -------
        (node_a, node_b, block_id, road_coords)
            road_coords  – the full polyline [[lat, lon], ...] of the edge,
                           so the front end draws exactly that segment.
        Returns (None, None, None, None) when no road is within
        MAX_BLOCK_SNAP_M metres.

        Calling block_road() on a spot where the nearest edge is already
        blocked returns the existing block_id without creating a duplicate.
        This makes repeated clicks on the same location idempotent.
        """
        node_a, node_b, polyline = self._nearest_edge(lat, lon)
        if node_a is None:
            return None, None, None, None

        is_directed = isinstance(self.G, nx.DiGraph)
        key = (node_a, node_b) if is_directed else frozenset([node_a, node_b])

        if key not in self._blocked:
            orig_l = self.G[node_a][node_b].get("length", 100)
            orig_t = self.G[node_a][node_b].get("travel_time", 100)
            self._blocked[key] = (orig_l, orig_t)
            pairs = [(node_a, node_b)] if is_directed else [(node_a, node_b), (node_b, node_a)]
            for a, b in pairs:
                if self.G.has_edge(a, b):
                    self.G[a][b]["length"] = 1e9
                    self.G[a][b]["travel_time"] = 1e9
            self._block_counter += 1
            bid = self._block_counter
            self._block_id_map[bid] = key
        else:
            # Already blocked — return existing id; no duplicate block created.
            bid = next((k for k, v in self._block_id_map.items()
                        if v == key), None)

        road_coords = [list(pt) for pt in polyline]
        return node_a, node_b, bid, road_coords

    def unblock_all(self):
        for key, (l, t) in list(self._blocked.items()):
            if isinstance(key, frozenset):
                u, v = tuple(key)
                for a, b in ((u, v), (v, u)):
                    if self.G.has_edge(a, b):
                        self.G[a][b]["length"]      = l
                        self.G[a][b]["travel_time"] = t
            else:
                u, v = key
                if self.G.has_edge(u, v):
                    self.G[u][v]["length"]      = l
                    self.G[u][v]["travel_time"] = t
        self._blocked.clear()
        self._block_id_map.clear()
        self._block_counter = 0

    def unblock_last(self):
        """Remove the most recently added block. Returns block_id or False."""
        if not self._blocked:
            return False
        key = next(reversed(self._blocked))
        l, t = self._blocked.pop(key)
        if isinstance(key, frozenset):
            u, v = tuple(key)
            for a, b in ((u, v), (v, u)):
                if self.G.has_edge(a, b):
                    self.G[a][b]["length"]      = l
                    self.G[a][b]["travel_time"] = t
        else:
            u, v = key
            if self.G.has_edge(u, v):
                self.G[u][v]["length"]      = l
                self.G[u][v]["travel_time"] = t
        for bid, k in list(self._block_id_map.items()):
            if k == key:
                del self._block_id_map[bid]
                return bid
        return True

    def unblock_by_id(self, block_id: int) -> bool:
        """Remove a specific road block by its numeric ID."""
        key = self._block_id_map.get(block_id)
        if key is None:
            return False
        l, t = self._blocked.pop(key, (None, None))
        if l is None:
            self._block_id_map.pop(block_id, None)
            return False
        if isinstance(key, frozenset):
            u, v = tuple(key)
            for a, b in ((u, v), (v, u)):
                if self.G.has_edge(a, b):
                    self.G[a][b]["length"]      = l
                    self.G[a][b]["travel_time"] = t
        else:
            u, v = key
            if self.G.has_edge(u, v):
                self.G[u][v]["length"]      = l
                self.G[u][v]["travel_time"] = t
        del self._block_id_map[block_id]
        return True

    @property
    def blocked_count(self):
        return len(self._blocked)

    def all_blocks(self):
        """Return [{block_id, road_coords}] for every current block.

        road_coords is the full polyline so connected clients redraw the
        exact blocked segment.
        """
        result = []
        for bid, key in self._block_id_map.items():
            if isinstance(key, frozenset):
                u, v = tuple(key)
            else:
                u, v = key
            if self.G.has_node(u) and self.G.has_node(v):
                poly = _edge_polyline(self.G, u, v)
                result.append({
                    "block_id":    bid,
                    "road_coords": [list(pt) for pt in poly],
                })
        return result

    # ── routing helpers ────────────────────────────────────────────────────────
    def hospital_route(self, incident_node, hosp_lat, hosp_lon):
        hosp_node, snap = self.nearest_node(hosp_lat, hosp_lon)
        try:
            path = nx.shortest_path(self.G, incident_node, hosp_node,
                                    weight="travel_time")
        except nx.NetworkXNoPath:
            path = [incident_node]
            snap = haversine_m(*self.coords(incident_node), hosp_lat, hosp_lon)

        coords = [self.coords(n) for n in path]
        edge_times = [
            self.G[path[i]][path[i + 1]].get("travel_time", 2.0)
            for i in range(len(path) - 1)
        ]

        if snap > 30 or len(coords) == 1:
            coords.append([hosp_lat, hosp_lon])
            edge_times.append(min(_travel_time(max(snap, 10.0), 50.0), 120.0))

        return path, coords, edge_times

    # ── dispatch ───────────────────────────────────────────────────────────────
    def report(self, lat, lon, kind, severity="medium", description=""):
        if kind not in KINDS:
            return {"ok": False, "error": f"unknown type '{kind}'"}
        if severity not in SEVERITIES:
            severity = "medium"

        node, snap = self.nearest_node(lat, lon)
        if snap > MAX_SNAP_M:
            return {"ok": False, "error": "location is outside the covered area"}

        emergency_type = classify_emergency(description)
        needed_tier    = required_ambulance_tier(severity, emergency_type) if kind == "ambulance" else "standard"

        ready_pool = [
            r for r in self.responders
            if r["kind"] == kind and r["available"] and r.get("condition", "Ready") == "Ready"
        ]
        if not ready_pool:
            return {"ok": False, "error": f"no ready {kind} unit available"}

        if kind == "ambulance" and needed_tier == "icu_als":
            tier_pool = [r for r in ready_pool if r.get("tier") in ("icu_als", "als")]
            pool = tier_pool if tier_pool else ready_pool
        else:
            pool = ready_pool

        rev_G = self.G.reverse(copy=False) if isinstance(self.G, nx.DiGraph) else self.G
        dist, _ = nx.single_source_dijkstra(rev_G, node, weight="travel_time")
        reachable = [r for r in pool if r["node"] in dist and dist[r["node"]] < 1e8]
        if not reachable:
            reachable = [r for r in ready_pool if r["node"] in dist and dist[r["node"]] < 1e8]
        if not reachable:
            return {"ok": False, "error": "no reachable unit"}

        mult = SEVERITIES[severity]
        chosen = min(reachable, key=lambda r: dist[r["node"]] / mult)
        try:
            path = nx.shortest_path(self.G, chosen["node"], node, weight="travel_time")
        except nx.NetworkXNoPath:
            return {"ok": False, "error": "no reachable unit"}

        base_secs = dist[chosen["node"]]
        tf        = traffic_factor()
        eta_min   = round((base_secs * tf) / 60, 1)
        meters    = sum(
            self.G[path[i]][path[i + 1]].get("length", 0)
            for i in range(len(path) - 1)
        )
        chosen["available"] = False
        chosen["condition"] = f"Dispatched ({chosen.get('tier', 'standard')})"
        ti = traffic_info()

        hospital          = None
        hospital_options  = []
        hospital_route    = []
        if kind == "ambulance":
            hospital         = assign_hospital(haversine_m, lat, lon, emergency_type)
            hospital_options = get_hospital_options(haversine_m, lat, lon, emergency_type)
            if hospital:
                _, hospital_route, _ = self.hospital_route(
                    node, hospital["lat"], hospital["lon"]
                )

        result = {
            "ok":               True,
            "responder":        chosen["id"],
            "vehicle_label":    chosen["vehicle_label"],
            "provider":         chosen["provider"],
            "model":            chosen["model"],
            "plate":            chosen["plate"],
            "tier":             chosen["tier"],
            "equipment":        chosen["equipment"],
            "condition":        chosen["condition"],
            "needed_tier":      needed_tier,
            "kind":             kind,
            "severity":         severity,
            "distance_m":       round(meters),
            "eta_min":          eta_min,
            "traffic_label":    ti["label"],
            "traffic_factor":   ti["factor"],
            "route":            [self.coords(n) for n in path],
            "incident":         self.coords(node),
            "emergency_type":   emergency_type,
            "hospital":         hospital,
            "hospital_options": hospital_options,
            "hospital_route":   hospital_route,
            "_route_nodes":     path,
        }
        self.log.append({k: result[k]
                         for k in ("responder", "kind", "severity",
                                   "distance_m", "eta_min",
                                   "traffic_label", "emergency_type")})
        return result
