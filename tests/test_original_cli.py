"""Exercise the entry point before Flask, with an explicitly disposable environment."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


class OriginalCliTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="dlms-original-cli-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.profile = self.root / "profile"
        self.environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("DLMS_", "QUIZAPP_", "FLASK_"))
            and key not in {"PYTHONHOME", "PYTHONPATH"}
        }
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                    "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                    "TMPDIR", "TMP", "TEMP"):
            directory = self.root / key.lower()
            directory.mkdir()
            self.environment[key] = str(directory)
        self.environment.update(QUIZAPP_DATA_DIR=str(self.profile), PYTHONDONTWRITEBYTECODE="1")

    def run_python(self, *args):
        before = self.environment["QUIZAPP_DATA_DIR"]
        self.assertTrue(Path(before).is_relative_to(self.root))
        return subprocess.run([sys.executable, *args], cwd=self.root, env=self.environment,
                              text=True, capture_output=True, timeout=20)

    def entry(self, *args):
        # No site packages means help/error cannot depend on Flask being present.
        return self.run_python("-S", str(SOURCE / "app.py"), *args)

    def test_documented_help_is_early_even_with_held_recovery(self):
        result = self.entry("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for word in ("Usage:", "--host", "--browser", "--no-browser", "9001", "DLMS_NO_BROWSER"):
            self.assertIn(word, result.stdout)
        self.assertFalse(self.profile.exists())
        self.assertEqual(result.stderr, "")
        # Preserve the original left-to-right help contract for normal flags.
        result = self.entry("--help", "--host")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage:", result.stdout)
        self.assertFalse(self.profile.exists())

        journal = self.profile / ".restore_operations" / "held.json"
        journal.parent.mkdir(parents=True)
        journal.write_bytes(b"synthetic held restore evidence")
        before = sorted(self.profile.rglob("*"))
        before_stat = journal.stat()
        result = self.entry("-h")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, sorted(self.profile.rglob("*")))
        self.assertEqual(before_stat.st_mtime_ns, journal.stat().st_mtime_ns)
        self.assertEqual(journal.read_bytes(), b"synthetic held restore evidence")

    def test_known_argument_errors_have_no_profile_side_effects(self):
        for argv, guidance in (
            (("--host",), "--host requires"),
            (("--host", "--help"), "--host requires"),
            (("--host", "-h"), "--host requires"),
            (("--upgrade-history-offline", "--help"), "--upgrade-history-offline must be used alone"),
            (("--help", "--upgrade-history-offline"), "--upgrade-history-offline must be used alone"),
            (("--upgrade-history-offline", "--no-browser"), "--upgrade-history-offline must be used alone"),
            (("--upgrade-history-offline=yes",), "--upgrade-history-offline must be used alone"),
            (("--upgrade-history-offline", "--forwarded-unknown"), "--upgrade-history-offline must be used alone"),
            (("--host=http://localhost",), "Invalid --host"),
            (("--host=127.0.0.1:1234",), "without a port. Original listens on port 9001"),
            (("--host", "localhost:9001"), "without a port. Original listens on port 9001"),
            (("--host=[::1]:9001",), "without a port. Original listens on port 9001"),
            (("--host=::::",), "Invalid --host"),
            (("--port", "not-a-port"), "--port is not supported"),
            (("--port=9002",), "port 9001"),
            (("--no-browser=false",), "--no-browser does not take a value"),
            (("--no_browser",), "Use --no-browser"),
        ):
            with self.subTest(argv=argv):
                result = self.entry(*argv)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(guidance, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.profile.exists())

    def test_frozen_original_and_desktop_help_keep_distinct_entry_points(self):
        for entry in ("original", "desktop"):
            with self.subTest(entry=entry):
                result = self.run_python(
                    "-S", "-c",
                    "import runpy, sys; source, entry = sys.argv[1:]; "
                    "sys.path.insert(0, source); sys.frozen = True; sys._MEIPASS = source; "
                    "sys.argv = [entry, '--help']; "
                    "runpy.run_path(source + '/app.py', run_name='__main__') if entry == 'original' "
                    "else __import__('desktop.package_entry', fromlist=['main']).main()",
                    str(SOURCE), entry,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--host" if entry == "original" else "--profile", result.stdout)
                self.assertFalse(self.profile.exists())

    def test_wsgi_import_does_not_parse_launchers_arguments(self):
        result = self.run_python(
            "-c", "import sys; source = sys.argv[1]; sys.path.insert(0, source); "
            "sys.argv = ['wsgi-host', '--host', '--unknown', '--help', '--port']; "
            "import app; assert app.app.test_client().get('/settings/backup').status_code == 200",
            str(SOURCE),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.profile / "results.db").is_file())
        self.assertNotIn("Usage:", result.stdout)

    def test_valid_startup_retains_last_host_and_forwarded_options(self):
        result = self.run_python(
            "-c", "import flask, runpy, sys; source = sys.argv[1]; sys.path.insert(0, source); "
            "sys.argv = ['app.py', '--forwarded-unknown', 'value', '--host', '::1', "
            "'--host=127.0.0.1', '--no-browser']; "
            "flask.Flask.run = lambda self, **kw: print('BIND', kw['host'], kw['port']); "
            "runpy.run_path(source + '/app.py', run_name='__main__')",
            str(SOURCE),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("BIND 127.0.0.1 9001", result.stdout)
        self.assertIn("Automatic browser launch disabled", result.stdout)
        self.assertTrue((self.profile / "results.db").is_file())
