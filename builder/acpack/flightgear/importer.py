# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""FlightGear importer: an aircraft clone at its pinned commit in, a prepared Blender scene out.

    fetch   clone the upstream of pins.json at its commit (blobless), check it out
    import  read the aircraft, write the scene folder and UPSTREAM-LINKS.json, build the .blend in Blender

The scene folder:

    <pack>.blend               the prepared scene (blender-scene.md)
    textures/upstream/         the upstream textures the scene uses, under their own names
    sounds/<file>              the sounds taken, each with <file>.license.json
    upstream/                  the upstream's license, credits and readme, as they are
    import-report.json         what was mapped, estimated, defaulted, skipped
    scene-plan.json            the plan the .blend was built from

Every upstream file the import reads is pinned, so UPSTREAM-LINKS.json is exactly what the scene derives from.
"""

import json
import shutil
import subprocess
from pathlib import Path

from ..ids import require_pack_id, suggest_pack_id
from ..licenses import combine
from ..upstream import build_upstream_links, write_json
from .aero import derive_flight, stall_speeds
from .jsbsim import Jsbsim
from .layout import build_layout
from .model import FlightGearModel
from .plan import FORMAT_VERSION, PlanBuilder, add_layout, add_model, params_from
from .sound import convert_sounds

BUILD_SCRIPT = Path(__file__).resolve().parents[2] / "blender" / "build_scene.py"


class ImportError_(ValueError):
    pass


def _git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise ImportError_(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def fetch(pins: dict, into: Path) -> Path:
    """A blobless clone of the (single) upstream at its pinned commit. Reuses `into` if it is already that repo."""
    if len(pins["upstreams"]) != 1:
        raise ImportError_("fetch takes a pins file with one upstream")
    upstream = pins["upstreams"][0]
    into = Path(into)
    if not (into / ".git").exists():
        into.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(["git", "clone", "--filter=blob:none", "--no-checkout", upstream["repo"], str(into)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise ImportError_(f"git clone: {result.stderr.strip()}")
    _git(into, "-c", "advice.detachedHead=false", "checkout", "--quiet", upstream["commit"])
    head = _git(into, "rev-parse", "HEAD")
    if head != upstream["commit"]:
        raise ImportError_(f"checked out {head}, pinned {upstream['commit']}")
    return into


def pack_id_of(pins: dict) -> str:
    """The pack's id: pins.json's pack, else the upstream's folder name made one (c172p → C172P). A name that can't
    be one (737-800) is refused with what to put in pins.json's pack (B737_800); the upstream keeps its name."""
    if pins.get("pack"):
        return require_pack_id(pins["pack"], "pins.json's pack")
    name = pins["upstreams"][0].get("name", "")
    return require_pack_id(suggest_pack_id(name), f"no pack in pins.json; the upstream's name {name!r} gives")


def run_import(aircraft_dir: Path, config: dict, pins: dict, out: Path, links_path: Path = None,
               blender: str = None) -> dict:
    aircraft_dir = Path(aircraft_dir).resolve()
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pack_id = pack_id_of(pins)
    upstream = pins["upstreams"][0]
    head = _git(aircraft_dir, "rev-parse", "HEAD")
    if head != upstream["commit"]:
        raise ImportError_(f"{aircraft_dir} is at {head}, pins.json pins {upstream['commit']}: run fetch first")
    dirty = _git(aircraft_dir, "status", "--porcelain")
    if dirty:
        raise ImportError_(f"{aircraft_dir} has local changes; the import reads the pinned files only")

    model = FlightGearModel(aircraft_dir, config)
    root = model.load()
    jsb_reader = Jsbsim(aircraft_dir, model.state.text("sim/aero"))
    jsb = jsb_reader.read()
    layout = build_layout(model, jsb, config)

    sound_path = model.state.text("sim/sound/path")
    sounds, sound_report = [], {}
    if sound_path and config.get("sounds"):
        resolved = model.reader.resolve(sound_path, aircraft_dir)
        if resolved is None:
            raise ImportError_(f"sound file {sound_path} not found")
        sounds, sound_report = convert_sounds(model.reader.read(resolved), model.state, config, model.rules)

    used = set()
    used.update(model.relative(p) for p in model.reader.files_read)
    used.update(model.relative(Path(p)) for p in model._ac_cache)
    used.add(model.relative(Path(jsb_path(aircraft_dir, model))))
    for engine in jsb.get("engines", []):
        for name in (engine["file"], (engine.get("thruster") or {}).get("file")):
            for candidate in (aircraft_dir / "Engines" / f"{name}.xml", aircraft_dir / f"{name}.xml"):
                if name and candidate.is_file():
                    used.add(model.relative(candidate))

    # Textures, under their own names; two different files with one name are refused.
    textures, by_name = {}, {}
    for item in root.walk():
        if item.kind == "mesh" and item.texture_path is not None:
            source = Path(item.texture_path).resolve()
            if str(item.texture_path) in textures:
                continue
            name = source.name
            if name in by_name and by_name[name] != source:
                name = f"{source.parent.name}-{source.name}"
            by_name[name] = source
            textures[str(item.texture_path)] = f"textures/upstream/{name}"
    texture_dir = out / "textures" / "upstream"
    texture_dir.mkdir(parents=True, exist_ok=True)
    for name, source in by_name.items():
        shutil.copyfile(source, texture_dir / name)
        used.add(model.relative(source))

    # Sounds, each with its license sidecar.
    file_info = upstream.get("files", {})
    sound_dir = out / "sounds"
    sound_dir.mkdir(exist_ok=True)
    taken = []
    for sound in sounds:
        source = model.reader.resolve(sound["file"], aircraft_dir)
        if source is None:
            # FlightGear also finds sounds in FGData, a separate upstream this pack doesn't take.
            sound_report.setdefault("notInUpstream", []).append(sound["file"])
            continue
        taken.append(sound)
        relative = model.relative(source)
        shutil.copyfile(source, sound_dir / source.name)
        info = file_info.get(relative, {})
        sidecar = {"license": info.get("license", upstream["license"]),
                   "author": info.get("author", f"the {upstream['name']} authors"),
                   "source": info.get("source", f"{upstream['repo']}/blob/{upstream['commit']}/{relative}")}
        if info.get("licenseNote"):
            sidecar["licenseNote"] = info["licenseNote"]
        write_json(sidecar, sound_dir / f"{source.name}.license.json")
        sound["source"] = source.name
        used.add(relative)
    sounds = taken

    # The upstream's notices, as they are.
    notice_dir = out / "upstream"
    notice_dir.mkdir(exist_ok=True)
    for name in upstream.get("notices", []):
        source = aircraft_dir / name
        if not source.is_file():
            raise ImportError_(f"notice {name} not in the upstream")
        shutil.copyfile(source, notice_dir / Path(name).name)
        used.add(name)

    # Pin exactly what was read.
    used = sorted(p for p in used if not Path(p).is_absolute())
    spec = {"pack": pack_id, "upstreams": [dict(upstream, dir=str(aircraft_dir), paths=used)]}
    links = build_upstream_links(spec)
    if links_path is not None:
        write_json(links, Path(links_path))

    def license_of(relative):
        return file_info.get(relative, {}).get("license", upstream["license"])

    texture_licenses = {key: license_of(model.relative(Path(key).resolve())) for key in textures}
    builder = PlanBuilder(upstream["license"], license_of)
    counts = add_model(builder, root, textures, layout["gearNames"], texture_licenses)
    add_layout(builder, layout, sounds)
    pack_license = combine([license_of(path) for path in used])
    params = params_from(layout, root, jsb)
    flight = derive_flight(jsb_reader, jsb, config, params)
    params.update(flight["params"])
    plan = {
        "formatVersion": FORMAT_VERSION,
        "pack": pack_id,
        "upstream": {"repo": upstream["repo"], "commit": upstream["commit"]},
        "license": pack_license,
        "textLicense": upstream["license"],
        "materials": builder.materials,
        "objects": builder.objects,
        "texts": {"fm.params.json": json.dumps(params, indent=2) + "\n",
                  "fm.tables.json": json.dumps(flight["tables"], indent=1) + "\n"},
    }
    if config.get("textureSets"):
        plan["texts"]["painter.sets.json"] = json.dumps(config["textureSets"], indent=2) + "\n"
    write_json(plan, out / "scene-plan.json")

    report = {
        "pack": pack_id, "upstream": plan["upstream"], "counts": counts,
        "files": {"pinned": len(used), "textures": len(by_name), "sounds": len(sounds)},
        "layoutNotes": layout["notes"],
        "flightNotes": flight["notes"],
        "stallKcas": {k: round(v, 1) for k, v in stall_speeds(flight["tables"], params,
                                                               layout["centerOfMass"]["massKg"]).items() if v},
        "model": {k: (sorted(v) if isinstance(v, set) else v) for k, v in model.report.items()},
        "sounds": sound_report,
    }
    write_json(report, out / "import-report.json")

    if blender:
        blend = out / f"{pack_id}.blend"
        result = subprocess.run([blender, "--background", "--factory-startup", "--python-exit-code", "1",
                                 "--python", str(BUILD_SCRIPT), "--", str(out / "scene-plan.json"), str(blend)],
                                capture_output=True, text=True)
        tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-15:])
        if result.returncode != 0 or not blend.is_file():
            raise ImportError_(f"Blender failed:\n{tail}")
        report["blend"] = blend.name
        report["blenderLog"] = tail
        write_json(report, out / "import-report.json")
    return report


def jsb_path(aircraft_dir: Path, model) -> Path:
    return Path(aircraft_dir) / f"{model.state.text('sim/aero')}.xml"
