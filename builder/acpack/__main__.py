# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Command line: python -m acpack <command> ...

  pin     --spec SPEC.json [--clone NAME=DIR ...] -o UPSTREAM-LINKS.json
  served  --root STAGING --release TAG -o SERVED.json
  notice  --info PACK-INFO.json --links UPSTREAM-LINKS.json -o NOTICE.md
"""

import argparse
import json
import sys
from pathlib import Path

from .notice import render_notice
from .served import build_served
from .upstream import build_upstream_links, write_json


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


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
        else:
            text = render_notice(_load(args.info), _load(args.links))
            Path(args.output).write_text(text, encoding="utf-8", newline="\n")
    except (ValueError, OSError) as error:
        print(f"acpack {args.command}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
