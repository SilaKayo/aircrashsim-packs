# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The add-on's tests, run inside Blender:

    blender --background --factory-startup --python-exit-code 1 --python tests/blender/run_tests.py

tests/test_blender.py runs this when ACPACK_BLENDER names the Blender executable.
"""

import math
import sys
import tempfile
import unittest
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blender"))
import acpack_scene  # noqa: E402
from acpack_scene import checks, layout, normalize, rig  # noqa: E402


def _mesh(name, vertices, faces, collection="Exterior", uvs=None):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    if uvs is not None:
        layer = mesh.uv_layers.new(name="UVMap")
        layer.data.foreach_set("uv", [c for uv in uvs for c in uv])
    obj = bpy.data.objects.new(name, mesh)
    target = bpy.data.collections.get(collection) if collection else None
    (target or bpy.context.scene.collection).objects.link(obj)
    return obj


def _errors(findings, check=None):
    return [f for f in findings if f["level"] == "error" and (check is None or f["check"] == check)]


class Base(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        self.scene = bpy.context.scene

    def prepared(self):
        layout.prepare_scene(self.scene)
        return self.scene

    def elevator(self):
        """A 1 m elevator aft of a hinge along X at y = 4, with a joint on surface.elevator."""
        part = _mesh("Elevator", [(-1, 4, 0), (1, 4, 0), (1, 5, 0), (-1, 5, 0)], [(0, 1, 2, 3)])
        pivot = layout.frame((1, 0, 0), layout.UP, (0, 4, 0))
        joint = rig.make_joint(bpy.context, [part], "rotate", "surface.elevator", "", pivot)
        return part, joint


class PrepareTest(Base):
    def test_prepare_is_idempotent_and_stubs_are_valid(self):
        loose = _mesh("Loose", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)], collection=None)
        created = layout.prepare_scene(self.scene)
        self.assertIn("Gear.MainL", created)
        self.assertEqual(layout.prepare_scene(self.scene), [])  # nothing missing the second time
        self.assertEqual([c.name for c in loose.users_collection], ["Exterior"])
        findings = checks.run(self.scene, None)
        failing = {f["check"] for f in _errors(findings)}
        # The stubs pass everything but the modulators, which need joints.
        self.assertEqual(failing, {"modulators"})
        fin = bpy.data.objects["Surface.Fin"].matrix_world.to_3x3()
        self.assertAlmostEqual(fin.col[1].z, 1.0)  # Y up the span
        self.assertAlmostEqual(fin.col[2].x, -1.0)  # Z to starboard


class NormalizeTest(Base):
    def test_axes_scale_and_cursor(self):
        # A model in centimetres with its nose along +X, its reference point at (100, 0, 0).
        body = _mesh("Body", [(300, 0, 0), (100, 50, 0), (100, -50, 0)], [(0, 1, 2)], collection=None)
        result = normalize.normalize(bpy.context, [body], nose="+X", up="+Z", scale=0.01, origin=(100, 0, 0))
        self.assertEqual(result["meshes"], 1)
        self.assertEqual(body.matrix_world, Matrix.Identity(4))
        nose = body.data.vertices[0].co
        self.assertAlmostEqual(nose.y, -2.0)
        self.assertAlmostEqual(nose.x, 0.0)

    def test_fit_length_and_mirror(self):
        body = _mesh("Body", [(0, 0, 0), (2, 0, 0), (0, 1, 0)], [(0, 1, 2)], collection=None)
        body.scale = (-1.0, 1.0, 1.0)  # mirrored: the face shows +Z
        bpy.context.view_layer.update()
        normalize.normalize(bpy.context, [body], nose="-Y", up="+Z", length_m=4.0)
        body.data.update()
        self.assertGreater(body.data.polygons[0].normal.z, 0.0)
        ys = [v.co.y for v in body.data.vertices]
        self.assertAlmostEqual(max(ys) - min(ys), 4.0)

    def test_refuses_skinned_meshes(self):
        body = _mesh("Body", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)], collection=None)
        body.modifiers.new("Armature", "ARMATURE")
        with self.assertRaises(normalize.NormalizeError):
            normalize.normalize(bpy.context, [body])


class RigTest(Base):
    def test_joint_sign_preview_and_reset(self):
        self.prepared()
        part, joint = self.elevator()
        self.assertIs(part.parent, joint)
        self.assertEqual(list(joint["rig.map"]), [-1.0, -20.0, 0.0, 0.0, 1.0, 20.0])
        self.assertEqual(_errors(checks.run(self.scene, None), "signs"), [])  # +X axis: +20 deg lifts the edge
        joint["rig.map"] = [-1.0, 20.0, 0.0, 0.0, 1.0, -20.0]
        self.assertEqual(len(_errors(checks.run(self.scene, None), "signs")), 1)
        joint["rig.map"] = [-1.0, -20.0, 0.0, 0.0, 1.0, 20.0]

        rest = (part.matrix_world @ part.data.vertices[2].co).copy()
        rig.apply_preview(self.scene, {"surface.elevator": 1.0})
        bpy.context.view_layer.update()
        posed = part.matrix_world @ part.data.vertices[2].co
        self.assertAlmostEqual(posed.z, math.sin(math.radians(20.0)), places=5)
        self.assertIn("still posed", " ".join(f["message"] for f in _errors(checks.run(self.scene, None), "joints")))
        self.assertEqual(rig.reset_preview(self.scene), 1)
        bpy.context.view_layer.update()
        self.assertLess(((part.matrix_world @ part.data.vertices[2].co) - rest).length, 1e-6)
        self.assertNotIn("rig.restBasis", joint)

    def test_joint_checks(self):
        self.prepared()
        _part, joint = self.elevator()
        joint["rig.map"] = [1.0, 0.0, 0.0, 5.0]
        joint["rig.channel"] = ""
        messages = " ".join(f["message"] for f in _errors(checks.run(self.scene, None), "joints"))
        self.assertIn("inputs must increase", messages)
        self.assertIn("no rig.channel", messages)

    def test_maps(self):
        self.assertEqual(rig.map_value([0, 0, 1, 30], 0.5), 15)
        self.assertEqual(rig.map_value([0, 0, 1, 30], 2.0), 30)  # clamped
        self.assertEqual(rig.default_map("spin", "engine.propellerRpm"), [0.0, 0.0, 3000.0, 18000.0])
        self.assertEqual(rig.default_map("rotate", "surface.flaps"), [0.0, 0.0, 1.0, 20.0])


class PhysicsTest(Base):
    def test_symmetry_gear_and_weight(self):
        self.prepared()
        bpy.data.objects["Gear.MainR"].location.y += 0.1
        bpy.data.objects["Gear.Nose"]["fm.staticSagM"] = 0.3
        bpy.data.objects["Force.Weight"].location.z += 0.5
        bpy.context.view_layer.update()
        failing = {f["check"] for f in _errors(checks.run(self.scene, None))}
        self.assertTrue({"symmetry", "gear", "weight"} <= failing)

    def test_orientation(self):
        self.prepared()
        bpy.data.objects["Gear.Nose"].location.y = 2.0
        bpy.context.view_layer.update()
        self.assertTrue(_errors(checks.run(self.scene, None), "orientation"))


class TexturesTest(Base):
    def _textured(self, folder: Path):
        image_path = folder / "textures" / "default" / "skin.png"
        image_path.parent.mkdir(parents=True)
        image = bpy.data.images.new("skin.png", 4, 4)
        image.filepath_raw = str(image_path)
        image.file_format = "PNG"
        image.save()
        material = bpy.data.materials.new("Skin")
        material.use_nodes = True
        material.node_tree.nodes.new("ShaderNodeTexImage").image = image
        quad = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        uvs = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)]
        a = _mesh("PartA", quad, [(0, 1, 2, 3)], uvs=uvs)
        b = _mesh("PartB", [(x, y, 1) for x, y, _z in quad], [(0, 1, 2, 3)], uvs=uvs)
        for obj in (a, b):
            obj.data.materials.append(material)
        return a, b

    def test_uv_overlap_and_share(self):
        self.prepared()
        with tempfile.TemporaryDirectory() as tmp:
            a, _b = self._textured(Path(tmp))
            overlaps = _errors(checks.run(self.scene, tmp), "uvs")
            self.assertEqual(len(overlaps), 1)
            self.assertIn("PartA and PartB overlap", overlaps[0]["message"])
            a["uv.shareWith"] = "PartB"
            self.assertEqual(_errors(checks.run(self.scene, tmp), "uvs"), [])
            self.assertEqual(_errors(checks.run(self.scene, tmp), "images"), [])
            (Path(tmp) / "textures" / "night").mkdir()
            self.assertEqual(len(_errors(checks.run(self.scene, tmp), "liveries")), 1)

    def test_uvs_outside_and_sounds(self):
        self.prepared()
        with tempfile.TemporaryDirectory() as tmp:
            a, _b = self._textured(Path(tmp))
            a.data.uv_layers[0].data[0].uv = (1.5, 0.1)
            self.assertIn("outside", _errors(checks.run(self.scene, tmp), "uvs")[0]["message"])
            sound = bpy.data.objects.new("Sound.Engine", None)
            bpy.data.collections["Physics"].objects.link(sound)
            sound["snd.source"] = "engine.wav"
            self.assertEqual(len(_errors(checks.run(self.scene, tmp), "sounds")), 1)
            (Path(tmp) / "sounds").mkdir()
            (Path(tmp) / "sounds" / "engine.wav").write_bytes(b"RIFF")
            (Path(tmp) / "sounds" / "engine.wav.license.json").write_text('{"license": "CC0-1.0"}')
            self.assertEqual(_errors(checks.run(self.scene, tmp), "sounds"), [])


class OperatorTest(Base):
    def test_registered_operators(self):
        bpy.ops.acpack.prepare_scene()
        self.assertIn("CenterOfMass", bpy.data.objects)
        bpy.ops.acpack.validate()
        self.assertIn("acpack-validation.txt", bpy.data.texts)
        self.assertTrue(self.scene.acpack.validation)

    def test_pick_hinge_then_make_joint(self):
        bpy.ops.acpack.prepare_scene()
        part = _mesh("Aileron", [(3, 1, 0), (5, 1, 0), (5, 1.4, 0), (3, 1.4, 0)], [(0, 1, 2, 3)])
        bpy.context.view_layer.objects.active = part
        part.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.ops.object.mode_set(mode="OBJECT")
        part.data.vertices[0].select = part.data.vertices[1].select = True
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.acpack.pick_hinge()
        bpy.ops.object.mode_set(mode="OBJECT")
        cursor = self.scene.cursor.matrix
        self.assertLess((cursor.translation - Vector((4, 1, 0))).length, 1e-6)
        self.assertAlmostEqual(abs(cursor.to_3x3().col[0].x), 1.0)
        bpy.ops.acpack.make_joint(kind="rotate", channel="surface.aileronL", name="AileronL.hinge")
        joint = bpy.data.objects["AileronL.hinge"]
        self.assertIs(part.parent, joint)
        self.assertEqual([i.channel for i in self.scene.acpack.channels], ["surface.aileronL"])
        bpy.ops.acpack.flip_sign()
        self.assertEqual(list(joint["rig.map"]), [-1.0, 20.0, 0.0, -0.0, 1.0, -20.0])


if __name__ == "__main__":
    acpack_scene.register()
    result = unittest.main(argv=["run_tests"], exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
