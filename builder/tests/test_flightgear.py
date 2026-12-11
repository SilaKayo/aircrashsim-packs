# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Tests for the FlightGear importer, on a small synthetic aircraft. Run from builder/:
python -m unittest discover -s tests"""

import math
import tempfile
import unittest
from pathlib import Path

from acpack.flightgear.ac3d import AcError, parse_ac
from acpack.flightgear.aero import derive_flight, stall_speeds
from acpack.flightgear.channels import Rule, channel_for
from acpack.flightgear.importer import pack_id_of
from acpack.ids import PackIdError
from acpack.flightgear.jsbsim import Jsbsim
from acpack.flightgear.layout import build_layout
from acpack.flightgear.model import FlightGearModel, _interp, fg_to_blender, rotate_about
from acpack.flightgear.plan import PlanBuilder, add_layout, add_model
from acpack.flightgear.props import Node, PropsReader, Undecided, evaluate
from acpack.flightgear.sound import convert_sounds


def _quad(name, points, material=0, extra=""):
    """An AC3D poly object: one quad through four points in AC3D coordinates (y up)."""
    verts = "\n".join(" ".join(str(c) for c in p) for p in points)
    return (f'OBJECT poly\nname "{name}"\n{extra}numvert 4\n{verts}\nnumsurf 1\nSURF 0x20\nmat {material}\n'
            f"refs 4\n0 0 0\n1 1 0\n2 1 1\n3 0 1\nkids 0\n")


def _fg_to_ac(p):
    x, y, z = p
    return (x, z, -y)  # the inverse of FlightGear's (x, -z, y)


MATERIALS = ('MATERIAL "paint" rgb 0.8 0.8 0.8  amb 0.2 0.2 0.2  emis 0 0 0  spec 0 0 0  shi 32  trans 0\n'
             'MATERIAL "click" rgb 1 1 1  amb 0 0 0  emis 0 0 0  spec 0 0 0  shi 0  trans 1\n')

# The elevator: a 1 m chord aft of a hinge line at x = 5 m, 2 m wide; in its group "Tail" placed 1 m aft.
ELEVATOR = [_fg_to_ac(p) for p in ((4, -1, 0), (5, -1, 0), (5, 1, 0), (4, 1, 0))]
SPINNER = [_fg_to_ac(p) for p in ((-1, -0.1, -0.1), (-1, 0.1, -0.1), (-1, 0.1, 0.1), (-1, -0.1, 0.1))]
HOTSPOT = [_fg_to_ac(p) for p in ((0, 0, 1), (0.1, 0, 1), (0.1, 0.1, 1), (0, 0.1, 1))]

PLANE_AC = ("AC3Db\n" + MATERIALS + "OBJECT world\nkids 3\n"
            + 'OBJECT group\nname "Tail"\nloc 1 0 0\nkids 1\n' + _quad("Elevator", ELEVATOR)
            + _quad("Spinner", SPINNER) + _quad("Hotspot", HOTSPOT, material=1))
FAIRING_AC = "AC3Db\n" + MATERIALS + "OBJECT world\nkids 1\n" + _quad("Fairing", SPINNER)

FILES = {
    "base.xml": """<PropertyList>
  <sim><description>Base</description><flag>true</flag></sim>
</PropertyList>""",
    "testplane-set.xml": """<PropertyList include="base.xml">
  <sim>
    <description>Override</description>
    <aero>testplane</aero>
    <model><path>Aircraft/testplane/Models/plane.xml</path><variant>1</variant></model>
    <sound><path>Sounds/sound.xml</path></sound>
    <view><config><x-offset-m>-0.3</x-offset-m><y-offset-m>0.5</y-offset-m><z-offset-m>0.4</z-offset-m></config></view>
  </sim>
  <controls><lighting omit-node="true"><nav>1</nav></lighting></controls>
</PropertyList>""",
    "Models/plane.xml": """<PropertyList>
  <path>plane.ac</path>
  <params><elevator>surface-positions/elevator-pos-norm</elevator></params>
  <model>
    <name>Pilot</name>
    <path>Aircraft/Generic/Human/Models/pilot.xml</path>
    <offsets><x-m>0.2</x-m><y-m>-0.25</y-m><z-m>-0.1</z-m></offsets>
  </model>
  <model>
    <name>FairingModel</name>
    <path>fairing.ac</path>
    <condition><equals><property>sim/model/variant</property><value>2</value></equals></condition>
  </model>
  <animation>
    <type>rotate</type>
    <name>Outer</name>
    <object-name>Elevator</object-name>
    <property alias="../../params/elevator"/>
    <factor>-20</factor>
    <axis><x1-m>5</x1-m><y1-m>-1</y1-m><z1-m>0</z1-m><x2-m>5</x2-m><y2-m>1</y2-m><z2-m>0</z2-m></axis>
  </animation>
  <animation>
    <type>rotate</type>
    <name>Inner</name>
    <object-name>Elevator</object-name>
    <property>sim/unknown/thing</property>
    <axis><x>0</x><y>1</y><z>0</z></axis>
  </animation>
  <animation>
    <type>spin</type>
    <object-name>Spinner</object-name>
    <property>engines/engine/rpm</property>
    <axis><x>1</x><y>0</y><z>0</z></axis>
  </animation>
  <animation>
    <type>rotate</type>
    <object-name>Ghost</object-name>
  </animation>
</PropertyList>""",
    "Models/plane.ac": PLANE_AC,
    "Models/fairing.ac": FAIRING_AC,
    "testplane.xml": """<fdm_config name="testplane">
  <metrics>
    <wingarea unit="FT2">100</wingarea><wingspan unit="FT">30</wingspan><chord unit="FT">4</chord>
    <htailarea unit="FT2">20</htailarea><htailarm unit="FT">15</htailarm>
    <vtailarea unit="FT2">10</vtailarea><vtailarm unit="FT">15</vtailarm>
    <location name="AERORP" unit="IN"><x>60</x><y>0</y><z>20</z></location>
    <location name="VRP" unit="IN"><x>10</x><y>0</y><z>0</z></location>
  </metrics>
  <mass_balance>
    <ixx unit="SLUG*FT2">1000</ixx><iyy unit="SLUG*FT2">1500</iyy><izz unit="SLUG*FT2">2000</izz>
    <emptywt unit="LBS">1000</emptywt>
    <location name="CG" unit="IN"><x>50</x><y>0</y><z>10</z></location>
    <pointmass name="pilot"><weight unit="LBS">200</weight>
      <location unit="IN"><x>50</x><y>0</y><z>10</z></location></pointmass>
  </mass_balance>
  <ground_reactions file="gear"/>
  <propulsion>
    <engine file="eng">
      <location unit="IN"><x>-20</x><y>0</y><z>0</z></location>
      <thruster file="prop">
        <location unit="IN"><x>-30</x><y>0</y><z>0</z></location>
        <orient unit="DEG"><roll>0</roll><pitch>0</pitch><yaw>0</yaw></orient>
      </thruster>
    </engine>
    <tank type="FUEL"><location unit="IN"><x>50</x><y>0</y><z>10</z></location>
      <capacity unit="LBS">100</capacity><contents unit="LBS">100</contents></tank>
  </propulsion>
</fdm_config>""",
    "gear.xml": """<ground_reactions>
  <contact type="BOGEY" name="NOSE"><location unit="IN"><x>0</x><y>0</y><z>-40</z></location>
    <static_friction>0.8</static_friction><spring_coeff unit="LBS/FT">1800</spring_coeff>
    <damping_coeff unit="LBS/FT/SEC">600</damping_coeff><max_steer unit="DEG">10</max_steer>
    <brake_group>NONE</brake_group></contact>
  <contact type="BOGEY" name="LEFT_MAIN"><location unit="IN"><x>60</x><y>-50</y><z>-40</z></location>
    <spring_coeff unit="LBS/FT">5400</spring_coeff><brake_group>LEFT</brake_group></contact>
  <contact type="BOGEY" name="RIGHT_MAIN"><location unit="IN"><x>60</x><y>50</y><z>-40</z></location>
    <spring_coeff unit="LBS/FT">5400</spring_coeff><brake_group>RIGHT</brake_group></contact>
  <contact type="STRUCTURE" name="TAIL_SKID"><location unit="IN"><x>200</x><y>0</y><z>-10</z></location></contact>
</ground_reactions>""",
    "Engines/prop.xml": """<propeller name="prop"><diameter unit="IN">76</diameter></propeller>""",
    "Sounds/sound.xml": """<PropertyList><fx>
  <engine>
    <name>engine</name><mode>looped</mode><path>Sounds/engine.wav</path>
    <property>engines/engine/rpm</property>
    <volume><property>engines/engine/rpm</property><factor>0.0005</factor><max>1.5</max></volume>
    <pitch><property>engines/engine/rpm</property><factor>0.0004</factor><offset>0.2</offset></pitch>
    <position><x>-2</x><y>0</y><z>0</z></position>
    <max-dist>200</max-dist>
  </engine>
  <flaps>
    <name>flaps</name><mode>in-transit</mode><path>flaps.wav</path>
    <property>surface-positions/flap-pos-norm</property>
  </flaps>
  <wind><name>wind</name><path>wind.wav</path></wind>
</fx></PropertyList>""",
}


class Aircraft:
    """The synthetic aircraft written to a temporary folder named testplane."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "testplane"
        for name, text in FILES.items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="latin-1")
        return self

    def __exit__(self, *exc):
        self._tmp.cleanup()

    def load(self, config=None):
        model = FlightGearModel(self.dir, config or {})
        model.load()
        return model


def _items(root, name):
    return [item for item in root.walk() if item.name == name]


class Ac3dTest(unittest.TestCase):
    def test_group_location_flattens_into_file_coordinates(self):
        ac = parse_ac(PLANE_AC)
        elevator = next(m for m in ac.meshes if m.name == "Elevator")
        self.assertEqual(elevator.groups, ("Tail",))
        xs = sorted({round(v[0], 6) for v in elevator.vertices})
        self.assertEqual(xs, [5.0, 6.0])  # 4..5 in the group, which sits 1 m further
        self.assertEqual(len(ac.materials), 2)
        self.assertTrue(elevator.surfaces[0].two_sided)

    def test_out_of_range_vertex_is_refused(self):
        broken = "AC3Db\n" + MATERIALS + "OBJECT world\nkids 1\n" + _quad("Bad", SPINNER).replace("3 0 1\nkids", "9 0 1\nkids")
        with self.assertRaises(AcError):
            parse_ac(broken)

    def test_unknown_line_is_refused(self):
        with self.assertRaises(AcError):
            parse_ac("AC3Db\n" + MATERIALS + "OBJECT world\nbogus 1\nkids 0\n")


class PropsTest(unittest.TestCase):
    def test_include_then_override_alias_and_omit_node(self):
        with Aircraft() as aircraft:
            state = PropsReader().read(aircraft.dir / "testplane-set.xml")
            self.assertEqual(state.text("sim/description"), "Override")  # the including file wins
            self.assertEqual(state.text("sim/flag"), "true")  # the included file's other values stay
            self.assertEqual(state.text("controls/nav"), "1")  # omit-node: children land in the parent
            plane = PropsReader().read(aircraft.dir / "Models" / "plane.xml")
            prop = plane.all("animation")[0].child("property")
            self.assertEqual(prop.resolved().value, "surface-positions/elevator-pos-norm")  # relative to the node

    def test_conditions(self):
        state = Node("")
        state.child("sim", create=True).child("variant", create=True).value = "2"

        def condition(xml_like):
            root = Node("condition")
            for tag, children in xml_like.items():
                node = root.child(tag, create=True)
                for name, value in children:
                    child = Node(name, len(node.all(name)), node)
                    child.value = value
                    node.children.append(child)
            return root

        self.assertTrue(evaluate(condition({"equals": [("property", "sim/variant"), ("value", "2")]}), state))
        self.assertFalse(evaluate(condition({"greater-than": [("property", "sim/variant"), ("value", "3")]}), state))
        defaulted = set()
        self.assertTrue(evaluate(condition({"less-than": [("property", "sim/missing"), ("value", "1")]}), state,
                                 defaulted=defaulted))
        self.assertEqual(defaulted, {"sim/missing"})  # a missing property reads 0, and is reported
        with self.assertRaises(Undecided):
            evaluate(condition({"expression": [("value", "1")]}), state)


class PackIdTest(unittest.TestCase):
    def test_from_pins(self):
        self.assertEqual(pack_id_of({"pack": "C172P", "upstreams": [{"name": "c172p"}]}), "C172P")
        # no pack: the upstream's folder name made one, pins.json keeping that name for the upstream
        self.assertEqual(pack_id_of({"upstreams": [{"name": "c172p"}]}), "C172P")
        with self.assertRaisesRegex(PackIdError, "B737_800"):
            pack_id_of({"upstreams": [{"name": "737-800"}]})
        self.assertEqual(pack_id_of({"pack": "B737_800", "upstreams": [{"name": "737-800"}]}), "B737_800")
        with self.assertRaisesRegex(PackIdError, "pins.json's pack"):
            pack_id_of({"pack": "737-800", "upstreams": [{"name": "737-800"}]})


class ChannelsTest(unittest.TestCase):
    def test_default_and_config_rules(self):
        channel, rule = channel_for("/surface-positions/elevator-pos-norm")
        self.assertEqual((channel, rule.scale), ("surface.elevator", -1.0))
        self.assertEqual(channel_for("gear/gear[2]/compression-norm")[0], "gear.compression.2")
        self.assertEqual(channel_for("sim/unknown")[0], None)
        extra = (Rule(r"sim/unknown", "cosmetic.thing", 0, 1),)
        self.assertEqual(channel_for("sim/unknown", extra)[0], "cosmetic.thing")


class ModelTest(unittest.TestCase):
    def test_load(self):
        with Aircraft() as aircraft:
            model = aircraft.load({"joints": {"Inner": {"channel": "cosmetic.inner", "map": [[0, 0], [1, 5]]},
                                              "Nobody": {"channel": "x"}}})
            root = model.root
            elevator = _items(root, "Elevator")[0]
            # The first animation is the outermost wrapper: Outer -> Inner -> Elevator.
            self.assertEqual(elevator.parent.name, "Inner")
            self.assertEqual(elevator.parent.parent.name, "Outer")
            outer = elevator.parent.parent.joint
            self.assertEqual(outer["channel"], "surface.elevator")
            # factor -20 with the elevator rule's scale -1 lowers the trailing edge on +1: flipped.
            self.assertIn({"joint": "Outer", "channel": "surface.elevator"}, model.report["signFlipped"])
            trailing = max(elevator.world_vertices(), key=lambda p: p[0])
            moved = rotate_about(trailing, outer["pivot"], outer["axis"], _interp(outer["map"], 1.0))
            self.assertGreater(moved[2], trailing[2])
            # Overrides by joint name; an unused one is reported.
            self.assertEqual(elevator.parent.joint["channel"], "cosmetic.inner")
            self.assertEqual(model.report["unusedOverrides"], ["Nobody"])
            self.assertFalse(any(u["objects"] == ["Elevator"] for u in model.report["unmapped"]))
            # Spin: rpm to degrees per second over the channel's range.
            spin = _items(root, "Spinner")[0].parent.joint
            self.assertEqual((spin["kind"], spin["channel"]), ("spin", "engine.propellerRpm"))
            self.assertEqual(spin["map"], [[0.0, 0.0], [3000.0, 18000.0]])
            # The submodel's condition is false in the default state; the transparent click area is hidden.
            self.assertFalse(_items(root, "Fairing")[0].visible())
            self.assertFalse(_items(root, "Hotspot")[0].visible())
            self.assertTrue(elevator.visible())
            self.assertIn("Ghost", [u["object"] for u in model.report["unknownObjects"]])
            self.assertEqual(model.state.text("sim/description"), "Override")


class JsbsimLayoutTest(unittest.TestCase):
    def test_read_and_layout(self):
        with Aircraft() as aircraft:
            model = aircraft.load({"legs": {"NOSE": "Nose"}})
            jsb = Jsbsim(aircraft.dir, "testplane").read()
            inch = 0.0254
            for got, want in zip(jsb["metrics"]["aeroReference"], (50 * inch, 0.0, 20 * inch)):  # minus the VRP
                self.assertAlmostEqual(got, want)
            self.assertAlmostEqual(jsb["engines"][0]["thruster"]["diameterM"], 76 * inch)
            self.assertEqual([c["name"] for c in jsb["contacts"]], ["NOSE", "LEFT_MAIN", "RIGHT_MAIN", "TAIL_SKID"])

            layout = build_layout(model, jsb, {"legs": {"NOSE": "Nose"}})
            mass = layout["centerOfMass"]
            self.assertAlmostEqual(mass["massKg"], 1300 * 0.45359237)
            self.assertAlmostEqual(mass["position"][0], 40 * inch)
            legs = {leg["name"]: leg for leg in layout["gear"]}
            self.assertEqual(sorted(legs), ["MainL", "MainR", "Nose"])
            # Lever rule: nose at -10 in, mains at 50 in, centre at 40 in -> the nose carries 1/6.
            self.assertAlmostEqual(legs["Nose"]["staticLoadKg"] / mass["massKg"], 1 / 6)
            self.assertAlmostEqual(legs["MainL"]["staticLoadKg"] / mass["massKg"], 5 / 12)
            self.assertEqual((legs["MainL"]["brakeChannel"], legs["MainR"]["brakeChannel"]), (0, 1))
            self.assertEqual(legs["Nose"]["steer"], 1)
            for leg in legs.values():
                self.assertLess(0, leg["staticSagM"])
                self.assertLess(leg["staticSagM"], leg["travelM"])
            self.assertEqual([c["name"] for c in layout["structureContacts"]], ["TAIL_SKID"])
            self.assertEqual(layout["gearNames"], {0: "Nose", 1: "MainL", 2: "MainR"})
            self.assertAlmostEqual(layout["propeller"]["radiusM"], 38 * inch)
            self.assertEqual(layout["propeller"]["joint"], "Spinner.spin")
            # FlightGear's view offsets are x right, y up, z aft.
            self.assertEqual(layout["eyePoint"]["position"], (0.4, -0.3, 0.5))
            # The pilot's submodel seeds a seat where the model puts it, though its file isn't there
            self.assertEqual([(s["name"], s["role"], s["position"]) for s in layout["seats"]],
                             [("Pilot", "pilot", (0.2, -0.25, -0.1))])
            self.assertIn("Aircraft/Generic/Human/Models/pilot.xml", [m["model"] for m in model.report["missing"]])

            builder = PlanBuilder()
            counts = add_model(builder, model.root, {}, layout["gearNames"])
            add_layout(builder, layout, [])
            objects = {o["name"]: o for o in builder.objects}
            self.assertEqual(counts["joints"], 3)
            self.assertEqual(objects["Outer"]["props"]["rig.channel"], "surface.elevator")
            self.assertEqual(objects["Inner"]["parent"], "Outer")
            self.assertEqual(objects["Elevator"]["parent"], "Inner")
            self.assertEqual(objects["Fairing"]["collection"], "Reference")
            disc = objects["PropellerDisc"]
            self.assertEqual(disc["props"]["fm.joint"], "Spinner.spin")
            self.assertEqual([row[:3] for row in disc["matrix"][:3]], [[1, 0, 0], [0, 1, 0], [0, 0, 1]])
            # The fin's frame: Y up its span, Z to starboard (-X in Blender).
            for name in ("Surface.Wing", "Panel.WingOuterL", "Panel.WingOuterR", "Surface.Stabilizer", "Gear.Nose"):
                self.assertIn(name, objects)
            seat = objects["Point.Pilot"]
            self.assertEqual((seat["props"]["point.kind"], seat["props"]["point.role"]), ("Seat", "pilot"))
            self.assertEqual(tuple(row[3] for row in seat["matrix"][:3]), fg_to_blender((0.2, -0.25, -0.1)))
            left = objects["Panel.WingOuterL"]["matrix"]
            self.assertGreater(left[0][3], 0)  # port is +X in Blender
            self.assertEqual(fg_to_blender((1.0, 2.0, 3.0)), (-2.0, 1.0, 3.0))


class SoundTest(unittest.TestCase):
    def test_convert(self):
        with Aircraft() as aircraft:
            tree = PropsReader().read(aircraft.dir / "Sounds" / "sound.xml")
            sounds, report = convert_sounds(tree, Node(""), {"sounds": {"engine": {"name": "Engine"},
                                                                        "flaps": {"name": "Flaps"}}})
            engine, flaps = sounds
            self.assertEqual((engine["name"], engine["channel"], engine["mode"]), ("Engine", "engine.propellerRpm", 0))
            self.assertEqual(engine["volume"][0], [0.0, 0.0])
            self.assertEqual(engine["volume"][-1], [3000.0, 1.0])  # 1.5 capped at 1
            self.assertIn("engine", report["gainCapped"])
            self.assertEqual(engine["pitch"], [[0.0, 0.2], [3000.0, 1.4]])  # linear: two points
            self.assertEqual((engine["position"], engine["falloffM"]), ((-2.0, 0.0, 0.0), 200.0))
            self.assertEqual((flaps["channel"], flaps["mode"], flaps["position"]), ("surface.flaps", 2, None))
            self.assertEqual(report["skipped"], ["wind"])


if __name__ == "__main__":
    unittest.main()


def _table(var, rows):
    data = "\n".join(f"{x} {y}" for x, y in rows)
    return f'<table><independentVar lookup="row">{var}</independentVar><tableData>{data}</tableData></table>'


AERO_FDM = f"""<fdm_config name="aeroplane">
  <metrics>
    <wingarea unit="FT2">100</wingarea><wingspan unit="FT">30</wingspan><chord unit="FT">4</chord>
  </metrics>
  <propulsion><engine file="eng"><thruster file="prop"/></engine></propulsion>
  <flight_control name="FCS">
    <channel name="Pitch">
      <aerosurface_scale name="elevator"><input>fcs/pitch-sum</input>
        <range><min>-0.28</min><max>0.23</max></range><output>fcs/elevator-pos-rad</output></aerosurface_scale>
      <aerosurface_scale name="rudder"><input>fcs/yaw-sum</input>
        <range><min>-16</min><max>16</max></range><output>fcs/rudder-pos-deg</output></aerosurface_scale>
    </channel>
    <channel name="Flaps">
      <kinematic name="flaps"><input>fcs/flap-cmd-norm</input>
        <traverse><setting><position>0</position><time>0</time></setting>
          <setting><position>10</position><time>2</time></setting>
          <setting><position>30</position><time>4</time></setting></traverse>
        <output>fcs/flap-pos-deg</output></kinematic>
    </channel>
  </flight_control>
  <aerodynamics>
    <axis name="LIFT">
      <function name="aero/coefficient/CLalpha"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property>
        {_table("aero/alpha-rad", [(-0.2, -1.0), (0, 0.2), (0.25, 1.4), (0.3, 1.0), (0.7, 1.5)])}</product></function>
      <function name="aero/coefficient/CLflaps"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property>
        {_table("fcs/flap-pos-deg", [(0, 0), (10, 0.2), (30, 0.4)])}</product></function>
    </axis>
    <axis name="DRAG">
      <function name="aero/coefficient/CD0"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property><value>0.03</value></product></function>
      <function name="aero/coefficient/CDgear"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property><property>gear/drag-coef[0]</property><value>0.01</value></product></function>
      <function name="aero/coefficient/CDice"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property><property>icing/ice-norm</property><value>0.5</value></product></function>
      <function name="aero/coefficient/CDflaps"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property>
        {_table("fcs/flap-pos-deg", [(0, 0), (10, 0.02), (30, 0.06)])}</product></function>
    </axis>
    <axis name="PITCH">
      <function name="aero/coefficient/Cmflaps"><product><property>aero/qbar-psf</property>
        <property>metrics/Sw-sqft</property><property>metrics/cbarw-ft</property>
        {_table("fcs/flap-pos-deg", [(0, 0), (10, -0.01), (30, -0.03)])}</product></function>
    </axis>
  </aerodynamics>
</fdm_config>"""
ENGINE = "<piston_engine name=\"eng\"><maxhp>160</maxhp><maxrpm>2700</maxrpm><idlerpm>600</idlerpm></piston_engine>"
PROPELLER = f"""<propeller name="prop"><diameter unit="IN">76</diameter>
  <table name="C_THRUST" type="internal">{_table("propulsion/advance-ratio", [(0, 0.1), (1, 0)])[7:]}
  <table name="C_POWER" type="internal">{_table("propulsion/advance-ratio", [(0, 0.05), (1, 0)])[7:]}
</propeller>"""


class AeroTest(unittest.TestCase):
    def test_derive_flight(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "Engines").mkdir()
            (folder / "aeroplane.xml").write_text(AERO_FDM, encoding="utf-8")
            (folder / "Engines" / "eng.xml").write_text(ENGINE, encoding="utf-8")
            (folder / "Engines" / "prop.xml").write_text(PROPELLER, encoding="utf-8")
            reader = Jsbsim(folder, "aeroplane")
            jsb = reader.read()
            poh = {"vfeKias": [[10, 110], [30, 85]], "vneKias": 158, "stallCleanKcas": 50}
            flight = derive_flight(reader, jsb, {"poh": poh}, {"control.rudder.maxDeg": 40.0})

        tables, params = flight["tables"], flight["params"]
        cl = tables["wing.cl"]
        alphas = [round(math.degrees(a), 3) for a in (-0.2, 0, 0.25, 0.3, 0.7)]
        self.assertEqual(cl["axes"][0]["breakpoints"], alphas)
        self.assertEqual(cl["values"], [-1.0, 0.2, 1.4, 1.0, 1.5])
        self.assertEqual(tables["wing.cd"]["values"], [0.04] * 5)  # gear drag held at 1, ice at 0

        flaps = tables["flaps"]
        self.assertEqual(flaps["axes"][0]["breakpoints"], [0.0, 0.33333, 1.0])
        self.assertEqual(flaps["values"], [0.0, 0.0, 0.0, 0.0, 0.2, 0.02, -0.01, 110.0, 0.4, 0.06, -0.03, 85.0])
        self.assertEqual(params["flaps.detentsDeg"], [0.0, 10.0, 30.0])
        self.assertEqual(params["flaps.maxDeg"], 30.0)
        self.assertEqual(params["flaps.travelPerSecond"], round(1 / 6, 4))

        self.assertEqual(params["control.elevator.maxDeg"], round(math.degrees(0.28), 1))
        self.assertEqual(params["control.rudder.maxDeg"], 16.0)
        notes = " ".join(flight["notes"])
        self.assertIn("control.rudder.maxDeg 16° from the FCS; the animations' largest is 40°", notes)
        self.assertIn("icing/ice-norm", notes)  # read as 0, listed

        diameter, n_max, p_max = 76 * 0.0254, 2700 / 60, 160 * 745.69987
        n = math.sqrt(p_max / n_max / (0.05 * 1.225 * diameter ** 5))
        self.assertAlmostEqual(params["engine.maxThrustN"], round(0.1 * 1.225 * n ** 2 * diameter ** 4, 1))
        self.assertAlmostEqual(params["engine.idleRpmFraction"], round(600 / 2700, 4))
        self.assertEqual(params["placard.vneKias"], 158)
        self.assertEqual(params["poh.stallCleanKcas"], 50)

        # Stall at the first lift peak (1.4), not the deep-stall rise (1.5).
        speeds = stall_speeds(tables, {"wing.areaM2": 9.290304}, 1000.0)
        self.assertAlmostEqual(speeds["clean"], math.sqrt(2 * 1000 * 9.80665 / (1.225 * 9.290304 * 1.4)) / 0.514444)
        self.assertLess(speeds["flaps 1"], speeds["clean"])
