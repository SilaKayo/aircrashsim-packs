# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Tests for acpack. Run from builder/: python -m unittest discover -s tests"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from acpack import licenses
from acpack.__main__ import main
from acpack.hashing import git_blob_id, sha256_bytes
from acpack.notice import pack_license, render_notice
from acpack.served import ServedError, build_served
from acpack.upstream import PinError, build_upstream_links, file_licenses


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class UpstreamRepo:
    """A throwaway Git repository standing in for an upstream aircraft."""

    FILES = {
        "Models/plane.ac": b"AC3Db\nOBJECT world\n",
        "Models/plane.xml": b"<PropertyList>\r\n</PropertyList>\r\n",  # CRLF on purpose
        "Sounds/engine.wav": b"RIFF....WAVEfmt ",
        "Sounds/stall.wav": b"RIFF....stall",
        "Nasal/startup.nas": b"print('not taken');\n",
    }

    def __init__(self, root: Path):
        self.dir = root / "upstream"
        self.dir.mkdir()
        _git(self.dir, "init", "-q")
        _git(self.dir, "config", "core.autocrlf", "false")
        for path, data in self.FILES.items():
            target = self.dir / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        _git(self.dir, "add", "-A")
        _git(self.dir, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", "upstream")
        self.commit = _git(self.dir, "rev-parse", "HEAD")

    def spec(self, **upstream_overrides) -> dict:
        upstream = {
            "name": "plane",
            "repo": "https://example.invalid/plane",
            "dir": str(self.dir),
            "license": "GPL-2.0-or-later",
            "paths": ["Models/*", "Sounds/*.wav"],
            "files": {"Sounds/stall.wav": {"license": "LicenseRef-CC-BY", "author": "Someone",
                                           "source": "https://example.invalid/stall"}},
        }
        upstream.update(upstream_overrides)
        return {"pack": "PLANE", "upstreams": [upstream]}


class LicensesTest(unittest.TestCase):
    def test_combine(self):
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "CC0-1.0"]), "GPL-2.0-or-later")
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "GPL-2.0-only"]), "GPL-2.0-only")
        self.assertEqual(licenses.combine(["GPL-2.0-or-later", "GPL-3.0-or-later"]), "GPL-3.0-or-later")
        self.assertEqual(licenses.combine(["GPL-3.0-or-later", "GPL-3.0-only"]), "GPL-3.0-only")
        self.assertEqual(licenses.combine(["CC0-1.0", "LicenseRef-KayoGames"]), licenses.OWN_LICENSE)
        with self.assertRaises(licenses.LicenseConflict):
            licenses.combine(["GPL-2.0-only", "GPL-3.0-or-later"])

    def test_requires_source(self):
        self.assertTrue(licenses.requires_source("GPL-2.0-only"))
        self.assertTrue(licenses.requires_source("CC-BY-SA-4.0"))
        self.assertFalse(licenses.requires_source("CC-BY-4.0"))
        self.assertFalse(licenses.requires_source(licenses.OWN_LICENSE))


class UpstreamLinksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = UpstreamRepo(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_pins_selected_files_with_hashes(self):
        links = build_upstream_links(self.repo.spec())
        upstream = links["upstreams"][0]
        self.assertEqual(upstream["commit"], self.repo.commit)
        self.assertEqual(upstream["tree"], _git(self.repo.dir, "rev-parse", "HEAD^{tree}"))
        paths = [record["path"] for record in upstream["files"]]
        self.assertEqual(paths, ["Models/plane.ac", "Models/plane.xml", "Sounds/engine.wav", "Sounds/stall.wav"])
        for record in upstream["files"]:
            data = UpstreamRepo.FILES[record["path"]]
            self.assertEqual(record["sha256"], sha256_bytes(data))
            self.assertEqual(record["blob"], git_blob_id(data))
            self.assertEqual(record["blob"], _git(self.repo.dir, "rev-parse", f"HEAD:{record['path']}"))
            self.assertEqual(record["size"], len(data))

    def test_per_file_license(self):
        links = build_upstream_links(self.repo.spec())
        found = dict(file_licenses(links))
        self.assertEqual(found["Sounds/stall.wav"], "LicenseRef-CC-BY")
        self.assertEqual(found["Models/plane.ac"], "GPL-2.0-or-later")
        stall = next(r for r in links["upstreams"][0]["files"] if r["path"] == "Sounds/stall.wav")
        self.assertEqual(stall["author"], "Someone")

    def test_unmatched_pattern_is_refused(self):
        with self.assertRaises(PinError):
            build_upstream_links(self.repo.spec(paths=["Missing/*"]))

    def test_info_for_unknown_path_is_refused(self):
        with self.assertRaises(PinError):
            build_upstream_links(self.repo.spec(files={"Sounds/nope.wav": {"license": "CC0-1.0"}}))


class ServedTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _put(self, relative: str, data: bytes):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_lists_every_file(self):
        self._put("aircraft/C172P/v1/manifest.json", b"{}")
        self._put("aircraft/C172P/v1/C172P-pc.zip", b"zip")
        served = build_served(self.root, "index-1")
        self.assertEqual(served["release"], "index-1")
        self.assertEqual(len(served["files"]), 2)
        zip_record = next(r for r in served["files"] if r["path"].endswith(".zip"))
        self.assertEqual(zip_record["pack"], "C172P")
        self.assertEqual(zip_record["version"], "v1")
        self.assertEqual(zip_record["sha256"], sha256_bytes(b"zip"))

    def test_stray_file_is_refused(self):
        self._put("aircraft/C172P/v1/C172P-pc.zip", b"zip")
        self._put("notes.txt", b"stray")
        with self.assertRaises(ServedError):
            build_served(self.root, "index-1")


class NoticeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.links = build_upstream_links(UpstreamRepo(Path(self.temp.name)).spec())
        self.info = {
            "id": "PLANE",
            "title": "Test Plane",
            "authors": {"plane": ["Ada", "Grace"]},
            "changes": [{"date": "2026-12-10", "change": "Converted to our formats"}],
            "ownFiles": [{"path": "sounds/flaps.wav", "license": "LicenseRef-KayoGames"}],
            "source": "https://example.invalid/release",
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_notice_content(self):
        text = render_notice(self.info, self.links)
        self.assertIn("**GPL-2.0-or-later**", text)
        self.assertIn("Kayo Games", text)
        self.assertIn("Authors: Ada, Grace", text)
        self.assertIn("Modifications Copyright (C) 2026 Kayo Games.", text)
        self.assertIn("- 2026-12-10: Converted to our formats", text)
        self.assertIn("`Sounds/stall.wav`, LicenseRef-CC-BY, by Someone", text)
        self.assertIn("`sounds/flaps.wav`, LicenseRef-KayoGames, by Kayo Games", text)
        self.assertIn("<https://example.invalid/release>", text)

    def test_gpl_pack_without_source_is_refused(self):
        del self.info["source"]
        with self.assertRaises(ValueError):
            render_notice(self.info, self.links)

    def test_changes_are_required(self):
        self.info["changes"] = []
        with self.assertRaises(ValueError):
            render_notice(self.info, self.links)

    def test_pack_license_includes_own_files(self):
        self.assertEqual(pack_license(self.info, self.links), "GPL-2.0-or-later")


class CommandLineTest(unittest.TestCase):
    def test_pin_and_notice(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = UpstreamRepo(root)
            spec = root / "spec.json"
            spec.write_text(json.dumps(repo.spec(dir=None)), encoding="utf-8")
            links = root / "UPSTREAM-LINKS.json"
            self.assertEqual(main(["pin", "--spec", str(spec), "-o", str(links)]), 1)  # no clone given
            self.assertEqual(main(["pin", "--spec", str(spec), "--clone", f"plane={repo.dir}", "-o", str(links)]), 0)
            self.assertEqual(json.loads(links.read_text(encoding="utf-8"))["upstreams"][0]["commit"], repo.commit)
            info = root / "info.json"
            info.write_text(json.dumps({"id": "PLANE", "title": "Test Plane", "source": "https://example.invalid",
                                        "changes": [{"date": "2026-12-10", "change": "Converted"}]}),
                            encoding="utf-8")
            notice = root / "NOTICE.md"
            self.assertEqual(main(["notice", "--info", str(info), "--links", str(links), "-o", str(notice)]), 0)
            self.assertIn("Test Plane", notice.read_text(encoding="utf-8"))

    def test_errors_return_one(self):
        with tempfile.TemporaryDirectory() as temp:
            spec = Path(temp) / "spec.json"
            spec.write_text(json.dumps({"pack": "X", "upstreams": [
                {"name": "x", "repo": "r", "dir": temp, "license": "GPL-2.0-or-later", "paths": ["*"]}]}),
                encoding="utf-8")
            self.assertEqual(main(["pin", "--spec", str(spec), "-o", str(Path(temp) / "out.json")]), 1)


if __name__ == "__main__":
    unittest.main()
