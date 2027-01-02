# Choose your DLMS

DLMS has two supported interface choices. Browser-based DLMS is **not
server-only**. Desktop is **not a replacement requirement** for existing users.
Both editions can run locally. **Original DLMS 3.4.1 and DLMS Desktop 3.4.1**
have distinct native packages for Windows, macOS, and Linux. Check the
[Releases page](https://github.com/drakahari/DLMS_next/releases) for availability.
This documentation targets 3.4.1; download links are planned pending publication
verification. The [3.4.0 release](https://github.com/drakahari/DLMS_next/releases/tag/v3.4.0) remains the established public release until then.
The [3.4.1 release notes](releases/3.4.1.md) describe this release, not a
promise that later source edits are included.

## Start with your use case

| What you want | Suggested choice | What it does |
| --- | --- | --- |
| Study locally with your preferred browser | Browser-based DLMS | Runs the application locally and opens its browser interface. |
| A dedicated application window without managing a separate local server | DLMS Desktop for your OS | Manages its Local backend and selected Desktop profile. |
| Host one dataset on a deliberately configured machine | Browser-based DLMS configured as a server | The server process owns that dataset; clients use its interface. |
| Connect to an existing DLMS deployment | Your browser, or compatible Desktop Server mode | Uses the deployed server's data, not a copy of your Local profile. |

Local quiz authoring, Study/Exam, history, supported PDF/image OCR and backup
workflows are designed for local/offline use when their runtime dependencies are
present. External AI handoff and intentional external links require connectivity.
A browser interface does not itself imply a cloud service or Internet dependency.

<a id="downloads-stable-original-and-desktop-previews"></a>

## Downloads: stable Original and Desktop

Use the [current README download table](../README.md#downloads) to choose one app
for your platform. Desktop is optional, not a replacement for Original.

| Edition | Current release, checksums and companions |
| --- | --- |
| Original 3.4.1 | [Fedora 44/45, Ubuntu 24.04/26.04, Windows 11, and Apple Silicon Mac packages](https://github.com/drakahari/DLMS_next/releases/tag/v3.4.1) |
| Desktop 3.4.1 — Linux | [x86-64 AppImage](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-linux) |
| Desktop 3.4.1 — Windows | [Windows 11 x86-64 installer](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-windows) |
| Desktop 3.4.1 — Mac | [Apple Silicon DMG](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-macos) |

Ordinary users need their app download, not Python, build tools or all source archives.
Retain the matching notices, source, and replacement materials when redistributing.
These releases identify the packaged builds. A checkout of the GitHub default branch
is a separate source snapshot. Neither that checkout nor unreleased candidate
changes update an installed app.

### Open Desktop on Linux

Normal AppImage mounting requires FUSE. Save the AppImage somewhere you will keep it,
then make it executable and open it:

```sh
chmod u+x DLMS-Desktop-3.4.1-linux-x86_64.AppImage
./DLMS-Desktop-3.4.1-linux-x86_64.AppImage
```

If FUSE is unavailable, use the supported extracted launcher instead:

```sh
./DLMS-Desktop-3.4.1-linux-x86_64.AppImage --appimage-extract
./squashfs-root/AppRun
```

Extract into a fresh directory. Keep Chromium sandboxing enabled and do not run as
root. See the [Linux release notes](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-linux)
for the tested setups; one tested configuration does not qualify every distribution.

The 3.4.1 Linux Desktop release is AppImage-only. Earlier managed `.tar.zst` payloads use a different launcher/profile contract.
It is not a drop-in replacement for an AppImage, or permission to overwrite an
existing managed installation. Preserve its data root and launcher when planning an update.

### Install and open Desktop on Windows

Requires Windows 11 x86_64, .NET Framework 4.8 and a **protected machine-wide WebView2
Evergreen Runtime 155.0.4283.45 or newer**. Setup installs neither prerequisite;
per-user/AppData-only WebView2 runtimes are unsupported.

Download the current release's Setup.exe, check its SHA-256, close any existing
Desktop session, and use the per-user installer. Its Start menu shortcut is the
normal launcher; no manual Local profile creation is needed. Keep OS protections
enabled and stop if policy blocks the unsigned installer. See the
[Windows release notes](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-windows)
for verification scope.

### Install and open Desktop on Mac

Apple Silicon only; the existing qualified Desktop bundle floor is macOS 26.6.2.
Open the DMG, copy **DLMS Desktop.app** to Applications, and
open the copied app in Finder. See the [Mac release notes](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.4.1-macos)
for verification scope, including the first-download warning.

The app is ad hoc signed, without Developer ID or notarization. Use only the
individual-app **System Settings → Privacy & Security → Open Anyway** approval
when offered for a trusted, checksum-verified download. Stop if approval is
unavailable or macOS reports malware, damage or a policy block. Do not remove
quarantine or disable Gatekeeper. Managed Macs may prohibit approval.

Original Mac installation uses a ZIP containing **DLMS.app**, not the Desktop DMG.
See [original installation steps](user-manual/02-installation-and-first-launch.md).

## Local, Server and data ownership

- **Browser-based Local:** the local application owns its database and assets;
  your browser stores its browser session state.
- **Desktop Local:** the selected Desktop profile owns local quizzes, history,
  certifications, settings and recovery evidence. Desktop manages its backend.
- **Server access:** the configured server owns the displayed dataset and
  server-side Settings. Desktop Server mode does not gain Local maintenance
  privileges. An unreachable server must not silently show Local data instead.
- Switching Desktop modes does not copy, merge, synchronize, erase or replay data
  between datasets. Desktop Local crash-recovery guarantees do not automatically
  apply to a remote deployment or another deployed version.

For server access, authenticated HTTPS is recommended. A deliberately enabled
exact-origin private-HTTP connection has no HTTPS transport encryption; a private
address or a Tailscale subnet router does not prove the remaining LAN hop is
protected. The captured browser-based application has no application user-login
system. Do not expose it directly to the public Internet. Cross-origin login and
other server-version differences require explicit compatibility review.

## Where your data lives

Application files and writable data are separate. The current defaults are:

| Product/profile | Writable data location |
| --- | --- |
| Browser-based DLMS, Linux | `~/.local/share/DLMS` |
| Browser-based DLMS, Windows | `%APPDATA%\DLMS` |
| Browser-based DLMS, macOS | `~/Library/Application Support/DLMS` |
| Existing Linux Desktop per-user installation | `~/.local/share/dlms-desktop-pilot/profiles/<profile>/` (retained compatibility name; not silently renamed by consolidation) |
| Linux Desktop AppImage | `${XDG_DATA_HOME:-$HOME/.local/share}/dlms-desktop-appimage-test/profiles/<profile>/` (retained preview namespace; data persists outside the AppImage) |
| Windows Desktop | Windows LocalAppData Known Folder + `DLMSDesktop\WebView2Candidate\profiles\<profile>\` |
| Mac Desktop | `~/Library/Application Support/DLMS Desktop Preview/profiles/<profile>/` (default profile `default`; separate marked root) |
| Source/test Desktop runs | Explicit disposable project-local profiles; not the normal installed data root. |

The application identifies the active profile/server. Explicit data-root
configuration can change locations. Keep release-specific instructions and the
shown profile identity authoritative; do not manually point both editions at one
live data root. Replacing an executable is not a data migration.

## Backup versus quiz export

**A full backup** transfers the supported portable application dataset under the
backup contract. Use explicit export/import, check compatibility and destination,
and keep the original archive plus a recovery copy. Desktop import stages and
validates a private copy before confirmation; it does not adopt an existing live
browser-edition profile. Local browser state and Desktop request journals are not
cross-product synchronization material. A restored dataset must be reconciled
before old pending evidence can be reused.

**Quiz bundles, collections, Study Packs and text exports** transfer their
specified content; they are not interchangeable with full backups. A quiz export
is not a promise to include history, certifications, all settings or recovery
state. Use each supported importer rather than renaming a file or sending it to
an unrelated import route. Same-ID Study Pack replacement is intentionally not
supported in the captured application.

Do not share a live database between products or run two writers against a data
root. A successful import may create new identities where the portable format
requires remapping. Check the importer summary instead of assuming a byte-for-byte
clone. Before upgrading a schema or format, retain a verified compatible backup;
a previous executable alone does not guarantee rollback.

<a id="331-server-compatibility-and-upgrade-boundary"></a>
<a id="340-server-compatibility-and-upgrade-boundary"></a>

## 3.4.1 server compatibility and upgrade boundary

For the 3.4.1 application behavior in Server mode, use a matching
[Original DLMS 3.4.1 server](https://github.com/drakahari/DLMS_next/releases/tag/v3.4.1) or its
[shared application source](https://github.com/drakahari/DLMS_next/tree/v3.4.1).
Updating Desktop Local does not update a remote server. Older servers retain
their own application behavior.

Preserve a verified backup and the previous application before updating. Replacing
an executable alone does not undo a data migration. See the
[stable release notes](https://github.com/drakahari/DLMS_next/releases/tag/v3.4.1) for changes and limits, and
[historical 3.3.1 guidance](releases/3.3.1.md) for that release’s compatibility.
