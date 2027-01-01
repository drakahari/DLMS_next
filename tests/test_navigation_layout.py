import os
import re
import unittest
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation
ensure_test_data_isolation()
import app as dlms
from dlms.routes import it as it_routes
from dlms.routes import maintenance as maintenance_routes
from dlms.routes import medical as medical_routes
from dlms.routes import settings as settings_routes


class NavigationLayoutTests(unittest.TestCase):
    @staticmethod
    def _static(name):
        with open(os.path.join(dlms.STATIC_ROOT, name), encoding="utf-8") as handle:
            return handle.read()

    def setUp(self):
        self.client = dlms.app.test_client()

    def test_dashboard_renders_final_release_version(self):
        response = self.client.get("/")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(page.count(f"DLMS v{dlms.APP_VERSION}"), 2)
        self.assertNotRegex(page, r"(?i)\brc[._ -]?4\b")

    def test_settings_hub_uses_standard_shell_without_migration_copy(self):
        with mock.patch.object(
            settings_routes,
            "render_template",
            wraps=settings_routes.render_template,
        ) as render_template:
            response = self.client.get("/settings")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        render_template.assert_called_once_with("settings/index.html")
        self.assertTrue(
            (Path(dlms.TEMPLATE_ROOT) / "settings" / "index.html").is_file()
        )
        self.assertIn('class="dashboard-shell"', page)
        self.assertIn('id="dashboardSidebar"', page)
        self.assertIn('data-settings-menu', page)
        self.assertIn("System Tools", page)
        self.assertIn('href="/settings/backup"', page)
        self.assertIn("Backup &amp; Restore", page)
        self.assertIn('href="/settings/reset-remove"', page)
        self.assertIn("Reset &amp; Remove", page)
        self.assertNotIn("Data &amp; History", page)
        self.assertNotIn("Reset &amp; Recovery", page)
        self.assertNotIn("← Dashboard", page)
        self.assertNotIn("Settings migration complete", page)
        self.assertNotIn("settings-migration-note", self._static("style.css"))

    def test_settings_category_pages_use_standard_shell(self):
        for path in ("/settings/appearance", "/settings/ai", "/settings/parsing", "/settings/backup", "/settings/reset-remove"):
            with self.subTest(path=path):
                response = self.client.get(path)
                page = response.get_data(as_text=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn('class="dashboard-shell"', page)
                self.assertIn('id="dashboardSidebar"', page)
                self.assertIn('data-settings-menu', page)
                self.assertIn("/settings", page)

    def test_settings_detail_routes_use_external_templates(self):
        cases = (
            ("/settings/layout", "settings/dashboard.html", ("visibility", "sidebar_visibility", "groups")),
            ("/settings/appearance", "settings/appearance.html", ("cfg",)),
            (
                "/settings/ai",
                "settings/ai.html",
                (
                    "cfg",
                    "law_default_prompt",
                    "study_pack_default_prompt",
                    "medical_study_pack_default_addendum",
                ),
            ),
            ("/settings/backup", "settings/backup.html", ("recent_backups",)),
            ("/settings/parsing", "settings/parsing.html", ("cfg",)),
            (
                "/settings/reset-remove",
                "settings/reset-remove.html",
                ("app_data_dir",),
            ),
        )
        for route, template_name, context_names in cases:
            owner = (
                maintenance_routes
                if route in {"/settings/backup", "/settings/reset-remove"}
                else settings_routes
            )
            with self.subTest(route=route), mock.patch.object(
                owner,
                "render_template",
                wraps=owner.render_template,
            ) as render_template:
                response = self.client.get(route)

            self.assertEqual(response.status_code, 200)
            render_template.assert_called_once()
            args, kwargs = render_template.call_args
            self.assertEqual(args, (template_name,))
            for context_name in context_names:
                self.assertIn(context_name, kwargs)
            self.assertTrue((Path(dlms.TEMPLATE_ROOT) / template_name).is_file())

    def test_external_parsing_template_preserves_flags_and_saved_banner(self):
        cfg = {
            "show_confidence": True,
            "enable_regex_replace": False,
            "auto_bom_clean": True,
            "enable_show_invisibles": False,
        }
        with mock.patch.object(dlms, "load_portal_config", return_value=cfg):
            response = self.client.get("/settings/parsing?saved=1")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('/static/icons.svg#check', page)
        self.assertIn("Parsing settings saved.", page)
        self.assertIn('action="/settings/parsing/save" method="POST"', page)
        for name in ("show_confidence", "auto_bom_clean"):
            self.assertRegex(page, rf'name="{name}"\s+value="1"\s+checked')
        for name in ("enable_regex_replace", "enable_show_invisibles"):
            self.assertNotRegex(page, rf'name="{name}"\s+value="1"\s+checked')

    def test_settings_data_destinations_and_history_clear_location_match_current_ia(self):
        backup = self.client.get("/settings/backup").get_data(as_text=True)
        reset = self.client.get("/settings/reset-remove").get_data(as_text=True)

        self.assertIn("SETTINGS / BACKUP &amp; RESTORE", backup)
        self.assertIn("/settings/backup/create", backup)
        self.assertIn("/settings/backup/restore/stage", backup)
        self.assertNotIn("Persistent Exam Result Storage", backup)
        self.assertNotIn("clearDBBtn", backup)

        self.assertIn("SETTINGS / RESET &amp; REMOVE", reset)
        self.assertIn("Persistent Exam Result Storage", reset)
        self.assertIn('id="clearDBBtn"', reset)
        self.assertIn('/api/clear_db_history', reset)
        self.assertIn('location.href=\'/settings/backup\'', reset)

    def test_legacy_settings_data_destinations_redirect_to_current_pages(self):
        data = self.client.get("/settings/data")
        reset = self.client.get("/settings/reset")

        self.assertEqual(data.status_code, 302)
        self.assertTrue(data.headers["Location"].endswith("/settings/backup"))
        self.assertEqual(reset.status_code, 302)
        self.assertTrue(reset.headers["Location"].endswith("/settings/reset-remove"))

    def test_legacy_settings_route_redirects_to_appearance(self):
        response = self.client.get("/settings/legacy")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/settings/appearance"))

    def test_system_tools_uses_standard_shell_and_keeps_rebuild_action(self):
        response = self.client.get("/admin/maintenance")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('class="dashboard-shell"', page)
        self.assertIn("SETTINGS / SYSTEM TOOLS", page)
        self.assertIn("Rebuild All Quiz Pages", page)
        self.assertIn("Open Image Study Editor", page)
        self.assertNotIn("Back To Dashboard", page)

    def test_normalized_navigation_owns_system_tools_routing(self):
        source = self._static("nav-normalize.js")

        self.assertIn("path === '/admin/maintenance'", source)
        self.assertIn("item('settings','/settings','settings','Settings')", source)
        self.assertIn("item('image','/admin/image-editor','image','Image Study Editor')", source)
        self.assertNotIn("item('maintenance','/admin/maintenance'", source)

    def test_pdf_and_image_import_navigation_label_keeps_the_existing_route(self):
        source = self._static("nav-normalize.js")

        self.assertIn(
            "sub('/pdf-import','branch','PDF & Image Import', path.startsWith('/pdf-import'))",
            source,
        )
        self.assertNotIn("PDF Import & Banks", source)

    def test_sidebar_scanability_keeps_ordered_destinations_and_marks_nested_context(self):
        source = self._static("nav-normalize.js")
        css = self._static("style.css")
        learning_page = self._static("learning-intelligence.html")

        self.assertIn("primarySection('Study')", source)
        self.assertIn("primarySection('Progress & tools')", source)
        self.assertLess(source.index("primarySection('Study')"), source.index("item('study'"))
        self.assertLess(source.index("primarySection('Progress & tools')"), source.index("item('history'"))
        self.assertIn("const isActiveParent", source)
        self.assertIn("const current = active && !isActiveParent(key)", source)
        self.assertIn("const context = active && isActiveParent(key)", source)
        self.assertIn("key === 'anki' && ankiOpen && path !== '/anki'", source)
        self.assertIn("dashboard-nav-primary-section-label", css)
        self.assertIn("dashboard-nav-item.nav-context", css)
        self.assertNotIn("dashboard-nav-subitem.active::before", css)
        self.assertIn("var(--theme-accent", css)
        for page in ("learning-intelligence.html", "learning-profile.html", "review-schedule.html", "learning-diagnostics.html"):
            with self.subTest(page=page):
                self.assertIn('data-navigation-seed="canonical"', self._static(page))
        self.assertIn('class="dashboard-nav-item active nav-context" data-nav-key="learning"', learning_page)
        self.assertIn('class="dashboard-nav-subitem active" href="/learning-intelligence" aria-current="page"', learning_page)

    def test_anki_submenu_uses_one_shared_custom_and_printable_destination(self):
        source = self._static("nav-normalize.js")

        self.assertIn(
            "sub('/anki/custom','branch','Custom Deck & Printable Cards', path === '/anki/custom')",
            source,
        )
        self.assertIn("sub('/anki/law','branch','Law Study Anki', path === '/anki/law')", source)
        self.assertNotIn("sub('/anki/custom#printableCards'", source)
        self.assertNotIn("'Printable Cards', path === '/anki/printable'", source)

        custom_page = self.client.get("/anki/custom").get_data(as_text=True)
        law_page = self.client.get("/anki/law").get_data(as_text=True)
        self.assertIn("Custom Deck &amp; Printable Cards", custom_page)
        self.assertIn("Custom Deck &amp; Printable Cards", law_page)
        self.assertIn('id="printableCards"', custom_page)
        printable_rules = [
            rule for rule in dlms.app.url_map.iter_rules()
            if rule.rule == "/anki/printable"
        ]
        self.assertEqual(len(printable_rules), 1)
        self.assertIn("POST", printable_rules[0].methods)

    def test_marked_questions_link_is_in_both_normalized_navigation_paths(self):
        source = self._static('nav-normalize.js')
        self.assertIn("if (key === 'marked') return path === '/marked-questions'", source)
        self.assertEqual(source.count("item('marked','/marked-questions','star','Marked questions')"), 2)
        self.assertIn("!canonicalSeed.querySelector('a[href=\"/marked-questions\"]')", source)
        self.assertIn("item('marked','/marked-questions'", source)
        page = self.client.get('/marked-questions')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Marked questions', page.get_data(as_text=True))

    def test_learning_intelligence_expansion_model_keeps_the_current_section_open_without_reloading_its_landing_page(self):
        source = self._static("nav-normalize.js")

        self.assertIn("const learningOpen = isActive('learning')", source)
        self.assertIn("path !== '/anki'", source)
        self.assertIn('data-navigation-seed="canonical"', self._static("learning-intelligence.html"))
        self.assertIn("const canonicalSeed = sidebar.querySelector", source)
        self.assertIn("if (canonicalSeed)", source)
        self.assertIn("path !== '/learning-intelligence'", source)
        self.assertIn("event.preventDefault()", source)

    def test_learning_intelligence_seed_pages_have_one_current_child_and_a_context_only_parent(self):
        expected_child_pages = {
            "learning-intelligence.html": "/learning-intelligence",
            "learning-profile.html": "/learning-profile",
            "review-schedule.html": "/review-schedule",
            "learning-diagnostics.html": "/learning-diagnostics",
        }

        for filename, current_href in expected_child_pages.items():
            with self.subTest(filename=filename):
                page = self._static(filename)
                self.assertIn('class="dashboard-nav-item active nav-context" data-nav-key="learning"', page)
                self.assertNotIn('data-nav-key="learning" href="/learning-intelligence" aria-current="page"', page)
                self.assertEqual(1, page.count('aria-current="page"'))
                self.assertIn(
                    f'class="dashboard-nav-subitem active" href="{current_href}" aria-current="page"',
                    page,
                )

    def test_navigation_configuration_reconciles_visibility_without_a_second_mount(self):
        source = self._static("nav-normalize.js")

        self.assertIn("const studyAreaVisibilityCacheKey = 'dlms.studyAreaVisibility.v1'", source)
        self.assertIn("const initialStudyAreaVisibility = readCachedStudyAreaVisibility()", source)
        self.assertIn("data-nav-key=\"${key}\"", source)
        self.assertIn("if (navItem) navItem.hidden = !visible", source)
        self.assertNotIn("form[action=\"/settings/navigation/save\"]", source)

        configuration_sync = source[source.rindex("portalConfigPromise.then(cfg =>"):source.index("themeSelect.addEventListener('change'")]
        self.assertIn("applyStudyAreaVisibility(visibility)", configuration_sync)
        self.assertIn("cacheStudyAreaVisibility(visibility)", configuration_sync)
        self.assertNotIn("mountNavigation(", configuration_sync)

    def test_quick_theme_selector_waits_for_persisted_theme_before_display(self):
        source = self._static("nav-normalize.js")
        theme_initialization = source[
            source.index("const themeQuick = document.createElement('div')"):
            source.index("themeSelect.addEventListener('change'")
        ]

        # The compact selector gets its complete catalog from the server's
        # registry, and cannot submit before its saved choice is applied.
        self.assertIn('aria-label="DLMS theme" disabled', theme_initialization)
        self.assertIn("cfg?.theme_groups", theme_initialization)
        self.assertIn("new Option(item.name, item.id)", theme_initialization)
        self.assertIn("themeQuick.hidden = true", theme_initialization)
        self.assertIn("themeQuick.hidden = false", theme_initialization)
        self.assertLess(
            theme_initialization.index("themeSelect.value = cfg.theme"),
            theme_initialization.index("themeQuick.hidden = false"),
        )

    def test_image_editor_context_link_uses_system_tools(self):
        image_editor_template = Path(
            dlms.TEMPLATE_ROOT, "admin", "image-editor.html"
        ).read_text(encoding="utf-8")
        self.assertIn("← System Tools", image_editor_template)
        self.assertNotIn("← Back to Maintenance", image_editor_template)

    def test_medical_empty_state_uses_dedicated_semantic_spacing_rules(self):
        with mock.patch.object(medical_routes, "_medical_pack_page_data", return_value=(None, [], [])):
            page = self.client.get("/medical").get_data(as_text=True)
        css = self._static("style.css")

        self.assertIn("medical-empty-state-panel", page)
        self.assertIn(".medical-study-page .medical-empty-state-panel", css)
        self.assertIn("padding: var(--dlms-space-xl)", css)
        self.assertIn("padding: var(--dlms-space-lg)", css)
        self.assertIn("grid-template-columns: max-content minmax(0, 1fr)", css)
        self.assertIn("overflow-wrap: anywhere", css)
        self.assertIn("var(--theme-muted-text", css)

    def test_study_summary_supporting_text_uses_shared_full_width_treatment(self):
        pack = {"name": "IT Study", "version": "1"}
        with mock.patch.object(it_routes, "_it_pack_page_data", return_value=(pack, [], [], [])):
            page = self.client.get("/it").get_data(as_text=True)
        css = self._static("style.css")

        self.assertIn("IT / Cybersecurity packs", page)
        blocks = re.findall(r"([^{}]+)\{([^}]*)\}", css)
        summary_rules = [
            body for prelude, body in blocks
            if ".medical-summary-grid .dashboard-stat-card" in prelude
            and ".law-hub-summary .dashboard-stat-card" in prelude
        ]
        self.assertTrue(summary_rules)
        self.assertTrue(any(
            "grid-template-columns: minmax(0, 1fr)" in rule
            for rule in summary_rules
        ))
        support_rules = [
            body for prelude, body in blocks
            if ".medical-summary-grid .dashboard-stat-card > small" in prelude
            and ".law-hub-summary .dashboard-stat-card > small" in prelude
        ]
        self.assertTrue(support_rules)
        self.assertTrue(any("overflow-wrap: break-word" in rule for rule in support_rules))
        self.assertTrue(any("word-break: normal" in rule for rule in support_rules))
        self.assertFalse(any("overflow-wrap: anywhere" in rule for rule in support_rules))

    def test_learning_intelligence_modal_is_viewport_safe_and_focus_managed(self):
        page = self._static("learning-intelligence.html")
        css = self._static("style.css")

        self.assertIn("learning-intelligence-model-close", page)
        self.assertNotIn('class="help-lightbox-close" data-li-model-close', page)
        self.assertIn("previousModalFocus", page)
        self.assertIn("requestAnimationFrame(()=>modalCloseButton.focus())", page)
        self.assertIn("focusTarget?.focus?.()", page)
        self.assertIn("if(e.key!=='Tab')return", page)
        self.assertIn("data-li-model-close", page)
        self.assertIn("max-height: calc(100dvh - 24px)", css)
        self.assertIn(".learning-intelligence-model-dialog", css)
        self.assertIn("overflow: auto", css)
        self.assertIn(".learning-intelligence-model-close", css)

    def test_learning_intelligence_summary_uses_full_width_text_rows(self):
        page = self._static("learning-intelligence.html")
        css = self._static("style.css")

        card = re.search(
            r"\.learning-intelligence-summary\s+\.dashboard-stat-card\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(card)
        self.assertIn("grid-template-columns:minmax(0,1fr)", card.group(1))
        self.assertIn("min-height:124px", card.group(1))

        text_rows = re.search(
            r"\.learning-intelligence-summary\s+\.dashboard-stat-card>span,\s*"
            r"\.learning-intelligence-summary\s+\.dashboard-stat-card>strong,\s*"
            r"\.learning-intelligence-summary\s+\.dashboard-stat-card>small\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(text_rows)
        self.assertIn("width:100%", text_rows.group(1))
        self.assertIn("overflow-wrap:break-word", text_rows.group(1))
        self.assertIn("word-break:normal", text_rows.group(1))

        self.assertRegex(
            css,
            r"@media\(max-width:1100px\)\s*\{\s*\.learning-intelligence-summary"
            r"\s*\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)",
        )
        self.assertRegex(
            css,
            r"@media\(max-width:560px\)\s*\{\.learning-intelligence-summary"
            r"\{grid-template-columns:1fr;\}",
        )

        action = re.search(
            r"\.learning-intelligence-page\s+\.build-secondary-link\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(action)
        self.assertIn("flex:0 0 auto", action.group(1))
        self.assertIn("max-width:100%", action.group(1))
        self.assertIn("white-space:normal", action.group(1))
        # Six existing controls, two fallback links, two saved-review actions,
        # the explicit AI Study Package export link and concept disclosure.
        self.assertEqual(page.count('class="build-secondary-link"'), 12)
        self.assertIn('id="liConceptToggle" type="button" aria-expanded="true" aria-controls="liConceptBody"', page)
        self.assertIn('id="liConceptBody" role="region" aria-labelledby="liConceptTitle"', page)
        self.assertIn('<a class="build-secondary-link" href="/ai-study-package">Prepare AI Study Package</a>', page)
        alternatives = re.search(r'<div id="liSmartReviewAlternatives"[^>]*hidden>(.*?)</div>', page, re.S)
        self.assertIsNotNone(alternatives)
        self.assertIn('class="build-secondary-link" href="/library">Practice from Quiz Library', alternatives[1])
        self.assertIn('class="build-secondary-link" href="/learning-scope">Check Learning Scope', alternatives[1])
        start = 'class="build-secondary-link" data-dlms-quick-start="study" data-review-action-result hidden'
        self.assertIn('<a id="liSmartReviewStart" ' + start, page)
        concept = re.search(r'<form class="li-concept-review-form".*?</form>', page, re.S)
        self.assertIsNotNone(concept)
        self.assertIn('<a ' + start, concept[0])
        self.assertIn('href="/learning-scope">Manage Learning Scope</a>', page)
        self.assertIn('class="build-secondary-link" id="liModelButton"', page)
        self.assertIn('class="build-secondary-link" id="liToggleZeroEvidence"', page)
        self.assertIn("Your score combines four things", page)
        for contribution in ("55%", "20%", "15%", "10%"):
            self.assertIn(f"<span>{contribution}</span>", page)
        self.assertIn("Not enough data", page)
        self.assertIn("mastery is capped at 59", page)
        self.assertIn("at 74 with three or four responses", page)
        self.assertIn("Weak area", page)
        self.assertIn("Trend is different from Mastery", page)
        self.assertIn('<summary tabindex="0">Technical details</summary>', page)
        self.assertIn("state.model.generated_practice", page)
        self.assertIn("button:not([disabled]), summary, [href]", page)

    def test_review_schedule_summary_uses_full_width_text_rows(self):
        page = self._static("review-schedule.html")
        css = self._static("style.css")

        card = re.search(
            r"\.review-schedule-summary\s+\.dashboard-stat-card\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(card)
        self.assertIn("grid-template-columns:minmax(0,1fr)", card.group(1))
        self.assertIn("grid-template-rows:auto auto minmax(0,1fr)", card.group(1))
        self.assertIn("align-items:start", card.group(1))
        self.assertIn("min-height:124px", card.group(1))

        text_rows = re.search(
            r"\.review-schedule-summary\s+\.dashboard-stat-card>span,\s*"
            r"\.review-schedule-summary\s+\.dashboard-stat-card>strong,\s*"
            r"\.review-schedule-summary\s+\.dashboard-stat-card>small\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(text_rows)
        self.assertIn("width:100%", text_rows.group(1))
        self.assertIn("overflow-wrap:break-word", text_rows.group(1))
        self.assertIn("word-break:normal", text_rows.group(1))

        for label, value_id in (
            ("DUE QUESTIONS", "nrsDue"),
            ("OVERDUE", "nrsOverdue"),
            ("NEXT 7 DAYS", "nrsUpcoming"),
            ("NOT SCHEDULED", "nrsUnscheduled"),
        ):
            self.assertRegex(
                page,
                rf'<article class="dashboard-stat-card"><span>{label}</span>'
                rf'<strong id="{value_id}">—</strong><small>[^<]+</small></article>',
            )

        self.assertRegex(
            css,
            r"@media\(max-width:900px\)\{\.review-schedule-summary,"
            r"\.learning-profile-retention-grid\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)",
        )
        self.assertRegex(
            css,
            r"@media\(max-width:560px\)\{\.review-schedule-summary,"
            r"\.learning-profile-retention-grid\{grid-template-columns:1fr;\}",
        )

    def test_review_schedule_question_queue_is_collapsible_and_filterable(self):
        page = self._static("review-schedule.html")
        css = self._static("style.css")

        self.assertIn(
            'class="dashboard-panel native-review-list-panel" id="nrsQueuePanel"',
            page,
        )
        self.assertIn(
            'id="nrsQueueToggle" class="native-review-queue-toggle" type="button" aria-expanded="true" aria-controls="nrsQueueBody"',
            page,
        )
        self.assertIn('id="nrsQueueBody" class="native-review-queue-body"', page)
        self.assertIn('id="nrsQueueCount" class="native-review-queue-count" role="status" aria-live="polite"', page)
        self.assertIn(
            '<input id="nrsSearch" class="learning-intelligence-search"',
            page,
        )
        self.assertIn('aria-label="Search scheduled questions"', page)
        self.assertIn(
            'role="group" aria-label="Filter Question Queue by status"', page
        )
        for status, label in (
            ("all", "All"),
            ("overdue", "Overdue"),
            ("due", "Due now"),
            ("upcoming", "Upcoming"),
            ("unscheduled", "Not yet scheduled"),
        ):
            self.assertRegex(
                page,
                rf'data-question-status="{status}"[^>]*aria-pressed="(?:true|false)"'
                rf'>{label}</button>',
            )
        self.assertIn("questionQueueCollapseKey='dlms.reviewSchedule.questionQueueCollapsed'", page)
        self.assertIn("body.hidden=!expanded", page)
        self.assertIn("toggle.setAttribute('aria-expanded',String(expanded))", page)
        self.assertIn("item.schedule_state===status", page)
        self.assertIn("No questions match the current search and status filter.", page)

        header = re.search(r"\.native-review-list-head\s*\{([^}]*)\}", css)
        self.assertIsNotNone(header)
        self.assertIn("grid-template-columns:minmax(0,1fr) auto", header.group(1))
        self.assertIn("padding:22px", header.group(1))
        self.assertRegex(
            css,
            r"@media\(max-width:560px\)[\s\S]*?\.native-review-list-head"
            r"\{padding:18px;\}",
        )
        self.assertRegex(
            css,
            r"@container \(max-width: 760px\)[\s\S]*?"
            r"\.native-review-queue-toolbar \.learning-intelligence-search\s*"
            r"\{[\s\S]*?width: 100%;[\s\S]*?max-width: none;\s*\}",
        )

    def test_learning_intelligence_sticky_practice_cells_have_opaque_theme_base(self):
        css = self._static("style.css")
        for selector, overlay in (
            (r"\.learning-intelligence-table th:last-child", "--theme-surface-2"),
            (r"\.learning-intelligence-table td:last-child", "--theme-panel-1"),
        ):
            with self.subTest(selector=selector):
                rules = re.findall(selector + r"\s*\{([^}]*)\}", css)
                self.assertTrue(rules)
                self.assertTrue(any(
                    "background-color:var(--theme-body-base" in body
                    and "background-image:linear-gradient" in body
                    and body.count(overlay) >= 2
                    for body in rules
                ))


if __name__ == "__main__":
    unittest.main()
