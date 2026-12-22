#!/usr/bin/env python3
"""Dependency-free unit tests for fail-closed tvOS IPA validation."""
from __future__ import annotations

import io
import json
import plistlib
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_source as bs  # noqa: E402

BUNDLE_ID = "com.example.TestTV"
VERSION = "1.2.3"
BUILD = "42"


def make_info(**overrides: object) -> dict[str, object]:
    info: dict[str, object] = {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": BUILD,
        "CFBundleSupportedPlatforms": ["AppleTVOS"],
        "CFBundleExecutable": "TestTV",
        "MinimumOSVersion": "16.0",
        "DTPlatformName": "appletvos",
    }
    info.update(overrides)
    return info


def make_ipa(
    info: dict[str, object] | None = None,
    *,
    include_info: bool = True,
    include_executable: bool = True,
    info_name: str = "Payload/TestTV.app/Info.plist",
    executable_name: str = "Payload/TestTV.app/TestTV",
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Payload/", b"")
        archive.writestr("Payload/TestTV.app/", b"")
        if include_info:
            archive.writestr(
                info_name,
                plistlib.dumps(make_info() if info is None else info, fmt=plistlib.FMT_XML),
            )
        if include_executable:
            archive.writestr(executable_name, b"fake-macho")
        archive.writestr("Payload/TestTV.app/PkgInfo", b"APPL????")
    return buffer.getvalue()


class InspectIpaTests(unittest.TestCase):
    def test_valid_tvos_ipa(self) -> None:
        ipa = make_ipa()
        meta = bs.inspect_ipa(ipa, BUNDLE_ID, expected_version=VERSION, expected_build=BUILD)
        self.assertEqual(meta["bundleIdentifier"], BUNDLE_ID)
        self.assertEqual(meta["version"], VERSION)
        self.assertEqual(meta["buildVersion"], BUILD)
        self.assertEqual(meta["platforms"], ["AppleTVOS"])
        self.assertEqual(meta["minOSVersion"], "16.0")
        self.assertEqual(meta["size"], len(ipa))
        self.assertEqual(len(meta["sha256"]), 64)

    def test_ios_ipa_rejected(self) -> None:
        ipa = make_ipa(make_info(CFBundleSupportedPlatforms=["iPhoneOS"], DTPlatformName="iphoneos"))
        with self.assertRaisesRegex(bs.ValidationError, "Not a tvOS app"):
            bs.inspect_ipa(ipa, BUNDLE_ID)

    def test_wrong_bundle_id_rejected(self) -> None:
        ipa = make_ipa(make_info(CFBundleIdentifier="com.other.App"))
        with self.assertRaisesRegex(bs.ValidationError, "Bundle ID mismatch"):
            bs.inspect_ipa(ipa, BUNDLE_ID)

    def test_missing_info_plist_rejected(self) -> None:
        ipa = make_ipa(include_info=False)
        with self.assertRaisesRegex(bs.ValidationError, "Info.plist"):
            bs.inspect_ipa(ipa, BUNDLE_ID)

    def test_missing_build_number_rejected(self) -> None:
        info = make_info()
        del info["CFBundleVersion"]
        with self.assertRaisesRegex(bs.ValidationError, "CFBundleVersion"):
            bs.inspect_ipa(make_ipa(info), BUNDLE_ID)

    def test_missing_version_rejected(self) -> None:
        info = make_info()
        del info["CFBundleShortVersionString"]
        with self.assertRaisesRegex(bs.ValidationError, "CFBundleShortVersionString"):
            bs.inspect_ipa(make_ipa(info), BUNDLE_ID)

    def test_invalid_zip_rejected(self) -> None:
        with self.assertRaisesRegex(bs.ValidationError, "not a valid IPA/ZIP"):
            bs.inspect_ipa(b"this is definitely not a zip file", BUNDLE_ID)

    def test_upstream_version_mismatch_rejected(self) -> None:
        ipa = make_ipa()
        with self.assertRaisesRegex(bs.ValidationError, "does not match upstream version"):
            bs.inspect_ipa(ipa, BUNDLE_ID, expected_version="9.9.9")
        with self.assertRaisesRegex(bs.ValidationError, "does not match upstream build"):
            bs.inspect_ipa(ipa, BUNDLE_ID, expected_build="999")
        with self.assertRaisesRegex(bs.ValidationError, "does not match upstream size"):
            bs.inspect_ipa(ipa, BUNDLE_ID, expected_size=len(ipa) + 1)

    def test_missing_executable_rejected(self) -> None:
        with self.assertRaisesRegex(bs.ValidationError, "executable"):
            bs.inspect_ipa(make_ipa(include_executable=False), BUNDLE_ID)

    def test_lfs_pointer_rejected(self) -> None:
        pointer = (
            b"version https://git-lfs.github.com/spec/v1\n"
            b"oid sha256:851645d271716b818738bf444efd380188ed77b0d3912df9edef5a93702e389f\n"
            b"size 42510091\n"
        )
        with self.assertRaisesRegex(bs.ValidationError, "Git LFS pointer"):
            bs.inspect_ipa(pointer, BUNDLE_ID)


class UpstreamAndSchemaTests(unittest.TestCase):
    def test_latest_altstore_entry_selects_newest(self) -> None:
        manifest = {
            "apps": [
                {
                    "bundleIdentifier": BUNDLE_ID,
                    "versions": [
                        {
                            "version": "1.0.0",
                            "buildVersion": "10",
                            "date": "2026-01-01T00:00:00Z",
                            "downloadURL": "https://example.invalid/old.ipa",
                            "size": 100,
                        },
                        {
                            "version": "2.0.0",
                            "buildVersion": "20",
                            "date": "2026-12-01T00:00:00Z",
                            "downloadURL": "https://example.invalid/new.ipa",
                            "size": 200,
                        },
                    ],
                }
            ]
        }
        cfg = {
            "upstreamManifest": "https://example.invalid/apps-tv.json",
            "upstreamBundleIdentifier": BUNDLE_ID,
        }
        fetch = lambda url, limit: json.dumps(manifest).encode("utf-8")  # noqa: E731
        entry = bs.latest_altstore_entry(cfg, fetch)
        self.assertEqual(entry["version"], "2.0.0")
        self.assertEqual(entry["downloadURL"], "https://example.invalid/new.ipa")

    def test_empty_upstream_manifest_rejected(self) -> None:
        cfg = {
            "upstreamManifest": "https://example.invalid/apps-tv.json",
            "upstreamBundleIdentifier": BUNDLE_ID,
        }
        fetch = lambda url, limit: b'{"apps": []}'  # noqa: E731
        with self.assertRaises(bs.ValidationError):
            bs.latest_altstore_entry(cfg, fetch)

    def test_duplicate_bundle_ids_in_config_rejected(self) -> None:
        app = {
            "name": "A",
            "bundleIdentifier": BUNDLE_ID,
            "developerName": "Dev",
            "upstreamType": "altstore_manifest",
            "upstreamManifest": "https://example.invalid/apps.json",
            "upstreamBundleIdentifier": BUNDLE_ID,
        }
        config = {
            "source": {
                "name": "S",
                "identifier": "com.example.source",
                "subtitle": "Sub",
                "website": "https://example.invalid",
            },
            "apps": [dict(app), dict(app)],
        }
        with self.assertRaisesRegex(bs.ValidationError, "Duplicate bundleIdentifier"):
            bs.validate_config(config)

    def test_output_schema_validation(self) -> None:
        valid = {
            "name": "S",
            "identifier": "com.example.source",
            "sourceURL": "https://example.invalid/apps.json",
            "subtitle": "Sub",
            "website": "https://example.invalid",
            "apps": [
                {
                    "name": "A",
                    "identifier": BUNDLE_ID,
                    "bundleIdentifier": BUNDLE_ID,
                    "developerName": "Dev",
                    "iconURL": "https://example.invalid/icon.png",
                    "versions": [
                        {
                            "version": VERSION,
                            "buildVersion": BUILD,
                            "date": "2026-12-22T00:00:00Z",
                            "downloadURL": "https://example.invalid/app.ipa",
                            "size": 123,
                            "sha256": "a" * 64,
                        }
                    ],
                }
            ],
        }
        bs.validate_output_source(valid)
        broken = json.loads(json.dumps(valid))
        del broken["apps"][0]["versions"][0]["sha256"]
        with self.assertRaises(bs.ValidationError):
            bs.validate_output_source(broken)

    def test_downgrade_protection(self) -> None:
        baseline = {
            "apps": [
                {
                    "bundleIdentifier": BUNDLE_ID,
                    "versions": [{"version": "2.0.0", "buildVersion": "20"}],
                }
            ]
        }
        self.assertTrue(bs.is_downgrade(BUNDLE_ID, "1.9.0", "19", baseline))
        self.assertTrue(bs.is_downgrade(BUNDLE_ID, "2.0.0", "19", baseline))
        self.assertFalse(bs.is_downgrade(BUNDLE_ID, "2.0.1", "21", baseline))
        self.assertFalse(bs.is_downgrade(BUNDLE_ID, "3.0.0", "1", baseline))


if __name__ == "__main__":
    unittest.main()
