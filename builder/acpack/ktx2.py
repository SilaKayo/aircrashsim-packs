# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""The pack's textures as KTX2 (formats.md §3.1): each PNG the export wrote encoded with Basis Universal's basisu
tool, and the GLBs pointed at the .ktx2 files through KHR_texture_basisu.

A texture's role comes from its file name (`<Set>_BaseColor`, `<Set>_Normal`, any other map such as `<Set>_ORM`):

    role        mode     colour space   basisu
    BaseColor   ETC1S    sRGB           -etc1s -mipmap
    Normal      UASTC    linear         -uastc -normal_map -mipmap -mip_renorm
    other       ETC1S    linear         -etc1s -linear -mipmap

A texture set can ask for UASTC for all its maps (pack-data.json's textureModes, from the set's `basis`), for sharp
detail ETC1S would blur, such as instrument faces and panels seen up close. A texture larger than ETC1S_MAX_PX on a
side is UASTC whatever its role or set: basisu's ETC1S goes wrong on large textures (a flat colour shifted at 8192).
UASTC is written with Zstandard supercompression, ETC1S with BasisLZ, as KHR_texture_basisu allows.

basisu is found as `--basisu`, the ACPACK_BASISU environment variable, or on the PATH.
"""

import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

MODES = ("etc1s", "uastc")
ETC1S_MAX_PX = 2048
EXTENSION = "KHR_texture_basisu"
GLB_MAGIC, GLB_JSON, GLB_VERSION = 0x46546C67, 0x4E4F534A, 2


class Ktx2Error(ValueError):
    pass


def role(name: str) -> str:
    stem = Path(name).stem
    return "BaseColor" if stem.endswith("_BaseColor") else "Normal" if stem.endswith("_Normal") else "other"


def mode_for(name: str, override: str = None, largest_px: int = 0) -> str:
    """The texture's mode: UASTC above ETC1S_MAX_PX on a side, else the set's override, else its role's (UASTC for
    normal maps, ETC1S for the others)."""
    if override is not None and override not in MODES:
        raise Ktx2Error(f"{name}: mode {override!r} is not one of {', '.join(MODES)}")
    if largest_px > ETC1S_MAX_PX:
        return "uastc"
    if override is not None:
        return override
    return "uastc" if role(name) == "Normal" else "etc1s"


def png_size(path: Path) -> tuple:
    """(width, height) from a PNG's header"""
    with open(path, "rb") as png:
        head = png.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise Ktx2Error(f"{Path(path).name} isn't a PNG")
    return struct.unpack(">II", head[16:24])


def basisu_args(name: str, mode: str) -> list:
    """basisu's options for the texture: its mode, colour space and mips."""
    args = ["-ktx2", "-mipmap", f"-{mode}"]
    kind = role(name)
    if kind == "Normal":
        args += ["-normal_map", "-mip_renorm"]
    elif kind != "BaseColor":
        args.append("-linear")
    return args


def find_basisu(explicit=None) -> list:
    """The basisu command, as a list (a test passes an interpreter and a script)."""
    if isinstance(explicit, (list, tuple)):
        return list(explicit)
    path = explicit or os.environ.get("ACPACK_BASISU") or shutil.which("basisu")
    if not path or not Path(path).is_file():
        raise Ktx2Error("basisu not found: build it from https://github.com/BinomialLLC/basis_universal (v2.50) and"
                        " give --basisu PATH, set ACPACK_BASISU, or put it on the PATH")
    return [str(path)]


def encode(source: Path, target: Path, mode: str, basisu: list):
    """source (a PNG) written to target as KTX2, with every mip."""
    target.parent.mkdir(parents=True, exist_ok=True)
    command = basisu + basisu_args(source.name, mode) + [str(source), "-output_file", str(target)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not target.is_file():
        tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-10:])
        raise Ktx2Error(f"basisu failed on {source.name}:\n{tail}")


def ktx2_name(name: str) -> str:
    """textures/<livery>/X.png -> textures/<livery>/X.ktx2; other names unchanged."""
    return name[:-4] + ".ktx2" if name.lower().endswith(".png") else name


def _chunks(data: bytes):
    if len(data) < 20:
        raise Ktx2Error("not a glTF 2.0 binary")
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC or version != GLB_VERSION or length != len(data):
        raise Ktx2Error("not a glTF 2.0 binary")
    offset, chunks = 12, []
    while offset < length:
        size, kind = struct.unpack_from("<II", data, offset)
        chunks.append([kind, data[offset + 8:offset + 8 + size]])
        offset += 8 + size
    if not chunks or chunks[0][0] != GLB_JSON:
        raise Ktx2Error("the GLB's first chunk is not its JSON")
    return chunks


def rewrite_glb(data: bytes) -> bytes:
    """A GLB whose PNG images, referenced by URI, point at their .ktx2 files: each image's URI and MIME type
    changed, each texture's source moved into KHR_texture_basisu (required: there is no PNG to fall back to)."""
    chunks = _chunks(data)
    gltf = json.loads(chunks[0][1].decode("utf-8"))
    changed = set()
    for index, image in enumerate(gltf.get("images", [])):
        uri = image.get("uri")
        if uri and uri.lower().endswith(".png"):
            image["uri"] = ktx2_name(uri)
            image["mimeType"] = "image/ktx2"
            changed.add(index)
    if not changed:
        return data
    for texture in gltf.get("textures", []):
        if texture.get("source") in changed:
            texture.setdefault("extensions", {})[EXTENSION] = {"source": texture.pop("source")}
    for key in ("extensionsUsed", "extensionsRequired"):
        names = gltf.setdefault(key, [])
        if EXTENSION not in names:
            names.append(EXTENSION)
    text = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    chunks[0][1] = text + b" " * (-len(text) % 4)  # the JSON chunk padded with spaces to 4 bytes
    body = b"".join(struct.pack("<II", len(content), kind) + content for kind, content in chunks)
    return struct.pack("<III", GLB_MAGIC, GLB_VERSION, 12 + len(body)) + body
