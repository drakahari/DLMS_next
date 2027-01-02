# Publication prerequisites — not publication approval

Keep private reconciliation history and operational evidence private. Publish
only the separately reviewed snapshot and explicit file inventory. Existing
public tags, assets and URLs must remain intact. Do not activate copied release
procedures or introduce signing/publishing into test workflows.

Before approving that snapshot:

- Review source, tests, fixtures and metadata for credentials, tokens, personal
  paths/addresses, reports, screenshots and logs. Pattern scans are supplemental.
- The owner has granted MIT permission for owned/authorized Desktop code,
  documentation and synthetic fixtures: see [source licensing](desktop-license.md).
  The existing MIT text remains intact; third-party terms are not replaced.
- The canonical icon now restores the retained original round blue master,
  identified by the owner as AI-generated: see [provenance](../desktop_assets/ICON_PROVENANCE.md).
  The owner has separately authorized artwork use and redistribution. Keep
  that recorded permission distinct from the code MIT grant; no generator or
  creation terms were established.
  Preserve other existing public attribution and do not assume ownership of
  third-party material depicted in inherited documentation.

These are separate **binary-distribution** prerequisites, not reasons to delay
preparing a source-only snapshot without bundled dependency binaries:

- Match notices and applicable corresponding source/build/replacement materials
  to exact shipped Qt/WebEngine, PDFium, Pillow and native OCR/JBIG inputs.
  Required runtime components must not be removed to avoid obligations.
- Check the vendored SortableJS version, file hash and license notice against
  `static/vendor/SortableJS-1.15.0-LICENSE.md`, and review available upstream
  security advisories for that version. The Python dependency audit does not
  cover this JavaScript or replace native component review.
- Check library replacement rights against package integrity/update mechanisms.
- Decide publisher authentication/signing and distribution destination. A
  checksum detects disagreement; it does not authenticate an untrusted source.

No legal clearance, public-download readiness or new platform qualification is
claimed. Preserve private source/asset evidence until qualified review resolves
specific uncertainties. Publication requires approval of the exact snapshot;
making a public branch or PR already exposes its contents.

## Fresh dependency security and recipient identity gate

Repeat this gate for **every candidate release** before public distribution,
even when application changes are small and the native supplier bytes are
unchanged. A previous release's advisory review does not remain current.
Complete it locally and retain a dated private receipt. Do not add hosted CI
jobs, network-triggered workflows or automatic publication for this check.

1. Bind the exact source commit/tree, all runtime/build lock SHA-256 values,
   each proposed archive/inner executable and the installed/frozen component
   inventory. Query current vulnerability data for exact Python and vendored
   JavaScript versions (e.g. pinned `pip-audit`, or a documented equivalent OSV
   query). Record query date, result, coverage limits and primary advisories.
   If a tool is unavailable, state that explicitly rather than report a pass.
2. Check the *actual* frozen native component versions and supplier bytes:
   Qt/PySide/Shiboken, Qt WebEngine/PDF and its Chromium security backport,
   WebView2 runtime prerequisite, Tesseract/Leptonica and traineddata, PDFium,
   Pillow and its native image components, Python/OpenSSL and relevant linked
   libraries. On Qt products call `qWebEngineVersion()`,
   `qWebEngineChromiumVersion()` and `qWebEngineChromiumSecurityPatchVersion()`
   in the actual retained runtime. A package label, Chromium user-agent or
   artifact checksum alone does not establish that security patch level.
   For distribution-backported native libraries use the exact distro package
   release and official advisory, not merely an upstream version string.
3. Separate an affected package/version from demonstrated application
   reachability. Record mitigations, patched alternatives and residual risk.
   A verified applicable finding requires a targeted update and requalification
   or an explicit owner decision on a documented exception; a risk exception
   must not be relabeled as no findings. Missing evidence remains unresolved.
4. Reconcile every final recipient asset independently: exact application
   commit/tree/version and any approved packaging-child distinction must agree
   in build-info, both embedded and companion `EXACT_INPUTS.json`, source maps,
   source/notice manifests, source archives, checksum index and real extracted
   payload. Use a read-only independent identity/checksum checker, not only a
   producer report; reject stale first-party metadata or unexplained differences.
   Retained donor archives are valid only for exact unchanged mapped components;
   changed native components require matching source/notice and replacement
   materials. Retain the local checker result and final artifact digests.
5. Run the affected native functional and replacement/rollback qualification
   against the exact frozen outputs. Keep unpublished staging and prior stable
   products distinct; approval of private testing is not approval to publish.
