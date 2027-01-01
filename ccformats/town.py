"""
Build a complete Pickup Express town folder from a scene IR (see model.py), normally read from an .obj.

    Towns/<Name>/<Name>-<mode>.ccf|.ccm|.tcfg     level, material table, config
    Towns/<Name>/Backdrop.ccf                     sky
    Towns/<Name>/Textures/*.gti
    Towns/<Name>/Images-<mode>/map|icon128|icon256|preview.gti

Pickup.exe scans Towns/*/*.tcfg.  The folder is the town name, the text after the first '-' of the file name is
the game mode, and every file is opened as Towns/<Name>/<Name>-<mode>.*, so the prefix must equal the folder name
and the name cannot contain '-'.

What an ordinary .obj lacks is filled in: collision (everything, unless names carry suffixes), a named room (the
engine keeps collision trees per named room), driveable friction, textures, a sun, sky, minimap, menu pictures and
game points (spawn, pickup, drop, fuel, ai) spread over the largest connected driveable surface.
"""
from __future__ import annotations
import base64, io, math, os, re, shutil, sys, tempfile, threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import bsp, ccf, ccm, gti, model, objio
from .constants import MATERIAL_TYPE_IDS
from .model import IRLight, IRMaterial, IRMesh, IRObject, IRPoint, IRScene
from .tcfg import TownConfig

MODES = ("express", "bomb", "stunt")
ROOM = "town"
WATER = MATERIAL_TYPE_IDS["water"]
IMAGE_EXT = (".png", ".tga", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff")

#: package groups of the shipped shops
SHOPS = [["tv", "dvd", "sonymd", "mp3", "video", "pandvd"],
         ["korv", "philips", "polar", "heinz", "aqua", "aftonbladet", "crunchy"],
         ["puma_A", "puma_B", "dextrosol", "dexgum"],
         ["GBshots", "estrella", "aftonbladet", "pippi2", "mer", "bocadillos", "lazer", "bilbatteri", "wheel"]]

#: generated points: kind -> (wanted count, wanted spacing, height above ground); from the shipped towns
POINT_RULES = {"spawn": (8, 40.0, 2.4), "fuel": (3, 80.0, 0.6), "pickup": (16, 20.0, 0.5),
               "drop": (24, 20.0, 0.5), "ai": (150, 14.0, 0.7)}


class TownError(Exception):
    """The input cannot become a town; the message is meant for the user."""


@dataclass
class Options:
    name: str = ""
    modes: Sequence[str] = ("express",)
    scale: float = 1.0
    fit: float = 0.0                    # scale so that the longest horizontal side has this length
    up: str = "y"
    center: bool = False
    flip: bool = False
    collision: str = "auto"             # auto / all / names
    points: bool = True
    sun: bool = True
    friction: float = 1.0
    max_texture: int = 256
    max_faces: int = 500                # split meshes above this size (shipped maximum: 511)
    texture_dirs: List[str] = field(default_factory=list)
    game: Optional[str] = None          # used to look up .gti textures that have no image file
    description: str = "Created with pickup-express-tools"
    music: int = 5
    view_distance: float = 150.0
    fuel_price: float = 2.0
    force: bool = False


@dataclass
class Report:
    folder: str = ""
    info: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def check_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_ ]{0,30}(?<! )", name):
        raise TownError(f"invalid town name {name!r}: use 1-31 letters, digits, '_' or spaces ('-' would break the game's file lookup)")
    return name


# ----------------------------------------------------------------------------------------------
# geometry
# ----------------------------------------------------------------------------------------------
def _all_nodes(ir: IRScene): return [*ir.objects, *ir.points, *ir.lights]


def _world_verts(o: IRObject) -> np.ndarray:
    v = np.array(o.mesh.verts, float).reshape(-1, 3) * o.scale
    return v @ np.array(o.matrix) + np.array(o.pos)


def _bounds(ir: IRScene) -> Tuple[np.ndarray, np.ndarray]:
    objs = [o for o in ir.objects if o.mesh.faces and not o.backdrop] or [o for o in ir.objects if o.mesh.faces]
    if not objs:
        raise TownError("the .obj contains no faces")
    v = np.concatenate([_world_verts(o)[np.unique(np.array(o.mesh.faces))] for o in objs])
    if not np.isfinite(v).all():
        raise TownError("the .obj contains vertices that are not finite numbers")
    return v.min(0), v.max(0)


def _transform(ir: IRScene, opt: Options, rep: Report):
    def apply(fn_pos, fn_dir, k=1.0):
        for o in ir.objects:                            # OBJ objects are stored in world space already
            o.mesh.verts = [fn_pos(v) for v in o.mesh.verts]
            o.mesh.normals = [n and fn_dir(n) for n in o.mesh.normals]
        for n in ir.points + ir.lights: n.pos = fn_pos(n.pos)
        for l in ir.lights: l.range_a *= k; l.range_b *= k
    if opt.up == "z":
        def turn(v): return (v[0], -v[2], v[1])         # OBJ (x, y, z) -> (x, z, -y), seen after the importer's z flip
        apply(turn, turn)
    if opt.flip:
        for o in ir.objects:
            m = o.mesh
            m.faces = [f[::-1] for f in m.faces]
            m.face_uvs = [u and u[::-1] for u in m.face_uvs]
            m.normals = [n and tuple(-x for x in n) for n in m.normals]
    lo, hi = _bounds(ir)
    k = opt.fit / max(hi[0] - lo[0], hi[2] - lo[2], 1e-9) if opt.fit else opt.scale
    if k != 1.0:
        apply(lambda v: (v[0] * k, v[1] * k, v[2] * k), lambda n: n, k)
    if opt.center:
        lo, hi = _bounds(ir); cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
        apply(lambda v: (v[0] - cx, v[1], v[2] - cz), lambda n: n)
    lo, hi = _bounds(ir); size = hi - lo
    rep.info.append("size %.1f x %.1f units, height %.1f (a car is about 1.8 x 4.4)" % (size[0], size[2], size[1]))
    if max(size[0], size[2]) < 60:
        rep.warnings.append("the town is very small compared with a car; consider --scale or --fit 500")
    if max(size[0], size[2]) > 3000:
        rep.warnings.append("the town is far larger than the shipped ones (about 700 units); consider --scale or --fit 700")
    if size[1] > 1.5 * max(size[0], size[2]):
        rep.warnings.append("the town is taller than it is wide; if the model has Z up use --up z")
    if np.abs([lo, hi]).max() > 5000:
        rep.warnings.append("the town lies far from the origin, which costs precision; use --center")


def _clean_mesh(o: IRObject) -> int:
    """Drop zero-area faces, give faces without normals flat ones and shift UVs near 0. Returns dropped faces."""
    m = o.mesh
    keep = [i for i, f in enumerate(m.faces) if model.face_normal(*(m.verts[j] for j in f)) != (0.0, 0.0, 0.0)]
    dropped = len(m.faces) - len(keep)
    if dropped:
        o.mesh = m = model._extract_faces(o, keep).mesh
    if any(n is None for n in m.normals):
        out = IRMesh(face_mats=m.face_mats, face_uvs=m.face_uvs, face_colors=m.face_colors, vampire=m.vampire)
        remap: Dict[tuple, int] = {}
        for f in m.faces:
            fn = model.face_normal(*(m.verts[j] for j in f)); idx = []
            for j in f:
                n = m.normals[j] or fn
                key = (j, tuple(round(x, 2) + 0.0 for x in n))
                if key not in remap:
                    remap[key] = len(out.verts); out.verts.append(m.verts[j]); out.normals.append(n)
                idx.append(remap[key])
            out.faces.append(tuple(idx))
        o.mesh = m = out
    for i, uv in enumerate(m.face_uvs):
        if uv:
            du, dv = (math.floor(min(c[a] for c in uv) + 1e-4) for a in (0, 1))
            if du or dv: m.face_uvs[i] = tuple((u - du, v - dv) for u, v in uv)
    return dropped


def _split_large(ir: IRScene, limit: int):
    """Cut big meshes into compact pieces so the engine can cull them separately."""
    parents = {n.parent for n in _all_nodes(ir) if n.parent}
    out: List[IRObject] = []
    for o in ir.objects:
        if limit <= 0 or len(o.mesh.faces) <= limit or o.portal or o.backdrop or o.key in parents:
            out.append(o); continue
        c = np.array(o.mesh.verts)[np.array(o.mesh.faces)].mean(1)
        todo = [np.arange(len(c))]; parts = []
        while todo:
            idx = todo.pop()
            if len(idx) <= limit: parts.append(idx); continue
            idx = idx[np.argsort(c[idx, int(np.ptp(c[idx], axis=0).argmax())], kind="stable")]
            todo += [idx[len(idx) // 2:], idx[:len(idx) // 2]]
        for k, idx in enumerate(parts):
            p = model._extract_faces(o, sorted(int(i) for i in idx))
            p.name = f"{o.name}_{k + 1}"; p.key = f"{o.key}_{k + 1}"
            out.append(p)
    ir.objects = out


def _setup_objects(ir: IRScene, opt: Options, rep: Report):
    ir.objects = [o for o in ir.objects if o.mesh.faces]
    dropped = sum(_clean_mesh(o) for o in ir.objects)
    ir.objects = [o for o in ir.objects if o.mesh.faces]
    if dropped: rep.warnings.append(f"dropped {dropped} faces without area")
    town = [o for o in ir.objects if not o.backdrop]
    if not town: raise TownError("the .obj contains no usable faces besides the backdrop")
    tagged = any(o.collision or o.surface for o in town)
    everything = opt.collision == "all" or (opt.collision == "auto" and not tagged)
    if everything:
        for o in town:
            if not o.nocollision: o.collision = True
    solid = sum(o.collision or bool(o.surface) for o in town)
    rep.info.append(f"{len(town)} objects, {sum(len(o.mesh.faces) for o in town)} triangles, {solid} objects collidable"
                    + (" (no name suffixes found: everything is solid)" if everything and opt.collision == "auto" else ""))
    if not solid: raise TownError("nothing is collidable, cars would fall through; use --collision all or name objects '...-collision'")
    if not any(ir.rooms) and not any(n.room for n in _all_nodes(ir)):
        # The engine's unnamed room 0 carries no collision tree in any shipped town
        ir.rooms = ["", ROOM]
        for n in ir.objects + ir.points: n.room = ROOM
    _split_large(ir, opt.max_faces)


# ----------------------------------------------------------------------------------------------
# materials and textures
# ----------------------------------------------------------------------------------------------
def _find_image(m: IRMaterial, ref: Optional[str], base: str, dirs: List[str]):
    """PIL image for a map_* reference (path, bare name or data: URI), or None."""
    from PIL import Image
    if ref and ref.startswith("data:"):
        head, _, data = ref.partition(",")
        if ";base64" not in head: raise TownError(f"material {m.name}: only base64 data: textures are supported")
        try: return Image.open(io.BytesIO(base64.b64decode(data)))
        except Exception as e: raise TownError(f"material {m.name}: the embedded texture cannot be read ({e})")
    ref = (ref or m.texture or "").replace("\\", "/")
    if not ref: return None
    name = os.path.basename(ref); stem, ext = os.path.splitext(name)
    names = [name] if ext.lower() in IMAGE_EXT else []
    names += [stem + e for e in IMAGE_EXT] + [name + e for e in IMAGE_EXT]
    for p in [os.path.join(base, ref)] + [os.path.join(d, n) for d in dirs for n in names]:
        if os.path.isfile(p) and os.path.splitext(p)[1].lower() in IMAGE_EXT:
            try:
                im = Image.open(p); im.load(); return im
            except Exception as e: raise TownError(f"material {m.name}: cannot read texture {p} ({e})")
    return None


def _pow2(n: int, limit: int) -> int:
    return max(8, min(limit, 2 ** round(math.log2(max(1, n)))))


def _prepare_image(im, limit: int):
    im = im.convert("RGBA"); w, h = im.size
    k = min(1.0, limit / max(w, h)); size = (_pow2(round(w * k), limit), _pow2(round(h * k), limit))
    return im.resize(size) if size != im.size else im


def _setup_materials(ir: IRScene, opt: Options, base: str, tex_out: str, rep: Report) -> Dict[str, tuple]:
    """Write Textures/*.gti, fill in material settings; returns the average colour of every material."""
    from PIL import Image
    os.makedirs(tex_out, exist_ok=True)
    used = sorted({n for o in ir.objects for n in o.mesh.face_mats})
    dirs = [d for d in [*opt.texture_dirs, base, os.path.join(base, "textures")] if os.path.isdir(d)]
    game_dirs: List[str] = []
    if opt.game:
        towns = os.path.join(opt.game, "Towns")
        game_dirs = [os.path.join(opt.game, "General", "Textures"), os.path.join(opt.game, "Posters")]
        if os.path.isdir(towns): game_dirs += [os.path.join(towns, t, "Textures") for t in sorted(os.listdir(towns))]
        game_dirs = [d for d in game_dirs if os.path.isdir(d)]
    names: Dict[str, object] = {}; colours: Dict[str, tuple] = {}; missing = []; plain = 0
    def unique(want: str, ident) -> Tuple[str, bool]:
        s = re.sub(r"[^A-Za-z0-9_]+", "_", want).strip("_")[:24] or "texture"; n = s; i = 1
        while names.get(n.lower(), ident) != ident: i += 1; n = f"{s}_{i}"
        new = n.lower() not in names; names[n.lower()] = ident
        return n, new
    for mn in used:
        m = ir.material(mn); src = m.source; cc = src.get("cc")
        ref = src.get("map_Kd")
        im = _find_image(m, ref, base, dirs)
        shipped = None if im or not m.texture else objio._find_texture(m.texture, game_dirs)
        opacity = src.get("d", 1.0)
        if im is not None:
            mask = _find_image(m, src["map_d"], base, dirs) if src.get("map_d") and src["map_d"] != ref else None
            im = im.convert("RGBA")
            if mask is not None and im.getchannel("A").getextrema()[0] == 255:
                im.putalpha(mask.convert("L").resize(im.size))
            im = _prepare_image(im, opt.max_texture)
            m.texture, new = unique(m.texture or mn, ("image", im.size, im.tobytes()))
        elif shipped:
            with open(shipped, "rb") as fh: raw = fh.read()
            im = gti.GtiFile.from_bytes(raw).to_pil()
            m.texture, new = unique(m.texture, ("gti", raw))
            if new: shutil.copyfile(shipped, os.path.join(tex_out, m.texture + ".gti")); new = False
        else:
            if ref or cc and m.texture: missing.append(f"{mn} ({ref if ref else m.texture})")
            plain += 1
            kd = m.color_a if src.get("defined") else (0.6, 0.6, 0.6)
            rgb = tuple(int(255 * min(1.0, max(0.0, c)) + 0.5) for c in kd)
            im = Image.new("RGBA", (16, 16), rgb + (255,))
            m.texture, new = unique("col_%02x%02x%02x" % rgb, ("colour", rgb))
        if new: gti.GtiFile.from_pil(im).save(os.path.join(tex_out, m.texture + ".gti"))
        px = np.asarray(im.convert("RGBA"), float).reshape(-1, 4); a = px[:, 3:] + 1e-3
        colours[mn] = tuple((px[:, :3] * a).sum(0) / a.sum())
        if not cc:
            # lit texture with an even base brightness; the colour itself is in the texture
            m.color_a = (0.6, 0.6, 0.6); m.color_b = (1.0, 1.0, 1.0); m.f = 1.0
            m.mode, m.blend, m.flags = 1, 1, 3 if px[:, 3].min() < 255 else 0
            m.friction = opt.friction; m.mtype = model.parse_name(mn).surface
            if opacity < 0.99: rep.warnings.append(f"material {mn} is see-through (d {opacity:g}); the engine will draw it opaque")
    rep.info.append(f"{len(used)} materials, {len(names)} textures" + (f" ({plain} materials use a plain colour)" if plain else ""))
    if missing: rep.warnings.append("texture image not found, using the plain colour: " + ", ".join(missing[:8]) + (f" and {len(missing) - 8} more" if len(missing) > 8 else ""))
    return colours


# ----------------------------------------------------------------------------------------------
# top view: height field for point placement, minimap and menu pictures
# ----------------------------------------------------------------------------------------------
class TopView:
    """Highest surface under every cell of a grid (row 0 = north = +z), as triangle numbers and heights."""

    def __init__(self, tris: np.ndarray, x0: float, z1: float, cell: float, w: int, h: int):
        self.x0, self.z1, self.cell = x0, z1, cell
        self.height = np.full((h, w), -np.inf); self.tri = np.full((h, w), -1, int)
        px = (tris[:, :, 0] - x0) / cell - 0.5; py = (z1 - tris[:, :, 2]) / cell - 0.5
        for t in range(len(tris)):
            (ax, bx, cx), (ay, by, cy) = px[t], py[t]
            i0, i1 = max(0, math.ceil(min(ax, bx, cx))), min(w - 1, math.floor(max(ax, bx, cx)))
            j0, j1 = max(0, math.ceil(min(ay, by, cy))), min(h - 1, math.floor(max(ay, by, cy)))
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if i0 > i1 or j0 > j1 or abs(d) < 1e-12: continue
            X = np.arange(i0, i1 + 1)[None, :]; Y = np.arange(j0, j1 + 1)[:, None]
            u = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / d
            v = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / d
            y = u * tris[t, 0, 1] + v * tris[t, 1, 1] + (1 - u - v) * tris[t, 2, 1]
            H = self.height[j0:j1 + 1, i0:i1 + 1]
            hit = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (y > H)
            H[hit] = y[hit]; self.tri[j0:j1 + 1, i0:i1 + 1][hit] = t

    def world(self, j: int, i: int) -> Tuple[float, float, float]:
        return (self.x0 + (i + 0.5) * self.cell, float(self.height[j, i]), self.z1 - (j + 0.5) * self.cell)


@dataclass
class Soup:
    tris: np.ndarray; normals: np.ndarray; solid: np.ndarray; water: np.ndarray
    mats: List[str]; rooms: List[str]


def _soup(ir: IRScene) -> Soup:
    T, solid, water, mats, rooms = [], [], [], [], []
    for o in ir.objects:
        if o.portal or o.backdrop: continue
        T.append(_world_verts(o)[np.array(o.mesh.faces)]); n = len(o.mesh.faces)
        solid += [bool(o.collision or o.surface)] * n; mats += o.mesh.face_mats; rooms += [o.room] * n
        water += [WATER in (o.surface, ir.materials[x].mtype) for x in o.mesh.face_mats]
    T = np.concatenate(T); N = -np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 1])     # outward, see model.face_normal
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-20)
    return Soup(T, N, np.array(solid), np.array(water), mats, rooms)


def _largest_area(ok: np.ndarray, height: np.ndarray, step: float) -> np.ndarray:
    """Largest 4-connected region of `ok` cells whose neighbours differ by at most `step` in height."""
    h, w = ok.shape; label = np.zeros((h, w), int); best = (0, 0); cur = 0
    H = height.tolist(); L = np.where(ok, 0, -1).tolist()
    for j in range(h):
        for i in range(w):
            if L[j][i]: continue
            cur += 1; L[j][i] = cur; stack = [(j, i)]; n = 0
            while stack:
                a, b = stack.pop(); n += 1
                for c, d in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
                    if 0 <= c < h and 0 <= d < w and L[c][d] == 0 and abs(H[c][d] - H[a][b]) <= step:
                        L[c][d] = cur; stack.append((c, d))
            best = max(best, (n, cur))
    label = np.array(L)
    return label == best[1] if best[0] else np.zeros_like(ok)


def _add_points(ir: IRScene, soup: Soup, rep: Report):
    have = {p.kind for p in ir.points}
    want = [k for k in POINT_RULES if k not in have]
    if not want: return
    idx = np.nonzero(soup.solid)[0]; tris = soup.tris[idx]
    lo, hi = tris.min((0, 1)), tris.max((0, 1))
    cell = max(2.0, max(hi[0] - lo[0], hi[2] - lo[2]) / 400)
    view = TopView(tris, lo[0], hi[2], cell, max(1, math.ceil((hi[0] - lo[0]) / cell)), max(1, math.ceil((hi[2] - lo[2]) / cell)))
    t = idx[view.tri]                                   # -1 cells are masked out below
    ok = (view.tri >= 0) & (soup.normals[t, 1] > 0.8) & ~soup.water[t]
    if not ok.any():
        hint = " (its upward surfaces face down: try --flip)" if (soup.normals[idx, 1] < -0.8).sum() else ""
        raise TownError("no driveable ground found for the start points" + hint)
    area = _largest_area(ok, view.height, 0.75 * cell)
    inner = area                                        # keep 8 units from walls and edges, less where streets are narrow
    for _ in range(math.ceil(8 / cell)):
        e = np.pad(inner, 1); e = e[1:-1, 1:-1] & e[:-2, 1:-1] & e[2:, 1:-1] & e[1:-1, :-2] & e[1:-1, 2:]
        if e.sum() < max(1, 0.25 * area.sum()): break
        inner = e
    cells = np.argwhere(inner); ground = np.array([view.world(j, i) for j, i in cells])
    flat = soup.normals[t[cells[:, 0], cells[:, 1]], 1] > 0.97
    spots = {}; taken = np.full(len(ground), np.inf)    # distance to the nearest spawn/fuel/pickup/drop
    names = {p.name for p in ir.points}
    for kind in want:
        count, gap, up = POINT_RULES[kind]
        pool = np.nonzero(flat)[0] if flat.sum() >= count else np.arange(len(ground))
        P = ground[pool]
        # farthest-point sampling, starting near the middle; AI nodes ignore the other kinds
        near = np.full(len(P), np.inf) if kind == "ai" else taken[pool].copy()
        k = int(np.linalg.norm(P - np.median(P, axis=0), axis=1).argmin()) if np.isinf(near).all() else int(near.argmax())
        chosen = []
        while len(chosen) < count:
            chosen.append(k); near = np.minimum(near, np.linalg.norm(P - P[k], axis=1)); k = int(near.argmax())
            if near[k] < gap and (kind != "spawn" or len(chosen) >= 4 or near[k] < 8): break
        spots[kind] = len(chosen)
        for q, k in enumerate(chosen):
            x, y, z = (float(c) for c in P[k])
            if kind != "ai": taken = np.minimum(taken, np.linalg.norm(ground - P[k], axis=1))
            n = q + 1
            while f"{kind}{n}" in names: n += 1
            names.add(f"{kind}{n}")
            j, i = cells[pool[k]]
            ir.points.append(IRPoint(name=f"{kind}{n}", key=f"{kind}{n}", kind=kind, pos=(x, y + up, z), room=soup.rooms[t[j, i]],
                                     enabled=0 if kind == "drop" else 1, packages_a=list(SHOPS[q % len(SHOPS)]) if kind == "pickup" else []))
    rep.info.append("generated points: " + ", ".join(f"{n} {k}" for k, n in spots.items()))
    if spots.get("spawn", 4) < 4: rep.warnings.append("room for only %d spawn point(s); the town may be too small (see --scale)" % spots["spawn"])


def _render(soup: Soup, colours: Dict[str, tuple], w: int, h: int, cover: bool, margin: int = 0):
    """RGBA picture from above. cover: fill the frame, else show everything. Returns image, x0, z1, cell."""
    from PIL import Image
    lo, hi = soup.tris.min((0, 1)), soup.tris.max((0, 1)); sx, sz = max(hi[0] - lo[0], 1e-6), max(hi[2] - lo[2], 1e-6)
    cell = (min if cover else max)(sx / (w - 2 * margin), sz / (h - 2 * margin))
    x0 = (lo[0] + hi[0]) / 2 - w * cell / 2; z1 = (lo[2] + hi[2]) / 2 + h * cell / 2
    v = TopView(soup.tris, x0, z1, cell / 2, w * 2, h * 2)               # 2x2 samples per pixel
    base = np.array([colours[m] for m in soup.mats])
    light = 0.55 + 0.45 * np.clip(np.abs(soup.normals @ np.array([-0.35, 0.87, 0.35])), 0, 1)
    img = np.zeros((h * 2, w * 2, 4)); hit = v.tri >= 0
    img[hit, :3] = (base * light[:, None])[v.tri[hit]]; img[hit, 3] = 255
    im = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGBA")
    return im.resize((w, h), Image.Resampling.BOX), x0, z1, cell


# ----------------------------------------------------------------------------------------------
# sky
# ----------------------------------------------------------------------------------------------
def _sky_scene(ir: IRScene) -> Tuple[ccf.Scene, bool]:
    """Backdrop.ccf: the objects named *-backdrop, or a generated dome. Same structure as the shipped files."""
    own = [o for o in ir.objects if o.backdrop]
    sky = IRScene(); sky.ensure_room("")
    sky.points.append(IRPoint(name="backdrop", key="backdrop"))
    if own:
        ir.objects = [o for o in ir.objects if not o.backdrop]
        for o in own:
            for mn in o.mesh.face_mats: sky.materials[mn] = ir.materials[mn]
    else:
        m = IRMesh(); seg, rings, R = 16, 6, 337.0
        def vert(r, s):
            el = math.radians(-20 + 110 * r / rings); az = 2 * math.pi * s / seg
            return (R * math.cos(el) * math.cos(az), 260 * math.sin(el), R * math.cos(el) * math.sin(az))
        def corner(r, s): return r * (seg + 1) + s
        for r in range(rings + 1):
            for s in range(seg + 1):
                p = vert(r, s); m.verts.append(p); m.normals.append(model.normalize(tuple(-c for c in p)))
        for r in range(rings):
            for s in range(seg):
                for f in (((r, s), (r + 1, s), (r + 1, s + 1)), ((r, s), (r + 1, s + 1), (r, s + 1))):
                    idx = tuple(corner(*c) for c in f)
                    n = model.face_normal(*(m.verts[i] for i in idx))
                    if n == (0.0, 0.0, 0.0) or len({m.verts[i] for i in idx}) < 3: continue
                    uv = tuple((c[1] / seg, 0.99 - 0.98 * c[0] / rings) for c in f)
                    if model.dot(n, m.verts[idx[0]]) > 0: idx, uv = idx[::-1], uv[::-1]        # seen from inside
                    m.faces.append(idx); m.face_uvs.append(uv); m.face_mats.append("sky"); m.face_colors.append(None)
        sky.materials["sky"] = IRMaterial("sky", "sky_gradient", (1.0, 1.0, 1.0), (1.0, 1.0, 1.0), mode=1)
        own = [IRObject(name="sky", key="sky", mesh=m, backdrop=True)]
    for o in own: o.parent, o.room, o.static, o.collision, o.surface = "backdrop", "", 0, False, 0
    sky.objects = own
    return model.ir_to_scene(sky, build_bsp=False), "sky" in sky.materials and sky.materials["sky"].texture == "sky_gradient"


def _sky_texture() -> gti.GtiFile:
    t = np.linspace(0, 1, 128)[:, None]                 # 0 = zenith, 1 = below the horizon
    rgb = np.array([70, 120, 190]) * (1 - t) + np.array([205, 220, 232]) * t
    a = np.full((128, 32, 4), 255, np.uint8); a[:, :, :3] = np.round(rgb)[:, None, :]
    return gti.GtiFile.from_rgba(a)


# ----------------------------------------------------------------------------------------------
# build
# ----------------------------------------------------------------------------------------------
def verify(folder: str, name: str, modes: Sequence[str]) -> List[str]:
    """Re-read a written town and return a list of problems."""
    bad: List[str] = []
    have = {f.lower() for f in os.listdir(os.path.join(folder, "Textures"))}
    levels = [os.path.join(folder, f"{name}-{m}.ccf") for m in modes]
    distinct: Dict[bytes, str] = {}                     # the modes usually share one level: check it once
    for path in levels:
        with open(path, "rb") as fh: distinct.setdefault(fh.read(), path)
    for path in [*distinct.values(), os.path.join(folder, "Backdrop.ccf")]:
        sc = ccf.Scene.load(path); fn = os.path.basename(path); refs = sc.ref_map()
        for m in sc.materials:
            if not m.texture or m.texture.lower() + ".gti" not in have: bad.append(f"{fn}: texture {m.texture} of material {m.name} is missing")
        for o in sc.objects:
            if sc.mesh_by_ref(o.mesh_ref) is None or o.room_ref not in refs: bad.append(f"{fn}: object {o.name} has a broken reference")
        if fn == "Backdrop.ccf": continue
        roots = [r for room in sc.rooms if room.static_bsp for r in room.static_bsp.roots]
        if not roots: bad.append(f"{fn}: no collision tree")
        for r in roots:
            st = bsp.validate_tree(r)
            if st["misplaced"]: bad.append(f"{fn}: {st['misplaced']} of {st['polys']} collision polygons are on the wrong side of the tree")
        kinds = {model.parse_point_data(n.data)["kind"] for n in sc.nulls}
        if "spawn" not in kinds: bad.append(f"{fn}: no spawn point, the game cannot start this town")
    for m in modes:
        TownConfig.load(os.path.join(folder, f"{name}-{m}.tcfg"))
        for i in ("map", "icon128", "icon256", "preview"): gti.GtiFile.load(os.path.join(folder, f"Images-{m}", i + ".gti")).best()
    return bad


def _build(ir: IRScene, base: str, tmp: str, opt: Options, rep: Report, log):
    _transform(ir, opt, rep)
    _setup_objects(ir, opt, rep)
    log("converting textures")
    tex = os.path.join(tmp, "Textures")
    colours = _setup_materials(ir, opt, base, tex, rep)
    sky, generated = _sky_scene(ir)
    if generated: _sky_texture().save(os.path.join(tex, "sky_gradient.gti"))
    sky.save(os.path.join(tmp, "Backdrop.ccf"))
    soup = _soup(ir)
    down = np.linalg.norm(np.cross(soup.tris[:, 1] - soup.tris[:, 0], soup.tris[:, 2] - soup.tris[:, 0]), axis=1)
    if down[soup.normals[:, 1] < -0.8].sum() > down[soup.normals[:, 1] > 0.8].sum():
        rep.warnings.append("more surface faces down than up; if the ground is invisible or not solid use --flip")
    if opt.points: _add_points(ir, soup, rep)
    if not any(p.kind == "spawn" for p in ir.points):
        rep.warnings.append("there is no spawn point: the game cannot start this town until one is added")
    if opt.sun and not ir.lights:
        ir.lights.append(IRLight(name="sun", key="sun", pos=(230.0, 530.0, 360.0), color=(1.0, 1.0, 0.957), range_a=100000.0, range_b=100000.0))
    log("building the collision tree")
    sc = model.ir_to_scene(ir)
    table = ccm.MaterialTable.from_scene(sc)

    log("drawing the map and menu pictures")
    ext = np.ptp(soup.tris.reshape(-1, 3), axis=0); k = 192 / max(ext[0], ext[2], 1e-6)
    mw, mh = (max(32, round(ext[a] * k) + 8) for a in (0, 2))
    minimap, x0, z1, cell = _render(soup, colours, mw, mh, cover=False, margin=4)
    pictures = {"map": minimap}
    for n, w, h in (("icon128", 98, 64), ("icon256", 229, 150), ("preview", 99, 59)):
        im = _render(soup, colours, w, h, cover=True)[0]
        from PIL import Image
        bg = Image.new("RGBA", im.size, (40, 52, 64, 255)); bg.alpha_composite(im); pictures[n] = bg
    encoded = {n: gti.GtiFile.from_pil(im, mipmaps=False) for n, im in pictures.items()}
    for mode in opt.modes:
        stem = os.path.join(tmp, f"{opt.name}-{mode}")
        sc.save(stem + ".ccf"); table.save(stem + ".ccm")
        # pixel x = world x * scale + offset, pixel y = -world z * scale + offset (axes swapped, y negated)
        TownConfig(int(mode == "express"), int(mode == "stunt"), int(mode == "bomb"), (1 / cell, 1 / cell), (-x0 / cell, z1 / cell),
                   opt.music, 0, 1, 1, opt.view_distance, opt.fuel_price, opt.description).save(stem + ".tcfg")
        d = os.path.join(tmp, f"Images-{mode}"); os.makedirs(d, exist_ok=True)
        for n, g in encoded.items(): g.save(os.path.join(d, n + ".gti"))
    log("checking the result")
    bad = verify(tmp, opt.name, opt.modes)
    fatal = [b for b in bad if "no spawn point" not in b]
    if fatal: raise TownError("the generated town failed its check:\n  " + "\n  ".join(fatal[:20]))


def build_town(obj_path: str, out_dir: str, opt: Options, log=lambda s: None) -> Report:
    """Convert obj_path to the folder out_dir/<opt.name>.  Nothing is left behind when it fails."""
    check_name(opt.name)
    unknown = set(opt.modes) - set(MODES)
    if unknown or not opt.modes: raise TownError("unknown game mode " + ", ".join(sorted(unknown)))
    if not os.path.isfile(obj_path): raise TownError(f"{obj_path} does not exist")
    dst = os.path.join(out_dir, opt.name); rep = Report(folder=dst)
    if os.path.exists(dst) and not opt.force:
        raise TownError(f"{dst} already exists; choose another --name or use --force to overwrite files in it")
    log("reading " + obj_path)
    try: ir = objio.import_obj(obj_path)
    except (ValueError, IndexError) as e: raise TownError(f"{obj_path} is not a valid .obj ({e})")
    os.makedirs(out_dir, exist_ok=True)
    err: List[BaseException] = []
    def work():
        try: _build(ir, os.path.dirname(os.path.abspath(obj_path)), tmp, opt, rep, log)
        except BaseException as e: err.append(e)
    # collision trees are written recursively and can be deep for terrain-like models
    old_limit, old_stack = sys.getrecursionlimit(), threading.stack_size(128 * 1024 * 1024)
    tmp = tempfile.mkdtemp(prefix=".obj2town-", dir=out_dir)
    sys.setrecursionlimit(max(old_limit, 50000))
    try:
        th = threading.Thread(target=work); th.start(); th.join()
        if err: raise err[0]
        shutil.copytree(tmp, dst, dirs_exist_ok=True)
    finally:
        threading.stack_size(old_stack); sys.setrecursionlimit(old_limit)
        shutil.rmtree(tmp, ignore_errors=True)
    return rep
