# pickup-express-tools

Tools for **Pickup Express** (Addgames, 2000) and its `cc.dll` engine.

| part | what |
|---|---|
| `ccformats/` | Python API: `ccf` (chunk tree), `model` (high level scene IR), `gti`, `ccm`, `tcfg`, `vcfg`, `bsp`, `objio`, `constants` (type tables such as `MATERIAL_TYPES`, `NULL_TYPES`, `NAME_SUFFIXES`) |
| `cceditor/` | wxPython + OpenGL level editor: `python -m cceditor [level.ccf]` |
| `cceditor/car_editor.py` | wxPython car editor for `.vcfg` vehicle configs: `python -m cceditor.car_editor [car.vcfg]` |
| `cceditor/town_editor.py` | wxPython town editor for `.tcfg` town configs (minimap alignment preview): `python -m cceditor.town_editor [town.tcfg]` |
| `blender_ccf/` | Blender 4.2+ add-on (import/export `.ccf`, OBJ with game data). Build: `python build_blender_addon.py [--install]` -> `dist/pickup_express_ccf.zip` |
| `pxtool.py` | CLI: `ccf2obj`, `obj2ccf`, `bsp`, `gti2png`, `png2gti`, `ccm`, `info` |
| `obj2town.py` | CLI: one `.obj` -> complete town folder (level, collision, textures, sky, minimap, config, game points); also `pxtool.py obj2town` |
| `docs/FORMATS.md` | format notes |

```
pip install -r requirements.txt
python pxtool.py ccf2obj "C:/Program Files/Addgames/Pickup Express/Towns/Docks/docks-express.ccf" docks.obj
python pxtool.py obj2ccf docks.obj docks-new.ccf        # rebuilds collision BSP
python -m cceditor "C:/Program Files/Addgames/Pickup Express/Towns/Downtown/downtown-express.ccf"
```
The game folder is read-only for normal users: save levels elsewhere and copy them in.

## OBJ to town
```
python obj2town.py city.obj --name MyTown -o "<game folder>/Towns"
python obj2town.py city.obj --name MyTown --up z --fit 700 --modes express,bomb
```
The `.obj` can be plain geometry from any modelling program and can be a single self-contained file: material statements
(`newmtl`, `Kd`, `map_Kd` ...) may stand in the `.obj` itself, and textures may be embedded as
`map_Kd data:image/png;base64,...`.  A normal `.mtl` with image files works too; materials without a texture get their `Kd` colour.

* 1 unit = 1 m, Y up; see `--scale`, `--fit`, `--up z`, `--center`, `--flip`.
* Without name suffixes everything is solid.  Once any object has a collision suffix (below), only suffixed objects are (`--collision`).
* Point kinds the file lacks (spawn, pickup, drop, fuel, AI) are spread over the largest connected ground; `--no-points` disables that.
  To place them yourself add small marker objects named `start-spawn`, `shop-pickup`, `home-drop`, `gas-fuel`, `node-ai`.
* The town name is the folder name and the prefix of all files and cannot contain `-` (the game derives the paths that way).

## Name suffixes (Blender nodes and OBJ objects)
`road-collision` collidable, `lake-water` collidable water (vehicle respawns), `wall-concrete`, `tree-tree`, `sign-nocollision`,
`door-portal`, `sky-backdrop`; empties: `start-spawn`, `shop-pickup`, `home-drop`, `gas-fuel`, `node-ai`.
Rooms: Blender collections / OBJ `# cc room=` comments.  Pickup/drop package lists: custom properties
`cc_packages_a` / `cc_packages_b` (one package name per line, names in `constants.PACKAGES`).

## Editor
Left: scene tree + room visibility.  Centre: viewport (RMB orbit, Shift+RMB pan, wheel zoom, click select,
G/R/S/Q tools with axis handles, F frame, 1/2/3 textured / collision map / wire, Del, Ctrl+D, Ctrl+Z/Y).
Right: properties (suffix flags as checkboxes), materials (type, friction, texture), town config (.tcfg).
Tools > Validate checks for missing spawn/pickup/drop/fuel/AI points, duplicates, unknown packages and missing textures.
Saving rebuilds the BSP (menu option) and writes the `.ccf`, `.ccm` and `.tcfg`.

## Status / limits
* Verified: byte-exact round trip of all shipped `.ccf/.gti/.tcfg/.vcfg`; Blender import/export of Docks and Hilux; BSP trees self-consistent.
* Not verified: loading generated levels in the game itself (not run here). Meanings marked "guess" in `constants.py` are unproven.
* Rendering is OpenGL (fixed function); there is no Vulkan backend.
