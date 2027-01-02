# DLMS Desktop Windows: third-party software

DLMS application/Desktop code is MIT; retain LICENSE
and ICON_PROVENANCE.md. Third-party software keeps its own terms. This is a
technical redistribution record, not legal certification. The exact Windows
input mapping is EXACT_INPUTS.json; SOURCE_MATERIALS.json binds companion files.

Qt/PySide/Shiboken 6.12.1 and split Qt WebEngine/PDF 6.140.0 use the available LGPL route for retained runtime modules.
The seven unused GPL/commercial Qt families from the Linux review are excluded
with Windows DLL/QML names and retained PE-import checks. Qt Widgets/native
controls and Qt WebEngine libraries remain bundled, but protected Evergreen
WebView2 renders the Windows UI; there is no renderer fallback. Keep all Qt/PySide/Chromium licenses and corresponding source,
including optional upstream notices as a source superset. Do not infer that all
upstream modules named in notices are executable inputs. Current official Qt/PySide 6.12.1 and separate QtWebEngine 6.140.0 sources,
wheel SBOMs and Chromium patch-level metadata must match the retained Windows
libraries, not the old Qt donor, Ubuntu binary inventories or AppImage runtime.

Windows Tesseract 5.5.7 is a source-built local command invoked via image files
and TSV. The internal helper disables archive/curl support, unused by DLMS;
its exact retained PE dependency closure, prior producer inputs and English
trained data are indexed in the current source lock. The older source archive
is an unchanged superset supplied only as corresponding material for retained
OCR producers and independent Desktop root DLLs, not the retired engine or
removed archive/curl closure. The signed-tag-derived Tesseract source archive
is supplied separately; its publisher archive identity is indexed separately.
The UTF-8 manifest adaptation preserves existing privilege/security settings
and records the original executable digest.

The source kit uses the actual Windows producer archives/build strings. Its
OpenSSL3.6.5, ICU78.3, libxml2-16 2.15.4 and other Windows native versions differ
from Linux. No Ubuntu copyright/source mapping is substituted. The exact
English trained-data producer input is supplied. Recipe-local files are retained in the prior source superset; its unused contents are not runtime correspondence.

CPython 3.14.7 uses its PSF/third-party notices. Matching Windows PCbuild source
and official OpenSSL3.5.7, libffi3.4.4 and SQLite3.50.4.0 external tags are supplied;
these are distinct from the OCR libraries. Wheel-specific Pillow 13.0.0 and
pypdfium2 5.14.0/PDFium notices are collected from the actual Windows wheels,
including comprehensive native BUILD_LICENSES. Sources/notices are technical
correspondence, not a claim of reproducible vendor wheels or an invented upstream
binary-core hash. Windows Pillow's optional shaping stack differs from Linux;
its runtime versions are recorded in the validation/build receipts. Permissive
native components retain their individual terms rather than an invented universal
corresponding-source obligation.

Microsoft WebView2 SDK1.0.4258.31 loader/.NET DLLs retain their included Microsoft
SDK license. System WebView2 Evergreen, .NET Framework and Windows itself are
prerequisites, not bundled software. Evergreen is independently serviced. The
Windows OCR UCRT/VC runtime redistributable DLLs retain their exact vendor license
texts/producer mappings. The application's root OpenSSL3.6.5 and UCRT DLLs also come
directly from these same pinned Windows producer archives, never Git's PATH or
the build host's System32; CPython's distinct OpenSSL DLLs remain NuGet-input-bound.
The Microsoft runtime DLLs are
not represented as open-source components.
PyInstaller retains its bootloader exception. Build tools are distinguished from
runtime payload; no Inno compiler is installed with the application.

No additional restriction on modification, compatible library replacement or
reverse engineering to debug those modifications is imposed. Deliver **all**
SOURCE_MATERIALS.json companions alongside an approved binary release. Preparing
them locally is not public delivery. Keep LGPL/GPL texts and rebuild/replacement
instructions. The binary is unsigned; checksums do not establish publisher identity.

Artwork update: current source restores the owner-identified AI-generated round blue
icon. See desktop_assets/ICON_PROVENANCE.md for established provenance, owner redistribution permission and unknown
generation details; the former geometric badge MIT statement must not be applied
to the restored image. Existing published artifacts and their notices are unchanged.
