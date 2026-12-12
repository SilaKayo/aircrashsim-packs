# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Tests for acpack. Run from builder/: python -m unittest discover -s tests"""

import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from acpack import FORMAT_VERSION, binary, ktx2, licenses, pack
from acpack.__main__ import main
from acpack.hashing import git_blob_id, sha256_bytes
from acpack.ids import PackIdError, is_pack_id, require_pack_id, suggest_pack_id
from acpack.notice import pack_license, render_notice
from acpack.served import ServedError, build_served
from acpack.upstream import PinError, build_upstream_links, file_licenses


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class UpstreamRepo:
    """A throwaway Git repository standing in for an upstream aircraft."""

    FILES = {
        "Models/plane.ac": b"AC3Db\nOBJECT world\n",
        "Models/plane.xml": b"<PropertyList>\r\n</PropertyList>\r\n",  # CRLF on purpose
        "Sounds/engine.wav": b"RIFF....WAVEfmt ",
        "Sounds/stall.wav": b"RIFF....stall",
        "Nasal/startup.nas": b"print('not taken');\n",
    }

    def __init__(self, root: Path):
        self.dir = root / "upstream"
        self.dir.mkdir()
        _git(self.dir, "init", "-q")
        _git(self.dir, "config", "core.autocrlf", "false")
        for path, data in self.FILES.items():
            target = self.dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        _git(self.dir, "add", "-A")
        _git(self.dir, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", "upstream")
        self.commit = _git(self.dir, "rev-parse", "HEAD")

    def spec(self, **upstream_overrides) -> dict:
        upstream = {
            "name": "plane",
            "repo": "https://example.invalid/plane",
            "dir": str(self.dir),
            "license": "GPL-2.0-or-later",
            "paths": ["Models/*", "Sounds/*.wav"],
            "files": {"Sounds/stall.wav": {"license": "LicenseRef-CC-BY", "author": "Someone",
                                           "source": "https://example.invalid/stall"}},
        }
        upstream.update(upstream_overrides)
        return {"pack": "PLANE", "upstreams": [upstream]}


class LicensesTest(unittest.TestCase):
    def test_combine(self):
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "CC0-1.0"]), "GPL-2.0-or-later")
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "GPL-2.0-only"]), "GPL-2.0-only")
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "GPL-3.0-or-later"]), "GPL-3.0-or-later")
        self.assertEqual(licenses.combine(["GPL-3.0-or-later", "GPL-3.0-only"]), "GPL-3.0-only")
        self.assertEqual(licenses.combine(["CC0-1.0", "LicenseRef-KayoGames"]), licenses.OWN_LICENSE)
        with self.assertRaises(licenses.LicenseConflict):
            licenses.combine(["GPL-2.0-only", "GPL-3.0-or-later"])

    def test_requires_source(self):
        self.assertTrue(licenses.requires_source("GPL-2.0-only"))
        self.assertTrue(licenses.requires_source("CC-BY-SA-4.0"))
        self.assertFalse(licenses.requires_source("CC-BY-4.0"))
        self.assertFalse(licenses.requires_source(licenses.OWN_LICENSE))


class PackIdTest(unittest.TestCase):
    def test_rule(self):
        for good in ("C172P", "B737_800", "a", "Seneca_II"):
            self.assertTrue(is_pack_id(good), good)
        for bad in ("", "737_800", "_C172P", "B737-800", "C172P ", "Cessna172é", None, 172):
            self.assertFalse(is_pack_id(bad), bad)

    def test_suggestion_from_an_upstream_name(self):
        self.assertEqual(suggest_pack_id("c172p"), "C172P")
        self.assertEqual(suggest_pack_id("737-800"), "737_800")
        self.assertEqual(suggest_pack_id("  Citation--II "), "CITATION_II")
        with self.assertRaisesRegex(PackIdError, "maker's letter in front, as in B737_800"):
            require_pack_id("737-800", "pins.json's pack")
        with self.assertRaisesRegex(PackIdError, "for example C172P"):
            require_pack_id("c172p.v2", "pins.json's pack")
        self.assertEqual(require_pack_id("B737_800", "x"), "B737_800")

    def test_refused_wherever_it_enters(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = UpstreamRepo(Path(folder))
            with self.assertRaisesRegex(PackIdError, "the pin spec's pack"):
                build_upstream_links(dict(repo.spec(), pack="737-800"))
            served = Path(folder) / "staging" / "aircraft" / "737-800" / "v1" / "manifest.json"
            served.parent.mkdir(parents=True)
            served.write_bytes(b"{}")
            with self.assertRaisesRegex(ServedError, "not a pack id"):
                build_served(Path(folder) / "staging", "index-1")


class UpstreamLinksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = UpstreamRepo(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_pins_selected_files_with_hashes(self):
        links = build_upstream_links(self.repo.spec())
        upstream = links["upstreams"][0]
        self.assertEqual(upstream["commit"], self.repo.commit)
        self.assertEqual(upstream["tree"], _git(self.repo.dir, "rev-parse", "HEAD^{tree}"))
        paths = [record["path"] for record in upstream["files"]]
        self.assertEqual(paths, ["Models/plane.ac", "Models/plane.xml", "Sounds/engine.wav", "Sounds/stall.wav"])
        for record in upstream["files"]:
            data = UpstreamRepo.FILES[record["path"]]
            self.assertEqual(record["sha256"], sha256_bytes(data))
            self.assertEqual(record["blob"], git_blob_id(data))
            self.assertEqual(record["blob"], _git(self.repo.dir, "rev-parse", f"HEAD:{record['path']}"))
            self.assertEqual(record["size"], len(data))

    def test_per_file_license(self):
        links = build_upstream_links(self.repo.spec())
        found = dict(file_licenses(links))
        self.assertEqual(found["Sounds/stall.wav"], "LicenseRef-CC-BY")
        self.assertEqual(found["Models/plane.ac"], "GPL-2.0-or-later")
        stall = next(r for r in links["upstreams"][0]["files"] if r["path"] == "Sounds/stall.wav")
        self.assertEqual(stall["author"], "Someone")

    def test_unmatched_pattern_is_refused(self):
        with self.assertRaises(PinError):
            build_upstream_links(self.repo.spec(paths=["Missing/*"]))

    def test_info_for_unknown_path_is_refused(self):
        with self.assertRaises(PinError):
            build_upstream_links(self.repo.spec(files={"Sounds/nope.wav": {"license": "CC0-1.0"}}))


class ServedTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _put(self, relative: str, data: bytes):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_lists_every_file(self):
        self._put("aircraft/C172P/v1/manifest.json", b"{}")
        self._put("aircraft/C172P/v1/C172P-hd.zip", b"zip")
        served = build_served(self.root, "index-1")
        self.assertEqual(served["release"], "index-1")
        self.assertEqual(len(served["files"]), 2)
        zip_record = next(r for r in served["files"] if r["path"].endswith(".zip"))
        self.assertEqual(zip_record["pack"], "C172P")
        self.assertEqual(zip_record["version"], "v1")
        self.assertEqual(zip_record["sha256"], sha256_bytes(b"zip"))

    def test_stray_file_is_refused(self):
        self._put("aircraft/C172P/v1/C172P-hd.zip", b"zip")
        self._put("notes.txt", b"stray")
        with self.assertRaises(ServedError):
            build_served(self.root, "index-1")


class NoticeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.links = build_upstream_links(UpstreamRepo(Path(self.temp.name)).spec())
        self.info = {
            "id": "PLANE",
            "title": "Test Plane",
            "authors": {"plane": ["Ada", "Grace"]},
            "changes": [{"date": "2026-12-10", "change": "Converted to our formats"}],
            "ownFiles": [{"path": "sounds/flaps.wav", "license": "LicenseRef-KayoGames"}],
            "source": "https://example.invalid/release",
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_notice_content(self):
        text = render_notice(self.info, self.links)
        self.assertIn("**GPL-2.0-or-later**", text)
        self.assertIn("Kayo Games", text)
        self.assertIn("Authors: Ada, Grace", text)
        self.assertIn("Modifications Copyright (C) 2026 Kayo Games.", text)
        self.assertIn("- 2026-12-10: Converted to our formats", text)
        self.assertIn("`Sounds/stall.wav`, LicenseRef-CC-BY, by Someone", text)
        self.assertIn("`sounds/flaps.wav`, LicenseRef-KayoGames, by Kayo Games", text)
        self.assertIn("<https://example.invalid/release>", text)

    def test_gpl_pack_without_source_is_refused(self):
        del self.info["source"]
        with self.assertRaises(ValueError):
            render_notice(self.info, self.links)

    def test_changes_are_required(self):
        self.info["changes"] = []
        with self.assertRaises(ValueError):
            render_notice(self.info, self.links)

    def test_pack_license_includes_own_files(self):
        self.assertEqual(pack_license(self.info, self.links), "GPL-2.0-or-later")


class CommandLineTest(unittest.TestCase):
    def test_pin_and_notice(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = UpstreamRepo(root)
            spec = root / "spec.json"
            spec.write_text(json.dumps(repo.spec(dir=None)), encoding="utf-8")
            links = root / "UPSTREAM-LINKS.json"
            self.assertEqual(main(["pin", "--spec", str(spec), "-o", str(links)]), 1)  # no clone given
            self.assertEqual(main(["pin", "--spec", str(spec), "--clone", f"plane={repo.dir}", "-o", str(links)]), 0)
            self.assertEqual(json.loads(links.read_text(encoding="utf-8"))["upstreams"][0]["commit"], repo.commit)
            info = root / "info.json"
            info.write_text(json.dumps({"id": "PLANE", "title": "Test Plane", "source": "https://example.invalid",
                                        "changes": [{"date": "2026-12-10", "change": "Converted"}]}),
                            encoding="utf-8")
            notice = root / "NOTICE.md"
            self.assertEqual(main(["notice", "--info", str(info), "--links", str(links), "-o", str(notice)]), 0)
            self.assertIn("Test Plane", notice.read_text(encoding="utf-8"))

    def test_errors_return_one(self):
        with tempfile.TemporaryDirectory() as temp:
            spec = Path(temp) / "spec.json"
            spec.write_text(json.dumps({"pack": "X", "upstreams": [
                {"name": "x", "repo": "r", "dir": temp, "license": "GPL-2.0-or-later", "paths": ["*"]}]}),
                encoding="utf-8")
            self.assertEqual(main(["pin", "--spec", str(spec), "-o", str(Path(temp) / "out.json")]), 1)


def _flight():
    """The smallest flight record pack-data.json can hold."""
    return {"mass": {"massKg": 1000.0, "inertia": [1300, 1800, 2700], "centerOfMass": [0, 0, 0]},
            "surfaces": [{"name": "Wing", "origin": [0, 0, 1], "rotation": [0, 0, 0, 1], "incidenceDeg": 1.5,
                          "dynamicPressureRatio": 1, "downwashRetained": 1, "sweepDeg": 0, "aspectRatioOverride": 0,
                          "polar": {"tables": "wing"},
                          "panels": [{"name": "WingL", "origin": [0, -2, 0], "rotation": [0, 0, 0, 1], "chordM": 1.5,
                                      "spanM": 2.6, "chordFraction": 0.25, "modulator": "surface.flaps",
                                      "controlAlphaEffectiveness": 0.5, "fullScaleN": 4900}]},
                         {"name": "Fin", "origin": [-4.7, 0, 0.9], "rotation": [0.7071068, 0, 0, 0.7071068],
                          "incidenceDeg": 0, "dynamicPressureRatio": 0.9, "downwashRetained": 0.5, "sweepDeg": 0,
                          "aspectRatioOverride": 0, "panels": [],
                          "polar": dict(zip(binary.POLAR_FIELDS, (0.11, 0, 16, 0.5, 12, 0.01, 1.2, 0.8, 0)))}],
            "forces": [{"name": "Thrust", "role": "Thrust", "origin": [2.2, 0, 0], "direction": [1, 0, 0],
                        "fullScaleN": 2900}],
            "gear": [{"name": "Nose", "wheelCenter": [1.5, 0, -1], "strutAxis": [0, 0, 1], "tireRadiusM": 0.2,
                      "travelM": 0.2, "staticSagM": 0.05, "dampingRatio": 0.5, "reboundDampingScale": 1,
                      "bumpStopEngageFraction": 0.75, "bumpStopStiffnessRatio": 4, "frictionMu": 0.8,
                      "rollingResistance": 0.02, "corneringStiffnessPerLoad": 8, "steer": 1, "maxSteerDeg": 10,
                      "brakeChannel": -1, "maxBrakeForceN": 4000}],
            "strikes": [{"part": "Tail", "shape": "capsule", "origin": [-4, 0, 0], "rotation": [0, 0, 0, 1],
                         "radiusM": 0.1, "halfHeightM": 0.3}],
            "lights": [{"name": "Beacon", "kind": "marker", "origin": [-5, 0, 1.5], "direction": [0, 0, 1],
                        "color": [1, 0, 0], "strength": 1, "blink": "beacon", "cycleSeconds": 1,
                        "glowScale": 1, "glowSizeM": 0.15}],
            "eyePoint": {"origin": [0.4, -0.3, 0.6], "direction": [1, 0, 0]},
            "tables": {"wing.cl": {"axes": [{"name": "alpha", "unit": "deg", "breakpoints": [0, 16]}],
                                   "columns": ["cl"], "values": [0.25, 1.47]}},
            "params": {"flaps.detentsDeg": [0, 10, 30], "placard.vneKias": 158, "start.livery": "default"},
            "axes": {"Pitch": {"instances": 1, "min": -1, "max": 1, "center": True, "deflectionRate": 2,
                               "deflectionRateGain": 0, "returnRate": 2, "stepSize": 0, "momentary": False}},
            "sounds": [{"name": "Engine", "source": "engine.wav", "channel": "engine.rpm", "mode": 0, "trigger": 0,
                        "pitch": [[0, 0.5], [2700, 1.5]], "volume": [[0, 1], [1, 1]], "origin": [2, 0, 0],
                        "falloffM": 50}]}


class BinaryTest(unittest.TestCase):
    def test_rig_round_trip(self):
        joints = [{"node": "Elevator.rotate", "mesh": "exterior", "kind": "rotate", "channel": "surface.elevator",
                   "origin": [-4.5, 0, 0.3], "axis": [0, -1, 0], "map": [[-1, 20], [0, 0], [1, -20]]}]
        magic, major, minor, chunks = binary.read_container(binary.rig_bin(joints))
        self.assertEqual((magic, major, minor, list(chunks)), ("ACRG", 1, 0, ["JNTS"]))
        joint = binary.read_joints(chunks["JNTS"])[0]
        self.assertEqual(joint["kind"], 0)
        self.assertEqual(joint["map"], [[-1, 20], [0, 0], [1, -20]])
        self.assertEqual((joint["node"], joint["mesh"], joint["channel"]),
                         ("Elevator.rotate", "exterior", "surface.elevator"))

    def test_flight_layout(self):
        data = binary.flight_bin(_flight())
        self.assertEqual(data[:4], b"ACFL")
        _magic, major, minor, chunks = binary.read_container(data)
        self.assertEqual((major, minor), (1, 2))  # minor 1: key points, 2: widget plates
        self.assertEqual(list(chunks), ["MASS", "SURF", "FRCE", "GEAR", "STRK", "LITE", "EYEP", "TABL", "PARM",
                                        "AXES", "SNDS", "PNTS", "PLTS"])  # no PROP without a propeller
        self.assertEqual(binary.read_points(chunks["PNTS"]), [])
        self.assertEqual(binary.read_plates(chunks["PLTS"]), [])
        self.assertEqual(len(chunks["MASS"]), 4 + 12 + 12)
        surf = binary.Reader(chunks["SURF"])
        self.assertEqual(surf.u32(), 2)
        self.assertEqual(surf.string(), "Wing")
        surf.raw("3f4f5f")
        self.assertEqual((surf.u8(), surf.string()), (0, "wing"))  # a table polar names its tables
        parm = binary.Reader(chunks["PARM"])
        self.assertEqual(parm.u32(), 3)
        self.assertEqual((parm.string(), parm.u8()), ("flaps.detentsDeg", 2))  # sorted by name; a list
        self.assertEqual(parm.raw("I3f"), (3, 0.0, 10.0, 30.0))
        self.assertEqual((parm.string(), parm.u8(), parm.f32()), ("placard.vneKias", 0, 158.0))
        self.assertEqual((parm.string(), parm.u8(), parm.string()), ("start.livery", 1, "default"))
        self.assertTrue(parm.done())

    def test_points_round_trip(self):
        flight = _flight()
        flight["points"] = [{"name": "PilotHandL", "kind": "Grip", "node": "Yoke.rotate", "origin": [1.0, -0.3, 0.2],
                             "rotation": [0, 0, 0, 1], "role": "", "side": "L", "seat": "Pilot",
                             "tags": ["yoke", "left"]}]
        point = binary.read_points(binary.read_container(binary.flight_bin(flight))[3]["PNTS"])[0]
        self.assertEqual({k: point[k] for k in ("name", "kind", "node", "side", "seat", "tags")},
                         {"name": "PilotHandL", "kind": "Grip", "node": "Yoke.rotate", "side": "L", "seat": "Pilot",
                          "tags": ["yoke", "left"]})
        self.assertAlmostEqual(point["origin"][1], -0.3, places=6)
        self.assertEqual(point["rotation"], [0, 0, 0, 1])

    def test_plates_round_trip(self):
        plate = {"name": "Airspeed", "widget": "AirspeedIndicator", "node": "PanelLeft", "origin": [1.5, -0.3, 0.75],
                 "rotation": [0, 0, 0, 1], "widthM": 0.08, "heightM": 0.0625, "hides": ["AsiFace", "AsiNeedle"]}
        _magic, _major, _minor, chunks = binary.read_container(binary.flight_bin(dict(_flight(), plates=[plate])))
        back = binary.read_plates(chunks["PLTS"])[0]
        self.assertEqual({k: back[k] for k in ("name", "widget", "node", "hides", "rotation", "heightM")},
                         {k: plate[k] for k in ("name", "widget", "node", "hides", "rotation", "heightM")})
        self.assertAlmostEqual(back["widthM"], 0.08, places=6)

    def test_refuses_bad_values(self):
        flight = _flight()
        flight["params"]["bad"] = {"x": 1}
        with self.assertRaises(ValueError):
            binary.flight_bin(flight)
        with self.assertRaises(ValueError):
            binary.read_container(binary.rig_bin([]) + b"x")


# basisu's stand-in: writes "KTX2 <its options> <the PNG's bytes after its header>" to -output_file
STUB_BASISU = """import sys
args = sys.argv[1:]
out = args[args.index("-output_file") + 1]
source = next(a for a in args if a.endswith(".png"))
options = " ".join(a for a in args if a.startswith("-") and a != "-output_file")
with open(out, "wb") as target, open(source, "rb") as png:
    target.write(b"KTX2 " + options.encode() + b" " + png.read()[24:])
"""


def _png(width: int, height: int, body: bytes = b"") -> bytes:
    """A PNG's signature and header (all the builder reads of it), then body"""
    return bytes.fromhex("89504e470d0a1a0a0000000d49484452") + struct.pack(">II", width, height) + body


def _glb(gltf: dict, binary_chunk: bytes = b"\x01\x02\x03\x04") -> bytes:
    text = json.dumps(gltf).encode("utf-8")
    text += b" " * (-len(text) % 4)
    body = (struct.pack("<II", len(text), 0x4E4F534A) + text
            + struct.pack("<II", len(binary_chunk), 0x004E4942) + binary_chunk)
    return struct.pack("<III", 0x46546C67, 2, 12 + len(body)) + body


def _glb_json(data: bytes) -> dict:
    size = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + size])


class Ktx2Test(unittest.TestCase):
    def test_mode_and_options_by_role(self):
        self.assertEqual(ktx2.mode_for("Hull_BaseColor.png"), "etc1s")
        self.assertEqual(ktx2.mode_for("Hull_ORM.png"), "etc1s")
        self.assertEqual(ktx2.mode_for("Hull_Normal.png"), "uastc")
        self.assertEqual(ktx2.mode_for("Hull_BaseColor.png", "uastc"), "uastc")  # the set's own mode
        self.assertEqual(ktx2.mode_for("Hull_BaseColor.png", largest_px=2048), "etc1s")
        self.assertEqual(ktx2.mode_for("Hull_BaseColor.png", largest_px=4096), "uastc")  # too large for ETC1S
        self.assertEqual(ktx2.mode_for("Hull_ORM.png", "etc1s", 4096), "uastc")  # whatever the set says
        with self.assertRaises(ktx2.Ktx2Error):
            ktx2.mode_for("Hull_BaseColor.png", "astc")
        self.assertEqual(ktx2.basisu_args("Hull_BaseColor.png", "etc1s"), ["-ktx2", "-mipmap", "-etc1s"])
        self.assertEqual(ktx2.basisu_args("Hull_ORM.png", "etc1s"), ["-ktx2", "-mipmap", "-etc1s", "-linear"])
        self.assertEqual(ktx2.basisu_args("Hull_Normal.png", "uastc"),
                         ["-ktx2", "-mipmap", "-uastc", "-normal_map", "-mip_renorm"])
        self.assertEqual(ktx2.ktx2_name("textures/default/Hull_ORM.png"), "textures/default/Hull_ORM.ktx2")
        self.assertEqual(ktx2.ktx2_name("sounds/engine.wav"), "sounds/engine.wav")

    def test_glb_points_at_ktx2(self):
        gltf = {"asset": {"version": "2.0"}, "extensionsUsed": ["KHR_materials_emissive_strength"],
                "images": [{"uri": "Hull_BaseColor.png", "mimeType": "image/png"}, {"uri": "Hull_Normal.png"},
                           {"bufferView": 0, "mimeType": "image/jpeg"}],
                "textures": [{"source": 0, "sampler": 0}, {"source": 1}, {"source": 2}]}
        data = ktx2.rewrite_glb(_glb(gltf))
        self.assertEqual(len(data), struct.unpack_from("<I", data, 8)[0])
        self.assertEqual(struct.unpack_from("<I", data, 12)[0] % 4, 0)
        out = _glb_json(data)
        self.assertEqual(out["images"][0], {"uri": "Hull_BaseColor.ktx2", "mimeType": "image/ktx2"})
        self.assertEqual(out["images"][1]["uri"], "Hull_Normal.ktx2")
        self.assertEqual(out["textures"][0], {"sampler": 0, "extensions": {"KHR_texture_basisu": {"source": 0}}})
        self.assertEqual(out["textures"][2], {"source": 2})  # an embedded image is left as it is
        self.assertEqual(out["extensionsUsed"], ["KHR_materials_emissive_strength", "KHR_texture_basisu"])
        self.assertEqual(out["extensionsRequired"], ["KHR_texture_basisu"])
        self.assertTrue(data.endswith(struct.pack("<II", 4, 0x004E4942) + b"\x01\x02\x03\x04"))  # BIN kept
        plain = _glb({"asset": {"version": "2.0"}})
        self.assertEqual(ktx2.rewrite_glb(plain), plain)
        with self.assertRaises(ktx2.Ktx2Error):
            ktx2.rewrite_glb(b"glTF")


class PackTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        stub = self.root / "basisu_stub.py"
        stub.write_text(STUB_BASISU, encoding="utf-8")
        patcher = mock.patch.object(pack.ktx2, "find_basisu", lambda explicit=None: [sys.executable, str(stub)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.content = self.root / "content"
        (self.content / "common").mkdir(parents=True)
        (self.content / "common" / "exterior_lod0.glb").write_bytes(
            _glb({"asset": {"version": "2.0"}, "images": [{"uri": "skin.png"}], "textures": [{"source": 0}]}))
        for flavor in pack.FLAVORS:
            folder = self.content / flavor / "textures" / "default"
            folder.mkdir(parents=True)
            (folder / "skin.png").write_bytes(_png(1024, 1024, flavor.encode()))
        self.data = {"formatVersion": FORMAT_VERSION, "pack": "PLANE", "license": "GPL-2.0-or-later",
                     "liveries": ["default"],
                     "partGroups": [], "glb": ["exterior_lod0.glb"], "rig": [], "flight": _flight(),
                     "files": {"exterior_lod0.glb": {"license": "GPL-2.0-or-later"},
                               "textures/default/skin.png": {"license": "GPL-2.0-or-later"},
                               "sounds/engine.wav": {"license": "CC0-1.0", "author": "Someone"}}}
        (self.content / "common" / "sounds").mkdir()
        (self.content / "common" / "sounds" / "engine.wav").write_bytes(b"RIFF")
        self.links = build_upstream_links(UpstreamRepo(self.root).spec())
        self.info = {"id": "PLANE", "title": "Test Plane", "source": "https://example.invalid/release",
                     "changes": [{"date": "2026-12-10", "change": "Converted"}]}
        self.scene = self.root / "scene"
        self.scene.mkdir()
        (self.scene / "PLANE.blend").write_bytes(b"BLENDER")
        (self.scene / "PLANE.blend1").write_bytes(b"old")

    def tearDown(self):
        self.temp.cleanup()

    def write(self):
        (self.content / "pack-data.json").write_text(json.dumps(self.data), encoding="utf-8")

    def test_sd_only(self):
        self.data["flavors"] = ["sd"]
        self.write()
        result = pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", self.scene)
        self.assertEqual(list(result["manifest"]["flavors"]), ["sd"])
        self.assertEqual(sorted(p.name for p in result["folder"].iterdir()),
                         ["PLANE-sd.zip", "manifest.json", "source.zip"])
        self.data["flavors"] = ["hd"]  # sd is in every pack
        self.write()
        with self.assertRaises(pack.PackError):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "2", self.scene)

    def test_dev_unpack(self):
        # The development loop's half after the export: no source archive, each flavor unzipped for the app
        self.write()
        result = pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", source=False)
        self.assertNotIn("source.zip", [p.name for p in result["folder"].iterdir()])
        out = self.root / "unpacked"
        (out / "PLANE" / "sd").mkdir(parents=True)
        (out / "PLANE" / "sd" / "pack.json").write_text("{}", encoding="utf-8")
        (out / "PLANE" / "sd" / "stale.glb").write_bytes(b"old")
        done = pack.unpack_flavors(result, out)
        self.assertEqual([p.name for p in done], list(result["manifest"]["flavors"]))
        sd = out / "PLANE" / "sd"
        self.assertFalse((sd / "stale.glb").exists())
        self.assertTrue((sd / "flight.bin").is_file())
        self.assertEqual(json.loads((sd / "pack.json").read_text(encoding="utf-8"))["flavor"], "sd")
        mine = self.root / "mine"
        (mine / "PLANE" / "sd").mkdir(parents=True)
        (mine / "PLANE" / "sd" / "notes.txt").write_text("mine", encoding="utf-8")
        with self.assertRaises(pack.PackError):  # a folder that isn't an unpacked flavor is never replaced
            pack.unpack_flavors(result, mine)
        self.assertTrue((mine / "PLANE" / "sd" / "notes.txt").is_file())

    def test_gpl_pack(self):
        self.write()
        result = pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", self.scene)
        manifest = result["manifest"]
        self.assertEqual(manifest["license"], "GPL-2.0-or-later")
        self.assertEqual(manifest["source"], self.info["source"])
        self.assertEqual(sorted(manifest["flavors"]), ["hd", "sd"])
        folder = self.root / "staging" / "aircraft" / "PLANE" / "1"
        self.assertEqual(json.loads((folder / "manifest.json").read_text(encoding="utf-8")), manifest)
        self.assertEqual(manifest["formatVersion"], FORMAT_VERSION)
        with zipfile.ZipFile(folder / "PLANE-sd.zip") as archive:
            # the textures as KTX2 (skin is neither _BaseColor nor _Normal: ETC1S, linear), the GLB pointed at them
            self.assertNotIn("textures/default/skin.png", archive.namelist())
            self.assertEqual(archive.read("textures/default/skin.ktx2"), b"KTX2 -ktx2 -mipmap -etc1s -linear sd")
            glb = _glb_json(archive.read("exterior_lod0.glb"))
            self.assertEqual(glb["images"][0]["uri"], "skin.ktx2")
            self.assertEqual(glb["textures"][0]["extensions"]["KHR_texture_basisu"]["source"], 0)
            for info in archive.infolist():
                self.assertEqual(info.date_time, pack.ZIP_TIME)
            pack_json = json.loads(archive.read("pack.json"))
            self.assertEqual(pack_json["upstream"]["commit"], self.links["upstreams"][0]["commit"])
            licenses_by_path = {f["path"]: f["license"] for f in pack_json["files"]}
            self.assertEqual(licenses_by_path["sounds/engine.wav"], "CC0-1.0")
            self.assertEqual(licenses_by_path["rig.bin"], "GPL-2.0-or-later")
            self.assertIn("textures/default/skin.ktx2", licenses_by_path)
        with zipfile.ZipFile(folder / "PLANE-hd.zip") as archive:
            self.assertEqual(archive.read("textures/default/skin.ktx2"), b"KTX2 -ktx2 -mipmap -etc1s -linear hd")
            notice = archive.read("NOTICE.md").decode("utf-8")
            self.assertIn("`sounds/engine.wav`, CC0-1.0, by Someone", notice)
            self.assertIn("## Upstream", notice)
            self.assertEqual(archive.read("COPYING"), (pack.REPO_ROOT / "COPYING").read_bytes())
        with zipfile.ZipFile(folder / "source.zip") as archive:
            self.assertEqual(sorted(archive.namelist()), ["PLANE/NOTICE.md", "PLANE/PLANE.blend", "PLANE/SOURCE.md",
                                                          "PLANE/pack-info.json"])

    def test_texture_modes(self):
        # a texture set's own mode (pack-data.json's textureModes, by image file)
        self.data["textureModes"] = {"skin.png": "uastc"}
        self.write()
        result = pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", source=False)
        with zipfile.ZipFile(result["folder"] / "PLANE-sd.zip") as archive:
            self.assertEqual(archive.read("textures/default/skin.ktx2"), b"KTX2 -ktx2 -mipmap -uastc -linear sd")
        self.data["textureModes"] = {"skin.png": "png"}
        self.write()
        with self.assertRaisesRegex(pack.PackError, "not one of etc1s, uastc"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "2", source=False)

    def test_large_textures_are_uastc(self):
        (self.content / "hd" / "textures" / "default" / "skin.png").write_bytes(_png(4096, 2048, b"hd"))
        self.write()
        result = pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", source=False)
        with zipfile.ZipFile(result["folder"] / "PLANE-sd.zip") as archive:
            self.assertEqual(archive.read("textures/default/skin.ktx2"), b"KTX2 -ktx2 -mipmap -etc1s -linear sd")
        with zipfile.ZipFile(result["folder"] / "PLANE-hd.zip") as archive:
            self.assertEqual(archive.read("textures/default/skin.ktx2"), b"KTX2 -ktx2 -mipmap -uastc -linear hd")

    def test_png_size(self):
        path = self.root / "skin.png"
        path.write_bytes(_png(4096, 2048, b"rest"))
        self.assertEqual(ktx2.png_size(path), (4096, 2048))
        path.write_bytes(b"GIF89a" + bytes(30))
        with self.assertRaisesRegex(ktx2.Ktx2Error, "isn't a PNG"):
            ktx2.png_size(path)

    def test_format_version_must_be_the_builders(self):
        self.data["formatVersion"] = FORMAT_VERSION + 1  # an export from another add-on version
        self.write()
        with self.assertRaisesRegex(pack.PackError, f"format {FORMAT_VERSION + 1}, this builder writes {FORMAT_VERSION}"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", source=False)

    def test_license_must_match_the_scene(self):
        self.data["license"] = licenses.OWN_LICENSE  # the upstream is GPL: the pack can't be closed
        self.write()
        with self.assertRaisesRegex(pack.PackError, "declares LicenseRef-KayoGames"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", self.scene)
        self.data["license"] = "GPL-2.0-or-later"
        self.data["files"]["textures/default/skin.png"]["license"] = "GPL-2.0-only"
        self.write()
        with self.assertRaisesRegex(pack.PackError, "make the pack GPL-2.0-only"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", self.scene)

    def test_pack_id_must_be_one(self):
        self.data["pack"] = self.info["id"] = "Plane-2"
        self.write()
        with self.assertRaisesRegex(PackIdError, "pack-data.json's pack"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1", self.scene)

    def test_copyleft_needs_source(self):
        self.write()
        with self.assertRaisesRegex(pack.PackError, "requires the source"):
            pack.build_pack(self.content, self.info, self.links, self.root / "staging", "1")

    def test_command_line(self):
        self.write()
        info, links = self.root / "info.json", self.root / "links.json"
        info.write_text(json.dumps(self.info), encoding="utf-8")
        links.write_text(json.dumps(self.links), encoding="utf-8")
        args = ["pack", "--content", str(self.content), "--info", str(info), "--links", str(links),
                "--out", str(self.root / "staging"), "--version", "7", "--source", str(self.scene)]
        self.assertEqual(main(args), 0)
        self.assertEqual(main(args), 1)  # the version exists


if __name__ == "__main__":
    unittest.main()
