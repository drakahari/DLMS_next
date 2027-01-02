import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ReleaseDocumentationTests(unittest.TestCase):
    def test_readme_published_release_and_browser_controls_match_runtime_contract(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")

        version = re.search(r'^APP_VERSION = "([^"]+)"$', app_source, re.MULTILINE)
        self.assertIsNotNone(version)
        self.assertEqual(version.group(1), "3.4.1")
        # These exact public package identities do not depend on the source
        # version string or on historical layout entries for earlier assets.
        guide = (ROOT / "docs/choose-your-dlms.md").read_text(encoding="utf-8")
        self.assertIn("**DLMS 3.4.1** · Original and Desktop.", readme)
        self.assertIn("not the protected default branch or unreleased source changes", readme)
        self.assertIn("promise that later source edits are included", guide)
        self.assertIn("Original DLMS 3.4.1 stable", readme)
        self.assertIn("DLMS Desktop 3.4.1 stable", readme)
        assets = {
            "v3.4.1": (
                "DLMS-3.4.1-fedora44-x86_64.tar.gz", "DLMS-3.4.1-fedora45-x86_64.tar.gz", "DLMS-3.4.1-ubuntu24.04-x86_64.tar.gz",
                "DLMS-3.4.1-ubuntu26.04-x86_64.tar.gz", "DLMS-3.4.1-windows11-x86_64.zip",
                "DLMS-3.4.1-macos-arm64.zip",
            ),
            "desktop-v3.4.1-windows": ("DLMS-Desktop-WebView2-Windows-x86_64-windows-341-stable1-Setup.exe",),
            "desktop-v3.4.1-macos": ("DLMS-Desktop-3.4.1-macos-arm64.dmg",),
            "desktop-v3.4.1-linux": (
                "DLMS-Desktop-3.4.1-linux-x86_64.AppImage",
            ),
        }
        downloads = readme.split("## ⬇️ Download Original DLMS", 1)[1].split("## 🛠️ What changed in", 1)[0]
        self.assertNotRegex(downloads, r"releases/(?:tag|download)/(?:desktop-)?v3\.3\.\d+")
        self.assertNotIn("/releases/tag/v3.3.3", guide)
        for tag, names in assets.items():
            with self.subTest(tag=tag):
                self.assertIn(f"releases/tag/{tag})", downloads)
                self.assertIn(f"releases/tag/{tag})", guide)
                self.assertIn(f"releases/download/{tag}/SHA256SUMS.txt)", downloads)
                for asset in names:
                    self.assertIn(f"releases/download/{tag}/{asset})", downloads)
        # The current public-facing links change, but the prior release and
        # historic navigation remain available rather than silently relabeled.
        self.assertIn("docs/releases/3.4.0.md", readme)
        self.assertIn("docs/releases/3.4.1.md", readme)
        for old_tag in ("v3.4.0", "desktop-v3.4.0-linux", "desktop-v3.4.0-windows", "desktop-v3.4.0-macos"):
            self.assertIn(f"releases/tag/{old_tag})", readme)
        for old_anchor in ("-download-original-dlms-340", "-download-dlms-desktop-340"):
            self.assertIn(f'id="{old_anchor}"', readme)
        notes = (ROOT / "docs/releases/3.4.1.md").read_text(encoding="utf-8")
        self.assertIn("schema 14 is unchanged", " ".join(notes.replace("**", "").split()))
        self.assertIn("GHSA-rr9w-vmjp-9cg9", notes)
        self.assertIn("Pillow", notes)
        self.assertIn("**Current release:** 3.4.1 is published in all four release families.", readme)
        self.assertNotIn("**Publication pending:**", readme + notes)
        for ref in ("v3.4.1", "desktop-v3.4.1-linux", "desktop-v3.4.1-windows",
                    "desktop-v3.4.1-macos", "v3.4.1-macos-original-packaging"):
            self.assertIn(f"tree/{ref})", notes)
        for commit in ("b1434fa345420a7b987b7ae01c93faf49fa7b646",
                       "d623928770f99bc661ed904991bc2ba12567e66e",
                       "f793e1f71dacfd941e33f9c3dcd6e2039721af7b",
                       "950e82692340a8a225cf03becececf0503eba738"):
            self.assertIn(commit, notes)

        self.assertIn("06416f473814b7860063d96b7e88b6f500d7e1d7", readme)
        self.assertIn("40f7f11e5be8a15cc8d60f06c2843515f397d633", readme)
        self.assertIn("docs/user-manual/README.md", readme)
        self.assertIn("docs/development-and-packaging.md", readme)
        self.assertIn("https://github.com/drakahari/DLMS_next/releases/tag/v3.3.0", readme)
        self.assertNotIn("Latest published release: DLMS 3.3.0", readme)
        self.assertNotIn("Latest published release: DLMS 3.2.2", readme)
        self.assertNotIn("DLMS v2.1.0 is now available", readme)

        # Process/build detail belongs in the linked technical guide, rather
        # than forcing historical engineering paragraphs into the front page.
        technical = (ROOT / "docs/development-and-packaging.md").read_text(encoding="utf-8")
        for setting in ("--browser", "--no-browser", "DLMS_NO_BROWSER"):
            self.assertIn(setting, technical)
        self.assertIn("interactive desktop session", technical)
        self.assertIn("optional\nbrowser-presence shutdown feature", technical)
        self.assertIn("loopback-only desktop session", technical)
        self.assertIn("feature is disabled or DLMS is running in LAN/server mode", technical)
        self.assertRegex(technical, r"instead of starting another\s+server copy")
        self.assertRegex(technical, r"use \*\*Shutdown DLMS\*\*.*for an immediate,\s+explicit stop")
        self.assertIn("requirements-lock.txt", technical)
        self.assertIn("GitHub's automatic source archives", technical)

    def test_omarchy_companion_is_documented_as_optional_and_separate(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://github.com/drakahari/omarchy-dlms", readme)
        self.assertIn("DLMS runs without the plugin", readme)
        self.assertIn("separate browser-workflow integration", readme)
        for path in ("DLMS.spec", "requirements.txt", "requirements-lock.txt", "requirements-build.txt"):
            with self.subTest(path=path):
                self.assertNotIn("omarchy-dlms", (ROOT / path).read_text(encoding="utf-8"))

    def test_published_release_keeps_provenance_upgrade_and_acceptance_separate(self):
        notes = (ROOT / "docs/releases/3.3.0.md").read_text(encoding="utf-8")
        checklist = (ROOT / "docs/releases/3.3.0-RELEASE-CHECKLIST.md").read_text(encoding="utf-8")
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        normalized_notes = " ".join(notes.split())
        normalized_checklist = " ".join(checklist.split())
        self.assertTrue(notes.startswith("# DLMS 3.3.0\n"))
        self.assertIn(
            "built from frozen source commit "
            "`af6766a8c59da513870014141c60aaa1edd1d232`",
            normalized_notes,
        )
        self.assertIn("af6766a8c59da513870014141c60aaa1edd1d232", checklist)
        self.assertIn("Purple & Gold remains the default", notes)
        self.assertIn("**Back up your DLMS data before first starting 3.3.0**", notes)
        self.assertIn("Public 3.2.2 uses database schema 3; 3.3.0 migrates a compatible profile to schema 12", normalized_notes)
        self.assertIn("Portable quiz bundles exported by 3.3.0 use format 2", normalized_notes)
        self.assertIn("Rollback requires the older application and a verified pre-upgrade backup", normalized_notes)
        self.assertIn("All five native release builders passed", normalized_notes)
        self.assertIn("Broader packaged PDF/image OCR, Study/Exam persistence and exact backup/restore checks ran on Fedora", normalized_notes)
        self.assertIn("The additional Ubuntu 24.04 packaged harness was canceled and is not counted as a pass", normalized_notes)
        self.assertIn("Those Fedora checks do not establish equivalent end-to-end behavior on every other platform or browser", normalized_notes)
        self.assertIn("No signing or notarization is claimed", notes)
        self.assertIn("The five native release builders passed", normalized_checklist)
        self.assertIn("it is not a native Ubuntu acceptance result", normalized_checklist)
        downloads = re.findall(
            r"https://github\.com/drakahari/DLMS_next/releases/download/v3\.3\.0/([^)\s]+)",
            notes,
        )
        self.assertCountEqual(
            downloads,
            [
                "DLMS-3.3.0-fedora44-x86_64.tar.gz",
                "DLMS-3.3.0-ubuntu24.04-x86_64.tar.gz",
                "DLMS-3.3.0-ubuntu26.04-x86_64.tar.gz",
                "DLMS-3.3.0-windows11-x86_64.zip",
                "DLMS-3.3.0-macos-arm64.zip",
                "SHA256SUMS.txt",
            ],
        )
        self.assertNotIn("develop/3.3.0", security)
        self.assertNotIn("currently 3.3.0", security)
        self.assertIn("Latest published release | Security reports accepted", security)
        self.assertIn("Current development branch | Development source; reports accepted", security)
        self.assertIn("releases/tag/v3.4.1", security)
        self.assertNotIn("Pre-release; reports accepted", security)
        self.assertTrue((ROOT / "docs/releases/3.2.2.md").is_file())

    def test_release_metadata_and_help_use_the_final_display_version(self):
        version = "3.4.1"
        self.assertIn(f"Reproducible DLMS {version} runtime environment.", (ROOT / "requirements-lock.txt").read_text(encoding="utf-8"))
        self.assertIn(f"Canonical DLMS {version} maintenance build tools.", (ROOT / "requirements-build.txt").read_text(encoding="utf-8"))
        for path in (ROOT / "static").glob("*.html"):
            contents = path.read_text(encoding="utf-8")
            if "Documentation for DLMS" in contents:
                with self.subTest(page=path.name):
                    self.assertIn(f"Documentation for DLMS {version}.</div>", contents)
                    self.assertNotIn("Unpublished maintenance candidate", contents)

    def test_active_version_text_has_no_obsolete_candidate_label(self):
        prerelease = re.compile(r"(?i)(?:\brc[._ -]?4\b|\bfc4\b)")
        paths = [
            ROOT / "app.py",
            ROOT / "dlms" / "services" / "law.py",
            ROOT / "README.md",
            ROOT / "DLMS.spec",
            ROOT / "docs" / "RELEASE_VERIFICATION.md",
            ROOT / "requirements-build.txt",
            ROOT / "requirements-lock.txt",
            ROOT / "release_assets" / "README.txt",
            ROOT / "release_assets" / "sample_quiz.txt",
            *(ROOT / "static").glob("*.html"),
        ]
        for path in paths:
            with self.subTest(path=path.relative_to(ROOT)):
                contents = path.read_text(encoding="utf-8")
                self.assertNotRegex(contents, prerelease)

        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        law_source = (ROOT / "dlms" / "services" / "law.py").read_text(
            encoding="utf-8"
        )
        quiz_route_source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((ROOT / "dlms" / "routes" / "quiz").glob("*.py"))
        )
        dashboard = (ROOT / "templates" / "dashboard" / "index.html").read_text(encoding="utf-8")
        server_template_source = app_source + "\n" + "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((ROOT / "templates").rglob("*.html"))
        )
        self.assertEqual(dashboard.count("DLMS v{{ app_version }}"), 2)
        self.assertEqual(server_template_source.count("DLMS v{{ app_version }}"), 11)
        self.assertEqual(
            app_source.count('lines.append(f"# Exported from DLMS v{APP_VERSION}")')
            + quiz_route_source.count('lines.append(f"# Exported from DLMS v{APP_VERSION}")')
            + law_source.count('lines.append(f"# Exported from DLMS v{app_version}")'),
            3,
        )

    def test_checksum_helper_rejects_noncanonical_or_incomplete_final_set(self):
        script = ROOT / "tools" / "generate_sha256sums.py"
        self.assertTrue(script.is_file())
        with tempfile.TemporaryDirectory(prefix="dlms-checksums-") as directory:
            root = Path(directory)
            artifacts = [root / "DLMS-3.2.0-RC4-windows-x86_64.zip"]
            manifest = root / "SHA256SUMS.txt"
            for artifact in artifacts:
                artifact.write_bytes(f"release artifact: {artifact.name}".encode())

            result = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--output",
                    str(manifest),
                    *(str(artifact) for artifact in artifacts),
                ],
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("exact canonical final package set", result.stderr)
            self.assertFalse(manifest.exists())

    def test_native_artifact_verification_is_a_documented_release_gate(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        procedure = (ROOT / "docs" / "RELEASE_VERIFICATION.md").read_text(encoding="utf-8")
        verifier = (ROOT / "tools" / "verify_release_artifact.py").read_text(encoding="utf-8")

        self.assertIn("docs/RELEASE_VERIFICATION.md", readme)
        for target in ("windows-x86_64", "linux-x86_64", "macos-arm64"):
            with self.subTest(target=target):
                self.assertIn(f"verify_release_artifact.py {target}", procedure)
        for artifact_name in (
            "DLMS-3.3.0-fedora44-x86_64",
            "DLMS-3.3.0-ubuntu24.04-x86_64",
            "DLMS-3.3.0-ubuntu26.04-x86_64",
            "DLMS-3.3.0-windows11-x86_64.exe",
            "DLMS-3.3.0-macos-arm64.zip",
            "DLMS-3.3.0-omarchy-quattro-x86_64",
        ):
            with self.subTest(artifact_name=artifact_name):
                self.assertIn(artifact_name, procedure)
        appimage_name = "DLMS-Desktop-3.4.1-linux-x86_64.AppImage"
        self.assertIn(appimage_name, readme)
        self.assertNotIn("DLMS-3.2.2-linux-x86_64.AppImage", readme)
        self.assertNotIn("DLMS-3.3.1-linux-x86_64.AppImage", readme)
        self.assertNotIn("DLMS-3.3.0-windows-x86_64.exe", readme + procedure)
        self.assertIn("verify_release_package.py --complete-set", procedure)
        self.assertIn('--checksums "$PACKAGE_DIR/SHA256SUMS.txt"', procedure)
        self.assertIn("--smoke", procedure)
        self.assertIn("QUIZAPP_DATA_DIR", verifier)
        self.assertIn("Shutdown DLMS", procedure)
        self.assertIn("not sign, notarize, publish, upload, or create installers", procedure)

    def test_final_release_packages_and_authoritative_documents_are_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        procedure = (ROOT / "docs" / "RELEASE_VERIFICATION.md").read_text(encoding="utf-8")
        package_readme = (ROOT / "release_assets" / "README.txt").read_text(
            encoding="utf-8"
        )
        normalized_procedure = " ".join(procedure.split())
        package_verifier = ROOT / "tools" / "verify_release_package.py"
        packager = ROOT / "tools" / "package_release.py"
        final_packages = (
            "DLMS-3.3.0-fedora44-x86_64.tar.gz",
            "DLMS-3.3.0-ubuntu24.04-x86_64.tar.gz",
            "DLMS-3.3.0-ubuntu26.04-x86_64.tar.gz",
            "DLMS-3.3.0-windows11-x86_64.zip",
            "DLMS-3.3.0-macos-arm64.zip",
            "DLMS-3.3.0-omarchy-quattro-x86_64.tar.gz",
        )

        self.assertTrue(package_verifier.is_file())
        self.assertTrue(packager.is_file())
        for name in final_packages:
            with self.subTest(name=name):
                if "omarchy" not in name:
                    self.assertIn(name.replace("3.3.0", "3.4.1"), readme)
                self.assertIn(name, procedure)
                if "omarchy" not in name:
                    self.assertIn(name.replace("3.3.0", "3.4.1"), package_readme)
        self.assertNotIn("DLMS-3.3.1-omarchy", package_readme)
        self.assertIn("README.txt", procedure)
        self.assertIn("sample_quiz.txt", procedure)
        self.assertIn("--complete-set", procedure)
        self.assertIn("--checksums", procedure)
        self.assertIn("verify_release_package.py --smoke", procedure)
        self.assertIn("Expand-Archive", procedure)
        self.assertIn(
            "exactly `DLMS.app`, `README.txt`, and `sample_quiz.txt`",
            normalized_procedure,
        )
        self.assertNotIn(
            "DLMS-3.3.0-macos-arm64.zip\n└── DLMS-3.3.0-macos-arm64/",
            procedure,
        )
        self.assertIn(
            "The Mac ZIP has `DLMS.app`, `README.txt` and `sample_quiz.txt` directly at its root",
            " ".join(readme.split()),
        )
        self.assertIn(
            "In the macOS ZIP, DLMS.app, README.txt, and\nsample_quiz.txt are all directly at the archive root",
            package_readme,
        )
        self.assertIn(
            "DLMS-3.3.0-macos-arm64.zip\n├── DLMS.app/\n├── README.txt\n└── sample_quiz.txt",
            procedure,
        )
        normalized_package_readme = " ".join(package_readme.split())
        for wording in (
            "Use Shutdown DLMS in the application for an immediate, explicit stop",
            "optional browser-presence shutdown feature",
            "closing the final DLMS browser window or tab",
            "automatically after its grace period",
            "feature is disabled",
            "LAN/server mode",
        ):
            with self.subTest(lifecycle_wording=wording):
                self.assertIn(wording, normalized_package_readme)
        self.assertNotIn(
            "Closing the browser tab or window does not stop DLMS",
            normalized_package_readme,
        )
        self.assertIn("GitHub automatically supplies repository source", procedure)
        self.assertIn("Do not\ncreate or upload `DLMS-3.3.0-source.zip`", procedure)
        self.assertNotRegex(
            package_readme, re.compile(r"(?i)(?:\brc[._ -]?4\b|\bfc4\b)")
        )
        self.assertNotIn("git clone", package_readme)
        self.assertNotIn("PyInstaller", package_readme)

    def test_distributed_sample_quiz_uses_the_current_parser(self):
        sample = ROOT / "release_assets" / "sample_quiz.txt"
        with tempfile.TemporaryDirectory(prefix="dlms-sample-quiz-") as directory:
            environment = os.environ.copy()
            environment["QUIZAPP_DATA_DIR"] = directory
            environment["DLMS_NO_BROWSER"] = "1"
            code = (
                "import json, pathlib, app; "
                "questions = app.parse_questions("
                f"pathlib.Path({str(sample)!r}).read_text(encoding='utf-8')); "
                "print(json.dumps(questions))"
            )
            result = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        questions = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(len(questions), 10)
        self.assertTrue(all(len(question["correct"]) == 1 for question in questions))

    def test_macos_release_is_a_native_app_zip_with_first_run_guidance(self):
        spec = (ROOT / "DLMS.spec").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        getting_started = (ROOT / "static" / "help-getting-started.html").read_text(encoding="utf-8")
        troubleshooting = (ROOT / "static" / "help-troubleshooting.html").read_text(encoding="utf-8")

        compile(spec, "DLMS.spec", "exec")
        self.assertIn('if sys.platform == "darwin":', spec)
        self.assertIn("app_bundle = BUNDLE(", spec)
        self.assertIn('name="DLMS.app"', spec)
        self.assertIn("exclude_binaries=True", spec)
        self.assertIn("console=False", spec)
        self.assertIn('codesign_identity=None', spec)

        self.assertIn("DLMS-3.4.1-macos-arm64.zip", readme)
        self.assertIn("https://github.com/drakahari/DLMS_next#downloads", getting_started)
        self.assertIn("Apple Silicon ZIP for Original DLMS", getting_started)
        self.assertNotIn("DLMS-3.2.2-macos-arm64.zip", getting_started)
        for document in (readme, getting_started):
            self.assertIn("DLMS.app", document)
            self.assertIn("Open Anyway", document)
        self.assertIn("Stop if approval is unavailable", getting_started)
        self.assertIn("do not remove quarantine or disable Gatekeeper", getting_started)

        self.assertIn("Privacy & Security", readme)
        self.assertIn("Privacy &amp; Security", getting_started)
        technical = (ROOT / "docs/development-and-packaging.md").read_text(encoding="utf-8")
        self.assertIn("ditto -c -k --sequesterRsrc --keepParent dist/DLMS.app", technical)
        self.assertIn("Contents/MacOS/DLMS", technical)
        self.assertNotIn("* macOS: `DLMS-3.3.0-macos-arm64`", readme)
        self.assertIn("not part of the normal installation", technical)
        for document in (readme, troubleshooting):
            self.assertNotIn("xattr -dr com.apple.quarantine", document)
            self.assertIn("do not remove quarantine", " ".join(document.lower().split()))

    def test_macos_bundle_version_fields_follow_current_release_metadata(self):
        spec = (ROOT / "DLMS.spec").read_text(encoding="utf-8")
        metadata_source = spec.split("bundle_data =", 1)[0]
        metadata = {"SPEC": str(ROOT / "DLMS.spec")}
        exec(compile(metadata_source, "DLMS.spec metadata", "exec"), metadata)

        self.assertEqual(metadata["app_release_version"], "3.4.1")
        self.assertEqual(metadata["app_bundle_version"], "3.4.1")
        self.assertEqual(metadata["app_bundle_build_version"], "3.4.1")
        self.assertIn("version=app_bundle_version", spec)
        self.assertIn('"CFBundleVersion": app_bundle_build_version', spec)
        self.assertIn('bundle_identifier="io.github.drakahari.DLMS"', spec)

    def test_runtime_requirements_are_bounded_and_lock_is_complete(self):
        requirements = [
            line.strip()
            for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertTrue(requirements)
        for requirement in requirements:
            self.assertRegex(requirement, r">=[^,]+,<")

        locked = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")
        direct_names = {
            re.split(r"[<>=!~]", requirement, maxsplit=1)[0].strip().casefold()
            for requirement in requirements
        }
        locked_names = {
            line.split("==", 1)[0].strip().casefold()
            for line in locked.splitlines()
            if "==" in line and not line.lstrip().startswith("#")
        }
        self.assertTrue(direct_names.issubset(locked_names))
        for package in ("Flask", "Flask-WTF", "genanki", "Werkzeug", "pypdf", "pypdfium2", "Pillow"):
            self.assertRegex(locked, rf"(?im)^{re.escape(package)}==[^\s]+$")
        self.assertNotIn("tesseract", direct_names)

    def test_ocr_source_setup_and_native_release_gates_are_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        ocr_doc = (ROOT / "docs" / "OCR_PACKAGING.md").read_text(encoding="utf-8")
        release_doc = (ROOT / "docs" / "RELEASE_VERIFICATION.md").read_text(
            encoding="utf-8"
        )
        normalized_ocr_doc = " ".join(ocr_doc.split())
        normalized_release_doc = " ".join(release_doc.split())

        self.assertIn("docs/OCR_PACKAGING.md", readme)
        for text in (
            "sudo apt install --yes tesseract-ocr tesseract-ocr-eng",
            "sudo dnf install tesseract tesseract-langpack-eng",
            "sudo pacman -S tesseract tesseract-data-eng",
            "brew install tesseract",
            "DLMS_TESSERACT_EXECUTABLE",
            "DLMS_TESSDATA_PREFIX",
            "DLMS_TESSERACT_BUNDLE_ROOT",
            "eng.traineddata",
            "tessdata/configs/tsv",
            "normal selectable-text Smart PDF",
            "never falls back",
            "bin/tesseract.exe",
            "pypdfium2_raw",
            "PDFium",
            "tesseract-LICENSE.txt",
            "tessdata-LICENSE.txt",
            "leptonica-LICENSE.txt",
            "command -v tesseract",
            "Get-Command tesseract.exe -ErrorAction SilentlyContinue",
            "tools/prepare_ocr_bundle.py",
            "DLMS-OCR-Probe.spec",
            "--download-missing-licenses",
        ):
            with self.subTest(documented=text):
                self.assertIn(text, ocr_doc)
        for proven in (
            "Fedora 44 x86-64",
            "Ubuntu 24.04 x86-64",
            "Ubuntu 26.04 x86-64",
            "Omarchy Quattro",
            "Windows 11 x86-64",
            "macOS Apple Silicon arm64",
        ):
            with self.subTest(proven=proven):
                self.assertIn(proven, normalized_ocr_doc)
                self.assertIn(proven, normalized_release_doc)
        self.assertIn("OCR-specific native gate", release_doc)
        self.assertIn("Do not infer cross-platform OCR support", release_doc)
        package_readme = (ROOT / "release_assets" / "README.txt").read_text(
            encoding="utf-8"
        )
        self.assertIn("do not\nneed to install system Tesseract", package_readme)

    def test_common_local_and_generated_artifacts_are_ignored(self):
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for pattern in (
            ".venv/",
            "venv/",
            "__pycache__/",
            ".pytest_cache/",
            "dist/",
            "build/",
            ".ocr-bundle/",
            "*.spec",
            "*.tmp",
            "*.log",
        ):
            self.assertIn(pattern, ignored)
        self.assertIn("!DLMS.spec", ignored)
        self.assertIn("!DLMS-OCR-Probe.spec", ignored)

        ignored_probe = subprocess.run(
            ["git", "check-ignore", "--quiet", "--", ".ocr-bundle/probe"],
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(ignored_probe.returncode, 0)

    def test_release_text_assets_are_checked_out_with_lf_endings(self):
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("/release_assets/*.txt text eol=lf", attributes)

    def test_canonical_pyinstaller_manifest_has_narrow_local_inputs(self):
        spec = (ROOT / "DLMS.spec").read_text(encoding="utf-8")
        build_requirements = (ROOT / "requirements-build.txt").read_text(encoding="utf-8")

        self.assertIn('project_root / "app.py"', spec)
        self.assertIn('project_root / "static"', spec)
        self.assertIn('project_root / "templates"', spec)
        self.assertIn('project_root / "init.sql"', spec)
        self.assertNotIn("Tree(", spec)
        for forbidden in (
            "results.db",
            "portal.json",
            "quizzes.json",
            ".secret_key",
            "backups",
            "uploads",
            "tests",
            ".venv",
        ):
            self.assertNotIn(forbidden, spec)

        self.assertIn("-r requirements-lock.txt", build_requirements)
        self.assertRegex(build_requirements, r"(?m)^PyInstaller==[^\s]+$")
        self.assertRegex(build_requirements, r"(?m)^pyinstaller-hooks-contrib==[^\s]+$")

    def test_svg_sprite_is_in_source_and_native_smoke_contract(self):
        spec = (ROOT / "DLMS.spec").read_text(encoding="utf-8")
        verifier = (ROOT / "tools" / "verify_release_artifact.py").read_text(encoding="utf-8")
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        sprite = ROOT / "static" / "icons.svg"

        self.assertIn('project_root / "static"', spec)
        self.assertIn('<symbol id="settings"', sprite.read_text(encoding="utf-8"))
        self.assertIn('\"/static/icons.svg\": b\'<symbol id="settings"\'', verifier)
        self.assertNotRegex(attributes, r"(?m)^/static(?:/|\s).*export-ignore$")

    def test_source_archive_excludes_confirmed_development_only_files(self):
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        for path in (
            "/AGENTS.md",
            "/archive",
            "/archive/**",
            "/legacy_library_ui_2026-08-21.txt",
            "/MATCHING_PROTOTYPE_NOTES.md",
            "/README_MEDICAL_V0.4.md",
            "/README_MEDICAL_V0.5.md",
            "/docs/screenshots/requirements.txt",
        ):
            self.assertRegex(attributes, rf"(?m)^{re.escape(path)}\s+export-ignore$")

        # Tests and runtime/help assets remain part of a verifiable source release.
        self.assertNotRegex(attributes, r"(?m)^/tests/\s+export-ignore$")
        self.assertNotRegex(attributes, r"(?m)^/static/\s+export-ignore$")


if __name__ == "__main__":
    unittest.main()
