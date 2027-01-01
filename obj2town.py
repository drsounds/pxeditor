#!/usr/bin/env python
"""
obj2town - turn one .obj file into a complete Pickup Express town.

  python obj2town.py city.obj --name MyTown
  python obj2town.py city.obj --name MyTown -o "<game folder>/Towns" --modes express,bomb

Writes <out>/<name>/ with the level (.ccf incl. collision), .ccm, .tcfg, Backdrop.ccf, Textures/ and Images-<mode>/.
Put that folder into the game's Towns folder.

The .obj may be plain geometry from any modelling program.  Materials come from its .mtl or from material statements
embedded in the .obj; textures from image files or base64 "map_Kd data:image/png;base64,..." lines; materials without
a texture keep their Kd colour.  Object names may carry game data, for example:
  road-collision  lake-water  tree-nocollision  sky-backdrop  start-spawn  shop-pickup  home-drop  gas-fuel  node-ai
Without any collision suffix everything is solid.  Point kinds that are missing are generated.
"""
import argparse, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ccformats import town

DEFAULT_GAME = r"C:\Program Files\Addgames\Pickup Express"


def positive(s):
    v = float(s)
    if not 0 < v < float("inf"): raise argparse.ArgumentTypeError("must be a positive number")
    return v


def main(argv=None):
    ap = argparse.ArgumentParser(prog="obj2town", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("obj")
    ap.add_argument("-n", "--name", help="town name = folder name, without '-' (default: from the file name)")
    ap.add_argument("-o", "--out", default=".", help="folder that receives the town folder (default: current folder)")
    ap.add_argument("--force", action="store_true", help="overwrite files of an existing town folder")
    ap.add_argument("--modes", default="express", help="comma separated: express, bomb, stunt (default: express)")
    g = ap.add_argument_group("geometry")
    k = g.add_mutually_exclusive_group()
    k.add_argument("--scale", type=positive, default=1.0, help="multiply all coordinates (1 unit = 1 m)")
    k.add_argument("--fit", type=positive, default=0.0, metavar="SIZE", help="scale so that the longest horizontal side is SIZE (shipped towns: about 700)")
    g.add_argument("--up", choices=("y", "z"), default="y", help="up axis of the .obj (default: y)")
    g.add_argument("--center", action="store_true", help="move the town to the origin")
    g.add_argument("--flip", action="store_true", help="turn all faces around (inside-out models)")
    g.add_argument("--collision", choices=("auto", "all", "names"), default="auto",
                   help="auto: by name suffix, or everything if there are none; all: everything; names: suffixes only")
    g.add_argument("--friction", type=float, default=1.0, help="tyre friction of the surfaces (default: 1)")
    g.add_argument("--max-faces", type=int, default=500, help="split larger meshes (default: 500, 0 = never)")
    g = ap.add_argument_group("textures")
    g.add_argument("--textures", action="append", default=[], metavar="DIR", help="extra folder with texture images (repeatable)")
    g.add_argument("--max-texture", type=int, choices=(64, 128, 256, 512, 1024), default=256, help="largest texture side (default: 256)")
    g.add_argument("--game", default=DEFAULT_GAME if os.path.isdir(DEFAULT_GAME) else None, help="game folder, to find .gti textures named by the .obj")
    g = ap.add_argument_group("town")
    g.add_argument("--no-points", action="store_true", help="do not generate missing spawn/pickup/drop/fuel/ai points")
    g.add_argument("--no-sun", action="store_true", help="do not add a light when the .obj has none")
    g.add_argument("--description", default="Created with pickup-express-tools", help="up to 63 characters")
    g.add_argument("--music", type=int, default=5, help="CD track (shipped: 3-7, 0 = none)")
    g.add_argument("--view-distance", type=positive, default=150.0)
    g.add_argument("--fuel-price", type=float, default=2.0)
    a = ap.parse_args(argv)
    name = a.name or re.sub(r"[^A-Za-z0-9_ ]+", "_", os.path.splitext(os.path.basename(a.obj))[0]).strip("_ ")[:31].rstrip()
    opt = town.Options(name=name, modes=list(dict.fromkeys(m.strip().lower() for m in a.modes.split(",") if m.strip())), scale=a.scale, fit=a.fit,
                       up=a.up, center=a.center, flip=a.flip, collision=a.collision, points=not a.no_points, sun=not a.no_sun,
                       friction=a.friction, max_texture=a.max_texture, max_faces=a.max_faces, texture_dirs=a.textures, game=a.game,
                       description=a.description, music=a.music, view_distance=a.view_distance, fuel_price=a.fuel_price, force=a.force)
    t = time.time()
    try:
        rep = town.build_town(a.obj, a.out, opt, log=lambda s: print("...", s, flush=True))
    except (town.TownError, OSError) as e:
        print("error:", e, file=sys.stderr); return 1
    for s in rep.info: print("   ", s)
    for s in rep.warnings: print("warning:", s)
    print("wrote %s (%.1f s)" % (rep.folder, time.time() - t))
    return 0


if __name__ == "__main__":
    sys.exit(main())
