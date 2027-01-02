import re
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> tuple[dict, str]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    # BaseLoader intentionally keeps GitHub's `on` key as a string instead of
    # applying YAML 1.1's obsolete boolean interpretation.
    document = yaml.load(text, Loader=yaml.BaseLoader)
    if not isinstance(document, dict):
        raise AssertionError(f"{name} must contain a YAML mapping")
    return document, text


class RepositoryAutomationTests(unittest.TestCase):
    def test_ci_is_a_least_privilege_main_pull_request_gate(self):
        workflow, text = _workflow("ci.yml")

        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(workflow["on"], {"pull_request": {"branches": ["main"]}})
        self.assertEqual(set(workflow["jobs"]), {"non-browser-tests"})
        job = workflow["jobs"]["non-browser-tests"]
        self.assertEqual(job["name"], "Non-browser tests (Python 3.14)")
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(workflow["concurrency"]["cancel-in-progress"], "true")
        self.assertIn("github.event.pull_request.number", workflow["concurrency"]["group"])
        self.assertNotIn("actions/upload-artifact", text)
        self.assertIn("requirements-test.txt", text)
        self.assertIn("requirements-build.txt", text)
        install_step = next(
            step
            for step in workflow["jobs"]["non-browser-tests"]["steps"]
            if step.get("name")
            == "Install locked runtime, test, and release-tooling dependencies"
        )
        # The application gate launches the actual managed Desktop backend,
        # including its Qt/WebEngine version reporting. Require exactly the
        # existing native pin set, not a whole producer lock or new versions.
        native_pins = {
            "waitress": "3.0.2",
            "PySide6": "6.12.1",
            "PySide6_Addons": "6.12.1",
            "PySide6_Essentials": "6.12.1",
            "PySide6_WebEngine": "6.12.1.140",
            "PySide6_Pdf": "6.12.1.140",
            "shiboken6": "6.12.1",
        }
        for lock in (
            "package_fedora/requirements-build-lock.txt",
            "package_macos/requirements-lock.txt",
        ):
            with self.subTest(lock=lock):
                lines = (ROOT / lock).read_text(encoding="utf-8").splitlines()
                for name, version in native_pins.items():
                    pins = [line.strip() for line in lines
                            if line.strip().lower().startswith(name.lower() + "==")]
                    self.assertEqual(pins, [f"{name}=={version}"])
        self.assertEqual(
            install_step["run"],
            "python -m pip install -r requirements-test.txt -r requirements-build.txt "
            + " ".join(f"{name}=={version}" for name, version in native_pins.items()),
        )
        self.assertIn("python -m pip check", text)
        prerequisite = next(step for step in job["steps"]
                            if step.get("name") == "Ensure managed backend native import prerequisites")
        self.assertEqual(prerequisite["shell"], "bash")
        self.assertEqual(
            re.findall(r"missing\+=\(([^)]+)\)", prerequisite["run"]),
            ["libegl1", "libopengl0"],
        )
        self.assertIn("if (( ${#missing[@]} )); then", prerequisite["run"])
        self.assertIn('sudo apt-get install --no-install-recommends -y "${missing[@]}"', prerequisite["run"])
        self.assertIn("from PySide6.QtCore import qVersion", prerequisite["run"])
        self.assertIn("from PySide6.QtWebEngineCore import qWebEngineChromiumVersion, qWebEngineVersion", prerequisite["run"])
        self.assertNotIn("|| true", prerequisite["run"])
        self.assertIn('tools/run_consolidation_checks.py application', text)
        runner = (ROOT / 'tools/run_consolidation_checks.py').read_text(encoding='utf-8')
        self.assertIn("'-m', 'not browser'", runner)
        self.assertIn("(ROOT / 'tests').glob('test_*.py')", runner)
        self.assertNotIn('desktop_test_scope', runner)
        self.assertIn("git diff --check", text)
        self.assertIn("tests/test_release_package_verification.py", text)
        self.assertIn("git status --porcelain --untracked-files=all", text)
        self.assertNotRegex(text, re.compile(r"(?im)^\s*run:.*pyinstaller"))

    def test_firefox_gate_is_manual_not_a_pull_request_gate(self):
        workflow, text = _workflow("firefox.yml")

        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertIn("firefox --version", text)
        self.assertIn("DLMS_RUN_BROWSER_TESTS", text)
        self.assertIn("tests/browser/test_critical_workflows.py", text)
        self.assertNotIn("pull_request", workflow["on"])
        self.assertNotIn("push", workflow["on"])

    def test_firefox_gate_explicitly_owns_virtual_display_without_masking_failures(self):
        workflow, text = _workflow("firefox.yml")
        job = workflow["jobs"]["firefox-workflows"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertEqual(job["timeout-minutes"], "45")
        self.assertEqual(job["strategy"]["fail-fast"], "false")
        self.assertIn("'[0,1]'", job["strategy"]["matrix"]["shard"])
        gate = job["steps"][-1]
        self.assertEqual(gate["env"]["DLMS_FIREFOX_MODE"], "xvfb")
        self.assertEqual(gate["env"]["GDK_BACKEND"], "x11")
        self.assertEqual(gate["env"]["MOZ_ENABLE_WAYLAND"], "0")
        self.assertEqual(gate["env"]["DLMS_RUN_BROWSER_TESTS"], "1")
        self.assertIn('xvfb-run --auto-servernum', gate["run"])
        self.assertIn('-screen 0 1920x1080x24 -nolisten tcp', gate["run"])
        self.assertIn("bash -euc", gate["run"])
        self.assertIn("-p tests.browser._shard", gate["run"])
        self.assertIn('--firefox-shard-count "$DLMS_FIREFOX_SHARD_COUNT"', gate["run"])
        self.assertIn('--firefox-shard-index "$DLMS_FIREFOX_SHARD_INDEX"', gate["run"])
        self.assertNotIn("|| true", gate["run"])
        self.assertNotIn("continue-on-error", text)
        self.assertNotIn("MOZ_WEBRENDER=0", text)
        self.assertIn('sudo apt-get install --no-install-recommends -y xvfb xauth', text)

    def test_dependency_audit_is_bounded_and_manual(self):
        workflow, text = _workflow("dependency-audit.yml")

        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertIn("python -m pip install -r requirements-audit.txt", text)
        self.assertIn("--requirement requirements-build.txt", text)
        self.assertIn("--requirement requirements-test.txt", text)
        self.assertNotIn("continue-on-error", text)

        audit_requirements = (ROOT / "requirements-audit.txt").read_text(
            encoding="utf-8"
        )
        self.assertRegex(audit_requirements, r"(?m)^pip-audit==\d+\.\d+\.\d+$")

    def test_desktop_contracts_are_manual_and_do_not_publish(self):
        workflow, text = _workflow("desktop-contracts.yml")
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertEqual(set(workflow["jobs"]), {"linux-contracts", "windows-adapters"})
        self.assertIn("tools/run_consolidation_checks.py desktop-linux", text)
        self.assertIn("tools/run_consolidation_checks.py windows-portable", text)
        self.assertIn("tests.windows.ci_adapter_contracts", text)
        self.assertNotIn("actions/upload-artifact", text)
        self.assertNotIn("continue-on-error", text)

    def test_dependabot_covers_python_and_workflow_dependencies(self):
        document = yaml.safe_load(
            (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        )
        ecosystems = {
            update["package-ecosystem"]: update for update in document["updates"]
        }

        self.assertEqual(set(ecosystems), {"pip", "github-actions"})
        for update in ecosystems.values():
            self.assertEqual(update["directory"], "/")
            self.assertEqual(update["schedule"]["interval"], "weekly")


class RepositoryGuidanceTests(unittest.TestCase):
    def test_security_policy_states_the_actual_trust_boundaries(self):
        policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")

        for phrase in (
            "private vulnerability-reporting",
            "loopback interface",
            "trusted,\nappropriately firewalled network",
            "authentication, authorization, or TLS",
            "public internet",
            "synthetic data",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, policy)

    def test_contributor_guide_covers_tests_privacy_and_high_impact_changes(self):
        guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")

        for phrase in (
            "requirements-test.txt",
            '-m "not browser"',
            "git diff --check",
            "DLMS_RUN_BROWSER_TESTS",
            "neutral, self-created synthetic fixtures",
            "Never commit real personal data",
            "schemas, migrations, persistence",
            "release verification",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, guide)


if __name__ == "__main__":
    unittest.main()
