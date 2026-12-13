# DLMS 3.3.3 | Post-release experience audit

**Product quality: 9.50/10 (+0.09) · Mature product: 9.20/10 (+0.13)**

December 13, 2026 UTC · Astra High · Original and the shared learning application, with separate Desktop findings

**Verdict: ready for everyday study.** The largest improvement is how little work a learner now has to repeat. A newcomer can try ten questions without finding a file. A returning learner can edit training without losing the filtered list. On a 1366 × 768 screen the sample now shows the result and Next together. All five practical findings from the [3.3.2 review](https://github.com/drakahari/DLMS_next/blob/a20e0ecebd36542bfb827f7eabe8a2271484d9d6/docs/audits/2026-12-12/README.md) passed their original checks. The most useful remaining fix is to keep the **Next page** link on Marked Questions from moving while the list loads.

No new blocking defect, wrong grade or lost response surfaced in the paths checked. This is not a guarantee across all installations. The scores cover the local-first, single-user product, not an average of nine downloads. The second rubric gives much more weight to maintainability, where the release made little change.

**Stable downloads:** [Original](https://github.com/drakahari/DLMS_next/releases/tag/v3.3.3) · [Desktop for Windows](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.3-windows) · [Desktop for macOS](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.3-macos) · [Desktop for Linux](https://github.com/drakahari/DLMS_next/releases/tag/desktop-v3.3.3-linux)

## What changed for a learner

The fresh replay used the released Fedora 44 Original executable from an archive matching the public SHA-256, a disposable profile, real headless Firefox, the default Purple & Gold theme and a 1366 × 768 viewport. Courses, answers and documents were synthetic. The comparison below keeps the previous finding numbers.

| 3.3.2 finding | 3.3.3 result | Evidence |
|---|---|---|
| 1. Front page pointed to older downloads | **Pass** | The [tagged README](https://github.com/drakahari/DLMS_next/blob/v3.3.3/README.md#downloads) and [merged homepage](https://github.com/drakahari/DLMS_next/blob/a20e0ecebd36542bfb827f7eabe8a2271484d9d6/README.md#downloads) each matched all nine app targets, four checksum files and four release pages. [PR #38](https://github.com/drakahari/DLMS_next/pull/38) had already corrected the previous homepage after that audit. [PR #41](https://github.com/drakahari/DLMS_next/pull/41) moved it to 3.3.3. This is a discovery fix, not a change to older binaries. |
| 2. Training Library lost filters after editing | **Pass** | Search by provider, completion year and oldest-first order survived Cancel, validation failure and successful Save. The list and both totals updated without reapplying filters. |
| 3. Paste implied a parsing preview | **Pass** | Build Quiz and Preview Text Cleanup agree. The learner is told to check the question count and answer keys after building. The preview does not certify the answers. |
| 4. Empty profile looked like a returning user | **Pass** | Home offered an editable sample. Home, prefill and preview each showed zero saved quizzes, questions, responses and registry entries. Only **Yes, Build My Quiz** created one quiz with ten questions. Returning Home after Study brought back the regular dashboard. This checks learning records, not absence of ordinary profile initialization. |
| 5. Feedback and Next fell below the fold | **Pass for the short sample** | Tab and Enter selected an incorrect answer. Focus remained visible, the label said “A. Ethernet. Incorrect.” and exactly one response was saved. With no scrolling, option D, feedback and Next ended at approximately 573, 637 and 715 CSS pixels. Four more Tabs and Enter reached question two. Long explanations can still scroll. |

**A realistic edit.** Four 30-minute courses gave two hours overall. Filtering for “Pine”, 2026 and oldest first returned Classic then Delta, one hour total. Cancel left both intact. A whitespace-only title triggered a clear validation error and retained the edited 35 minutes, with instructions to reselect the attachment. Fixing the title and saving a synthetic owner-restricted PDF returned the same two rows, **1 h 5 min filtered and 2 h 5 min overall**. Page two rendered and the downloaded document matched the original bytes. These are learning-time totals, not issuer-approved credits. A separate Linux Desktop check moved a course out of the selected year and correctly left the view empty.

## Remaining issues, in priority order

1. **Moderate, pre-existing: the Marked Questions paging link can move under the pointer.** The first [release Firefox run](https://github.com/drakahari/DLMS_next/actions/runs/49038399445) timed out in `test_marked_http_paging_selection_and_full_download`. In a captured failure the practice and Anki counts finished loading, shifting the link down. A click at y=562 landed on the final question while Next page now began near y=602. No request for page two reached the server. This is evidence of a missed click, not a failed export or a lost record. Focused reproduction timed out once in four trials on 3.3.3 and four times in eight on 3.3.2. These small samples establish recurrence, not a user failure rate or a measured improvement.

   **What would close it:** reserve space for the counts or keep pagination stationary. Check an immediate click and a settled click, selection across pages and full download. The failed Firefox partition passed on the same frozen revision on retry. Waiting for the counts and a stable target passed four focused runs. The separate test change on the default branch in #41 does not alter the released application or eliminate the movement.
2. **Low: the first sample takes a long keyboard route.** Linear keyboard navigation took 23 Tabs to reach the sample from a fresh dashboard. This is not a keyboard trap. A visible-on-focus skip link to the main action would save a new learner the trip through navigation. Verify that it reaches the sample on a fresh profile and meaningful content on a returning one.
3. **Low: some tagged manual text still describes earlier versions as current.** The [introduction](https://github.com/drakahari/DLMS_next/blob/v3.3.3/docs/user-manual/01-introduction.md#L15-L18) and [feature reference](https://github.com/drakahari/DLMS_next/blob/v3.3.3/docs/user-manual/19-feature-and-format-reference.md#L158-L162) describe Original 3.3.0 and Desktop platform previews. Chapter 17 also uses the Linux preview label. The older chooser anchor still resolves. The current download matrix and bundled Getting Started guidance point to the right packages. The follow-up [PR #42](https://github.com/drakahari/DLMS_next/pull/42) corrected the default-branch manual after #41. This as-reviewed rating does not include that later edit. The archive and tagged text are historical snapshots, not live copies of the default branch.

## Scores and comparison

The two [historical rubrics](https://github.com/drakahari/DLMS_next/blob/v3.3.3/docs/audits/2026-10-08/scorecards.md) retain their category names, weights and scope. The 3.3.2 columns are the **as-reviewed** scores, not retrospective ratings of fixes made afterward. Each mark is a judgment out of 10 to one decimal. Weighted points = mark × weight ÷ 100. Totals are shown to three decimals for reproducibility, not to claim that level of certainty. Category changes are unweighted. **H** means high confidence for the stated evidence; **M** means moderate confidence because coverage is narrower or the assessment more subjective. Extra platform coverage alone earns no increase.

### A. Product quality

| Category | Weight | 3.3.2 | 3.3.3 | Change | Weighted | Rationale and confidence |
|---|---:|---:|---:|---:|---:|---|
| Product maturity / feature completeness | 15% | 9.7 | **9.8** | +0.1 | 1.470 | The sample closes the gap between an empty installation and a usable first quiz. It still asks the learner to build and open it. H |
| Core workflow reliability | 15% | 9.6 | **9.6** | 0.0 | 1.440 | The sample, study and edit paths complete reliably. Marked Questions can move under an early click. H |
| Data integrity / failure safety | 15% | 9.6 | **9.6** | 0.0 | 1.440 | One saved response, consistent grading against stored targets and correct time totals. No new guarantee for legacy data lacking geometry. H |
| Security / trust-boundary quality | 10% | 9.0 | **9.0** | 0.0 | 0.900 | The edit return uses a fixed local route and validated filters. No new assessment of all dependencies or trust boundaries. M |
| Backup / restore / recovery engineering | 10% | 9.6 | **9.6** | 0.0 | 0.960 | Evidence and historical time round-trip, stale edits are rejected and canary restores remove later data. Not every interruption was simulated. H |
| UX / usability | 10% | 9.2 | **9.6** | +0.4 | 0.960 | A clear start, honest preview, visible feedback and retained filters save repeated navigation. Keyboard access to the sample still takes effort. M |
| Visual consistency / polish | 5% | 9.6 | **9.6** | 0.0 | 0.480 | Focus, feedback and actions fit the short sample. The paging shift and limited theme coverage hold this steady. M |
| Accessibility | 5% | 9.1 | **9.2** | +0.1 | 0.460 | A keyboard user can now read the result and find Next at laptop height without scrolling. The long first Tab sequence matters. M |
| Testing / regression confidence | 5% | 9.5 | **9.5** | 0.0 | 0.475 | Targeted tests and a complete Firefox result support the release. A real timing sensitivity required a retry. H |
| Documentation / Help quality | 5% | 8.8 | **9.4** | +0.6 | 0.470 | Current downloads, Training Help and paste guidance agree with the app. Some tagged manual chapters contradict the stable edition labels. H |
| Packaging / release readiness | 3% | 9.3 | **9.3** | 0.0 | 0.279 | All nine download hashes and all four checksum indexes agree. Machine prerequisites and first-open trust remain material. M |
| Architecture / maintainability | 2% | 8.1 | **8.1** | 0.0 | 0.162 | Clear filter ownership, but deciding whether a profile is empty crosses storage, routes, templates and script state. M |
| **Total** | **100%** | **9.406** | **9.496** | **+0.090** | **9.496** | **9.50/10** |

The +0.090 comes from completeness (+0.015), usability (+0.040), accessibility (+0.005) and guidance (+0.030). The release makes familiar tasks easier, without evidence of a new grading, security or recovery capability.

### B. Mature product

| Category | Weight | 3.3.2 | 3.3.3 | Change | Weighted | Rationale and confidence |
|---|---:|---:|---:|---:|---:|---|
| Product Quality | 15% | 9.6 | **9.7** | +0.1 | 1.455 | The first quiz and follow-up training edits now form complete workflows. The Marked Questions list can still shift. H |
| Engineering Confidence | 15% | 9.5 | **9.5** | 0.0 | 1.425 | Independent package checks and regression tests agree. Timing and different native coverage keep confidence below a clean sweep. H |
| UX / Usability | 15% | 9.0 | **9.5** | +0.5 | 1.425 | Returning users keep context and new learners get a useful choice. The keyboard route and build step still add friction. M |
| Maintainability | 15% | 8.1 | **8.1** | 0.0 | 1.215 | Changes are scoped, but a small workflow still depends on several large shared files. M |
| Security / Data Integrity | 15% | 9.2 | **9.2** | 0.0 | 1.380 | Training allocation, restore safeguards and assessment behavior hold up. No wider reassessment that would justify an increase. M |
| Accessibility | 10% | 8.9 | **9.0** | +0.1 | 0.900 | The short-screen keyboard flow now works in place. Assistive-technology coverage and navigation efficiency remain open. M |
| Release Engineering | 10% | 9.3 | **9.3** | 0.0 | 0.930 | Version, application source, packaging delta and published bytes are traceable. Platform trust and installation constraints remain. M |
| Documentation / Sustainability | 5% | 8.8 | **9.4** | +0.6 | 0.470 | Useful in-app and repository guidance now reaches the current packages. Multiple copies of release wording still drift. H |
| **Total** | **100%** | **9.070** | **9.200** | **+0.130** | **9.200** | **9.20/10** |

Product quality adds 0.015, usability 0.075, accessibility 0.010 and guidance 0.030. Maintainability accounts for 15% here versus 2% in A. The changed workflow still spans profile checks, route handlers, templates and front-end behavior. This release improves how the product feels more than how easy it is to change.

## What was verified, by edition

**Source and downloads.** The [shared application](https://github.com/drakahari/DLMS_next/tree/b3e2c5d30fcb7c09ce9e2ba171a4df15e2556899) is the basis for Original and Desktop. [Windows Desktop packaging](https://github.com/drakahari/DLMS_next/tree/9bf6a2612579c735a0e9a39c2f273a2c388aed3e) is a direct child with a five-file packaging and test delta. Public download checks fetched and hashed all nine apps. Independent audit rehashes of the retained packages matched those public results and the build receipts. The four checksum indexes agreed with the file sets and receipt digests: 14 Original, 13 Windows Desktop, 11 Mac Desktop and 7 Linux Desktop assets, **45 in all**. This does not mean every source or notices companion was downloaded again.

**Content check.** Each Original package contained the expected README and sample file. Thirteen resources matched the frozen source byte for byte in all five Original packages and the two unpacked Linux Desktop payloads: the sample, three paste/build templates, dashboard and Training templates, three Help pages, stylesheet, two scripts and About. This checks what shipped, not whether every native window renders it well.

**Fresh source checks.** Twelve selected tests and two subtests passed in a disposable checkout. They covered starter opt-in and existing profiles, Training searches and filtered and unfiltered returns, shared allocations and scoped deletion, preservation of evidence and historical time, stale forms after restore, stored hotspot grading and missed review, mixed questions, partial feedback, answer order and completion retry. The [dashboard](https://github.com/drakahari/DLMS_next/blob/v3.3.3/tests/test_dashboard_customization.py), [certification](https://github.com/drakahari/DLMS_next/blob/v3.3.3/tests/test_certifications.py), [hotspot](https://github.com/drakahari/DLMS_next/blob/v3.3.3/tests/test_hotspot_preservation.py) and [Study](https://github.com/drakahari/DLMS_next/blob/v3.3.3/tests/test_study_sessions.py) test files describe the fixtures.

**Release evidence reviewed, not rerun in full.** The [shared checks](https://github.com/drakahari/DLMS_next/actions/runs/49038400320), [Windows checks](https://github.com/drakahari/DLMS_next/actions/runs/49038400408), [Desktop contracts](https://github.com/drakahari/DLMS_next/actions/runs/49038401730) and Firefox checks completed successfully, with the Firefox retry above. The short Study layout is scoped to Study, not Exam; the [browser tests](https://github.com/drakahari/DLMS_next/blob/v3.3.3/tests/browser/test_critical_workflows.py) also exercise light/dark and long, scrollable content. Test isolation and a dependency-count assertion were corrected before freezing the final source. Those corrections are separate from the post-release paging wait.

The table distinguishes native qualification of matching release files from the fresh learner replay. SHA-256 prefixes identify the checked app files; use the full release checksums for verification.

| Edition and target | SHA-256 prefix | What the evidence supports | Boundary |
|---|---|---|---|
| Original · Fedora 44 | `3fb9a2a86b9b` | Fresh keyboard, Study, Help and Training replay above. Release checks also covered launch, About, import/export, image and scanned-PDF OCR, restore and one answer after restart. | Headless Firefox, not physical assistive devices. |
| Original · Ubuntu 24.04 / 26.04 | `38be8ecaf8aa` / `00a47de133b9` | Both archive executables ran with fresh and upgraded profiles, as did Fedora. Backup restored the first quiz and removed the later test quiz. OCR and restart passed. | Ubuntu userspaces on a Fedora 44 kernel, not independent Ubuntu desktops or VMs. |
| Original · Windows 11 | `ec17091663d4` | Final ZIP launch, About, quiz round-trip, OCR, backup/restore and saved progress after restart passed. | No downloaded-file SmartScreen observation. |
| Original · Apple Silicon | `24f44f28faa1` | ZIP accepted on arm64, strict ad hoc signature verification passed. | Not notarized. Quarantined Finder first launch unverified. |
| Desktop · Windows 11 | `303cfaf343c3` | Local launch, OCR, backup and reopen using machine-wide WebView2; separate Server checks without a Local writer. Offline guest upgrade retained both attempts and scores. Shortcuts, uninstall and reinstall checked. | Unsigned. No SmartScreen determination or assurance without the required runtime. |
| Desktop · Apple Silicon | `e7b4b79f35e7` | Build 5, visible version 3.3.3. Mounted and copied app signatures verified. Separate packaged Local and Server acceptance. | Ad hoc signing is not notarization. Quarantined Finder first launch unverified. |
| Desktop · Linux AppImage | `6be9062067a4` | FUSE, renamed path, extracted AppRun, 3.3.2 upgrade and reopen. A real Local window on virtual X11 reproduced the sample, focused error and Next at 1366 × 768. An unavailable Server did not silently switch to Local. | Fedora 44 execution, not a physical Wayland or all-distributions check. |
| Desktop · Linux managed | `53de806a8d8f` | Installer, launcher, 3.3.2 upgrade, OCR, backup, persistence and the changed-year Training case passed. The manager correctly refused rollback after data changed. | The refusal protects newer work. Successful rollback of unchanged data was not established by that case. |

**Desktop is not another score.** Local uses its own profile. Server uses the selected server's application and records; updating a Desktop client does not update that server or synchronize Local data. Both Linux formats were checked against a disposable matching Original server. Server-side import, OCR, backup, restore and persistence were verified without a Local writer or altered Local files. Switching back showed the original Local answer. Modes were configured while closed, not by clicking through every selector and warning. The two Linux payloads shared 10,685 matching files and links. That supports common behavior, not identical installation experiences.

**Other limits.** The [Windows recipient notes](https://github.com/drakahari/DLMS_next/releases/download/desktop-v3.3.3-windows/RECIPIENT_MATERIALS.md) explicitly correct an older Pillow 12.3.0 reference to the shipped 13.0.0. File correspondence is not a legal opinion or a fresh dependency advisory review. This audit did not assess production deployments, large real profiles, every theme, screen readers, physical printing, external AI services or issuer acceptance of credits. It does not establish accessibility conformance or security certification.
