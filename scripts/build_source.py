#!/usr/bin/env python3
"""Build a fail-closed AltStore/ATVLoadly source from externally hosted tvOS IPAs.

Only IPAs whose Info.plist proves they are AppleTVOS builds with an exact bundle
identifier and matching upstream version/build metadata are published. Temporary
downloads are always removed; no IPA files are written to the repository.
"""
from __future__ import annotations

import hashlib
import io
import json
import plistlib
import re
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config/apps.json"
PUBLIC_DIR = ROOT / "public"
SOURCE_URL = "https://cyxno.github.io/AppleTV-Personal-Repo/apps.json"

MAX_IPA_BYTES = 250 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
NETWORK_TIMEOUT = 90
BASELINE_TIMEOUT = 15
USER_AGENT = "AppleTV-Personal-Repo/2.0 (+https://github.com/Cyxno/AppleTV-Personal-Repo)"
LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"

FetchFn = Callable[[str, int], bytes]


class ValidationError(Exception):
    """Raised when an upstream response or IPA fails fail-closed validation."""


# --------------------------------------------------------------------------- #
# Logging (GitHub Actions friendly)
# --------------------------------------------------------------------------- #

def log(message: str) -> None:
    print(message, flush=True)


def log_result(
    app_name: str,
    version: str,
    build_version: str,
    bundle_id: str,
    status: str,
    detail: str = "",
) -> None:
    suffix = f" | {detail}" if detail else ""
    log(
        f"[{status}] app={app_name!r} version={version!r} "
        f"buildVersion={build_version!r} bundleIdentifier={bundle_id!r}{suffix}"
    )


# --------------------------------------------------------------------------- #
# Network / download limits
# --------------------------------------------------------------------------- #

def _read_limited(url: str, limit: int, timeout: int, sink: Callable[[bytes], None]) -> int:
    """Stream an HTTP response into a sink while enforcing timeout and byte limits."""
    if not url.startswith(("https://", "http://")):
        raise ValidationError(f"Refusing non-HTTP(S) URL: {url!r}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise ValidationError(f"HTTP {status} while downloading {url}")
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise ValidationError(
                        f"Download exceeds configured size limit ({limit} bytes): {url}"
                    )
                sink(chunk)
    except urllib.error.HTTPError as exc:
        raise ValidationError(f"HTTP {exc.code} while downloading {url}") from exc
    except urllib.error.URLError as exc:
        raise ValidationError(f"Network error while downloading {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ValidationError(f"Timeout after {timeout}s while downloading {url}") from exc
    if total == 0:
        raise ValidationError(f"Empty download: {url}")
    return total


def fetch_bytes(url: str, limit: int = MAX_IPA_BYTES, timeout: int = NETWORK_TIMEOUT) -> bytes:
    """Download a URL into memory with a hard byte limit, timeout and empty/LFS protection."""
    chunks: list[bytes] = []
    _read_limited(url, limit, timeout, chunks.append)
    data = b"".join(chunks)
    if data.startswith(LFS_POINTER_PREFIX):
        raise ValidationError(
            f"Download is a Git LFS pointer, not an IPA: {url}. "
            "Use media.githubusercontent.com or github.com/<owner>/<repo>/raw/<ref>/<file>."
        )
    return data


def fetch_ipa_temp(url: str, limit: int = MAX_IPA_BYTES, timeout: int = NETWORK_TIMEOUT) -> bytes:
    """Download an IPA to an auto-deleted temporary directory and return its bytes.

    The TemporaryDirectory context manager guarantees cleanup after validation,
    on success as well as on any validation error.
    """
    with tempfile.TemporaryDirectory(prefix="atv-ipa-") as tmp_dir:
        path = Path(tmp_dir) / "download.ipa"
        with path.open("wb") as handle:
            _read_limited(url, limit, timeout, handle.write)
        data = path.read_bytes()
    if data.startswith(LFS_POINTER_PREFIX):
        raise ValidationError(
            f"Download is a Git LFS pointer, not an IPA: {url}. "
            "Use media.githubusercontent.com or github.com/<owner>/<repo>/raw/<ref>/<file>."
        )
    return data


def fetch_json(url: str, fetch: FetchFn = fetch_bytes) -> Any:
    data = fetch(url, MAX_JSON_BYTES)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"Invalid JSON from {url}: {exc}") from exc


def fetch_baseline(source_url: str = SOURCE_URL) -> dict[str, Any] | None:
    """Best-effort read of the currently published source for downgrade protection."""
    try:
        data = fetch_bytes(source_url, MAX_JSON_BYTES, timeout=BASELINE_TIMEOUT)
        parsed = json.loads(data.decode("utf-8"))
        if isinstance(parsed, dict) and isinstance(parsed.get("apps"), list):
            return parsed
    except Exception as exc:  # noqa: BLE001 - baseline is optional on first deployment
        log(f"[INFO] Could not read published baseline from {source_url}: {exc}")
    return None


# --------------------------------------------------------------------------- #
# Minimal dependency-free JSON schema checks
# --------------------------------------------------------------------------- #

def require_mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValidationError(f"Expected JSON object at {path}")
    return value


def require_list(value: Any, path: str, *, non_empty: bool = True) -> list[Any]:
    if not isinstance(value, list):
        raise ValidationError(f"Expected JSON array at {path}")
    if non_empty and not value:
        raise ValidationError(f"Empty JSON array at {path}")
    return value


def require_string(value: Any, path: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str) or (non_empty and not value.strip()):
        raise ValidationError(f"Expected non-empty string at {path}")
    return value.strip()


def validate_config(config: Any) -> dict[str, Any]:
    cfg = require_mapping(config, "config")
    source = require_mapping(cfg.get("source"), "config.source")
    for key in ("name", "identifier", "subtitle", "website"):
        require_string(source.get(key), f"config.source.{key}")
    apps = require_list(cfg.get("apps"), "config.apps")
    blocked = require_list(cfg.get("blockedApps", []), "config.blockedApps", non_empty=False)

    seen: set[str] = set()
    for index, app in enumerate(apps):
        path = f"config.apps[{index}]"
        item = require_mapping(app, path)
        bundle_id = require_string(item.get("bundleIdentifier"), f"{path}.bundleIdentifier")
        if bundle_id in seen:
            raise ValidationError(f"Duplicate bundleIdentifier in config: {bundle_id}")
        seen.add(bundle_id)
        require_string(item.get("name"), f"{path}.name")
        require_string(item.get("developerName"), f"{path}.developerName")
        require_string(item.get("upstreamType"), f"{path}.upstreamType")
        if item["upstreamType"] == "altstore_manifest":
            require_string(item.get("upstreamManifest"), f"{path}.upstreamManifest")
            require_string(item.get("upstreamBundleIdentifier"), f"{path}.upstreamBundleIdentifier")
        elif item["upstreamType"] == "github_release":
            require_string(item.get("upstreamRepository"), f"{path}.upstreamRepository")
            if not item.get("assetName") and not item.get("assetPattern"):
                raise ValidationError(f"{path} requires assetName or assetPattern")
        else:
            raise ValidationError(f"Unsupported upstreamType at {path}: {item['upstreamType']!r}")

    for index, app in enumerate(blocked):
        path = f"config.blockedApps[{index}]"
        item = require_mapping(app, path)
        require_string(item.get("bundleIdentifier"), f"{path}.bundleIdentifier")
        if item.get("bundleIdentifier") in seen:
            raise ValidationError(
                f"Blocked app bundleIdentifier collides with active app: {item['bundleIdentifier']}"
            )
        seen.add(item["bundleIdentifier"])
        require_string(item.get("blockReason"), f"{path}.blockReason")
    return cfg


def validate_output_source(output: Any) -> None:
    doc = require_mapping(output, "apps.json")
    for key in ("name", "identifier", "sourceURL", "subtitle", "website"):
        require_string(doc.get(key), f"apps.json.{key}")
    apps = require_list(doc.get("apps"), "apps.json.apps")
    seen: set[str] = set()
    for index, app in enumerate(apps):
        path = f"apps.json.apps[{index}]"
        item = require_mapping(app, path)
        bundle_id = require_string(item.get("bundleIdentifier"), f"{path}.bundleIdentifier")
        if bundle_id in seen:
            raise ValidationError(f"Duplicate bundleIdentifier in output: {bundle_id}")
        seen.add(bundle_id)
        require_string(item.get("identifier"), f"{path}.identifier")
        require_string(item.get("name"), f"{path}.name")
        require_string(item.get("developerName"), f"{path}.developerName")
        require_string(item.get("iconURL"), f"{path}.iconURL")
        versions = require_list(item.get("versions"), f"{path}.versions")
        for v_index, version in enumerate(versions):
            vpath = f"{path}.versions[{v_index}]"
            ventry = require_mapping(version, vpath)
            for key in ("version", "buildVersion", "date", "downloadURL"):
                require_string(ventry.get(key), f"{vpath}.{key}")
            size = ventry.get("size")
            if not isinstance(size, int) or size <= 0:
                raise ValidationError(f"Invalid size at {vpath}.size")
            sha = ventry.get("sha256")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ValidationError(f"Invalid sha256 at {vpath}.sha256")


# --------------------------------------------------------------------------- #
# IPA inspection (fail-closed)
# --------------------------------------------------------------------------- #

def normalize_version_part(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        text = str(value).strip()
        return text or None
    return None


def parse_version(value: str) -> tuple[int, ...]:
    """Convert a version string into a comparable numeric tuple."""
    match = re.match(r"^(\d+(?:\.\d+)*)", value.strip())
    if not match:
        return (0,)
    return tuple(int(part) for part in match.group(1).split("."))


def is_downgrade(bundle_id: str, version: str, build_version: str, baseline: Any) -> bool:
    if not isinstance(baseline, dict):
        return False
    for app in baseline.get("apps", []):
        if not isinstance(app, dict) or app.get("bundleIdentifier") != bundle_id:
            continue
        versions = app.get("versions") or []
        if not versions or not isinstance(versions, list):
            continue
        current = versions[0]
        if not isinstance(current, dict):
            continue
        old_version = str(current.get("version") or "")
        old_build = str(current.get("buildVersion") or "")
        if parse_version(version) < parse_version(old_version):
            return True
        if parse_version(version) == parse_version(old_version):
            old_num = parse_version(old_build)
            new_num = parse_version(build_version)
            if old_num and new_num and new_num < old_num:
                return True
    return False


def inspect_ipa(
    data: bytes,
    expected_bundle_id: str,
    *,
    expected_version: str | None = None,
    expected_build: str | None = None,
    expected_size: int | None = None,
) -> dict[str, Any]:
    """Validate an IPA archive and return its metadata; raises ValidationError on any failure."""
    if not data:
        raise ValidationError("Downloaded IPA is empty")
    if data.startswith(LFS_POINTER_PREFIX):
        raise ValidationError("Downloaded file is a Git LFS pointer, not an IPA")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValidationError("Downloaded file is not a valid IPA/ZIP archive") from exc

    with archive:
        try:
            corrupt = archive.testzip()
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            raise ValidationError(f"IPA archive failed integrity check: {exc}") from exc
        if corrupt is not None:
            raise ValidationError(f"IPA archive has a corrupt member: {corrupt}")

        members = archive.namelist()
        info_paths = [
            name for name in members
            if name.startswith("Payload/")
            and name.endswith(".app/Info.plist")
            and name.count("/") == 2
            and ".." not in name.split("/")
        ]
        if not info_paths:
            raise ValidationError("IPA does not contain Payload/<App>.app/Info.plist")

        matched: tuple[str, dict[str, Any]] | None = None
        observed: list[str | None] = []
        for name in info_paths:
            try:
                info = plistlib.loads(archive.read(name))
            except (plistlib.InvalidFileException, ValueError, KeyError) as exc:
                raise ValidationError(f"Cannot parse Info.plist at {name}: {exc}") from exc
            if not isinstance(info, dict):
                raise ValidationError(f"Info.plist at {name} is not a dictionary")
            observed.append(normalize_version_part(info.get("CFBundleIdentifier")))
            if info.get("CFBundleIdentifier") == expected_bundle_id:
                if matched is not None:
                    raise ValidationError(
                        f"IPA contains multiple apps with bundle ID {expected_bundle_id!r}"
                    )
                matched = (name, info)

        if matched is None:
            raise ValidationError(
                f"Bundle ID mismatch. Expected {expected_bundle_id!r}; found {observed!r}"
            )

        info_path, info = matched
        platforms = info.get("CFBundleSupportedPlatforms")
        if not isinstance(platforms, list) or "AppleTVOS" not in platforms:
            raise ValidationError(
                f"Not a tvOS app: CFBundleSupportedPlatforms={platforms!r}; "
                "refusing to publish an iOS build as a tvOS update"
            )
        dt_platform = info.get("DTPlatformName")
        if dt_platform is not None and dt_platform != "appletvos":
            raise ValidationError(
                f"Not a tvOS app: DTPlatformName={dt_platform!r}; refusing to publish"
            )

        version = normalize_version_part(info.get("CFBundleShortVersionString"))
        build = normalize_version_part(info.get("CFBundleVersion"))
        if not version or not build:
            raise ValidationError(
                "IPA is missing CFBundleShortVersionString or CFBundleVersion"
            )

        executable = normalize_version_part(info.get("CFBundleExecutable"))
        app_prefix = info_path.rsplit("/", 1)[0] + "/"
        if not executable:
            raise ValidationError("IPA is missing CFBundleExecutable")
        if app_prefix not in members and not any(m.startswith(app_prefix) for m in members):
            raise ValidationError(f"Main app bundle directory {app_prefix!r} is missing from IPA")
        if app_prefix + executable not in members:
            raise ValidationError(f"Main app executable {executable!r} is missing from IPA")

        if expected_version is not None and version != expected_version:
            raise ValidationError(
                f"IPA version {version!r} does not match upstream version {expected_version!r}"
            )
        if expected_build is not None and build != expected_build:
            raise ValidationError(
                f"IPA buildVersion {build!r} does not match upstream build {expected_build!r}"
            )
        if expected_size is not None and len(data) != expected_size:
            raise ValidationError(
                f"IPA size {len(data)} does not match upstream size {expected_size}"
            )

        return {
            "bundleIdentifier": str(info["CFBundleIdentifier"]),
            "version": version,
            "buildVersion": build,
            "platforms": list(platforms),
            "minOSVersion": normalize_version_part(info.get("MinimumOSVersion")),
            "executable": executable,
            "appName": info_path.split("/")[1][:-5],
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }


# --------------------------------------------------------------------------- #
# Upstream metadata
# --------------------------------------------------------------------------- #

def version_sort_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (
        str(entry.get("date") or ""),
        parse_version(str(entry.get("version") or "")),
        parse_version(str(entry.get("buildVersion") or "")),
    )


def latest_altstore_entry(app_cfg: dict[str, Any], fetch: FetchFn = fetch_bytes) -> dict[str, Any]:
    """Return the newest matching version from an AltStore tvOS feed."""
    manifest = require_mapping(fetch_json(app_cfg["upstreamManifest"], fetch), "upstream manifest")
    apps = require_list(manifest.get("apps"), "upstream manifest.apps")
    matches = [
        app for app in apps
        if isinstance(app, dict)
        and app.get("bundleIdentifier") == app_cfg["upstreamBundleIdentifier"]
    ]
    if len(matches) != 1:
        raise ValidationError(
            f"Upstream feed must contain exactly one matching app; found {len(matches)}"
        )
    versions = require_list(matches[0].get("versions"), "upstream app.versions")
    valid = []
    for index, entry in enumerate(versions):
        item = require_mapping(entry, f"upstream versions[{index}]")
        require_string(item.get("version"), f"upstream versions[{index}].version")
        require_string(item.get("buildVersion"), f"upstream versions[{index}].buildVersion")
        require_string(item.get("downloadURL"), f"upstream versions[{index}].downloadURL")
        valid.append(item)
    return max(valid, key=version_sort_key)


def latest_github_release(app_cfg: dict[str, Any], fetch: FetchFn = fetch_bytes) -> dict[str, Any]:
    """Return the latest stable GitHub release and its tvOS IPA asset."""
    repo = app_cfg["upstreamRepository"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValidationError(f"Invalid upstream repository: {repo!r}")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    release = require_mapping(fetch_json(url, fetch), "GitHub latest release")
    tag = require_string(release.get("tag_name"), "GitHub release.tag_name")
    date = require_string(release.get("published_at"), "GitHub release.published_at")
    assets = require_list(release.get("assets"), "GitHub release.assets")

    version = re.sub(r"^v", "", tag)
    asset_name = app_cfg.get("assetName")
    if asset_name is None:
        asset_name = app_cfg["assetPattern"].replace("{version}", version)
    matching = [
        asset for asset in assets
        if isinstance(asset, dict) and asset.get("name") == asset_name
    ]
    if len(matching) != 1:
        raise ValidationError(
            f"Expected exactly one asset named {asset_name!r} in {repo} release {tag}; "
            f"found {len(matching)}"
        )
    asset = matching[0]
    if asset.get("state") != "uploaded":
        raise ValidationError(f"Asset {asset_name!r} is not uploaded: {asset.get('state')!r}")
    download_url = require_string(asset.get("browser_download_url"), "asset.browser_download_url")
    size = asset.get("size")
    if not isinstance(size, int) or size <= 0:
        raise ValidationError(f"Invalid asset size for {asset_name!r}: {size!r}")
    return {
        "version": version,
        "date": date,
        "downloadURL": download_url,
        "size": size,
        "notes": str(release.get("body") or "").strip(),
    }


def build_app(
    app_cfg: dict[str, Any],
    fetch: FetchFn = fetch_bytes,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch upstream metadata + IPA, validate fail-closed, and return an AltStore app entry."""
    name = app_cfg["name"]
    expected_bundle_id = app_cfg["bundleIdentifier"]
    log(f"::group::{name} ({expected_bundle_id})")

    try:
        upstream_type = app_cfg["upstreamType"]
        expected_version: str | None = None
        expected_build: str | None = None
        expected_size: int | None = None
        date: str | None = None
        notes: str | None = None

        if upstream_type == "altstore_manifest":
            upstream = latest_altstore_entry(app_cfg, fetch)
            download_url = upstream["downloadURL"]
            expected_version = str(upstream["version"])
            expected_build = str(upstream["buildVersion"])
            expected_size = upstream.get("size")
            date = upstream.get("date")
            notes = upstream.get("localizedDescription")
        elif upstream_type == "github_release":
            upstream = latest_github_release(app_cfg, fetch)
            download_url = upstream["downloadURL"]
            expected_version = upstream["version"]
            expected_size = upstream["size"]
            date = upstream["date"]
            notes = upstream["notes"] or None
        else:
            raise ValidationError(f"Unsupported upstreamType: {upstream_type!r}")

        ipa_download = fetch_ipa_temp if fetch is fetch_bytes else fetch
        ipa = ipa_download(download_url, MAX_IPA_BYTES)
        meta = inspect_ipa(
            ipa,
            expected_bundle_id,
            expected_version=expected_version,
            expected_build=expected_build,
            expected_size=expected_size,
        )
        if baseline and is_downgrade(
            expected_bundle_id, meta["version"], meta["buildVersion"], baseline
        ):
            raise ValidationError(
                f"Refusing version downgrade from published source: "
                f"{meta['version']} ({meta['buildVersion']})"
            )

        if not date:
            date = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if not notes or not notes.strip():
            notes = app_cfg["localizedDescription"]
        # Keep release notes concise and factual (no invented metadata).
        notes = notes.strip()[:1000]

        version_entry: dict[str, Any] = {
            "version": meta["version"],
            "buildVersion": meta["buildVersion"],
            "date": date,
            "localizedDescription": notes,
            "downloadURL": download_url,
            "size": meta["size"],
            "sha256": meta["sha256"],
        }
        if meta.get("minOSVersion"):
            version_entry["minOSVersion"] = meta["minOSVersion"]

        result: dict[str, Any] = {
            "name": name,
            "identifier": meta["bundleIdentifier"],
            "bundleIdentifier": meta["bundleIdentifier"],
            "developerName": app_cfg["developerName"],
            "subtitle": app_cfg["subtitle"],
            "localizedDescription": app_cfg["localizedDescription"],
            "versions": [version_entry],
        }
        if app_cfg.get("iconURL"):
            result["iconURL"] = app_cfg["iconURL"]

        log_result(
            name,
            meta["version"],
            meta["buildVersion"],
            meta["bundleIdentifier"],
            "OK",
            f"platforms={meta['platforms']} size={meta['size']} sha256={meta['sha256']}",
        )
        return result
    except Exception as exc:
        log_result(name, "?", "?", expected_bundle_id, "FAILED", str(exc))
        raise
    finally:
        log("::endgroup::")


def check_blocked_app(blocked_cfg: dict[str, Any], fetch: FetchFn = fetch_bytes) -> None:
    """Inspect a blocked upstream for status reporting, never publishing it."""
    name = blocked_cfg["name"]
    expected_bundle_id = blocked_cfg["bundleIdentifier"]
    url = blocked_cfg.get("lfsUrl") or blocked_cfg.get("rawUrl")
    log(f"::group::{name} (BLOCKED - upstream watch)")
    try:
        ipa_download = fetch_ipa_temp if fetch is fetch_bytes else fetch
        ipa = ipa_download(url, MAX_IPA_BYTES)
        meta = inspect_ipa(
            ipa,
            expected_bundle_id,
            expected_version=blocked_cfg.get("expectedVersion"),
        )
        log_result(
            name,
            meta["version"],
            meta["buildVersion"],
            meta["bundleIdentifier"],
            "VALID-BUT-BLOCKED",
            f"Still not published: {blocked_cfg['blockReason']}",
        )
    except ValidationError as exc:
        message = str(exc)
        observed = "?"
        if "Bundle ID mismatch" in message:
            match = re.search(r"found (\[.*?\])", message)
            if match:
                observed = match.group(1)
        log_result(
            name,
            blocked_cfg.get("expectedVersion", "?"),
            "?",
            expected_bundle_id,
            "BLOCKED",
            f"observedBundleIdentifier={observed} | {message}",
        )
    except Exception as exc:  # noqa: BLE001
        log_result(name, "?", "?", expected_bundle_id, "BLOCKED", str(exc))
    finally:
        log("::endgroup::")


# --------------------------------------------------------------------------- #
# Output generation
# --------------------------------------------------------------------------- #

def build_source(
    config: dict[str, Any],
    fetch: FetchFn = fetch_bytes,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    built = [build_app(app_cfg, fetch, baseline) for app_cfg in config["apps"]]
    for blocked in config.get("blockedApps", []):
        check_blocked_app(blocked, fetch)

    source_meta = config["source"]
    output = {
        "name": source_meta["name"],
        "identifier": source_meta["identifier"],
        "sourceURL": SOURCE_URL,
        "subtitle": source_meta["subtitle"],
        "website": source_meta["website"],
        "apps": built,
    }
    validate_output_source(output)
    return output


def write_source(output: dict[str, Any], out_dir: Path = PUBLIC_DIR) -> None:
    out_dir.mkdir(exist_ok=True)
    (out_dir / "apps.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width">'
        '<title>Apple TV Personal Repo</title><body>'
        '<h1>Apple TV Personal Repo</h1>'
        '<p>Verified tvOS-only AltStore source.</p>'
        '<p><a href="./apps.json">Open apps.json</a></p></body></html>',
        encoding="utf-8",
    )


def main() -> None:
    config = validate_config(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    baseline = fetch_baseline()
    output = build_source(config, fetch_bytes, baseline)
    write_source(output)
    log(
        f"Source generated successfully with {len(output['apps'])} validated tvOS app(s): "
        + ", ".join(
            f"{app['name']} {app['versions'][0]['version']} "
            f"({app['versions'][0]['buildVersion']})"
            for app in output["apps"]
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
