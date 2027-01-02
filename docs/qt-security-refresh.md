# Desktop Qt security refresh (private qualification)

The current candidate pins Qt/PySide/Shiboken 6.12.1 with the independently
released WebEngine and PDF wheels 6.12.1.140. Exact public wheel names, sizes,
SHA-256 digests, URLs and matching official source archive identities are in
`package_fedora/qt-refresh-inputs.json`. Verify all inputs before installing them
only into the disposable producer environment. Install the full split closure
from an offline verified wheelhouse; re-read all installed distribution versions
and run `pip check`. Do not overlay the new wheels onto an old frozen executable.

The selected engine was read back on Linux as WebEngine 6.140.0, Chromium
140.0.7339.264, security patch baseline 157.0.8103.50. This is an improvement
for the reviewed Qt advisories; it is not a claim that later Chromium advisories
are all fixed. The exact 6.140.1 source exists upstream but the compatible Python
wheel was not publicly available at review. Do not substitute an unverified wheel.

Official [Qt mapping](https://wiki.qt.io/QtWebEngine/ChromiumVersions) and
[Qt TLS advisory](https://www.qt.io/blog/security-advisory-cve-2026-124750-qt-webengine).

The native Qt policy on the new engine retains the full permission header;
only the existing exact legacy engine has its two verified ineffective directives
omitted. Do not disable the Chromium sandbox. Local and Server origin/token
restrictions remain unchanged. Windows retains its established protected native
Evergreen WebView2 renderer; the bundled Qt libraries must still be inventoried.
The Linux wheel ABI floor is manylinux_2_34, with the existing Ubuntu 24.04
producer retaining its glibc2.39 qualification; Apple Silicon Desktop now
requires at least macOS 14.4 in the engine/helper binaries (the wheel tag says macOS 14.0; the existing qualified bundle floor remains 26.6.2) (the Original executable is a separate product).

For distribution, preserve the LGPL/other applicable notices, library replacement
rights, exact Qt 6.12.1/PySide 6.12.1 and **separate** QtWebEngine 6.140.0
(including Chromium/Qt PDF) sources and build instructions. The older Qt source
companion cannot stand in for refreshed binaries. Recreate the complete wheel,
native component and notice inventory, bind the exact product/source/recipe
identities and verify the final embedded renderer version and platform ABI.
Retained unchanged suppliers require exact byte correspondence, not inference.
No technical source inventory is legal clearance; do not publish a prototype
or claim full redistribution readiness while any corresponding-source material
or platform qualification remains unresolved.
