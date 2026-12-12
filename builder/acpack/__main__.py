# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Command line: python -m acpack <command> ...

  pin     --spec SPEC.json [--clone NAME=DIR ...] -o UPSTREAM-LINKS.json
  served  --root STAGING --release TAG -o SERVED.json
  notice  --info PACK-INFO.json --links UPSTREAM-LINKS.json -o NOTICE.md
  fg-fetch   --pins PINS.json --into CLONE
  fg-import  --aircraft CLONE --config IMPORT.json --pins PINS.json --out SCENE-FOLDER
             [--links UPSTREAM-LINKS.json] [--blender PATH]
  pack    --content EXPORTED --info PACK-INFO.json [--links UPSTREAM-LINKS.json] --out STAGING
          [--version V] [--source SCENE-FOLDER] [--basisu PATH]
  build   --blend SCENE.blend --blender PATH --info PACK-INFO.json [--links UPSTREAM-LINKS.json] --out STAGING
          [--version V] [--basisu PATH]
  dev     --blend SCENE.blend --blender PATH --info PACK-INFO.json [--links UPSTREAM-LINKS.json] --out UNPACKED
          [--basisu PATH]

pack, build and dev encode the textures with Basis Universal's basisu: --basisu, else ACPACK_BASISU, else the PATH.
"""

import argparse
import json
import sys
from pathlib import Path

from .notice import render_notice
from .served import build_served
from .upstream import build_upstream_links, write_json


BASISU_HELP = "Basis Universal's basisu, which encodes the textures to KTX2; default: ACPACK_BASISU, else the PATH"


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _print_pack(result):
    manifest = result["manifest"]
    sizes = ", ".join(f"{name} {flavor['size'] / 1e6:.1f} MB" for name, flavor in manifest["flavors"].items())
    print(f"{manifest['id']} {manifest['version']} ({manifest['license']}): {sizes} -> {result['folder']}")
    if result.get("hdSkipped"):
        print(f"  no hd flavor: {result['hdSkipped']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="acpack")
    commands = parser.add_subparsers(dest="command", required=True)

    pin = commands.add_parser("pin", help="write UPSTREAM-LINKS.json from a pin spec")
    pin.add_argument("--spec", required=True)
    pin.add_argument("--clone", action="append", default=[], metavar="NAME=DIR",
                     help="local clone of the upstream NAME; overrides the spec's dir")
    pin.add_argument("-o", "--output", required=True)

    served = commands.add_parser("served", help="write SERVED.json for a CDN staging folder")
    served.add_argument("--root", required=True)
    served.add_argument("--release", required=True)
    served.add_argument("-o", "--output", required=True)

    notice = commands.add_parser("notice", help="write a pack's NOTICE.md")
    notice.add_argument("--info", required=True)
    notice.add_argument("--links", required=True)
    notice.add_argument("-o", "--output", required=True)

    fg_fetch = commands.add_parser("fg-fetch", help="clone a FlightGear upstream at its pinned commit")
    fg_fetch.add_argument("--pins", required=True)
    fg_fetch.add_argument("--into", required=True)

    fg_import = commands.add_parser("fg-import", help="import a FlightGear aircraft into a prepared scene")
    fg_import.add_argument("--aircraft", required=True, help="the upstream clone, at the pinned commit")
    fg_import.add_argument("--config", required=True)
    fg_import.add_argument("--pins", required=True)
    fg_import.add_argument("--out", required=True)
    fg_import.add_argument("--links", help="where to write UPSTREAM-LINKS.json")
    fg_import.add_argument("--blender", help="blender executable; without it only the plan is written")

    pack = commands.add_parser("pack", help="the pack's ZIPs, manifest and source from exported content")
    pack.add_argument("--content", required=True, help="the folder blender/export_pack.py wrote")
    pack.add_argument("--info", required=True)
    pack.add_argument("--links", help="UPSTREAM-LINKS.json, for a pack with an upstream")
    pack.add_argument("--out", required=True, help="the CDN staging folder")
    pack.add_argument("--version", help="default: now, UTC (20261210T120000Z)")
    pack.add_argument("--source", help="the scene folder, archived as source.zip when the license requires it")
    pack.add_argument("--basisu", help=BASISU_HELP)

    build = commands.add_parser("build", help="export a scene in Blender, then pack it")
    build.add_argument("--blend", required=True)
    build.add_argument("--blender", required=True)
    build.add_argument("--info", required=True)
    build.add_argument("--links")
    build.add_argument("--out", required=True)
    build.add_argument("--version")
    build.add_argument("--basisu", help=BASISU_HELP)

    dev = commands.add_parser("dev", help="export and pack a scene, unzipped for the app's development commands")
    dev.add_argument("--blend", required=True)
    dev.add_argument("--blender", required=True)
    dev.add_argument("--info", required=True)
    dev.add_argument("--links")
    dev.add_argument("--out", required=True, help="the flavors go to <out>/<packId>/<flavor>/")
    dev.add_argument("--basisu", help=BASISU_HELP)

    args = parser.parse_args(argv)
    try:
        if args.command == "pin":
            spec = _load(args.spec)
            clones = dict(item.split("=", 1) for item in args.clone)
            for entry in spec["upstreams"]:
                entry["dir"] = clones.pop(entry["name"], entry.get("dir"))
            if clones:
                raise ValueError(f"--clone for upstreams not in the spec: {sorted(clones)}")
            write_json(build_upstream_links(spec), Path(args.output))
        elif args.command == "served":
            write_json(build_served(Path(args.root), args.release), Path(args.output))
        elif args.command == "notice":
            text = render_notice(_load(args.info), _load(args.links))
            Path(args.output).write_text(text, encoding="utf-8", newline="\n")
        elif args.command == "fg-fetch":
            from .flightgear.importer import fetch
            print(fetch(_load(args.pins), Path(args.into)))
        elif args.command == "fg-import":
            from .flightgear.importer import run_import
            report = run_import(Path(args.aircraft), _load(args.config), _load(args.pins), Path(args.out),
                                Path(args.links) if args.links else None, args.blender)
            counts = report["counts"]
            print(f"{counts['meshes']} meshes, {counts['joints']} joints, {counts['reference']} in Reference;"
                  f" {report['files']['pinned']} upstream files pinned; report: import-report.json")
        elif args.command == "pack":
            from .pack import build_pack
            result = build_pack(Path(args.content), _load(args.info), _load(args.links) if args.links else None,
                                Path(args.out), args.version, Path(args.source) if args.source else None,
                                basisu=args.basisu)
            _print_pack(result)
        elif args.command == "dev":
            from .pack import dev_from_blend
            result = dev_from_blend(Path(args.blend), args.blender, _load(args.info),
                                    _load(args.links) if args.links else None, Path(args.out), args.basisu)
            manifest = result["manifest"]
            print(f"{manifest['id']} ({manifest['license']}): "
                  + ", ".join(str(path) for path in result["unpacked"]) + "; in the app: ac.PackReload")
            if result.get("hdSkipped"):
                print(f"  no hd flavor: {result['hdSkipped']}")
        else:
            from .pack import build_from_blend
            result = build_from_blend(Path(args.blend), args.blender, _load(args.info),
                                      _load(args.links) if args.links else None, Path(args.out), args.version,
                                      args.basisu)
            _print_pack(result)
    except (ValueError, OSError) as error:
        print(f"acpack {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
