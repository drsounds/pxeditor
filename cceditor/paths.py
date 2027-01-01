"""
Reachability check of a level's game points, the way Pickup.exe does it when it loads a town.

Pickup.exe links two AI / pickup / drop / fuel points when the straight line between them hits nothing, traced in
both directions (PhLine::GetBspCollision, against the static BSP of the room its start point is in; a line that meets a
visible portal goes on in the room behind it).  There is no distance limit.  Every point must then be reachable from every other one through those links: if one is not, the game
logs "Sök från: <n> (<name>) till: <n> (<name>)" and returns to the menu instead of starting the level.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import List, Optional
import numpy as np
from ccformats import bsp, ccf
from ccformats.constants import PORTAL_TYPE_PORTAL

#: nulls the game adds to its path finder (spawn points are not among them)
PATH_TAGS = {b"AIP0": "ai", b"PKP1": "pickup", b"PKP0": "pickup", b"DRP1": "drop", b"FUEL": "fuel"}
EPS = 1e-6      # tolerance of the plane tests in cc.dll
TIE = 1e-3      # hits this close together (m) count as the same spot


@dataclass
class Unreachable:
    name: str
    kind: str
    wall: Optional[str] = None      # closest collidable object
    distance: float = 0.0


class _Walls:
    """The collidable triangles of one room."""
    def __init__(self, tris, objects):
        v = np.array([t.v for t in tris], dtype=float).reshape(-1, 3, 3)
        self.v = v
        self.n = np.array([t.n for t in tris], dtype=float).reshape(-1, 3)
        self.d = (self.n * v[:, 0]).sum(1)
        self.edge = [v[:, (k + 1) % 3] - v[:, k] for k in range(3)]
        self.moment = [np.cross(v[:, k], v[:, (k + 1) % 3]) for k in range(3)]
        self.refs = [t.object_ref for t in tris]
        # room behind each triangle that belongs to a visible portal (0 = no room), -1 for a solid triangle
        # (the byte ccf.py calls `hidden` is CcObject's visible flag: 1 = shown)
        beyond = {o.ref: o.portal_room_ref if o.portal_type == PORTAL_TYPE_PORTAL and o.hidden else -1 for o in objects}
        self.beyond = np.array([beyond[r] for r in self.refs], dtype=np.int64)

    def first_hit(self, a, b):
        """(fraction of the way, triangle index) of the first hit on each line a[i] -> b[i]; (inf, 0) without one."""
        t = np.full(len(a), np.inf); tri = np.zeros(len(a), dtype=int)
        if not len(self.v): return t, tri
        step = max(1, 1_000_000 // len(self.v))
        for s in range(0, len(a), step):
            p, q = a[s:s + step], b[s:s + step]
            line, mom = q - p, np.cross(p, q)
            d0 = p @ self.n.T - self.d; d1 = q @ self.n.T - self.d
            # cc.dll only counts triangles whose normal points along the line
            hit = (d0 <= EPS) & (d1 >= -EPS) & (d1 > d0)
            # signed volumes of the line with the edges; exactly along an edge is no hit in cc.dll either
            vol = [line @ self.moment[k].T + mom @ self.edge[k].T for k in range(3)]
            for v in vol: hit &= v > 0
            with np.errstate(divide="ignore", invalid="ignore"):
                f = np.where(hit, d0 / (d0 - d1), np.inf)
                # a wall in the same plane as a portal wins
                near = np.where(self.beyond == -1, f - TIE / np.linalg.norm(line, axis=1)[:, None], f)
            k = near.argmin(1); tri[s:s + step] = k; t[s:s + step] = f[np.arange(len(k)), k]
        return t, tri

    def nearest(self, p):
        """(distance, object ref) of the closest triangle."""
        h = self.n @ p - self.d
        q = p - h[:, None] * self.n
        inside = np.ones(len(h), bool); dist = np.full(len(h), np.inf)
        for k, e in enumerate(self.edge):
            u = self.v[:, k]
            inside &= (np.cross(e, q - u) * self.n).sum(1) >= 0
            t = np.clip(((p - u) * e).sum(1) / (e * e).sum(1), 0, 1)
            dist = np.minimum(dist, np.linalg.norm(p - u - t[:, None] * e, axis=1))
        dist = np.where(inside, np.abs(h), dist)
        i = int(dist.argmin())
        return float(dist[i]), self.refs[i]


class LineTracer:
    """PhLine::GetBspCollision for many lines at once."""
    MAX_PORTALS = 64

    def __init__(self, scene: ccf.Scene):
        self.rooms = {r.ref: _Walls(bsp.collidable_triangles(scene, r), scene.objects) for r in scene.rooms}

    def blocked(self, a, b, room):
        """Which of the lines a[i] -> b[i] hit something solid, a[i] being in the room with ref room[i]."""
        a = np.array(a, dtype=float); b = np.array(b, dtype=float); room = np.array(room, dtype=np.int64)
        out = np.zeros(len(a), bool); todo = np.arange(len(a))
        for _ in range(self.MAX_PORTALS):
            again = []
            for ref in np.unique(room[todo]):
                walls = self.rooms.get(int(ref))
                if walls is None: continue              # no room: nothing to hit
                i = todo[room[todo] == ref]
                t, tri = walls.first_hit(a[i], b[i])
                i, t, tri = i[np.isfinite(t)], t[np.isfinite(t)], tri[np.isfinite(t)]
                if not len(i): continue
                beyond = walls.beyond[tri]
                out[i[beyond == -1]] = True
                # through a portal: go on from there in the room behind it
                i, t, beyond = i[beyond != -1], t[beyond != -1], beyond[beyond != -1]
                a[i] += t[:, None] * (b[i] - a[i]); room[i] = beyond
                again.append(i)
            todo = np.concatenate(again) if again else todo[:0]
            if not len(todo): break
        return out


def unreachable_points(scene: ccf.Scene) -> List[Unreachable]:
    """The points outside the largest group of connected points; the level only loads when there are none."""
    nulls = [n for n in scene.nulls if n.data and n.data[:4] in PATH_TAGS]
    if len(nulls) < 2: return []
    tracer = LineTracer(scene)
    pos = np.array([n.pos for n in nulls], dtype=float); room = np.array([n.room_ref for n in nulls], dtype=np.int64)

    def linked(i, others):
        one = np.repeat(pos[i:i + 1], len(others), 0)
        others = others[~tracer.blocked(one, pos[others], np.full(len(others), room[i]))]
        return others[~tracer.blocked(pos[others], one[:len(others)], room[others])]

    left = np.ones(len(nulls), bool); groups = []
    while left.any():
        todo = [int(left.argmax())]; left[todo[0]] = False; group = []
        while todo:
            i = todo.pop(); group.append(i)
            new = linked(i, np.nonzero(left)[0])
            left[new] = False; todo += new.tolist()
        groups.append(group)
    groups.sort(key=len, reverse=True)
    names = {o.ref: o.name for o in scene.objects}
    out = []
    for i in sorted(i for g in groups[1:] for i in g):
        u = Unreachable(nulls[i].name, PATH_TAGS[nulls[i].data[:4]])
        walls = tracer.rooms.get(int(room[i]))
        if walls is not None and len(walls.v):
            u.distance, ref = walls.nearest(pos[i]); u.wall = names.get(ref)
        out.append(u)
    return out


def describe(points: List[Unreachable], limit: int = 15) -> List[str]:
    """Messages for Tools > Validate."""
    if not points: return []
    out = [f"ERROR: {len(points)} point(s) cannot be reached, so the game will return to the menu instead of starting the level. "
           "Each needs a clear straight line to another connected point:"]
    for u in points[:limit]:
        out.append(f"   {u.kind} '{u.name}'" + (f", {u.distance:.2f} m from '{u.wall}'" if u.wall else ""))
    if len(points) > limit: out.append(f"   ... and {len(points) - limit} more")
    return out
