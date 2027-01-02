# Reviewed Windows OCR source build (private qualification)

This recipe replaces the Windows OCR engine with Tesseract 5.5.7 built from
the verified upstream release source and a separate exact MSVC/Leptonica
producer closure. It does not install a Windows OCR program, change the DLMS
application, use an unsigned installer, or resolve dependencies from PATH.
package_windows/ocr-source-lock.json binds source, existing toolchain hashes,
the actual retained PE graph, license/model data, raw and UTF-8-prepared
binary digests, and the exact retained corresponding-source rows.

Use the existing verified compiler and inputs only, with a fresh short-path
private output. Supply the pinned deterministic Git archive of the verified
signed-tag source (SHA-256 `75aa3e9a...`), not the publisher-generated gzip
(SHA-256 `0894a9a2...`). Their 800 normalized source members match; gzip bytes
differ. The lock records both exact identities separately. Supply the prior native-source
companion, exact cached conda producer archives and prior verified OCR bundle
(the latter is only a model/configuration/license donor; the old engine
executable is not reused).

    python -B -m package_windows.prepare_ocr_source build --source-archive $TesseractSource --native-cache $PinnedNativeCache --prior-ocr-bundle $PriorVerifiedOcr --prior-source-companion $PriorNativeSource --build-tools C:\BuildTools --output $FreshPrivateOutput --jobs 4
    python -B -m package_windows.prepare_ocr_source verify --bundle "$FreshPrivateOutput/raw" --form raw
    python -B -m package_windows.prepare_ocr_source verify --bundle "$FreshPrivateOutput/prepared" --form prepared

Original requires the prepared form. Windows Desktop uses the raw form and
applies the existing per-process UTF-8 manifest adaptation once in its freeze
directory. The two executable hashes differ intentionally. Do not overlay old
compiler/runtime DLLs or ambient Codex/PATH DLLs into the frozen product.

The existing ocr-lock.json records historical producer inputs and still
contains the independent Windows Desktop root OpenSSL/UCRT pins. It is not the
source-built OCR runtime closure. The current source lock holds the exact
retained conda libraries and the official Tesseract 5.5.7 source. Archive and
curl support are disabled deliberately: DLMS prepares a local image and invokes
the bounded fixed command tesseract <image> stdout -l eng --psm 6 tsv. It never
uses the standalone CLI's archive or URL features. TIFF/PNG/image decoding and
English OCR remain supported by the verified local dependencies. No GPL
libarchive/static-LZO OCR binary is claimed retained.

For recipients, include the exact verified Tesseract 5.5.7 build-source archive and the
exact prior corresponding-source materials for retained producer rows, clearly
distinguishing source supersets from executable inventory and the independent
Desktop root DLLs. Preserve the component licenses and UTF-8 manifest
adaptation record; do not claim universal vulnerability clearance or reproduce
installer software. Verify the final actual package OCR routes, native PE
inventory, rollback and notices before release.
