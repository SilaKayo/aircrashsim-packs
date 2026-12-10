# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""License of a whole pack, from the licenses of its files.

Every file keeps its own license. A pack's license is the license its GPL files can share as one work:

- GPL-2.0-or-later with GPL-2.0-only gives GPL-2.0-only;
- GPL-2.0-or-later with GPL-3.0-* gives GPL-3.0 (only, if any file is GPL-3.0-only);
- GPL-2.0-only with any GPL-3.0 file can't be combined, and is refused.

Files under other licenses (CC0, CC-BY, our own) are separate works aggregated in the pack: they don't change its license,
but they are listed and credited one by one.
"""

GPL_LICENSES = {"GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later"}
OWN_LICENSE = "LicenseRef-KayoGames"
# Licenses whose source must be published with the pack.
COPYLEFT_PREFIXES = ("GPL-", "LGPL-", "CC-BY-SA-")


class LicenseConflict(ValueError):
    pass


def requires_source(license_id: str) -> bool:
    return license_id.startswith(COPYLEFT_PREFIXES)


def combine(license_ids) -> str:
    """The pack license for these file licenses. Without any GPL file the pack is ours (LicenseRef-KayoGames)."""
    gpl = {license_id for license_id in license_ids if license_id in GPL_LICENSES}
    if not gpl:
        return OWN_LICENSE

    has_v2_only = "GPL-2.0-only" in gpl
    has_v3 = any(license_id.startswith("GPL-3.0") for license_id in gpl)
    if has_v2_only and has_v3:
        raise LicenseConflict("GPL-2.0-only and GPL-3.0 files can't share a pack")
    if has_v2_only:
        return "GPL-2.0-only"
    if "GPL-3.0-only" in gpl:
        return "GPL-3.0-only"
    if "GPL-3.0-or-later" in gpl:
        return "GPL-3.0-or-later"
    return "GPL-2.0-or-later"
