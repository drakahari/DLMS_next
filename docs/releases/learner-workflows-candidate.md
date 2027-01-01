# DLMS learner workflow candidate

The [3.3.4 candidate notes](3.3.4-candidate.md) describe the provisional
Original and Desktop source. Native qualification is pending. Current stable
download links and older release notes still apply to the versions they name.

## Changes for candidate review

| Area | What to verify in Original and Desktop |
| --- | --- |
| Narrow navigation | Tab reaches the visible navigation button instead of hidden drawer controls. Enter opens the drawer and moves focus inside. Escape closes it and returns focus to the button. At wider sizes, the sidebar keeps its regular keyboard order. |
| Study continuity | Reopen a saved Study session after a title-only edit or a rebuild that leaves the playable questions unchanged. The candidate keeps compatible progress; it does not repair an already incompatible checkpoint or rewrite history. |
| Exam results | Edit the quiz in another tab during a browser Exam. Confirm that the old tab retains its answers and refuses a new save against the changed quiz. Check that saved scores and original missed-answer text remain intact. |
| Diagnostics | Compare a saved response before and after editing the question. Confirm that changed wording is excluded from current confusion pairs and the omission explained. Also test a pre-upgrade stale Exam as described in the candidate notes. |
| Marked questions | Select the first page, then activate **Next page** while eligibility updates. Check pointer and keyboard navigation, retained selections and export across both pages. |
| Build and start | On **Build Quiz**, **Import PDF or images** takes you directly to the import page. A saved, playable quiz in the editor offers **Start Study** or **Start Exam**. Save any changes first. If DLMS finds interrupted work, recovery still takes priority. |
| Review Study mistakes | Choose **Review missed Study questions** from Quiz Library or Study History. On an eligible quiz card, that action starts with that quiz selected. Check the source selection before creating a Mixed Quiz; Exam attempts still have their own review in Exam History. |
| Focused review | Smart Review and **Study concept** show the saved quiz name and a **Start Study** action. When Smart Review cannot find qualifying material, alternatives lead to Quiz Library or Learning Scope. |
| Optional sequence navigation | If a fully reviewed regular quiz is edited, the Dashboard can offer **Continue to next quiz** when the next quiz is eligible. Opening it neither completes the changed quiz nor earns credit. |
| Question-bank PDFs | Review can recognize structured choices such as `A)` and some unambiguous answer shorthand. Conflicting answer markers are left for review, not silently used as the key. |
| Answer review | Check signs, decimal places, punctuation, multiple answers and per-choice feedback. Reject duplicate choices before publication. A rejected save must preserve the other rows, answer order, notes and exclusions for correction. |
| PDF interpretation | When **Review & Repair** offers another interpretation, switch between **Question bank** and **Glossary / terminology** without uploading the source again. Unsaved review edits do not follow the switch. |

Read the [user manual](../user-manual/README.md) for the current stable
workflows and [PDF guidance](../user-manual/10-pdf-smart-pdf-and-ocr.md) for the
review and bank-saving steps. Older screenshots illustrate the relevant
workflows and may not show the candidate controls.

## Build and replacement handoff

Use the final reviewed shared application commit for all candidate builds.
Keep the application commit and any platform-specific packaging commit distinct
in the build record. Do not reuse old payloads under new filenames or present
source/browser results as native installer qualification.

Follow [release verification](../RELEASE_VERIFICATION.md) and the approved
native recipes for each selected target. The
[3.3.3 handoff](3.3.3-stable.md) is a historical reference: do not reuse its
version, tags, build IDs, hashes, or acceptance results for this candidate.

Before changing a public download link or release note:

1. Record the exact clean source and packaging revisions, tool and dependency
   versions, target, build identifier, artifact hashes, notices and
   corresponding source materials.
2. Run the shared automated suites against the integrated candidate. Use
   disposable profiles to verify the relevant workflow changes and the
   existing import, Study/Exam, save, backup, restore and restart paths.
3. Independently qualify each native package on its OS. Check an existing
   profile upgrade and clean first launch separately; for Desktop, verify
   Local and an isolated compatible Server independently. Confirm the native
   file chooser, cancellation and the correct application version in About.
4. Confirm each published artifact against its independent checksum and source
   record. Keep the existing download links until the coordinated set is
   qualified and available.

### Direct managed Fedora Desktop upgrade

Before approving a replacement, qualify a direct upgrade from Desktop 3.3.0
(`linux-330-combined-20261019`) to the candidate with no intermediate update.
Use a separate test installation of the managed one-folder package and a
fresh synthetic Desktop Local profile. Keep the same package format, profile
type, isolated launcher and data location throughout. Never open or copy a
live profile. The AppImage and Original have separate upgrade paths.

In 3.3.0, create a quiz, save a partial Study session and a scored Exam with
a missed answer, and back up the test profile. Quit cleanly. Upgrade through
the managed replacement workflow, launch, and verify the library, Study
progress, score and original answer text. Save new progress, quit, and reopen
through the same test launcher. Verify that both old and new work persist.
Record the two build identities, hashes and reopen results with native QA.
