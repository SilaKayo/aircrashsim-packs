# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The add-on's tests, run inside Blender:

    blender --background --factory-startup --python-exit-code 1 --python tests/blender/run_tests.py

tests/test_blender.py runs this when ACPACK_BLENDER names the Blender executable.
"""

import json
import math
import os
import struct
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

BUILDER = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BUILDER / "blender"))
sys.path.insert(0, str(BUILDER))
import acpack_scene  # noqa: E402
from acpack_scene import (checks, export, iclone, layout, licenses, lods, normalize, overlays, painter, physics,  # noqa: E402
                          rig, unwrap)
from acpack import binary, pack  # noqa: E402
from acpack import licenses as builder_licenses  # noqa: E402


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


def _wav(path: Path, channels=1, width=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(8000)
        wav.writeframes(b"\0" * (width * channels * 80))


def _glb_json(path) -> dict:
    """The JSON of a GLB file, or of a GLB's bytes"""
    data = path if isinstance(path, bytes) else path.read_bytes()
    assert data[:4] == b"glTF"
    (size,) = struct.unpack_from("<I", data, 12)
    return json.loads(data[20:20 + size])


KTX2_MAGIC = b"\xabKTX 20\xbb\r\n\x1a\n"
# basisu's stand-in when ACPACK_BASISU doesn't name the real one: a file with KTX2's identifier and the options
STUB_BASISU = """import sys
args = sys.argv[1:]
with open(args[args.index("-output_file") + 1], "wb") as target:
    target.write(%r + " ".join(a for a in args if a.startswith("-")).encode())
""" % KTX2_MAGIC


def _basisu(folder: Path):
    if os.environ.get("ACPACK_BASISU"):
        return os.environ["ACPACK_BASISU"]
    stub = folder / "basisu_stub.py"
    stub.write_text(STUB_BASISU, encoding="utf-8")
    return [sys.executable, str(stub)]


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


class PackIdTest(Base):
    def test_rule_agrees_with_the_builder(self):
        from acpack import ids
        self.assertEqual(layout.PACK_ID_PATTERN, ids.PACK_ID_PATTERN)
        for name in ("c172p", "737-800", "Citation--II"):
            self.assertEqual(layout.suggest_pack_id(name), ids.suggest_pack_id(name))

    def test_checked(self):
        scene = self.prepared()
        self.assertEqual(scene["pack.id"], "Aircraft")  # an unsaved .blend
        self.assertFalse([f for f in checks.run(scene, None) if f["check"] == "packId"])
        scene["pack.id"] = "737-800"
        found = [f for f in _errors(checks.run(scene, None), "packId")]
        self.assertEqual(len(found), 1)
        self.assertIn("B737_800", found[0]["message"])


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
            self.assertIn("not a PCM WAV", _errors(checks.run(self.scene, tmp), "sounds")[0]["message"])
            _wav(Path(tmp) / "sounds" / "engine.wav", channels=2)
            self.assertEqual(_errors(checks.run(self.scene, tmp), "sounds"), [])  # 2D: stereo is fine
            sound["snd.falloffM"] = 30.0
            self.assertIn("mono", _errors(checks.run(self.scene, tmp), "sounds")[0]["message"])
            _wav(Path(tmp) / "sounds" / "engine.wav", width=1)
            self.assertIn("8-bit", _errors(checks.run(self.scene, tmp), "sounds")[0]["message"])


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


class FlightCheckTest(Base):
    def test_tables_axes_and_polars(self):
        self.prepared()
        self.assertEqual(_errors(checks.run(self.scene, None), "flight"), [])
        bpy.data.texts["fm.tables.json"].from_string(json.dumps(
            {"wing.cl": {"axes": [{"name": "alpha", "unit": "deg", "breakpoints": [0, 0]}], "columns": ["cl"],
                         "values": [0.1, 0.2]}}))
        self.assertIn("must increase", _errors(checks.run(self.scene, None), "flight")[0]["message"])
        bpy.data.texts["fm.tables.json"].from_string("{}")
        bpy.data.objects["Surface.Wing"]["fm.polar"] = "wing"
        self.assertIn("needs the table wing.cl", " ".join(f["message"] for f in _errors(checks.run(self.scene, None),
                                                                                          "flight")))
        bpy.data.objects["Surface.Wing"]["fm.polar"] = "analytic"
        del bpy.data.objects["Surface.Fin"]["fm.polar.oswald"]
        self.assertIn("fm.polar.oswald", _errors(checks.run(self.scene, None), "flight")[0]["message"])
        bpy.data.objects["Surface.Fin"]["fm.polar.oswald"] = 0.8
        axes = json.loads(bpy.data.texts["fm.axes.json"].as_string())
        del axes["Pitch"]["returnRate"]  # a missing field takes the default
        axes["Roll"]["min"] = 2.0
        bpy.data.texts["fm.axes.json"].from_string(json.dumps(axes))
        self.assertEqual([f["message"] for f in _errors(checks.run(self.scene, None), "flight")],
                         ["fm.axes.json: Roll's min must be below its max"])


class LicenseTest(Base):
    def test_copies_agree(self):
        self.assertEqual(licenses.GPL_LICENSES, builder_licenses.GPL_LICENSES)
        self.assertEqual(licenses.OWN_LICENSE, builder_licenses.OWN_LICENSE)
        ids = sorted(licenses.GPL_LICENSES) + ["CC0-1.0", licenses.OWN_LICENSE]
        for a in ids:
            for b in ids:
                try:
                    expected = builder_licenses.combine([a, b])
                except builder_licenses.LicenseConflict:
                    with self.assertRaises(licenses.LicenseConflict):
                        licenses.combine([a, b])
                    continue
                self.assertEqual(licenses.combine([a, b]), expected, (a, b))

    def test_closed_pack_refuses_gpl(self):
        self.prepared()
        self.assertEqual(self.scene["pack.license"], licenses.OWN_LICENSE)
        part = _mesh("Body", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)])
        self.assertEqual(_errors(checks.run(self.scene, None), "licenses"), [])
        part["src.license"] = "GPL-2.0-or-later"
        self.assertIn("can't hold GPL", _errors(checks.run(self.scene, None), "licenses")[0]["message"])

    def test_gpl_combinations(self):
        self.prepared()
        self.scene["pack.license"] = "GPL-2.0-or-later"
        part = _mesh("Body", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)])
        part["src.license"] = "GPL-2.0-only"
        self.assertIn("makes it GPL-2.0-only", _errors(checks.run(self.scene, None), "licenses")[0]["message"])
        self.scene["pack.license"] = "GPL-2.0-only"
        self.assertEqual(_errors(checks.run(self.scene, None), "licenses"), [])
        bpy.data.texts["fm.tables.json"]["src.license"] = "GPL-3.0-or-later"
        self.assertIn("fm.tables.json", _errors(checks.run(self.scene, None), "licenses")[0]["message"])
        del self.scene["pack.license"]
        self.assertIn("no pack.license", _errors(checks.run(self.scene, None), "licenses")[0]["message"])


class ExportTest(Base):
    """A minimal aircraft that validates: a textured body, an elevator and a propeller on joints, a strike box and an
    engine sound; exported, packed, and read back."""

    def aircraft(self, folder: Path):
        self.prepared()
        self.scene["pack.id"] = "Tiny"
        self.scene["pack.sdMaxPx"] = 2
        image_path = folder / "textures" / "default" / "skin.png"
        image_path.parent.mkdir(parents=True)
        image = bpy.data.images.new("skin.png", 4, 4)
        image.filepath_raw = str(image_path)
        image.file_format = "PNG"
        image.save()
        material = bpy.data.materials.new("Skin")
        material.use_nodes = True
        texture = material.node_tree.nodes.new("ShaderNodeTexImage")
        texture.image = image
        material.node_tree.links.new(texture.outputs["Color"],
                                     material.node_tree.nodes["Principled BSDF"].inputs["Base Color"])
        body = _mesh("Body", [(-0.5, -2, 0), (0.5, -2, 0), (0.5, 3, 0), (-0.5, 3, 0)], [(0, 1, 2, 3)],
                     uvs=[(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)])
        body.data.materials.append(material)
        self.elevator()
        blade = _mesh("Blade", [(-0.9, -2.3, -0.05), (0.9, -2.3, -0.05), (0.9, -2.3, 0.05), (-0.9, -2.3, 0.05)],
                      [(0, 1, 2, 3)])
        hub = rig.make_joint(bpy.context, [blade], "spin", "engine.propellerRpm", "Propeller.spin",
                             layout.frame(layout.FORWARD, layout.UP, (0, -2.3, 0)))
        bpy.data.objects["PropellerDisc"]["fm.joint"] = hub.name
        for panel in bpy.data.objects:
            if panel.name.startswith("Panel.") and panel.get("fm.modulator") != "surface.elevator":
                panel["fm.modulator"] = ""
        strike = _mesh("Strike.Tail", [(x, y, z) for x in (-0.1, 0.1) for y in (4.0, 4.4) for z in (0.0, 0.2)],
                       [(0, 1, 3, 2), (4, 6, 7, 5)], collection="Physics")
        strike["fm.shape"] = "box"
        sound = bpy.data.objects.new("Sound.Engine", None)
        bpy.data.collections["Physics"].objects.link(sound)
        sound.location = (0, -2.0, 0)
        sound.update_tag()
        sound["snd.source"] = "engine.wav"
        sound["snd.channel"] = "engine.rpm"
        sound["snd.falloffM"] = 50.0
        sound["snd.pitch"] = [0.0, 0.5, 2700.0, 1.5]
        _wav(folder / "sounds" / "engine.wav")
        (folder / "sounds" / "engine.wav.license.json").write_text(
            json.dumps({"license": "CC0-1.0", "author": "A. Recordist"}))
        bpy.context.view_layer.update()

    INFO = {"id": "Tiny", "title": "Tiny Test Aircraft", "changes": [{"date": "2026-12-10", "change": "Made"}]}

    def test_export_pack_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            self.assertEqual(_errors(checks.run(self.scene, folder)), [])
            data = export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual(data["formatVersion"], pack.FORMAT_VERSION)
            self.assertEqual(data["pack"], "Tiny")
            self.assertEqual(data["liveries"], ["default"])
            self.assertEqual(data["files"]["sounds/engine.wav"], {"license": "CC0-1.0", "author": "A. Recordist"})

            nodes = [n["name"] for n in _glb_json(folder / "content" / "common" / "exterior_lod0.glb")["nodes"]]
            self.assertTrue({"Body", "Elevator", "Elevator.rotate", "Propeller.spin"} <= set(nodes))
            images = _glb_json(folder / "content" / "common" / "exterior_lod0.glb").get("images", [])
            self.assertEqual([i.get("uri") for i in images], ["skin.png"])

            rotate = next(j for j in data["rig"] if j["node"] == "Elevator.rotate")
            self.assertEqual(rotate["axis"], [-0.0, -1.0, 0.0])  # Blender +X (port) is the pack's -y
            self.assertEqual(rotate["map"], [[-1.0, 20.0], [0.0, -0.0], [1.0, -20.0]])  # right- to left-handed
            flight = data["flight"]
            self.assertEqual(flight["propeller"]["joint"], "Propeller.spin")
            self.assertEqual(flight["strikes"][0]["halfExtents"], [0.1, 0.2, 0.1])
            self.assertEqual(flight["sounds"][0]["origin"], [2.0, -0.0, 0.0])
            self.assertEqual(sorted(flight["axes"]), ["Brake", "Flaps", "Pitch", "Roll", "Rudder", "Throttle"])

            basisu = _basisu(folder)
            result = pack.build_pack(folder / "content", self.INFO, None, folder / "staging", "1", basisu=basisu)
            out = result["folder"]
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["Tiny-hd.zip", "Tiny-sd.zip",
                                                                     "manifest.json"])
            self.assertEqual(result["manifest"]["license"], licenses.OWN_LICENSE)
            with zipfile.ZipFile(out / "Tiny-hd.zip") as archive:
                names = archive.namelist()
                self.assertEqual(names, sorted(names))
                self.assertTrue({"pack.json", "rig.bin", "flight.bin", "COPYING", "NOTICE.md", "exterior_lod0.glb",
                                 "sounds/engine.wav", "textures/default/skin.ktx2"} <= set(names))
                self.assertNotIn("textures/default/skin.png", names)
                self.assertEqual(archive.read("textures/default/skin.ktx2")[:12], KTX2_MAGIC)
                glb = _glb_json(archive.read("exterior_lod0.glb"))
                self.assertEqual([i["uri"] for i in glb["images"]], ["skin.ktx2"])
                self.assertIn("KHR_texture_basisu", glb["extensionsRequired"])
                self.assertIn(b"All rights reserved", archive.read("COPYING"))
                notice = archive.read("NOTICE.md").decode("utf-8")
                self.assertIn("`sounds/engine.wav`, CC0-1.0, by A. Recordist", notice)
                self.assertNotIn("## Upstream", notice)
                pack_json = json.loads(archive.read("pack.json"))
                self.assertEqual(pack_json["flavor"], "hd")
                listed = {f["path"]: f for f in pack_json["files"]}
                self.assertEqual(listed["sounds/engine.wav"]["license"], "CC0-1.0")
                self.assertNotIn("pack.json", listed)

                magic, major, _minor, chunks = binary.read_container(archive.read("rig.bin"))
                self.assertEqual((magic, major), ("ACRG", 1))
                joints = binary.read_joints(chunks["JNTS"])
                self.assertEqual({j["node"] for j in joints}, {"Elevator.rotate", "Propeller.spin"})
                magic, _major, minor, chunks = binary.read_container(archive.read("flight.bin"))
                self.assertEqual((magic, minor), ("ACFL", binary.FLIGHT_MINOR))
                self.assertEqual(list(chunks), ["MASS", "SURF", "FRCE", "GEAR", "STRK", "LITE", "PROP", "EYEP",
                                                "TABL", "PARM", "AXES", "SNDS", "PNTS", "PLTS"])
                self.assertEqual(binary.read_points(chunks["PNTS"]), [])
                self.assertEqual(binary.read_plates(chunks["PLTS"]), [])
                mass = binary.Reader(chunks["MASS"])
                self.assertAlmostEqual(mass.f32(), 1000.0)
            skin = (folder / "content" / "sd" / "textures" / "default" / "skin.png").read_bytes()
            self.assertEqual(struct.unpack(">II", skin[16:24]), (2, 2))  # scaled to pack.sdMaxPx
            with zipfile.ZipFile(out / "Tiny-sd.zip") as archive:
                self.assertEqual(archive.read("textures/default/skin.ktx2")[:12], KTX2_MAGIC)

            again = pack.build_pack(folder / "content", self.INFO, None, folder / "staging2", "1", basisu=basisu)
            self.assertEqual((out / "Tiny-hd.zip").read_bytes(), (again["folder"] / "Tiny-hd.zip").read_bytes())
            with self.assertRaises(pack.PackError):  # a version is never rewritten
                pack.build_pack(folder / "content", self.INFO, None, folder / "staging", "1", basisu=basisu)

    def test_sd_size_per_texture_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            images = export._used_image_files(self.scene, folder)
            self.assertEqual(export._sd_caps(images, 2), {"skin.png": 2})  # pack.sdMaxPx
            bpy.data.materials["Skin"]["painter.sdSize"] = 4
            self.assertEqual(export._sd_caps(images, 2), {"skin.png": 4})  # the set's own
            self.assertEqual(export._texture_modes(images), {})  # each map's own mode
            bpy.data.materials["Skin"]["painter.basis"] = "uastc"
            data = export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual(data["textureModes"], {"skin.png": "uastc"})  # the set's own KTX2 mode
            skin = (folder / "content" / "sd" / "textures" / "default" / "skin.png").read_bytes()
            self.assertEqual(struct.unpack(">II", skin[16:24]), (4, 4))
            # Nothing was scaled, so hd would repeat sd: the export leaves it out.
            self.assertEqual(data["flavors"], ["sd"])
            self.assertEqual(data["hdSkipped"], "no texture is larger than its sd size")
            self.assertFalse((folder / "content" / "hd").exists())

    def test_hd_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            data = export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual(data["flavors"], ["sd", "hd"])
            self.assertNotIn("hdSkipped", data)
            self.scene[export.HD_PROP] = False
            data = export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual((data["flavors"], data["hdSkipped"]), (["sd"], "pack.hd is off"))
            self.assertFalse((folder / "content" / "hd").exists())
            result = pack.build_pack(folder / "content", self.INFO, None, folder / "staging", "1",
                                     basisu=_basisu(folder))
            self.assertEqual(sorted(p.name for p in result["folder"].iterdir()), ["Tiny-sd.zip", "manifest.json"])
            self.assertEqual(list(result["manifest"]["flavors"]), ["sd"])

    def test_gpl_pack_has_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            self.scene["pack.license"] = "GPL-2.0-or-later"
            export.export_content(bpy.context, folder / "content", folder)
            (folder / "Tiny.blend1").write_bytes(b"old")
            with self.assertRaises(pack.PackError):  # no source link
                pack.build_pack(folder / "content", self.INFO, None, folder / "staging", "1", folder,
                                basisu=_basisu(folder))
            info = dict(self.INFO, source="https://example.invalid/source")
            result = pack.build_pack(folder / "content", info, None, folder / "staging", "2", folder,
                                     basisu=_basisu(folder))
            self.assertEqual(result["manifest"]["source"], info["source"])
            with zipfile.ZipFile(result["folder"] / "source.zip") as archive:
                names = set(archive.namelist())
                self.assertTrue({"Tiny/SOURCE.md", "Tiny/NOTICE.md", "Tiny/pack-info.json",
                                 "Tiny/textures/default/skin.png", "Tiny/sounds/engine.wav"} <= names)
                self.assertNotIn("Tiny/Tiny.blend1", names)
            with zipfile.ZipFile(result["folder"] / "Tiny-hd.zip") as archive:
                self.assertIn(b"GNU GENERAL PUBLIC LICENSE", archive.read("COPYING"))

    def test_operator_and_folder_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            bpy.ops.wm.save_as_mainfile(filepath=str(folder / "Tiny.blend"))
            self.assertEqual(bpy.ops.acpack.export(directory=str(folder / "out")), {"FINISHED"})
            self.assertTrue((folder / "out" / "pack-data.json").is_file())
            self.assertEqual(bpy.ops.acpack.export(directory=str(folder / "out")), {"FINISHED"})  # replaced
            other = folder / "documents"
            other.mkdir()
            (other / "letter.txt").write_text("keep me")
            with self.assertRaises(RuntimeError):  # the operator reports the refusal as an error
                bpy.ops.acpack.export(directory=str(other))
            self.assertTrue((other / "letter.txt").is_file())

    def test_refused_when_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            bpy.data.objects["Body"]["src.license"] = "GPL-2.0-or-later"
            with self.assertRaises(export.ExportError) as caught:
                export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual({f["check"] for f in caught.exception.findings}, {"licenses"})


def _png(path: Path, rgba):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = bpy.data.images.new(path.name + ".tmp", 4, 4, alpha=True)
    image.pixels.foreach_set(list(rgba) * 16)
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


class PainterTest(Base):
    """The Painter round trip on ExportTest's aircraft: its meshes out as FBX, Painter's textures back in."""
    aircraft = ExportTest.aircraft

    def test_send_to_painter(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            bpy.data.objects["Blade"].hide_set(True)
            lod = bpy.data.collections.new("Exterior.LOD1")
            self.scene.collection.children.link(lod)
            _mesh("Body.LOD1", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)], collection="Exterior.LOD1")
            high = bpy.data.collections.new(painter.HIGH_COLLECTION)
            bpy.data.collections["Reference"].children.link(high)
            bpy.context.view_layer.layer_collection.children["Reference"].exclude = True
            _mesh("Body_high", [(-0.5, -2, 0), (0.5, -2, 0), (0.5, 3, 0)], [(0, 1, 2)], collection=high.name)
            bpy.ops.wm.save_as_mainfile(filepath=str(folder / "Tiny.blend"))
            self.assertEqual(bpy.ops.acpack.send_to_painter(), {"FINISHED"})

            out = folder / "painter"
            self.assertEqual(sorted(p.name for p in out.iterdir()),
                             ["Tiny.painter.json", "Tiny_high.fbx", "Tiny_low.fbx", "aircraft-pack-export.json"])
            sidecar = json.loads((out / "Tiny.painter.json").read_text(encoding="utf-8"))
            self.assertEqual(sidecar["textureSets"], ["Skin"])
            self.assertEqual((sidecar["mesh"], sidecar["high"], sidecar["project"], sidecar["normalFormat"]),
                             ("Tiny_low.fbx", "Tiny_high.fbx", "Tiny.spp", "OpenGL"))
            self.assertEqual(sidecar["liveries"], ["default"])
            self.assertEqual((sidecar["liveryGroups"], sidecar["baseGroup"]),
                             ({"default": "Livery.default"}, "Livery.default"))
            preset = json.loads((out / "aircraft-pack-export.json").read_text(encoding="utf-8"))
            self.assertEqual([m["fileName"] for m in preset["maps"]],
                             ["$textureSet_BaseColor", "$textureSet_Normal", "$textureSet_ORM"])
            # Every livery a Livery.* group, the Base layer in the first one's; livery names are folder names
            self.scene["painter.liveries"] = "Kayo, default"
            sent = painter.send(bpy.context, folder)
            self.assertEqual((sent["liveryGroups"], sent["baseGroup"]),
                             ({"Kayo": "Livery.Kayo", "default": "Livery.default"}, "Livery.Kayo"))
            self.scene["painter.liveries"] = "Kayo/Air"
            with self.assertRaises(painter.PainterError):
                painter.send(bpy.context, folder)
            del self.scene["painter.liveries"]
            # The scene is as it was
            self.assertTrue({"Body", "Elevator", "Blade"} <= set(bpy.data.objects.keys()))
            self.assertTrue(bpy.data.objects["Blade"].hide_get())
            self.assertTrue(bpy.context.view_layer.layer_collection.children["Reference"].exclude)

            bpy.ops.wm.read_factory_settings(use_empty=True)
            bpy.ops.import_scene.fbx(filepath=str(out / "Tiny_low.fbx"))
            imported = {obj.name: obj for obj in bpy.data.objects if obj.type == "MESH"}
            self.assertEqual(sorted(imported), ["Blade_low", "Body_low", "Elevator_low"])
            for obj in imported.values():
                self.assertTrue(all(len(p.vertices) == 3 for p in obj.data.polygons))
            elevator = imported["Elevator_low"]
            ys = [(elevator.matrix_world @ v.co).y for v in elevator.data.vertices]
            self.assertAlmostEqual(max(ys), 5.0, places=4)  # where the joint carries it, without the joint
            self.assertEqual([s.material.name for s in imported["Body_low"].material_slots], ["Skin"])

    def test_load_painter_textures(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.aircraft(folder)
            bpy.ops.wm.save_as_mainfile(filepath=str(folder / "Tiny.blend"))
            default = folder / "textures" / "default"
            _png(default / "Skin_BaseColor.png", (0.8, 0.2, 0.2, 1.0))
            _png(default / "Skin_Normal.png", (0.5, 0.5, 1.0, 1.0))
            _png(default / "Skin_ORM.png", (1.0, 0.5, 0.0, 1.0))
            self.assertEqual(bpy.ops.acpack.load_painter_textures(), {"FINISHED"})

            skin = bpy.data.materials["Skin"]
            bsdf = skin.node_tree.nodes["Principled BSDF"]
            color = bsdf.inputs["Base Color"].links[0].from_node
            self.assertEqual((color.image.name, color.image.colorspace_settings.name), ("Skin_BaseColor.png", "sRGB"))
            self.assertFalse(bsdf.inputs["Alpha"].is_linked)  # opaque
            normal_map = bsdf.inputs["Normal"].links[0].from_node
            self.assertEqual(normal_map.type, "NORMAL_MAP")
            normal = normal_map.inputs["Color"].links[0].from_node
            self.assertEqual(normal.image.colorspace_settings.name, "Non-Color")
            roughness = bsdf.inputs["Roughness"].links[0]
            self.assertEqual((roughness.from_node.type, roughness.from_socket.name), ("SEPARATE_COLOR", "Green"))
            self.assertEqual(bsdf.inputs["Metallic"].links[0].from_socket.name, "Blue")
            self.assertEqual(_errors(checks.run(self.scene, folder)), [])

            data = export.export_content(bpy.context, folder / "content", folder)
            self.assertEqual(data["liveries"], ["default"])
            gltf = _glb_json(folder / "content" / "common" / "exterior_lod0.glb")
            self.assertEqual(sorted(i["uri"] for i in gltf["images"]),
                             ["Skin_BaseColor.png", "Skin_Normal.png", "Skin_ORM.png"])
            material = gltf["materials"][0]
            self.assertIn("normalTexture", material)
            self.assertIn("occlusionTexture", material)
            orm = gltf["textures"][material["occlusionTexture"]["index"]]["source"]
            self.assertEqual(gltf["images"][orm]["uri"], "Skin_ORM.png")
            self.assertEqual(gltf["textures"][material["pbrMetallicRoughness"]["metallicRoughnessTexture"]["index"]]
                             ["source"], orm)  # one ORM image
            self.assertNotIn("alphaMode", material)

            _png(default / "Skin_BaseColor.png", (0.8, 0.2, 0.2, 0.5))
            (folder / "textures" / "upstream").mkdir()
            result = painter.load_textures(self.scene, folder)
            self.assertEqual((result["wired"], result["staleLiveries"]), (["Skin"], ["upstream"]))
            self.assertTrue(bsdf.inputs["Alpha"].is_linked)
            self.assertEqual(skin.surface_render_method, "BLENDED")
            with self.assertRaises(painter.PainterError):
                painter.load_textures(self.scene, folder, "night")


class UnwrapTest(Base):
    """Unwrap for Painter on a source-like model: two materials into one set, tiled UVs, a face modelled twice."""

    def model(self, folder: Path):
        self.prepared()
        upstream = folder / "textures" / "upstream" / "paint.png"
        _png(upstream, (0.2, 0.4, 0.9, 1.0))
        image = bpy.data.images.load(str(upstream))
        image["src.license"] = "GPL-2.0-or-later"
        painted = bpy.data.materials.new("hull.paint")
        painted.use_nodes = True
        texture = painted.node_tree.nodes.new("ShaderNodeTexImage")
        texture.image = image
        painted.node_tree.links.new(texture.outputs["Color"],
                                    painted.node_tree.nodes["Principled BSDF"].inputs["Base Color"])
        plain = bpy.data.materials.new("hull.plain")
        plain.use_nodes = True
        plain.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (1, 0, 0, 1)
        cube = [(x, y, z) for x in (-0.5, 0.5) for y in (-1, 1) for z in (0, 1)]
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        tiled = [(u * 3.0, v * 3.0) for _f in faces for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
        body = _mesh("Body", cube, faces, uvs=tiled)
        body.data.materials.append(painted)
        body.data.materials.append(plain)
        body.data.polygons[5].material_index = 1
        # A panel modelled twice on the same vertices, as source models do
        panel = _mesh("Panel", [(1, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0)], [(0, 1, 2, 3), (0, 1, 2, 3)],
                      uvs=[(0, 0), (1, 0), (1, 1), (0, 1)] * 2)
        panel.data.materials.append(painted)
        self.scene["pack.license"] = "GPL-2.0-or-later"
        body["src.license"] = panel["src.license"] = "GPL-2.0-or-later"
        bpy.ops.wm.save_as_mainfile(filepath=str(folder / "Hull.blend"))
        return body, panel

    def test_sets_suggested_then_unwrapped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            body, panel = self.model(folder)
            source_uvs = [tuple(d.uv) for d in body.data.uv_layers[0].data]
            self.assertEqual(bpy.ops.acpack.unwrap_for_painter(), {"CANCELLED"})  # wrote a suggestion first
            self.assertEqual(json.loads(bpy.data.texts[unwrap.SETS_TEXT].as_string()), {"hull": ["hull.*"]})
            bpy.data.texts[unwrap.SETS_TEXT].clear()
            bpy.data.texts[unwrap.SETS_TEXT].write(json.dumps({"Other": ["wing.*"]}))
            with self.assertRaises(unwrap.UnwrapError):  # hull.* matches no set
                unwrap.unwrap(bpy.context, folder)
            bpy.data.texts[unwrap.SETS_TEXT].clear()
            bpy.data.texts[unwrap.SETS_TEXT].write(json.dumps({"Hull": {"materials": ["HULL.*"], "size": 3000}}))
            with self.assertRaises(unwrap.UnwrapError):  # not a size the bake takes
                unwrap.unwrap(bpy.context, folder)
            bpy.data.texts[unwrap.SETS_TEXT].clear()
            # case ignored; the set at a size of its own
            bpy.data.texts[unwrap.SETS_TEXT].write(json.dumps({"Hull": {"materials": ["HULL.*"], "basis": "astc"}}))
            with self.assertRaises(unwrap.UnwrapError):  # not a KTX2 mode
                unwrap.unwrap(bpy.context, folder)
            bpy.data.texts[unwrap.SETS_TEXT].clear()
            bpy.data.texts[unwrap.SETS_TEXT].write(json.dumps({"Hull": {"materials": ["HULL.*"], "size": 512,
                                                                         "sdSize": 1024, "basis": "uastc"}}))

            result = unwrap.unwrap(bpy.context, folder, size=64)  # bakes by default, the set at its own size
            self.assertEqual(result["sets"]["Hull"]["size"], 512)
            self.assertEqual(tuple(bpy.data.images["Hull_BaseColor.png"].size), (512, 512))
            self.assertEqual(result["sets"]["Hull"]["materials"], 2)
            self.assertEqual(result["sets"]["Hull"]["overlapsLeft"], 0)
            self.assertGreaterEqual(result["sets"]["Hull"]["separatedFaces"], 1)  # the panel's second copy
            self.assertEqual(result["moved"], ["upstream"])
            for obj in (body, panel):
                self.assertEqual([s.material.name for s in obj.material_slots], ["Hull"])
                self.assertEqual([layer.name for layer in obj.data.uv_layers], ["UVMap", "Source"])
            self.assertEqual([tuple(d.uv) for d in body.data.uv_layers["Source"].data], source_uvs)
            findings = checks.run(self.scene, folder)
            self.assertEqual([f for f in _errors(findings) if f["check"] in ("uvs", "images", "liveries")], [])

            baked = folder / "painter" / "source" / "Hull_BaseColor.png"
            self.assertTrue(baked.is_file())
            self.assertTrue((folder / "textures" / "default" / "Hull_BaseColor.png").is_file())
            self.assertTrue((folder / "painter" / "source" / "upstream" / "paint.png").is_file())
            self.assertFalse((folder / "textures" / "upstream").exists())
            image = bpy.data.images["Hull_BaseColor.png"]
            self.assertEqual(image["src.license"], "GPL-2.0-or-later")
            pixels = list(image.pixels)
            colours = {(round(pixels[i], 1), round(pixels[i + 1], 1), round(pixels[i + 2], 1))
                       for i in range(0, len(pixels), 4)}
            self.assertIn((0.2, 0.4, 0.9), colours)  # the upstream image, read through Source
            self.assertIn((1.0, 0.0, 0.0), colours)  # the plain material's colour

            self.assertEqual(bpy.data.materials["Hull"]["painter.sdSize"], 1024)
            self.assertEqual(bpy.data.materials["Hull"]["painter.basis"], "uastc")
            bpy.data.texts[unwrap.SETS_TEXT].clear()
            bpy.data.texts[unwrap.SETS_TEXT].write(json.dumps({"Hull": {"materials": ["HULL.*"], "size": 512}}))
            again = unwrap.unwrap(bpy.context, folder)
            self.assertEqual((again["sets"], again["skipped"]), ({}, ["Hull"]))
            self.assertNotIn("painter.sdSize", bpy.data.materials["Hull"])  # follows the text, no new unwrap
            self.assertNotIn("painter.basis", bpy.data.materials["Hull"])
            self.assertEqual(bpy.ops.acpack.send_to_painter(), {"FINISHED"})
            sidecar = json.loads(next((folder / "painter").glob("*.painter.json")).read_text(encoding="utf-8"))
            self.assertEqual(sidecar["baseImages"], {"Hull": "source/Hull_BaseColor.png"})
            self.assertEqual(sidecar["resolutions"], {"Hull": 512})

    def test_without_bake(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            body, _panel = self.model(folder)
            bpy.data.texts.new(unwrap.SETS_TEXT).write(json.dumps({"Hull": ["hull.*"]}))
            unwrap.unwrap(bpy.context, folder, bake=False)
            hull = bpy.data.materials["Hull"]
            self.assertFalse([n for n in hull.node_tree.nodes if n.type == "TEX_IMAGE"])
            self.assertFalse((folder / "painter" / "source" / "Hull_BaseColor.png").exists())
            self.assertEqual(bpy.ops.acpack.send_to_painter(), {"FINISHED"})
            sidecar = json.loads(next((folder / "painter").glob("*.painter.json")).read_text(encoding="utf-8"))
            self.assertEqual(sidecar["textureSets"], ["Hull"])
            self.assertEqual(sidecar["baseImages"], {})


class LodTest(Base):
    def grid(self, name, collection, cuts=20, x=0.0):
        """A flat (cuts x cuts) quad grid with UVs over 0..1: 2 * cuts * cuts triangles."""
        vertices = [(x + i / cuts, j / cuts, 0.0) for j in range(cuts + 1) for i in range(cuts + 1)]
        faces = [(j * (cuts + 1) + i, j * (cuts + 1) + i + 1, (j + 1) * (cuts + 1) + i + 1, (j + 1) * (cuts + 1) + i)
                 for j in range(cuts) for i in range(cuts)]
        obj = _mesh(name, vertices, faces, collection=collection)
        layer = obj.data.uv_layers.new(name="UVMap")
        for loop in obj.data.loops:
            co = obj.data.vertices[loop.vertex_index].co
            layer.data[loop.index].uv = (co.x - x, co.y)
        return obj

    def model(self):
        self.prepared()
        body = self.grid("Body", "Exterior")
        part, joint = self.elevator()
        group = bpy.data.collections.new("Group.Wheelpants")
        bpy.data.collections["Exterior"].children.link(group)
        self.grid("Wheelpant", group.name, cuts=8, x=2.0)
        hidden = self.grid("Cover", "Exterior", cuts=2, x=4.0)
        hidden.hide_set(True)
        bpy.context.view_layer.update()
        return body, part, joint

    def test_levels_follow_exterior(self):
        body, part, joint = self.model()
        result = lods.make_lods(bpy.context, [0.5, 0.25])
        self.assertEqual([r["collection"] for r in result], ["Exterior.LOD1", "Exterior.LOD2"])
        self.assertEqual(result[0]["trianglesBefore"], 800 + 2 + 128 + 8)
        lod1, lod2 = (bpy.data.objects[f"Body.LOD{n}"] for n in (1, 2))
        self.assertLess(lods.triangles(lod1), 800 * 0.55)
        self.assertLess(lods.triangles(lod2), lods.triangles(lod1))
        self.assertEqual(lods.triangles(bpy.data.objects["Cover.LOD2"]), 8)  # below MIN_TRIANGLES: kept
        self.assertEqual(lod1.data.uv_layers[0].name, "UVMap")
        # The rig and the part groups as in Exterior
        copy = bpy.data.objects[f"{joint.name}.LOD1"]
        self.assertEqual(bpy.data.objects["Elevator.LOD1"].parent, copy)
        self.assertEqual((copy["rig.channel"], list(copy["rig.map"])), (joint["rig.channel"], list(joint["rig.map"])))
        self.assertAlmostEqual((copy.matrix_world.translation - joint.matrix_world.translation).length, 0.0)
        self.assertIn("Group.Wheelpants.LOD1", bpy.data.collections["Exterior.LOD1"].children)
        self.assertTrue(bpy.data.objects["Cover.LOD1"].hide_get())
        self.assertEqual(export.part_groups(self.scene), ["Wheelpants"])
        findings = checks.run(self.scene, None)
        self.assertEqual([f for f in _errors(findings) if f["check"] in ("lods", "uvs", "joints", "names")], [])
        self.assertEqual(len([j for j in export.joint_records(self.scene) if j["node"] == joint.name]), 1)
        with tempfile.TemporaryDirectory() as tmp:
            names = export.export_glb(bpy.context, bpy.data.collections["Exterior.LOD1"], Path(tmp) / "lod1.glb",
                                      Path(tmp))
            self.assertTrue({"Body", "Elevator", joint.name, "Wheelpant"} <= set(names))

        # A changed joint is caught; made again, the levels follow Exterior and stale ones go
        copy["rig.channel"] = "surface.rudder"
        self.assertEqual(len(_errors(checks.run(self.scene, None), "lods")), 1)
        self.scene[lods.RATIOS_PROP] = "0.3"
        self.assertEqual(bpy.ops.acpack.make_lods(), {"FINISHED"})
        self.assertEqual([c.name for c in lods.level_collections(self.scene)], ["Exterior.LOD1"])
        self.assertNotIn("Body.LOD2", bpy.data.objects)
        self.assertEqual(_errors(checks.run(self.scene, None), "lods"), [])

    def test_bad_ratios(self):
        self.model()
        for text in ("0.25 0.5", "1.5", "half"):
            self.scene[lods.RATIOS_PROP] = text
            with self.assertRaises(lods.LodError):
                lods.ratios(self.scene)


class OverlaysTest(Base):
    """The gear legs and the ground drawn in the viewport (overlays.py): their geometry, fields and handles."""

    def setUp(self):
        super().setUp()
        overlays.invalidate()
        self.prepared()
        self.clear()

    def clear(self):
        """No gear legs (Prepare Scene adds stubs)."""
        for obj in physics.physics_objects("gear", visible=False):
            bpy.data.objects.remove(obj)

    def leg(self, name, at, radius=0.2, sag=0.05):
        bpy.context.scene.cursor.location = at
        self.assertEqual(bpy.ops.acpack.add_physics(kind="gear", name=name), {"FINISHED"})
        obj = bpy.data.objects["Gear." + name]
        obj.acpack_tire_radius = radius
        obj.acpack_static_sag = sag
        return obj

    def tricycle(self, nose_drop=0.0, left_drop=0.0):
        """Nose 2 m ahead of the mains (2.5 m wheelbase), mains 2 m apart; a drop lowers that wheel."""
        return [self.leg("Nose", (0.0, -2.0, -nose_drop)), self.leg("MainL", (1.0, 0.5, -left_drop)),
                self.leg("MainR", (-1.0, 0.5, 0.0))]

    def test_add_gear_leg(self):
        bpy.context.scene.cursor.location = (0.5, -1.0, 0.3)
        self.assertEqual(bpy.ops.acpack.add_physics(kind="gear", name="Nose"), {"FINISHED"})
        obj = bpy.data.objects["Gear.Nose"]
        self.assertIn(obj.name, bpy.data.collections["Physics"].objects)
        self.assertEqual(bpy.context.view_layer.objects.active, obj)
        expected = dict(physics.GEAR_DEFAULTS, steer=1, maxSteerDeg=30.0)  # the Nose preset steers
        self.assertEqual({f: obj["fm." + f] for f in physics.GEAR_DEFAULTS}, expected)
        self.assertAlmostEqual(obj.empty_display_size, physics.GEAR_DEFAULTS["tireRadiusM"])
        m = obj.matrix_world
        self.assertAlmostEqual((m.translation - Vector((0.5, -1.0, 0.3))).length, 0.0, places=6)
        self.assertAlmostEqual((m.to_3x3() @ Vector((1, 0, 0)) - overlays.FORWARD).length, 0.0, places=6)
        self.assertAlmostEqual((m.to_3x3() @ Vector((0, 0, 1)) - overlays.UP).length, 0.0, places=6)
        self.assertEqual(bpy.data.objects["Gear.Nose"]["fm.brakeChannel"], -1)
        with self.assertRaises(RuntimeError):  # exists already: reported as an error
            bpy.ops.acpack.add_physics(kind="gear", name="Nose")
        self.assertEqual(len([o for o in bpy.data.objects if o.name.startswith("Gear.Nose")]), 1)

    def test_typed_fields(self):
        obj = self.leg("Nose", (0, 0, 0))
        obj.acpack_tire_radius = 0.2
        self.assertEqual(obj["fm.tireRadiusM"], 0.2)  # rounded, not 0.20000000298 from the float property
        self.assertAlmostEqual(obj.empty_display_size, 0.2, places=6)
        obj.acpack_tire_radius = 0.001
        self.assertEqual(obj["fm.tireRadiusM"], 0.01)
        obj.acpack_travel = -1.0
        self.assertEqual(obj["fm.travelM"], 0.0)
        obj.acpack_steer = "1"
        obj.acpack_max_steer = 30.0
        obj.acpack_brake = 1
        self.assertEqual((obj["fm.steer"], obj["fm.maxSteerDeg"], obj["fm.brakeChannel"]), (1, 30.0, 1))
        self.assertEqual(obj.acpack_steer, "1")
        del obj["fm.tireRadiusM"]
        obj.empty_display_size = 0.31
        self.assertAlmostEqual(obj.acpack_tire_radius, 0.31, places=6)  # no field: the display size
        other = bpy.data.objects.new("Force.Thrust2", None)  # not in Physics
        other.acpack_travel = 0.5
        self.assertNotIn("fm.travelM", other)
        self.assertAlmostEqual(other.acpack_travel, physics.GEAR_DEFAULTS["travelM"], places=6)  # read: the default

    def test_leg_state(self):
        obj = self.leg("Nose", (0.0, -2.0, 1.0), radius=0.25, sag=0.1)
        obj["fm.travelM"] = 0.3
        state = overlays.leg_state(obj)
        self.assertAlmostEqual((state["static"] - Vector((0.0, -2.0, 1.1))).length, 0.0, places=6)
        self.assertAlmostEqual((state["contact"] - Vector((0.0, -2.0, 0.85))).length, 0.0, places=6)
        self.assertAlmostEqual(state["travel"], 0.3)
        tilted = overlays.leg_state(obj, Vector((0.0, 1.0, -1.0)))
        self.assertAlmostEqual((tilted["contact"] - tilted["static"]).length, 0.25, places=6)

    def test_ground_and_attitude(self):
        legs = [overlays.leg_state(g) for g in self.tricycle()]
        point, normal = overlays.ground_plane(legs)
        self.assertAlmostEqual((normal - overlays.UP).length, 0.0, places=6)
        self.assertAlmostEqual(point.z, -0.15, places=6)  # sag 0.05 up, radius 0.2 down
        self.assertEqual(overlays.attitude_text(*overlays.attitude(normal)), "level, wings level")
        self.assertIsNone(overlays.ground_plane(legs[:2]))

        # the nose wheel 10 cm lower: the aircraft rests nose up, by atan(0.1 / 2.5)
        self.clear()
        legs = [overlays.leg_state(g) for g in self.tricycle(nose_drop=0.1)]
        pitch, roll = overlays.attitude(overlays.ground_plane(legs)[1])
        self.assertAlmostEqual(pitch, math.degrees(math.atan(0.1 / 2.5)), places=3)
        self.assertAlmostEqual(roll, 0.0, places=6)
        self.assertEqual(overlays.attitude_text(pitch, roll), "2.3° nose up, wings level")
        # the left main 10 cm lower: the left side lifted, the right wing down by atan(0.1 / 2)
        self.clear()
        legs = [overlays.leg_state(g) for g in self.tricycle(left_drop=0.1)]
        pitch, roll = overlays.attitude(overlays.ground_plane(legs)[1])
        self.assertAlmostEqual(roll, math.degrees(math.atan(0.1 / 2.0)), places=3)
        self.assertIn("right wing down", overlays.attitude_text(pitch, roll))

    def test_gear_legs_and_lowest_part(self):
        gears = self.tricycle()
        hidden = self.leg("Tail", (0.0, 6.0, 0.5))
        hidden.hide_set(True)
        self.assertEqual(sorted(g.name for g in overlays.gear_legs(self.scene)),
                         ["Gear.MainL", "Gear.MainR", "Gear.Nose"])
        # a belly antenna 0.4 m above the ground (at z = -0.15), and a wheel fairing at the left main's contact
        _mesh("Antenna", [(0, -1, 0.25), (0.1, -1, 0.25), (0.1, -0.9, 0.3)], [(0, 1, 2)])
        _mesh("Fairing", [(1.0, 0.5, -0.1), (1.1, 0.5, 0.2), (1.0, 0.6, 0.2)], [(0, 1, 2)])
        bpy.context.view_layer.update()
        legs = [overlays.leg_state(g) for g in gears]
        plane = overlays.ground_plane(legs)
        name, height = overlays.lowest_part(plane, legs)
        self.assertEqual(name, "Antenna")
        self.assertAlmostEqual(height, 0.4, places=5)
        # the antenna lowered below the ground: a changed mesh is read again
        antenna = bpy.data.objects["Antenna"]
        antenna.data.vertices[0].co.z = -0.25
        antenna.data.update()
        bpy.context.view_layer.update()
        name, height = overlays.lowest_part(plane, legs)
        self.assertEqual(name, "Antenna")
        self.assertAlmostEqual(height, -0.1, places=5)

    def test_handle_drag(self):
        # looking down from above at a leg whose travel runs up Z: the ray closest to the axis at z = 0.4
        t = overlays.axis_param(Vector((0.0, 1.0, 0.4)), Vector((0.0, -1.0, 0.0)), Vector((0.0, 0.0, 0.0)),
                                Vector((0.0, 0.0, 1.0)))
        self.assertAlmostEqual(t, 0.4)
        self.assertIsNone(overlays.axis_param(Vector((0, 0, 5)), Vector((0, 0, -1)), Vector((0, 0, 0)),
                                              Vector((0, 0, 1))))
        self.assertAlmostEqual(overlays.drag_value(0.15, 0.1, 0.3, 0.0), 0.35)
        self.assertAlmostEqual(overlays.drag_value(0.15, 0.1, 0.3, 0.0, precise=True), 0.17)
        self.assertAlmostEqual(overlays.drag_value(0.15, 0.1, 0.312, 0.0, snap=True), 0.36)
        self.assertEqual(overlays.drag_value(0.15, 0.3, 0.0, 0.01), 0.01)

    def test_registered(self):
        for cls in (*overlays.CLASSES, *physics.CLASSES):
            self.assertIn("bl_rna", cls.__dict__, cls.__name__)  # given to a class when registered
        self.assertIn(overlays._on_depsgraph, bpy.app.handlers.depsgraph_update_post)
        settings = self.scene.acpack
        self.assertTrue(all(getattr(settings, name) for name in overlays.TOGGLES))
        for field in physics.FIELDS.values():
            self.assertTrue(hasattr(bpy.types.Object, field.prop), field.prop)


class PhysicsLibraryTest(Base):
    """The other Physics kinds (physics.py): naming, adding, typed fields, and what the viewport draws of them."""

    def setUp(self):
        super().setUp()
        self.prepared()

    def add(self, kind, name="", at=(0.0, 0.0, 0.0)):
        bpy.context.scene.cursor.location = at
        obj = physics.add_object(bpy.context, kind, name)
        self.assertEqual(physics.kind_of(obj).id, kind)
        return obj

    def test_kinds_of_the_stubs(self):
        kinds = {o.name: physics.kind_of(o).id for o in physics.physics_objects(visible=False)}
        self.assertEqual(kinds["CenterOfMass"], "mass")
        self.assertEqual(kinds["Force.Weight"], "force")
        self.assertEqual(kinds["Surface.Wing"], "surface")
        self.assertEqual(kinds["Panel.WingInnerL"], "panel")
        self.assertEqual(kinds["Gear.Nose"], "gear")
        self.assertEqual(kinds["PropellerDisc"], "propeller")
        self.assertEqual(kinds["EyePoint"], "eye")
        # a part named like a Physics object elsewhere isn't one
        outside = _mesh("Panel.Instruments", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)], "Cockpit")
        self.assertIsNone(physics.kind_of(outside))
        self.assertNotIn(outside, physics.physics_objects())
        # every stub has a label, as the viewport writes it
        for obj in physics.physics_objects(visible=False):
            at, first, second, colour = overlays.label(obj)
            self.assertTrue(first, obj.name)
        self.assertEqual(overlays.label(bpy.data.objects["Force.Weight"])[2], "Weight · full scale 9807 N")

    def test_add_presets_and_singles(self):
        self.assertRaises(physics.AddError, physics.add_object, bpy.context, "mass")  # Prepare Scene made it
        bpy.data.objects.remove(bpy.data.objects["EyePoint"])
        eye = self.add("eye", at=(0.3, -0.4, 0.6))
        self.assertEqual(eye.name, "EyePoint")
        weight = bpy.data.objects["Force.Weight"]
        bpy.data.objects.remove(weight)
        weight = self.add("force", "Weight")
        self.assertEqual(weight["fm.role"], "Weight")
        self.assertAlmostEqual((weight.matrix_world.to_3x3().col[0] - Vector((0, 0, -1))).length, 0.0, places=6)
        nav = self.add("light", "NavLeft", at=(5.0, 0.0, 1.0))
        self.assertEqual((nav["fm.kind"], list(nav["fm.color"])), ("marker", [0.9, 0.1, 0.1]))
        self.assertIn("fm.glowSizeM", nav)
        self.assertNotIn("fm.outerConeDeg", nav)  # a marker has no cone
        landing = self.add("light", "Landing")
        self.assertEqual((landing["fm.kind"], landing["fm.outerConeDeg"]), ("spot", 20.0))
        self.assertNotIn("fm.glowSizeM", landing)
        strike = self.add("strike", "Propeller")
        self.assertEqual((strike.type, strike["fm.shape"], strike.display_type), ("MESH", "capsule", "WIRE"))
        self.assertTrue(strike.hide_render)
        sound = self.add("sound", "Horn")
        self.assertEqual((sound["snd.mode"], sound["snd.falloffM"]), (0, 0.0))
        self.assertNotIn("snd.trigger", sound)  # a one-shot's only
        self.assertRaises(physics.AddError, physics.add_object, bpy.context, "sound", "")
        fin = bpy.data.objects["Surface.Fin"]
        self.assertAlmostEqual((fin.matrix_world.to_3x3().col[2] - Vector((-1, 0, 0))).length, 0.0, places=6)

    def test_panel_goes_under_a_surface(self):
        bpy.context.view_layer.objects.active = bpy.data.objects["Force.Thrust"]
        self.assertRaises(physics.AddError, physics.add_object, bpy.context, "panel", "Strake")
        wing = bpy.data.objects["Surface.Wing"]
        bpy.context.view_layer.objects.active = wing
        panel = self.add("panel", "Strake", at=(0.0, -1.0, 1.0))
        self.assertEqual(panel.parent, wing)
        self.assertAlmostEqual((panel.matrix_world.translation - Vector((0, -1, 1))).length, 0.0, places=5)
        self.assertEqual(panel["fm.modulator"], "")
        # chord 1 m along the wing's X (forward): the station a quarter chord behind the leading edge
        corners, station, lift = overlays.panel_station(panel)
        self.assertAlmostEqual((station - Vector((0.0, -1.25, 1.0))).length, 0.0, places=5)
        self.assertAlmostEqual((lift - Vector((0, 0, 1))).length, 0.0, places=5)
        panel.acpack_chord_fraction = 0.5
        self.assertAlmostEqual((overlays.panel_station(panel)[1] - Vector((0.0, -1.0, 1.0))).length, 0.0, places=5)
        export_panels = {p["name"]: p for s in export.surface_records(physics.physics_objects(visible=False))
                         for p in s["panels"]}
        self.assertAlmostEqual(export_panels["Strake"]["chordM"], 1.0, places=5)
        self.assertAlmostEqual(export_panels["Strake"]["chordFraction"], 0.5)

    def test_typed_fields_of_every_kind(self):
        thrust = bpy.data.objects["Force.Thrust"]
        thrust.acpack_role = "Drag"
        self.assertEqual(thrust["fm.role"], "Drag")
        thrust.acpack_full_scale_n = 1234.56
        self.assertEqual(thrust["fm.fullScaleN"], 1234.6)
        mass = bpy.data.objects["CenterOfMass"]
        mass.acpack_inertia = (1.0, 2.0, 3.0)
        self.assertEqual(list(mass["fm.inertia"]), [1.0, 2.0, 3.0])
        wing = bpy.data.objects["Surface.Wing"]
        self.assertEqual(wing.acpack_polar, "analytic")
        self.assertAlmostEqual(wing.acpack_polar_stall_alpha_deg, 16.0)
        wing.acpack_polar = "wing"
        visible = [f.key for f in physics.BY_ID["surface"].fields if f.show is None or f.show(wing)]
        self.assertNotIn("fm.polar.stallAlphaDeg", visible)  # tables, not the analytic parameters
        light = self.add("light", "Beacon")
        light.acpack_color = (0.5, 0.25, 1.0)
        self.assertEqual(list(light["fm.color"]), [0.5, 0.25, 1.0])
        self.assertEqual(light.acpack_kind, "marker")
        light.acpack_kind = "spot"
        self.assertEqual(light["fm.kind"], "spot")
        sound = self.add("sound", "Stall")
        sound.acpack_snd_mode = "1"
        sound.acpack_snd_channel = "event.stallWarning"
        self.assertEqual((sound["snd.mode"], sound["snd.channel"]), (1, "event.stallWarning"))
        self.assertTrue(physics.FIELDS["snd.trigger"].show(sound))
        disc = bpy.data.objects["PropellerDisc"]
        disc.acpack_radius_m = 1.1
        self.assertEqual((disc["fm.radiusM"], round(disc.empty_display_size, 4)), (1.1, 1.1))
        # what the exporter reads back
        flight = export.flight_records(self.scene, physics.physics_objects(visible=False), {}, {})
        self.assertEqual({f["name"]: f["role"] for f in flight["forces"]}["Thrust"], "Drag")
        self.assertEqual({l["name"]: l["kind"] for l in flight["lights"]}["Beacon"], "spot")
        self.assertEqual({s["name"]: s["channel"] for s in flight["sounds"]}["Stall"], "event.stallWarning")

    def test_drawn_shapes(self):
        spot = self.add("light", "Landing", at=(0.0, -1.0, 0.0))
        o, x, y, z, (along, outer), (inner_along, inner) = overlays.spot_cone(spot)
        # 300 m reach: the sides drawn 2 m long, the rims where they end
        self.assertAlmostEqual(math.hypot(along, outer), overlays.SPOT_LENGTH_M)
        self.assertAlmostEqual(outer / along, math.tan(math.radians(20.0)))
        self.assertAlmostEqual(math.hypot(inner_along, inner), overlays.SPOT_LENGTH_M)
        spot.acpack_outer_cone_deg = 80.0  # a courtesy light's wide cone stays within 2 m of its lens
        self.assertLess(overlays.spot_cone(spot)[4][1], overlays.SPOT_LENGTH_M)
        self.assertAlmostEqual((x - overlays.FORWARD).length, 0.0, places=6)
        eye = bpy.data.objects["EyePoint"]
        origin, corners, up = overlays.eye_frustum(eye)
        centre = sum(corners, Vector()) / 4.0
        self.assertAlmostEqual((centre - origin).length, overlays.EYE_DEPTH_M, places=5)
        width = (corners[0] - corners[1]).length
        self.assertAlmostEqual(width / (corners[1] - corners[2]).length, overlays.EYE_ASPECT, places=5)
        lines = overlays.capsule_lines(Matrix.Identity(4), 0.2, 0.5, segments=8)
        self.assertEqual(len(lines) % 2, 0)
        self.assertAlmostEqual(max(v.z for v in lines), 0.7, places=6)  # the cap's top: half height + radius
        self.assertEqual(len(overlays.box_edges([Vector(c) for c in bpy.data.objects["Panel.Fin"].bound_box])), 24)
        self.assertEqual(len(overlays.arrow(Vector(), Vector((0, 0, 1)), Vector((1, 0, 0)))), 6)


class KeyPointTest(Base):
    """Key points (Point.<Name>): presets, their record in flight.bin, the Points check and Export for iClone."""

    def setUp(self):
        super().setUp()
        self.prepared()

    def add(self, name, at=(0.0, 0.0, 0.0)):
        bpy.context.scene.cursor.location = at
        return physics.add_object(bpy.context, "point", name)

    def test_presets_and_labels(self):
        pilot, hand = self.add("Pilot", (0.3, -1.0, 0.2)), self.add("PilotHandL", (0.5, -1.4, 0.6))
        self.assertEqual((pilot.get("point.kind"), pilot.get("point.role")), ("Seat", "pilot"))
        self.assertEqual((hand.get("point.kind"), hand.get("point.side"), hand.get("point.seat")), ("Grip", "L", "Pilot"))
        self.assertIs(overlays.seat_of(hand), pilot)
        self.assertEqual(overlays.label(pilot)[2], "Seat · pilot")
        self.assertEqual(overlays.label(hand)[2], "Grip · left · Pilot")
        other = self.add("Hatch")
        self.assertEqual(other.get("point.kind", "Attach"), "Attach")
        self.assertIn("Pilot", physics._search_seats(None, None, "pil"))

    def test_records_and_node(self):
        door = _mesh("DoorL", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)])
        loose = bpy.data.objects.new("Helper", None)
        self.scene.collection.objects.link(loose)
        pilot, step = self.add("Pilot", (0.3, -1.0, 0.2)), self.add("Step", (1.0, 0.0, -0.5))
        step["point.tags"] = "boarding, left "
        step.parent = door
        grab = self.add("Grab")
        grab.parent = loose
        records = {r["name"]: r for r in export.point_records(self.scene, physics.physics_objects(visible=False))}
        self.assertEqual(records["Pilot"]["role"], "pilot")
        self.assertEqual(records["Pilot"]["side"], "")
        self.assertEqual(records["Step"]["node"], "DoorL")
        self.assertEqual(records["Step"]["tags"], ["boarding", "left"])
        self.assertEqual(records["Grab"]["node"], "")  # its parent isn't exported: it follows the aircraft
        # the pack frame: Blender's x is port, the pack's y starboard
        self.assertAlmostEqual(records["Pilot"]["origin"][1], -0.3, places=6)
        warnings = [f for f in checks.run(self.scene, None) if f["check"] == "points"]
        self.assertEqual([(f["level"], f["objects"]) for f in warnings], [("warning", ["Point.Grab"])])

    def test_check_errors(self):
        foot = self.add("PilotFootR")  # names Pilot, which isn't there
        odd = self.add("Odd")
        odd["point.kind"] = "Elbow"
        found = {tuple(f["objects"]) for f in _errors(checks.run(self.scene, None), "points")}
        self.assertEqual(found, {("Point.PilotFootR",), ("Point.Odd",)})
        self.add("Pilot")
        found = {tuple(f["objects"]) for f in _errors(checks.run(self.scene, None), "points")}
        self.assertEqual(found, {("Point.Odd",)})
        foot["point.seat"] = "Odd"  # not a seat
        found = {tuple(f["objects"]) for f in _errors(checks.run(self.scene, None), "points")}
        self.assertIn(("Point.PilotFootR",), found)

    def test_export_for_iclone(self):
        _mesh("Fuselage", [(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)])
        self.scene["pack.id"] = "TestPlane"
        self.add("Pilot", (0.3, -1.0, 0.2))
        self.add("PilotHandL")
        self.add("Camera")  # no marker for a camera
        before = set(bpy.data.objects.keys())
        with tempfile.TemporaryDirectory() as folder:
            result = iclone.export_for_iclone(bpy.context, Path(folder))
            data = Path(result["file"]).read_bytes()
            self.assertEqual(Path(result["file"]), Path(folder) / "iclone" / "TestPlane-iclone.fbx")
        self.assertEqual(sorted(result["markers"]), ["Marker.Pilot", "Marker.PilotHandL"])
        self.assertIn(b"Marker.Pilot", data)
        self.assertIn(b"Fuselage", data)
        self.assertEqual(set(bpy.data.objects.keys()), before)
        self.assertFalse([m for m in bpy.data.meshes if m.name.startswith("Marker.")])
        for collection in ("Exterior", "Cockpit"):
            for obj in bpy.data.collections[collection].all_objects:
                obj.hide_set(True)
        with self.assertRaises(iclone.ICloneError):
            iclone.export_for_iclone(bpy.context, Path(tempfile.gettempdir()))


class PlateTest(Base):
    """Widget plates (Plate.<Name>): presets, drawing, handles, their record in flight.bin and the Plates check."""

    def setUp(self):
        super().setUp()
        self.prepared()

    def add(self, name, at=(0.3, -1.4, 0.8)):
        bpy.context.scene.cursor.location = at
        return physics.add_object(bpy.context, "plate", name)

    def gauge(self, name):
        return _mesh(name, [(0, 0, 0), (0.01, 0, 0), (0, 0, 0.01)], [(0, 1, 2)], "Cockpit")

    def test_presets_drawing_and_handles(self):
        plate = self.add("AirspeedIndicator")
        self.assertEqual(physics.kind_of(plate).id, "plate")
        self.assertEqual(plate.get("plate.widget"), "AirspeedIndicator")
        # facing the pilot: local X to starboard, Z up, the face towards +Y (aft)
        o, x, y, z = overlays._axes(plate)
        self.assertAlmostEqual((x - Vector((-1, 0, 0))).length, 0.0, places=6)
        self.assertAlmostEqual((z - Vector((0, 0, 1))).length, 0.0, places=6)
        plate.acpack_plate_width_m, plate.acpack_plate_height_m = 0.1, 0.06
        corners = overlays.plate_corners(plate)
        self.assertAlmostEqual((corners[1] - corners[0]).length, 0.1, places=6)
        self.assertAlmostEqual((corners[3] - corners[0]).length, 0.06, places=6)
        centre = sum(corners, Vector()) / 4.0
        self.assertAlmostEqual(centre.y - o.y, overlays.PLATE_FRONT_M, places=6)  # in front of the panel
        self.assertEqual([(h.key, h.scale) for h in physics.BY_ID["plate"].handles],
                         [("plate.widthM", 0.5), ("plate.heightM", 0.5)])
        # the label names the widget, also for an unselected plate
        self.assertEqual(overlays.label(plate)[1:3], ("AirspeedIndicator", "0.100 × 0.060 m"))
        self.assertIn("plate", overlays.ALWAYS_LABELLED)
        other = self.add("Clock")
        self.assertEqual(overlays.label(other)[1], "Clock (no widget)")
        self.assertEqual([round(v, 3) for v in (other.acpack_plate_width_m, other.acpack_plate_height_m)], [0.08, 0.08])

    def test_hidden_parts(self):
        face, needle = self.gauge("AsiFace"), self.gauge("AsiNeedle")
        plate = self.add("AirspeedIndicator")
        plate.acpack_plate_hides = "AsiFace, AsiNeedle"
        self.assertEqual(overlays.hidden_parts(plate), [face, needle])
        self.assertEqual(overlays.label(plate)[2], "0.080 × 0.080 m · hides 2 parts")
        # the search completes the last name, leaving out those listed
        found = physics._search_parts(None, bpy.context, "AsiFace, asi")
        self.assertEqual(found, ["AsiFace, AsiNeedle"])
        self.assertIn("AirspeedIndicator", physics._search_widgets(None, bpy.context, "speed"))

    def test_records_and_check(self):
        self.gauge("AsiFace")
        panel = self.gauge("PanelLeft")
        plate = self.add("AirspeedIndicator", at=(0.3, -1.4, 0.8))
        plate.acpack_plate_hides = "AsiFace"
        plate.parent = panel
        records = {r["name"]: r for r in export.plate_records(self.scene, physics.physics_objects(visible=False))}
        record = records["AirspeedIndicator"]
        self.assertEqual((record["widget"], record["node"], record["hides"]), ("AirspeedIndicator", "PanelLeft",
                                                                               ["AsiFace"]))
        self.assertAlmostEqual(record["widthM"], 0.08)
        self.assertEqual([round(v, 6) for v in record["origin"]], [1.4, -0.3, 0.8])
        # in the pack frame: x along the width to the right (+y), z up, y out of the face (aft, -x)
        q = Quaternion((record["rotation"][3], *record["rotation"][:3]))
        for axis, expected in (((1, 0, 0), (0, 1, 0)), ((0, 0, 1), (0, 0, 1)), ((0, 1, 0), (-1, 0, 0))):
            self.assertAlmostEqual((q @ Vector(axis) - Vector(expected)).length, 0.0, places=5)
        self.assertFalse([f for f in checks.run(self.scene, None) if f["check"] == "plates"])
        # no widget, a part that isn't there, a part two plates hide
        bare = self.add("Spare")
        bare["plate.widget"] = ""
        bare.acpack_plate_hides = "AsiFace, Gone"
        findings = [f for f in checks.run(self.scene, None) if f["check"] == "plates"]
        errors = sorted(f["message"] for f in findings if f["level"] == "error")
        self.assertEqual(len(errors), 2)
        self.assertIn("Plate.Spare hides Gone", errors[0] + errors[1])
        warnings = [f for f in findings if f["level"] == "warning"]
        self.assertEqual(warnings[0]["objects"], ["Plate.AirspeedIndicator", "Plate.Spare"])


if __name__ == "__main__":
    acpack_scene.register()
    result = unittest.main(argv=["run_tests"], exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
