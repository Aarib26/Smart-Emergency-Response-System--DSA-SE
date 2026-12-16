"""
Cycle 3+ — GPS tick simulator with smooth time-based interpolation.

Old behaviour: advance 1 graph node per TICK_SECONDS real seconds.
  Problem: OSM nodes are unevenly spaced, so the marker teleports on
  long edges and crawls on short ones.

New behaviour: track elapsed route-time and interpolate between node
  coordinates, so the marker moves at a visually uniform speed regardless
  of edge length.

  SIM_SPEED_X = 10 means 10 seconds of simulated route time are consumed
  per real second, so a 5-minute ETA route animates in ~30 real seconds.
"""

import threading
import time

TICK_SECONDS = 2     # real-world poll interval (seconds)
SIM_SPEED_X  = 3    # simulation speed multiplier (3× real time)


class Simulator:
    def __init__(self):
        self._lock   = threading.Lock()
        # rid → {waypoints: [(lat, lon, cum_route_time), ...],
        #         elapsed: float,          ← route-seconds consumed so far
        #         total: float,            ← total route time (seconds)
        #         nodes: [...],            ← original node list for rerouting
        #         node_idx: int}           ← which node we've passed (for block detection)
        self._active = {}

    # ── helpers ───────────────────────────────────────────────────────────────
    @staticmethod
    def _build_waypoints(route_coords, edge_times):
        """Return list of (lat, lon, cumulative_route_time)."""
        wps = []
        t   = 0.0
        for i, coord in enumerate(route_coords):
            wps.append((coord[0], coord[1], t))
            if i < len(route_coords) - 1:
                seg = (edge_times[i]
                       if edge_times and i < len(edge_times)
                       else 2.0)
                t += max(float(seg), 0.05)   # guard zero-length edges
        return wps, t

    # ── registration ──────────────────────────────────────────────────────────
    def register(self, responder_id, route_nodes, route_coords, edge_times=None):
        """Start animating a unit along its dispatched route.

        edge_times: list of travel_time (seconds) for each consecutive pair of
        nodes in route_nodes.  Obtained from G[u][v]["travel_time"] in app.py.
        If omitted, falls back to 2 s per segment (backward-compatible).
        """
        wps, total = self._build_waypoints(route_coords, edge_times)
        with self._lock:
            self._active[responder_id] = {
                "waypoints": wps,
                "elapsed":   0.0,
                "total":     total,
                "nodes":     list(route_nodes),
                "node_idx":  0,
            }

    def update_route(self, responder_id, new_nodes, new_coords, edge_times=None):
        """Replace route mid-journey (triggered by road block → reroute)."""
        wps, total = self._build_waypoints(new_coords, edge_times)
        with self._lock:
            if responder_id in self._active:
                self._active[responder_id].update(
                    waypoints=wps,
                    elapsed=0.0,
                    total=total,
                    nodes=list(new_nodes),
                    node_idx=0,
                )

    def clear(self, responder_id):
        with self._lock:
            self._active.pop(responder_id, None)

    def clear_all(self):
        with self._lock:
            self._active.clear()

    # ── position interpolation ────────────────────────────────────────────────
    def _interpolate(self, data):
        """Return [lat, lon] by linearly interpolating between waypoints."""
        wps     = data["waypoints"]
        elapsed = data["elapsed"]
        if not wps:
            return None
        # Past the end → snap to destination
        if elapsed >= wps[-1][2]:
            return [wps[-1][0], wps[-1][1]]
        # Binary-ish scan for the right segment
        for i in range(len(wps) - 1):
            t0, t1 = wps[i][2], wps[i + 1][2]
            if t0 <= elapsed <= t1:
                seg  = t1 - t0
                frac = (elapsed - t0) / seg if seg > 0 else 0.0
                lat  = wps[i][0] + frac * (wps[i + 1][0] - wps[i][0])
                lon  = wps[i][1] + frac * (wps[i + 1][1] - wps[i][1])
                return [lat, lon]
        return [wps[-1][0], wps[-1][1]]

    # ── queries ───────────────────────────────────────────────────────────────
    def positions(self):
        """Return {rid: [lat, lon]} for every unit currently moving."""
        with self._lock:
            out = {}
            for rid, data in self._active.items():
                pos = self._interpolate(data)
                if pos:
                    out[rid] = pos
            return out

    def active_routes(self):
        """
        Return {rid: (current_node, remaining_nodes[])}
        Used by /api/block to check which active units need rerouting.
        """
        with self._lock:
            return {
                rid: (
                    data["nodes"][data["node_idx"]],
                    data["nodes"][data["node_idx"]:]
                )
                for rid, data in self._active.items()
                if data["node_idx"] < len(data["nodes"])
            }

    # ── background tick ───────────────────────────────────────────────────────
    def _tick(self):
        """Advance elapsed route-time for every active unit.
        Returns list of responder IDs that have arrived.
        """
        arrived = []
        advance = TICK_SECONDS * SIM_SPEED_X   # route-seconds consumed this tick

        with self._lock:
            for rid, data in list(self._active.items()):
                data["elapsed"] += advance

                # Advance node_idx so active_routes() stays accurate
                wps = data["waypoints"]
                while (data["node_idx"] < len(wps) - 1 and
                       data["elapsed"] >= wps[data["node_idx"] + 1][2]):
                    data["node_idx"] += 1

                if data["elapsed"] >= data["total"]:
                    arrived.append(rid)

            for rid in arrived:
                del self._active[rid]

        return arrived

    def run(self, on_arrive=None):
        """Blocking loop — call this inside a daemon thread."""
        while True:
            time.sleep(TICK_SECONDS)
            arrived = self._tick()
            if on_arrive:
                for rid in arrived:
                    on_arrive(rid)
