# Apple TV Personal Repo

A personal AltStore-compatible tvOS source, hosted with GitHub Pages:
**https://cyxno.github.io/AppleTV-Personal-Repo/apps.json**

Every build is checked fail-closed against its upstream metadata and the IPA's
`Info.plist`. Only confirmed `AppleTVOS` builds with an exact bundle identifier,
version, build number and executable are published. No IPA files are stored in Git
and no iOS builds are used as fallbacks.

## Install in ATVLoadly

1. Install and pair [ATVLoadly](https://github.com/bitxeno/atvloadly) with your Apple TV.
2. Open the ATVLoadly web UI and go to **Sources** (or **Add Source**).
3. Add this source URL:

   ```
   https://cyxno.github.io/AppleTV-Personal-Repo/apps.json
   ```

4. Select the app you want to install and sign it with your own Apple ID.
   ATVLoadly handles signing, installation and renewal; this repository does not sign apps.

> Tip: use a separate Apple ID for sideloading. A free Apple ID limits you to 3 apps
> and requires re-signing every 7 days.

## Validated apps

| App | Bundle identifier | Upstream | Notes |
| --- | --- | --- | --- |
| TwitchUnblock TV | `com.mxfia19.TwitchUnblockTV` | [MXFia19/TwitchUnblock](https://github.com/MXFia19/TwitchUnblock) (`test-17d298` tvOS feed) | Official upstream tvOS test build; latest version selected automatically; original `downloadURL` used. |
| ReactTube | `com.duell10111.reacttube` | [Duell10111/ReactTube](https://github.com/Duell10111/ReactTube) | Ad-free YouTube/YouTube Music for Apple TV, SponsorBlock; tvOS 16.4+; uses the dedicated `reacttube-tvos-no-siri.ipa` release asset (never the iOS IPA). |
| SmartTube for Apple TV | `com.lacrowx.smarttube` | [Lacrowx/smarttube-tvos](https://github.com/Lacrowx/smarttube-tvos) | Native ad-free YouTube with SponsorBlock and DeArrow; requires tvOS 26.6+. |

### MuTube is currently blocked

`config/apps.json` still expects `com.google.tvos.youtube` for MuTube, but the actual
[`mutube_4.54.01.ipa`](https://github.com/akorshun/tvos-sideload-apps/blob/master/mutube_4.54.01.ipa)
(4.54.01, `AppleTVOS`, Git LFS, 42,510,091 bytes) declares:

```
CFBundleIdentifier = com.google.ios.youtube
CFBundleShortVersionString = 4.54.01
CFBundleVersion = 4.54.01
CFBundleSupportedPlatforms = ['AppleTVOS']
```

The expected bundle identifier has **not** been changed on assumptions. MuTube is
listed under `blockedApps`: every run inspects its upstream IPA and logs the observed
values, but it is never published until the intended bundle identifier is clarified.
Use ReactTube or SmartTube in the meantime.

## Fail-closed validation

A version is published only if all of these checks pass:

1. Valid IPA/ZIP archive with intact CRC entries (not a Git LFS pointer).
2. `Payload/<App>.app/Info.plist` exists and parses cleanly.
3. `CFBundleIdentifier` matches the configured bundle identifier exactly.
4. `AppleTVOS` is present in `CFBundleSupportedPlatforms` and `DTPlatformName`
   (when present) is `appletvos`.
5. `CFBundleShortVersionString` and `CFBundleVersion` are present.
6. The main app bundle and `CFBundleExecutable` exist inside the archive.
7. Version, build number, size and SHA-256 agree with upstream metadata.

Additional safeguards: duplicate bundle ID detection, downgrade protection against
the currently published source, strict byte/timeout limits on downloads, JSON schema
checks, SHA-256 per version and automatic cleanup of temporary IPA downloads.

If a validation error occurs, the workflow fails before uploading the Pages artifact,
so the last successful publication remains online.

## Automation

`.github/workflows/publish.yml` runs every six hours (`17 */6 * * *`), on pushes to
`main`, and can be started manually via **Actions → Build and publish tvOS source → Run workflow**.
It checks all upstream sources, runs the unit tests (`python -m unittest discover -s tests -v`),
generates `public/apps.json`, and deploys it to GitHub Pages.

## Repository setup

- Repository must be public with **Settings → Pages → Build and deployment → Source: GitHub Actions**.
- Workflow permissions: `contents: read`, `pages: write`, `id-token: write`.
- Run the workflow once to create the initial deployment.

## Local development

```bash
python -m unittest discover -s tests -v
python scripts/build_source.py
```

The generator writes `public/apps.json` and `public/index.html` (both git-ignored).
