# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""A pack's license, from the licenses of what it holds (formats.md §6.4). The same rules as the builder's
acpack/licenses.py, kept here so the add-on stays self-contained; a test checks the two agree.

- GPL-2.0-or-later with GPL-2.0-only gives GPL-2.0-only;
- GPL-2.0-or-later with GPL-3.0-* gives GPL-3.0 (only, if anything is GPL-3.0-only);
- GPL-2.0-only with any GPL-3.0 can't be combined.

Anything under another license (CC0, CC-BY, ours, a bought model's) stays a separate work in the pack.
"""

GPL_LICENSES = {"GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later"}
OWN_LICENSE = "LicenseRef-KayoGames"


class LicenseConflict(ValueError):
    pass


def is_gpl(license_id: str) -> bool:
    return license_id in GPL_LICENSES


def combine(license_ids) -> str:
    gpl = {license_id for license_id in license_ids if license_id in GPL_LICENSES}
    if not gpl:
        return OWN_LICENSE
    has_v2_only = "GPL-2.0-only" in gpl
    has_v3 = any(license_id.startswith("GPL-3.0") for license_id in gpl)
    if has_v2_only and has_v3:
        raise LicenseConflict("GPL-2.0-only and GPL-3.0 can't share a pack")
    if has_v2_only:
        return "GPL-2.0-only"
    if "GPL-3.0-only" in gpl:
        return "GPL-3.0-only"
    if "GPL-3.0-or-later" in gpl:
        return "GPL-3.0-or-later"
    return "GPL-2.0-or-later"
