"""Tests of the OBJ importer extensions and of obj2town.   python -m unittest tests.test_town"""
import base64, io, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import obj2town
from ccformats import bsp, ccf, gti, model, objio, tcfg, town


def png_uri(rgb=(200, 10, 10), size=(20, 12)):
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", size, rgb).save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def ground(name="ground", x0=0, x1=200, z0=0, z1=200, y=0, base=0):
    v = [(x0, y, z0), (x0, y, z1), (x1, y, z1), (x1, y, z0)]
    return [f"o {name}"] + ["v %g %g %g" % p for p in v] + ["f " + " ".join(str(base + i) for i in (1, 2, 3, 4))]


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name
        self.out = os.path.join(self.d, "Towns")

    def obj(self, lines, name="in.obj"):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
        return p

    def build(self, lines, **kw):
        rep = town.build_town(self.obj(lines), self.out, town.Options(name="T", **kw))
        ir = model.scene_to_ir(ccf.Scene.load(os.path.join(self.out, "T", "T-express.ccf")))
        return rep, ir


class ImporterTests(Base):
    def test_embedded_materials_and_usemtl_carry_over(self):
        ir = objio.import_obj(self.obj(["newmtl a b", "Kd 1 0 0", "map_Kd -s 2 2 1 -o 0.5 tex dir/my tex.png", "usemtl a b"][:3]
                                       + ground()[:5] + ["usemtl a b", "f 1 2 3", "o two", "f 1 3 4"]))
        self.assertEqual(ir.materials["a b"].color_a, (1.0, 0.0, 0.0))
        self.assertEqual(ir.materials["a b"].texture, "my tex")
        self.assertEqual([o.mesh.face_mats for o in ir.objects], [["a b"], ["a b"]])

    def test_concave_polygon(self):
        pts = [(0, 0), (4, 0), (4, 1), (1, 1), (1, 4), (0, 4)]
        for order in (pts, pts[::-1], pts[3:] + pts[:3]):
            ir = objio.import_obj(self.obj(["v %g 0 %g" % p for p in order] + ["f 1 2 3 4 5 6"]))
            m = ir.objects[0].mesh; area = 0; signs = set()
            for f in m.faces:
                a, b, c = (np.array(m.verts[i]) for i in f); n = np.cross(b - a, c - a); area += np.linalg.norm(n) / 2; signs.add(n[1] > 0)
            self.assertAlmostEqual(area, 7.0); self.assertEqual((len(m.faces), len(signs)), (4, 1))

    def test_marker_objects(self):
        ir = objio.import_obj(self.obj(["o start-spawn", "v 0 0 0", "v 2 0 0", "v 2 2 4", "f 1 2 3", "o n-ai", "v 7 8 9"]))
        self.assertEqual([(p.kind, p.pos) for p in ir.points], [("spawn", (1.0, 1.0, -2.0)), ("ai", (7.0, 8.0, -9.0))])
        self.assertEqual(ir.objects, [])


class TownTests(Base):
    def test_self_contained_file(self):
        rep, ir = self.build(["newmtl road", "map_Kd " + png_uri(), "newmtl green", "Kd 0 1 0", "usemtl road"] + ground()
                             + ["usemtl green"] + ground("lawn", 200, 260, base=4), modes=("express", "bomb"))
        self.assertEqual(rep.warnings, [])
        T = os.path.join(self.out, "T")
        self.assertEqual(town.verify(T, "T", ("express", "bomb")), [])
        self.assertEqual({o.collision for o in ir.objects}, {True}); self.assertEqual({o.room for o in ir.objects}, {town.ROOM})
        self.assertEqual({m.friction for m in ir.materials.values()}, {1.0})
        road = gti.GtiFile.load(os.path.join(T, "Textures", "road.gti")).to_rgba_np()
        self.assertEqual(tuple(road[0, 0]), (200, 10, 10, 255)); self.assertEqual(road.shape[:2], (16, 16))
        kinds = {p.kind for p in ir.points}; self.assertEqual(kinds, set(town.POINT_RULES))
        self.assertGreaterEqual(sum(p.kind == "spawn" for p in ir.points), 4)
        for p in ir.points:                              # OBJ z 0..200 is engine z -200..0; clear of the edges
            self.assertTrue(7 < p.pos[0] < 253 and -193 < p.pos[2] < -7 and 0 < p.pos[1] < 3, p)
        self.assertTrue(all(p.packages_a for p in ir.points if p.kind == "pickup"))
        c = tcfg.TownConfig.load(os.path.join(T, "T-bomb.tcfg")); self.assertEqual((c.available_express, c.available_bomb), (0, 1))
        m = gti.GtiFile.load(os.path.join(T, "Images-express", "map.gti")).to_rgba_np()
        x, y = c.map_point(230, -100); self.assertGreater(m[int(y), int(x), 1], 100); self.assertLess(m[int(y), int(x), 0], 20)
        x, y = c.map_point(100, -100); self.assertGreater(m[int(y), int(x), 0], 100); self.assertLess(m[int(y), int(x), 1], 20)

    def test_suffixes_and_own_points(self):
        _, ir = self.build(ground("road-collision") + ground("lake-water", 200, 300, base=4) + ground("deco", 0, 50, 0, 50, 9, 8)
                           + ["o a-spawn", "v 50 2 50"])
        o = {x.name: x for x in ir.objects}
        self.assertEqual((o["road"].collision, o["lake"].surface, o["deco"].collision), (True, town.WATER, False))
        self.assertEqual([p.pos for p in ir.points if p.kind == "spawn"], [(50.0, 2.0, -50.0)])
        self.assertTrue(all(p.pos[0] < 200 for p in ir.points))         # nothing on the water

    def test_z_up_flip_fit_and_split(self):
        n = 30; v = ["v %d %d 0" % (i, j) for i in range(n + 1) for j in range(n + 1)]
        f = ["f %d %d %d %d" % (a, a + 1, a + n + 2, a + n + 1) for i in range(n) for j in range(n) for a in [i * (n + 1) + j + 1]]
        with self.assertRaisesRegex(town.TownError, "--flip"): self.build(v + f, up="z", fit=300)
        self.assertEqual(os.listdir(self.out), [])                      # a failure leaves nothing behind
        _, ir = self.build(v + f, up="z", fit=300, flip=True)
        self.assertEqual(sum(len(o.mesh.faces) for o in ir.objects), 1800); self.assertLessEqual(max(len(o.mesh.faces) for o in ir.objects), 500)
        P = np.array([p for o in ir.objects for p in o.mesh.verts])
        np.testing.assert_allclose((P.min(0), P.max(0)), ((0, 0, 0), (300, 0, 300)), atol=1e-3)
        self.assertTrue(all(nn[1] > 0.99 for o in ir.objects for nn in o.mesh.normals))

    def test_own_backdrop(self):
        _, ir = self.build(ground() + ground("sky-backdrop", -500, 500, -500, 500, 90, 4))
        self.assertEqual([o.name for o in ir.objects], ["ground"])
        s = ccf.Scene.load(os.path.join(self.out, "T", "Backdrop.ccf")); self.assertEqual([o.name for o in s.objects], ["sky"])
        self.assertEqual((s.meshes[0].flag_a, s.objects[0].flag_b1, s.objects[0].parent_ref), (1, 0, s.nulls[-1].ref))

    def test_command_line(self):
        p = self.obj(ground(), "my-town.obj"); run = lambda *a: obj2town.main([p, "-o", self.out, "--game", "", *a])
        self.assertEqual(run(), 0); self.assertTrue(os.path.isfile(os.path.join(self.out, "my_town", "my_town-express.ccf")))
        self.assertEqual(run(), 1); self.assertEqual(run("--force"), 0)  # an existing town is only touched on request
        self.assertEqual(run("--name", "a-b"), 1); self.assertEqual(run("--name", "x", "--modes", "race"), 1)
        self.assertEqual(obj2town.main([self.obj(["# empty"], "e.obj"), "-o", self.out]), 1)
        self.assertEqual(sorted(os.listdir(self.out)), ["my_town"])


class BspCheckTests(unittest.TestCase):
    def test_validate_finds_misplaced(self):
        rng = np.random.default_rng(5); c = rng.uniform(-50, 50, (150, 1, 3)); t = c + rng.uniform(-8, 8, (150, 3, 3))
        root = bsp.build_tree([bsp.Tri(*map(tuple, x), 1, i) for i, x in enumerate(t.tolist())])
        s = bsp.validate_tree(root)
        self.assertEqual((s["misplaced"], s["nodes"], s["depth"], s["polys"]), (0, root.count(), root.depth(), len(root.all_polys())))
        (root.neg or root.pos).polys[0].vecs[2] = tuple(x + (500 if root.neg else -500) * n for x, n in zip(root.point, root.normal))
        self.assertGreater(bsp.validate_tree(root)["misplaced"], 0)


if __name__ == "__main__":
    unittest.main()
