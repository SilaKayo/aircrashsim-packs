# The Prepared-Aircraft Blender Scene

Every pack is exported from one Blender scene that follows this contract, whatever the aircraft's source: FlightGear, our own model, a bought one. The `.blend` is the pipeline's one input: FlightGear aircraft arrive through our importer ([flightgear-import.md](flightgear-import.md)), every other format through Blender's own importers and the add-on (§7). Substance Painter textures the scene, and the exporter checks it and writes the pack ([formats.md](formats.md)). The checks listed in §6 run in the add-on as well as in the exporter, so a scene can be validated while it's being prepared.

## 1. Scene Setup

- **Units:** metric, unit scale 1.0, lengths in metres.
- **Orientation:** the nose points towards −Y, up is +Z. The world origin is the aircraft's reference point (formats.md §1).
- **Rest pose:** every control surface neutral, flaps up, gear extended and unloaded (the wheels at full extension), doors closed.
- **Transforms:** applied on meshes (scale 1, no shear). Joints keep their rotation, which defines their axis (§3).
- **Pack properties** on the scene (Scene Properties ▸ Custom Properties, or the add-on's panel):

| Property | Meaning |
|---|---|
| `pack.id` | the pack's id (formats.md §2: letters, digits and `_`, starting with a letter); Prepare Scene sets the `.blend`'s name in capitals with `_` for anything but letters and digits |
| `pack.license` | the license the pack is published under (SPDX id); Prepare Scene sets `LicenseRef-KayoGames`, the FlightGear importer the license its upstream files combine to |
| `pack.lodRatios` | Make LODs' levels: each level's share of `Exterior`'s triangles, numbers separated by spaces or commas, each below the one before; `0.5 0.25` when absent (§2.1) |
| `pack.hd` | off (`0`) for a pack with the sd flavor only; on when absent, though the export still leaves hd out when no texture is larger than its sd copy (§8) |
| `pack.sdMaxPx` | the sd flavor's largest texture side, 1024 when absent; a texture set's own `sdSize` (§5.2) replaces it for that set's textures |

## 2. Collections

| Collection | Content | Exported to |
|---|---|---|
| `Exterior` | the outside of the aircraft, with its joints | `exterior_lod0.glb` |
| `Exterior.LOD1`, `Exterior.LOD2`… | lower-detail copies, each object named as in `Exterior` with `.LOD<n>` added (`Fuselage.LOD1`, `Elevator.rotate.LOD1`) | `exterior_lod1.glb`…, the suffix removed from node names |
| `Cockpit` | the 3D cockpit, with its joints | `cockpit.glb` |
| `Physics` | the flight-model layout (§4); never rendered | `flight.bin` |
| `Reference` | anything else: source files, blueprints, notes | nothing |

Inside `Exterior` and `Cockpit`, a **part group** is a child collection whose name starts with `Group.`, for example `Group.Wheelpants`. Variants show or hide whole groups (formats.md §2.2). A part outside any group is always shown.

### 2.1 LODs

`Exterior.LOD<n>` copies `Exterior` with fewer triangles, for the aircraft seen from afar. The add-on's **Make LODs** makes them from `Exterior` ([lods.py](../builder/blender/acpack_scene/lods.py)), after the unwrap and the joints, and again after any change to `Exterior`:

- every object is copied, named with `.LOD<n>` added, with its parent, custom properties and hidden state; part groups become `Group.<name>.LOD<n>` (the pack lists them once, without the suffix); the joints are copied unchanged, so one rig drives every level;
- every mesh keeps its materials and UVs, so the livery's textures fit every level, and is decimated (Blender's Decimate, Collapse, triangulated) to the level's ratio of its triangles, but never below 24 triangles or its own count when it has fewer;
- the levels follow `pack.lodRatios` (`0.5 0.25` when absent); earlier `Exterior.LOD*` collections are replaced, so hand edits to a level are lost when it is made again;
- the LOD collections are hidden in the viewport, so `Exterior` isn't drawn twice; the export shows them as it needs.

`Cockpit` has no LODs: it is seen from inside.

## 3. Joints and Parts

A **joint** is an empty, and the moving mesh is its child. The joint's origin is the pivot, and its **local X axis** is the hinge axis (rotate, spin) or the slide direction (translate). One joint has one motion. A part that both slides and turns gets two joints, one parented under the other, in the order FlightGear applies them.

Custom properties on the joint empty:

| Property | Type | Example |
|---|---|---|
| `rig.kind` | string | `rotate`, `translate` or `spin` |
| `rig.channel` | string | `surface.aileronL` (formats.md §3.4) |
| `rig.map` | float list | `[-1, -15, 0, 0, 1, 20]`: input, output pairs |

Names are unique across the scene. The flight model refers to control surfaces by channel, not by name, so a part can be renamed freely, except one a widget plate hides: `plate.hides` names it, and the Plates check (§6) reports a name it doesn't find.

Our cockpit widgets go on **widget plates** in the Physics collection (§4), not on meshes: a gauge keeps its own face and needles, which the plate hides at runtime.

## 4. The Physics Collection

The layout of our per-surface flight model, placed on the aircraft like the meshes. Every object's name gives its role. The properties below match formats.md §4.1, written as `fm.<field>`.

| Object | Kind | Placement | Properties |
|---|---|---|---|
| `CenterOfMass` | empty | the CG at maximum take-off weight | `fm.massKg`, `fm.inertia` (Ixx, Iyy, Izz) |
| `Surface.<Name>` | empty | surface frame: local X forward, Y to port (along the span), Z up; the fin rolled so Y points up its span and Z to starboard | `fm.incidenceDeg`, `fm.dynamicPressureRatio`, `fm.downwashRetained`, `fm.sweepDeg`, `fm.aspectRatioOverride`, `fm.polar`: the name of a table pair (`wing` for `wing.cl` and `wing.cd`), or `analytic` with `fm.polar.liftSlopePerDeg`, `.zeroLiftAlphaDeg`, `.stallAlphaDeg`, `.postStallLiftFraction`, `.postStallWidthDeg`, `.profileCd`, `.postStallCd`, `.oswald` and `.cm0` |
| `Panel.<Name>` | cube mesh, child of its surface | the panel's box, in its surface's axes: X along the chord, Y along the span | `fm.chordFraction`, `fm.modulator`, `fm.controlAlphaEffectiveness`, `fm.fullScaleN` |
| `Force.<Name>` | empty, arrows | its local X is the force direction | `fm.role`, `fm.fullScaleN` |
| `Gear.<Name>` | sphere empty | the fully extended wheel centre; display size = tyre radius; local Z up the strut | `fm.travelM`, `fm.staticSagM`, `fm.dampingRatio`, `fm.steer`, `fm.maxSteerDeg`, `fm.brakeChannel`, and the other gear fields |
| `Strike.<Part>` | cube or capsule mesh | fitted to the mesh, not to a data sheet; the shape is its bounding box (a capsule's radius from its X and Y, its length along local Z) | `fm.shape` (`box`, the default, or `capsule`) |
| `Light.<Name>` | empty, arrows | the lens; local X is a spot's beam | `fm.kind`, `fm.color`, `fm.strength`, `fm.blink`, `fm.cycleSeconds`, and the marker or spot fields |
| `PropellerDisc` | circle empty | centred on the hub, display size = propeller radius; Blender draws the circle in the local XZ plane, so local Y is the shaft axis (the scene's own axes for a straight shaft) | `fm.joint` (the spinning joint), `fm.blurRpm`, `fm.radiusM` |
| `EyePoint` | empty, arrows | the pilot's eye; local X looks forward | — |
| `Plate.<Name>` | empty, plain axes | a widget plate (formats.md §4.1), centred on the gauge's face: local X along its width to the viewer's right, Z up, the face towards local −Y; parented to a moving part to follow it | `plate.widget` (the widget's id), `plate.widthM`, `plate.heightM`, `plate.hides` (the parts it hides, separated by commas) |
| `Point.<Name>` | empty, arrows | a key point (formats.md §4.1): local X is the way it faces; parented to an `Exterior` or `Cockpit` object to move with it | `point.kind` (`Seat`, `Grip`, `Foot`, `Camera`, `Attach`), `point.role` for a seat, `point.side` and `point.seat` for a grip or foot, `point.tags` |

Empties whose local X carries a meaning (joints, forces, lights, the eye point, key points) are drawn as arrows, which label X: Blender's single arrow points along Z.

**In the viewport.** The add-on draws the Physics objects as what they mean, in the 3D viewport only (nothing it draws is an object, exported or rendered), each kind with its own toggle (§7):

- **Gear legs**: the tyre at full extension (faint) and at its static sag (bright), in the wheel's plane; the strut's travel up local Z with its end ticks; the static sag on the strut; the contact point.
- **The ground**, with three gear legs or more: the plane through their static contact points, translucent with a 1 m grid, and in the viewport's corner the attitude the aircraft rests at (pitch nose up or down, roll right or left wing down) and the `Exterior` mesh nearest the ground that isn't at a wheel (its lowest point further than 1.5 tyre radii from every contact point), with its height above the ground, in red under 5 cm.
- **Centre of mass**: the CG symbol.
- **Surfaces**: each panel's outline in its own plane, its leading edge (local +X) thicker, its force station at `fm.chordFraction` from the leading edge with the lift axis (local Z); panels with a modulator in another colour.
- **Forces**: an arrow along local X, its length the force at full scale, coloured by role (Weight blue, Thrust green, Drag red).
- **Strike shapes**: the box or the capsule the exporter derives from the mesh, in red.
- **Lights**: a marker's glow (`fm.glowSizeM`) in its colour; a spot's outer and inner cones, their sides 2 m long (the reach when shorter), so a wide cone stays near its lens.
- **Propeller disc**: the disc, translucent, and the shaft.
- **Eye point**: a view cone along local X (60° wide, 16:9).
- **Sounds**: a marker, and the falloff sphere of a selected sound.
- **Key points**: an arrow along local X coloured by kind, a seat's pan as a circle, and a line from each grip or foot to its seat.
- **Widget plates**: the rectangle, translucent, 3 mm in front of the face so the panel doesn't cover it, labelled with its widget even when not selected; a selected plate's hidden parts as boxes.

The selected objects get a label: the name, and the sizes and fields that matter for the kind (a gear leg's travel, sag and tyre radius; a panel's chord, span and modulator; a sound's channel, mode and falloff…).

A field that is missing reads as the exporter's default: for a gear leg, tyre radius 0.2 m (or the empty's display size), travel 0.15 m, static sag 0.05 m, damping ratio 0.5, locked steering, no brake.

**Sounds** (formats.md §4.4) are `Sound.<Name>` empties at their attach point, with `snd.source` (a file in the `sounds/` folder beside the `.blend`, or `app:<id>`), `snd.channel`, `snd.mode`, `snd.trigger`, `snd.pitch` and `snd.volume` (input, output pair lists) and `snd.falloffM`. Each sound file has a sidecar `<file>.license.json` with its SPDX id, author and source URL, which the exporter copies into `pack.json` and `NOTICE.md`.

Tables, parameters and command axes (formats.md §4.2 and §4.3) aren't objects. They live as JSON text blocks in the `.blend`, which the FlightGear importer fills and a person then edits; Prepare Scene creates them empty, with the command axes at the app's defaults:

- **`fm.tables.json`**: `{"<name>": {"axes": [{"name", "unit", "breakpoints"}], "columns": [...], "values": [...]}}`, one or two axes with increasing breakpoints, and the values with the first axis outermost and the columns innermost.
- **`fm.params.json`**: `{"<name>": number, string or list of numbers}`. Names starting `poh.` are the handbook's figures the checks compare against (`poh.stallCleanKcas`, `poh.stallFullFlapsKcas`); they aren't exported.
- **`fm.axes.json`**: `{"Pitch": {"instances", "min", "max", "center", "deflectionRate", "deflectionRateGain", "returnRate", "stepSize", "momentary"}, ...}` for Pitch, Roll, Rudder, Flaps, Throttle and Brake. A field left out takes the app's default.

**Licenses.** Anything taken from elsewhere carries its license as the custom property `src.license` (an SPDX id): objects, images and the `fm.*` text blocks; sounds have theirs in their sidecar. The FlightGear importer tags everything it brings in. Untagged parts are the pack's own, under `pack.license`.

## 5. Materials and Liveries

- **Principled BSDF** only, with image textures on Base Color, Alpha, Normal (through a Normal Map node), and Roughness and Metallic fed from one ORM image (occlusion R, roughness G, metallic B).
- **Non-overlapping UVs** on the first UV map of every textured mesh, because Substance Painter bakes and paints through it. A second UV map is allowed, for example for a lightmap.
- **Image names** are the file names in `textures/<livery>/`. The default livery's set is in the scene. Every livery is a Painter layer group (§5.1) exported as a full set of the same file names.

### 5.1 Substance Painter

Every material is a Painter texture set, so a material's name becomes its textures' file names: letters, digits, `_`, `.` and `-` only. The round trip goes through the `painter/` folder beside the `.blend`:

```
painter/
  <id>_low.fbx               Exterior and Cockpit (not the LOD copies), part groups and hidden parts included,
                             triangulated; each mesh named <name>_low
  <id>_high.fbx              the meshes of the Bake.High collection, each named <low mesh name>_high, when it has any
  <id>.painter.json          the files, the texture sets, the liveries and their layer groups, the normal format (OpenGL), the base images, the sets' own sizes
  aircraft-pack-export.json  the export preset
  source/<Set>_BaseColor.png the source look baked onto the new UVs (§5.2): each set's Base layer
  <id>.spp                   the Painter project, made from <id>_low.fbx with OpenGL normals
textures/<livery>/
  <Material>_BaseColor.png   sRGB, opacity in alpha
  <Material>_Normal.png      tangent space, OpenGL (Y up), undithered, since UASTC keeps dither noise
  <Material>_ORM.png         occlusion R, roughness G, metallic B
```

- **Bake.High** is a collection anywhere in the scene, usually under `Reference`, holding high-poly meshes to bake from. The `_low` and `_high` suffixes are Painter's bake match by mesh name; they exist only in the FBX files, the scene's own names are unchanged.
- **Base layers:** the sidecar's `baseImages` names, per texture set, the source look Unwrap for Painter baked for it. A new project gets each as a fill layer's base colour named `Base`, at the bottom of the default livery's layer group (the sidecar's `baseGroup`, `Livery.<default livery>`), itself at the bottom of the set's stack (by hand: a fill layer, UV projection, only Base Color active, the image as its source), so painting starts from the model as its source showed it. Only the base colour: roughness, metallic, normals and opacity are painted in Painter.
- **Transparency:** Painter's default project has no Opacity channel, so a texture set with see-through parts (glass: windows, gauge covers, light covers) gets one added in its Texture Set Settings, and its opacity painted in each livery's group (a uniform fill to start; the source look's `Base` layer carries colour only). The export preset writes it into `_BaseColor`'s alpha, and Load Painter Textures blends the material, which the GLB keeps. Left opaque, glass hides what is behind it: the gauge faces under their covers, the view out.
- **Liveries** are the scene property `painter.liveries` (names separated by spaces or commas; `default` when unset). The first is the default livery. Each livery is a root layer group `Livery.<livery>` in every texture set (the sidecar's `liveryGroups`), holding what only that livery shows; layers outside the `Livery.*` groups, such as rivets or grime, are shared by every livery. Painter exports one livery at a time into `textures/<livery>/` with the other `Livery.*` groups hidden. The prefix exists only in Painter: the folders and the pack keep the livery's own name, which is a safe folder name (letters, digits, `_`, `.`, `-`). Shared layers go above the `Livery.*` groups, since a livery's `Base` fill covers what is under it. A new livery: its name added to `painter.liveries`, then in Painter a livery's group duplicated (Duplicate, Ctrl+D, keeps its layers and strokes) and renamed `Livery.<name>`, and painted from there; each livery then exported into its own folder.
- **Load Painter Textures** wires every material of the exported meshes, LOD copies included, to its files in `textures/<livery>/`: Base Color from `_BaseColor` (its alpha linked only when the image has transparency, the material then blended), Normal through a Normal Map node on the mesh's first UV map, Roughness and Metallic from `_ORM` through Separate Color, and the occlusion into a `glTF Material Output` group, where Blender's glTF exporter reads it. The rest of the node tree goes; the Principled BSDF keeps its other values (emission, IOR). A material without its `_BaseColor` file is left as it was. Folders of `textures/` that aren't liveries (`upstream`, the FlightGear textures) are reported, since the export would ship them as liveries.

### 5.2 Unwrap for Painter

A model from elsewhere often has many materials and UVs Painter can't use: tiled, mirrored, shared between parts. **Unwrap for Painter** groups its materials into a few texture sets and gives each set one clean layout. The text block `painter.sets.json` names the sets, in order, with the material names each takes (fnmatch patterns, case ignored; the first set that matches wins). The FlightGear importer writes it from the import config's `textureSets`; without one, the operator writes one set per material-name prefix (for a FlightGear import, per model file) and stops, to be merged by hand into a few sets:

```json
{"Glass": ["*glass*"], "Instruments": {"materials": ["asi.*", "alt.*"], "size": 4096, "sdSize": 2048, "basis": "uastc"},
 "Wing": ["wing.*"], "Fuselage": ["fuselage.*", "tail.*"]}
```

A set is a list of patterns, or `{"materials": [patterns], "size": px, "sdSize": px, "basis": mode}` when it needs settings of its own (512 to 8192), such as small instrument faces. `size` is the bake's and the Painter texture set's; the others take the operator's **Bake size** (2048). The set's material keeps it as `painter.size`, and Send to Painter lists the sizes in the sidecar's `resolutions`, so the Painter project gives that texture set the same size. `sdSize` is the largest side of the set's textures in the sd flavor (§8), in place of `pack.sdMaxPx`; the material keeps it as `painter.sdSize`. `basis` (`etc1s` or `uastc`) is the KTX2 mode of all the set's textures in the pack, in place of each map's own (formats.md §3.1.1): `uastc` for sharp detail such as instrument faces; the material keeps it as `painter.basis`. Running the operator again updates `painter.sdSize` and `painter.basis` without a new unwrap.

For each set not done yet (its meshes still wear other materials):

- **UV maps:** every mesh's first UV map becomes its second, named `Source`; a new first map, `UVMap`, takes the layout.
- **Unwrap:** the set's faces, across all its meshes, are unwrapped with Smart UV Project (66°), scaled to one texel density and packed into 0..1 (margin 0.4 % of the side, islands rotated). Overlaps the unwrap leaves are then separated: a face modelled twice on the same vertices lands where its copy is, a face that isn't flat can fold over itself (it is triangulated), and the packer leaves the odd sliver. The later face is detached as an island of its own and the set packed again; after two tries the islands are packed by their bounding boxes, which never overlap, at the cost of some texel density.
- **Bake** (on by default; turned off, the model goes to Painter bare): the source materials' colours and images, read through `Source`, baked onto `UVMap` with Cycles on one joined copy of the set into `painter/source/<Set>_BaseColor.png`, the set's Base layer in Painter (§5.1), and copied to `textures/<default livery>/`. The image takes the license its sources combine to.
- **Merge:** each mesh's materials are replaced by one material per set, named after the set: Principled BSDF with the baked image, or the sources' mean colour; transparent when all its sources are; backface culling when all its sources cull.

Folders of `textures/` that no exported mesh uses any more (a FlightGear import's `textures/upstream`) move to `painter/source/`, and the images still pointing there follow them. LOD copies keep their materials: LODs are made after the unwrap. The sets' faces can be re-unwrapped by hand in Blender afterwards; a set whose meshes all wear its material is skipped when the operator runs again.

## 6. Checks

The exporter refuses a scene with any error, and the add-on's Validate lists the same findings ([checks.py](../builder/blender/acpack_scene/checks.py)). Warnings are for a person to look at.

- **Scene:** metric units at scale 1.0; the `Exterior` and `Physics` collections; `pack.id` a pack id; `CenterOfMass`, `Force.Weight`, `EyePoint` and at least one `Gear.*`.
- **Orientation:** `Gear.Nose` ahead of the mains (or `Gear.Tail` behind them), so the nose points towards −Y; `EyePoint` looking forward (a warning).
- **Names:** unique even ignoring case, because Unreal's names ignore case.
- **Transforms:** every exported mesh at scale 1 without shear.
- **Joints:** a known `rig.kind`, a channel, a `rig.map` of at least two pairs with increasing inputs, and not left posed by the preview; a joint that moves no visible mesh is a warning. The joint, sign, physics and UV checks read `Exterior` and `Cockpit`; the LOD copies have their own check.
- **Signs:** formats.md §3.3 on the scene's own joints at rest: the most-aft vertex under each surface joint, moved by its map at +1. A propeller that turns counter-clockwise seen from the cockpit is a warning, right only for a left-hand propeller.
- **Modulators:** every `fm.modulator` is a `surface.*` channel that some joint uses.
- **Gear:** every leg has `0 < fm.staticSagM < fm.travelM`.
- **Weight:** `Force.Weight` within 1 cm of `CenterOfMass`.
- **Symmetry:** in Physics, each `Panel`, `Gear`, `Light` or `Strike` named …L has its …R mirrored across the YZ plane within 2 cm, the L one on the port side (+X).
- **UVs:** on the first UV map of every mesh with an image texture, inside 0..1 and without overlap within one texture set (material), measured on a 512 × 512 grid; meshes that name each other in `uv.shareWith` (names separated by spaces or commas) may overlap.
- **LODs:** every object of an `Exterior.LOD<n>` is named as an `Exterior` object with `.LOD<n>` added, and every `Exterior` joint has its copy there with the same kind, channel, map, pivot and axis, so the rig drives every level alike. A level with no fewer triangles than the level before is a warning.
- **Images:** every image a material uses is a file, not packed, directly in one `textures/<livery>/` folder beside the `.blend` (the default livery), and every other livery folder has the same file names.
- **Sounds:** every `snd.source` that isn't `app:` exists in `sounds/` as a 16-bit PCM WAV, mono when it is attached to a point (`snd.falloffM` above 0), with a `.license.json` sidecar naming its license.
- **Plates:** every widget plate names a widget, and every part it hides is in `Exterior` or `Cockpit`; a part two plates hide and a plate parented to an object that isn't exported are warnings.
- **Points:** every key point's `point.kind` is known, and a grip's or foot's `point.seat` names a Seat point; a point parented to an object that isn't exported is a warning (it follows the aircraft, not that object).
- **Flight:** the `fm.*` text blocks parse; every table is well formed; the command axes are known, with `min` below `max`; every surface's polar is complete: its tables exist, or every analytic field is a number.
- **Handbook** (a warning): the stall speeds the tables give at the centre of mass's `fm.massKg`, sea level, clean and with full flaps, within 5 % of `poh.stallCleanKcas` and `poh.stallFullFlapsKcas` when those are set.
- **Licenses:** the scene has a `pack.license`. A pack under our own license holds nothing tagged GPL. A GPL pack's tags combine (formats.md §6.4) to exactly its license: a GPL-2.0-only part makes a GPL-2.0-or-later pack GPL-2.0-only, and GPL-2.0-only with GPL-3.0 can't be combined at all.

## 7. The Add-on

The Aircraft Pack Scene add-on ([builder/blender/acpack_scene](../builder/blender/acpack_scene), Blender 4.2 or later) prepares a scene from any source. Its tools are in the 3D viewport's sidebar, tab **Aircraft**.

Another format enters through Blender's own importer (FBX, glTF, OBJ), then:

1. **Prepare Scene** sets metric units, creates the four collections, moves objects left in the scene's root into `Exterior`, and adds the Physics objects that are missing (centre of mass, forces, eye point, propeller disc, gear legs, wing, stabilizer and fin with their panels) at a light single's typical places, to be moved onto the aircraft. Running it again adds only what is missing.
2. **Normalize Imported** turns the selected objects and their children to the scene frame: the model's nose and up axes become −Y and +Z, then a scale, or **Fit length** to the aircraft's real length; with **Cursor is the reference point**, the 3D cursor's point becomes the origin. Every mesh's transform is baked into its vertices (the object left at identity, as the FlightGear importer leaves its meshes); shared mesh data is made single-user; mirrored objects get their faces turned back outwards. Skinned meshes and armatures are refused: our rig is joint empties, so a bone-driven model is split into parts first.
3. **Pick Hinge**, in Edit Mode with two vertices of the hinge line selected, puts the 3D cursor midway between them with its X along the line (from the first vertex selected to the second).
4. **Make Joint** puts a joint at the 3D cursor, between the selected parts and their parent: kind, channel (with the channels of formats.md §3.4 to choose from) and a default map for the channel's range.
5. **Set Map** writes the active joint's map from its input range and the outputs at both ends, neutral at 0 when the range spans it; **Flip Sign** negates the outputs.
6. **Preview** lists a slider per channel the joints use and poses them; a spin joint shows one frame's turn at 30 fps. **Reset Preview** puts the joints back at rest.
7. **Validate** runs the checks of §6 and writes the findings to the text block `acpack-validation.txt`.
8. **Export Pack Content** validates, then writes the pack's content to a folder (§8). It refuses a folder that holds anything but an earlier export.
9. **Unwrap for Painter** merges the materials into the texture sets of `painter.sets.json` and gives each set one non-overlapping UV layout (§5.2), baking the source look onto it unless **Bake the source look** is off.
10. **Send to Painter** writes the `painter/` folder (§5.1): the low and high FBX files, the export preset and `<id>.painter.json`. It warns about meshes without a UV map or a material.
11. **Load Painter Textures** wires the materials to a livery's Painter textures (§5.1), by default the first of `painter.liveries`.
12. **Make LODs** makes `Exterior.LOD1`, `Exterior.LOD2`… again from `Exterior` (§2.1), one level per ratio of `pack.lodRatios` (or the ratios typed in the operator, which it records there), replacing the earlier LOD collections.
13. **Export for iClone** writes `iclone/<id>-iclone.fbx` beside the `.blend`: the visible `Exterior` and `Cockpit` meshes with their textures embedded, and a pyramid `Marker.<Point>` pointing along local X at every Seat, Grip and Foot point (0.25 m for a seat, 0.12 m for a hand or foot), for posing a character on the places the app seats it. The markers exist only in the file; it is a working copy, never part of the pack.

The **Physics** panel, in the same tab, holds the viewport drawing of §4 and the active Physics object's fields:

- **Gear**, **Ground**, **Mass**, **Surfaces**, **Forces**, **Strikes**, **Lights**, **Propeller**, **Eye**, **Sounds**, **Points** and **Plates** turn each kind's drawing on or off, **Labels** the labels.
- With a Physics object active, its kind's fields typed: lengths in the scene's length unit, lists as menus (a gear leg's steering, a force's role, a light's kind, a strike shape's shape, a sound's mode), colours as colour fields, and names searched from what the scene has (a surface's polar from the table pairs of `fm.tables.json`, a panel's modulator from the `surface.*` channels, the propeller disc's joint from the spin joints, a sound's channel and source file, a light's blink curve, a grip's or foot's seat from the Seat points, a plate's widget from the app's widgets and the parts it hides from `Exterior` and `Cockpit`, completing the last name). Fields that don't apply are hidden: a spot's cone for a marker, the analytic polar's parameters for a surface on tables, a sound's trigger unless it is a one-shot. They read and write the object's `fm.*` and `snd.*` properties, lengths rounded to 0.1 mm; the tyre radius and the propeller's radius are also the empty's display size.
- A panel's chord and span (its box's size) and a sound's pitch and volume maps, shown.
- The attitude on the ground and the lowest part not at a wheel, as drawn.

Handles sit on the active object for the lengths that matter: a gear leg's travel (an arrow at its top, dragged up or down the strut) and tyre radius (at the tyre's front, along local X), a marker light's glow size, the propeller disc's radius, a sound's falloff, and a plate's width and height (at its edges). Shift drags finely, Ctrl on a 5 mm step; Esc or a right-click puts the value back. Each drag is one undo step.

**Add > Aircraft Pack** adds a Physics object at the 3D cursor, with its kind's default fields: a **Centre of Mass**, **Propeller Disc** or **Eye Point** when the scene has none; a **Surface** (Wing, Stabilizer, or Fin rolled with its Z to starboard); a **Panel** under the active surface, in its axes; a **Force** (Weight down, Thrust forward, Drag aft, with its role); a **Gear Leg** (Nose steered, MainL and MainR on brake channels 0 and 1, Tail); a **Strike Shape** box (a capsule for the Propeller); a **Light** (the navigation lights NavLeft red and NavRight green pointing outboard, Tail, a Beacon and two strobes blinking, Landing and Taxi spots); a **Sound**; a **Key Point** (seats Pilot, Copilot and Passenger, the pilot's hands and feet on the Pilot seat, a Camera); a **Widget Plate** (AirspeedIndicator, AttitudeIndicator, Altimeter, HeadingIndicator, VerticalSpeedIndicator and Tachometer, 8 cm square, facing aft). **Other…** asks for a name of one's own. A name already used is refused.

The panel also shows the scene's **Pack id** and **Pack license** once Prepare Scene has set them. `builder/blender/validate.py` runs the checks from the command line, and `builder/blender/export_pack.py` the export.

A model from another source has no `pins.json`: its files go in `pack-info.json`'s `ownFiles` with their author and license (formats.md §6.3), and its license decides whether the pack is published (formats.md §6.4).

## 8. Export

The export is the scene's half of a pack: what Blender writes. `python -m acpack pack` (builder/README.md) turns it into the pack's ZIPs and manifest.

```
<folder>/
  pack-data.json             the rig and flight records in the pack frame, the liveries, the part groups,
                             every file's license, the validation warnings
  common/                    exterior_lod0.glb..., cockpit.glb, sounds/
  sd/textures/<livery>/      every livery (PNG) scaled to pack.sdMaxPx, or a set's painter.sdSize
  hd/textures/<livery>/      every livery at full size, when the pack has hd
```

- **Flavors:** sd always. hd is written when `pack.hd` isn't off and at least one texture is larger than its sd copy; otherwise pack-data.json's `flavors` is `["sd"]`, its `hdSkipped` says why, and `acpack pack` prints it.

- **GLBs:** Blender's glTF export of each exported collection with its part groups, hidden parts included, custom properties as `extras` and each image referenced by its file name alone (formats.md §3.1). Every joint must be a node of its GLB.
- **Rig:** each joint's origin and local X converted to the pack frame (formats.md §1), and its map with rotate and spin outputs negated (right-handed to left-handed).
- **Flight:** the Physics objects as formats.md §4.1 records, positions and rotations in the pack frame; a panel's relative to its surface, its chord and span from its box. Gear fields a leg doesn't set take the app's defaults. The tables, the parameters (without `poh.*`) and the command axes come from the text blocks.
- **Liveries:** the default livery (the folder the scene's images are in) first, then every other folder of `textures/`.
- **Textures:** PNG, as Painter exported them. `acpack pack` encodes them to KTX2 and points the GLBs at the `.ktx2` files (formats.md §3.1); pack-data.json's `textureModes` names the images of a set given `painter.basis`, with that mode.
- **Licenses:** the GLBs and the binary files are under `pack.license`; an image tagged `src.license` keeps its tag; a sound has its sidecar's license and credit.
