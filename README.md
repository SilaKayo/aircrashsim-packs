# aircrashsim-packs

The corresponding source of the GPL aircraft packs served by **Simulated Air Crash**.

Simulated Air Crash downloads its aircraft at runtime as packs from `cdn.aircrashsim.com`: a 3D model, its rig and its flight model, converted into our own formats. Many packs are made from GPL-licensed [FlightGear](https://www.flightgear.org/) aircraft, so they are derived works under the same license. This repository publishes everything needed to study, modify and rebuild them:

- each upstream aircraft, pinned to a commit with a SHA-256 hash for every file used;
- our modifications and their sources: the prepared Blender scene, the texture projects and their exported maps, the flight-model XML;
- the pack builder that turns these into the served files;
- a list of every served file with its hash.

There is one release per set of packs served. Each release attaches the source archive of every pack it adds or changes, and the same archive is served next to each pack as `source.zip`.

The game itself is a separate program that reads these packs as data. It is not covered by this repository's licenses.

## Formats

- [docs/formats.md](docs/formats.md): every file in a pack, from the CDN manifest to the binary rig and flight-model files.
- [docs/blender-scene.md](docs/blender-scene.md): the Blender scene every pack is exported from.
- [docs/flightgear-import.md](docs/flightgear-import.md): how a FlightGear aircraft becomes that scene.

[builder/](builder/README.md) imports FlightGear aircraft, holds the Blender add-on that prepares and validates any scene, and writes each pack's UPSTREAM-LINKS.json and NOTICE.md, and the SERVED.json of each release.

## Licenses

Each pack keeps the license of the aircraft it comes from, and each file in it is listed with its own license in the pack's `pack.json` and NOTICE file: a pack can hold CC0 or CC-BY sounds next to a GPL model. GPL-2.0 and GPL-3.0 content never share a pack. The pack builder is Kayo Games' own code, licensed under the GPL, version 2 or (at your option) any later version.

- [COPYING](COPYING): GNU General Public License, version 2

Our modifications are Copyright (C) Kayo Games, under the license of the pack they belong to. The original aircraft remain the work of their authors, who are credited in each pack's NOTICE file.

## Credits

Thanks to the FlightGear community, whose aircraft make these packs possible.
