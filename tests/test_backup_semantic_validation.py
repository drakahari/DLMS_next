import json
import io
import os
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

_IMPORT_DATA = tempfile.TemporaryDirectory(prefix="dlms-backup-semantic-app-")
os.environ["QUIZAPP_DATA_DIR"] = _IMPORT_DATA.name

from tests._isolation import ensure_test_data_isolation
ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers


class BackupSemanticValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-backup-semantics-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _manifest(self, root=None, **updates):
        manifest = {
            "schema_version": dlms.DLMS_BACKUP_SCHEMA_VERSION,
            "kind": "dlms-portable-backup",
            "file_count": 0,
        }
        if root is not None:
            manifest["included_roots"] = sorted(path.name for path in root.iterdir())
        manifest.update(updates)
        return manifest

    def _write_core_database(self, path, *, omit_table=None, omit_question_text=False):
        # Deliberately minimal restore-inspector fixture. It models only the
        # DLMS_BACKUP_CORE_DB_SCHEMA contract, not the full current schema.
        definitions = {
            "quizzes": "id INTEGER, title TEXT, source_file TEXT",
            "questions": "id INTEGER, quiz_id INTEGER, question_number INTEGER" +
                         ("" if omit_question_text else ", question_text TEXT"),
            "choices": "id INTEGER, question_id INTEGER, label TEXT, text TEXT, is_correct INTEGER",
            "attempts": "id TEXT, quiz_id INTEGER, score INTEGER, total INTEGER, percent INTEGER, mode TEXT",
            "attempt_answers": "id INTEGER, attempt_id TEXT, question_id INTEGER, was_correct INTEGER",
            "missed_questions": "id INTEGER, attempt_id TEXT",
        }
        connection = sqlite3.connect(path)
        try:
            for table, columns in definitions.items():
                if table != omit_table:
                    connection.execute(f"CREATE TABLE {table} ({columns})")
            connection.commit()
        finally:
            connection.close()

    def _write_law_restore(self, root, *, case_id="law-case-1", import_name="saved-packet.txt"):
        config = root / "config"
        imports = root / "law" / "imports"
        cases = root / "law" / "cases"
        config.mkdir(parents=True)
        imports.mkdir(parents=True)
        cases.mkdir(parents=True)
        self._write_core_database(root / "results.db")
        case_file = f"{case_id}.json"
        (config / "law.json").write_text(
            json.dumps(
                {
                    "version": "1",
                    "folders": ["Torts"],
                    "cases": [
                        {
                            "id": case_id,
                            "title": "Restored Case",
                            "course": "Torts",
                            "file": case_file,
                            "source_import": import_name,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (imports / import_name).write_text(
            "1. Case Brief\nRestored facts.", encoding="utf-8"
        )
        (cases / case_file).write_text(
            json.dumps(
                {
                    "id": case_id,
                    "title": "Restored Case",
                    "course": "Torts",
                    "source_import": import_name,
                    "sections": {"case_brief": "Restored facts."},
                }
            ),
            encoding="utf-8",
        )
        return imports / import_name, cases / case_file

    def test_valid_current_database_and_legacy_core_schema_pass(self):
        database = self.root / "results.db"
        self._write_core_database(database)
        result = dlms._validate_restored_sqlite(database)
        self.assertEqual(result["integrity"], "ok")
        self.assertEqual(result["schema"], "compatible")

    def test_non_sqlite_and_corrupt_sqlite_are_rejected(self):
        fake = self.root / "fake.db"
        fake.write_bytes(b"not sqlite")
        with self.assertRaisesRegex(ValueError, "corrupt|SQLite"):
            dlms._validate_restored_sqlite(fake)

        valid = self.root / "valid.db"
        self._write_core_database(valid)
        damaged = bytearray(valid.read_bytes())
        damaged[100:140] = b"X" * 40
        valid.write_bytes(damaged)
        with self.assertRaisesRegex(ValueError, "integrity|corrupt|SQLite"):
            dlms._validate_restored_sqlite(valid)

    def test_missing_critical_table_or_column_is_rejected(self):
        for name, kwargs, message in [
            ("missing-table.db", {"omit_table": "choices"}, "missing required table choices"),
            ("missing-column.db", {"omit_question_text": True}, "missing required column.*question_text"),
        ]:
            with self.subTest(name=name):
                path = self.root / name
                self._write_core_database(path, **kwargs)
                with self.assertRaisesRegex(ValueError, message):
                    dlms._validate_restored_sqlite(path)

    def test_integrity_check_failure_is_rejected(self):
        connection = mock.MagicMock()
        def execute(statement):
            result = mock.MagicMock()
            result.fetchall.return_value = [("page 3 is damaged",)] if statement == 'PRAGMA integrity_check' else []
            return result
        connection.execute.side_effect = execute
        with mock.patch.object(dlms.sqlite3, "connect", return_value=connection):
            with self.assertRaisesRegex(ValueError, "failed SQLite integrity_check"):
                dlms._validate_restored_sqlite(self.root / "results.db")
        connection.close.assert_called_once()

    def test_json_syntax_and_critical_shapes_are_validated(self):
        config = self.root / "config"
        config.mkdir()
        portal = config / "portal.json"
        portal.write_text('{"title": "Study", "theme": "dark"}', encoding="utf-8")
        self.assertIsInstance(dlms._validate_restored_json(portal, "config/portal.json"), dict)

        portal.write_text("{bad", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            dlms._validate_restored_json(portal, "config/portal.json")
        portal.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            dlms._validate_restored_json(portal, "config/portal.json")

        # Evolving user-content JSON remains deliberately shape-flexible.
        optional = self.root / "data.json"
        optional.write_text('"legacy-value"', encoding="utf-8")
        self.assertEqual(dlms._validate_restored_json(optional, "data/legacy.json"), "legacy-value")

    def test_valid_raster_passes_and_active_or_malformed_assets_fail(self):
        background = self.root / "static" / "bg"
        background.mkdir(parents=True)
        png = background / "safe.png"
        Image.new("RGB", (2, 2), "green").save(png)
        self.assertEqual(dlms._validate_restored_assets(self.root), ["static/bg/safe.png"])

        png.write_bytes(b"<html><script>alert(1)</script></html>")
        with self.assertRaisesRegex(ValueError, "Unsafe restored image asset"):
            dlms._validate_restored_assets(self.root)

        png.unlink()
        (background / "active.svg").write_text("<svg onload='alert(1)'></svg>", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SVG|unsupported image type"):
            dlms._validate_restored_assets(self.root)

    def test_manifest_version_types_and_declared_roots_are_validated(self):
        (self.root / "config").mkdir()
        dlms._validate_backup_manifest_semantics(self._manifest(self.root), self.root)
        with self.assertRaisesRegex(ValueError, "Unsupported backup schema_version"):
            dlms._validate_backup_manifest_semantics(self._manifest(schema_version=999), self.root)
        with self.assertRaisesRegex(ValueError, "Unsupported backup schema_version"):
            dlms._validate_backup_manifest_semantics(self._manifest(schema_version=True), self.root)
        with self.assertRaisesRegex(ValueError, "file_count is missing or invalid"):
            dlms._validate_backup_manifest_semantics(self._manifest(file_count=False), self.root)
        with self.assertRaisesRegex(ValueError, "included_roots does not match"):
            dlms._validate_backup_manifest_semantics(
                self._manifest(included_roots=["other"]), self.root
            )
        with self.assertRaisesRegex(ValueError, "duplicate roots"):
            dlms._validate_backup_manifest_semantics(
                self._manifest(included_roots=["config", "CONFIG"]), self.root
            )

    def test_case_colliding_staged_roots_are_rejected(self):
        with mock.patch.object(dlms.os, "listdir", return_value=["config", "CONFIG"]):
            with self.assertRaisesRegex(ValueError, "case-colliding top-level roots"):
                dlms._validate_backup_manifest_semantics(
                    self._manifest(included_roots=["config"]), self.root
                )

    def test_backup_summary_closes_database_when_summary_query_fails(self):
        connection = mock.MagicMock()
        connection.execute.side_effect = sqlite3.OperationalError("missing attempts table")

        with mock.patch.object(dlms.sqlite3, "connect", return_value=connection):
            summary = dlms._backup_summary()

        self.assertEqual(0, summary["attempts"])
        connection.close.assert_called_once_with()

    def test_complete_staged_backup_passes_and_requires_results_database(self):
        config = self.root / "config"
        config.mkdir()
        (config / "portal.json").write_text('{"title":"Study","theme":"dark"}', encoding="utf-8")
        self._write_core_database(self.root / "results.db")
        result = dlms._validate_staged_backup_semantics(self.root, self._manifest(self.root))
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["sqlite"][0]["path"], "results.db")

        (self.root / "results.db").unlink()
        with self.assertRaisesRegex(ValueError, "missing required DLMS database"):
            dlms._validate_staged_backup_semantics(self.root, self._manifest(self.root))

    def test_valid_law_restore_identities_remain_route_addressable(self):
        import_path, case_path = self._write_law_restore(self.root)

        result = dlms._validate_staged_backup_semantics(
            self.root, self._manifest(self.root)
        )

        self.assertEqual(["law/imports/saved-packet.txt"], result["law_imports"])
        with mock.patch.multiple(
            dlms,
            LAW_REGISTRY=str(self.root / "config" / "law.json"),
            LAW_IMPORTS_FOLDER=str(import_path.parent),
            LAW_CASES_FOLDER=str(case_path.parent),
        ):
            client = dlms.app.test_client()
            self.assertEqual(200, client.get("/law/imports/saved-packet.txt").status_code)
            self.assertEqual(200, client.get("/law/cases/law-case-1").status_code)

    def test_nested_and_noncanonical_law_imports_are_rejected(self):
        self._write_law_restore(self.root)
        canonical = self.root / "law" / "imports" / "saved-packet.txt"
        canonical.unlink()
        nested = canonical.parent / "nested"
        nested.mkdir()
        (nested / "saved-packet.txt").write_text("nested", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "only top-level files"):
            dlms._validate_staged_backup_semantics(
                self.root, self._manifest(self.root)
            )

        (nested / "saved-packet.txt").unlink()
        nested.rmdir()
        (canonical.parent / "saved packet.txt").write_text(
            "noncanonical", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "noncanonical filename"):
            dlms._validate_staged_backup_semantics(
                self.root, self._manifest(self.root)
            )

    def test_noncanonical_law_case_ids_are_rejected_in_registry_and_case_files(self):
        self._write_law_restore(self.root)
        registry_path = self.root / "config" / "law.json"
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        registry["cases"][0]["id"] = "nested/case"
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "noncanonical Law case ID"):
            dlms._validate_staged_backup_semantics(
                self.root, self._manifest(self.root)
            )

        registry["cases"][0]["id"] = "law-case-1"
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        case_path = self.root / "law" / "cases" / "law-case-1.json"
        case_data = json.loads(case_path.read_text(encoding="utf-8"))
        case_data["id"] = "Case 1"
        case_path.write_text(json.dumps(case_data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "noncanonical Law case ID"):
            dlms._validate_staged_backup_semantics(
                self.root, self._manifest(self.root)
            )

    def test_current_application_backup_passes_structural_and_semantic_validation(self):
        backup_path, manifest = dlms._create_dlms_backup("semantic-test")
        self.assertEqual(manifest["dlms_version"], dlms.APP_VERSION)
        report = dlms._validate_dlms_backup(backup_path)
        extracted = self.root / "current-backup"
        dlms._extract_validated_backup(backup_path, extracted, report)
        result = dlms._validate_staged_backup_semantics(extracted, report["manifest"])
        self.assertEqual(result["status"], "valid")

    def test_restore_distinguishes_newer_database_from_damaged_backup(self):
        backup_path, _ = dlms._create_dlms_backup("semantic-version-test")
        database_name = "DLMS_DATA/results.db"
        future_db = self.root / "future.db"
        with zipfile.ZipFile(backup_path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        future_db.write_bytes(members[database_name])
        connection = sqlite3.connect(future_db)
        try:
            connection.execute("UPDATE schema_meta SET version = ?", (dlms.DLMS_SCHEMA_VERSION + 1,))
            connection.execute("CREATE TABLE future_feature (id INTEGER PRIMARY KEY)")
            connection.commit()
        finally:
            connection.close()
        future = io.BytesIO()
        with zipfile.ZipFile(future, "w") as archive:
            for name, content in members.items():
                archive.writestr(name, future_db.read_bytes() if name == database_name else content)

        client = dlms.app.test_client()
        staging = self.root / "restore-staging"
        def upload(content):
            return client.post(
                "/settings/backup/restore/stage",
                data={"backup_file": (io.BytesIO(content), "backup.zip")},
                headers=csrf_headers(client, "/settings/backup"),
            )
        with mock.patch.object(dlms, "BACKUP_RESTORE_STAGING_FOLDER", str(staging)), \
             mock.patch.object(dlms, "_apply_restored_data") as apply:
            response = upload(future.getvalue())
            self.assertEqual(response.status_code, 400)
            self.assertIn(b"newer DLMS database format", response.data)
            self.assertIn(b"backup made before the upgrade", response.data)
            self.assertEqual(list(staging.iterdir()), [])

            response = upload(b"broken ZIP bytes")
            self.assertEqual(response.status_code, 400)
            self.assertIn(b"Select an intact DLMS backup ZIP", response.data)
            self.assertNotIn(b"newer DLMS database format", response.data)
            self.assertEqual(list(staging.iterdir()), [])

            response = upload(Path(backup_path).read_bytes())
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"Confirm Restore", response.data)
            apply.assert_not_called()

    def test_app_backup_wrapper_uses_live_paths_inventory_and_summary_helpers(self):
        backup_folder = self.root / "live-backups"
        backup_folder.mkdir()
        app_data = self.root / "live-data"
        app_data.mkdir()
        payload = app_data / "portal.json"
        payload.write_text('{"title":"Live patched data"}', encoding="utf-8")
        missing_database = app_data / "missing-results.db"
        summary = {"quizzes": 7, "attempts": 11}

        with mock.patch.object(dlms, "BACKUP_FOLDER", str(backup_folder)), \
             mock.patch.object(dlms, "APP_DATA_DIR", str(app_data)), \
             mock.patch.object(dlms, "DB_PATH", str(missing_database)), \
             mock.patch.object(dlms, "_ensure_runtime_data_dirs"), \
             mock.patch.object(
                 dlms, "_backup_file_inventory",
                 return_value=[(str(payload), "config/portal.json")],
             ) as inventory, \
             mock.patch.object(dlms, "_backup_summary", return_value=summary) as backup_summary:
            backup_path, manifest = dlms._create_dlms_backup("patched paths")

        inventory.assert_called_once_with()
        backup_summary.assert_called_once_with()
        self.assertEqual(summary, manifest["summary"])
        self.assertEqual(backup_folder, Path(backup_path).parent)
        with zipfile.ZipFile(backup_path) as archive:
            self.assertEqual(
                [dlms.DLMS_BACKUP_MANIFEST, "DLMS_DATA/config/portal.json"],
                archive.namelist(),
            )

    def test_stage_route_keeps_app_validation_and_atomic_write_patch_seams(self):
        staging_root = self.root / "restore-staging"
        staging_root.mkdir()
        report = {
            "manifest": {
                "schema_version": dlms.DLMS_BACKUP_SCHEMA_VERSION,
                "kind": "dlms-portable-backup",
                "file_count": 0,
                "summary": {},
            },
            "file_count": 0,
            "uncompressed_bytes": 0,
            "members": [],
        }
        semantic = {"status": "valid", "portal_config": {"status": "absent"}}
        client = dlms.app.test_client()

        with mock.patch.object(dlms, "BACKUP_RESTORE_STAGING_FOLDER", str(staging_root)), \
             mock.patch.object(dlms, "_validate_dlms_backup", return_value=report) as inspect, \
             mock.patch.object(dlms, "_extract_validated_backup") as extract, \
             mock.patch.object(
                 dlms, "_validate_staged_backup_semantics", return_value=semantic,
             ) as validate_semantics, \
             mock.patch.object(dlms, "_atomic_write_json") as atomic_write:
            response = client.post(
                "/settings/backup/restore/stage",
                data={"backup_file": (io.BytesIO(b"PK-test"), "backup.zip")},
                headers=csrf_headers(client, "/settings/backup"),
            )

        self.assertEqual(200, response.status_code)
        stage_dirs = list(staging_root.iterdir())
        self.assertEqual(1, len(stage_dirs))
        self.assertEqual(b"PK-test", (stage_dirs[0] / "restore.zip").read_bytes())
        inspect.assert_called_once_with(str(stage_dirs[0] / "restore.zip"))
        extract.assert_called_once()
        validate_semantics.assert_called_once()
        atomic_write.assert_called_once()
        self.assertEqual(
            str(stage_dirs[0] / dlms.RESTORE_STAGING_STATE_FILENAME),
            atomic_write.call_args.args[0],
        )

    def test_semantic_failure_precedes_backup_and_live_apply(self):
        client = dlms.app.test_client()
        stage_dir = self.root / "stage"
        stage_dir.mkdir()
        archive_path = stage_dir / "restore.zip"
        manifest = self._manifest(file_count=1)
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(dlms.DLMS_BACKUP_MANIFEST, json.dumps(manifest))
            archive.writestr("DLMS_DATA/config/portal.json", "{}")

        events = []
        with mock.patch.object(dlms, "_restore_staging_dir", return_value=str(stage_dir)), \
             mock.patch.object(dlms, "_validate_staged_backup_semantics", side_effect=ValueError("bad semantics")), \
             mock.patch.object(dlms, "_create_dlms_backup", side_effect=lambda *_: events.append("backup")), \
             mock.patch.object(dlms, "_apply_restored_data", side_effect=lambda *_: events.append("apply")):
            response = client.post(
                "/settings/backup/restore/confirm/" + "a" * 32,
                headers=csrf_headers(client),
            )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(b"bad semantics", response.data)
        self.assertIn(b"Restore stopped before changing live data.", response.data)
        self.assertIn(b"Check the selected backup, available disk space and data-folder access", response.data)
        self.assertNotIn(b"successfully restored the pre-restore snapshot", response.data)
        self.assertNotIn(b"preserved or rolled back", response.data)
        self.assertNotRegex(response.data.lower(), rb"check the (?:local dlms|server|application) log")
        self.assertEqual(events, [])

    def test_valid_restore_orders_semantics_before_backup_and_apply(self):
        client = dlms.app.test_client()
        stage_dir = self.root / "valid-stage"
        stage_dir.mkdir()
        archive_path = stage_dir / "restore.zip"
        manifest = self._manifest(file_count=1)
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(dlms.DLMS_BACKUP_MANIFEST, json.dumps(manifest))
            archive.writestr("DLMS_DATA/config/portal.json", "{}")
        safety = Path(dlms.BACKUP_FOLDER) / "semantic-safety.zip"
        safety.write_bytes(b"preserved")
        events = []

        def semantic(*_args):
            events.append("semantic")
            return {"status": "valid"}

        fake_journal = {"state": "safety_backup_created"}
        with mock.patch.object(dlms, "_restore_staging_dir", return_value=str(stage_dir)), \
             mock.patch.object(dlms, "_validate_staged_backup_semantics", side_effect=semantic), \
             mock.patch.object(dlms, "_prepare_staged_restore_database", side_effect=lambda *_: events.append("migrate")), \
             mock.patch.object(dlms, "_create_dlms_backup", side_effect=lambda *_: (events.append("backup") or (str(safety), {"total_uncompressed_bytes": 2}))), \
             mock.patch.object(dlms, "_new_restore_operation", return_value=("journal.json", fake_journal)), \
             mock.patch.object(dlms, "_update_restore_operation_journal"), \
             mock.patch.object(dlms, "_validate_restore_operation_journal", return_value={}), \
             mock.patch.object(dlms, "_finish_restore_operation_cleanup"), \
             mock.patch.object(dlms, "_validate_current_restored_database"), \
             mock.patch.object(dlms, "_apply_restored_data", side_effect=lambda *_: events.append("apply")), \
             mock.patch.object(dlms, "reconcile_quiz_publications", side_effect=lambda: events.append("reconcile")):
            response = client.post(
                "/settings/backup/restore/confirm/" + "b" * 32,
                headers=csrf_headers(client),
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(events, ["semantic", "migrate", "backup", "apply", "reconcile"])

    def test_apply_failure_still_uses_existing_rollback_path(self):
        client = dlms.app.test_client()
        stage_dir = self.root / "rollback-stage"
        stage_dir.mkdir()
        archive_path = stage_dir / "restore.zip"
        manifest = self._manifest(file_count=1)
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(dlms.DLMS_BACKUP_MANIFEST, json.dumps(manifest))
            archive.writestr("DLMS_DATA/config/portal.json", "{}")
        safety = Path(dlms.BACKUP_FOLDER) / "rollback-safety.zip"
        safety.write_bytes(archive_path.read_bytes())
        apply_calls = []

        def apply_then_rollback(path):
            apply_calls.append(path)
            if len(apply_calls) == 1:
                raise OSError("simulated apply failure")

        fake_journal = {"state": "live_apply_started"}

        def recover(*_args):
            apply_then_rollback("journal-rollback")
            return "rolled_back"

        with mock.patch.object(dlms, "_restore_staging_dir", return_value=str(stage_dir)), \
             mock.patch.object(dlms, "_validate_staged_backup_semantics", return_value={"status": "valid"}), \
             mock.patch.object(dlms, "_prepare_staged_restore_database", return_value={"status": "current"}), \
             mock.patch.object(dlms, "_create_dlms_backup", return_value=(str(safety), {"total_uncompressed_bytes": 2})), \
             mock.patch.object(dlms, "_new_restore_operation", return_value=("journal.json", fake_journal)), \
             mock.patch.object(dlms, "_update_restore_operation_journal"), \
             mock.patch.object(dlms, "_read_restore_operation_journal", return_value=(fake_journal, {})), \
             mock.patch.object(dlms, "_recover_one_restore_operation", side_effect=recover), \
             mock.patch.object(dlms, "_apply_restored_data", side_effect=apply_then_rollback), \
             mock.patch.object(dlms, "reconcile_quiz_publications"):
            response = client.post(
                "/settings/backup/restore/confirm/" + "c" * 32,
                headers=csrf_headers(client),
            )
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(b"simulated apply failure", response.data)
        self.assertIn(
            b"Restore failed. DLMS successfully restored the pre-restore snapshot.",
            response.data,
        )
        self.assertIn(b"Your safety backup remains in the DLMS backups folder.", response.data)
        self.assertNotIn(b"Restore stopped before changing live data", response.data)
        self.assertNotIn(b"preserved or rolled back", response.data)
        self.assertNotRegex(response.data.lower(), rb"check the (?:local dlms|server|application) log")
        self.assertEqual(len(apply_calls), 2)


if __name__ == "__main__":
    unittest.main()
