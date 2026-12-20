# -*- coding: utf-8 -*-
"""Tests for Windows Store Readiness Checker (Task #2497 — 15/15 Checks + AppxManifest.xml)."""
import json
import re

from tools.store_readiness import (
    DEFAULT_APPX_MANIFEST_PATH,
    DEFAULT_STORE_LISTING_PATH,
    STORE_READINESS_CHECK_IDS,
    evaluate_windows_store_readiness,
    load_default_store_bundle,
)


def _valid_msix(**overrides):
    base = {
        "identity_name": "OPEN201.UpdateFixture",
        "publisher": "CN=UpdateFixture",
        "version": "1.0.0.0",
        "processor_architecture": "x64",
        "executable": "open-ocean-desktop.exe",
    }
    base.update(overrides)
    return base


def _valid_listing(**overrides):
    base = {
        "display_name": "mile201",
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
    assert res["missing_listing_fields"] == [
        "privacy_policy_url", "support_contact_url", "age_rating_questionnaire_completed",
        "partner_center_identity_confirmed", "screenshots"]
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
