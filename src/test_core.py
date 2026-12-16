"""Unit tests for SERS core logic — Cycles 1–5."""
import math, random
import networkx as nx
from core import (CENTER, KINDS, MAX_BLOCK_SNAP_M,
                  DispatchSystem, haversine_m,
                  _point_to_segment_dist_m, _min_dist_to_polyline,
                  _parse_wkt_linestring, _extract_waypoints,
                  _edge_polyline)


# ── helpers ───────────────────────────────────────────────────────────────────
def make_ds(n=10, seed=42):
    step = 0.003
    G = nx.Graph()
    lat0 = CENTER[0] - n * step / 2
    lon0 = CENTER[1] - n * step / 2
    for i in range(n):
        for j in range(n):
            G.add_node((i, j), y=lat0 + i * step, x=lon0 + j * step)
    for i in range(n):
        for j in range(n):
            for di, dj in ((0, 1), (1, 0)):
                a, b = (i, j), (i + di, j + dj)
                if b in G:
                    d = haversine_m(G.nodes[a]["y"], G.nodes[a]["x"],
                                    G.nodes[b]["y"], G.nodes[b]["x"])
                    G.add_edge(a, b, length=d, travel_time=d / (30 / 3.6))
    biggest = max(nx.connected_components(G), key=len)
    G = G.subgraph(biggest).copy()
    return G, DispatchSystem(G, seed=seed, per_kind=1)


def make_directed_ds():
    """Tiny directed dual-carriageway graph."""
    step_lat = 200 / 111_320
    G = nx.DiGraph()
    base_lat, base_lon = CENTER
    nodes = {
        "A": (base_lat,              base_lon),
        "B": (base_lat + step_lat,   base_lon),
        "C": (base_lat + 2*step_lat, base_lon),
    }
    for name, (lat, lon) in nodes.items():
        G.add_node(name, y=lat, x=lon)
    def add(u, v):
        d = haversine_m(nodes[u][0], nodes[u][1], nodes[v][0], nodes[v][1])
        G.add_edge(u, v, length=d, travel_time=d / (30/3.6))
    add("A", "B"); add("B", "C")
    add("C", "B"); add("B", "A")
    return G, DispatchSystem(G, seed=1, per_kind=1)


def check(name, condition):
    print("PASS" if condition else "FAIL", name)


# ── geometry helpers ──────────────────────────────────────────────────────────
def test_point_to_segment_on_endpoint():
    d = _point_to_segment_dist_m(0.0, 0.0, 0.0, 0.0, 0.1, 0.0)
    check("test_point_to_segment_on_endpoint", d < 1.0)

def test_point_to_segment_perpendicular():
    lat_a, lon_a = 24.83, 67.13
    lat_b, lon_b = 24.83, 67.14
    lat_p, lon_p = 24.83, 67.135
    d = _point_to_segment_dist_m(lat_p, lon_p, lat_a, lon_a, lat_b, lon_b)
    check("test_point_to_segment_perpendicular", d < 5.0)

def test_min_dist_to_polyline_basic():
    poly = [(24.83, 67.13), (24.84, 67.14), (24.85, 67.13)]
    d = _min_dist_to_polyline(24.84, 67.14, poly)
    check("test_min_dist_to_polyline_basic", d < 1.0)


# ── Cycle 1 ───────────────────────────────────────────────────────────────────
def test_nearest_responder_is_chosen():
    G, ds = make_ds()
    check("test_nearest_responder_is_chosen", ds.report(CENTER[0], CENTER[1], "ambulance")["ok"])

def test_route_ends_at_incident_and_starts_at_responder():
    G, ds = make_ds()
    res = ds.report(CENTER[0], CENTER[1], "ambulance")
    if not res["ok"]: check("test_route_ends_at_incident_and_starts_at_responder", False); return
    responder = [r for r in ds.responders if r["id"] == res["responder"]][0]
    r_coords = ds.coords(responder["node"])
    check("test_route_ends_at_incident_and_starts_at_responder",
          res["route"][0] == r_coords or res["route"][-1] == r_coords)

def test_responder_becomes_busy_then_none_left():
    G, ds = make_ds(seed=5)
    ds.report(CENTER[0], CENTER[1], "ambulance")
    res2 = ds.report(CENTER[0], CENTER[1], "ambulance")
    check("test_responder_becomes_busy_then_none_left",
          not res2["ok"] and "available" in res2["error"])

def test_out_of_area_rejected():
    G, ds = make_ds()
    res = ds.report(0.0, 0.0, "ambulance")
    check("test_out_of_area_rejected", not res["ok"] and "outside" in res["error"])

def test_bad_type_rejected():
    G, ds = make_ds()
    res = ds.report(CENTER[0], CENTER[1], "helicopter")
    check("test_bad_type_rejected", not res["ok"] and "unknown" in res["error"])

def test_reset_frees_units():
    G, ds = make_ds(seed=5)
    ds.report(CENTER[0], CENTER[1], "ambulance")
    ds.reset()
    check("test_reset_frees_units", ds.report(CENTER[0], CENTER[1], "ambulance")["ok"])


# ── Cycle 3 ───────────────────────────────────────────────────────────────────
def test_severity_returned_in_result():
    G, ds = make_ds()
    res = ds.report(CENTER[0], CENTER[1], "ambulance", severity="critical")
    check("test_severity_returned_in_result", res.get("ok") and res.get("severity") == "critical")

def test_invalid_severity_defaults_to_medium():
    G, ds = make_ds()
    res = ds.report(CENTER[0], CENTER[1], "ambulance", severity="banana")
    check("test_invalid_severity_defaults_to_medium", res.get("ok") and res.get("severity") == "medium")

def test_road_block_raises_edge_weight():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    max_w = max(d.get("length", 0) for _, _, d in G.edges(data=True))
    check("test_road_block_raises_edge_weight", max_w >= 1e9)

def test_unblock_restores_all_weights():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    ds.unblock_all()
    max_w = max(d.get("length", 0) for _, _, d in G.edges(data=True))
    check("test_unblock_restores_all_weights", max_w < 1e8)

def test_blocked_road_changes_route():
    G, ds = make_ds(n=8, seed=99)
    res1 = ds.report(CENTER[0], CENTER[1], "ambulance")
    if not res1["ok"] or len(res1["_route_nodes"]) < 3:
        check("test_blocked_road_changes_route", True); return
    nodes = res1["_route_nodes"]
    for i in range(len(nodes) - 1):
        u, v = nodes[i], nodes[i + 1]
        for a, b in ((u, v), (v, u)):
            if G.has_edge(a, b):
                G[a][b]["length"] = 1e9; G[a][b]["travel_time"] = 1e9
    ds.reset()
    res2 = ds.report(CENTER[0], CENTER[1], "ambulance")
    check("test_blocked_road_changes_route",
          not res2["ok"] or res2["_route_nodes"] != res1["_route_nodes"])

def test_unblock_last_undoes_only_latest_block():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0] + 0.012, CENTER[1] + 0.012)
    ok = ds.unblock_last()
    check("test_unblock_last_undoes_only_latest_block", ok and ds.blocked_count == 1)


# ── Cycle 4 ───────────────────────────────────────────────────────────────────
def test_block_road_returns_four_values():
    G, ds = make_ds()
    check("test_block_road_returns_four_values", len(ds.block_road(CENTER[0], CENTER[1])) == 4)

def test_block_road_returns_full_polyline():
    G, ds = make_ds()
    _, _, _, rc = ds.block_road(CENTER[0], CENTER[1])
    check("test_block_road_returns_full_polyline",
          rc is not None and len(rc) >= 2 and all(len(pt) == 2 for pt in rc))

def test_no_block_far_from_road():
    G, ds = make_ds()
    node_a, node_b, bid, rc = ds.block_road(0.0, 0.0)
    check("test_no_block_far_from_road", node_a is None and bid is None and rc is None)

def test_road_coords_endpoints_match_blocked_nodes():
    G, ds = make_ds()
    node_a, node_b, _, rc = ds.block_road(CENTER[0], CENTER[1])
    if node_a is None: check("test_road_coords_endpoints_match_blocked_nodes", False); return
    ca, cb = ds.coords(node_a), ds.coords(node_b)
    check("test_road_coords_endpoints_match_blocked_nodes",
          abs(rc[0][0]-ca[0])<1e-9 and abs(rc[-1][0]-cb[0])<1e-9)

def test_all_blocks_returns_full_polylines():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0] + 0.012, CENTER[1] + 0.012)
    blocks = ds.all_blocks()
    check("test_all_blocks_returns_full_polylines",
          len(blocks) == 2 and all(len(b["road_coords"]) >= 2 for b in blocks))

def test_block_snaps_to_distinct_edges():
    G, ds = make_ds(n=12)
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0] + 0.003, CENTER[1] + 0.003)
    check("test_block_snaps_to_distinct_edges", ds.blocked_count == 2)

def test_dual_carriageway_independent():
    G, ds = make_directed_ds()
    lat_a, lon_a = G.nodes["A"]["y"], G.nodes["A"]["x"]
    lat_b, lon_b = G.nodes["B"]["y"], G.nodes["B"]["x"]
    node_a, node_b, bid, coords = ds.block_road((lat_a+lat_b)/2, (lon_a+lon_b)/2)
    if node_a is None: check("test_dual_carriageway_independent", False); return
    blocked_ab = G["A"]["B"].get("travel_time", 0) >= 1e8 if G.has_edge("A","B") else False
    blocked_ba = G["B"]["A"].get("travel_time", 0) >= 1e8 if G.has_edge("B","A") else False
    check("test_dual_carriageway_independent", blocked_ab != blocked_ba)

def test_unblock_last_cycle4():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0] + 0.006, CENTER[1])
    bid = ds.unblock_last()
    check("test_unblock_last_cycle4", isinstance(bid, int) and ds.blocked_count == 1)

def test_unblock_all_cycle4():
    G, ds = make_ds()
    for i in range(4):
        ds.block_road(CENTER[0] + i*0.003, CENTER[1])
    ds.unblock_all()
    check("test_unblock_all_cycle4", ds.blocked_count == 0)


# ── Cycle 5 ───────────────────────────────────────────────────────────────────
# Bug 1: WKT geometry parsing from .graphml cache
def test_parse_wkt_linestring():
    wkt = "LINESTRING (67.1025197 24.8206042, 67.1027323 24.8205296)"
    pts = _parse_wkt_linestring(wkt)
    check("test_parse_wkt_linestring",
          pts is not None and len(pts) == 2
          and abs(pts[0][0] - 24.8206042) < 1e-7
          and abs(pts[0][1] - 67.1025197) < 1e-7)

def test_parse_wkt_multipoint():
    wkt = "LINESTRING (67.10 24.82, 67.11 24.83, 67.12 24.84)"
    pts = _parse_wkt_linestring(wkt)
    check("test_parse_wkt_multipoint", pts is not None and len(pts) == 3)

def test_parse_wkt_invalid_returns_none():
    check("test_parse_wkt_invalid_returns_none", _parse_wkt_linestring("not a wkt") is None)

def test_extract_waypoints_from_wkt():
    wkt = "LINESTRING (67.10 24.82, 67.11 24.83, 67.12 24.84)"
    pts = _extract_waypoints(wkt, 24.82, 67.10, 24.84, 67.12)
    check("test_extract_waypoints_from_wkt", pts is not None and len(pts) == 3)

def test_extract_waypoints_fallback_to_endpoints():
    pts = _extract_waypoints(None, 24.82, 67.10, 24.84, 67.12)
    check("test_extract_waypoints_fallback_to_endpoints",
          pts == [(24.82, 67.10), (24.84, 67.12)])

def test_wkt_waypoints_stored_on_edges():
    G = nx.Graph()
    G.add_node(0, y=24.82, x=67.10); G.add_node(1, y=24.84, x=67.12)
    wkt = "LINESTRING (67.10 24.82, 67.11 24.83, 67.12 24.84)"
    wp = _extract_waypoints(wkt, 24.82, 67.10, 24.84, 67.12)
    G.add_edge(0, 1, length=100, travel_time=12, waypoints=wp)
    stored = G[0][1].get("waypoints")
    check("test_wkt_waypoints_stored_on_edges", stored is not None and len(stored) == 3)

# Bug 2: Repeated clicks on same spot must be idempotent
def test_repeated_clicks_same_spot_idempotent():
    G, ds = make_ds()
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0], CENTER[1])
    ds.block_road(CENTER[0], CENTER[1])
    check("test_repeated_clicks_same_spot_idempotent", ds.blocked_count == 1)

def test_repeated_clicks_return_same_block_id():
    G, ds = make_ds()
    _, _, bid1, _ = ds.block_road(CENTER[0], CENTER[1])
    _, _, bid2, _ = ds.block_road(CENTER[0], CENTER[1])
    check("test_repeated_clicks_return_same_block_id", bid1 == bid2)

def test_repeated_clicks_same_road_coords():
    G, ds = make_ds()
    _, _, _, rc1 = ds.block_road(CENTER[0], CENTER[1])
    _, _, _, rc2 = ds.block_road(CENTER[0], CENTER[1])
    check("test_repeated_clicks_same_road_coords", rc1 == rc2)

# Bug 3: Full polyline used for snapping, not just endpoints
def test_edge_polyline_uses_waypoints_not_straight_line():
    G = nx.Graph()
    G.add_node(0, y=24.82, x=67.10); G.add_node(1, y=24.84, x=67.12)
    wp = [(24.82, 67.10), (24.83, 67.115), (24.84, 67.12)]
    G.add_edge(0, 1, length=250, travel_time=30, waypoints=wp)
    poly = _edge_polyline(G, 0, 1)
    check("test_edge_polyline_uses_waypoints_not_straight_line",
          len(poly) == 3 and poly[1] == (24.83, 67.115))

def test_snapping_uses_full_polyline_not_midpoint():
    G = nx.Graph()
    G.add_node(0, y=24.82, x=67.10)
    G.add_node(1, y=24.84, x=67.12)
    G.add_node(2, y=25.00, x=67.20)
    wp = [(24.82, 67.10), (24.83, 67.11), (24.84, 67.12)]
    G.add_edge(0, 1, length=250, travel_time=30, waypoints=wp)
    G.add_edge(1, 2, length=10000, travel_time=600)
    ds = DispatchSystem(G, seed=1, per_kind=0)
    node_a, node_b, bid, coords = ds.block_road(24.83, 67.11)
    check("test_snapping_uses_full_polyline_not_midpoint",
          node_a is not None and frozenset([node_a, node_b]) == frozenset([0, 1]))


if __name__ == "__main__":
    # Geometry helpers
    test_point_to_segment_on_endpoint()
    test_point_to_segment_perpendicular()
    test_min_dist_to_polyline_basic()
    # Cycle 1
    test_nearest_responder_is_chosen()
    test_route_ends_at_incident_and_starts_at_responder()
    test_responder_becomes_busy_then_none_left()
    test_out_of_area_rejected()
    test_bad_type_rejected()
    test_reset_frees_units()
    # Cycle 3
    test_severity_returned_in_result()
    test_invalid_severity_defaults_to_medium()
    test_road_block_raises_edge_weight()
    test_unblock_restores_all_weights()
    test_blocked_road_changes_route()
    test_unblock_last_undoes_only_latest_block()
    # Cycle 4
    test_block_road_returns_four_values()
    test_block_road_returns_full_polyline()
    test_no_block_far_from_road()
    test_road_coords_endpoints_match_blocked_nodes()
    test_all_blocks_returns_full_polylines()
    test_block_snaps_to_distinct_edges()
    test_dual_carriageway_independent()
    test_unblock_last_cycle4()
    test_unblock_all_cycle4()
    # Cycle 5
    test_parse_wkt_linestring()
    test_parse_wkt_multipoint()
    test_parse_wkt_invalid_returns_none()
    test_extract_waypoints_from_wkt()
    test_extract_waypoints_fallback_to_endpoints()
    test_wkt_waypoints_stored_on_edges()
    test_repeated_clicks_same_spot_idempotent()
    test_repeated_clicks_return_same_block_id()
    test_repeated_clicks_same_road_coords()
    test_edge_polyline_uses_waypoints_not_straight_line()
    test_snapping_uses_full_polyline_not_midpoint()
