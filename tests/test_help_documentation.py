import ast
import glob
import os
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from PIL import Image

from tests._isolation import ensure_test_data_isolation
ensure_test_data_isolation()
import app as dlms
from dlms.routes import help as help_routes
from dlms.themes import THEME_REGISTRY, theme_groups


class HelpDocumentationTests(unittest.TestCase):
    @staticmethod
    def _static(name):
        with open(os.path.join(dlms.STATIC_ROOT, name), encoding="utf-8") as handle:
            return handle.read()

    def setUp(self):
        self.client = dlms.app.test_client()

    def test_help_topic_map_serves_the_current_task_oriented_topics(self):
        expected = {
            "getting-started": "help-getting-started.html",
            "study-packs": "help-study-packs.html",
            "study-modules": "help-study-modules.html",
            "history-analytics": "help-history-analytics.html",
            "learning-intelligence": "help-learning-intelligence.html",
            "anki": "help-anki.html",
            "settings": "help-settings.html",
            "maintenance": "help-maintenance.html",
        }
        self.assertEqual({key: help_routes.HELP_TOPIC_FILES[key] for key in expected}, expected)

        for topic, filename in help_routes.HELP_TOPIC_FILES.items():
            with self.subTest(topic=topic):
                self.assertTrue(os.path.isfile(os.path.join(dlms.STATIC_ROOT, filename)))
                response = self.client.get(f"/help/{topic}")
                try:
                    self.assertEqual(response.status_code, 200)
                finally:
                    response.close()

        response = self.client.get("/help/")
        try:
            index = response.get_data(as_text=True)
        finally:
            response.close()
        self.assertIn(f"DLMS {dlms.APP_VERSION} DOCUMENTATION", index)
        self.assertNotRegex(index, r"(?i)\brc[._ -]?4\b")
        self.assertIn("Learning Intelligence", index)
        self.assertIn("Anki &amp; Printable Cards", index)
        self.assertIn("System Tools &amp; Data Management", index)

    def test_every_registered_help_topic_is_in_the_index_and_shared_navigation(self):
        index = self._static("help.html")
        navigation = self._static("help-navigation.js")
        for topic in help_routes.HELP_TOPIC_FILES:
            with self.subTest(topic=topic, surface="index"):
                self.assertIn(f'href="/help/{topic}"', index)
            with self.subTest(topic=topic, surface="shared-navigation"):
                self.assertIn(f"['{topic}',", navigation)

    def test_build_quiz_help_links_external_ai_and_quiz_paste_uses_canonical_regex_route(self):
        build_quiz = self._static("help-build-quiz.html")
        self.assertIn('href="/help/external-ai"', build_quiz)
        self.assertIn("External AI Quiz Builder", build_quiz)
        self.assertIn("Import PDF &amp; image study content", build_quiz)
        self.assertIn("PDF question banks, terminology lists, scans, or screenshots", build_quiz)

        paste_template = Path(dlms.TEMPLATE_ROOT, "quiz", "paste.html").read_text(
            encoding="utf-8"
        )
        self.assertIn('href="/regex-help"', paste_template)
        self.assertNotIn('href="/static/regex-help.html"', paste_template)

    def test_legacy_help_targets_remain_available(self):
        version_text = f"Documentation for DLMS {dlms.APP_VERSION}."
        for path in ("/help/quiz-help", "/help/advanced-features"):
            with self.subTest(path=path):
                response = self.client.get(path)
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(version_text, response.get_data(as_text=True))
                finally:
                    response.close()

        about = self._static("about.html")
        self.assertIn(f"DLMS {dlms.APP_VERSION} is a local training", about)
        self.assertIn(version_text, about)
        self.assertNotRegex(about, r"(?i)\brc[._ -]?4\b")

    def test_help_pages_use_current_version_and_shared_toc_script(self):
        help_files = glob.glob(os.path.join(dlms.STATIC_ROOT, "help*.html"))
        self.assertGreater(len(help_files), 1)
        version_text = f"Documentation for DLMS {dlms.APP_VERSION}."
        for path in help_files:
            with self.subTest(path=os.path.basename(path)):
                with open(path, encoding="utf-8") as handle:
                    page = handle.read()
                self.assertIn(version_text, page)
                self.assertNotRegex(page, r"Documentation for DLMS 3\.0\.[01]\.")
                self.assertIn('/static/help-docs.css', page)
                self.assertRegex(page, r'<body[^>]+class="[^"]*help-page[^"]*"')
                self.assertIn("/static/help-navigation.js", page)

        toc = self._static("help-navigation.js")
        self.assertIn("PDF & Image Import", toc)
        self.assertNotIn("'Smart PDF'", toc)
        self.assertIn("Learning Intelligence", toc)
        self.assertIn("Anki & Printable Cards", toc)
        self.assertIn("System Tools & Data Management", toc)

    def test_help_pages_do_not_use_retired_settings_section_names(self):
        retired_names = (
            "Data & History",
            "Data &amp; History",
            "Reset & Recovery",
            "Reset &amp; Recovery",
            "Maintenance & Recovery",
            "Maintenance &amp; Recovery",
            "Settings → Navigation",
        )
        help_files = glob.glob(os.path.join(dlms.STATIC_ROOT, "help*.html"))
        help_files.extend(
            os.path.join(dlms.STATIC_ROOT, filename)
            for filename in ("about.html", "quiz-help.html", "advanced-features.html")
        )
        for path in help_files:
            page = self._static(os.path.basename(path))
            for retired_name in retired_names:
                with self.subTest(page=os.path.basename(path), retired_name=retired_name):
                    self.assertNotIn(retired_name, page)

    def test_study_pack_help_documents_current_guided_zip_and_mcq_workflow(self):
        page = self._static("help-study-packs.html")
        for wording in (
            "Configure.",
            "Generate Prompt.",
            "Bring Back ZIP.",
            "Validate.",
            "Install.",
            "Study.",
            "Multiple-Choice Questions",
            "single-select",
            "one choice is marked correct",
            "should not guess a correct answer",
            "invent a citation",
            "Plain pasted AI prose is not installable",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, page)

    def test_law_settings_printable_and_system_tools_guidance_is_current(self):
        law = self._static("help-study-modules.html")
        self.assertIn("Save &amp; Preview Case Packet", law)
        self.assertIn("Create Case Review From Import", law)
        self.assertIn("opens the exact saved Case Review", law)

        settings = self.client.get("/help/settings").get_data(as_text=True)
        for wording in ("Settings → Layout &amp; navigation", "Dark", "Light", "Purple &amp; Gold", "Maroon &amp; Gold", "System Tools"):
            with self.subTest(setting=wording):
                self.assertIn(wording, settings)

        anki = self._static("help-anki.html")
        for wording in ("Printable", "Avery 5388", "long-edge", "short-edge", "duplex", "Missed Questions", "DLMS-exported multiple-choice card"):
            with self.subTest(printable=wording):
                self.assertIn(wording, anki)
        self.assertIn("Anki Tools → Custom Deck &amp; Printable Cards", anki)

        maintenance = self._static("help-maintenance.html")
        self.assertIn("Current schema 14 preserves saved Study and historical Exam answers", maintenance)
        self.assertIn("--upgrade-history-offline", maintenance)
        self.assertIn("Schema 13 bound pending Exam saves", maintenance)
        self.assertIn("System Tools", maintenance)
        self.assertIn("not a routine update step", maintenance)
        self.assertIn("normally do not need to run it after updating DLMS", maintenance)
        self.assertIn("when DLMS specifically instructs you", maintenance)
        self.assertIn("look stale or inconsistent with the current quiz interface", maintenance)
        self.assertIn("generated HTML or playable JSON", maintenance)
        self.assertIn("derived HTML and playable JSON", maintenance)
        self.assertIn("concepts, Question Identity lineage, folders", maintenance)
        self.assertIn("source or provenance details", maintenance)
        self.assertIn("learning events", maintenance)
        self.assertIn("portable backup", maintenance)

    def test_pdf_and_image_import_is_the_user_facing_help_name(self):
        visible_help_files = glob.glob(os.path.join(dlms.STATIC_ROOT, "*.html"))
        for path in visible_help_files:
            with self.subTest(path=os.path.basename(path)):
                page = self._static(os.path.basename(path))
                self.assertNotIn("Smart PDF", page)

        topic = self._static("help-smart-pdf.html")
        self.assertIn("PDF &amp; Image Import", topic)
        self.assertIn('href="/help/smart-pdf"', topic)

    def test_pdf_and_image_help_distinguishes_screenshot_and_scanned_pdf_limits(self):
        topic = self._static("help-smart-pdf.html")
        self.assertIn("up to 25 screenshot images per batch", topic)
        self.assertIn("up to 25 selected scanned-PDF pages per import", topic)

    def test_data_safety_and_reset_help_matches_current_user_facing_contract(self):
        maintenance = self._static("help-maintenance.html")
        for section_id in ("tools", "backup-restore", "reset-remove"):
            with self.subTest(section=section_id):
                self.assertIn(f'id="{section_id}"', maintenance)

        for wording in (
            "Create &amp; Download Backup",
            "Recent safety backups",
            "Validate Backup &amp; Continue",
            "pre-restore safety backup",
            "attempts, their saved answers, and missed-question/history records",
            "quizzes themselves remain available",
            "Backup &amp; Restore",
            "Reset &amp; Remove",
            "Choose the narrowest reset",
            "Reset Quiz Library &amp; Results",
            "Clear Imported / Source Content",
            "Packs marked as protected and unfinished External AI and OCR Matching reviews are preserved",
            "Reset Application Settings",
            "application lifecycle, and Quiz Library folder preferences",
            "Quizzes keep their existing folder assignments",
            "empty configured folders are removed",
            "hidden-folder state is cleared",
            "Reset DLMS to Fresh State",
            "backup ZIPs in the DLMS backup folder are deliberately preserved",
            "Remove DLMS Data from This Computer",
            "REMOVE DLMS DATA",
            "executable or source installation itself is not removed",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, maintenance)

        settings = self._static("help-settings.html")
        self.assertIn('/help/maintenance#backup-restore', settings)
        self.assertIn('/help/maintenance#reset-remove', settings)
        self.assertNotIn("Data &amp; History", settings)
        self.assertNotIn("Reset &amp; Recovery", settings)

    def test_portable_bundle_help_explains_filtered_collection_and_compatibility(self):
        page=self._static('help-quizzes.html')
        for text in ('Select all filtered results','Deselect all','Bundle Collection','each numbered bundle',
                     'Older importers','1,000 quizzes','512 MiB','portable-bundle-selection.webp'):
            self.assertIn(text,page)
        self.assertIn('target="_blank" rel="noopener"',page)
        asset = Path(dlms.STATIC_ROOT,'help_assets','portable-bundle-selection.webp')
        self.assertTrue(asset.is_file())
        tag = re.search(r'<img\b[^>]*portable-bundle-selection\.webp[^>]*>', page).group(0)
        with Image.open(asset) as image:
            self.assertIn(f'width="{image.width}"', tag)
            self.assertIn(f'height="{image.height}"', tag)

    def test_help_distinguishes_library_reference_quiz_export_and_portable_backup(self):
        maintenance = self._static("help-maintenance.html")
        for wording in (
            "Download Quiz Library Reference (TXT)",
            "human-readable reference",
            "not a restorable or importable library package",
            "classic choice-question text representation",
            "does not preserve matching, image, or hotspot interaction",
            "Quiz Bundles</strong> for rich quiz transfer",
            "migration to another DLMS installation or a full restore",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, maintenance)

    def test_quiz_help_documents_current_folder_visibility_and_controls(self):
        quizzes = self._static("help-quizzes.html")
        self.assertIn('href="#library-folders"', quizzes)
        self.assertIn('id="library-folders"', quizzes)
        for wording in (
            "New Folder",
            "saves and displays custom folders immediately",
            "remains visible in the <strong>Visible</strong> and <strong>All</strong> views",
            "Hidden</strong> view shows a visible folder only when it contains an individually hidden quiz",
            "a hidden folder remains available there even when empty",
            "No quizzes in this view.",
            "remains available after refresh or restart",
            "Uncategorized",
            "stays hidden when empty",
            "cannot be hidden, renamed, or deleted",
            "without changing the individual visibility of any quiz",
            "shows every quiz inside a hidden folder",
            "Hidden folder",
            "Unhiding a folder restores only the quizzes that are not individually hidden",
            "choose <strong>Move</strong>",
            "select the destination folder, and choose <strong>Save</strong>",
            "Hidden folders remain available as destinations",
            "Drag a folder header to reorder",
            "Drag a quiz card to reorder it inside its current folder",
            "does not transfer quizzes between folders",
            "Search can reveal a matching quiz from a hidden folder",
            "clearing the search restores normal folder visibility and saved empty folders",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, quizzes)

    def test_getting_started_and_troubleshooting_explain_dlms_lifecycle(self):
        def section(filename, anchor):
            match = re.search(r'<section\b[^>]*id="' + re.escape(anchor)
                              + r'"[^>]*>(.*?)</section>', self._static(filename), re.DOTALL)
            self.assertIsNotNone(match, (filename, anchor))
            return match.group(1)

        lifecycle = section("help-getting-started.html", "lifecycle")
        desktop, browser = lifecycle.split("<h3>Browser-based DLMS</h3>", 1)
        for wording in (
            "<h3>DLMS Desktop</h3>",
            "manages the selected Local profile and backend",
            "Reopen the same profile through its package launcher",
            "do not use a guessed localhost URL in an external browser",
            "Close the Desktop window normally",
            "switch to Server mode to stop its Local backend",
            "Protected Desktop Local does not use the web <strong>Shutdown DLMS</strong> action",
            "Follow pending-save, download and transition messages rather than forcing termination",
            "browser-presence grace period below is not the Desktop close procedure",
            "<strong>Keep open</strong> is the default when Desktop cannot verify remote save state",
            "Closing Desktop does not stop that server or delete results already saved there",
            "Check that server's History if uncertain",
            "Desktop remembers the last selected mode",
            "an unavailable Server shows a connection problem and an explicit return to Local, never silent fallback",
        ):
            with self.subTest(section="desktop-lifecycle", wording=wording):
                self.assertIn(wording, desktop)
        for wording in (
            "application/server process owns the data and your browser displays it",
            "In loopback-only Local use, <strong>Shutdown DLMS</strong> stops it immediately",
            "If browser-presence shutdown is enabled",
            "closing its final page may stop it after a grace period of about five minutes",
            "While it is still running, reopen the access URL printed by its launcher",
            "http://127.0.0.1:9001/",
            "In explicitly hosted LAN/server mode, in-app shutdown and browser-presence shutdown are unavailable",
            "Closing a browser does not stop that server; stop its process or service on the host",
        ):
            with self.subTest(section="browser-lifecycle", wording=wording):
                self.assertIn(wording, browser)

        troubleshooting = section("help-troubleshooting.html", "browser-closed")
        desktop, browser = troubleshooting.split("<strong>Browser-based DLMS:</strong>", 1)
        for wording in (
            "<strong>DLMS Desktop:</strong>",
            "close its native window normally and follow pending-save/transaction warnings",
            "Reopen the same profile from its launcher",
            "its Local address is managed, not a guessed fixed URL",
            "closing Desktop does not stop the server or delete results already saved there",
            "An unreachable Server remains identified with an error; return to Local explicitly",
            "Do not remove locks or recovery records to force reopening",
        ):
            with self.subTest(section="desktop-troubleshooting", wording=wording):
                self.assertIn(wording, desktop)
        for wording in (
            "In browser-based Local mode",
            "immediate, recommended way to stop the application",
            "closing the final DLMS browser window may stop the process automatically",
            "in-app browser/API shutdown and automatic browser-presence shutdown are unavailable",
            "Closing client browser windows does not stop the server",
            "Stop the DLMS process or service from the host computer",
            "already-running DLMS process",
            "instead of starting another server copy",
            "<strong>Shutdown DLMS</strong>",
            "http://127.0.0.1:9001/",
            "If the address no longer responds",
        ):
            with self.subTest(section="browser-troubleshooting", wording=wording):
                self.assertIn(wording, browser)

        downloads = section("help-getting-started.html", "downloads")
        for wording in (
            "Original DLMS opens in your browser",
            "DLMS Desktop uses a separate window and Local profile",
            "https://github.com/drakahari/DLMS_next#downloads",
            "verify the package against its release checksums",
            "Online documentation updates do not change Help already bundled in a downloaded app",
            "In Server mode, data belongs to the configured server",
            "Never point two editions at one live data root",
        ):
            with self.subTest(section="edition-downloads", wording=wording):
                self.assertIn(wording, downloads)
        macos = section("help-getting-started.html", "macos")
        self.assertIn("<strong>Original DLMS</strong> macOS package, not the Desktop DMG", macos)
        self.assertIn("Apple Silicon (<code>arm64</code>), not Intel", macos)

    def test_training_help_explains_filters_and_distinct_totals(self):
        guide = self._static("help-certifications.html").split('id="training"', 1)[1]
        training = guide.split("</section>", 1)[0]
        for label in ("Completion year", "Sort courses", "Apply filters", "Clear filters", "Showing", "Entire library"):
            with self.subTest(label=label):
                self.assertIn(f"<strong>{label}</strong>", training)
        self.assertIn("title or provider", training)
        self.assertIn("Each course counts once even when used toward several renewals", training)

    def test_dashboard_help_distinguishes_sessions_results_and_browser_recovery(self):
        guide = self._static("help-getting-started.html")
        for wording in ("Study next", "Continue studying", "Resolve Study saves", "Finish saving Exam", "Clear browser resume point", "Manage browser resume point", "Why this suggestion?", "Your activity", "Quick tools", "Results overview"):
            self.assertIn(wording, guide)
        for wording in ("Last regular quiz", "Open current quiz", "Continue your quiz sequence", "What is counted?", "legacy Study"):
            self.assertIn(wording, guide)
        self.assertNotIn("Customize dashboard", guide)
        self.assertNotIn("Customize dashboard", self._static("help-settings.html"))
        self.assertIn('href="/settings/layout#study-areas"', guide)
        learning = self._static("help-learning-intelligence.html")
        for wording in ("No saved answer", "Answered before", "Mistakes to revisit", "Due for review", "Extra practice", "Time is rounded naturally"):
            self.assertIn(wording, learning)
        history = self._static("help-history-analytics.html")
        self.assertIn('href="/study-history"', history)
        self.assertIn('href="/history"', history)
        self.assertIn("Study — legacy saved result", history)
        self.assertIn("without inferring a durable completed review", history)

    def test_help_makes_todays_review_the_default_and_distinguishes_review_options(self):
        getting_started = self._static("help-getting-started.html")
        learning = self._static("help-learning-intelligence.html")

        self.assertIn("What should I study right now?", getting_started)
        self.assertIn("Start with <strong>Study next</strong>", getting_started)
        self.assertIn('id="which-review"', learning)
        for wording in (
            "Recommended starting point:",
            "Study next",
            "Adaptive Study",
            "Smart Review",
            "Concept Review",
            "Due Questions",
            "Topic Retention Schedule",
            "Missed-question review",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, learning)
        self.assertNotIn("available confidence", learning)
        for wording in (
            "weak or developing concepts",
            "recent misses",
            "low recent accuracy",
            "review timing",
            "material not studied recently",
            "repeated exposure",
        ):
            with self.subTest(adaptive_signal=wording):
                self.assertIn(wording, learning)
        for wording in (
            "total number currently due",
            "includes up to 20 questions",
            "10, 20, 30, or 50 questions",
            "recalculates the remaining due count",
        ):
            with self.subTest(due_batch_wording=wording):
                self.assertIn(wording, learning)

    def test_help_explains_cross_quiz_evidence_trends_and_identity_in_plain_language(self):
        learning = self._static("help-learning-intelligence.html")
        for wording in (
            "how many source questions and quizzes cover each concept",
            "overall accuracy",
            "Recent accuracy",
            "up to the five latest deduplicated answers",
            "at least six answers",
            "Not enough data",
            "durable link to its original source question",
            "Independently authored questions with identical wording remain separate",
            "conservative compatibility fallback",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, learning)

    def test_help_documents_current_library_tools_and_dynamic_views(self):
        quizzes = self._static("help-quizzes.html")
        self.assertIn('id="library-views"', quizzes)
        self.assertIn('id="library-tools"', quizzes)
        for wording in (
            "Needs Review",
            "Recently Added",
            "Low Score",
            "Unfinished",
            "OCR Imported",
            "Mix Questions",
            "Find Duplicates",
            "Quiz Bundles",
            "advisory only",
            "Learning history and review schedules are excluded",
        ):
            with self.subTest(wording=wording):
                self.assertIn(wording, quizzes)

    def test_help_documents_external_ai_and_local_ocr_matching(self):
        external_ai = self._static("help-external-ai.html")
        pdf_image = self._static("help-smart-pdf.html")
        for wording in (
            "Choice questions",
            "Matching / terminology",
            "2–100 complete, distinct term/definition pairs",
            "confirm every final pairing",
            "downloadable DLMS Study Pack ZIP",
        ):
            with self.subTest(surface="external-ai", wording=wording):
                self.assertIn(wording, external_ai)
        for wording in (
            "Terminology and matching OCR",
            "up to 25 ordered",
            "Term — Definition",
            "Term: Definition",
            "two-column lists",
            "unassigned material",
            "Once extraction becomes a matching Review &amp; Repair draft",
            "removes the temporary uploaded images or rendered PDF pages",
            "source names, diagnostics, and unassigned text",
            "Keep your original source files available while reviewing",
        ):
            with self.subTest(surface="ocr", wording=wording):
                self.assertIn(wording, pdf_image)
        self.assertNotIn(
            "Scanned-page OCR currently applies to question-bank imports, not glossary extraction",
            pdf_image,
        )
        self.assertNotIn(
            "temporary sources are removed after publication, cancellation, or expiration",
            pdf_image,
        )

    def test_help_distinguishes_study_packs_from_content_pack_management(self):
        study = self._static("help-study-packs.html")
        content = self._static("help-content-management.html")
        self.assertIn("Study Packs</strong> is the learner-facing catalog", study)
        self.assertIn("Content Packs</strong> is the management workspace", study)
        self.assertIn("Two views of the same installed material", content)

    def test_user_facing_learning_surfaces_do_not_show_internal_roadmap_ids(self):
        surfaces = (
            Path(dlms.TEMPLATE_ROOT, "dashboard", "index.html"),
            Path(dlms.STATIC_ROOT, "learning-intelligence.html"),
            Path(dlms.STATIC_ROOT, "learning-profile.html"),
            Path(dlms.STATIC_ROOT, "learning-diagnostics.html"),
            Path(dlms.STATIC_ROOT, "review-schedule.html"),
        )
        roadmap_id = re.compile(r"DLMS-\d{3}(?:/\d{3})?")
        for path in surfaces:
            with self.subTest(filename=path.name):
                self.assertNotRegex(path.read_text(encoding="utf-8"), roadmap_id)

    def test_help_asset_references_exist(self):
        asset_reference = re.compile(r'''(?:src|href)=["'](/static/help_assets/[^"']+)["']''')
        for path in glob.glob(os.path.join(dlms.STATIC_ROOT, "help*.html")):
            with open(path, encoding="utf-8") as handle:
                for asset in asset_reference.findall(handle.read()):
                    with self.subTest(page=os.path.basename(path), asset=asset):
                        local_path = os.path.join(dlms.STATIC_ROOT, asset.removeprefix("/static/"))
                        self.assertTrue(os.path.isfile(local_path), local_path)

    def test_focused_settings_images_dimensions_and_package_inclusion(self):
        page = self._static('help-settings.html')
        images = re.findall(r'<img src="/static/help_assets/([^"]+)"[^>]*width="(\d+)" height="(\d+)"', page)
        self.assertEqual(len(images), 5)
        for filename, width, height in images:
            with self.subTest(image=filename), Image.open(Path(dlms.STATIC_ROOT, 'help_assets', filename)) as image:
                self.assertEqual(image.format, 'WEBP')
                self.assertEqual(image.size, (int(width), int(height)))
                self.assertLessEqual(image.width, 390)
        # The native specification includes the entire static tree, not a
        # frozen list of old Help images. Check its input without building.
        tree = ast.parse(Path(dlms.__file__).with_name('DLMS.spec').read_text())
        bundle = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'bundle_data' for target in node.targets))
        static_entry = ast.parse('(str(project_root / "static"), "static")', mode='eval').body
        self.assertIn(ast.dump(static_entry), [ast.dump(entry) for entry in bundle.elts])
        analysis = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == 'analysis' for target in node.targets))
        self.assertTrue(any(keyword.arg == 'datas' and isinstance(keyword.value, ast.Name)
                            and keyword.value.id == 'bundle_data' for keyword in analysis.keywords))

    def test_visual_guides_have_required_screenshots_alt_text_and_captions(self):
        expected_assets = {
            "help-settings.html": (
                ("appearance", "settings-appearance-theme.webp"),
                ("appearance", "settings-appearance-save.webp"),
                ("appearance", "sidebar-theme-selector.webp"),
                ("navigation", "settings-layout-study-areas.webp"),
                ("navigation", "settings-layout-restore.webp"),
            ),
            "help-learning-intelligence.html": (
                ("mastery", "learning-topics.webp"),
                ("reviews", "learning-review-schedule.webp"),
                ("diagnostics", "learning-diagnostics-confusions.webp"),
                ("diagnostics", "learning-question-quality.webp"),
            ),
            "help-study-packs.html": (("ai-workflow", "ai-builder-zip-return.webp"), ("ai-workflow", "study-pack-validation.webp")),
            "help-anki.html": (("anki", "anki-imported-card.png"), ("printable", "anki-print-controls.webp"), ("printable", "anki-print-front.webp"), ("printable", "anki-print-back.webp")),
            "help-study-modules.html": (("law", "law-create-case.webp"), ("law", "law-import-packet.webp")),
            "help-maintenance.html": (
                ("tools", "system-tools.webp"),
                ("backup-restore", "settings-backup_restore.webp"),
                ("reset-remove", "settings-reset_remove.webp"),
            ),
        }
        for filename, placements in expected_assets.items():
            page = self._static(filename)
            for section_id, asset in placements:
                with self.subTest(page=filename, section=section_id, asset=asset):
                    start = page.index(f'id="{section_id}"')
                    end = page.find('<section ', start + 1)
                    section = page[start:] if end < 0 else page[start:end]
                    self.assertIn(f'/static/help_assets/{asset}', page)
                    self.assertIn(f'/static/help_assets/{asset}', section)
                    self.assertRegex(section, rf'<img[^>]+src="/static/help_assets/{re.escape(asset)}"[^>]+alt="[^"]+"')
                    self.assertRegex(section, rf'<img[^>]+src="/static/help_assets/{re.escape(asset)}"[^>]+alt="[^"]+"[^>]*></a><figcaption>[^<]+</figcaption>')
                    if asset.endswith(".png"):
                        self.assertRegex(section, rf'<img[^>]+src="/static/help_assets/{re.escape(asset)}"[^>]+class="help-screenshot-052b"[^>]+loading="eager"')
                    response = self.client.get(f'/static/help_assets/{asset}')
                    try:
                        self.assertEqual(response.status_code, 200)
                        expected_mimetype = 'image/png' if asset.endswith('.png') else 'image/webp'
                        self.assertEqual(response.mimetype, expected_mimetype)
                    finally:
                        response.close()

    def test_help_topic_links_target_registered_topics(self):
        topic_reference = re.compile(r'''href=["']/help/([^"'#?]+)''')
        pages = glob.glob(os.path.join(dlms.STATIC_ROOT, "help*.html"))
        pages.extend(
            os.path.join(dlms.STATIC_ROOT, filename)
            for filename in ("about.html", "quiz-help.html", "advanced-features.html")
        )
        for path in pages:
            with open(path, encoding="utf-8") as handle:
                for topic in topic_reference.findall(handle.read()):
                    with self.subTest(page=os.path.basename(path), topic=topic):
                        self.assertIn(topic, help_routes.HELP_TOPIC_FILES)

    def test_appearance_help_reference_uses_registry_and_valid_links(self):
        class PageLinks(HTMLParser):
            def __init__(self, source):
                super().__init__()
                self.ids, self.links, self.themes = set(), [], []
                self.feed(source)

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if "id" in attrs:
                    self.ids.add(attrs["id"])
                if tag == "a" and "href" in attrs:
                    self.links.append(attrs["href"])
                if "data-help-theme" in attrs:
                    self.themes.append(attrs["data-help-theme"])

        page = self.client.get("/help/settings").get_data(as_text=True)
        parsed = PageLinks(page)
        self.assertCountEqual(parsed.themes, THEME_REGISTRY)
        self.assertIn(f"There are {len(THEME_REGISTRY)} choices", page)
        self.assertNotIn("<!-- DLMS theme reference -->", page)
        self.assertNotIn("selected among five themes", page)
        self.assertNotIn("settings-appearance-3.3.0-ethereal.webp", page)
        for group in theme_groups():
            self.assertIn(f"{group['label']} · {len(group['options'])} choices", page)
        from html import escape
        for entry in THEME_REGISTRY.values():
            self.assertIn(f"{escape(entry['name'])} ({entry['scheme'].capitalize()})", page)
        for link in parsed.links:
            with self.subTest(link=link):
                if link.startswith("#"):
                    self.assertIn(link[1:], parsed.ids)
                elif link.startswith("/"):
                    path, _, anchor = link.partition("#")
                    response = self.client.get(path, follow_redirects=True)
                    try:
                        self.assertEqual(response.status_code, 200)
                        if anchor:
                            self.assertIn(anchor, PageLinks(response.get_data(as_text=True)).ids)
                    finally:
                        response.close()

    def test_appearance_help_instructions_match_controls_and_compatibility(self):
        page = self.client.get("/help/settings").get_data(as_text=True)
        appearance = self.client.get("/settings/appearance?saved=1").get_data(as_text=True)
        sidebar = self._static("nav-normalize.js")
        for label in ("Color theme", "Save Appearance", "Appearance settings saved."):
            self.assertIn(label, page)
            self.assertIn(label, appearance)
        for label in ("Theme", "Themes unavailable", "Open Appearance settings", "DLMS could not change the theme."):
            self.assertIn(label, page)
            self.assertIn(label, sidebar)
        for phrase in ("saves it immediately", "reloads the current page", "Already-open tabs",
                       "without installing Omarchy", "Automatic matching", "not currently implemented",
                       "shared CSS", "self-contained quiz HTML", "does not rewrite the saved preference",
                       "does not reproduce every upstream Omarchy detail", "visible focus outline",
                       "color alone does not establish correctness", "do not establish full accessibility conformance"):
            self.assertIn(phrase, page)
        self.assertNotRegex(page.lower(), r"clear (?:all )?(?:browser storage|localstorage|cookies)")
        troubleshooting = self._static("help-troubleshooting.html")
        self.assertIn('href="/help/settings#theme-troubleshooting"', troubleshooting)

    def test_getting_started_includes_short_trusted_lan_guidance(self):
        match = re.search(r'<section\b[^>]*id="network"[^>]*>(.*?)</section>',
                          self._static("help-getting-started.html"), re.DOTALL)
        self.assertIsNotNone(match)
        desktop, hosting = match.group(1).split("<h3>Browser-based hosting</h3>", 1)
        for wording in (
            "<h3>Desktop Server connection</h3>",
            "deployment's exact root URL",
            "HTTPS is recommended",
            "HTTP requires explicit exact-origin opt-in",
            "neither a private IP nor a Tailscale subnet router guarantees encryption for the remaining HTTP hop or provides application authentication",
            "Local and Server have separate data and browser storage",
            "Switching does not copy, merge, synchronize or replay work",
            "Resolve Local pending saves/transactions before switching",
            "Server Settings affects server data",
        ):
            with self.subTest(section="desktop-network", wording=wording):
                self.assertIn(wording, desktop)
        for wording in (
            "defaults to a loopback bind at <code>127.0.0.1:9001</code>",
            "Headless/SSH detection affects browser opening, not network binding",
            "launch it with <code>--host 0.0.0.0</code>",
            "<code>0.0.0.0</code> is a bind address, not a browser destination",
            "This is not a Desktop connection command",
            "supplies no user-login system or TLS",
            "Use only an appropriately firewalled trusted network",
            "do not expose it directly to the public Internet",
        ):
            with self.subTest(section="browser-hosting", wording=wording):
                self.assertIn(wording, hosting)

    def test_navigation_help_matches_unified_labels_links_and_restore_scope(self):
        from html import unescape

        layout = self.client.get("/settings/layout?saved=1").get_data(as_text=True)
        guide = self._static("help-settings.html")
        labels = ("Layout &amp; navigation", "Study areas", "Show on dashboard", "Show in sidebar",
                  "Hide from both", "Dashboard panels", "Dashboard quick access",
                  "Save layout &amp; navigation", "Layout &amp; navigation settings saved.",
                  "Restore dashboard defaults", "Restore sidebar defaults")
        for label in labels:
            with self.subTest(label=label):
                self.assertIn(label, guide)
                self.assertIn(label, layout)
        for phrase in ("neither checkbox changes the other", "updates the form only",
                       "Other Studies", "no dashboard card", "installed medical content pack",
                       "preserves the saved sidebar choices", "preserves the saved dashboard choices",
                       "Neither Restore button changes unrelated settings",
                       "Restore does not save unsaved checkbox edits in either group",
                       "Save any edits you want to keep before using Restore",
                       "does not delete content, progress or history", "change Learning Scope"):
            self.assertIn(phrase, guide)
        self.assertNotIn("settings-navigation.webp", guide)
        for filename in ("help-settings.html", "help-getting-started.html", "help-troubleshooting.html"):
            source = self._static(filename)
            self.assertNotIn("Settings → Navigation", source)
            for link in re.findall(r'href="(/(?:settings/layout|help/settings)[^"]*)"', source):
                with self.subTest(page=filename, link=link):
                    path, _, anchor = unescape(link).partition("#")
                    with self.client.get(path) as response:
                        self.assertEqual(200, response.status_code)
                        if anchor:
                            self.assertIn(f'id="{anchor}"', response.get_data(as_text=True))
        for route, anchor in (("navigation", "study-areas"), ("dashboard", "dashboard-panels")):
            with self.client.get(f"/settings/{route}") as response:
                self.assertEqual(302, response.status_code)
                self.assertEqual(f"/settings/layout#{anchor}", response.location)
        self.assertIn("navigationCustomize.href = '/settings/layout#study-areas'", self._static("nav-normalize.js"))
        self.assertNotIn('class="dashboard-customize"',
                         Path(dlms.TEMPLATE_ROOT, "dashboard/index.html").read_text())
        self.assertIn('href="/settings"', self.client.get("/").get_data(as_text=True))
        self.assertIn('href="/settings/layout"', self.client.get("/settings").get_data(as_text=True))

    def test_numbered_procedures_keep_inline_emphasis_inside_normal_text_flow(self):
        affected_pages = (
            "help-study-packs.html",
            "help-study-modules.html",
            "help-content-management.html",
            "help-anki.html",
        )
        mixed_inline_step = re.compile(
            r'<div class="help-steps">.*?<div>[^<]*'
            r'<strong>[^<]+</strong>[^<]+',
            re.DOTALL,
        )
        for filename in affected_pages:
            with self.subTest(page=filename):
                page = self._static(filename)
                self.assertRegex(page, mixed_inline_step)

        css = self._static("help-docs.css")
        step_rule = re.search(r"\.help-steps\s*>\s*div\s*\{([^}]*)\}", css)
        self.assertIsNotNone(step_rule)
        declarations = step_rule.group(1)
        self.assertIn("display: block", declarations)
        self.assertIn("min-width: 0", declarations)
        self.assertIn("white-space: normal", declarations)
        self.assertIn("overflow-wrap: break-word", declarations)
        self.assertIn("word-break: normal", declarations)
        self.assertNotIn("grid-template-columns", declarations)


if __name__ == "__main__":
    unittest.main()
