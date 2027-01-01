DLMS 3.4.0
==========

Package guide for Original DLMS. This 3.4.0 source candidate is private and
not a published or platform-qualified release. The target filenames below
illustrate expected package naming; they are not available download claims.
See the candidate notes for feature scope.

For published packages only: Check the matching release notes for available
downloads and the platforms tested for that release.

DLMS is a local-first learning, quiz, study, analytics, and content-import
application. It runs on your computer and opens its interface in your web
browser.

For private testing, verify the supplied exact filename and SHA-256 receipt.
For a published package, verify against its matching GitHub release.
Keep the corresponding source and platform notices with the package.
Back up your data before upgrading. Test using a disposable profile.

CHOOSE THE PACKAGE FOR YOUR SYSTEM

- Fedora 44: DLMS-3.4.0-fedora44-x86_64.tar.gz
- Fedora 45: DLMS-3.4.0-fedora45-x86_64.tar.gz
- Ubuntu 24.04: DLMS-3.4.0-ubuntu24.04-x86_64.tar.gz
- Ubuntu 26.04: DLMS-3.4.0-ubuntu26.04-x86_64.tar.gz
- Windows 11: DLMS-3.4.0-windows11-x86_64.zip
- macOS Apple Silicon: DLMS-3.4.0-macos-arm64.zip

Linux packages target their named distributions. Check the matching release
notes for tested configurations; one package is not universal across distributions.

PACKAGE CONTENTS

Original packages, when built for a target, contain the DLMS application for their named platform, this
README.txt, and sample_quiz.txt. In the macOS ZIP, DLMS.app, README.txt, and
sample_quiz.txt are all directly at the archive root, with no wrapper folder.

UPGRADING AN EXISTING ORIGINAL PROFILE TO SCHEMA 14

DLMS 3.4.0 retains schema 14. A working schema 14 profile does not require
a new migration; keep your normal backup before updating.

Before normal launch, a profile from schema 13 or earlier requires an explicit
offline upgrade. Stop every previous DLMS service, WSGI worker and other
application using that exact data root. Verify that they are stopped. The
upgrade also checks port 9001 but cannot detect other WSGI ports or namespaces.

From the extracted package, after normal OS approval of the verified download,
run the new executable with --upgrade-history-offline alone. Use the same
QUIZAPP_DATA_DIR configuration (or the same default data location and account)
as your previous installation. Examples:

   Linux (use your actual target filename):
   ./DLMS-3.4.0-fedora44-x86_64 --upgrade-history-offline

   Windows PowerShell:
   .\DLMS-3.4.0-windows11-x86_64.exe --upgrade-history-offline

   macOS Terminal (from the folder containing DLMS.app):
   ./DLMS.app/Contents/MacOS/DLMS --upgrade-history-offline

The command verifies and retains a portable pre-upgrade backup, migrates the
database and exits without starting the server. Start DLMS normally only after
success. If upgrade fails, preserve the data and recovery evidence; do not
change schema numbers or bypass the guard. A new, empty profile does not need
this upgrade.

STARTING DLMS

Linux

1. Extract the .tar.gz package.
2. Open a terminal in the extracted package folder.
3. Run the executable, for example:

   ./DLMS-3.4.0-fedora44-x86_64

The executable permission is preserved by the archive. If another transfer
method removed it, restore it with:

   chmod +x DLMS-3.4.0-<platform>-x86_64

Windows 11

1. Extract the ZIP package.
2. Open the extracted package folder.
3. Double-click DLMS-3.4.0-windows11-x86_64.exe.

Windows may display Microsoft Defender SmartScreen for an unsigned download.
Verify the package SHA-256 checksum and that the file came from the official
DLMS release before choosing More info and Run anyway.

macOS Apple Silicon

1. Extract the ZIP package.
2. Confirm DLMS.app appears directly in the extraction location, then drag it
   to Applications.
3. Open DLMS.app from Finder or Applications.

No notarization is claimed for this candidate. macOS may require approval in System Settings >
Privacy & Security. Use Open Anyway only when macOS offers it for this app,
after verifying the package SHA-256 checksum and the official download source.
Follow the displayed confirmation. Stop for malware, damage, unavailable approval,
or managed-policy blocks. Do not remove quarantine or disable Gatekeeper.

USING DLMS

DLMS opens a local address in your default browser. Use Shutdown DLMS in the
application for an immediate, explicit stop when you are finished. When the
optional browser-presence shutdown feature is enabled for a loopback-only
desktop session, closing the final DLMS browser window or tab may stop DLMS
automatically after its grace period. Do not rely on automatic shutdown when
that feature is disabled or when DLMS is running in LAN/server mode.

Screenshot OCR and selected scanned-PDF OCR use Tesseract and PDFium bundled
inside the native DLMS package. Users of an OCR-enabled frozen package do not
need to install system Tesseract. If either OCR workflow is unavailable in a
packaged build, report the package/target rather than installing Tesseract as a
workaround.

To try the included sample:

1. Open Build Quiz > Quiz Builder > Create from Pasted Text.
2. Copy and paste the contents of sample_quiz.txt.
3. Enter a quiz title, preview the questions, and build the quiz.

YOUR DATA

DLMS stores your quizzes, results, settings, and other user-created data outside
the application package:

- Linux: $XDG_DATA_HOME/DLMS, or ~/.local/share/DLMS when XDG_DATA_HOME is unset
- Windows: %APPDATA%\DLMS
- macOS: ~/Library/Application Support/DLMS

Application updates or moving the downloaded package do not replace that data.
Use Settings > Backup & Restore to create a portable backup before moving to a
new computer or performing a reset.

For full usage, troubleshooting, backup, and import guidance, open the Help
Center inside DLMS.

CURRENT WORKFLOWS

Study History contains durable Study sessions; Exam History also keeps clearly
labeled legacy Study results. Finish Review requires saved coverage, not correct
answers. Keep a pending-save tab and its recovery record until saves succeed.

Use Settings > Layout & navigation for independent dashboard/sidebar choices,
certification feature visibility and card counts. Choose any of 26 manual themes
in the sidebar or Appearance settings. Omarchy is not required.

My Certifications records earned achievements and reusable training. Learning
time, estimated credit and user-recorded accepted credit are different. AI
matching copies only reviewed material for manual paste; it does not renew records.

Restore replaces the workspace with the backup, losing subsequent changes.
Schema 14 preserves saved history when individual questions are removed.
Applications limited to schema 13 or earlier cannot open an upgraded profile.
Replacing the binary alone does not undo migration. To roll back, stop DLMS,
preserve the upgraded profile and browser storage separately, and restore a
verified pre-upgrade backup using a compatible older application in a separate
supported data root. Restoring that backup loses subsequent changes.
Clear Saved Results and permanent data removal have no automatic safety backup.
Permanent removal deletes backups inside the data folder, not the executable.
See Help > System Tools & Data Management before destructive actions.
