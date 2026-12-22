# Apple TV Personal Repo

A small AltStore-compatible source for Apple TV apps. It intentionally publishes only the exact tvOS bundle identifiers configured in `config/apps.json`.

## Apps and upstreams

- **TwitchUnblock TV** — official upstream tvOS test feed:
  https://raw.githubusercontent.com/MXFia19/TwitchUnblock/test-17d298/apps-tv.json
- **MuTube** — external IPA hosted by akorshun/tvos-sideload-apps:
  https://raw.githubusercontent.com/akorshun/tvos-sideload-apps/master/mutube_4.54.01.ipa

The workflow downloads each IPA temporarily for inspection, but does not commit or mirror IPA files. Published `downloadURL` values point to upstream hosting.

## Fail-closed validation

Before publishing `public/apps.json`, the build script verifies that each IPA is a valid archive, contains an app Info.plist, matches the configured bundle ID exactly, declares `AppleTVOS` in `CFBundleSupportedPlatforms`, and has version/build metadata. Twitch's IPA metadata must also agree with its upstream AltStore feed.

If a check fails, the workflow fails and Pages does not publish an invalid source.

## Setup

1. This repository should be public.
2. In **Settings → Pages**, select **GitHub Actions** as the deployment source.
3. Run **Actions → Build and publish tvOS source → Run workflow** once.
4. The source URL is:
   https://cyxno.github.io/AppleTV-Personal-Repo/apps.json

The workflow runs every six hours and can also be started manually.

## Important notes

- TwitchUnblock labels its Apple TV feed as test builds; they may be experimental.
- MuTube is currently configured to a fixed upstream IPA URL/version 4.54.01. The workflow detects upstream file changes but cannot invent a new release if the maintainer does not publish one.
- The configured MuTube bundle ID `com.google.tvos.youtube` must be verified against the actual IPA. If its true bundle ID differs, the validation will fail safely; do not change the expected ID without inspecting the IPA and confirming what the sideloader installed.
- This repository does not sign apps. Your sideloader/signing service remains responsible for signing and installation.
