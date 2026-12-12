# DLMS 3.3.2 | Post-release experience audit

**Product quality: 9.41/10 · Mature product: 9.07/10**  
December 12, 2026 · Original and the shared learning application · Desktop evidence reported separately

**Verdict: The learning workflow is ready for everyday use. The clearest problem is finding the right download.** Someone following the stable release links gets 3.3.2. Someone starting at the repository home page can reasonably choose an older build. The packaged Fedora walkthrough found no blocking failure, wrong grade or lost answer. That result is narrower than a guarantee about all nine packages.

The strongest gains since November are the repaired exam pause and grading behavior, better keyboard handling, and restored confidence in regression checks. The biggest deductions come from conflicting documentation and small but repeated interruptions when starting a quiz or editing training. The maturity score places much more weight on the cost of maintaining this code over time.

**Stable releases:** [Original, all five packages](https://github.com/drakahari/DLMS_next/releases/tag/v3.3.2) · [Desktop for Windows](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.2-windows) · [Desktop for macOS](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.2-macos) · [Desktop for Linux](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.2-linux)

> **Publication note:** This report preserves the observations and ratings from the audit run. Finding 1's repository front-page links have since been corrected in [PR #38](https://github.com/drakahari/DLMS_next/pull/38). The published application artifacts and ratings were not changed.

## What a learner actually encounters

The audit used the released Fedora 44 Original executable, an empty disposable profile and headless Firefox at 1366 × 768. The package digest matched the independently downloaded public file. No existing learning records were used.

1. **Start and import.** Build Quiz → Paste questions → bundled `sample_quiz.txt` → preview → Build → Library → Open brought in all ten questions. The preview cleaned text; it did not show the questions as parsed.
2. **Study by keyboard.** Tab and Enter selected an intentionally wrong answer. Its label conveyed “incorrect” without relying on color. Focus stayed visible, one response was saved and reopening showed partial work. The feedback was present but required scrolling on this screen.
3. **Interrupt an exam.** With the timer paused, five keyboard inputs did not change answers or the clock. Reopening restored the pause. Enter dismissed the overlay, restored focus to Pause and resumed the timer.
4. **Submit and check the record.** After confirmation, one correct answer and nine blanks produced **1/10 and nine missed questions**. Results, History, Review and the stored attempt agreed. In a separate run, one wrong answer and nine blanks produced 0/10 and ten misses. They were different trials.

## Confirmed findings, in priority order

| Priority | Observation | Effect and acceptance criterion |
|---|---|---|
| 1 · Moderate | At review time, the [public README](https://github.com/drakahari/DLMS_next/blob/main/README.md) called 3.3.1 stable and directed visitors to Original RC1 or Desktop Preview 1. The [tagged README](https://github.com/drakahari/DLMS_next/blob/v3.3.2/README.md) described qualification as pending and referenced older downloads. | A new visitor can install the wrong edition or version. The homepage should identify 3.3.2 and route each OS to the stable pages above. This is **not** a wrong version in the binaries. All five Original archives contained the correct 3.3.2 README and sample. |
| 2 · Moderate for repeated use | Saving an edit from a filtered Training Library drops search, year and sort. | A user checking several certificates has to rebuild the view after every edit. Return to the same controls and reevaluate the edited record. The saved data and totals were correct. |
| 3 · Low | Paste questions promises “preview parsing”; the next screen explicitly says “This previews text cleanup, not parsed questions.” | A learner can mistake cleaned text for validated answer keys. Both screens should describe the same step. No parser failure was observed. |
| 4 · Low | A blank profile says “Welcome back,” offers sequence guidance and leads with Browse Quiz Library before there is anything to browse. | A first-time learner should see how to try the included quiz. The empty library has a visible Build Quiz action, so this is extra navigation, not a dead end. |
| 5 · Low, viewport-specific | In the default Study view at 1366 × 768, the fourth choice crossed the bottom edge and “Not quite” and Next were below it. | Keyboard focus was clear and scrolling exposed the content. The issue is noticing feedback, not missing content. Check its visibility after answering at laptop height. |

**Reproducing the training issue.** In an isolated application form test, four synthetic courses were filtered by Pine, completion year 2026 and oldest first. Only Classic and Delta appeared. Editing Classic from 30 to 35 minutes and attaching a restricted PDF returned HTTP 303 to `/certifications/training?saved=1` and showed all four newest first. Returning to the filtered URL restored the two rows in the correct order, showing **1 h 5 min filtered versus 2 h 5 min overall**. The second PDF page previewed and the original download matched byte for byte. The edit link and return path do not carry view state. Training Help explains the records, not these browsing controls.

**Scope of findings.** These are present-day observations. No newly introduced failure was established by replaying identical older binaries. The scores reflect current evidence rather than assuming each issue first appeared in 3.3.2.

## Two historical scorecards

These are the [original rubric definitions](https://github.com/drakahari/DLMS_next/blob/v3.3.2/docs/audits/2026-10-08/scorecards.md), with the [October 9 reassessment](https://github.com/drakahari/DLMS_next/blob/v3.3.2/docs/audits/2026-10-09/README.md) and the saved November review of 3.3.1 at `eb8327d` as comparators. The historical unit is a local-first, single-user Original application and its shared behavior, **not** an average of OS packages or a separate historical rating for Desktop. The previous review treated several visual and user-experience judgments as provisional.

Values are judgments out of ten, not percentages of correct answers. Each contribution equals category mark × weight ÷ 100. Δ is the change from November. H means strong direct evidence for the inspected behavior; M means more limited coverage or an interpretive judgment. Prior totals are reconstructed from their category marks. Three decimals expose the arithmetic, not measurement precision.

### A. Historical product quality

| Category | Weight | Oct 9 | Nov | 3.3.2 | Δ Nov | Points | Why this mark · confidence |
|---|---:|---:|---:|---:|---:|---:|---|
| Product maturity / feature completeness | 15% | 9.6 | 9.6 | **9.7** | +0.1 | 1.455 | The learning loop now includes practical completion-year and provider lookups. Editing interrupts that flow. H |
| Core workflow reliability | 15% | 9.5 | 9.5 | **9.6** | +0.1 | 1.440 | The packaged exam stayed paused through recovery, then saved the intended attempt. Mixed-question cases passed separately. H |
| Data integrity / failure safety | 15% | 9.3 | 9.5 | **9.6** | +0.1 | 1.440 | Stored hotspot targets now govern grading and review. Old records without geometry cannot be reconstructed. H |
| Security / trust-boundary quality | 10% | 9.0 | 8.4 | **9.0** | +0.6 | 0.900 | Updated dependency pins and server-side grading reduce known concerns. No fresh advisory clearance. M |
| Backup / restore / recovery engineering | 10% | 9.4 | 9.6 | **9.6** | 0.0 | 0.960 | A focused recovery preserved evidence and historical time. Strong release round trips, not all failure modes. H |
| UX / usability | 10% | 9.3 | 9.3 | **9.2** | -0.1 | 0.920 | Fast repeat use, but filter loss, ambiguous preview and a crowded first study screen cost time. M |
| Visual consistency / polish | 5% | 9.6 | 9.6 | **9.6** | 0.0 | 0.480 | Clear answer states and focus within a consistent layout. No basis for a higher mark across all themes. M |
| Accessibility | 5% | 8.8 | 8.8 | **9.1** | +0.3 | 0.455 | Keyboard focus survives redraws and pause. More assurance than November, not assistive-technology acceptance. M |
| Testing / regression confidence | 5% | 9.5 | 9.1 | **9.5** | +0.4 | 0.475 | Firefox blockers addressed, targeted exact-output and behavioral tests added. Native coverage varies. H |
| Documentation / Help quality | 5% | 9.6 | 9.7 | **8.8** | -0.9 | 0.440 | Correct packaged guidance conflicts with the public front page. Training Help lags its filters. H |
| Packaging / release readiness | 3% | 9.0 | 9.2 | **9.3** | +0.1 | 0.279 | Stable identities and matching receipts; platform prerequisites still hinder first launch. M |
| Architecture / maintainability | 2% | 8.1 | 8.1 | **8.1** | 0.0 | 0.162 | Clear grading ownership alongside large shared entry, style and test files. M |
| **Weighted total** | 100% | 9.337 | 9.318 | **9.406** | +0.088 | **9.406** | **9.41/10** |

**9.34 → 9.32 → 9.41.** Relative to November, the largest weighted changes were trust boundaries (+0.060), regression confidence (+0.020), and documentation (−0.045). The net increase is small. A newly inspected platform does not itself earn a higher mark.

### B. Mature product

| Category | Weight | Oct 9 | Nov | 3.3.2 | Δ Nov | Points | Why this mark · confidence |
|---|---:|---:|---:|---:|---:|---:|---|
| Product Quality | 15% | 9.5 | 9.5 | **9.6** | +0.1 | 1.440 | Dependable Study, Exam and Review, plus easier portfolio browsing. H |
| Engineering Confidence | 15% | 9.3 | 9.1 | **9.5** | +0.4 | 1.425 | Repeatable regressions for corrected behavior and reliable retry evidence. Platform exceptions remain. H |
| UX / Usability | 15% | 9.1 | 9.1 | **9.0** | -0.1 | 1.350 | Low friction once a quiz is loaded; the first visit and repeated training edits cost extra navigation. M |
| Maintainability | 15% | 8.1 | 8.1 | **8.1** | 0.0 | 1.215 | A change to a shared workflow still requires reading large, interdependent files. M |
| Security / Data Integrity | 15% | 9.1 | 8.8 | **9.2** | +0.4 | 1.380 | Better handling of grade authority and restricted evidence. No complete dependency reassessment. M |
| Accessibility | 10% | 8.6 | 8.6 | **8.9** | +0.3 | 0.890 | Useful focus and pause changes; viewport and screen-reader limits remain. M |
| Release Engineering | 10% | 9.0 | 9.2 | **9.3** | +0.1 | 0.930 | Checksums, application identity and packaging deltas are traceable. Installation trust differs by OS. M |
| Documentation / Sustainability | 5% | 9.5 | 9.6 | **8.8** | -0.8 | 0.440 | Useful contributor and recovery records, but two stale entry points can send users to older builds. H |
| **Weighted total** | 100% | 9.000 | 8.950 | **9.070** | +0.120 | **9.070** | **9.07/10** |

**9.00 → 8.95 → 9.07.** Engineering confidence and security/data integrity each contributed +0.060 versus November. Maintainability carries 15% here instead of 2%, so the same 8.1 matters substantially more. Do not average the two totals.

## Which repairs held up?

| Issue from the previous audit | Evidence for 3.3.2 | Limit |
|---|---|---|
| 1. Keyboard input during pause | Fresh packaged Firefox run held answers, focus and timer through recovery. | Not every native WebView. |
| 2. Hotspot grading | Fresh saved-target tests agreed with missed review, including circle boundaries without rounding and a mixed multi-select exam. | Old attempts without geometry cannot supply missing spatial evidence. |
| 3. Study prompt accuracy | Shared builder and retained exact-text tests cover selected choices, once-only feedback and withheld answers for incomplete selections. | No external AI submission. |
| 4. Focus after an answer | Fresh keyboard flow and retained multi-select, matching and hotspot regressions support the change. | No full screen-reader study. |
| 5. Mac version fields | Released Desktop uses visible 3.3.2 and numeric build 3. | This is not the rejected build 2 image. |
| 6. Mac handoff | Release materials identify the current application and replacement guide. Older shared dependency archive names identify inputs, not the installed version. | Public README mismatch is a separate issue. |
| 7. Literal dollar text | The missed-question builder uses a callback. Retained single and bulk checks preserve `$$15` and `$&` literally. | Not a fresh end-to-end provider test. |
| Training Library | Completion year, search, sorting, unique course totals and unchanged credit records have focused coverage. | The edit return loses the view, as above. |

## Desktop and platform confidence

The release records accounted for **45/45 assets** (14 Original, 13 Windows Desktop, 11 Mac Desktop, 7 Linux Desktop). All **nine application downloads** were independently hashed. A hash confirms identity, not what happens after launch. Except for the fresh Fedora Original run, the platform evidence below comes from retained qualification records, not nine new installation sessions.

| Distribution | What is supported by evidence | What remains bounded |
|---|---|---|
| Original · Fedora 44 | Fresh learner walkthrough above. Retained OCR, backup/restore and a separate 1/4 attempt with misses 2–4 after reopening. | Not a Fedora 45 or universal Linux rating. |
| Original · Ubuntu 24.04 and 26.04 | Isolated container checks for import/export, OCR, persistence, backup and upgrades from earlier profiles. | Fedora host kernel, not independent Ubuntu graphical sessions. |
| Original · Windows 11 | Native FM16 About, quiz exchange, image/PDF OCR, backup, restore and progress after restart. | No repeat physical Windows session in this review. |
| Original · Apple Silicon ZIP | Native checks and packaged workflows supported by retained Mac records. | Same first-download caveat as the DMG. |
| Desktop · Linux AppImage and managed archive | AppImage launch through FUSE and extracted paths, relocation and separate profile handling. Local restore/reopen and a disposable Server round trip. | Some checks used HTTP rather than every GUI menu. Reapplying the same retained managed release ID was refused. |
| Desktop · Windows Setup | Isolated VM upgrade from Preview to stable preserved distinct 0/1 and 1/1 attempts. Reinstallation and launch links checked. | Requires .NET Framework 4.8 and machine-wide Evergreen WebView2 155.0.4283.45 or newer. SmartScreen behavior not established. |
| Desktop · Apple Silicon DMG | Replacement build 3 and Mac native checks reported. Both Mac packages are ad hoc signed, not notarized. | macOS offered app-specific approval on the quarantined downloads. A fresh Finder launch after approval was not independently observed. |

**Local and Server are distinct.** Local uses the selected machine’s profile. The Linux Server check used a disposable loopback server, left local learning data alone and returned to Local. Switching modes is not synchronization. This is not evidence that a real production server, network interruption or every remote menu was exercised on each OS.

## Evidence and confidence boundaries

- **Fresh source checks:** 9/9 focused checks passed in the release Python environment. Three covered restricted certificate files, preview/download and form behavior. Six covered Training browsing, renewal backup with documents and historical time, three hotspot scenarios and wrong-to-correct Study retry. Synthetic RC4-128, AES-128 and AES-256 fixtures distinguish restrictions without an opening password from a locked document. This resolves the earlier fixture problem for that source environment, not every packaged runtime.
- **Retained suite:** The stable integration recorded 3,743 non-browser and 415 Firefox passes. These were not rerun in full or added to the nine. The earlier browser timing cases have targeted corrections. A separate proxy problem with a synthetic test hostname was a test-environment issue, not a learner-facing fix. Five-theme choice-label checks at 420 and 1,280 pixels do not cover all pages.
- **Maintenance:** The lock moved Pillow from 12.3.0 to 13.0.0 and pypdf from 6.20.1 to 6.21.4. Independent dependency checks are defined, but this was not a fresh security scan. Centralized grading helps consistency. The 7,171-line application entry point, 16,329-line stylesheet and 19,139-line critical-workflow suite make changes harder to review. File size is not itself a defect.
- **Excluded:** Real learner profiles, production services, physical printing, exhaustive device and theme coverage, large-profile performance, formal accessibility conformance and third-party source-license certification. No release files, settings, repo contents or application data were changed by this audit.

### Traceability

Shared application: [06416f4](https://github.com/drakahari/DLMS_next/tree/06416f473814b7860063d96b7e88b6f500d7e1d7). Windows Desktop uses a [five-file packaging/test child](https://github.com/drakahari/DLMS_next/compare/06416f473814b7860063d96b7e88b6f500d7e1d7...40f7f11e5be8a15cc8d60f06c2843515f397d633), not a separate learning implementation.

- Onboarding and paste: `templates/dashboard/index.html:126`, `static/dashboard-activity.js:92`, `templates/quiz/upload.html:118`, `templates/quiz/paste-preview.html:32`.
- Training: `templates/certifications/workspace.html`, `dlms/routes/certifications.py:226–227`, `static/help-certifications.html#training`.
- Scoring and prompts: `dlms/services/attempts.py:426–456,548–600`, `static/script.js`, `static/review.html:520`.
- Tests: `tests/test_certifications.py`, `tests/test_certificate_preview.py`, `tests/test_hotspot_preservation.py`, `tests/test_study_sessions.py`, `tests/browser/test_critical_workflows.py`.

### Public download fingerprints · SHA-256


```text
DLMS-Desktop-3.3.2-managed-linux-x86_64.tar.zst
02c19a53d03b0b0f98c07412d4f355a40522cd6ae99399af5afc6bee19abe5e3

DLMS-3.3.2-fedora44-x86_64.tar.gz
6df59e1a7e4e87b063434830c45408c4a82a5e82bd8039904af025c6aca5ffdb

DLMS-Desktop-WebView2-Windows-x86_64-windows-332-stable1-Setup.exe
ad2ee17dc6bb3a0a62fa275b523263655a1bbe5d3ff7bf82fd703aca572f956e

DLMS-3.3.2-macos-arm64.zip
c800d8e296c5ccc45f5d646d1d28a11bead72f1b90e0e773d5d120cf1b27a91f

DLMS-Desktop-3.3.2-macos-arm64.dmg
4cb00c97f079a5d6e794dec3002bd0f46c457be175db5ccbb4209f65a35036ac

DLMS-3.3.2-ubuntu26.04-x86_64.tar.gz
399cb2bd50198843a4449804b477d30004b7bb0a6d8a7a316d529039753d2a82

DLMS-3.3.2-ubuntu24.04-x86_64.tar.gz
91ef9fc789ace2027922a776391d37fe596fcb5b05f0078f05dc048462d2823f

DLMS-3.3.2-windows11-x86_64.zip
8e1439dab2ab4fa2c9c0d329b879f9ab63ed7c84a97b35cfb2cd09324ecffc9a

DLMS-Desktop-3.3.2-linux-x86_64.AppImage
07db9c20b07c916a5c349179072d0f85253753345efa24ca57e01890bbdb8415

```
