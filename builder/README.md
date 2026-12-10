# Pack builder

`acpack` imports FlightGear aircraft into prepared Blender scenes, and writes the source manifests and notices of the packs, as [docs/formats.md §6](../docs/formats.md#6-source-manifests-and-notices) specifies. It is plain Python 3.9 or later, with no dependencies, and needs `git` on the path.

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

## Tests

```
python -m unittest discover -s tests
```

The tests build a throwaway Git repository as the upstream, and a small synthetic FlightGear aircraft.

## License

GPL-2.0-or-later, Copyright (C) 2026 Kayo Games. See [COPYING](../COPYING).
