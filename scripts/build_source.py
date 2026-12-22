#!/usr/bin/env python3
"""Build a fail-closed AltStore source from externally hosted tvOS IPAs."""
from __future__ import annotations

import hashlib
import json
import plistlib
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import io

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/apps.json").read_text(encoding="utf-8"))
MAX_IPA_BYTES = 250 * 1024 * 1024
UA = "AppleTV-Personal-Repo/1.0"


def fetch(url: str, limit: int = MAX_IPA_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=90) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Download exceeds configured size limit ({limit} bytes): {url}")
    if not data:
        raise ValueError(f"Empty download: {url}")
    return data


def inspect_ipa(data: bytes, expected_bundle_id: str) -> dict[str, Any]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Downloaded file is not a valid IPA/ZIP archive") from exc

    candidates = [
        name for name in archive.namelist()
        if name.startswith("Payload/") and name.endswith(".app/Info.plist")
        and name.count("/") == 2
    ]
    if not candidates:
        raise ValueError("IPA does not contain Payload/<App>.app/Info.plist")

    matched = None
    observed = []
    for name in candidates:
        try:
            info = plistlib.loads(archive.read(name))
            observed.append(info.get("CFBundleIdentifier"))
            if info.get("CFBundleIdentifier") == expected_bundle_id:
                matched = (name, info)
                break
        except Exception:
            continue
    if matched is None:
        raise ValueError(f"Bundle ID mismatch. Expected {expected_bundle_id!r}; found {observed!r}")

    info_path, info = matched
    platforms = info.get("CFBundleSupportedPlatforms") or []
    if "AppleTVOS" not in platforms:
        raise ValueError(
            f"Not a tvOS app: CFBundleSupportedPlatforms={platforms!r}; refusing to publish an iOS build"
        )

    version = info.get("CFBundleShortVersionString")
    build = info.get("CFBundleVersion")
    if not version or not build:
        raise ValueError("IPA is missing CFBundleShortVersionString or CFBundleVersion")

    executable = info.get("CFBundleExecutable")
    app_prefix = info_path.rsplit("/", 1)[0] + "/"
    if executable and app_prefix + executable not in archive.namelist():
        raise ValueError(f"Main app executable {executable!r} is missing from IPA")

    return {
        "version": str(version),
        "buildVersion": str(build),
        "minOSVersion": str(info.get("MinimumOSVersion", "")) or None,
        "bundleIdentifier": info["CFBundleIdentifier"],
        "platforms": platforms,
    }


def latest_twitch_entry(app_cfg: dict[str, Any]) -> dict[str, Any]:
    manifest = json.loads(fetch(app_cfg["upstreamManifest"], 5 * 1024 * 1024).decode("utf-8"))
    matches = [
        app for app in manifest.get("apps", [])
        if app.get("bundleIdentifier") == app_cfg["upstreamBundleIdentifier"]
    ]
    if len(matches) != 1:
        raise ValueError(f"Twitch upstream must contain exactly one matching app; found {len(matches)}")
    versions = matches[0].get("versions") or []
    if not versions:
        raise ValueError("Twitch upstream app has no versions")
    entry = versions[0]
    if not entry.get("downloadURL"):
        raise ValueError("Twitch upstream latest version has no downloadURL")
    return entry


def build_app(app_cfg: dict[str, Any]) -> dict[str, Any]:
    if app_cfg["key"] == "twitchunblock":
        upstream = latest_twitch_entry(app_cfg)
        download_url = upstream["downloadURL"]
        expected_version = str(upstream.get("version", ""))
        expected_build = str(upstream.get("buildVersion", ""))
        date = upstream.get("date")
        notes = upstream.get("localizedDescription") or "Upstream tvOS test build."
    else:
        download_url = app_cfg["ipaURL"]
        expected_version = str(app_cfg.get("expectedVersion", ""))
        expected_build = ""
        date = None
        notes = "Verified external tvOS IPA; check upstream page for release notes."

    ipa = fetch(download_url)
    metadata = inspect_ipa(ipa, app_cfg["bundleIdentifier"])
    if expected_version and metadata["version"] != expected_version:
        raise ValueError(f"{app_cfg['name']}: IPA version {metadata['version']} != expected {expected_version}")
    if expected_build and metadata["buildVersion"] != expected_build:
        raise ValueError(f"{app_cfg['name']}: IPA build {metadata['buildVersion']} != expected {expected_build}")

    if not date:
        date = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    version_entry: dict[str, Any] = {
        "version": metadata["version"],
        "buildVersion": metadata["buildVersion"],
        "date": date,
        "localizedDescription": notes,
        "downloadURL": download_url,
        "size": len(ipa),
        "sha256": hashlib.sha256(ipa).hexdigest(),
    }
    if metadata.get("minOSVersion"):
        version_entry["minOSVersion"] = metadata["minOSVersion"]

    result = {
        "name": app_cfg["name"],
        "bundleIdentifier": metadata["bundleIdentifier"],
        "developerName": app_cfg["developerName"],
        "subtitle": app_cfg["subtitle"],
        "localizedDescription": app_cfg["localizedDescription"],
        "versions": [version_entry],
    }
    if app_cfg.get("iconURL"):
        result["iconURL"] = app_cfg["iconURL"]
    return result


def main() -> None:
    built = []
    for app_cfg in CONFIG["apps"]:
        print(f"Validating {app_cfg['name']} ({app_cfg['bundleIdentifier']})...")
        app = build_app(app_cfg)
        version = app["versions"][0]
        print(f"  OK: {version['version']} ({version['buildVersion']}), SHA-256 {version['sha256']}")
        built.append(app)

    source_meta = CONFIG["source"]
    output = {
        "name": source_meta["name"],
        "identifier": source_meta["identifier"],
        "sourceURL": "https://cyxno.github.io/AppleTV-Personal-Repo/apps.json",
        "subtitle": source_meta["subtitle"],
        "website": source_meta["website"],
        "apps": built,
    }
    out_dir = ROOT / "public"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "apps.json").write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Apple TV Personal Repo</title><body><h1>Apple TV Personal Repo</h1><p>Verified tvOS-only AltStore source.</p><p><a href="./apps.json">Open apps.json</a></p></body></html>',
        encoding="utf-8"
    )
    print("Source generated successfully.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
