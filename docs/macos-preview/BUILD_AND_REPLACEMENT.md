# Build and replace components of the Apple Silicon application

- DLMS Desktop {application_version} · `{release}`
- Mac bundle version `{bundle_short_version}`, build `{bundle_build}`
- Source and runtime snapshot `{source_commit}`
- Target — {target}

Use a clean checkout at the exact commit below. Compare the application
source companion with APPLICATION_SOURCE_MANIFEST.json. PACKAGING_SOURCE.json
and PACKAGING_CHANGES.patch record the source state and any overlay.
The exported files alone omit Git history, which the builder checks.

Use native Apple Silicon macOS with Xcode Command Line Tools, Python 3.14.7
and the pinned package_macos requirements. Supply verified local interpreter
and wheelhouse paths and wheel hashes in BUILD_INPUTS.json. Prepare the exact
native, wheel and shared source and notice materials in the private build
cache first. See package_macos/native_materials.py and preview_materials.py.
Run the following command from the checkout with the pinned interpreter.

```sh
python -m package_macos.build \
  --expected-commit {application_base} \
  --release {release} --bundle-build {bundle_build} \
  --inputs /absolute/verified/BUILD_INPUTS.json
```

Add `--app-only` to defer DMG creation. The builder rejects unreviewed
source, unresolved materials and changed input hashes. Keep the source
companions, notices and provenance with the matching candidate.

The spec produces **one** user-facing `DLMS Desktop.app`, including the cleared
Mac icon, native Cocoa integration, Qt WebEngine, PDFium and bundled OCR resources.
Normal Finder launch uses `~/Library/Application Support/DLMS Desktop Preview`,
profile `default`, with a preview-specific marker. It does not adopt the private
Candidate's default/Personal/Walkthrough directories. `--data-root` and `--profile`
remain supported for explicit separate roots and named profiles. Unmarked or
unsafe existing roots fail closed. Data stays outside the application bundle.

## Replacing libraries

The command above identifies the original candidate. For a modified build,
use the revised source commit, matching release ID and a new, increasing
numeric build number from 1 through 9999. Record it in the build ledger before freezing.
For direct GitHub distribution leave Gatekeeper enabled. This recipe uses ad hoc signing only and does not notarize. Keep the original app and your data backup separate.

To replace compatible Qt/PySide or native libraries, work on a separate copy and
rebuild from the supplied sources with matching ABI/architecture and required
features. Use the original dependencies' build instructions plus the retained
producer formulas/patches. Keep WebEngine's matching resources/helper and the
library set together. Preserve licenses and update your own inventories/hashes.
You may ad hoc sign your changed copy with
`codesign --force --deep --sign - "/path/to/your/DLMS Desktop.app"`, then verify
with `codesign --verify --deep --strict "/path/to/your/DLMS Desktop.app"`.
This creates your own integrity signature. It cannot retain the publisher’s
signature or notarize the result. Never alter a running payload or forge the
original artifact manifest. The original hashes are expected to change.

No publisher key is needed for library replacement/debugging. Existing schema
and saved-data compatibility still apply when changing application versions.
Do not disable Gatekeeper, strip quarantine, weaken browser sandboxing or modify
installed dependencies to make a replacement launch. Follow the supported
per-app approval flow only when macOS offers it. Stop for a malware or damage
warning or an unavailable approval path.
