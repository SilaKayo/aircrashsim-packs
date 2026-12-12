# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The pack (formats.md §2): from the content the Blender exporter wrote (blender/export_pack.py) to the CDN folder

    <staging>/aircraft/<packId>/<version>/
      manifest.json
      <packId>-sd.zip, <packId>-hd.zip    pack.json, the GLBs, textures, sounds, rig.bin, flight.bin, COPYING,
                                              NOTICE.md; hd only when the export wrote it
      source.zip                              when the pack's license requires its source: the scene folder

The export's PNG textures are encoded to KTX2 and the GLBs pointed at them (ktx2.py, formats.md §3.1).
The pack's license is combined from its files' (formats.md §6.4) and must be the license the scene declares.
ZIPs are written in a fixed order with fixed timestamps, so the same content gives the same bytes.
"""

import datetime
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import FORMAT_VERSION, ktx2, licenses
from .binary import flight_bin, rig_bin
from .hashing import sha256_bytes, sha256_file
from .ids import require_pack_id
from .notice import render_notice

FLAVORS = ("sd", "hd")  # sd in every pack; hd only when the export wrote it (pack-data.json's flavors)
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
REPO_ROOT = Path(__file__).resolve().parents[2]
LICENSE_TEXTS = {"GPL-2.0-only": "COPYING", "GPL-2.0-or-later": "COPYING", "GPL-3.0-only": "COPYING-GPL-3.0",
                 "GPL-3.0-or-later": "COPYING-GPL-3.0"}
OWN_TEXT = ("Copyright (C) {years} Kayo Games. All rights reserved.\n\n"
            "This aircraft pack is part of Simulated Air Crash and may be used only with it.\n")
SOURCE_SKIP = (".blend1", ".blend2")


class PackError(ValueError):
    pass


def version_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _zip(path: Path, entries):
    """entries: (name in the ZIP, bytes or a file Path), written sorted with fixed timestamps."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in sorted(entries, key=lambda e: e[0]):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, content if isinstance(content, bytes) else Path(content).read_bytes())


def _copying(license_id: str, info: dict) -> bytes:
    if license_id in LICENSE_TEXTS:
        path = REPO_ROOT / LICENSE_TEXTS[license_id]
        if not path.is_file():
            raise PackError(f"{license_id} needs its text at {path.relative_to(REPO_ROOT)}")
        return path.read_bytes()
    years = sorted({change["date"][:4] for change in info.get("changes", [])}) or [version_now()[:4]]
    span = years[0] if years[0] == years[-1] else f"{years[0]}-{years[-1]}"
    return OWN_TEXT.format(years=span).encode("utf-8")


def _builder_commit():
    try:
        result = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    except OSError:
        return None


EXPORT_SCRIPT = Path(__file__).resolve().parents[1] / "blender" / "export_pack.py"


def build_from_blend(blend: Path, blender: str, info: dict, links: dict, staging: Path, version: str = None,
                     basisu=None) -> dict:
    """Export the scene in Blender (in the background, factory settings), then pack it; the scene's folder is the
    source archived for a copyleft pack."""
    blend = Path(blend).resolve()
    with tempfile.TemporaryDirectory() as work:
        content = Path(work) / "content"
        export_scene(blend, blender, content)
        return build_pack(content, info, links, staging, version, blend.parent, basisu=basisu)


def export_scene(blend: Path, blender: str, content: Path):
    """The scene's content exported by Blender in the background, with factory settings (blender/export_pack.py)."""
    result = subprocess.run([blender, "--background", str(blend), "--factory-startup", "--python-exit-code", "1",
                             "--python", str(EXPORT_SCRIPT), "--", "--out", str(content)],
                            capture_output=True, text=True)
    tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-30:])
    if result.returncode != 0 or not (Path(content) / "pack-data.json").is_file():
        raise PackError(f"the export failed:\n{tail}")


def unpack_flavors(result: dict, out: Path) -> list:
    """Each flavor ZIP of a built pack unzipped into <out>/<packId>/<flavor>/, replacing what was there: the folders
    the app's development commands load (ac.PackSpawn, ac.PackReload)."""
    import shutil
    manifest, done = result["manifest"], []
    for flavor, record in manifest["flavors"].items():
        target = Path(out) / manifest["id"] / flavor
        if target.exists():
            if any(target.iterdir()) and not (target / "pack.json").is_file():
                raise PackError(f"{target} isn't an unpacked flavor: not replacing it")
            shutil.rmtree(target)
        target.mkdir(parents=True)
        with zipfile.ZipFile(Path(result["folder"]) / record["url"]) as archive:
            archive.extractall(target)
        done.append(target)
    return done


def dev_from_blend(blend: Path, blender: str, info: dict, links: dict, out: Path, basisu=None) -> dict:
    """The development loop: the scene exported and packed in a temporary folder (no source archive, no version kept
    in staging), its flavors unzipped into <out>/<packId>/<flavor>/ for the app to reload."""
    blend = Path(blend).resolve()
    with tempfile.TemporaryDirectory() as work:
        content = Path(work) / "content"
        export_scene(blend, blender, content)
        result = build_pack(content, info, links, Path(work) / "staging", source=False, basisu=basisu)
        result["unpacked"] = unpack_flavors(result, out)
        return result


def _encode_textures(content: Path, flavors: list, modes: dict, basisu, work: Path) -> dict:
    """{flavor: {path in the ZIP: encoded file}}: each flavor's textures/<livery>/*.png as KTX2 (ktx2.py)."""
    command, encoded = None, {}
    for flavor in flavors:
        encoded[flavor] = {}
        folder = content / flavor / "textures"
        for path in sorted(folder.rglob("*.png")) if folder.is_dir() else []:
            command = command or ktx2.find_basisu(basisu)
            name = path.relative_to(content / flavor).as_posix()
            target = work / flavor / ktx2.ktx2_name(name)
            try:
                mode = ktx2.mode_for(path.name, modes.get(path.name), max(ktx2.png_size(path)))
                ktx2.encode(path, target, mode, command)
            except ktx2.Ktx2Error as error:
                raise PackError(str(error)) from None
            encoded[flavor][ktx2.ktx2_name(name)] = target
    return encoded


def build_pack(content: Path, info: dict, links: dict, staging: Path, version: str = None,
               source_dir: Path = None, source: bool = True, basisu=None) -> dict:
    """`source` False leaves out source.zip whatever the license, for a pack that is never served (acpack dev).
    `basisu`: the encoder's path (ktx2.find_basisu)."""
    with tempfile.TemporaryDirectory() as work:
        return _build_pack(Path(content), info, links, Path(staging), version, source_dir, source, basisu, Path(work))


def _build_pack(content: Path, info: dict, links: dict, staging: Path, version, source_dir, source, basisu,
                work: Path) -> dict:
    data = json.loads((content / "pack-data.json").read_text(encoding="utf-8"))
    if data.get("formatVersion") != FORMAT_VERSION:
        raise PackError(f"pack-data.json format {data.get('formatVersion')}, this builder writes {FORMAT_VERSION}")
    pack_id = require_pack_id(data.get("pack"), "pack-data.json's pack")
    flavors = [f for f in FLAVORS if f in data.get("flavors", FLAVORS)]
    if "sd" not in flavors:
        raise PackError("every pack has the sd flavor: pack-data.json's flavors lack it")
    if info.get("id") != pack_id:
        raise PackError(f"pack-info.json is for {info.get('id')}, the scene for {pack_id}")
    links = links or {"upstreams": []}

    # The license: the files the pack takes from upstreams and our own, combined, is what the scene declared.
    ids = [record.get("license", upstream["license"]) for upstream in links["upstreams"] for record in upstream["files"]]
    ids += [record["license"] for record in info.get("ownFiles", [])]
    ids += [record["license"] for record in data["files"].values()]
    try:
        license_id = licenses.combine(ids) if any(licenses.GPL_LICENSES & set(ids)) else data["license"]
    except licenses.LicenseConflict as error:
        raise PackError(str(error)) from None
    if license_id != data["license"]:
        raise PackError(f"the scene declares {data['license']}, but its files make the pack {license_id}")
    copyleft = licenses.requires_source(license_id)
    if copyleft and not info.get("source"):
        raise PackError(f"{license_id} requires pack-info.json's source link")
    if copyleft and source and source_dir is None:
        raise PackError(f"{license_id} requires the source: give the scene folder")

    # The textures as KTX2, and the files' records under their new names
    encoded = _encode_textures(content, flavors, data.get("textureModes", {}), basisu, work)
    data["files"] = {ktx2.ktx2_name(name) if name.startswith("textures/") else name: record
                     for name, record in data["files"].items()}

    version = version or version_now()
    folder = staging / "aircraft" / pack_id / version
    if folder.exists():
        raise PackError(f"{folder} exists: a version is never rewritten")
    folder.mkdir(parents=True)

    notice = render_notice(info, links, license_id, data["files"]).encode("utf-8")
    common = {"rig.bin": rig_bin(data["rig"]), "flight.bin": flight_bin(data["flight"]),
              "COPYING": _copying(license_id, info), "NOTICE.md": notice}
    for path in sorted((content / "common").rglob("*")):
        if path.is_file():
            name = path.relative_to(content / "common").as_posix()
            try:
                common[name] = ktx2.rewrite_glb(path.read_bytes()) if path.suffix == ".glb" else path
            except ktx2.Ktx2Error as error:
                raise PackError(f"{name}: {error}") from None

    copyright_lines = [f"{name}: the {name} authors" for name in (u["name"] for u in links["upstreams"])]
    copyright_lines.append("Kayo Games")
    upstream = links["upstreams"][0] if len(links["upstreams"]) == 1 else None
    manifest = {"type": "aircraft", "id": pack_id, "version": version, "formatVersion": FORMAT_VERSION,
                "license": license_id}
    if copyleft:
        manifest["source"] = info["source"]
    manifest["flavors"] = {}

    for flavor in flavors:
        entries = dict(common)
        flavor_dir = content / flavor
        if flavor_dir.is_dir():
            for path in sorted(flavor_dir.rglob("*")):
                name = path.relative_to(flavor_dir).as_posix()
                if path.is_file() and name not in encoded[flavor] and ktx2.ktx2_name(name) not in encoded[flavor]:
                    entries[name] = path
        entries.update(encoded[flavor])  # the textures as KTX2, in place of their PNGs
        files = []
        for name, value in sorted(entries.items()):
            blob = value if isinstance(value, bytes) else Path(value).read_bytes()
            record = data["files"].get(name, {})
            files.append({"path": name, "size": len(blob), "sha256": sha256_bytes(blob),
                          "license": record.get("license", license_id)})
        pack_json = {key: value for key, value in manifest.items() if key != "flavors"}
        pack_json.update({"flavor": flavor, "files": files, "copyright": copyright_lines,
                          "liveries": data["liveries"], "partGroups": data["partGroups"]})
        if upstream:
            pack_json["upstream"] = {"repo": upstream["repo"], "commit": upstream["commit"]}
        entries["pack.json"] = (json.dumps(pack_json, indent=1) + "\n").encode("utf-8")
        zip_path = folder / f"{pack_id}-{flavor}.zip"
        _zip(zip_path, entries.items())
        manifest["flavors"][flavor] = {"url": zip_path.name, "size": zip_path.stat().st_size,
                                       "sha256": sha256_file(zip_path)}

    if copyleft and source:
        source_dir = Path(source_dir)
        entries = [(f"{pack_id}/{p.relative_to(source_dir).as_posix()}", p) for p in sorted(source_dir.rglob("*"))
                   if p.is_file() and p.suffix not in SOURCE_SKIP]
        readme = [f"# Source of the {pack_id} pack, version {version}", "",
                  "The prepared Blender scene this pack was exported from, with its textures, sounds and the"
                  " upstream notices, as formats.md and blender-scene.md describe.", "",
                  "Rebuild it with the builder of https://github.com/SilaKayo/aircrashsim-packs"
                  + (f" at commit {_builder_commit()}" if _builder_commit() else "") + ":", "",
                  f"    blender --background {pack_id}/{pack_id}.blend --python builder/blender/export_pack.py"
                  " -- --out content",
                  "    python -m acpack pack --content content --info pack-info.json --links UPSTREAM-LINKS.json"
                  " --out staging", ""]
        entries.append((f"{pack_id}/SOURCE.md", "\n".join(readme).encode("utf-8")))
        entries.append((f"{pack_id}/NOTICE.md", notice))
        entries.append((f"{pack_id}/pack-info.json", (json.dumps(info, indent=2) + "\n").encode("utf-8")))
        _zip(folder / "source.zip", entries)

    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"folder": folder, "manifest": manifest, "hdSkipped": data.get("hdSkipped")}
