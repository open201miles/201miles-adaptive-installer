# -*- coding: utf-8 -*-
"""Windows Store Readiness Checker for Open-Ocean Desktop App (Task #2497).

Verifies 15 concrete MSIX packaging, Windows App Certification Kit (WACK),
Desktop-Harness (Tauri-2 / GUI subsystem / no legacy Astro copy), and Partner Center
Store listing checks, while enforcing the non-negotiable governance gate:
actual Microsoft Partner Center submission ALWAYS requires explicit user approval
(`submission_requires_user_approval=True`, `auto_submit_allowed=False`).
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from tools import desktop_msix
from tools.desktop_backend import DesktopRuntimeError

REQUIRED_MSIX_FIELDS = (
    "identity_name",
    "publisher",
    "publisher_display_name",
    "version",
    "processor_architecture",
    "executable",
)

REQUIRED_LISTING_FIELDS = (
    "display_name",
    "short_description",
    "privacy_policy_url",
    "support_contact_url",
    "age_rating_questionnaire_completed",
    "partner_center_identity_confirmed",
    "screenshots",
)

STORE_READINESS_CHECK_IDS: tuple[str, ...] = (
    "identity_name_present",
    "publisher_cn_format",
    "version_four_part_numeric",
    "architecture_valid",
    "executable_exe_present",
    "windows_desktop_target_family",
    "run_full_trust_capability",
    "windows_subsystem_gui",
    "no_embedded_legacy_astro",
    "display_name_present",
    "short_description_present",
    "privacy_policy_https",
    "age_rating_completed",
    "screenshots_present",
    "submission_user_gate_enforced",
)

DEFAULT_APPX_MANIFEST_PATH = (
    Path(__file__).resolve().parents[1] / "packaging" / "windows-store" / "AppxManifest.xml"
)
DEFAULT_STORE_LISTING_PATH = (
    Path(__file__).resolve().parents[1] / "packaging" / "windows-store" / "store-listing.json"
)


def parse_appx_manifest_xml(manifest_path: str | Path | None = None) -> dict[str, Any]:
    """Parse an AppxManifest.xml file into the normalized MSIX dictionary."""
    path = Path(manifest_path) if manifest_path is not None else DEFAULT_APPX_MANIFEST_PATH
    tree = ET.parse(path)
    root = tree.getroot()
    ns = {
        "f": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
        "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
        "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
    }
    identity = root.find("f:Identity", ns)
    app = root.find("f:Applications/f:Application", ns)
    tdf = root.find("f:Dependencies/f:TargetDeviceFamily", ns)
    rescap = root.find("f:Capabilities/rescap:Capability", ns)
    return {
        "publisher_display_name": root.findtext("f:Properties/f:PublisherDisplayName", "", ns),
        "identity_name": identity.attrib.get("Name", "") if identity is not None else "",
        "publisher": identity.attrib.get("Publisher", "") if identity is not None else "",
        "version": identity.attrib.get("Version", "") if identity is not None else "",
        "processor_architecture": (
            identity.attrib.get("ProcessorArchitecture", "") if identity is not None else ""
        ),
        "executable": app.attrib.get("Executable", "") if app is not None else "",
        "entry_point": app.attrib.get("EntryPoint", "") if app is not None else "",
        "target_device_family": tdf.attrib.get("Name", "") if tdf is not None else "",
        "run_full_trust": (
            rescap is not None and rescap.attrib.get("Name") == "runFullTrust"
        ),
    }


def load_default_store_bundle() -> tuple[dict[str, Any], dict[str, Any]]:
    """Load the repository's AppxManifest.xml and store-listing.json with the texts of the default language."""
    msix = parse_appx_manifest_xml(DEFAULT_APPX_MANIFEST_PATH)
    listing = json.loads(DEFAULT_STORE_LISTING_PATH.read_text(encoding="utf-8"))
    return msix, {**listing, **listing["listings"][listing["default_language"]]}


def _assigned(value: object) -> bool:
    """Reject the template, fixture names and unset identity fields even with a complete listing."""
    if not isinstance(value, str) or not value.strip():
        return False
    return not re.search(r"placeholder|fixture|platzhalter|[<>\[\]{}]|^(?:tbd|todo|unknown|null|none)$",
                         value.strip(), re.IGNORECASE)


def _https(value: object) -> bool:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.username is not None or parts.port == 0:
            return False
        labels = host.encode("idna").decode("ascii").split(".")
    except (ValueError, UnicodeError):
        return False
    return (len(labels) >= 2 and not parts.netloc.endswith(":")
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I) for label in labels))


def _store_version(value: object) -> bool:
    """Use exactly the version accepted when the MSIX package is built."""
    if not isinstance(value, str):
        return False
    try:
        desktop_msix.store_version(value)
    except DesktopRuntimeError:
        return False
    return True


# Windows reserves device names even with an extension, including the three
# superscript digits. Validate on every build host without touching the files.
# https://learn.microsoft.com/windows/win32/fileio/naming-a-file
_WINDOWS_DEVICES = frozenset({
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³"),
})


def _windows_component(part: str) -> bool:
    return (
        bool(part) and not part.endswith((" ", "."))
        and not re.search(r'[<>:"|?*\x00-\x1f\ud800-\udfff]', part)
        and len(part.encode("utf-16-le")) <= 2 * 255
        and part.split(".", 1)[0].rstrip(" ").upper() not in _WINDOWS_DEVICES
    )


def _desktop_executable(value: object) -> bool:
    """Check the manifest's relative path and 256 character limit."""
    if not isinstance(value, str) or not value.lower().endswith(".exe") or len(value) > 256:
        return False
    parts = value.replace("\\", "/").split("/")
    return (
        bool(parts[-1][:-4].strip(" ."))
        and all(part == part.strip() and _windows_component(part) for part in parts)
    )


def _desktop_screenshots(value: object) -> bool:
    """Check 1 to 10 PNG references. The images themselves still need review."""
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 10:
        return False
    for item in value:
        if not isinstance(item, str) or not item.lower().endswith(".png"):
            return False
        # The listing may reference a local file outside the package.
        path = re.sub(r"^[A-Za-z]:/", "", item.replace("\\", "/"))
        parts = path.lstrip("/").split("/")
        if not parts[-1][:-4].strip().strip(".") or not _windows_component(parts[-1]):
            return False
        if not all(part in {".", ".."} or _windows_component(part) for part in parts[:-1]):
            return False
    return True


def evaluate_windows_store_readiness(
    msix_manifest: Mapping[str, Any],
    listing_metadata: Mapping[str, Any],
    *,
    wack_passed: bool = False,
    authenticode_signed: bool = False,
) -> dict[str, Any]:
    """Evaluate all 15 MSIX, Desktop-Harness, WACK, signing, and Store listing checks (#2497)."""
    missing_msix = [
        field for field in REQUIRED_MSIX_FIELDS
        if not isinstance(msix_manifest.get(field), str) or not msix_manifest[field].strip()
    ]
    identity_name = str(msix_manifest.get("identity_name") or "").strip()
    publisher = str(msix_manifest.get("publisher") or "").strip()
    arch = str(msix_manifest.get("processor_architecture") or "").strip().lower()

    arch_valid = arch in desktop_msix.ARCHITECTURES
    name_ok = _assigned(msix_manifest.get("identity_name")) and bool(re.fullmatch(r"[A-Za-z0-9.-]{3,50}", identity_name))
    publisher_cn = (publisher.startswith("CN=") and _assigned(publisher)
                    and _assigned(publisher[3:].split(",", 1)[0].strip().strip('"')))
    publisher_display_ok = _assigned(msix_manifest.get("publisher_display_name"))
    identity_valid = name_ok and publisher_cn and publisher_display_ok
    version_4part = _store_version(msix_manifest.get("version"))
    exe_valid = _desktop_executable(msix_manifest.get("executable"))
    target_family_ok = msix_manifest.get("target_device_family") == "Windows.Desktop"
    run_full_trust_ok = msix_manifest.get("run_full_trust") is True
    subsystem = listing_metadata.get("windows_subsystem")
    subsystem_gui_ok = isinstance(subsystem, str) and subsystem.upper() == "GUI"
    no_legacy_astro_ok = listing_metadata.get("embeds_legacy_astro_copy") is False

    missing_listing = []
    for field in REQUIRED_LISTING_FIELDS:
        val = listing_metadata.get(field)
        if field in ("age_rating_questionnaire_completed", "partner_center_identity_confirmed"):
            if val is not True:
                missing_listing.append(field)
        elif field == "screenshots":
            if not _desktop_screenshots(val):
                missing_listing.append(field)
        elif not isinstance(val, str) or not val.strip():
            missing_listing.append(field)

    privacy_https = _https(listing_metadata.get("privacy_policy_url"))
    support_https = _https(listing_metadata.get("support_contact_url"))

    checks: dict[str, bool] = {
        "identity_name_present": name_ok,
        "publisher_cn_format": publisher_cn,
        "version_four_part_numeric": version_4part,
        "architecture_valid": arch_valid,
        "executable_exe_present": exe_valid,
        "windows_desktop_target_family": target_family_ok,
        "run_full_trust_capability": run_full_trust_ok,
        "windows_subsystem_gui": subsystem_gui_ok,
        "no_embedded_legacy_astro": no_legacy_astro_ok,
        "display_name_present": "display_name" not in missing_listing,
        "short_description_present": "short_description" not in missing_listing,
        "privacy_policy_https": privacy_https,
        "age_rating_completed": listing_metadata.get("age_rating_questionnaire_completed") is True,
        "screenshots_present": "screenshots" not in missing_listing,
        "submission_user_gate_enforced": True,
    }

    msix_ready = (
        len(missing_msix) == 0
        and arch_valid
        and identity_valid
        and version_4part
        and exe_valid
        and target_family_ok
        and run_full_trust_ok
    )
    listing_ready = (
        len(missing_listing) == 0
        and privacy_https
        and support_https
        and subsystem_gui_ok
        and no_legacy_astro_ok
    )
    passed_checks = sum(1 for v in checks.values() if v)
    # Keep the original 15 stable check IDs. List every additional prerequisite
    # explicitly so a 15/15 count never obscures a missing review requirement.
    review_blockers = [key for key, passed in checks.items() if not passed]
    for key, passed in (
        ("publisher_display_name", publisher_display_ok),
        ("support_contact_https", support_https),
        ("partner_center_identity_confirmed", listing_metadata.get("partner_center_identity_confirmed") is True),
        ("wack_passed", wack_passed is True),
    ):
        if not passed:
            review_blockers.append(key)
    # The Store signs the package itself, so a missing signature is reported but does not block.
    package_ready_for_review = bool(msix_ready and listing_ready and wack_passed is True)

    return {
        "schema": "open-ocean.windows-store-readiness.v1",
        "check_count": len(STORE_READINESS_CHECK_IDS),
        "passed_check_count": passed_checks,
        "checks": checks,
        "msix_ready": msix_ready,
        "identity_valid": identity_valid,
        "support_contact_https": support_https,
        "missing_msix_fields": missing_msix,
        "architecture_valid": arch_valid,
        "wack_passed": wack_passed is True,
        "authenticode_signed": authenticode_signed is True,
        "review_blockers": review_blockers,
        "listing_ready": listing_ready,
        "missing_listing_fields": missing_listing,
        "privacy_policy_https": privacy_https,
        "package_ready_for_review": package_ready_for_review,
        "submission_requires_user_approval": True,
        "auto_submit_allowed": False,
    }
