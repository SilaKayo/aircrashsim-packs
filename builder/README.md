# Pack builder

`acpack` imports FlightGear aircraft into prepared Blender scenes, builds the packs from those scenes, and writes the source manifests and notices of the packs, as [docs/formats.md](../docs/formats.md) specifies. It is plain Python 3.9 or later, with no dependencies, and needs `git` on the path.

Run it from this folder:

```
python -m acpack pin     --spec ../aircraft/C172P/pins.json --clone c172p=<local clone> -o ../aircraft/C172P/UPSTREAM-LINKS.json
python -m acpack notice  --info ../aircraft/C172P/pack-info.json --links ../aircraft/C172P/UPSTREAM-LINKS.json -o ../aircraft/C172P/NOTICE.md
python -m acpack served  --root <CDN staging folder> --release <tag> -o ../SERVED.json
```

- **pin** reads every listed upstream file from the clone's Git objects at the pinned commit and records its blob id, SHA-256 and size. A blobless clone (`git clone --filter=blob:none`) is enough: only the listed files are fetched.
- **notice** combines the files' licenses into the pack's license and writes NOTICE.md. It refuses a GPL-2.0-only file next to a GPL-3.0 file, and a copyleft pack without its source link.
- **served** hashes every file in the staging folder that is mirrored to the CDN. It refuses any file outside `<type>/<packId>/<version>/`.

Each command exits with 1 and a message on any error.

## Importing a FlightGear aircraft

```
python -m acpack fg-fetch  --pins ../aircraft/C172P/pins.json --into ../work/upstream/c172p
python -m acpack fg-import --aircraft ../work/upstream/c172p --config ../aircraft/C172P/import.json --pins ../aircraft/C172P/pins.json --out ../work/C172P --links ../work/C172P/UPSTREAM-LINKS.json --blender <blender>
```

- **fg-fetch** clones the upstream at its pinned commit.
- **fg-import** reads the aircraft's model, JSBSim and sound files and writes the prepared scene, its textures, sounds, report and UPSTREAM-LINKS.json. It needs Blender 4.2 or later for the `.blend`; [blender/build_scene.py](blender/build_scene.py) is the script Blender runs. [docs/flightgear-import.md](../docs/flightgear-import.md) describes what it maps, the import config and the report.

## Building a pack

```
python -m acpack build --blend ../work/C172P/C172P.blend --blender <blender> --info ../aircraft/C172P/pack-info.json --links ../aircraft/C172P/UPSTREAM-LINKS.json --out <CDN staging folder>
```

- **build** exports the scene in Blender, in the background with factory settings ([blender/export_pack.py](blender/export_pack.py)), then packs it. The export refuses a scene that doesn't validate.
- **pack** does the second half on an export already made (by the add-on's Export Pack Content, or `blender --background <scene.blend> --python blender/export_pack.py -- --out <folder>`):

```
python -m acpack pack --content <export folder> --info ../aircraft/C172P/pack-info.json --links ../aircraft/C172P/UPSTREAM-LINKS.json --out <CDN staging folder> --source ../work/C172P
```

Both encode the export's PNG textures to KTX2 (formats.md §3.1) with Basis Universal's `basisu` (Apache-2.0), given as `--basisu <path>`, the `ACPACK_BASISU` environment variable, or on the PATH. It has no Windows release to download; build v2.50 from source with CMake and Visual Studio:

```
git clone --depth 1 --branch v2_50 https://github.com/BinomialLLC/basis_universal
cmake -S basis_universal -B basis_universal/build -G "Visual Studio 17 2022" -A x64
cmake --build basis_universal/build --config Release --target basisu      # writes basis_universal/bin/basisu.exe
```

Both write `<staging>/aircraft/<packId>/<version>/`: `manifest.json`, the `sd` ZIP and, when the export wrote it, the `hd` ZIP (blender-scene.md §8), with `pack.json`, `rig.bin`, `flight.bin`, `COPYING` and `NOTICE.md`, and for a copyleft pack `source.zip`, the scene folder (without `.blend1` backups) with a SOURCE.md on rebuilding it. The version is the build time in UTC unless `--version` names it, and an existing version is never overwritten. The pack's license is combined from every file's (the upstream's, our own files', the export's) and must be the scene's `pack.license`; a copyleft pack needs pack-info.json's `source` and the scene folder (`--source`; `build` takes the `.blend`'s folder). `--links` is left out for a pack with no upstream, our own model.

## Trying a scene in the app

```
python -m acpack dev --blend ../work/C172P/C172P.blend --blender <blender> --info ../aircraft/C172P/pack-info.json --links ../work/C172P/UPSTREAM-LINKS.json --out ../work/unpacked
```

- **dev** exports the saved scene and packs it as **build** does, in a temporary folder: no source archive, no version left in staging. It unzips each flavor into `<out>/<packId>/<flavor>/` (`../work/unpacked/C172P/sd/`), replacing the earlier one, and refuses a folder there that isn't an unpacked flavor. The app's development commands load that folder: `ac.PackSpawn <folder>` once, then `ac.PackReload` after each `dev`. Save the scene first: the export reads the `.blend` on disk. About 90 s for the C172P, a minute of it encoding the textures.

## The Blender add-on

[blender/acpack_scene](blender/acpack_scene) is the Aircraft Pack Scene add-on, a Blender 4.2+ extension: Prepare Scene, Normalize Imported, Pick Hinge, Make Joint, Set Map, Flip Sign, the channel preview, Validate, Export Pack Content, Unwrap for Painter, Send to Painter and Load Painter Textures, in the 3D viewport's sidebar ([docs/blender-scene.md §7](../docs/blender-scene.md#7-the-add-on)). Package it and install the ZIP (Edit > Preferences > Get Extensions > Install from Disk):

```
blender --command extension build --source-dir blender/acpack_scene --output-dir <folder>
```

The FlightGear importer's [blender/build_scene.py](blender/build_scene.py) builds its scenes with the add-on's code, and [blender/validate.py](blender/validate.py) runs its checks on a saved scene:

```
blender --background <scene.blend> --python blender/validate.py [-- --json findings.json]
```

It prints the findings and exits with 1 on any error.

## Tests

```
python -m unittest discover -s tests
```

The tests build a throwaway Git repository as the upstream, and a small synthetic FlightGear aircraft. With `ACPACK_BLENDER` set to the Blender executable they also run the add-on's tests inside Blender ([tests/blender/run_tests.py](tests/blender/run_tests.py)). The tests encode with a stand-in for `basisu`, except the add-on's export test, which uses the real one when `ACPACK_BASISU` names it.

## License

GPL-2.0-or-later, Copyright (C) 2026 Kayo Games. See [COPYING](../COPYING).
