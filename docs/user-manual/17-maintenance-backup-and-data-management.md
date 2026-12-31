# 17. Maintenance, Backup, and Data Management

DLMS stores quizzes, study sources, settings, and learning history as one local
workspace. This chapter explains how to protect that workspace and how to use
maintenance or removal tools without confusing actions that have very
different scopes.

Start with the narrowest action that solves the problem. Before a substantial
reset, upgrade, or transfer, create a backup and keep a copy outside the live
DLMS data directory.

## Check the edition, mode and destination first

**Desktop Local (Linux Qt preview):** Settings → Backup & Restore and Settings →
Reset & Remove are native managed pages. Check the visible profile before any
action; expand its location details if needed. Use the Desktop instructions
below. Native confirmations, pending-save checks and recovery are part of the
action; do not look for or enable the browser-only destructive routes.

**Desktop Server:** Settings belongs to the displayed server. Backup, reset and
removal there affect that server's dataset and files, not your Local profile.
Its deployed version determines available controls. Return to Local to use Local
managed actions. Desktop cannot promise Local recovery guarantees for a server.

**Browser-based DLMS:** the browser procedures below operate on the data root of
the application/server serving that page. “On this device” means that host, which
may be a different computer from the browser. Screenshots of web controls do
not depict Desktop's native replacement pages.

## Choose the right data tool

| Goal | Use | Main effect |
| --- | --- | --- |
| Protect or move the complete persistent workspace | Desktop Local **Save Backup As…**; browser/server **Create & Download Backup** | Creates a portable recovery ZIP containing persistent DLMS data. |
| Replace the workspace with a saved recovery point | **Restore from Backup** | Validates, previews, and then restores a DLMS backup after confirmation. |
| Move selected quizzes without personal history | **Portable Quiz Bundle** | Transfers eligible quiz content, not the whole installation. |
| Repair stale playable quiz pages | **Rebuild All Quiz Pages** | Regenerates derived page files without changing canonical quiz data. |
| Remove only completed attempt records | **Clear Saved Results from Database and Dashboard** | Deletes attempts, saved attempt answers, and missed-question History. |
| Start learning measurements over | **Reset Learning Intelligence** | Deletes answer evidence used for Mastery, recommendations, and schedules. |
| Remove factual Study history | **Delete Study History** | Deletes Study sessions, responses, completions, preserved legacy responses and Study learning evidence; Exam data remains. |
| Remove published quizzes and their results | **Reset Quiz Library & Results** | Clears the Quiz Library, quiz records/artifacts, and related learning/history data. |
| Remove reusable imported source material | **Clear Imported / Source Content** | Removes source banks, removable packs, drafts, and staging while preserving published quizzes. |
| Restore all interface preferences to defaults | **Reset Application Settings** | Resets the saved portal configuration and custom background. |
| Return active DLMS data to a first-run state | **Reset DLMS to Fresh State** | Removes almost all active data but preserves backup ZIPs. |
| Remove the complete DLMS data directory | **Remove DLMS Data from This Computer** | Deletes active data and backups in that directory, then shuts DLMS down. |

The Portable Quiz Bundle workflow is covered in
[Import, Export, and Portability](15-import-export-and-portability.md#move-quizzes-with-a-portable-quiz-bundle).
It is not a substitute for a backup.

## Check storage health

Open **Settings → Backup & Restore → Check / refresh storage** to see the
DLMS data size, database size, backups, packs, artifacts, import working data,
and available disk space on the data drive. A compact donut summarizes the same
measured data categories; the full text breakdown remains available, including
tiny and empty categories. Free disk space is separate from the chart, and a
partial scan is labeled as only the measured portion. The check changes no data. It runs
only when requested; large or inaccessible directories can produce a clearly
labeled partial measurement. Sizes are approximate file sizes, not allocated
disk blocks, and exclude downloads saved outside the DLMS data folder.

Low-space warnings appear below 2 GiB free, or below 5% free while less than
10 GiB remains. Below 512 MiB the warning is stronger. These are warnings, not
data quotas. Backups and restores also check estimated working space with
256 MiB headroom before large writes or live restore changes. Space can change
after a check; if space cannot be measured, DLMS retains its normal error and
recovery handling. Imports do not yet have a general capacity preflight.

Manual and safety backups accumulate; downloading a backup can also create a
second copy in your browser's download folder. DLMS does not automatically prune
them or provide a backup-deletion manager. Keep verified copies on another drive
and use your operating system to manage old ZIPs deliberately. Never remove
retained recovery files or the safety backup for an incomplete restore.
Clearing history does not necessarily shrink the database file; SQLite can reuse
the freed space. There is no artificial database size cap.

## Create a backup

### Desktop Local: choose the saved ZIP destination

1. Open **Settings → Backup & Restore** and check the displayed Local profile.
2. Choose **Save Backup As…**. In **Save Local DLMS backup**, use the visible
   folder navigation to choose Documents, Downloads or another ordinary local
   folder and a new `.zip` filename. Cancel requests no backup and returns to
   Settings.
3. Wait for the completed-save message. An existing destination is refused,
   leaving that file unchanged; choose a different name. A chooser, compression
   progress or transfer message alone does not establish that a backup was saved.
4. After success, **Open containing folder** opens the chosen output's folder.
   Keep important backups outside the Local profile and verify restored content
   before depending on a transfer.

Native feedback appears both with the action and in the bottom status area.
Resolve a refusal, error or pending-save message before retrying. Recent safety
backups are listed separately; saving outside the profile does not move internal
databases, journals or recovery evidence there.

### Browser-based DLMS or deployed Server

Open **Settings → Backup & Restore**, then choose **Create & Download Backup**.
DLMS creates a ZIP snapshot and sends it to your browser as a download. The
backup page may also list up to five recent safety backups retained on the host
computer.

DLMS briefly holds profile writes while copying the database and persistent
files into one private snapshot. Compression then uses that copy. If DLMS is
busy, the request can return a retry message after five seconds without starting
the operation. Let the current operation finish and retry; do not remove
recovery files. A pending quiz-publication recovery must settle before backup.
Snapshot capture also needs temporary disk space, in addition to the final ZIP.

Before offering a download, DLMS checks the finished ZIP against the same
size and resource limits as Restore: 1 GiB uploaded ZIP, 2 GiB expanded content,
768 MiB per file, and 20,000 archive entries (including the manifest), plus
compression-ratio protections. A backup exceeding these bounds is not published;
existing data and older backups remain unchanged. These are restore safety
limits, not limits on how much data you may keep in DLMS.

If creation reports that the backup is too large, use **Check / refresh storage**
to identify large content categories. Archive unnecessary study material outside
DLMS, verify those copies, and remove it through the appropriate DLMS controls
before retrying. Deleting older backup ZIPs will not reduce the new snapshot:
they are already excluded. Safety-backup creation for resets and restores uses
the same checks and may prevent those operations from proceeding. Never remove
active recovery resources to work around a failure.

Large restores need additional space for the uploaded ZIP, temporary copies,
extracted data and a safety backup. Existing free-space preflight still applies;
the upload allowance is not a promise that every device can restore a 1 GiB ZIP.
For trusted-LAN installations behind a proxy, its upload limit and timeout may
also need adjustment. Do not expose DLMS directly to an untrusted network.

A backup includes persistent material such as:

- quizzes, generated quiz artifacts, question data, quiz assets, and logos;
- the database containing attempts, History, missed-question records, and
  learning activity;
- durable Study sessions/responses, marked questions and Exam Plans;
- earned certifications, renewal periods, training/credit links and certificate/badge evidence;
- application settings, including Learning Scope, feature visibility, card counts/sorting and the custom background;
- installed Study Packs and Content Packs;
- PDF & Image Import question and terminology banks and relevant saved drafts;
- Law Study content; and
- other persistent runtime data recorded in the backup manifest.

Portable and safety backup ZIPs exclude unfinished External AI and OCR
Matching reviews. Use **Download Draft JSON** in External AI Review & Repair
to save those External AI edits separately.

It deliberately excludes temporary uploads, transient import/staging work,
temporary logo previews, database sidecar files, atomic working files, and
older backup archives. An in-progress transient import should therefore be
published or saved through its normal workflow before you depend on a backup
to preserve it.

The downloaded backup can contain personal learning history and private study
material. Store it with the same care as the source material. Copy an important
backup to a location outside the DLMS data directory so that permanent removal,
disk failure, or loss of the host computer does not remove your only recovery
copy.

![Current Backup & Restore page with snapshot creation and staged restore controls](../../static/help_assets/settings-backup.webp)

*Disposable sample profile. Validation and confirmation are separate from choosing a file.*

## Restore a backup

### Desktop Local: import a validated private snapshot

1. Open **Settings → Backup & Restore** and check the affected Local profile.
2. Choose **Import a DLMS backup…**. In **Select a Local DLMS backup**, navigate
   visibly to an owned ZIP in Documents, Downloads or another ordinary local
   folder. Symbolic links, special files and unsafe paths are refused. The
   preview's disposable-profile restrictions still apply; this is not approval
   to adopt personal data.
3. Wait while Desktop copies and validates a private snapshot. Selecting a file
   has not changed the active dataset.
4. Read the native confirmation: verify the destination profile, archive name,
   size, SHA-256 and content summary. **No** cancels without importing. **Yes**
   authorizes that staged snapshot for that destination, not any other file.
   Input changes or a stale confirmation are refused.
5. Allow the managed operation to finish. Full dataset checks and a safety backup
   precede live replacement. Follow the final status and check Library and
   History. Do not treat an available page as proof that an unresolved restore
   succeeded.
6. If interrupted or uncertain, reopen the **same Desktop profile** and follow
   its recovery message. Keep the original ZIP and retained recovery material;
   do not clear journals, recovery markers or browser storage to bypass refusal.

Restore replaces the Local dataset; it never merges it or synchronizes with a
Server. Accepted pending work must settle first. Desktop may restart its Local
backend/renderer and quarantine pre-restore browser evidence; refreshing an old
page is not the recovery procedure.

### Browser-based DLMS or deployed Server

Restore replaces the current persistent workspace; it is not an additive quiz
import. Use it only with a DLMS backup you trust.
Older backups without a Learning Scope setting restore with all folders included.

1. Open **Settings → Backup & Restore**.
2. Under **Restore from Backup**, select a DLMS portable-backup ZIP. The upload
   may be up to 1 GiB.
3. Choose **Validate Backup & Continue**.
4. Read the validation report. It identifies the backup version and creation
   time, file and expanded-data totals, and summaries of content such as
   quizzes, attempts, packs, and source banks.
5. Read all warnings. If a restored custom External AI URL is unsafe or no
   longer acceptable, DLMS may clear or normalize it and explain the change.
6. Choose **Restore This Backup** only when the report describes the snapshot
   you intend to use. Choose **Cancel Restore** to remove the staged upload and
   leave current data unchanged.

![Validated DLMS backup staged on the Review backup before restore confirmation page](images/UM-26-backup-restore-confirmation.png)

Validation checks Library references against the saved database and question
files, including their counts and represented question/answer content. A ZIP
that opens normally can still be rejected as incomplete or inconsistent. Keep
that original unchanged and use another verified backup or seek diagnosis;
do not delete entries or invent missing questions to bypass validation. Rejection
before confirmation leaves the active profile unchanged. Compatible older
backups remain supported, including historical database rows without Library
entries and derived quiz pages that can be rebuilt.

Before applying a confirmed restore, DLMS creates a pre-restore safety backup
of the current workspace. It then replaces persistent data and rebuilds trusted
playable quiz pages from the restored canonical quiz records. When the restore
finishes, follow the displayed instruction to reload DLMS.

A successful restore clears unfinished quiz checkpoints in the browser that
performed it. Those checkpoints referred to the pre-restore workspace and are
not safe to resume after replacement. Other browser profiles may still hold
old browser-local checkpoints; discard them rather than trying to continue
them against restored server data.

If validation fails, no restore is offered. DLMS rejects unsafe archive paths,
symbolic links, duplicate or case-colliding files, incompatible structure, and
excessive files or expansion. If applying a validated restore fails, DLMS
attempts to recover the previous workspace from the pre-restore snapshot and
keeps that backup in its backup folder. Record the displayed error and avoid
repeating destructive actions until you know which workspace is active.

![Current Reset & Remove page listing all scoped actions and permanent removal](../../static/help_assets/settings-reset_remove.webp)

*Opening this page changes no data. Read each action’s scope before confirming.*

## Understand safety backups

In **Desktop Local**, each action names the selected profile and uses a native
confirmation (including typed confirmation where required). Accepted pending
Study, Exam, Study mistakes or Review work must settle before conflicting
maintenance. Desktop retains its managed transaction/recovery evidence and
private recovery copy, plus a safety backup where applicable. If a result is
unresolved, follow its recovery message; the profile may remain unavailable
until reconciliation. Do not interpret a browser-only failure as Desktop's
rollback contract.

The seven native maintenance buttons are **Clear Exam results**, **Delete Study
history**, **Reset Learning Intelligence**, **Reset Quiz Library and results**,
**Clear removable source material**, **Restore default settings**, and
**Fresh-state reset**. The eighth, **Remove selected disposable profile…**, has
the separate removal restrictions described below. The sections below retain
the familiar browser headings; use the corresponding native button for Local.

The following confirmation and automatic-backup details describe the **browser
edition/server web controls**. Shared data scopes still apply, but Desktop uses
its native managed entry points instead of these browser POST controls.

The **Reset & Remove** control on Backup & Restore only opens the action page.
All eight destructive controls explain their scope before execution. Six scoped
resets create a safety backup. Clear Saved Results does not. Permanent removal
does not. Every action has a browser confirmation and CSRF protection; Study
history deletion also sends `DELETE STUDY HISTORY`, and permanent removal
requires typing `REMOVE DLMS DATA`, a final warning and server validation.

Successful quiz-library/fresh-state resets and permanent removal clear this
browser’s stored quiz recovery records. Other reset operations can invalidate
old Study queues; saved history, browser checkpoints and learning estimates are
different. Do not clear browser storage as a troubleshooting shortcut.

The scoped reset actions under **Reset & Remove** create a safety backup before
they change data. **Reset DLMS to Fresh State** also preserves backup ZIPs in
the DLMS backup folder.

Two actions are important exceptions:

- **Clear Saved Results from Database and Dashboard** asks for confirmation but
  does not create an automatic safety backup; and
- **Remove DLMS Data from This Computer** creates no recovery backup and deletes
  backup ZIPs stored inside the data directory.

Create and copy your own backup elsewhere before either action if you might
need the removed data.

## Restore versus application rollback

Restore replaces the active profile with a snapshot; it is not a merge. Anything
created or changed after that snapshot can be lost, including Study history,
settings, plans, marks, certifications, training and documents. An older backup
without a feature's records can restore that feature to an empty collection.

This source implementation uses **schema 14**, preserving saved Study and historical Exam answers after individual question deletion. Removed questions no longer receive current learning credit or practice. Schema 13 introduced Exam workspace protection; durable Study-mistake composition passes and explicit choice order remain. Applications limited to schema 13 or earlier cannot open a schema-14 profile. Original upgrades are explicitly offline: stop every previous DLMS service, WSGI worker, and other application using the exact data root. Verify those processes are stopped, then run the new binary (or source app) with `--upgrade-history-offline` and the same `QUIZAPP_DATA_DIR` configuration. The command additionally checks the normal port 9001, but cannot detect every arbitrary WSGI port or namespace. It verifies a portable pre-upgrade backup, migrates the database, and exits without launching the server. Restart normally only after success. Desktop Local performs this only in its protected backend; if older pending recovery blocks it, return to the previous Desktop version, settle the work and close normally before retrying. Compatible older backups can be upgraded by the
supported staged restore flow, but an older application must refuse an upgraded
database. Replacing the binary alone does not undo a database upgrade.

To roll back safely: stop DLMS normally; preserve the upgraded profile and a
current backup separately; use the compatible older application and a separate
supported data root; restore a verified **pre-upgrade backup** through that
application; verify records/documents before choosing it as the working profile.
This loses changes made since the old backup. Keep the upgraded folder and Desktop browser storage separately; the previous version must restore into a separate supported data folder rather than overwrite the upgraded profile or edit its ownership marker. Do not edit schema numbers or
manually copy individual tables to bypass compatibility checks.

## Clear saved results only

This action does **not** create an automatic backup. It preserves durable Study
history and Learning Intelligence evidence; it is not a learning reset.

Under **Settings → Reset & Remove**, **Clear Saved Results from Database and
Dashboard** removes completed attempts, their saved answers, and
missed-question History. The quizzes remain in the Quiz Library.

This is narrower than resetting Learning Intelligence. Existing learning-event
evidence remains, so Learning Intelligence can still reflect activity even
after the attempt list has been cleared. If your goal is to reset Mastery,
recommendations, diagnostics, and review schedules, use the separate Learning
Intelligence reset instead.

The browser asks for confirmation. The removal is not reversible through the
normal interface unless the old data exists in a backup.

## Reset Learning Intelligence

**Reset Learning Intelligence** clears the recorded answer evidence used for
Mastery, recommendations, diagnostics, and scheduled review. Its derived
Learning Intelligence and review-schedule results begin again with no evidence.

It preserves quizzes, questions, concepts and tags, Study Packs, application
settings, completed attempt records, missed-question History, imported source
content, and backup archives. DLMS creates a safety backup before the reset. Factual Study history and
completions remain, but cannot repopulate cleared learning estimates after
restart or restore. Historical coverage is distinct from fresh evidence.

Use this only when you deliberately want to start DLMS's learning measurements
over. It is not necessary simply because a quiz score was disappointing.

## Delete Study History

This separate confirmed action deletes factual Study sessions, responses,
completions, preserved legacy Study responses and Study learning evidence.
Exam attempts/evidence, quizzes, settings, plans and certifications remain.
DLMS creates a safety backup first. Old queued Study requests are invalidated;
reload open Study tabs before starting again. Recovery requires restoring a
backup containing that history; resetting estimates cannot recreate it.

## Reset the Quiz Library and results

This also removes factual Study sessions/responses, legacy Study responses and
learning evidence. Certification/training records and saved plans remain, though
removed quiz targets become unavailable.

**Reset Quiz Library & Results** removes the published quiz collection and its
related records: questions and choices, generated quiz page data and assets,
quiz logos, attempts and missed-question History, concepts and learning events
tied to the questions, and Quiz Library organization records.

It preserves reusable source areas and configuration, including installed
Study Packs and Content Packs, PDF & Image Import banks and drafts, Law Study
content, settings and backgrounds, and existing backup archives. DLMS creates
a safety backup first. Saved marks remain as unavailable records after their
source quizzes are removed; they are never attached to replacement questions.

Because saved source banks and packs remain, you may be able to generate new
quizzes from them later. Those new quizzes are not restorations of the deleted
quiz identities or their History; use a backup if you need the original
published state.

## Clear imported or source content

**Clear Imported / Source Content** removes reusable material used to create
activities, including non-protected Content Packs, PDF & Image Import question
and terminology banks, PDF and image-builder drafts,
temporary uploads, and import/staging content. Protected packs remain.

Unfinished External AI and OCR Matching reviews are preserved by this cleanup;
their normal temporary lifetime still applies.

Already-published quizzes are preserved. Before a removable Content Pack is
deleted, DLMS copies dependencies needed by existing quizzes into quiz-owned
storage where required. This keeps those quizzes usable; it does not preserve
the removed pack or source bank as reusable material.

DLMS creates a safety backup before clearing the source content.

## Reset application settings

**Reset Application Settings** removes the saved portal configuration and
custom background, then recreates current defaults. This resets:

- the theme, Dashboard title, and background;
- independent dashboard/sidebar visibility, certification feature/count/order preferences;
- Parsing options;
- External AI helper, provider, URL, and prompt-template settings;
- the Application Lifecycle preference; and
- Quiz Library folder definitions and hidden-folder settings; and
- Learning Scope exclusions (all folders become included again).

Quizzes and their existing folder assignments remain. A folder still assigned
to a quiz can continue to appear from that assignment, but empty custom folders
and saved hidden-folder state are lost. Quizzes, History, Study Packs, Content
Packs, PDF & Image Import banks, Law Study content, and backup archives are
otherwise preserved. Learning evidence and schedules are also preserved; they
are used again when the folders return to Learning Scope.

DLMS creates a safety backup first. Prefer an individual settings page when
you only want to change one category.

## Reset DLMS to a fresh state

This includes certifications, training, documents, renewal history, plans and marks.

**Reset DLMS to Fresh State** removes essentially all active user and runtime
data, including quizzes and generated pages, database records and History,
learning evidence, packs and source banks, Law Study content, drafts and
assets, and saved settings. DLMS then recreates the empty folders, database,
and default configuration it needs to continue running.

Existing backup ZIPs in the DLMS backup folder are preserved, including the
safety backup created before this reset. The installed executable or source
files are not removed. After the reset, the browser that performed it clears
its unfinished-quiz checkpoints.

Use this only when you want a first-run workspace but still want recovery
backups kept inside DLMS.

## Permanently remove DLMS data

**Desktop Local:** the native action is **Remove selected disposable profile…**.
Check its profile and warnings; this preview retains an external intentional-
removal record and synthetic recovery copy. The selected profile name is **not
recreated automatically** on relaunch. Preserve the record and follow supported
new-profile/recovery guidance; do not remove it to force a fresh launch. The
application payload remains installed. This destructive preview action is for
purpose-built disposable data, not a normal uninstall or personal-data cleanup.

**Browser-based DLMS/server:**

**Remove DLMS Data from This Computer** is the broadest and least recoverable
data action. It deletes the verified DLMS application-data directory—including
quizzes, History, settings, packs, source banks, drafts, assets, caches, and
all manual or safety backup ZIPs stored there—and then shuts down DLMS.

It does not uninstall the DLMS executable or remove source files. Launching the
browser-based application again creates a new empty data directory. That promise
does not apply to Desktop's intentionally removed profile.

To enable the action, type the exact phrase shown by the page:

```text
REMOVE DLMS DATA
```

Then accept the final confirmation. The action creates no automatic recovery
backup. Before continuing, download or copy every backup you want to keep to a
location outside the displayed DLMS data directory. Normal DLMS behavior
cannot undo the removal.

## Rebuild all quiz pages

**Rebuild All Quiz Pages** is an occasional maintenance and recovery tool. You
normally do not need to run it after updating DLMS. Use it only when DLMS
specifically instructs you to refresh generated quiz pages, when existing quiz
pages look stale or inconsistent with the current quiz interface, or when the
generated page files need repair.

The canonical saved quiz records remain the source of truth. Rebuild regenerates
only the derived playable HTML and JSON. It does **not** change:

- questions, choices, answers, or correctness;
- quiz IDs or question IDs;
- concepts or question lineage;
- Quiz Library identity, folders, or ordering;
- source or provenance details; or
- scores, attempts, learning events, History, or other learning evidence.

To run it:

1. Open **Settings → System Tools**.
2. Read the maintenance description and choose **Rebuild All Quiz Pages**.
3. Confirm that you want to rebuild all registered quiz pages from saved quiz
   data.
4. Wait for the live status to report the number rebuilt and the number that
   failed.

![System Tools card explaining the occasional Rebuild All Quiz Pages maintenance action](images/UM-27-rebuild-all-quiz-pages.png)

Each quiz's derived files are replaced safely. If one quiz cannot be rebuilt,
DLMS keeps that quiz's previous page files, continues reporting the overall
result, and leaves canonical quiz data unchanged. Read the per-quiz problems shown below the status. They identify affected quiz
IDs and suggest checks such as disk space, write permissions, or saved quiz data.
If a problem persists, report the quiz ID and DLMS version; do not send private
study content unless you choose to. A connection failure means the result could
not be confirmed, so some pages may already have been rebuilt.

## Other System Tools

**Image Study Editor** appears beside the rebuild action because it is an
advanced content tool, not because it repairs quizzes. It edits pack-owned
image-study metadata and is documented in
[Matching, Terminology, and Image-Based Content](11-matching-terminology-and-image-based-content.md#refine-images-and-clickable-regions).
Do not open it as a general reset or page-repair step.

## A safe maintenance sequence

When you are unsure what to do:

1. Record the exact problem and any displayed error.
2. Avoid deleting the affected source or repeating a failed import.
3. Create and download a backup if DLMS is otherwise operating normally.
4. Use the narrowest repair or reset whose stated scope matches the problem.
5. Read the confirmation and preservation details before proceeding.
6. Keep the backup until you have verified the result.

See [Troubleshooting](18-troubleshooting.md) for symptom-based guidance before
using a destructive tool.

## Administrator notes: storage and isolation

Backup creation uses an exclusive temporary file and atomic, non-replacing
hard-link publication. Same-second and simultaneous successful requests produce
distinct snapshots; existing backups are never replaced. The backup filesystem
must support hard links. An unsupported filesystem fails safely: retain earlier
backups and use a supported writable location rather than bypassing validation.
See [release verification](../RELEASE_VERIFICATION.md) for platform acceptance.

For disposable recovery checks, the supported `QUIZAPP_DATA_DIR` environment
variable selects an absolute dedicated data root. Set it **before launching**;
use separate HOME/XDG config/cache paths and verify the application bind. The
supported launch options include `--host 127.0.0.1` and `--no-browser`; DLMS uses
port 9001, not a supported `--port` override. Do not point a test at a normal
profile or start it on an occupied production port. This is administrator guidance,
not a request to change working settings.

Restore rejects unexpected SQLite executable schema before migration writes,
as well as unsafe archive paths, resource limits and incompatible data. Never
strip a rejected trigger or manually install a rejected database. Preserve the
original backup and follow the reported validation/recovery state. This check is
not authentication of a backup or protection from every database-engine flaw.

Scoped resets have a safety backup, but do not promise automatic rollback if the
reset itself partially fails. Keep the backup and inspect the stated outcome
before retrying. **Clear Saved Results** and **Remove All DLMS Data & Shut Down**
have no automatic backup. The latter deletes backups inside the data root.

A failed scoped reset may have applied some changes before an error. A safety
backup is a recovery point, not a promise of automatic rollback. Preserve the
message and recovery files and use the supported restore flow only after checking
which workspace is active.

### Administrator note: snapshot coordination

Run one DLMS server process per data profile. Updated processes coordinate
snapshot capture through a stable hidden lock file beside the data directory;
the profile's parent must be writable and the filesystem must support file
locking. Do not delete that lock file while any process may use the profile.
It contains no learning data and is not restored from the backup. This does not
make multiple normal writers, older binaries or external file editors safe.

Backups use a private database/file copy before ZIP compression. Snapshot lock
acquisition is bounded to five seconds; a busy database snapshot has a separate
30-second deadline. Safety backups inside reset/restore use the same boundary.
Low space or unsupported hard-link publication fails without replacing earlier
backups. Keep verified recovery copies outside the live profile. Native package
and filesystem acceptance are separate from source tests.
