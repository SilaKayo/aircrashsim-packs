# Importing a FlightGear Aircraft

The importer turns a FlightGear aircraft, cloned at the commit `pins.json` pins, into a prepared Blender scene ([blender-scene.md](blender-scene.md)): its meshes and animations become parts and joints, its JSBSim file becomes the flight-model layout, and its sound XML becomes sound records. Everything it can't decide is listed in the import report for the hand pass, which goes on in Blender with the add-on ([blender-scene.md §7](blender-scene.md#7-the-add-on)) until Validate passes.

```
python -m acpack fg-fetch  --pins ../aircraft/C172P/pins.json --into ../work/upstream/c172p
python -m acpack fg-import --aircraft ../work/upstream/c172p --config ../aircraft/C172P/import.json \
                           --pins ../aircraft/C172P/pins.json --out ../work/C172P \
                           --links ../work/C172P/UPSTREAM-LINKS.json --blender "<path to blender>"
```

- **fg-fetch** makes a blobless clone of the pinned upstream and checks out the pinned commit.
- **fg-import** refuses a clone that isn't at the pinned commit or has local changes. Without `--blender` it writes everything but the `.blend`. Blender runs in the background with factory settings and runs only [build_scene.py](../builder/blender/build_scene.py) on the scene plan.

`work/` is ignored by Git. The scene is a working copy: the prepared `.blend` and its textures reach the public repository as release assets (`source.zip`), not as commits.

## 1. The Scene Folder

| File | Content |
|---|---|
| `<pack>.blend` | the prepared scene |
| `textures/upstream/` | the upstream textures the meshes use, under their own names (two different files with one name: the second is prefixed with its folder's name) |
| `sounds/<file>` and `<file>.license.json` | each sound taken, with its license, author and source URL from `pins.json`'s `files` (default: the upstream's license and "the <upstream> authors") |
| `upstream/` | the upstream's notices (`pins.json` `notices`), as they are |
| `UPSTREAM-LINKS.json` | every upstream file the import read, pinned (formats.md §6.2) |
| `scene-plan.json` | the objects, materials and text blocks the `.blend` is built from |
| `import-report.json` | counts, the layout's estimates and everything left undecided (§6) |

## 2. The Model

The importer reads the aircraft as FlightGear does:

- **The -set file**, with its includes: an include loads first, then the including file's elements override it index by index (`n` attributes count); `omit-node` puts an element's children in its parent; aliases are absolute, or relative to the aliasing node itself. The config's `state` sets properties before anything is evaluated.
- **The model XML** at `sim/model/path`, its `.ac` file, `<offsets>` (heading, roll, pitch, then translation) and `<model>` submodels with their offsets, `<overlay>` and `<condition>`. Paths resolve beside the file, then as `Aircraft/<name>/…` into the clone.
- **AC3D meshes:** groups become named groups, every object's vertices are placed in the file's frame, and the frame maps to FlightGear's (x aft, y right, z up) as `(x, −z, y)`. Textures are found beside the `.ac` file or in a parent folder up to the aircraft's.
- **Lights** (`<light>`), and named `<text>` and `<particlesystem>` nodes, so animations can find them.

### 2.1 Animations

Each animation wraps its objects: the wrapper goes between the objects and their parent, so the first animation in the file is the outermost. A `<name>` names the wrapper, and later animations can target it.

| Type | Becomes |
|---|---|
| `rotate`, `translate`, `spin` | a joint (blender-scene.md §3): pivot from `<center>` or the axis line, axis from `<axis>` (x/y/z, two points, or an axis-line object, which is then hidden) |
| `select` | a group, hidden when its condition is false in the default state |
| anything else | nothing; counted in the report's `ignoredTypes` (a `<name>`d one still becomes a group) |

A joint's map is FlightGear's own value at the channel's ends and at every breakpoint between them: property × `factor` + `offset-deg`/`offset-m`, or the `<interpolation>` table, clamped by `min-*`/`max-*`. A spin's rpm becomes degrees per second. A joint whose `<condition>` is false in the default state is left out (report: `inactive`).

Conditions understand `and`, `or`, `not`, `property`, `equals`, `not-equals`, `less-than`, `less-than-equals`, `greater-than` and `greater-than-equals`. A property with no value reads as 0 and is listed in `defaulted`. Anything else (an `<expression>`) can't be decided: the condition counts as true and is listed in `undecided`.

### 2.2 Channels

A joint's input property maps to a channel (formats.md §3.4) by the rules in [channels.py](../builder/acpack/flightgear/channels.py), after the config's own `channels` rules. A rule has the property `pattern` (a regular expression over the whole path), the `channel`, the channel's range `low`..`high`, and `scale`, the FlightGear value per channel unit. Gear channels carry FlightGear's gear index until the layout renames them to leg names (`gear.compression.MainL`).

### 2.3 Sign Check

For every rotating surface joint the importer moves the most-aft vertex to the channel's +1 and checks it against formats.md §3.3. A wrong `±1` channel gets its input flipped (report: `signFlipped`). A wrong flap is reported (`signErrors`), not flipped, because flaps only go one way.

### 2.4 Hidden Parts

Hidden parts go to the `Reference` collection with `fg.hidden` saying why: a false condition, every surface fully transparent (FlightGear's click areas), an axis line, or the config's `dropObjects`.

## 3. The Layout

The `Physics` collection is pre-placed from JSBSim (structural points minus the VRP, in metres) and the meshes. The layout's `notes` in the report say where each number came from.

- **Mass:** the config's `massKg`, else JSBSim's empty weight, point masses and tank contents; the centre of mass from the same parts; the empty inertia scaled to the mass.
- **Gear:** one leg per JSBSim `BOGEY` contact; the tyre radius from the nearest `*Wheel*` mesh (or the config's `wheelMeshes`); static loads by the lever rule; static sag from the spring at that load; travel 4 × sag, between 0.08 and 0.4 m; damping ratio from JSBSim's damping; steering and brake group. `STRUCTURE` contacts go to `Reference` as hints for strike shapes.
- **Propeller:** the config's `engine`; hub at the thruster, radius from the propeller file, the visible joint on `engine.propellerRpm`.
- **Forces:** Weight at the centre of mass, Thrust at the hub, Drag at JSBSim's AERORP.
- **Eye point:** FlightGear's first view, else JSBSim's EYEPOINT.
- **Lights:** every `<light>`; a spot narrower than 85° stays a spot, the rest become markers; names with strobe or beacon blink.
- **Surfaces:** the wing at AERORP and the control surfaces' mean height, from the root (the flaps' inboard edge, or `wingRootM`) to the tip, split into inner panels (flaps) and outer panels (ailerons) at the ailerons' inboard edge; the stabilizer and fin from the bounds of their meshes (`surfaceMeshes`) and moving parts, chord = JSBSim area / span.

`fm.params.json` gets the wing area, mean chord, control throws and flap travel read from the joints.

## 4. Sounds

The config picks sounds by their FlightGear `<name>`. For each, the importer takes the channel from the first `<volume>` or `<pitch>` property a rule maps (or the override's `channel`), the mode (`looped` 0, `once` 1, `in-transit` 2), and samples SimGear's volume and pitch over the channel's range: each term is fn(property) × factor, clamped, the terms multiplied and their offsets added. Gains above 1 are capped and reported. A `<position>` attaches the sound, with `max-dist` as its fall-off; none means a cockpit sound.

A sound file that isn't in the upstream (FlightGear also looks in FGData, which a pack doesn't take) is reported in `notInUpstream`, not copied.

## 5. The Import Config

`aircraft/<packId>/import.json`. Patterns are shell-style (`*`, `?`), over file paths relative to the aircraft folder or over object names.

| Key | Meaning |
|---|---|
| `set` | the -set file (default `<folder>-set.xml`) |
| `name` | FlightGear's name for the aircraft, for `Aircraft/<name>/` paths (default: from `set`) |
| `searchRoots` | more `Aircraft/<name>` prefixes → folders |
| `state` | property path → value, set before conditions are evaluated (a livery, a variant) |
| `exclude` | submodel files not loaded |
| `cockpit` | submodel files whose parts go to `Cockpit` |
| `cockpitObjects` | object names that go to `Cockpit` |
| `dropObjects` | object names hidden to `Reference` |
| `channels` | rules before the built-in ones: `pattern`, `channel`, `low`, `high`, `scale` |
| `joints` | joint name → `channel` and `map`, for joints no rule names |
| `massKg` | the mass to use instead of JSBSim's loading |
| `engine` | JSBSim engine index for the propeller |
| `legs` | JSBSim contact name → leg name |
| `contactsExclude` | JSBSim contacts left out (floats, skis, broken parts) |
| `wheelMeshes` | the mesh names the tyre radius is measured on |
| `wingRootM` | the wing root's distance from the centre line |
| `surfaceMeshes` | `Stabilizer` and `Fin` → their fixed meshes |
| `lightsExclude` | light names left out |
| `propellerBlurRpm` | `fm.blurRpm` |
| `sounds` | FlightGear sound name → `name`, and any of `channel`, `property`, `scale`, `range`, `mode`, `trigger`, `volume`, `pitch`, `position`, `falloffM` |

## 6. The Import Report

| Key | What it lists |
|---|---|
| `counts` | meshes placed, meshes in `Reference`, joints |
| `files` | upstream files pinned, textures, sounds |
| `layoutNotes` | where each layout number came from |
| `model.missing` | includes, models and textures that weren't found |
| `model.excluded` | submodels left out by `exclude` |
| `model.unmapped` | joints with no channel: their property or the properties their expression reads |
| `model.unknownObjects` | object names animations ask for that aren't loaded, mostly parts of excluded submodels |
| `model.ignoredTypes` | animation types with no joint, counted |
| `model.undecided`, `model.defaulted`, `model.inactive` | conditions as §2.1 describes |
| `model.signFlipped`, `model.signErrors` | §2.3 |
| `model.unusedOverrides` | `joints` entries that matched no joint |
| `sounds` | sounds skipped, missing in the XML, unmapped, capped or not in the upstream |
