import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation
ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers


class ThemeSystemTests(unittest.TestCase):
    @staticmethod
    def _style_css():
        path = os.path.join(os.path.dirname(dlms.__file__), "static", "style.css")
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def _help_css():
        path = os.path.join(os.path.dirname(dlms.__file__), "static", "help-docs.css")
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def _rule_blocks(css, selector):
        return [
            body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
            if selector in {item.strip() for item in prelude.split(",")}
        ]

    @staticmethod
    def _css_variables(css):
        return dict(re.findall(r"--([\w-]+):\s*([^;]+);", css))

    @staticmethod
    def _rgba(value):
        value = value.strip()
        if value.startswith("#"):
            raw = value[1:]
            if len(raw) == 3:
                raw = "".join(x * 2 for x in raw)
            return tuple(int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1.0,)
        match = re.fullmatch(r"rgba?\(([^)]+)\)", value)
        if not match:
            raise AssertionError(f"Unsupported test color: {value}")
        parts = [float(x.strip()) for x in match.group(1).split(",")]
        alpha = parts[3] if len(parts) == 4 else 1.0
        return tuple(x / 255 for x in parts[:3]) + (alpha,)

    @classmethod
    def _composite(cls, foreground, background):
        fg = cls._rgba(foreground)
        bg = cls._rgba(background)[:3] if isinstance(background, str) else background
        return tuple(fg[i] * fg[3] + bg[i] * (1 - fg[3]) for i in range(3))

    @staticmethod
    def _luminance(rgb):
        linear = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    @classmethod
    def _contrast(cls, foreground, background_rgb):
        fg_rgb = cls._rgba(foreground)[:3]
        first, second = cls._luminance(fg_rgb), cls._luminance(background_rgb)
        return (max(first, second) + 0.05) / (min(first, second) + 0.05)

    def test_portal_config_default_theme_is_purple_gold(self):
        with tempfile.TemporaryDirectory() as td:
            portal = os.path.join(td, "config", "portal.json")
            with mock.patch.object(dlms, "PORTAL_CONFIG", portal):
                cfg = dlms.load_portal_config()
            self.assertEqual(cfg["theme"], "purple-gold")
            with open(portal, "r", encoding="utf-8") as config_file:
                self.assertEqual(json.load(config_file)["theme"], "purple-gold")

    def test_missing_theme_uses_default_without_rewriting_legacy_config(self):
        with tempfile.TemporaryDirectory() as td:
            portal = os.path.join(td, "portal.json")
            with open(portal, "w", encoding="utf-8") as config_file:
                json.dump({"title": "Legacy installation"}, config_file)

            with mock.patch.object(dlms, "PORTAL_CONFIG", portal):
                cfg = dlms.load_portal_config()

            self.assertEqual(cfg["theme"], "purple-gold")
            with open(portal, "r", encoding="utf-8") as config_file:
                self.assertNotIn("theme", json.load(config_file))

    def test_each_explicitly_saved_theme_remains_selected(self):
        client = dlms.app.test_client()
        for theme in ("light", "dark", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme), tempfile.TemporaryDirectory() as td:
                portal = os.path.join(td, "portal.json")
                with open(portal, "w", encoding="utf-8") as config_file:
                    json.dump({"title": "Saved preference", "theme": theme}, config_file)

                with mock.patch.object(dlms, "PORTAL_CONFIG", portal):
                    first_load = dlms.load_portal_config()
                    second_load = dlms.load_portal_config()
                    with mock.patch.object(dlms, "load_portal_config", return_value=second_load):
                        appearance = client.get("/settings/appearance").get_data(as_text=True)

                self.assertEqual(first_load["theme"], theme)
                self.assertEqual(second_load["theme"], theme)
                self.assertRegex(
                    appearance,
                    rf'<option value="{re.escape(theme)}" selected>',
                )
                with open(portal, "r", encoding="utf-8") as config_file:
                    self.assertEqual(json.load(config_file)["theme"], theme)

    def test_dynamic_css_contains_theme_variables(self):
        client = dlms.app.test_client()
        response = client.get("/dynamic.css")
        self.assertEqual(response.status_code, 200)
        css = response.get_data(as_text=True)
        self.assertIn("--theme-page-text", css)
        self.assertIn("--theme-accent", css)
        self.assertIn("--theme-accent-text", css)
        self.assertIn("--theme-color-scheme", css)

    def test_help_components_use_shared_semantic_theme_tokens(self):
        css = self._help_css()
        expected = {
            ".help-panel": (
                "--theme-panel-1", "--theme-panel-2", "--theme-border",
                "--theme-page-text",
            ),
            ".help-panel p": ("--theme-muted-text",),
            ".help-card": (
                "--theme-surface", "--theme-border-soft", "--theme-page-text",
            ),
            ".help-card p": ("--theme-muted-text",),
            ".help-steps > div": ("--theme-muted-text",),
            ".help-shot": ("--theme-surface-2", "--theme-border-soft"),
            ".help-shot figcaption": (
                "--theme-surface", "--theme-muted-text", "--theme-border-soft",
            ),
            ".help-toc": (
                "--theme-surface", "--theme-page-text", "--theme-border-soft",
            ),
            ".help-toc a": ("--theme-muted-text",),
            ".help-topic-nav a": (
                "--theme-surface", "--theme-link", "--theme-border-soft",
            ),
            ".help-index-card": (
                "--theme-panel-1", "--theme-panel-2", "--theme-page-text",
            ),
            ".help-lightbox-dialog": (
                "--theme-surface-2", "--theme-border", "--theme-shadow",
            ),
            ".help-lightbox-caption": (
                "--theme-surface", "--theme-muted-text", "--theme-border-soft",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing Help CSS rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must resolve through semantic theme tokens {tokens}",
                )

    def test_help_step_markup_variants_share_theme_aware_styling(self):
        css = self._help_css()
        step = self._rule_blocks(css, ".help-steps > div")
        self.assertTrue(step)
        self.assertTrue(any("counter-increment: helpstep" in block for block in step))
        self.assertTrue(any("position: relative" in block for block in step))
        self.assertTrue(any("display: block" in block for block in step))
        self.assertTrue(any("min-width: 0" in block for block in step))
        self.assertTrue(any("padding-left: 42px" in block for block in step))
        self.assertTrue(any("overflow-wrap: break-word" in block for block in step))
        self.assertTrue(any("word-break: normal" in block for block in step))
        self.assertFalse(any("grid-template-columns" in block for block in step))
        self.assertTrue(any("--theme-muted-text" in block for block in step))

        marker = self._rule_blocks(css, ".help-steps > div::before")
        self.assertTrue(marker)
        self.assertTrue(any("position: absolute" in block for block in marker))
        self.assertTrue(any("--theme-accent" in block for block in marker))
        self.assertTrue(any("--theme-body-base" in block for block in marker))

    def test_help_navigation_and_focus_states_are_theme_aware(self):
        css = self._help_css()
        toc_state = self._rule_blocks(css, ".help-toc a.active")
        self.assertTrue(toc_state)
        self.assertTrue(any("--theme-heading" in block for block in toc_state))
        self.assertTrue(any("--theme-accent" in block for block in toc_state))
        self.assertTrue(any("--theme-surface-2" in block for block in toc_state))

        visited = self._rule_blocks(css, ".help-doc a:visited")
        self.assertTrue(any("--theme-link" in block for block in visited))

        focus = self._rule_blocks(css, ".help-doc a:focus-visible")
        self.assertTrue(focus)
        self.assertTrue(any("outline: 3px solid var(--theme-accent-text" in block for block in focus))
        self.assertTrue(any("outline-offset: 3px" in block for block in focus))

    def test_help_text_contrast_across_all_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface"], panel)
                surface_2 = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                combinations = {
                    "panel body": (variables["theme-muted-text"], panel),
                    "nested card body": (variables["theme-muted-text"], surface),
                    "panel heading": (variables["theme-heading"], panel),
                    "nested card text": (variables["theme-page-text"], surface),
                    "topic link": (variables["theme-link"], surface),
                    "path text": (variables["theme-accent-text"], surface_2),
                    "step marker": (variables["theme-body-base"], accent),
                }
                for role, (foreground, background) in combinations.items():
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{theme} Help {role} is only {ratio:.2f}:1",
                    )

    def test_ethereal_save_and_restore_preserve_unrelated_settings(self):
        client = dlms.app.test_client()
        with tempfile.TemporaryDirectory() as td:
            portal = Path(td) / "portal.json"
            initial = {"title": "My study", "theme": "light", "background_image": "custom.png",
                       "ai_helper_enabled": True, "custom_legacy_setting": {"keep": [1, 2]}}
            portal.write_text(json.dumps(initial), encoding="utf-8")
            with mock.patch.object(dlms, "PORTAL_CONFIG", str(portal)):
                response = client.post("/settings/appearance/save", data={"theme": "ethereal"},
                                       headers=csrf_headers(client))
                self.assertEqual(response.status_code, 302)
                saved = json.loads(portal.read_text(encoding="utf-8"))
                for key, value in initial.items():
                    self.assertEqual(saved[key], "ethereal" if key == "theme" else value)
                self.assertEqual(dlms.load_portal_config()["theme"], "ethereal")
                # A restored portal document uses the same additive theme field.
                self.assertEqual(dlms._validate_restored_json(portal, "config/portal.json")["theme"], "ethereal")
                for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
                    response = client.post("/api/theme", json={"theme": theme}, headers=csrf_headers(client))
                    self.assertEqual(response.get_json(), {"ok": True, "theme": theme})
                    self.assertEqual(dlms.load_portal_config()["theme"], theme)
                    self.assertEqual(json.loads(portal.read_text())["custom_legacy_setting"], initial["custom_legacy_setting"])

    def test_ethereal_selection_and_control_contrast(self):
        client = dlms.app.test_client()
        with mock.patch.object(dlms, "load_portal_config", return_value={"theme": "ethereal"}):
            response = client.get("/dynamic.css")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        variables = self._css_variables(response.get_data(as_text=True))
        selected = self._rgba(variables["theme-selection-bg"])[:3]
        self.assertGreaterEqual(self._contrast(variables["theme-selection-text"], selected), 7)
        for token in ("theme-body-base", "theme-panel-1", "theme-surface-2", "theme-input-bg"):
            surface = self._rgba(variables[token])[:3]
            self.assertGreaterEqual(self._contrast(variables["theme-selection-bg"], surface), 3)
            self.assertGreaterEqual(self._contrast(variables["theme-control-border"], surface), 3)
        for theme in ("light", "dark", "purple-gold", "maroon-gold"):
            with mock.patch.object(dlms, "load_portal_config", return_value={"theme": theme}):
                css = client.get("/dynamic.css").get_data(as_text=True)
            self.assertNotIn("--theme-display-font:", css)
            self.assertNotIn("--theme-selection-bg:", css)

    def test_theme_api_rejects_unknown_theme(self):
        client = dlms.app.test_client()
        response = client.post("/api/theme", json={"theme": "neon-rainbow"}, headers=csrf_headers(client))
        self.assertEqual(response.status_code, 400)

    def test_theme_api_accepts_supported_theme(self):
        client = dlms.app.test_client()
        with tempfile.TemporaryDirectory() as td:
            portal = os.path.join(td, "portal.json")
            with mock.patch.object(dlms, "PORTAL_CONFIG", portal):
                with mock.patch.object(dlms, "load_portal_config", return_value={"title": "DLMS", "theme": "dark"}):
                    response = client.post("/api/theme", json={"theme": "purple-gold"}, headers=csrf_headers(client))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["theme"], "purple-gold")
                with open(portal, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertEqual(saved["theme"], "purple-gold")

    def test_theme_api_accepts_maroon_gold_theme(self):
        client = dlms.app.test_client()
        with tempfile.TemporaryDirectory() as td:
            portal = os.path.join(td, "portal.json")
            with mock.patch.object(dlms, "PORTAL_CONFIG", portal):
                with mock.patch.object(dlms, "load_portal_config", return_value={"title": "DLMS", "theme": "dark"}):
                    response = client.post("/api/theme", json={"theme": "maroon-gold"}, headers=csrf_headers(client))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["theme"], "maroon-gold")
                with open(portal, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertEqual(saved["theme"], "maroon-gold")

    def test_maroon_gold_dynamic_css_uses_umn_palette(self):
        client = dlms.app.test_client()
        with mock.patch.object(dlms, "load_portal_config", return_value={"title": "DLMS", "theme": "maroon-gold", "background_image": None}):
            response = client.get("/dynamic.css")
        self.assertEqual(response.status_code, 200)
        css = response.get_data(as_text=True).lower()
        self.assertIn("--theme-accent: #ffcc33", css)
        self.assertIn("--theme-accent-2: #ffb71e", css)
        self.assertIn("--theme-link: #ffde7a", css)
        self.assertIn("--theme-sidebar-1: rgba(91,0,19,.98)", css)
        self.assertIn("--theme-panel-1: rgba(31,32,36,.95)", css)
        self.assertIn("--theme-body-base: #0d0e10", css)

    def test_live_color_scheme_marks_only_light_palette_as_light(self):
        client = dlms.app.test_client()
        expected = {
            "light": "light",
            "dark": "dark",
            "purple-gold": "dark",
            "maroon-gold": "dark",
            "ethereal": "dark",
        }
        for theme, scheme in expected.items():
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True)
                self.assertIn(f"--theme-color-scheme: {scheme}", css)

    def test_dashboard_destructive_and_success_states_are_light_dark_aware(self):
        css = self._style_css()
        variables = self._css_variables(css)
        expected_tokens = {
            "dashboard-destructive-text": "light-dark(#8f2435, #ff6262)",
            "dashboard-destructive-surface-1": "light-dark(#f8e7ea, rgba(86,15,22,.32))",
            "dashboard-destructive-surface-2": "light-dark(#f4dde1, rgba(50,10,16,.24))",
            "dashboard-destructive-border": "light-dark(#d6959e, rgba(255,65,65,.68))",
            "dashboard-success-text": "light-dark(#105f3d, #4ed98a)",
            "dashboard-success-emphasis": "light-dark(#12613f, #5af08d)",
            "dashboard-success-heading": "light-dark(#16784f, #55e48f)",
            "dashboard-success-surface": "light-dark(#d3eadf, rgba(15,98,55,.22))",
            "dashboard-success-badge-surface": "light-dark(#d5eadf, rgba(18,112,56,.20))",
            "dashboard-success-border": "light-dark(#78aa91, rgba(52,196,112,.36))",
            "score-pill-good-text": "light-dark(#16784f, #86e8bb)",
            "score-pill-good-surface": "light-dark(rgba(34,155,98,.10), rgba(27,114,81,.18))",
            "score-pill-good-border": "light-dark(rgba(34,155,98,.27), rgba(75,212,154,.28))",
            "score-pill-warn-text": "light-dark(#8a6300, #edd681)",
            "score-pill-warn-surface": "light-dark(rgba(204,155,33,.12), rgba(112,87,20,.18))",
            "score-pill-warn-border": "light-dark(rgba(204,155,33,.28), rgba(226,189,88,.28))",
            "score-pill-bad-text": "light-dark(#b93d52, #ff9da3)",
            "score-pill-bad-surface": "light-dark(rgba(198,63,82,.10), rgba(123,41,48,.20))",
            "score-pill-bad-border": "light-dark(rgba(198,63,82,.28), rgba(239,119,127,.28))",
        }
        for name, value in expected_tokens.items():
            with self.subTest(token=name):
                # New themes may override a semantic role. The original five
                # still resolve to exactly this unchanged light/dark fallback.
                actual = variables.get(name)
                self.assertTrue(actual.startswith("var(--theme-semantic-"), actual)
                self.assertTrue(actual.endswith(", " + value + ")"), actual)

        shutdown_rules = {
            ".dashboard-shutdown": (
                "var(--dashboard-destructive-text)",
                "var(--dashboard-destructive-surface-1)",
                "var(--dashboard-destructive-surface-2)",
                "var(--dashboard-destructive-border)",
            ),
            ".dashboard-shutdown:hover:not(:disabled)": (
                "light-dark(#761b2c, #fff)",
                "light-dark(#f1d2d8, rgba(172,28,39,.68))",
                "light-dark(#ecc7ce, rgba(104,17,26,.62))",
                "light-dark(#bd6674, rgba(255,91,91,.95))",
            ),
            ".dashboard-shutdown:active:not(:disabled)": (
                "light-dark(#681523, #fff)",
                "light-dark(#e7bcc4, rgba(172,28,39,.68))",
                "light-dark(#e1afb8, rgba(104,17,26,.62))",
                "light-dark(#ad4c5c, rgba(255,91,91,.95))",
                "light-dark(rgba(104,21,38,.18), rgba(0,0,0,.4))",
            ),
            ".dashboard-shutdown:focus-visible": (
                "light-dark(#a52e40, var(--theme-accent-text, #78bfff))",
            ),
            ".dashboard-shutdown:disabled": (
                "cursor: not-allowed",
                "light-dark(#76636a, #bca0a5)",
                "light-dark(#ece7e8, rgba(64,27,34,.42))",
                "light-dark(#e8e1e3, rgba(42,22,29,.36))",
                "light-dark(#c8babe, rgba(180,100,110,.35))",
                "transform: none",
            ),
        }
        for selector, declarations in shutdown_rules.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(any(
                    all(declaration in block for declaration in declarations)
                    for block in blocks
                ))

        success_rules = {
            ".dashboard-activity-panel .dashboard-heading-icon": (
                "var(--dashboard-success-heading)",
            ),
            ".dashboard-activity-status": (
                "var(--dashboard-success-text)",
                "var(--dashboard-success-surface)",
                "var(--dashboard-success-border)",
                "font-weight: 800",
            ),
            ".dashboard-score.score-good": (
                "var(--score-pill-good-text)",
                "var(--score-pill-good-surface)",
                "var(--score-pill-good-border)",
            ),
        }
        for selector, declarations in success_rules.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(any(
                    all(declaration in block for declaration in declarations)
                    for block in blocks
                ))

        light_contrast_pairs = (
            ("Shutdown normal", "#8f2435", "#f8e7ea"),
            ("Shutdown normal gradient end", "#8f2435", "#f4dde1"),
            ("Shutdown hover", "#761b2c", "#f1d2d8"),
            ("Shutdown hover gradient end", "#761b2c", "#ecc7ce"),
            ("Shutdown pressed", "#681523", "#e7bcc4"),
            ("Shutdown pressed gradient end", "#681523", "#e1afb8"),
            ("Shutdown disabled", "#76636a", "#ece7e8"),
            ("Recent Activity check", "#105f3d", "#d3eadf"),
            ("Recent Activity heading", "#16784f", "#ffffff"),
        )
        for role, foreground, background in light_contrast_pairs:
            with self.subTest(role=role):
                ratio = self._contrast(foreground, self._rgba(background)[:3])
                self.assertGreaterEqual(
                    ratio, 4.5, f"{role} contrast is only {ratio:.2f}:1",
                )

        score_contrast_pairs = (
            ("Good score", "#16784f", "rgba(34,155,98,.10)"),
            ("Intermediate score", "#8a6300", "rgba(204,155,33,.12)"),
            ("Low score", "#b93d52", "rgba(198,63,82,.10)"),
        )
        for role, foreground, translucent_background in score_contrast_pairs:
            with self.subTest(role=role):
                background = self._composite(translucent_background, "#ffffff")
                ratio = self._contrast(foreground, background)
                self.assertGreaterEqual(
                    ratio, 4.5, f"{role} contrast is only {ratio:.2f}:1",
                )

    def test_dashboard_and_history_score_pills_share_semantic_tokens(self):
        css = self._style_css()
        states = {
            "good": ("good", "good"),
            "warn": ("warn", "warn"),
            "bad": ("bad", "bad"),
        }
        for state, (dashboard_state, history_state) in states.items():
            with self.subTest(state=state):
                dashboard_blocks = self._rule_blocks(
                    css, f".dashboard-score.score-{dashboard_state}",
                )
                history_blocks = self._rule_blocks(
                    css, f".history-score-badge.{history_state}",
                )
                expected = (
                    f"color: var(--score-pill-{state}-text)",
                    f"background: var(--score-pill-{state}-surface)",
                )
                self.assertTrue(any(
                    all(declaration in block for declaration in expected)
                    and f"var(--score-pill-{state}-border)" in block
                    for block in dashboard_blocks
                ))
                self.assertTrue(any(
                    all(declaration in block for declaration in expected)
                    and f"var(--score-pill-{state}-border)" in block
                    for block in history_blocks
                ))

    def test_light_readability_colors_preserve_dark_component_colors(self):
        css = self._style_css()
        expected_rules = {
            ".history-table-review": "color: light-dark(#285d8f, #dcecff) !important",
            ".analytics-review-button": "color: light-dark(#285d8f, #a9d4ff) !important",
            ".analytics-history-link": "color: light-dark(#285d8f, #9fd0ff) !important",
            ".analytics-score-pill.good": "color: light-dark(#16784f, #7ee5ab) !important",
            ".analytics-score-pill.warn": "color: light-dark(#8a6300, #ffd37a) !important",
            ".analytics-score-pill.bad": "color: light-dark(#b93d52, #ff9eaa) !important",
            ".history-score-badge.good": "color: var(--score-pill-good-text) !important",
            ".history-score-badge.warn": "color: var(--score-pill-warn-text) !important",
            ".history-score-badge.bad": "color: var(--score-pill-bad-text) !important",
            ".dashboard-score.score-good": "color: var(--score-pill-good-text) !important",
            ".dashboard-score.score-warn": "color: var(--score-pill-warn-text) !important",
            ".dashboard-score.score-bad": "color: var(--score-pill-bad-text) !important",
            ".analytics-trend.good": "color:light-dark(#19764e, #7ee5ab) !important",
            ".analytics-trend.bad": "color:light-dark(#c43d52, #ff9eaa) !important",
            ".li-weak-score": "color: light-dark(#b5374d, #ff9ca7) !important",
            ".li-status-weak": "color:#ff9ba6",
        }
        for selector, declaration in expected_rules.items():
            with self.subTest(selector=selector):
                blocks = [
                    body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
                    if selector in {item.strip() for item in prelude.split(",")}
                ]
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(
                    any(declaration in block for block in blocks),
                    f"{selector} must select its accessible dark color through light-dark()",
                )

    def test_every_palette_accent_text_meets_normal_text_contrast(self):
        client = dlms.app.test_client()
        expected = {
            "dark": "#78bfff",
            "light": "#075f9f",
            "purple-gold": "#ffd85a",
            "maroon-gold": "#ffde7a",
        }
        for theme, expected_color in expected.items():
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                self.assertEqual(variables.get("theme-accent-text"), expected_color)
                for surface_name in ("theme-panel-1", "theme-surface"):
                    surface = self._composite(
                        variables[surface_name], variables["theme-body-base"]
                    )
                    ratio = self._contrast(expected_color, surface)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} accent text is only {ratio:.2f}:1 on {surface_name}",
                    )

    def test_ai_builder_prompt_and_status_pill_use_semantic_theme_tokens(self):
        css = self._style_css()
        pill_blocks = re.findall(
            r"\.medical-ai-builder-page \.medical-ai-safety-pill\s*\{([^}]*)\}", css
        )
        self.assertTrue(pill_blocks)
        pill = pill_blocks[-1]
        self.assertIn("var(--theme-page-text", pill)
        self.assertIn("var(--theme-surface-2", pill)
        self.assertIn("var(--theme-border-soft", pill)
        self.assertNotIn(':root[style*="--theme-color-scheme: light"] .medical-ai-builder-page .medical-ai-safety-pill', css)

        prompt = re.search(r"\.medical-ai-prompt-box\s*\{([^}]*)\}", css).group(1)
        for token in ("--theme-input-bg", "--theme-input-text", "--theme-border-soft"):
            self.assertIn(token, prompt)
        self.assertIn("white-space: pre-wrap", prompt)
        self.assertIn("overflow-wrap: anywhere", prompt)

        panel = re.search(
            r"\.medical-ai-builder-page \.medical-ai-prompt-panel\s*\{([^}]*)\}", css
        ).group(1)
        self.assertIn("padding: var(--dlms-space-xl)", panel)
        pill_spacing = re.search(
            r"\.medical-ai-prompt-panel \.medical-ai-safety-pill\s*\{([^}]*)\}", css
        ).group(1)
        self.assertIn("margin-top: var(--dlms-space-xs)", pill_spacing)
        self.assertIn("margin-right: var(--dlms-space-xs)", pill_spacing)

    def test_ai_builder_status_pill_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                pill_background = self._composite(variables["theme-surface-2"], panel)
                ratio = self._contrast(variables["theme-page-text"], pill_background)
                self.assertGreaterEqual(
                    ratio, 4.5, f"{theme} AI Builder pill contrast is only {ratio:.2f}:1",
                )

    def test_ai_builder_assurance_chips_share_readable_metadata_chip_treatment(self):
        css = self._style_css()
        chips = re.search(
            r"\.medical-ai-builder-points span,\s*\.medical-ai-rules-grid span\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(chips)
        for declaration in (
            "padding: 6px 9px", "border-radius: 999px", "--theme-page-text",
            "--theme-accent", "--theme-surface-2", "--theme-border-soft",
            "font-size: 12px", "font-weight: 700", "opacity: 1",
        ):
            self.assertIn(declaration, chips.group(1))

        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                background = tuple(
                    accent[index] * .07 + surface[index] * .93
                    for index in range(3)
                )
                ratio = self._contrast(variables["theme-page-text"], background)
                self.assertGreaterEqual(
                    ratio, 4.5,
                    f"{theme} AI Builder assurance-chip contrast is only {ratio:.2f}:1",
                )

    def test_paste_quiz_and_preview_surfaces_use_semantic_theme_tokens(self):
        css = self._style_css()
        expected = {
            ".paste-preview-page > .container > .hero-title": (
                "--theme-heading", "--theme-panel-1", "--theme-panel-2",
                "--theme-border", "--theme-shadow",
            ),
            ".build-step-number": (
                "--theme-accent-text", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "12%", "42%",
            ),
            ".build-format-note": (
                "--theme-page-text", "--theme-accent", "--theme-surface",
                "--theme-border-soft", "6%",
            ),
            ".build-format-note strong": ("--theme-heading",),
            ".build-format-note code": (
                "--theme-accent-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".build-help-link": (
                "--theme-link", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "8%",
            ),
            ".build-help-link:hover": (
                "--theme-link-hover", "--theme-accent", "--theme-surface-2",
            ),
            ".build-preset-list > label": (
                "--theme-accent", "--theme-surface", "--theme-border-soft", "4%",
            ),
            ".build-preset-list strong": ("--theme-page-text",),
            ".paste-preview-summary": (
                "--theme-page-text", "--theme-accent", "--theme-surface",
                "--theme-border-soft", "6%",
            ),
            ".paste-preview-page .paste-preview-source": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".paste-preview-page .paste-preview-helper": ("--theme-muted-text", "opacity: 1"),
            ".paste-preview-page .paste-preview-confidence-title": ("--theme-page-text",),
            ".paste-preview-page .paste-preview-confidence-reason": ("--theme-muted-text", "opacity: 1"),
            ".paste-preview-page .paste-preview-suggestion-detail": ("--theme-muted-text", "opacity: 1"),
            ".paste-preview-page .paste-preview-suggestion-recommendation": (
                "--theme-muted-text", "opacity: 1",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing Paste workflow CSS rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must resolve through semantic theme tokens {tokens}",
                )

        client = dlms.app.test_client()
        with mock.patch.object(dlms, "load_portal_config", return_value={
            "title": "DLMS", "theme": "dark", "background_image": None,
            "enable_regex_replace": True,
        }):
            paste = client.get("/paste").get_data(as_text=True)
        self.assertEqual(3, paste.count('class="build-step-number"'))
        self.assertIn('class="build-format-note"', paste)
        self.assertIn('class="build-help-link"', paste)
        self.assertEqual(1, paste.count('<div class="build-preset-list">'))
        self.assertEqual(3, paste.count('name="preset_'))
        for option in (
            "Remove numbered prefixes", "Fix PDF / Microsoft wrapping",
            "Remove page headers / footers",
        ):
            with self.subTest(option=option):
                self.assertIn(option, paste)

        preview = client.post(
            "/preview_paste",
            data={
                "quiz_title": "Theme Preview",
                "quiz_text": (
                    "Which value is correct?\nA. One\nB. Two\n"
                    "Suggested Answer: B"
                ),
            },
            headers=csrf_headers(client, "/paste"),
        ).get_data(as_text=True)
        for class_name in (
            "paste-preview-page", "paste-preview-summary", "paste-preview-source",
            "paste-preview-helper", "paste-preview-suggestions",
            "paste-preview-confidence", "paste-preview-confidence-reason",
        ):
            with self.subTest(class_name=class_name):
                self.assertIn(class_name, preview)
        for legacy_style in (
            "background:#1a1a1a", "background:black", "background:#102020",
            "background:#222", "background:#333", "background:#252525",
            "opacity:.85", "opacity:.7", "opacity:.6",
        ):
            with self.subTest(legacy_style=legacy_style):
                self.assertNotIn(legacy_style, preview)

    def test_paste_preview_submit_palette_contrast_in_every_shipped_theme(self):
        from dlms.themes import THEME_REGISTRY

        client = dlms.app.test_client()
        css = re.sub(r"/\*.*?\*/", "", self._style_css(), flags=re.S)
        normal, = self._rule_blocks(css, ".build-primary-button:where(.paste-preview-submit)")
        hover, = self._rule_blocks(css, ".paste-preview-submit:hover")
        self.assertIn("--theme-primary-action-bg", normal)
        self.assertIn("--theme-paste-preview-hover-text", hover)
        self.assertIn("--theme-primary-action-bg", hover)
        self.assertIn("--theme-primary-action-text", hover)
        gradient = re.findall(r"#[0-9a-fA-F]{6}", normal)
        self.assertEqual(len(gradient), 2)
        paste = client.get("/paste").get_data(as_text=True)
        self.assertIn('class="build-primary-button paste-preview-submit"', paste)
        for theme in sorted(THEME_REGISTRY):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={"theme": theme}):
                    variables = self._css_variables(client.get("/dynamic.css").get_data(as_text=True))
                label = variables.get("theme-primary-action-text", "#fff")
                normal_stops = [variables["theme-primary-action-bg"]] * 2 if "theme-primary-action-bg" in variables else gradient
                hover_label = variables.get("theme-paste-preview-hover-text", label)
                # Shared button hover keeps its actual themed blue-1/blue-2 gradient.
                hover_stops = [variables["theme-primary-action-bg"]] * 2 if "theme-primary-action-bg" in variables else [
                    variables["theme-accent"], variables["theme-accent-2"],
                ]
                for state, ink, stops in (
                    ("normal/focus", label, normal_stops),
                    ("hover", hover_label, hover_stops),
                ):
                    left, right = (self._rgba(stop)[:3] for stop in stops)
                    minimum = min(
                        self._contrast(ink, tuple(a + (b - a) * i / 100 for a, b in zip(left, right)))
                        for i in range(101)
                    )
                    self.assertGreaterEqual(minimum, 4.5, f"{theme} {state}: {minimum:.2f}:1")

    def test_paste_quiz_and_preview_text_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface"], panel)
                surface_2 = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                information = tuple(
                    accent[index] * .06 + surface[index] * .94
                    for index in range(3)
                )
                helper_control = tuple(
                    accent[index] * .08 + surface_2[index] * .92
                    for index in range(3)
                )
                preset = tuple(
                    accent[index] * .04 + surface[index] * .96
                    for index in range(3)
                )
                step = tuple(
                    accent[index] * .12 + surface_2[index] * .88
                    for index in range(3)
                )
                combinations = {
                    "step numeral": (variables["theme-accent-text"], step),
                    "format guidance": (variables["theme-page-text"], information),
                    "format heading": (variables["theme-heading"], information),
                    "format examples": (variables["theme-accent-text"], surface_2),
                    "regex help": (variables["theme-link"], helper_control),
                    "parsing option label": (variables["theme-page-text"], preset),
                    "parsing option detail": (variables["theme-muted-text"], preset),
                    "preview heading": (variables["theme-heading"], panel),
                    "preview summary": (variables["theme-page-text"], information),
                    "preview summary heading": (variables["theme-heading"], information),
                    "preview source text": (variables["theme-page-text"], surface_2),
                    "preview helper text": (variables["theme-muted-text"], panel),
                    "confidence diagnostics": (variables["theme-muted-text"], panel),
                    "suggestion detail": (variables["theme-muted-text"], panel),
                }
                for role, (foreground, background) in combinations.items():
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} Paste workflow {role} is only {ratio:.2f}:1",
                    )

    def test_manual_quiz_choice_labels_use_enabled_and_disabled_semantics(self):
        css = self._style_css()
        enabled = re.search(
            r"\.build-modern-page \.build-choice-heading > span,"
            r"[\s\S]*?\.build-modern-page \.build-correct-toggle\s*\{([^}]*)\}",
            css,
        )
        disabled = re.search(
            r"\.build-modern-page \.build-correct-toggle input:disabled \+ span\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(enabled)
        self.assertIn("var(--theme-page-text", enabled.group(1))
        self.assertIn("opacity:1", enabled.group(1))
        self.assertIsNotNone(disabled)
        self.assertIn("var(--theme-muted-text", disabled.group(1))
        self.assertIn("opacity:.62", disabled.group(1))

        accent = self._rule_blocks(css, ".build-choice-list .choice-label")
        self.assertTrue(accent)
        self.assertFalse(any("--theme-page-text" in block for block in accent))

    def test_study_icon_tiles_use_theme_aware_contrast_across_palettes(self):
        css = self._style_css()
        expected = {
            r"\.medical-dataset-icon,\s*\.pack-card-icon": (
                "--theme-accent-text", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "12%", "34%",
            ),
            r"\.medical-section-launch-icon": (
                "--theme-accent-text", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "12%", "34%",
            ),
            r"\.medical-ai-builder-teaser-icon": (
                "--theme-page-text", "--theme-accent-2", "--theme-surface-2",
                "--theme-border-soft", "14%", "38%",
            ),
        }
        for selector, declarations in expected.items():
            with self.subTest(selector=selector):
                rule = re.search(selector + r"\s*\{([^}]*)\}", css)
                self.assertIsNotNone(rule)
                for declaration in declarations:
                    self.assertIn(declaration, rule.group(1))

        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                accent_2 = self._rgba(variables["theme-accent-2"])[:3]
                launch_background = tuple(
                    accent[index] * .12 + surface[index] * .88
                    for index in range(3)
                )
                builder_background = tuple(
                    accent_2[index] * .14 + surface[index] * .86
                    for index in range(3)
                )
                for role, foreground, background in (
                    ("launch", variables["theme-accent-text"], launch_background),
                    ("builder", variables["theme-page-text"], builder_background),
                ):
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} {role} icon-tile contrast is only {ratio:.2f}:1",
                    )

    def test_content_pack_destructive_action_uses_readable_theme_aware_states(self):
        css = self._style_css()
        expected = {
            ".content-pack-action.danger": (
                "light-dark(#c67783, #7d3846)",
                "light-dark(#f0d8dc, #351822)",
                "light-dark(#7a2030, #ffb4be)",
            ),
            ".content-pack-action.danger:hover:not(:disabled)": (
                "light-dark(#ad4c5c, #a95464)",
                "light-dark(#e8c0c6, #4a202a)",
                "light-dark(#671622, #ffd0d5)",
            ),
            ".content-pack-action.danger:active:not(:disabled)": (
                "light-dark(#9e3e4f, #c96a79)",
                "light-dark(#dfabb4, #5a2530)",
                "light-dark(#59121d, #fff0f2)",
            ),
        }
        for selector, declarations in expected.items():
            with self.subTest(selector=selector):
                rule = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
                self.assertIsNotNone(rule)
                for declaration in declarations:
                    self.assertIn(declaration, rule.group(1))

        disabled = re.search(
            r"\.content-pack-action\.danger:disabled\s*\{([^}]*)\}", css
        )
        self.assertIsNotNone(disabled)
        for declaration in (
            "cursor: not-allowed", "opacity: .65", "--theme-surface-2",
            "--theme-border-soft", "--theme-muted-text", "transform: none",
        ):
            self.assertIn(declaration, disabled.group(1))

        focus = re.search(
            r":where\(a\[href\], button, input, select, textarea, summary, \[tabindex\]\):focus-visible\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(focus)
        self.assertIn("outline: 3px solid var(--theme-accent-text", focus.group(1))
        self.assertIn("outline-offset: 3px", focus.group(1))

        for state, light_text, light_background, dark_text, dark_background in (
            ("normal", "#7a2030", "#f0d8dc", "#ffb4be", "#351822"),
            ("hover", "#671622", "#e8c0c6", "#ffd0d5", "#4a202a"),
            ("pressed", "#59121d", "#dfabb4", "#fff0f2", "#5a2530"),
        ):
            for scheme, foreground, background in (
                ("light", light_text, light_background),
                ("dark", dark_text, dark_background),
            ):
                with self.subTest(state=state, scheme=scheme):
                    ratio = self._contrast(foreground, self._rgba(background)[:3])
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"Content Pack Delete {state} {scheme} contrast is only {ratio:.2f}:1",
                    )

    def test_smart_pdf_statuses_and_exclusion_controls_are_theme_aware(self):
        css = self._style_css()
        for status, semantic in (
            ("complete", "success"),
            ("review", "warning"),
            ("incomplete", "error"),
        ):
            with self.subTest(status=status):
                blocks = self._rule_blocks(css, f".pdf-status.{status}")
                self.assertTrue(blocks)
                self.assertTrue(any(
                    f"color:var(--semantic-{semantic}-text)" in block
                    and f"background:var(--semantic-{semantic}-surface)" in block
                    and f"border-color:var(--semantic-{semantic}-border)" in block
                    for block in blocks
                ))

        issues = self._rule_blocks(css, ".pdf-import-issues")
        self.assertTrue(any(
            all(f"--semantic-warning-{part}" in block for part in ("text", "surface", "border"))
            for block in issues
        ))
        feedback = self._rule_blocks(css, ".pdf-feedback-details")
        self.assertTrue(any(
            "--semantic-info-surface" in block and "--semantic-info-border" in block
            for block in feedback
        ))

        availability = self._rule_blocks(
            css, ".pdf-import-page .pdf-bank-panel-heading > .pdf-ocr-availability"
        )
        self.assertTrue(any(
            "flex:0 0 auto" in block
            and "width:max-content" in block
            and "max-width:100%" in block
            and "white-space:nowrap" in block
            and "overflow-wrap:normal" in block
            and "word-break:normal" in block
            for block in availability
        ))
        index = (
            Path(dlms.__file__).resolve().parent
            / "templates"
            / "pdf_import"
            / "index.html"
        ).read_text(encoding="utf-8")
        self.assertEqual(index.count("pdf-ocr-availability"), 4)
        self.assertIn("OCR available · Tesseract", index)
        self.assertIn("OCR unavailable", index)

        row_toggle = self._rule_blocks(
            css, ".pdf-import-page .pdf-term-review-card .pdf-delete-toggle"
        )
        self.assertTrue(row_toggle)
        self.assertTrue(any(
            "color:light-dark(#8f2435,#ff9eaa)" in block
            and "font-weight:700" in block
            for block in row_toggle
        ))
        row_checkbox = self._rule_blocks(
            css,
            '.pdf-import-page .pdf-term-review-card .pdf-delete-toggle input[type="checkbox"]',
        )
        self.assertTrue(row_checkbox)
        self.assertTrue(any(
            "accent-color:light-dark(#a52e40,#e65b6a)" in block
            for block in row_checkbox
        ))
        for foreground, background, scheme in (
            ("#8f2435", "#e6eef8", "light"),
            ("#ff9eaa", "#111f38", "dark"),
            ("#ff9eaa", "#411f67", "purple-gold"),
            ("#ff9eaa", "#232428", "maroon-gold"),
        ):
            with self.subTest(exclusion_scheme=scheme):
                ratio = self._contrast(foreground, self._rgba(background)[:3])
                self.assertGreaterEqual(
                    ratio, 4.5, f"{scheme} exclusion text contrast is only {ratio:.2f}:1",
                )

        readability_start = css.index("/* Long-form import warnings and provenance")
        readability_end = css.index(".build-option-card-pdf", readability_start)
        readability_rules = css[readability_start:readability_end]
        for selector in (
            ".pdf-import-page .pdf-import-source-note",
            ".pdf-import-page .pdf-import-issues",
            ".pdf-import-page .pdf-correctness-confirmation",
            ".pdf-import-page .semantic-warning-surface",
            ".pdf-import-page .pdf-ocr-source-list li small",
            ".pdf-import-page .pdf-ocr-unassigned",
            ".pdf-import-page .pdf-ocr-failure-list",
        ):
            with self.subTest(readable_import_copy=selector):
                self.assertIn(selector, readability_rules)
        self.assertIn(
            "color:var(--theme-page-text,#eaf2ff)!important",
            readability_rules,
        )

        secondary_buttons = self._rule_blocks(
            css,
            ".pdf-import-page button.build-secondary-link:not(.pdf-review-danger-action)",
        )
        self.assertTrue(any(
            "--semantic-secondary-control-text" in block
            and "--semantic-secondary-control-surface" in block
            and "--semantic-secondary-control-border" in block
            for block in secondary_buttons
        ))

    def test_pack_validation_readability_rules_use_semantic_tokens(self):
        css = self._style_css()
        expected = {
            ".pack-validation-check > strong": "--theme-heading",
            ".pack-validation-check > span:last-child": "--theme-muted-text",
            ".pack-validation-summary-grid > div": "--theme-surface",
            ".pack-validation-summary-grid span": "--theme-muted-text",
            ".pack-validation-summary-grid strong": "--theme-heading",
        }
        for selector, token in expected.items():
            with self.subTest(selector=selector):
                blocks = [
                    body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
                    if selector in {item.strip() for item in prelude.split(",")}
                ]
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(any(token in block for block in blocks))

    def test_content_pack_detail_and_library_consistency_rules_are_semantic(self):
        css = self._style_css()
        start = css.index("CONTENT PACK DETAILS + QUIZ LIBRARY CONSISTENCY")
        rules = css[start:]

        detail_spacing = re.search(
            r"\.content-packs-page \.pack-detail-hero \+ \.pack-detail-stat-grid,"
            r"[\s\S]*?\.content-packs-page \.pack-detail-meta \+ \.pack-detail-actions "
            r"\{([^}]*)\}",
            rules,
        )
        self.assertIsNotNone(detail_spacing)
        self.assertIn("margin-top: var(--dlms-space-lg)", detail_spacing.group(1))

        library_spacing = re.search(
            # Toolbar comes first in the new source/keyboard order; all
            # adjacent panels retain the same semantic spacing.
            r"\.library-page \.library-hero \+ \.library-toolbar,\s*"
            r"\.library-page \.library-toolbar \+ \.library-summary-grid,\s*"
            r"\.library-page \.library-summary-grid \+ \.library-smart-views "
            r"\{([^}]*)\}",
            rules,
        )
        self.assertIsNotNone(library_spacing)
        self.assertIn("margin-top: var(--dlms-space-lg)", library_spacing.group(1))

        library_footer_spacing = self._rule_blocks(
            css, ".library-page .library-footer-actions"
        )
        self.assertTrue(any(
            "margin-top: var(--dlms-space-lg)" in block
            for block in library_footer_spacing
        ))

        detail_expectations = {
            ".content-packs-page .pack-detail-hero p": (
                "--theme-page-text", "opacity: 1",
            ),
            ".content-packs-page .pack-detail-meta": (
                "--theme-panel-1", "--theme-border", "--semantic-section-shadow",
            ),
            ".content-packs-page .pack-detail-meta > div": (
                "min-width: 0", "--theme-surface", "--theme-border-soft",
            ),
            ".content-packs-page .pack-detail-meta strong": (
                "--theme-muted-text", "opacity: 1",
            ),
            ".content-packs-page .pack-detail-meta span": (
                "--theme-page-text", "overflow-wrap: anywhere", "word-break: break-word",
            ),
        }
        library_expectations = {
            ".library-page .library-hero": (
                "--theme-accent", "--theme-panel-1", "--theme-panel-2",
            ),
            ".library-page .library-toolbar": (
                "--theme-surface", "--theme-border-soft",
            ),
            ".library-page .library-folder": (
                "--theme-panel-1", "--theme-border", "--theme-shadow",
            ),
            ".library-page .library-folder-header": (
                "--theme-accent", "--theme-panel-1", "--theme-border-soft",
            ),
            ".library-page .library-folder-empty": (
                "--theme-muted-text", "--semantic-quiet-control-surface",
            ),
            ".library-page .library-folder-actions .library-reorder-button:disabled": (
                "--theme-muted-text", "--semantic-quiet-control-surface",
                "cursor: not-allowed", "transform: none",
            ),
            ".library-page .library-danger-icon": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
        }
        for selector, tokens in {**detail_expectations, **library_expectations}.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(rules, selector)
                self.assertTrue(blocks, f"Missing consistency rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must use {tokens}",
                )

        self.assertIn("@media (max-width: 700px)", rules)
        self.assertIn("@media (max-width: 480px)", rules)
        self.assertIn("overflow-wrap: anywhere", rules)
        self.assertIn("min-width: 0", rules)

    def test_content_pack_detail_and_library_text_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("light", "dark", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme), mock.patch.object(
                dlms,
                "load_portal_config",
                return_value={
                    "title": "DLMS",
                    "theme": theme,
                    "background_image": None,
                },
            ):
                css = client.get("/dynamic.css").get_data(as_text=True).lower()
            variables = self._css_variables(css)
            body = self._rgba(variables["theme-body-base"])[:3]
            for surface in (
                "theme-panel-1", "theme-panel-2", "theme-surface", "theme-surface-2",
            ):
                background = self._composite(variables[surface], body)
                for foreground in ("theme-page-text", "theme-muted-text"):
                    ratio = self._contrast(variables[foreground], background)
                    self.assertGreaterEqual(
                        ratio,
                        4.5,
                        f"{theme} {foreground} on {surface} is only {ratio:.2f}:1",
                    )

    def test_content_pack_back_action_uses_secondary_control_semantics(self):
        css = self._style_css()
        shared_selector = ".content-packs-page .pack-detail-actions > a"
        selector = (
            ".content-packs-page .pack-detail-actions > "
            ".medical-ai-secondary-button"
        )
        shared = self._rule_blocks(css, shared_selector)
        shared_focus = self._rule_blocks(css, f"{shared_selector}:focus-visible")
        normal = self._rule_blocks(css, selector)
        hover = self._rule_blocks(css, f"{selector}:hover")
        focus = self._rule_blocks(css, f"{selector}:focus-visible")
        active = self._rule_blocks(css, f"{selector}:active")

        self.assertTrue(any(all(token in block for token in (
            "align-items: center",
            "justify-content: center",
            "min-height: 43px",
            "padding: 10px 15px",
            "border-radius: 9px",
            "font-size: 14px",
            "font-weight: 800",
            "line-height: 1.2",
        )) for block in shared))
        self.assertTrue(any(all(token in block for token in (
            "outline: 3px solid var(--theme-accent-text)",
            "outline-offset: 3px",
        )) for block in shared_focus))
        self.assertTrue(any(all(token in block for token in (
            "--semantic-secondary-control-text",
            "--semantic-secondary-control-surface",
            "--semantic-secondary-control-border",
        )) for block in normal))
        for state, blocks in (("hover", hover), ("focus", focus)):
            with self.subTest(state=state):
                self.assertTrue(any(
                    "--semantic-secondary-control-hover" in block
                    and "--theme-accent" in block
                    for block in blocks
                ))
        self.assertTrue(any(
            "--semantic-secondary-control-surface" in block
            and "--theme-accent" in block
            and "transform: translateY(0)" in block
            for block in active
        ))

    def test_review_small_text_uses_accessible_accent_foreground_token(self):
        css = self._style_css()
        match = re.search(
            r"\.review-attempt-label,\s*\.review-question-kicker\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(match)
        rule = match.group(1)
        self.assertIn("color: var(--theme-accent-text, #78bfff) !important", rule)
        self.assertNotIn("var(--theme-accent-3", rule)
        self.assertNotIn("var(--theme-accent,", rule)

    def test_anki_preview_uses_semantic_theme_colors(self):
        css = self._style_css()
        expected = {
            ".anki-count-pill": (
                "var(--theme-accent-text", "var(--theme-surface-2", "var(--theme-border-soft",
            ),
            ".anki-preview-card": (
                "var(--theme-page-text", "var(--theme-surface", "var(--theme-border-soft",
            ),
            ".anki-preview-number": (
                "var(--theme-accent-text", "var(--theme-surface-2", "var(--theme-border-soft",
            ),
            ".anki-card-side": ("var(--theme-page-text",),
            ".anki-card-side + .anki-card-side": ("var(--theme-border-soft",),
            ".anki-card-side > span": ("var(--theme-accent-text",),
            ".anki-card-side pre": ("var(--theme-page-text",),
            ".anki-card-back": ("var(--theme-surface-2",),
            ".anki-preview-more": ("var(--theme-muted-text", "var(--theme-surface"),
        }
        forbidden = {
            "#9bd4ff", "#7fbef4", "#6ebdff", "#e8f1fc", "#9fb2c8",
            "rgba(25, 99, 177, 0.14)", "rgba(3, 13, 29, 0.58)",
            "rgba(17, 54, 96, 0.22)", "rgba(13, 49, 82, 0.16)",
            "rgba(2, 11, 25, 0.46)",
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = [
                    body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
                    if selector in {item.strip() for item in prelude.split(",")}
                ]
                self.assertTrue(blocks, f"Missing shared preview selector {selector}")
                semantic_block = next((body for body in blocks if all(x in body for x in tokens)), None)
                self.assertIsNotNone(semantic_block, f"{selector} must use {tokens}")
                self.assertFalse(any(color in semantic_block for color in forbidden))

    def test_anki_preview_text_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                card = self._composite(variables["theme-surface"], panel)
                card_secondary = self._composite(variables["theme-surface-2"], card)
                panel_secondary = self._composite(variables["theme-surface-2"], panel)
                more = self._composite(variables["theme-surface"], panel)
                combinations = {
                    "card text": (variables["theme-page-text"], card),
                    "back text": (variables["theme-page-text"], card_secondary),
                    "card labels": (variables["theme-accent-text"], card),
                    "secondary labels": (variables["theme-accent-text"], card_secondary),
                    "count pill": (variables["theme-accent-text"], panel_secondary),
                    "preview note": (variables["theme-muted-text"], more),
                }
                for role, (foreground, background) in combinations.items():
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{theme} {role} is only {ratio:.2f}:1",
                    )

    def test_shared_anki_preview_classes_are_used_by_all_three_workflows(self):
        with open(
            Path(dlms.__file__).parent / "dlms" / "routes" / "anki.py",
            "r",
            encoding="utf-8",
        ) as f:
            source = f.read()
        template_source = "\n".join(
            Path(dlms.TEMPLATE_ROOT, "anki", name).read_text(encoding="utf-8")
            for name in ("index.html", "custom.html", "law.html")
        )
        self.assertGreaterEqual(template_source.count('class="anki-preview-card"'), 3)
        self.assertGreaterEqual(template_source.count('class="anki-preview-number"'), 3)
        self.assertGreaterEqual(template_source.count('class="anki-card-side"'), 3)
        self.assertIn('("/anki", "anki_tools"', source)
        self.assertIn('("/anki/custom", "anki_custom_deck"', source)
        self.assertIn('("/anki/law", "anki_law_tools"', source)

    def test_custom_anki_theme_colors_are_class_based_not_inline(self):
        custom = Path(dlms.TEMPLATE_ROOT, "anki", "custom.html").read_text(encoding="utf-8")
        for old_color in (
            "color:#eaf3ff", "background:rgba(3,13,30,.78)",
            "border:1px solid rgba(91,146,215,.42)",
            "border:1px solid rgba(90,147,215,.20)",
            "background:rgba(3,13,29,.42)",
            "border-top:1px solid rgba(90,147,215,.10)", "color:#8fa7c1",
        ):
            self.assertNotIn(old_color, custom)
        self.assertIn('class="anki-custom-deck-name"', custom)
        self.assertGreaterEqual(custom.count("anki-custom-selection-group"), 3)
        self.assertGreaterEqual(custom.count('class="anki-custom-selection-summary"'), 3)
        self.assertGreaterEqual(custom.count('class="anki-custom-selection-row"'), 3)
        self.assertIn('class="anki-custom-selection-meta"', custom)

    def test_custom_anki_theme_classes_use_tokens_without_important(self):
        css = self._style_css()
        expected = {
            ".anki-custom-deck-name": ("--theme-input-text", "--theme-input-bg", "--theme-border-soft"),
            ".anki-custom-selection-group": ("--theme-page-text", "--theme-surface", "--theme-border-soft"),
            ".anki-custom-selection-summary": ("--theme-heading",),
            ".anki-custom-selection-row": ("--theme-page-text", "--theme-border-soft"),
            ".anki-custom-selection-meta": ("--theme-muted-text",),
            ".anki-custom-quiz-toolbar": ("--theme-page-text", "--theme-surface", "--theme-border-soft"),
            ".anki-custom-quiz-filter input": ("--theme-input-text", "--theme-input-bg", "--theme-border-soft"),
            ".anki-custom-quiz-filter-status": ("--theme-muted-text",),
            ".anki-custom-quiz-summary-meta": ("--theme-muted-text",),
            ".anki-custom-quiz-selection-count": ("--theme-page-text", "--theme-accent", "--theme-surface-2", "--theme-border-soft"),
            "#customAnkiForm .anki-custom-quiz-control": ("--theme-page-text", "--theme-surface-2", "--theme-border-soft"),
            ".anki-custom-selection-toolbar": ("--theme-page-text", "--theme-surface", "--theme-border-soft"),
            ".anki-custom-selection-count": ("--theme-heading",),
            ".anki-clear-selection-button": ("--theme-page-text", "--theme-surface-2", "--theme-border-soft"),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
                self.assertIsNotNone(match)
                rule = match.group(1)
                self.assertTrue(all(token in rule for token in tokens))
                self.assertNotIn("!important", rule)
        self.assertNotIn("#customAnkiForm details", css)

    def test_custom_anki_semantic_text_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface"], panel)
                surface_2 = self._composite(variables["theme-surface-2"], panel)
                combinations = {
                    "selection text": (variables["theme-page-text"], surface),
                    "selection heading": (variables["theme-heading"], surface),
                    "selection helper": (variables["theme-muted-text"], surface),
                    "selection count": (variables["theme-heading"], surface),
                    "quiz selection count": (variables["theme-page-text"], surface_2),
                    "quiz controls": (variables["theme-page-text"], surface_2),
                    "clear selection": (variables["theme-page-text"], surface_2),
                    "input text": (
                        variables["theme-input-text"],
                        self._composite(variables["theme-input-bg"], panel),
                    ),
                }
                for role, (foreground, background) in combinations.items():
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{theme} {role} is only {ratio:.2f}:1",
                    )

    def test_anki_action_controls_and_print_note_use_semantic_theme_tokens(self):
        css = self._style_css()
        expected = {
            ".anki-source-icon": (
                "--theme-accent-text", "--theme-accent", "--theme-surface",
            ),
            ".anki-preview-button": (
                "--theme-accent-text", "--theme-accent", "--theme-surface",
            ),
            ".anki-export-button": (
                "--theme-accent-text", "--theme-accent", "--theme-surface",
            ),
            ".printable-flashcard-button": (
                "--theme-accent-text", "--theme-accent", "--theme-surface",
            ),
            ".anki-print-note": (
                "--theme-page-text", "--theme-accent", "--theme-surface",
            ),
        }
        forbidden = {"#86c9ff", "#176de0", "#1f9cff", "#6b46d9", "#8e62e8", "#d8cda8"}
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = [
                    body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
                    if selector in prelude
                ]
                semantic_block = next(
                    (body for body in blocks if all(token in body for token in tokens)), None
                )
                self.assertIsNotNone(semantic_block, f"{selector} must use semantic tokens")
                self.assertFalse(any(color in semantic_block for color in forbidden))

    def test_shared_keyboard_focus_indicator_uses_accessible_accent_text(self):
        css = self._style_css()
        rule = re.search(
            r":where\(a\[href\], button, input, select, textarea, summary, \[tabindex\]\):focus-visible\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(rule)
        self.assertIn("outline: 3px solid var(--theme-accent-text", rule.group(1))
        self.assertIn("outline-offset: 3px", rule.group(1))

    def test_empty_legacy_light_theme_selector_is_removed(self):
        self.assertNotIn(
            ':root[style*="--theme-color-scheme: light"] { }', self._style_css()
        )

    def test_shared_focus_foreground_meets_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                ratio = self._contrast(variables["theme-accent-text"], panel)
                self.assertGreaterEqual(ratio, 4.5, f"{theme} focus ring is only {ratio:.2f}:1")

    def test_generated_quiz_shell_uses_semantic_theme_tokens(self):
        css = re.sub(r"/\*.*?\*/", "", self._style_css(), flags=re.DOTALL)
        expected = {
            ".active-quiz-logo-banner": (
                "--theme-accent", "--theme-panel-1", "--theme-panel-2",
                "--theme-heading", "--theme-border", "--theme-shadow",
                "light-dark", "8%",
            ),
            "#quizWrapper > .container > .hero-title": (
                "--theme-accent", "--theme-panel-1", "--theme-panel-2",
                "--theme-heading", "--theme-border", "--theme-shadow",
                "light-dark", "8%",
            ),
            ".active-quiz-title": (
                "--theme-panel-1", "--theme-heading", "light-dark",
            ),
            ".mode-banner": (
                "width: 100%", "box-sizing: border-box",
            ),
            ".quiz-return-buttons": (
                "--theme-accent", "--theme-panel-1", "--theme-panel-2",
                "--theme-border", "--theme-shadow", "4%",
            ),
            ".quiz-return-buttons a": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".quiz-return-buttons a:hover": (
                "--theme-heading", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "9%",
            ),
            ".quiz-return-buttons a:focus-visible": (
                "--theme-accent-text",
            ),
            ".quiz-return-buttons a:active": (
                "--theme-heading", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft", "--theme-shadow", "14%",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing generated quiz shell rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must resolve through semantic theme tokens {tokens}",
                )

        semantic_header = next(
            block for block in self._rule_blocks(css, ".active-quiz-logo-banner")
            if "--theme-panel-1" in block
        )
        semantic_returns = next(
            block for block in self._rule_blocks(css, ".quiz-return-buttons")
            if "--theme-panel-1" in block
        )
        for old_navy in ("rgba(5,16,36,0.82)", "rgba(6,18,40,0.78)"):
            self.assertNotIn(old_navy, semantic_header)
            self.assertNotIn(old_navy, semantic_returns)

    def test_generated_quiz_shell_text_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                accent = self._rgba(variables["theme-accent"])[:3]
                shell_base = (
                    self._rgba(variables["theme-heading"])[:3]
                    if variables["theme-color-scheme"] == "light"
                    else panel
                )
                header = tuple(
                    accent[index] * .08 + shell_base[index] * .92 for index in range(3)
                )
                return_link = self._composite(variables["theme-surface-2"], panel)
                shell_text = (
                    variables["theme-panel-1"]
                    if variables["theme-color-scheme"] == "light"
                    else variables["theme-heading"]
                )

                for role, foreground, background in (
                    ("pre-quiz title", shell_text, header),
                    ("active quiz title", shell_text, header),
                    ("return link", variables["theme-page-text"], return_link),
                ):
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{theme} {role} is only {ratio:.2f}:1",
                    )

                for state, accent_share in (("hover/focus", .09), ("active", .14)):
                    state_background = tuple(
                        accent[index] * accent_share
                        + return_link[index] * (1 - accent_share)
                        for index in range(3)
                    )
                    ratio = self._contrast(variables["theme-heading"], state_background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} return link {state} is only {ratio:.2f}:1",
                    )

    def test_settings_hub_interaction_states_use_semantic_theme_tokens(self):
        css = self._style_css()
        expected = {
            "a.settings-hub-card:hover": (
                "--theme-page-text", "--theme-accent", "--theme-border",
                "--theme-panel-1", "--theme-panel-2", "--theme-shadow", "6%",
            ),
            "a.settings-hub-card:focus-visible": (
                "--theme-page-text", "--theme-accent", "--theme-border",
                "--theme-panel-1", "--theme-panel-2", "--theme-shadow", "6%",
            ),
            "a.settings-hub-card:active": (
                "--theme-page-text", "--theme-accent", "--theme-border",
                "--theme-panel-1", "--theme-panel-2", "--theme-shadow", "11%",
            ),
            ".settings-hub-copy p": ("--theme-muted-text",),
            ".settings-card-kicker": ("--theme-accent-text",),
            ".settings-hub-arrow": ("--theme-accent-text",),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing Settings state rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must resolve through semantic theme tokens {tokens}",
                )

        hover = self._rule_blocks(css, "a.settings-hub-card:hover")
        self.assertFalse(any("rgba(8,25,54" in block for block in hover))
        self.assertFalse(any("rgba(7,21,44" in block for block in hover))
        self.assertNotIn("a.settings-hub-card:hover .settings-hub-icon", css)

    def test_settings_hub_state_contrast_across_all_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                accent = self._rgba(variables["theme-accent"])[:3]

                for state, accent_share in (("hover/focus", .06), ("active", .11)):
                    state_background = tuple(
                        accent[index] * accent_share + panel[index] * (1 - accent_share)
                        for index in range(3)
                    )
                    for role, token in (
                        ("text", "theme-page-text"),
                        ("description", "theme-muted-text"),
                        ("heading", "theme-heading"),
                        ("status/chevron", "theme-accent-text"),
                    ):
                        ratio = self._contrast(variables[token], state_background)
                        self.assertGreaterEqual(
                            ratio, 4.5,
                            f"{theme} Settings {state} {role} is only {ratio:.2f}:1",
                        )

    def test_settings_header_uses_the_shared_theme_aware_hero_accent(self):
        css = self._style_css()
        headers = re.findall(r"\.settings-page-header\s*\{([^}]*)\}", css)
        self.assertTrue(headers)
        self.assertTrue(any(
            "isolation: isolate" in header and "overflow: hidden" in header
            for header in headers
        ))

        accent = re.search(r"\.settings-page-header::after\s*\{([^}]*)\}", css)
        self.assertIsNotNone(accent)
        for declaration in (
            "--theme-accent", "radial-gradient", "linear-gradient", "pointer-events: none",
        ):
            self.assertIn(declaration, accent.group(1))

        content = re.search(r"\.settings-page-header > \*\s*\{([^}]*)\}", css)
        self.assertIsNotNone(content)
        self.assertIn("position: relative", content.group(1))
        self.assertIn("z-index: 1", content.group(1))

    def test_content_pack_and_study_badges_use_readable_shared_theme_styles(self):
        css = self._style_css()
        neutral_chips = (
            ".content-packs-page .pack-count-pill",
            ".content-packs-page .content-pack-counts span",
            ".content-packs-page .medical-dataset-meta span",
            ".medical-study-page .medical-dataset-meta span",
            ".it-study-page .medical-dataset-meta span",
        )
        for selector in neutral_chips:
            with self.subTest(selector=selector):
                self.assertIn(selector, css, f"Missing shared chip rule for {selector}")

        neutral_rule = re.search(
            r"\.content-packs-page \.pack-count-pill,[\s\S]*?\.it-study-page \.pack-meta span\s*\{([^}]*)\}",
            css,
        )
        self.assertIsNotNone(neutral_rule)
        for declaration in (
            "--theme-page-text", "--theme-accent", "--theme-surface-2",
            "--theme-border-soft", "7%", "opacity: 1",
        ):
            self.assertIn(declaration, neutral_rule.group(1))

        semantic_pairs = {
            ".study-type-badge.matching,\n.pack-validation-state.info": (
                "#285d8f", "#e0edf8", "#9bd0ff", "#112c45",
            ),
            ".study-type-badge.image,\n.pack-validation-state.pass": (
                "#176343", "#d8eee4", "#83e3c2", "#0d3028",
            ),
            ".study-type-badge.mixed": (
                "#674384", "#eee6f7", "#e2c6ff", "#302142",
            ),
            ".pack-validation-state.warn,\n.content-pack-inline-warning,\n.content-pack-protected": (
                "#765511", "#f6ead0", "#ffd890", "#302717",
            ),
            ".pack-validation-state.fail,\n.content-pack-inline-error": (
                "#8f2435", "#f5dddd", "#ff9eaa", "#351822",
            ),
        }
        for selector, (light_text, light_background, dark_text, dark_background) in semantic_pairs.items():
            with self.subTest(selector=selector):
                self.assertIn(selector, css)
                for foreground, background, scheme in (
                    (light_text, light_background, "light"),
                    (dark_text, dark_background, "dark"),
                ):
                    ratio = self._contrast(foreground, self._rgba(background)[:3])
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{selector} {scheme} contrast is only {ratio:.2f}:1",
                    )

    def test_shared_neutral_chip_text_contrast_across_all_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                chip_background = tuple(
                    accent[index] * .07 + surface[index] * .93
                    for index in range(3)
                )
                ratio = self._contrast(variables["theme-page-text"], chip_background)
                self.assertGreaterEqual(
                    ratio, 4.5,
                    f"{theme} neutral metadata chip contrast is only {ratio:.2f}:1",
                )

    def test_learning_controls_and_secondary_text_use_semantic_theme_tokens(self):
        css = self._style_css()
        expected = {
            ".learning-intelligence-page .build-secondary-link": (
                "--theme-page-text", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft",
            ),
            ".learning-intelligence-page .build-secondary-link:hover": (
                "--theme-heading", "--theme-accent", "--theme-surface-2",
            ),
            ".learning-intelligence-page .build-secondary-link:focus-visible": (
                "--theme-heading", "--theme-accent", "--theme-surface-2",
            ),
            ".learning-intelligence-page .build-secondary-link:active": (
                "--theme-heading", "--theme-accent", "--theme-surface-2",
            ),
            ".learning-intelligence-filters button": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".learning-intelligence-table th": (
                "--theme-muted-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".learning-intelligence-table td": (
                "--theme-page-text", "--theme-border-soft",
            ),
            ".learning-diagnostics-collapse": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".learning-diagnostics-toolbar label": ("--theme-muted-text",),
            ".review-schedule-table th": (
                "--theme-muted-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".native-review-queue-toggle": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            ".native-review-status-filters button": (
                "--theme-page-text", "--theme-surface-2", "--theme-border-soft",
            ),
            '.native-review-status-filters button[aria-pressed="true"]': (
                "--theme-page-text", "--theme-accent", "--theme-surface-2",
                "--theme-border-soft",
            ),
            ".learning-intelligence-model-dialog": (
                "--theme-panel-1", "--theme-border-soft", "--theme-shadow",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = [
                    body for prelude, body in re.findall(r"([^{}]+)\{([^}]*)\}", css)
                    if selector in prelude
                ]
                self.assertTrue(
                    any(all(token in body for token in tokens) for body in blocks),
                    f"{selector} must resolve through semantic theme tokens",
                )

    def test_learning_intelligence_secondary_action_contrast_across_palettes(self):
        active_rules = self._rule_blocks(
            self._style_css(),
            ".learning-intelligence-page .build-secondary-link:active",
        )
        self.assertTrue(any("24%" in rule for rule in active_rules))

        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface-2"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]

                # Match the strongest 24% accent mix used by the active state;
                # normal and hover retain still greater foreground contrast.
                active_background = tuple(
                    accent[index] * .24 + surface[index] * .76
                    for index in range(3)
                )
                ratio = self._contrast(
                    variables["theme-page-text"], active_background,
                )
                self.assertGreaterEqual(
                    ratio, 4.5,
                    f"{theme} Learning Intelligence action contrast is only {ratio:.2f}:1",
                )

    def test_muted_secondary_text_meets_contrast_across_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                surface = self._composite(variables["theme-surface"], panel)
                ratio = self._contrast(variables["theme-muted-text"], surface)
                self.assertGreaterEqual(ratio, 4.5, f"{theme} muted text is only {ratio:.2f}:1")

    def test_post_310_shared_controls_use_semantic_theme_tokens(self):
        css = self._style_css()
        expected = {
            ".build-field": ("--theme-page-text",),
            ".build-field small": ("--theme-muted-text",),
            ".build-secondary-link": ("--theme-link",),
            ".build-secondary-link:hover": ("--theme-link-hover",),
            "button.build-secondary-link": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
                "--semantic-secondary-control-border",
            ),
            "button.build-secondary-link:not(:disabled):hover": (
                "--theme-heading", "--semantic-secondary-control-hover",
                "--theme-accent",
            ),
            "button.build-secondary-link:not(:disabled):active": (
                "--theme-heading", "--theme-accent",
                "--semantic-secondary-control-surface",
            ),
            "button.build-secondary-link:disabled": (
                "--theme-muted-text", "--theme-surface", "--theme-border-soft",
                "opacity: 1", "cursor: not-allowed",
            ),
            ".portable-bundle-selection-actions button": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
                "--semantic-secondary-control-border",
            ),
            ".portable-bundle-page .library-primary-action": (
                "--semantic-primary-control-text", "--theme-accent-2",
                "--theme-accent",
            ),
            ".portable-bundle-page .library-secondary-action": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
            ),
            ".daily-review-action": (
                "--semantic-primary-control-text", "--theme-accent-2",
            ),
            ".mixed-quiz-builder-page .library-primary-action": (
                "--semantic-primary-control-text", "--theme-accent-2",
                "--theme-accent",
            ),
            ".duplicate-question-badge.exact": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".duplicate-question-badge.possible": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing shared theme rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must resolve through semantic theme tokens {tokens}",
                )

        external_disabled = self._rule_blocks(
            css, ".external-ai-copy-row .build-secondary-link:disabled",
        )
        self.assertTrue(any("opacity: 1" in block for block in external_disabled))
        pdf_disabled = self._rule_blocks(
            css, ".pdf-import-page .pdf-review-bulk-bar button:disabled",
        )
        self.assertTrue(any("opacity:1" in block for block in pdf_disabled))
        self.assertNotIn("--theme-text", "".join(
            self._rule_blocks(css, ".portable-bundle-selection-actions button")
        ))

    def test_primary_action_foreground_contrast_across_all_palettes(self):
        client = dlms.app.test_client()
        for theme in ("dark", "light", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(css)
                self.assertIn("theme-on-accent", variables)
                for role in ("theme-accent", "theme-accent-2"):
                    ratio = self._contrast(
                        variables["theme-on-accent"],
                        self._rgba(variables[role])[:3],
                    )
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} on-accent text against {role} is only {ratio:.2f}:1",
                    )

    def test_pack_validation_review_uses_spaced_semantic_action_layout(self):
        css = self._style_css()
        summary = re.search(r"\.pack-review-summary\s*\{([^}]*)\}", css)
        actions = re.search(r"\.pack-review-actions\s*\{([^}]*)\}", css)
        confirmation = re.search(
            r"\.pack-review-actions \.content-pack-confirm-check\s*\{([^}]*)\}", css,
        )
        action_row = re.search(r"\.pack-review-button-row\s*\{([^}]*)\}", css)
        self.assertIsNotNone(summary)
        self.assertIn("padding: var(--dlms-space-xl)", summary.group(1))
        self.assertIsNotNone(actions)
        self.assertIn("display: grid", actions.group(1))
        self.assertIsNotNone(confirmation)
        self.assertIn("color: var(--theme-page-text)", confirmation.group(1))
        self.assertIsNotNone(action_row)
        self.assertIn("align-items: center", action_row.group(1))
        self.assertIn(
            ".pack-review-actions .content-pack-confirm-check input:disabled + span { color: var(--theme-muted-text); }",
            css,
        )
        self.assertNotIn(
            'html[data-theme="light"] .pack-review-actions .content-pack-confirm-check',
            css,
        )

    def test_law_uses_shared_semantic_surface_tokens_without_theme_markers(self):
        css = self._style_css()
        for token in (
            "--semantic-success-text", "--semantic-success-surface",
            "--semantic-success-border", "--semantic-warning-text",
            "--semantic-warning-surface", "--semantic-warning-border",
            "--semantic-error-text", "--semantic-error-surface",
            "--semantic-error-border", "--semantic-info-text",
            "--semantic-info-surface", "--semantic-info-border",
            "--semantic-secondary-control-surface",
            "--semantic-quiet-control-surface", "--semantic-section-surface",
            "--semantic-inset-surface",
        ):
            self.assertIn(f"{token}:", css)

        expected = {
            ".law-secondary-action": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
                "--semantic-secondary-control-border",
            ),
            ".law-quiet-action": (
                "--semantic-quiet-control-text",
                "--semantic-quiet-control-surface",
                "--semantic-quiet-control-border",
            ),
            ".law-secondary-action:focus-visible": (
                "--semantic-secondary-control-hover", "--theme-accent",
            ),
            ".law-notice.success": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".law-notice.warning": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
            ".law-notice.error": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".law-workflow-banner": (
                "--semantic-info-text", "--semantic-info-surface",
                "--semantic-info-border",
            ),
            ".law-case-detail-page .portal-card": (
                "--semantic-section-surface", "--semantic-section-border",
                "--semantic-section-shadow",
            ),
            ".law-case-detail-page .portal-card pre": (
                "--semantic-inset-text", "--semantic-inset-surface",
                "--semantic-inset-border",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must use the shared semantic tokens",
                )

        for marker in ('html[data-theme=', 'body[data-theme=', '.theme-light', '.theme-dark'):
            self.assertNotRegex(
                css,
                re.escape(marker) + r"[^,{]*(?:\.law-subpage|\.law-hub-page|\.law-case-detail-page)",
            )

    def test_law_case_review_template_uses_named_semantic_visual_classes(self):
        template = (
            Path(dlms.TEMPLATE_ROOT) / "law" / "case-detail.html"
        ).read_text(encoding="utf-8")
        for class_name in (
            "law-case-summary", "law-case-metadata", "law-case-sources",
            "law-case-readonly", "law-case-update-notice",
            "law-case-reminder", "law-case-question-card",
        ):
            self.assertIn(class_name, template)

        visual_property = re.compile(
            r"(?:^|;)\s*(?:color|background(?:-color)?|border|border-color|box-shadow)\s*:",
            re.IGNORECASE,
        )
        inline_styles = re.findall(r'style="([^"]*)"', template, re.DOTALL)
        self.assertFalse(
            [style for style in inline_styles if visual_property.search(style)],
            "Law templates must not bypass semantic colors with inline visual CSS",
        )

    def test_law_visual_polish_uses_shared_summary_and_full_width_sources(self):
        css = self._style_css()
        law_index = (
            Path(dlms.TEMPLATE_ROOT) / "law" / "index.html"
        ).read_text(encoding="utf-8")

        self.assertEqual(
            law_index.count('class="dashboard-stat-card law-hub-stat'), 3,
            "Every Law summary metric must use the same stat-card component as IT/Medical",
        )
        shared_summary_rules = self._rule_blocks(
            css, ".law-hub-summary .dashboard-stat-card",
        )
        self.assertTrue(
            any("grid-template-columns: minmax(0, 1fr)" in rule
                for rule in shared_summary_rules),
        )
        self.assertFalse(
            any("background:" in rule or "box-shadow:" in rule
                for rule in self._rule_blocks(css, ".law-hub-stat")),
            "Law summary cards must not override the shared component surface or shadow",
        )

        source_rules = self._rule_blocks(
            css, ".law-case-detail-page .law-case-sources",
        )
        self.assertTrue(any(
            all(declaration in rule for declaration in (
                "flex: 1 0 100%", "width: 100%", "min-width: 0",
                "box-sizing: border-box", "padding: 18px",
                "border-radius: var(--theme-panel-radius, 15px)",
            ))
            for rule in source_rules
        ))

    def test_law_semantic_text_contrast_across_all_palettes(self):
        client = dlms.app.test_client()

        def mix(foreground, background, amount):
            fg = self._rgba(foreground)[:3]
            return tuple(
                fg[index] * amount + background[index] * (1 - amount)
                for index in range(3)
            )

        semantic_text = {
            "success": ("#105f3d", "#86e8bb", "#2f9b6d", .11),
            "warning": ("#765511", "#f4cf72", "#d69b21", .11),
            "error": ("#8f2435", "#ff9eaa", "#c63f52", .10),
        }
        for theme in ("light", "dark", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                section = self._composite(variables["theme-surface"], panel)
                inset = self._composite(variables["theme-input-bg"], section)
                secondary = self._composite(variables["theme-surface-2"], panel)
                is_light = variables["theme-color-scheme"] == "light"

                pairs = [
                    ("section text", variables["theme-page-text"], section),
                    ("section muted text", variables["theme-muted-text"], section),
                    ("inset text", variables["theme-input-text"], inset),
                    ("secondary control", variables["theme-page-text"], secondary),
                    (
                        "information",
                        variables["theme-accent-text"],
                        mix(variables["theme-accent"], section, .10),
                    ),
                ]
                for name, (light_text, dark_text, hue, amount) in semantic_text.items():
                    pairs.append((
                        name,
                        light_text if is_light else dark_text,
                        mix(hue, section, amount),
                    ))

                for role, foreground, background in pairs:
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} Law {role} contrast is only {ratio:.2f}:1",
                    )

    def test_stateful_learning_and_editor_surfaces_reuse_semantic_tokens(self):
        css = self._style_css()
        expected = {
            ".pdf-status.review": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
            ".pdf-status.incomplete": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".pdf-import-issues": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
            ".pdf-feedback-details": (
                "--semantic-info-surface", "--semantic-info-border",
            ),
            ".pdf-delete-toggle": ("--semantic-error-text",),
            ".matching-answer-pool": (
                "--semantic-section-surface", "--semantic-section-border",
            ),
            ".matching-left-number": (
                "--semantic-info-text", "--semantic-info-surface",
                "--semantic-info-border",
            ),
            ".matching-answer-chip": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
                "--semantic-secondary-control-border",
            ),
            ".matching-answer-chip.selected": (
                "--semantic-info-text", "--semantic-info-surface",
                "--semantic-info-border", "--theme-accent",
            ),
            ".matching-drop-target": (
                "--semantic-inset-surface", "--semantic-inset-border",
                "--theme-muted-text",
            ),
            ".matching-drop-target.drag-over": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
            ".matching-study-feedback.is-correct": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".matching-study-feedback.is-wrong": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".hotspot-editor-page .hotspot-editor-status": (
                "--semantic-info-text", "--semantic-info-surface",
                "--semantic-info-border",
            ),
            ".hotspot-editor-page .hotspot-editor-status.success": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".hotspot-editor-page .hotspot-editor-status.error": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".hotspot-editor-page .flash.error": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".hotspot-editor-page .hotspot-editor-json pre": (
                "--semantic-inset-text", "--semantic-inset-surface",
                "--semantic-inset-border",
            ),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must use shared semantic tokens",
                )

        disabled = self._rule_blocks(css, ".matching-mode-button:disabled")
        self.assertTrue(any(
            "opacity:.68" in block and "cursor:not-allowed" in block
            and "--theme-muted-text" in block
            for block in disabled
        ))
        editor_disabled = self._rule_blocks(
            css, ".hotspot-editor-page .image-editor-mode-tabs button:disabled"
        )
        self.assertTrue(any(
            "opacity: .68" in block and "cursor: not-allowed" in block
            for block in editor_disabled
        ))

        targeted_selectors = (
            ".pdf-status", ".pdf-import-issues", ".pdf-feedback-details",
            ".matching-answer", ".matching-drop", ".matching-mode",
            ".matching-study-feedback", ".hotspot-editor-status",
            ".hotspot-editor-json", ".image-editor-mode-tabs",
        )
        for marker in ('html[data-theme=', 'body[data-theme=', '.theme-light', '.theme-dark'):
            for selector in targeted_selectors:
                self.assertNotRegex(
                    css, re.escape(marker) + r"[^,{]*" + re.escape(selector)
                )

    def test_legacy_shell_outliers_use_the_shared_theme_contract(self):
        root = Path(dlms.__file__).resolve().parent
        css = self._style_css()
        regex_help = (root / "static" / "regex-help.html").read_text(encoding="utf-8")
        request_rejected = (
            root / "templates" / "errors" / "request-rejected.html"
        ).read_text(encoding="utf-8")
        parse_failed = (
            root / "templates" / "quiz" / "parse-failed.html"
        ).read_text(encoding="utf-8")

        self.assertIn('href="/static/style.css"', regex_help)
        self.assertIn('class="regex-help-page"', regex_help)
        self.assertNotIn("<style>", regex_help.lower())
        for old_literal in (
            "#0f172a", "#020617", "#2563eb", "#1d4ed8", "#022c22",
            "#1f2933", "#fecaca",
        ):
            with self.subTest(old_regex_literal=old_literal):
                self.assertNotIn(old_literal, regex_help.lower())

        self.assertIn('href="/static/style.css"', request_rejected)
        self.assertIn('class="legacy-shell-page request-rejected-page"', request_rejected)
        self.assertIn("request-rejected-card", request_rejected)
        self.assertIn('href="/static/style.css"', parse_failed)
        self.assertIn('class="legacy-shell-page parse-failed-page"', parse_failed)
        self.assertIn("parse-failed-card", parse_failed)

        expected = {
            ".regex-help-page pre": (
                "--semantic-inset-text", "--semantic-inset-surface",
                "--semantic-inset-border",
            ),
            ".regex-help-page .copy-btn": (
                "--semantic-info-text", "--semantic-info-surface",
                "--semantic-info-border",
            ),
            ".regex-help-page .copy-btn.copied": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".regex-help-page .tip": (
                "--semantic-success-text", "--semantic-success-surface",
                "--semantic-success-border",
            ),
            ".regex-help-page .warning": (
                "--semantic-warning-text", "--semantic-warning-surface",
                "--semantic-warning-border",
            ),
            ".legacy-shell-heading": (
                "--semantic-error-text", "--semantic-error-surface",
                "--semantic-error-border",
            ),
            ".legacy-shell-card": (
                "--semantic-section-surface", "--semantic-section-border",
                "--theme-page-text",
            ),
            ".request-rejected-card": ("--semantic-error-border",),
            ".legacy-shell-actions button": (
                "--semantic-secondary-control-text",
                "--semantic-secondary-control-surface",
                "--semantic-secondary-control-border",
            ),
            ".diff-added": ("--semantic-success-text",),
            ".diff-unchanged": ("--theme-muted-text",),
            ".diff-added-key": ("--semantic-success-text",),
            ".diff-removed-key": ("--semantic-error-text",),
        }
        for selector, tokens in expected.items():
            with self.subTest(selector=selector):
                blocks = self._rule_blocks(css, selector)
                self.assertTrue(blocks, f"Missing CSS rule for {selector}")
                self.assertTrue(
                    any(all(token in block for token in tokens) for block in blocks),
                    f"{selector} must use the shared semantic theme tokens",
                )
        self.assertRegex(
            css, r"\.diff-removed\s*\{[^}]*--semantic-error-text"
        )

        for marker in ('html[data-theme=', 'body[data-theme=', '.theme-light', '.theme-dark'):
            for selector in (".regex-help-page", ".legacy-shell-page"):
                self.assertNotRegex(
                    css, re.escape(marker) + r"[^,{]*" + re.escape(selector)
                )
        for source in (regex_help, request_rejected, parse_failed):
            self.assertNotIn("data-theme=", source)

        paste_preview = (
            root / "templates" / "quiz" / "paste-preview.html"
        ).read_text(encoding="utf-8")
        self.assertIn('class="diff-added-key"', paste_preview)
        self.assertIn('class="diff-removed-key"', paste_preview)
        self.assertNotIn("color:#4cff4c", paste_preview.lower())
        self.assertNotIn("color:#ff4c4c", paste_preview.lower())

        glossary_review = (
            root / "templates" / "pdf_import" / "review-glossary.html"
        ).read_text(encoding="utf-8")
        self.assertIn(
            ".pdf-term-page { color:var(--theme-muted-text,#b8c2cc);font-size:11px; }",
            glossary_review,
        )

    def test_legacy_shell_semantic_text_contrast_across_all_palettes(self):
        client = dlms.app.test_client()

        def mix(foreground, background, amount):
            fg = self._rgba(foreground)[:3]
            return tuple(
                fg[index] * amount + background[index] * (1 - amount)
                for index in range(3)
            )

        for theme in ("light", "dark", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                section = self._composite(variables["theme-surface"], panel)
                inset = self._composite(variables["theme-input-bg"], section)
                secondary = self._composite(variables["theme-surface-2"], panel)
                is_light = variables["theme-color-scheme"] == "light"
                pairs = (
                    ("page copy", variables["theme-muted-text"], body),
                    ("panel copy", variables["theme-muted-text"], panel),
                    ("preformatted content", variables["theme-input-text"], inset),
                    ("secondary action", variables["theme-page-text"], secondary),
                    (
                        "information",
                        variables["theme-accent-text"],
                        mix(variables["theme-accent"], section, .10),
                    ),
                    (
                        "success",
                        "#105f3d" if is_light else "#86e8bb",
                        mix("#2f9b6d", section, .11),
                    ),
                    (
                        "warning",
                        "#765511" if is_light else "#f4cf72",
                        mix("#d69b21", section, .11),
                    ),
                    (
                        "error",
                        "#8f2435" if is_light else "#ff9eaa",
                        mix("#c63f52", section, .10),
                    ),
                )
                for role, foreground, background in pairs:
                    ratio = self._contrast(foreground, background)
                    self.assertGreaterEqual(
                        ratio, 4.5,
                        f"{theme} legacy-shell {role} contrast is only {ratio:.2f}:1",
                    )

    def test_study_pack_domain_filters_use_shared_semantics_across_all_palettes(self):
        css = self._style_css()
        inactive = self._rule_blocks(css, ".study-pack-domain-filter")
        active = self._rule_blocks(
            css, '.study-pack-domain-filter[aria-pressed="true"]'
        )
        focus = self._rule_blocks(css, ".study-pack-domain-filter:focus-visible")
        self.assertTrue(any(all(token in block for token in (
            "--semantic-secondary-control-text",
            "--semantic-secondary-control-surface",
            "--semantic-secondary-control-border",
        )) for block in inactive))
        self.assertTrue(any(all(token in block for token in (
            "--semantic-info-text", "--semantic-info-surface",
            "--semantic-info-border", "--theme-accent",
        )) for block in active))
        self.assertTrue(any("outline" in block and "--theme-accent" in block for block in focus))
        for marker in ('html[data-theme=', 'body[data-theme=', '.theme-light', '.theme-dark'):
            self.assertNotRegex(
                css,
                re.escape(marker) + r"[^,{]*\.study-pack-domain-filter",
            )

        client = dlms.app.test_client()
        for theme in ("light", "dark", "purple-gold", "maroon-gold", "ethereal"):
            with self.subTest(theme=theme):
                with mock.patch.object(dlms, "load_portal_config", return_value={
                    "title": "DLMS", "theme": theme, "background_image": None,
                }):
                    dynamic_css = client.get("/dynamic.css").get_data(as_text=True).lower()
                variables = self._css_variables(dynamic_css)
                body = self._rgba(variables["theme-body-base"])[:3]
                panel = self._composite(variables["theme-panel-1"], body)
                secondary = self._composite(variables["theme-surface-2"], panel)
                surface = self._composite(variables["theme-surface"], panel)
                accent = self._rgba(variables["theme-accent"])[:3]
                information = tuple(
                    accent[index] * .10 + surface[index] * .90
                    for index in range(3)
                )
                self.assertGreaterEqual(
                    self._contrast(variables["theme-page-text"], secondary),
                    4.5,
                )
                self.assertGreaterEqual(
                    self._contrast(variables["theme-accent-text"], information),
                    4.5,
                )


if __name__ == "__main__":
    unittest.main()
