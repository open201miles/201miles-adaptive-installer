# -*- coding: utf-8 -*-
"""Tests for Windows Store Readiness Checker (Task #2497 — 15/15 Checks + AppxManifest.xml)."""
import json
import re

import pytest

from tools.store_readiness import (
    DEFAULT_APPX_MANIFEST_PATH,
    DEFAULT_STORE_LISTING_PATH,
    STORE_READINESS_CHECK_IDS,
    evaluate_windows_store_readiness,
    load_default_store_bundle,
)


def _valid_msix(**overrides):
    base = {
        "identity_name": "Sample.MileDesktop",
        "publisher": "CN=Sample",
        "publisher_display_name": "Sample",
        "version": "1.0.0.0",
        "processor_architecture": "x64",
        "executable": "open-ocean-desktop.exe",
        "target_device_family": "Windows.Desktop",
        "run_full_trust": True,
    }
    base.update(overrides)
    return base


def _valid_listing(**overrides):
    base = {
        "display_name": "mile201",
        "windows_subsystem": "GUI",
        "embeds_legacy_astro_copy": False,
        "short_description": "Persönlicher KI-Assistent",
        "privacy_policy_url": "https://example.org/privacy",
        "support_contact_url": "https://example.org/support",
        "age_rating_questionnaire_completed": True,
        "partner_center_identity_confirmed": True,
        "screenshots": ["assets/store/living-board.png", "assets/store/running-board.png"],
    }
    base.update(overrides)
    return base


def test_windows_store_readiness_complete_and_user_gated():
    res = evaluate_windows_store_readiness(
        _valid_msix(),
        _valid_listing(),
        wack_passed=True,
    )
    assert res["check_count"] == 15
    assert res["passed_check_count"] == 15
    assert tuple(res["checks"].keys()) == STORE_READINESS_CHECK_IDS
    assert all(res["checks"].values())
    assert res["msix_ready"] is True
    assert res["listing_ready"] is True
    assert res["wack_passed"] is True
    assert res["authenticode_signed"] is False  # the Store signs the package
    assert res["package_ready_for_review"] is True
    assert res["submission_requires_user_approval"] is True
    assert res["auto_submit_allowed"] is False


@pytest.mark.parametrize("screenshots", [
    None, [], "one.png", [None], [""], ["  "], [123], [".png"], ["\u00a0.png"], [r"assets\.png"],
    ["one.jpg"], ["ok.png", "bad.txt"], ["bad\x00name.png"], [f"{i}.png" for i in range(11)],
])
def test_invalid_screenshot_metadata_blocks_review(screenshots):
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(screenshots=screenshots), wack_passed=True)
    assert report["checks"]["screenshots_present"] is False
    assert report["missing_listing_fields"] == ["screenshots"]
    assert report["passed_check_count"] == 14
    assert not report["listing_ready"] and not report["package_ready_for_review"]


@pytest.mark.parametrize("screenshots", [
    (r"assets\First view.PNG",), [f"assets/view-{i}.png" for i in range(10)],
])
def test_desktop_screenshot_metadata_limits_without_opening_images(screenshots):
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(screenshots=screenshots), wack_passed=True)
    assert report["checks"]["screenshots_present"] is True
    assert report["missing_listing_fields"] == []
    assert report["check_count"] == report["passed_check_count"] == 15
    assert report["listing_ready"] and report["package_ready_for_review"]
    assert report["submission_requires_user_approval"] and not report["auto_submit_allowed"]


@pytest.mark.parametrize("field", ["display_name", "short_description"])
@pytest.mark.parametrize("value", [None, "", " \t", 42, True, ["title"], {"value": "title"}])
def test_listing_text_must_be_a_nonblank_string(field, value):
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(**{field: value}), wack_passed=True)
    assert report["checks"][field + "_present"] is False
    assert report["missing_listing_fields"] == [field]
    assert not report["listing_ready"] and not report["package_ready_for_review"]


def test_store_draft_explains_manual_handoffs_and_actual_menu_labels():
    _, listing = load_default_store_bundle()
    notes = "\n".join(listing["certification_notes"])
    german = " ".join(listing["listings"]["de-DE"]["description"])
    for label in ("Choose model", "Modell auswählen", "Use model", "Modell übernehmen", "Report response", "Antwort melden"):
        assert label in notes
    assert "There is no password, code or console." in notes
    assert "All data stays" not in notes
    assert "cloud" in notes.lower()
    assert "Antwort melden" in german and "kopier" in german.lower()
    assert "E-Mail" in german and "Cloud" in german


def test_checked_in_store_files_name_exactly_what_is_still_missing():
    assert DEFAULT_APPX_MANIFEST_PATH.is_file()
    assert DEFAULT_STORE_LISTING_PATH.is_file()
    msix, listing = load_default_store_bundle()
    res = evaluate_windows_store_readiness(
        msix,
        listing,
        wack_passed=True,
    )
    assert res["msix_ready"] is True
    assert res["identity_valid"] is True
    assert res["missing_listing_fields"] == ["age_rating_questionnaire_completed", "screenshots"]
    assert res["package_ready_for_review"] is False


def test_store_texts_cover_the_package_languages_and_follow_the_store_rules():
    listing = json.loads(DEFAULT_STORE_LISTING_PATH.read_text(encoding="utf-8"))
    manifest = DEFAULT_APPX_MANIFEST_PATH.read_text(encoding="utf-8")
    languages = re.findall(r'<Resource Language="([^"]+)"', manifest)
    assert sorted(languages) == sorted(listing["listings"]) and languages[0] == listing["default_language"]
    assert listing["live_generative_ai"] is True and listing["restricted_capabilities"]["runFullTrust"]
    for text in listing["listings"].values():
        # 10.2.4: the description starts with the software the app depends on.
        assert "Ollama" in text["description"][0] and "LM Studio" in text["description"][0]
        assert any("KI-Modell" in part or "AI model" in part for part in text["description"][1:])  # 11.16
        assert len("\n\n".join(text["description"])) <= 10_000
        assert len(text["features"]) <= 20 and all(len(item) <= 200 for item in text["features"])
        assert len(text["search_terms"]) <= 7 and all(len(item) <= 40 for item in text["search_terms"])
    assert "ellmos" not in (json.dumps(listing) + manifest).lower()


def test_windows_store_readiness_detects_missing_fields_and_unverified_wack():
    res = evaluate_windows_store_readiness(
        _valid_msix(publisher=""),
        _valid_listing(privacy_policy_url="http://insecure.example/privacy", screenshots=[]),
        wack_passed=False,
        authenticode_signed=False,
    )
    assert res["msix_ready"] is False
    assert "publisher" in res["missing_msix_fields"]
    assert res["checks"]["publisher_cn_format"] is False
    assert res["listing_ready"] is False
    assert "screenshots" in res["missing_listing_fields"]
    assert res["privacy_policy_https"] is False
    assert res["package_ready_for_review"] is False
    assert res["submission_requires_user_approval"] is True


@pytest.mark.parametrize("changes", [
    {"identity_name": "PartnerCenter.Placeholder"}, {"identity_name": "OPEN201.UpdateFixture"},
    {"identity_name": ""}, {"publisher": "CN=PartnerCenterPlaceholder"}, {"publisher": "CN= "},
    {"publisher": "CN=OPEN201 Update Fixture"}, {"publisher_display_name": "PartnerCenterPlaceholder"},
    {"publisher_display_name": None},
])
def test_unassigned_identity_blocks_even_with_complete_listing(changes):
    report = evaluate_windows_store_readiness(_valid_msix(**changes), _valid_listing(), wack_passed=True)
    assert not report["msix_ready"] and not report["package_ready_for_review"]


@pytest.mark.parametrize("field", ["privacy_policy_url", "support_contact_url"])
@pytest.mark.parametrize("invalid", [
    None, "", "http://example.org", "https://", "https:///empty", "https://user@example.org",
    "https://example.org:bad", "https://bad host.example", "https://example.org\\@another.org",
])
def test_both_links_require_well_formed_https(field, invalid):
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(**{field: invalid}), wack_passed=True)
    assert not report["listing_ready"] and not report["package_ready_for_review"]


def test_template_cannot_pass_by_confirming_the_listing_and_wack():
    manifest = _valid_msix(identity_name="PartnerCenter.Placeholder", publisher="CN=PartnerCenterPlaceholder",
                           publisher_display_name="PartnerCenterPlaceholder")
    assert not evaluate_windows_store_readiness(manifest, _valid_listing(), wack_passed=True)["package_ready_for_review"]
    for field in ("identity_name", "publisher", "publisher_display_name"):
        actual = _valid_msix()
        del actual[field]
        result = evaluate_windows_store_readiness(actual, _valid_listing(), wack_passed=True)
        assert field in result["missing_msix_fields"] and not result["package_ready_for_review"]
    for flag in (None, False, "true"):
        listing = _valid_listing(partner_center_identity_confirmed=flag)
        assert not evaluate_windows_store_readiness(_valid_msix(), listing, wack_passed=True)["package_ready_for_review"]
    assert not evaluate_windows_store_readiness(_valid_msix(), _valid_listing(), wack_passed="false")["package_ready_for_review"]


@pytest.mark.parametrize("version", [
    "0.1.0.0", "1.0.0.1", "90000.0.0.0", "1.65536.0.0", "1.0.65536.0", "2.00.4.0", "１.0.0.0",
    "1.0.0.0 ", "2." + "9" * 5000 + ".0.0",
])
def test_preflight_rejects_versions_the_msix_builder_cannot_use(version):
    report = evaluate_windows_store_readiness(_valid_msix(version=version), _valid_listing(), wack_passed=True)
    assert report["checks"]["version_four_part_numeric"] is False
    assert not report["msix_ready"] and not report["package_ready_for_review"]


@pytest.mark.parametrize(("changes", "check"), [
    ({"run_full_trust": "false"}, "run_full_trust_capability"),
    ({"run_full_trust": "true"}, "run_full_trust_capability"),
    ({"run_full_trust": 1}, "run_full_trust_capability"),
    ({"target_device_family": ""}, "windows_desktop_target_family"),
    ({"target_device_family": None}, "windows_desktop_target_family"),
    ({"processor_architecture": "neutral"}, "architecture_valid"),
    ({"executable": ".exe"}, "executable_exe_present"),
    ({"executable": r"Bin\.exe"}, "executable_exe_present"),
    ({"executable": "Bin/.exe"}, "executable_exe_present"),
    ({"executable": r"C:\temp\app.exe"}, "executable_exe_present"),
    ({"executable": "../app.exe"}, "executable_exe_present"),
    ({"executable": " app.exe "}, "executable_exe_present"),
])
def test_preflight_requires_usable_desktop_manifest_values(changes, check):
    report = evaluate_windows_store_readiness(_valid_msix(**changes), _valid_listing(), wack_passed=True)
    assert report["checks"][check] is False
    assert not report["msix_ready"] and not report["package_ready_for_review"]


@pytest.mark.parametrize(("changes", "check"), [
    ({"windows_subsystem": ""}, "windows_subsystem_gui"),
    ({"windows_subsystem": None}, "windows_subsystem_gui"),
    ({"embeds_legacy_astro_copy": None}, "no_embedded_legacy_astro"),
    ({"embeds_legacy_astro_copy": 0}, "no_embedded_legacy_astro"),
])
def test_explicit_invalid_desktop_settings_are_not_defaults(changes, check):
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(**changes), wack_passed=True)
    assert report["checks"][check] is False
    assert not report["listing_ready"] and not report["package_ready_for_review"]


@pytest.mark.parametrize("arch", ["x64", "arm64", "x86"])
def test_accept_upper_bound_and_desktop_package_architectures(arch):
    report = evaluate_windows_store_readiness(
        _valid_msix(version="65535.65535.65535.0", processor_architecture=arch,
                    executable=r"Bin\Mile201.EXE", target_device_family="Windows.Desktop", run_full_trust=True),
        _valid_listing(windows_subsystem="GUI", embeds_legacy_astro_copy=False),
        wack_passed=True,
    )
    assert report["passed_check_count"] == 15
    assert report["package_ready_for_review"] and not report["auto_submit_allowed"]


@pytest.mark.parametrize(("field", "check"), [
    ("target_device_family", "windows_desktop_target_family"),
    ("run_full_trust", "run_full_trust_capability"),
    ("windows_subsystem", "windows_subsystem_gui"),
    ("embeds_legacy_astro_copy", "no_embedded_legacy_astro"),
])
def test_preflight_requires_explicit_desktop_evidence(field, check):
    msix, listing = _valid_msix(), _valid_listing()
    del (msix if field in msix else listing)[field]
    report = evaluate_windows_store_readiness(msix, listing, wack_passed=True)
    assert report["checks"][check] is False
    assert report["review_blockers"] == [check]
    assert not report["package_ready_for_review"]


def test_review_blockers_include_gates_outside_the_15_checks():
    report = evaluate_windows_store_readiness(
        _valid_msix(publisher_display_name="PartnerCenterPlaceholder"),
        _valid_listing(support_contact_url="not a URL", partner_center_identity_confirmed=False),
        wack_passed="yes",
        authenticode_signed="false",
    )
    assert report["passed_check_count"] == 15
    assert report["review_blockers"] == [
        "publisher_display_name", "support_contact_https", "partner_center_identity_confirmed", "wack_passed",
    ]
    assert report["authenticode_signed"] is False
    assert not report["package_ready_for_review"]


def test_review_blockers_are_empty_for_a_complete_review_candidate():
    report = evaluate_windows_store_readiness(_valid_msix(), _valid_listing(), wack_passed=True)
    assert report["review_blockers"] == []
    assert report["package_ready_for_review"] and report["submission_requires_user_approval"]
    assert report["auto_submit_allowed"] is False

@pytest.mark.parametrize("device", [
    "con", "NuL", "prn", "aUx", "COM1", "Com9", "LPT3", "Com¹", "lpt²", "COM³", "CONIN$", "conout$",
])
@pytest.mark.parametrize("template", ["{}", "Bin\\{}.more", "{}/file", "{} .second"])
def test_windows_device_names_block_package_and_image_references(device, template):
    path = template.format(device)
    result = evaluate_windows_store_readiness(
        _valid_msix(executable=path + ".exe"), _valid_listing(screenshots=[path + ".png"]), wack_passed=True,
    )
    assert not result["checks"]["executable_exe_present"]
    assert not result["checks"]["screenshots_present"]
    assert not result["package_ready_for_review"]


@pytest.mark.parametrize("filename", [
    "bad?.png", "*.png", "file|.png", "a:b.png", 'q".png', "x>.png", "z<.png", "docs?/one.png",
    "bad.\\one.png", "x \\" + "one.png", "a" * 252 + ".png",
])
def test_unusable_screenshot_name_is_not_evidence(filename):
    result = evaluate_windows_store_readiness(
        _valid_msix(), _valid_listing(screenshots=[filename]), wack_passed=True,
    )
    assert not result["checks"]["screenshots_present"]
    assert not result["package_ready_for_review"]


@pytest.mark.parametrize("stem", ["Console", "COM10", "LPT0", "CON-FILE", "AUXiliary", "Bild ¹", "Überblick"])
def test_windows_device_prefixes_are_valid_in_other_names(stem):
    result = evaluate_windows_store_readiness(
        _valid_msix(executable=stem + ".EXE"),
        _valid_listing(screenshots=[rf"C:\Store\{stem}.PNG"]),
        wack_passed=True,
    )
    assert result["package_ready_for_review"]


@pytest.mark.parametrize("length, allowed", [(256, True), (257, False)])
def test_msix_executable_path_length(length, allowed):
    name = "Bin\\" + "a" * (length - 8) + ".exe"
    assert len(name) == length
    result = evaluate_windows_store_readiness(_valid_msix(executable=name), _valid_listing(), wack_passed=True)
    assert result["checks"]["executable_exe_present"] is allowed
    assert result["package_ready_for_review"] is allowed
