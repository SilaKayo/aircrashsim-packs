# The Prepared-Aircraft Blender Scene

Every pack is exported from one Blender scene that follows this contract, whatever the aircraft's source: FlightGear, our own model, a bought one. An importer produces the scene, Substance Painter textures it, and the exporter checks it and writes the pack ([formats.md](formats.md)). The checks listed in §6 run in the Blender add-on as well as in the exporter, so a scene can be validated while it's being prepared.

## 1. Scene Setup

- **Units:** metric, unit scale 1.0, lengths in metres.
- **Orientation:** the nose points towards −Y, up is +Z. The world origin is the aircraft's reference point (formats.md §1).
- **Rest pose:** every control surface neutral, flaps up, gear extended and unloaded (the wheels at full extension), doors closed.
- **Transforms:** applied on meshes (scale 1, no shear). Joints keep their rotation, which defines their axis (§3).

## 2. Collections

| Collection | Content | Exported to |
|---|---|---|
| `Exterior` | the outside of the aircraft, with its joints | `exterior_lod0.glb` |
| `Exterior.LOD1`, `Exterior.LOD2`… | lower-detail copies, with the same joint names | `exterior_lod1.glb`… |
| `Cockpit` | the 3D cockpit, with its joints | `cockpit.glb` |
| `Physics` | the flight-model layout (§4); never rendered | `flight.bin` |
| `Reference` | anything else: source files, blueprints, notes | nothing |

Inside `Exterior` and `Cockpit`, a **part group** is a child collection whose name starts with `Group.`, for example `Group.Wheelpants`. Variants show or hide whole groups (formats.md §2.2). A part outside any group is always shown.

## 3. Joints and Parts

A **joint** is an empty, and the moving mesh is its child. The joint's origin is the pivot, and its **local X axis** is the hinge axis (rotate, spin) or the slide direction (translate). One joint has one motion. A part that both slides and turns gets two joints, one parented under the other, in the order FlightGear applies them.

Custom properties on the joint empty:

| Property | Type | Example |
|---|---|---|
| `rig.kind` | string | `rotate`, `translate` or `spin` |
| `rig.channel` | string | `surface.aileronL` (formats.md §3.4) |
| `rig.map` | float list | `[-1, -15, 0, 0, 1, 20]`: input, output pairs |

Names are unique across the scene. The flight model refers to control surfaces by channel, not by name, so a part can be renamed freely.

**Screens** that show our cockpit widgets are meshes with the property `panel.widget` set to the widget's id, with UVs filling 0..1 on the screen face.

## 4. The Physics Collection

The layout of our per-surface flight model, placed on the aircraft like the meshes. Every object's name gives its role. The properties below match formats.md §4.1, written as `fm.<field>`.

| Object | Kind | Placement | Properties |
|---|---|---|---|
| `CenterOfMass` | empty | the CG at maximum take-off weight | `fm.massKg`, `fm.inertia` (Ixx, Iyy, Izz) |
| `Surface.<Name>` | empty | surface frame: local X forward, Y to port (along the span), Z up; the fin rolled so Y points up its span and Z to starboard | `fm.incidenceDeg`, `fm.dynamicPressureRatio`, `fm.downwashRetained`, `fm.sweepDeg`, `fm.aspectRatioOverride`, `fm.polar` |
| `Panel.<Name>` | cube mesh, child of its surface | the panel's box, in its surface's axes: X along the chord, Y along the span | `fm.chordFraction`, `fm.modulator`, `fm.controlAlphaEffectiveness`, `fm.fullScaleN` |
| `Force.<Name>` | empty, single arrow | its local X is the force direction | `fm.role`, `fm.fullScaleN` |
| `Gear.<Name>` | sphere empty | the fully extended wheel centre; display size = tyre radius; local Z up the strut | `fm.travelM`, `fm.staticSagM`, `fm.dampingRatio`, `fm.steer`, `fm.maxSteerDeg`, `fm.brakeChannel`, and the other gear fields |
| `Strike.<Part>` | cube or capsule mesh | fitted to the mesh, not to a data sheet | — |
| `Light.<Name>` | empty, single arrow | the lens; local X is a spot's beam | `fm.kind`, `fm.color`, `fm.strength`, `fm.blink`, `fm.cycleSeconds`, and the marker or spot fields |
| `PropellerDisc` | circle empty | centred on the hub, display size = propeller radius; Blender draws the circle in the local XZ plane, so local Y is the shaft axis (the scene's own axes for a straight shaft) | `fm.joint` (the spinning joint), `fm.blurRpm`, `fm.radiusM` |
| `EyePoint` | empty, single arrow | the pilot's eye; local X looks forward | — |

**Sounds** (formats.md §4.4) are `Sound.<Name>` empties at their attach point, with `snd.source` (a file in the `sounds/` folder beside the `.blend`, or `app:<id>`), `snd.channel`, `snd.mode`, `snd.trigger`, `snd.pitch` and `snd.volume` (input, output pair lists) and `snd.falloffM`. Each sound file has a sidecar `<file>.license.json` with its SPDX id, author and source URL, which the exporter copies into `pack.json` and `NOTICE.md`.

Tables and parameters (formats.md §4.2 and §4.3) aren't objects. They live as text blocks in the `.blend`: `fm.tables.json` and `fm.params.json`. Data the builder derives from JSBSim is written there by the importer and then edited by hand.

## 5. Materials and Liveries

- **Principled BSDF** only, with image textures on Base Color, Alpha, Normal (through a Normal Map node), and Roughness and Metallic fed from one ORM image (occlusion R, roughness G, metallic B).
- **Non-overlapping UVs** on the first UV map of every textured mesh, because Substance Painter bakes and paints through it. A second UV map is allowed, for example for a lightmap.
- **Image names** are the file names in `textures/<livery>/`. The default livery's set is in the scene. Each other livery is a Painter layer group exported as a full set of the same file names.

## 6. Checks

The exporter refuses a scene that fails any of these:

- the units and the orientation;
- unique names across the scene;
- every joint has a known `rig.kind`, a channel, and a `rig.map` with at least two pairs in increasing input order;
- every `fm.modulator` is a `surface.*` channel that some joint uses;
- symmetric pairs mirror across the XZ plane (panels, gear legs, lights and wing-tip strike shapes named …L and …R);
- `Force.Weight` sits on `CenterOfMass`;
- every gear leg has `0 < staticSagM < travelM`;
- the sign check of formats.md §3.3, run on the scene's own joints;
- UVs: no overlap within one texture set, except between meshes listed as sharing on purpose (`uv.shareWith`);
- every image a material uses exists in the default livery, and every livery has the same file names;
- every sound file exists and has a license sidecar.
