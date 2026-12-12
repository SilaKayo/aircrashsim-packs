# Pack Formats

Format version **1**. This page specifies every file an aircraft pack contains, so that anyone can read, modify and rebuild a pack. How a Blender scene must be prepared before export is in [blender-scene.md](blender-scene.md).

## 1. Frames and Units

| Frame | Axes | Units | Used by |
|---|---|---|---|
| **Pack frame** | x forward, y right, z up | metres, degrees | `rig.bin`, `flight.bin` |
| **Blender scene** | nose towards −Y, up +Z (right-handed) | metres | the prepared scene |
| **glTF** | glTF's own (+Y up, +Z front) | metres | the `.glb` files, as Blender's exporter writes them |

The pack frame's origin is the aircraft's reference point, the same point as the Blender scene's world origin. For FlightGear aircraft that is the model origin, which FlightGear places at the FDM's visual reference point (VRP). The builder converts Blender coordinates to the pack frame: `x = −y_blender`, `y = −x_blender`, `z = z_blender`.

The pack frame has the same axes as Unreal Engine (left-handed), so a loader in Unreal only scales metres to centimetres. A rotation angle in the pack frame is applied as `FQuat(axis, angle)` in Unreal, and the builder flips the sign of Blender's right-handed angles to match. Every rig in a pack must pass the sign check (§3.3).

An object's **rotation** in the pack frame is the quaternion that turns the pack frame's axes onto the object's own: its x axis is the object's local X converted like a direction, its z axis the object's local Z converted the same way, and its y axis completes them as z × x. A surface whose local X points forward and Z up has the identity rotation; the fin, whose Z points to starboard, has its y axis pointing down.

## 2. Delivery

On the CDN, each pack version sits in its own immutable folder:

```
aircraft/<packId>/<version>/
  manifest.json          what the app fetches first
  <packId>-sd.zip        reduced textures: every pack has it
  <packId>-hd.zip        full-size textures: optional
  source.zip             published packs only: the source archive of this version
```

A **pack id** is letters, digits and `_`, starting with a letter (`C172P`, `B737_800`): it is the CDN folder, the manifest's `id`, the ZIPs' names and the aircraft's id in the app, where it also becomes an enum value and part of text keys. Pinning, the importer, the scene's checks, packing and `SERVED.json` refuse anything else. An upstream keeps its own name in `pins.json` (§6.1).

The two flavors hold the same files except the textures. **sd** is in every pack; **hd** is left out when the pack's scene turns it off or when none of its textures is larger than its sd copy, since hd would then repeat sd (blender-scene.md §8). The app takes sd on iOS and Android; on Windows and macOS it takes hd at its highest graphics quality when the manifest lists it, otherwise sd. A flight uses the flavor already downloaded; when the player's graphics quality calls for the other one, it is downloaded in the background for a later flight.

The ZIPs are written with their entries sorted by path and fixed timestamps (1980-01-01), so the same content always gives the same bytes.

### 2.1 manifest.json

```json
{
  "type": "aircraft",
  "id": "C172P",
  "version": "20261210T120000Z",
  "formatVersion": 1,
  "license": "GPL-2.0-or-later",
  "source": "https://github.com/SilaKayo/aircrashsim-packs/releases/tag/<release>",
  "flavors": {
    "sd": { "url": "C172P-sd.zip", "size": 45678901,  "sha256": "..." },
    "hd": { "url": "C172P-hd.zip", "size": 123456789, "sha256": "..." }
  }
}
```

- **`version`**: the build time as a UTC ISO 8601 timestamp in basic format (`20261210T120000Z`), without colons, so the same string names the version's folder on every platform. A new version is a new folder, so files are never overwritten.
- **`formatVersion`**: the major version of this specification. An app refuses a pack whose major version it doesn't know.
- **`flavors`**: always `sd`; `hd` only when the pack has it.
- **`url`**: relative to the manifest's folder.
- **`source`**: present when the pack's license requires its source to be published.

### 2.2 Inside a flavor ZIP

```
pack.json              identity, files, licenses, credits, liveries, part groups
exterior_lod0.glb      exterior, full detail
exterior_lod1.glb ...  lower LODs, optional
cockpit.glb            3D cockpit, optional
textures/<livery>/     one texture set per livery
sounds/                sound files (§4.4)
rig.bin                moving parts
flight.bin             physical layout, tables and parameters
COPYING                the license text (for our own closed packs, the copyright and terms of use)
NOTICE.md              authors, upstream, changes, source link
```

`pack.json` repeats the manifest's identity (`type`, `id`, `version`, `formatVersion`, `license`, `source`), names its **`flavor`** (`hd` or `sd`), then lists:

- **`files`**: every other file in the ZIP with its `path`, `size`, `sha256` and `license` (an SPDX id);
- **`copyright`**: the upstream authors, then "Kayo Games" for our changes;
- **`upstream`**: `{ "repo", "commit" }`, for a converted aircraft;
- **`liveries`**: the texture sets in `textures/`, the first being the default;
- **`partGroups`**: the names of the visible-part groups (§4.2).

Variants (a livery, a material override, a set of visible part groups) are declared on the app side and refer to these names.

## 3. Meshes and Rig

### 3.1 GLB files

Each `.glb` is Blender's glTF 2.0 export of one collection (blender-scene.md):

- **Node names are part names.** The rig and the layout refer to nodes by name, and names are unique across all the GLBs of a pack.
- **Textures are external.** Materials reference images by a relative URI that the loader resolves against the current livery's folder `textures/<livery>/`. A livery is a complete set of the same file names.
- **Materials are glTF metallic-roughness:** base colour (+ alpha), normal, and an ORM image (occlusion R, roughness G, metallic B).
- **Images are KTX2** (`.ktx2`, `image/ktx2`) with Basis Universal supercompression, every mip included, referenced through `KHR_texture_basisu`: each texture's `source` sits in that extension, which `extensionsRequired` lists, since there is no PNG to fall back to. The app transcodes them at load to BC7 on Windows and macOS and ASTC 4x4 on iOS and Android, so they stay compressed on the GPU.
- **Custom properties** come through as glTF `extras`. The loader doesn't need them: everything it acts on is in `rig.bin` and `flight.bin`.

#### 3.1.1 Texture modes

A texture's role comes from its file name. The role sets its colour space and its Basis Universal mode:

| Map | Colour space | Mode | Why |
|---|---|---|---|
| `<Set>_BaseColor` | sRGB, opacity in alpha | ETC1S | small; the albedo's detail survives it |
| `<Set>_Normal` | linear, tangent space, OpenGL (Y up), renormalised mips | UASTC (Zstandard) | ETC1S blocks show in the lighting |
| any other (`<Set>_ORM`) | linear | ETC1S | |

A texture set can take UASTC for all its maps (blender-scene.md §5.2, the set's `basis`), for sharp detail ETC1S blurs, such as instrument faces and panel placards. A texture larger than 2048 on a side is UASTC whatever its role or set, since ETC1S loses even flat colours at that size. The builder encodes the export's PNGs with Basis Universal's `basisu` tool (builder/README.md).

### 3.2 rig.bin

The rig makes parts move. **One node, one motion:** a part that both slides and turns (a Fowler flap) is a chain of joint nodes, each with a single motion. Every motion is about or along its joint's local **x axis**, through the joint's origin.

Each joint record:

| Field | Type | Meaning |
|---|---|---|
| `node` | string | joint node name in its GLB |
| `mesh` | string | the GLB file it belongs to: `exterior` or `cockpit` |
| `kind` | u8 | 0 rotate (degrees), 1 translate (metres), 2 spin (degrees per second per input unit) |
| `channel` | string | the input channel (§3.4) |
| `origin` | vec3 | joint origin, pack frame, at rest |
| `axis` | vec3 | unit motion axis, pack frame, at rest |
| `map` | table | input → output pairs, linear between them, clamped at the ends |

The rest pose is the glTF pose. A loader applies each joint's motion to its node's rest transform, then lets the children follow.

### 3.3 Sign check

The builder checks these against the scene's preview of each channel before writing `rig.bin`:

- positive `surface.aileronL` raises the left aileron's trailing edge, and positive `surface.aileronR` the right one's: each aileron has its own channel, so a roll command drives them with opposite signs;
- positive `surface.elevator` raises the elevator's trailing edge (nose up);
- positive `surface.rudder` moves the rudder's trailing edge to the right;
- positive `surface.flaps` lowers the flaps;
- `engine.propellerRpm` turns the propeller clockwise seen from the cockpit, for a right-hand propeller.

### 3.4 Channels

Channels are the values the app feeds the rig. Each has fixed units:

| Channel | Units | Value |
|---|---|---|
| `surface.aileronL`, `surface.aileronR` | −1..1 | aileron command after the flight model's limits |
| `surface.elevator` | −1..1 | elevator command, nose-up positive |
| `surface.rudder` | −1..1 | rudder command, nose-right positive |
| `surface.flaps` | 0..1 | flap position |
| `surface.elevatorTrim` | −1..1 | trim position |
| `engine.propellerRpm` | rpm | shaft rpm (the loader caps the visible spin) |
| `gear.steerDeg` | degrees | nose-wheel steering angle |
| `gear.compression.<leg>` | 0..1 | strut compression of the named gear leg |
| `gear.wheelSpeed.<leg>` | m/s | rolling speed of the named wheel |
| `cockpit.yokePitch`, `cockpit.yokeRoll` | −1..1 | pilot command |
| `cockpit.pedals` | −1..1 | rudder pedal command, right pedal forward positive (as `surface.rudder`) |
| `cockpit.throttle` | 0..1 | throttle lever |
| `cockpit.flapLever` | 0..1 | flap selector |
| `cockpit.brake.<n>` | 0..1 | toe brake n |
| `cockpit.mixture`, `cockpit.carbHeat` | 0..1 | mixture (1 full rich), carburettor heat (1 on) |
| `telemetry.<field>` | the field's units | a value an instrument shows, for 3D needles (table below) |
| `cosmetic.<name>` | 0..1 | doors, caps, switches, breakers, anything a scene may set; 0 is the part at rest, and it stays there unless a scene sets it |

Telemetry fields, with an instrument's index as a suffix where an aircraft has several (`navCdi.0`):

| Field | Units |
|---|---|
| `airspeedKts`, `indicatedAirspeedKts` | knots |
| `altitudeFt` | feet |
| `verticalSpeedFpm` | feet per minute |
| `pitchDeg`, `rollDeg`, `headingDeg`, `angleOfAttackDeg` | degrees |
| `headingBugDeg`, `adfBearingDeg`, `adfCardDeg`, `navObsDeg.<n>` | degrees |
| `turnRate` | standard-rate turns (1 = 3°/s), right positive |
| `slipSkid` | −1..1, the ball's deflection at the end of its tube, right positive |
| `navCdi.<n>`, `navGs.<n>` | −1..1, full-scale needle deflection |
| `engineRpm` | rpm |
| `oilTempF`, `oilPressurePsi`, `egtNorm` | °F, psi, 0..1 of the gauge |
| `fuelGal.<tank>` | US gallons |
| `suctionInHg`, `ammeterAmps` | inches of mercury, amperes |
| `outsideAirTempC` | °C |
| `localTimeSeconds` | seconds since local midnight |

A channel name the app doesn't know is read as 0, so packs can carry motion ahead of the app. Cosmetic names are the pack's own (`cosmetic.doorL`, `cosmetic.switch.beacon`, `cosmetic.breakerPulled.master`): 0 must be the state an intact aircraft is in, so a breaker's channel is 1 when pulled.

## 4. flight.bin

The physical layout and the numbers our per-surface flight model needs. Positions and directions are in the pack frame.

### 4.1 Layout

**Mass**

| Field | Type | Units |
|---|---|---|
| `massKg` | f32 | kg, maximum take-off weight |
| `inertia` | vec3 | kg·m², Ixx Iyy Izz at that mass |
| `centerOfMass` | vec3 | m |

**Aerofoil surfaces**, each with its panels:

| Surface field | Type | Meaning |
|---|---|---|
| `name` | string | Wing, Stabilizer, Fin… |
| `transform` | origin, rotation | surface frame (the fin is rolled so its lift points to starboard) |
| `incidenceDeg` | f32 | rigging incidence |
| `dynamicPressureRatio` | f32 | fraction of q̄ reaching the surface |
| `downwashRetained` | f32 | 1 − dε/dα |
| `sweepDeg`, `aspectRatioOverride` | f32 | 0 = derived from the panels |
| `polar` | string or params | a table pair from §4.2 (aircraft-level) or analytic parameters: lift slope per degree, zero-lift α, stall α, post-stall lift fraction and width, profile drag, post-stall drag, Oswald efficiency, zero-lift pitching moment |

| Panel field | Type | Meaning |
|---|---|---|
| `name` | string | WingInnerL… |
| `transform` | origin, rotation | relative to its surface; carries dihedral and twist |
| `chordM`, `spanM` | f32 | panel size; area = chord × span |
| `chordFraction` | f32 | force station position from the leading edge |
| `modulator` | string | the `surface.*` channel whose deflection shifts this panel's α, or empty |
| `controlAlphaEffectiveness` | f32 | α shift per degree of deflection |
| `fullScaleN` | f32 | force-arrow anchor |

**Force stations**: `name`, `role` (Weight, Drag, Thrust), `origin`, `direction`, `fullScaleN`. The Weight station sits on the centre of mass.

**Gear legs**:

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Nose, MainL, MainR… (also the `gear.*.<leg>` channel suffix) |
| `wheelCenter` | vec3 | fully extended wheel centre |
| `strutAxis` | vec3 | unit, up the strut |
| `tireRadiusM`, `travelM`, `staticSagM` | f32 | |
| `dampingRatio`, `reboundDampingScale` | f32 | |
| `bumpStopEngageFraction`, `bumpStopStiffnessRatio` | f32 | |
| `frictionMu`, `rollingResistance`, `corneringStiffnessPerLoad` | f32 | |
| `steer` | u8 | 0 locked, 1 steered, 2 free castor |
| `maxSteerDeg` | f32 | |
| `brakeChannel` | i8 | −1 none |
| `maxBrakeForceN` | f32 | |

**Strike shapes**: `part` (WingTipL, WingTipR, Fin, Tail, Propeller, CockpitTop), `shape` (box or capsule), `transform`, and box half-extents or capsule radius and half-height. A capsule's half-height runs along its z from its centre to the centre of a cap, without the cap's radius.

**Exterior lights**: `name`, `kind` (marker or spot), `origin`, `direction`, `color`, `strength`, `blink` (a blink-curve name, or empty for steady), `cycleSeconds`; markers add `glowScale` and `glowSizeM`; spots add `maxIntensity`, `innerConeDeg`, `outerConeDeg` and `attenuationM`. `strength` and `maxIntensity` are multiples of the app's own marker brightness and landing-light intensity, 1 by default.

**Propeller disc**: the joint node it spins with, its radius, and the rpm at which the blur disc replaces the blades (1000 by default). Keep it well above the engine's idle rpm: the blades come back only 50 rpm below it, so a threshold at idle leaves the disc on for good once the engine has run faster.

**Eye point**: the pilot's eye position and forward direction, for the seat camera.

**Key points**: places on the aircraft the app puts something, each with a rest frame (`origin`, `rotation`) whose local x faces forward along the point's facing:

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Pilot, PilotHandL, Camera… |
| `kind` | string | `Seat` (a character's root as posed sitting), `Grip` (a hand target), `Foot` (a foot target), `Camera` (a camera mount), `Attach` (anything else) |
| `node` | string | the GLB node the point moves with (a door, a yoke), or empty for the aircraft itself |
| `role` | string | a seat's `pilot`, `copilot` or `passenger`; empty otherwise |
| `side` | string | a grip's or foot's `L` or `R`; empty otherwise |
| `seat` | string | the Seat point a grip or foot belongs to; empty otherwise |
| `tags` | list of strings | free words for the app (`boarding`, `left`…) |

**Widget plates**: rectangles on the cockpit where the app draws one of its cockpit widgets in place of the model's own gauge, the gauge's face and needles hidden. The model keeps them, a complete aircraft without our widgets. A plate's rotation turns x along its width to the viewer's right, z up its face and y out of the face, towards the viewer:

| Field | Type | Meaning |
|---|---|---|
| `name` | string | AirspeedIndicator… |
| `widget` | string | the app's cockpit widget id (`AirspeedIndicator`, `Altimeter`…) |
| `node` | string | the GLB node the plate moves with, or empty for the aircraft itself |
| `origin`, `rotation` | vec3, quat | the plate's centre, on its face, and its axes |
| `widthM`, `heightM` | f32 | its size |
| `hides` | list of strings | the GLB nodes the widget replaces |

### 4.2 Tables

Named tables, each 1D or 2D, with breakpoints and values as f32 and the units of each axis stated:

| Table | Axes | Values |
|---|---|---|
| `wing.cl` | α (deg) | aircraft-level lift coefficient, clean |
| `wing.cd` | α (deg) | aircraft-level drag coefficient, clean, induced included |
| `flaps` | flap position (0..1) | rows of ΔCl, ΔCd, ΔCm and Vfe (KIAS) |

The wing tables are whole-aircraft coefficients referenced to the wing area: the flight model applies them without any aspect-ratio reduction or added induced drag.

### 4.3 Parameters

Named scalars and strings, so a new parameter is a new name, not a new format version:

| Group | Names |
|---|---|
| control | `control.aileron.maxDeg`, `control.elevator.maxDeg`, `control.rudder.maxDeg`, `control.<surface>.aeroScale`, `control.feelReferenceKias`, `control.aileron.attachedLimitDeg`, `control.aileron.separatedEffectiveness` |
| flaps | `flaps.maxDeg`, `flaps.detentsDeg` (list), `flaps.travelPerSecond`, `flaps.blowbackMarginKts` |
| engine | `engine.maxThrustN`, `engine.maxRpm`, `engine.idleRpmFraction`, `engine.spoolRate`, `engine.idlePropDragScale`, `engine.idlePropDragReferencePa` |
| drag | `drag.parasiticCd`, `drag.sideslipCrossflow`, `drag.alphaCrossflow`, `drag.rampPa` |
| placards | `placard.vneKias`, `stall.warningClFraction` |
| start | `start.cruiseThrottle`, `start.cruiseSpeedKts` |
| wing | `wing.areaM2`, `wing.meanChordM` |

Plus one **command axis** record per control (Pitch, Roll, Rudder, Flaps, Throttle, Brake): `instances`, `min`, `max`, `center`, `deflectionRate`, `deflectionRateGain`, `returnRate`, `stepSize`, `momentary`.

### 4.4 Sounds

Sounds work like the rig: a channel drives each one through maps. FlightGear's sound XML has the same shape (a property scaling pitch and volume), so the importer converts it directly.

| Field | Type | Meaning |
|---|---|---|
| `name` | string | Engine, StallHorn, Flaps, TrimWheel, DoorLeft… |
| `source` | string | a file in `sounds/`, or `app:<id>` for a sound the app already has |
| `channel` | string | the driving channel (§3.4, plus `event.*` below) |
| `mode` | u8 | 0 loop while the channel is non-zero, 1 one-shot when the channel rises past `trigger`, 2 loop while the channel is changing (a flap motor, a trim wheel) |
| `trigger` | f32 | one-shot threshold |
| `pitch`, `volume` | table | channel value → pitch multiplier, channel value → gain; linear, clamped |
| `origin` | vec3 | where the sound is attached, pack frame |
| `falloffM` | f32 | distance at which it fades out; 0 = 2D (heard only in the aircraft) |

Event channels, 0 or 1, for sounds with no rig motion: `event.stallWarning`, `event.touchdown`, `event.gearScrape`, `event.crash`, `event.brake`.

Sound files are WAV (PCM, 16-bit), mono for anything attached to a point. Each has its own `license` in `pack.json`: a pack can mix GPL, CC0 and CC-BY sounds with our own, and CC-BY files are credited in `NOTICE.md`.

## 5. Binary Container

`rig.bin` and `flight.bin` share one container, little-endian:

```
magic         4 bytes   "ACRG" (rig) or "ACFL" (flight)
major         u16       format version (1)
minor         u16       additions a reader may ignore
chunkCount    u32
chunks        chunkCount × { id: 4 bytes, size: u32, data: size bytes }
```

- **Strings** are a u16 byte length followed by UTF-8, no terminator.
- **vec3** is three f32; a **quat** is a rotation (§1) as a quaternion (x, y, z, w) of f32.
- **Lists** are a u32 count followed by the items. A **map** is a list of pairs of f32 (input, output).
- A reader skips chunks whose id it doesn't know. A new optional chunk raises `minor`; anything that changes how an existing chunk is read raises `major`.
- Each file counts its own `minor`: rig.bin is at 0, flight.bin at 2 (1 added `PNTS`, 2 `PLTS`).

rig.bin holds one chunk; flight.bin holds its chunks in this order, `PROP` only when the aircraft has a propeller. Each chunk is listed with its fields in the order they are written:

| File | Chunk | Content |
|---|---|---|
| rig.bin | `JNTS` | list of joints: `node` string, `mesh` string, `kind` u8, `channel` string, `origin` vec3, `axis` vec3, `map` |
| flight.bin | `MASS` | `massKg` f32, `inertia` vec3, `centerOfMass` vec3 |
| | `SURF` | list of surfaces: `name` string, `origin` vec3, `rotation` quat, `incidenceDeg`, `dynamicPressureRatio`, `downwashRetained`, `sweepDeg`, `aspectRatioOverride` f32; `polar` u8, then for 0 (tables) the table-name prefix as a string (`wing` for `wing.cl` and `wing.cd`), for 1 (analytic) nine f32: `liftSlopePerDeg`, `zeroLiftAlphaDeg`, `stallAlphaDeg`, `postStallLiftFraction`, `postStallWidthDeg`, `profileCd`, `postStallCd`, `oswald`, `cm0`; then the list of panels: `name` string, `origin` vec3 and `rotation` quat relative to the surface, `chordM`, `spanM`, `chordFraction` f32, `modulator` string, `controlAlphaEffectiveness`, `fullScaleN` f32 |
| | `FRCE` | list of force stations: `name` string, `role` string, `origin` vec3, `direction` vec3, `fullScaleN` f32 |
| | `GEAR` | list of legs: `name` string, `wheelCenter` vec3, `strutAxis` vec3, ten f32 (`tireRadiusM`, `travelM`, `staticSagM`, `dampingRatio`, `reboundDampingScale`, `bumpStopEngageFraction`, `bumpStopStiffnessRatio`, `frictionMu`, `rollingResistance`, `corneringStiffnessPerLoad`), `steer` u8, `maxSteerDeg` f32, `brakeChannel` i8, `maxBrakeForceN` f32 |
| | `STRK` | list of strike shapes: `part` string, `shape` u8 (0 box, 1 capsule), `origin` vec3 (the shape's centre), `rotation` quat; a box adds `halfExtents` vec3, a capsule `radiusM` and `halfHeightM` f32 (along its z) |
| | `LITE` | list of lights: `name` string, `kind` u8 (0 marker, 1 spot), `origin` vec3, `direction` vec3, `color` vec3, `strength` f32, `blink` string, `cycleSeconds` f32; a spot adds `maxIntensity`, `innerConeDeg`, `outerConeDeg`, `attenuationM` f32, a marker `glowScale`, `glowSizeM` f32 |
| | `PROP` | `joint` string, `radiusM` f32, `blurRpm` f32 |
| | `EYEP` | `origin` vec3, `direction` vec3 |
| | `TABL` | list of tables, sorted by name: `name` string; list of axes (`name` string, `unit` string, breakpoints as a list of f32); list of column names (strings); `values` as a list of f32, the first axis outermost and the columns innermost |
| | `PARM` | list of parameters, sorted by name: `name` string, `type` u8 (0 f32, 1 string, 2 list of f32), the value |
| | `AXES` | list of command axes: `name` string, `instances` u8, `min`, `max` f32, `center` u8, `deflectionRate`, `deflectionRateGain`, `returnRate`, `stepSize` f32, `momentary` u8 |
| | `SNDS` | list of sounds: `name` string, `source` string, `channel` string, `mode` u8, `trigger` f32, `pitch` map, `volume` map, `origin` vec3, `falloffM` f32 |
| | `PNTS` | list of key points, sorted by name: `name`, `kind`, `node` strings, `origin` vec3, `rotation` quat, `role`, `side`, `seat` strings, `tags` list of strings |
| | `PLTS` | list of widget plates, sorted by name: `name`, `widget`, `node` strings, `origin` vec3, `rotation` quat, `widthM`, `heightM` f32, `hides` list of strings |

## 6. Source Manifests and Notices

Each pack has a folder in this repository, next to the builder:

```
aircraft/<packId>/
  pins.json              which upstream files the pack uses (input)
  import.json            how the FlightGear importer reads the upstream (input, flightgear-import.md §5)
  pack-info.json         title, authors, our changes, our own files (input)
  UPSTREAM-LINKS.json    the pinned upstream files with their hashes (written by the builder)
  NOTICE.md              the pack's notice (written by the builder), also inside each flavor ZIP
SERVED.json              every file on the CDN, one per release
```

The builder writes the generated files with `python -m acpack` (see [builder/README.md](../builder/README.md)).

### 6.1 pins.json

```json
{
  "pack": "C172P",
  "upstreams": [{
    "name": "c172p",
    "repo": "https://github.com/c172p-team/c172p",
    "commit": "66ae50bd092ab2487caea3f53fbee7640920cdb9",
    "license": "GPL-2.0-or-later",
    "paths": ["Models/*.ac", "c172p.xml", "Engines/*.xml", "Sounds/*.wav"],
    "files": {
      "Sounds/stall2.wav": { "license": "LicenseRef-CC-BY", "author": "Morsule",
                             "source": "https://www.youtube.com/watch?v=zTq8Jvoks2U",
                             "licenseNote": "CC-BY, version not stated upstream" }
    }
  }]
}
```

- **`pack`**: the pack's id (§2). The importer makes one from the upstream's `name` when it is left out (`c172p` gives `C172P`); a name that can't give one (`737-800` gives `737_800`, which starts with a digit) needs it set: `B737_800`.
- **`paths`**: Git paths at the commit, with `*` and `?` wildcards. A pattern that matches nothing is an error.
- **`files`**: per-file `license` (SPDX id, or a `LicenseRef-` for a license the upstream names without a version), `author`, `source` and `licenseNote`, taken from the upstream's Thanks, AUTHORS or README. A path not at the commit is an error.
- **`commit`**: optional; the local clone's `HEAD` otherwise. A local clone is passed with `--clone <name>=<dir>`, so no machine path is committed.

### 6.2 UPSTREAM-LINKS.json

```json
{
  "formatVersion": 1,
  "pack": "C172P",
  "upstreams": [{
    "name": "c172p",
    "repo": "https://github.com/c172p-team/c172p",
    "commit": "66ae50bd092ab2487caea3f53fbee7640920cdb9",
    "tree": "34db1086ef...",
    "license": "GPL-2.0-or-later",
    "files": [
      { "path": "Sounds/stall2.wav", "blob": "...", "sha256": "...", "size": 123456,
        "license": "LicenseRef-CC-BY", "author": "Morsule", "source": "https://...",
        "licenseNote": "CC-BY, version not stated upstream" }
    ]
  }]
}
```

Every file is read from Git's object store at the commit, never from a working tree, so line-ending conversion on checkout can't change a hash. `blob` is Git's object id of the file and is checked against the commit's tree. `sha256` and `size` are of the same bytes. Anyone can check a file with `git rev-parse <commit>:<path>` or by hashing `git show <commit>:<path>`. Files are sorted by path. A file without `license` has its upstream's license.

### 6.3 pack-info.json

```json
{
  "id": "C172P",
  "title": "Cessna 172P Skyhawk",
  "authors": { "c172p": ["David Megginson", "Gilberto Agostinho", "..."] },
  "changes": [{ "date": "2026-12-10", "change": "Converted to glTF and our rig, flight and sound formats" }],
  "ownFiles": [{ "path": "sounds/flaps-motor.wav", "license": "LicenseRef-KayoGames" }],
  "source": "https://github.com/SilaKayo/aircrashsim-packs/releases/tag/<release>"
}
```

- **`authors`**: per upstream `name`.
- **`changes`**: at least one, dated `YYYY-MM-DD` (GPL-2.0 §2(a)).
- **`ownFiles`**: files not taken from a pinned upstream (ours, or those of a model from another source), each with its license and `author`, which defaults to Kayo Games.
- **`source`**: the release that holds this pack's source archive. Required when the pack's license requires source.

### 6.4 The pack's license

The pack's license is combined from the licenses of all its files: the upstream files (their own or their upstream's) and our own files.

| Files include | Pack license |
|---|---|
| no GPL file | `LicenseRef-KayoGames` |
| GPL-2.0-or-later only | `GPL-2.0-or-later` |
| any GPL-2.0-only | `GPL-2.0-only` |
| any GPL-3.0-or-later | `GPL-3.0-or-later` |
| any GPL-3.0-only | `GPL-3.0-only` |
| GPL-2.0-only together with any GPL-3.0 | refused: the two can't share a pack |

CC0, CC-BY and our own files don't change a GPL pack's license; they keep their own and are credited. A pack under GPL, LGPL or CC-BY-SA must carry its source link.

### 6.5 NOTICE.md

Generated from pack-info.json, UPSTREAM-LINKS.json and the licenses of the files the scene's export wrote, in this order:

1. the title and id, and "An aircraft pack for Simulated Air Crash, published by Kayo Games";
2. the pack's license (§6.4);
3. **Upstream**: each upstream's repo, commit and license, and its authors;
4. **Changes**: "Modifications Copyright (C) <years> Kayo Games", then each change with its date. A pack with no upstream (our own model) has **History** instead: "Copyright (C) <years> Kayo Games", then each change;
5. **Other licenses**: each upstream file whose license differs from its upstream's, each of our own files, then each exported file (a sound with its own license sidecar) whose license differs from the pack's, with license, author, source and note;
6. **Source**: the source link, and that the same archive is served as `source.zip`, when the license requires source.

### 6.6 SERVED.json

```json
{
  "formatVersion": 1,
  "release": "<release tag>",
  "files": [
    { "path": "aircraft/C172P/20261210T120000Z/C172P-hd.zip", "size": 123456789, "sha256": "...",
      "type": "aircraft", "pack": "C172P", "version": "20261210T120000Z" }
  ]
}
```

Written from the staging folder mirrored to the CDN, so it lists exactly what is served. Every file must sit under `<type>/<packId>/<version>/` (§2), with type `aircraft` or `airport`; anything else in the folder is an error. Each release's tag matches one SERVED.json.
