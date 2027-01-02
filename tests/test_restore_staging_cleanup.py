"""DLMS-090 restore-stage cancellation and stale-cleanup regressions."""

import errno
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation


ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers


class RestoreStagingCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="dlms-restore-staging-cleanup-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.live = self.root / "live"
        self.live.mkdir()
        dlms._initialize_data_root_ownership(str(self.live))

        paths = {
            "APP_DATA_DIR": self.live,
            "UPLOAD_FOLDER": self.live / "uploads",
            "DATA_FOLDER": self.live / "data",
            "QUIZ_FOLDER": self.live / "quizzes",
            "CONFIG_FOLDER": self.live / "config",
            "QUIZ_REGISTRY": self.live / "config" / "quizzes.json",
            "PORTAL_CONFIG": self.live / "config" / "portal.json",
            "LAW_FOLDER": self.live / "law",
            "LAW_CASES_FOLDER": self.live / "law" / "cases",
            "LAW_IMPORTS_FOLDER": self.live / "law" / "imports",
            "LAW_EXPORTS_FOLDER": self.live / "law" / "exports",
            "LAW_REGISTRY": self.live / "config" / "law.json",
            "LOGO_FOLDER": self.live / "static" / "logos",
            "LOGO_TEMP_FOLDER": self.live / "static" / "logos" / "_temp",
            "BACKGROUND_FOLDER": self.live / "static" / "bg",
            "CONTENT_PACK_FOLDER": self.live / "content_packs",
            "QUIZ_ASSET_FOLDER": self.live / "quiz_assets",
            "IMAGE_BUILDER_DRAFT_FOLDER": self.live / "image_builder_drafts",
            "PDF_IMPORT_DRAFT_FOLDER": self.live / "pdf_import_drafts",
            "PDF_QUESTION_BANK_FOLDER": self.live / "pdf_question_banks",
            "PDF_TERMINOLOGY_BANK_FOLDER": self.live / "pdf_terminology_banks",
            "CONTENT_PACK_STAGING_FOLDER": self.live / "content_pack_staging",
            "BACKUP_FOLDER": self.live / "backups",
            "BACKUP_RESTORE_STAGING_FOLDER": self.live / "backups" / "restore_staging",
            "DB_PATH": self.live / "results.db",
        }
        self.patchers = []
        for name, value in paths.items():
            patcher = mock.patch.object(dlms, name, str(value))
            patcher.start()
            self.patchers.append(patcher)
            self.addCleanup(patcher.stop)

        dlms._ensure_runtime_data_dirs()
        dlms.bootstrap_database(dlms.DB_PATH)
        dlms._atomic_write_json(
            dlms.PORTAL_CONFIG,
            {"title": "Original Live", "theme": "dark"},
            expected_type=dict,
        )
        dlms.save_registry([])
        self.live_sentinel = Path(dlms.DATA_FOLDER) / "live.json"
        self.live_sentinel.write_text('{"state":"original"}', encoding="utf-8")
        self.client = dlms.app.test_client()
        self.archive_count = 0

    def _archive(self):
        self.archive_count += 1
        payload = self.root / f"payload-{self.archive_count}"
        payload.mkdir()
        (payload / "config").mkdir()
        dlms.bootstrap_database(str(payload / "results.db"), require_owned_root=False)
        connection = sqlite3.connect(payload / "results.db")
        try:
            connection.execute(
                "INSERT INTO quizzes (title, source_file) VALUES (?, ?)",
                ("Restored quiz", "restored.html"),
            )
            connection.commit()
        finally:
            connection.close()
        (payload / "config" / "portal.json").write_text(
            json.dumps({"title": "Restored", "theme": "dark"}),
            encoding="utf-8",
        )
        files = sorted(path for path in payload.rglob("*") if path.is_file())
        manifest = {
            "schema_version": dlms.DLMS_BACKUP_SCHEMA_VERSION,
            "kind": "dlms-portable-backup",
            "created_at": "2026-09-02T12:00:00-05:00",
            "dlms_version": dlms.APP_VERSION,
            "file_count": len(files),
            "included_roots": ["config", "results.db"],
            "summary": {},
        }
        archive_path = self.root / f"backup-{self.archive_count}.zip"
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(dlms.DLMS_BACKUP_MANIFEST, json.dumps(manifest))
            for path in files:
                archive.write(
                    path,
                    dlms.DLMS_BACKUP_DATA_PREFIX + path.relative_to(payload).as_posix(),
                )
        return archive_path

    def _stage(self):
        archive_path = self._archive()
        with archive_path.open("rb") as upload:
            response = self.client.post(
                "/settings/backup/restore/stage",
                data={"backup_file": (upload, "backup.zip")},
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        self.assertEqual(200, response.status_code)
        match = re.search(
            r"/settings/backup/restore/confirm/([a-f0-9]{32})",
            response.get_data(as_text=True),
        )
        self.assertIsNotNone(match)
        token = match.group(1)
        self.last_stage_response = response
        return token, Path(dlms.BACKUP_RESTORE_STAGING_FOLDER) / token

    def test_successful_validation_creates_owned_stage_until_user_acts(self):
        token, stage_dir = self._stage()

        self.assertTrue(stage_dir.is_dir())
        self.assertTrue((stage_dir / "restore.zip").is_file())
        self.assertTrue((stage_dir / "report.json").is_file())
        state = json.loads(
            (stage_dir / dlms.RESTORE_STAGING_STATE_FILENAME).read_text(encoding="utf-8")
        )
        self.assertEqual(dlms.RESTORE_STAGING_MARKER, state["marker"])
        self.assertEqual(token, state["token"])
        self.assertIn(
            f'/settings/backup/restore/cancel/{token}',
            self.last_stage_response.get_data(as_text=True),
        )
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def test_explicit_cancel_removes_only_its_stage_without_live_mutation(self):
        token, stage_dir = self._stage()
        other_token, other_stage = self._stage()

        response = self.client.post(
            f"/settings/backup/restore/cancel/{token}",
            headers=csrf_headers(self.client, "/settings/backup"),
            follow_redirects=False,
        )

        self.assertEqual(302, response.status_code)
        self.assertEqual("/settings/backup?restore_cancelled=1", response.headers["Location"])
        self.assertFalse(stage_dir.exists())
        self.assertTrue(other_stage.is_dir())
        self.assertNotEqual(token, other_token)
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def test_cancel_rejects_forged_tokens_and_is_idempotent_for_missing_stage(self):
        forged_token = "f" * 32
        forged_stage = Path(dlms.BACKUP_RESTORE_STAGING_FOLDER) / forged_token
        forged_stage.mkdir()
        sentinel = forged_stage / "not-dlms-stage.txt"
        sentinel.write_text("preserve", encoding="utf-8")

        forged = self.client.post(
            f"/settings/backup/restore/cancel/{forged_token}",
            headers=csrf_headers(self.client, "/settings/backup"),
        )
        malformed = self.client.post(
            "/settings/backup/restore/cancel/not-a-token",
            headers=csrf_headers(self.client, "/settings/backup"),
        )
        traversal = self.client.post(
            "/settings/backup/restore/cancel/%2e%2e",
            headers=csrf_headers(self.client, "/settings/backup"),
        )
        missing_token = "e" * 32
        first_missing = self.client.post(
            f"/settings/backup/restore/cancel/{missing_token}",
            headers=csrf_headers(self.client, "/settings/backup"),
            follow_redirects=False,
        )
        second_missing = self.client.post(
            f"/settings/backup/restore/cancel/{missing_token}",
            headers=csrf_headers(self.client, "/settings/backup"),
            follow_redirects=False,
        )

        self.assertEqual(404, forged.status_code)
        self.assertEqual(400, malformed.status_code)
        self.assertIn(traversal.status_code, {400, 404})
        self.assertTrue(sentinel.is_file())
        self.assertEqual(302, first_missing.status_code)
        self.assertEqual(302, second_missing.status_code)
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def test_cancel_route_is_csrf_protected(self):
        token, stage_dir = self._stage()

        rejected = self.client.post(f"/settings/backup/restore/cancel/{token}")

        self.assertEqual(400, rejected.status_code)
        self.assertTrue(stage_dir.is_dir())

    def test_stale_cleanup_removes_only_old_validated_stages(self):
        old_token, old_stage = self._stage()
        recent_token, recent_stage = self._stage()
        unrelated_directory = Path(dlms.BACKUP_RESTORE_STAGING_FOLDER) / "manual-note"
        unrelated_directory.mkdir()
        unrelated_file = unrelated_directory / "keep.txt"
        unrelated_file.write_text("keep", encoding="utf-8")
        forged_stage = Path(dlms.BACKUP_RESTORE_STAGING_FOLDER) / ("d" * 32)
        forged_stage.mkdir()
        forged_file = forged_stage / "keep.txt"
        forged_file.write_text("keep", encoding="utf-8")
        old_time = time.time() - dlms.RESTORE_STAGING_STALE_SECONDS - 1
        os.utime(old_stage, (old_time, old_time))

        report = dlms._cleanup_stale_restore_staging()

        self.assertEqual(1, report["removed"])
        self.assertFalse(old_stage.exists())
        self.assertTrue(recent_stage.is_dir())
        self.assertTrue(unrelated_file.is_file())
        self.assertTrue(forged_file.is_file())
        self.assertNotEqual(old_token, recent_token)

    def test_stale_cleanup_preserves_stage_while_restore_recovery_state_exists(self):
        _token, stage_dir = self._stage()
        old_time = time.time() - dlms.RESTORE_STAGING_STALE_SECONDS - 1
        os.utime(stage_dir, (old_time, old_time))
        recovery_root = Path(dlms._restore_operation_root())
        recovery_root.mkdir()
        (recovery_root / ("restore_" + "a" * 32 + ".json")).write_text(
            "{}", encoding="utf-8"
        )

        report = dlms._cleanup_stale_restore_staging()

        self.assertEqual(1, report["recovery"])
        self.assertTrue(stage_dir.is_dir())

    def test_stale_cleanup_failure_is_best_effort_and_preserves_stage(self):
        token, stage_dir = self._stage()
        old_time = time.time() - dlms.RESTORE_STAGING_STALE_SECONDS - 1
        os.utime(stage_dir, (old_time, old_time))

        with mock.patch.object(
            dlms,
            "_cancel_validated_restore_stage",
            side_effect=OSError("simulated cleanup failure"),
        ):
            report = dlms._cleanup_stale_restore_staging()

        self.assertEqual(1, report["failed"])
        self.assertEqual(0, report["removed"])
        self.assertTrue(stage_dir.is_dir())
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def test_successful_restore_still_cleans_its_staging_directory(self):
        token, stage_dir = self._stage()
        transient_upload = Path(dlms.UPLOAD_FOLDER) / "in-progress.txt"
        transient_upload.write_text("temporary", encoding="utf-8")
        secret = self.live / ".secret_key"
        secret.write_bytes(b"local secret")

        response = self.client.post(
            f"/settings/backup/restore/confirm/{token}",
            headers=csrf_headers(self.client, "/settings/backup"),
        )

        self.assertEqual(200, response.status_code)
        self.assertFalse(stage_dir.exists())
        self.assertFalse(self.live_sentinel.exists())
        self.assertTrue(Path(dlms.DATA_FOLDER).is_dir())
        self.assertEqual("temporary", transient_upload.read_text(encoding="utf-8"))
        self.assertEqual(b"local secret", secret.read_bytes())
        self.assertIsNotNone(dlms._read_data_root_marker(str(self.live)))
        backups = sorted(Path(dlms.BACKUP_FOLDER).glob("*.zip"))
        replay = self._confirm(token)
        self.assertEqual(410, replay.status_code)
        self.assertIn(b"This request did not start another restore", replay.data)
        self.assertEqual(backups, sorted(Path(dlms.BACKUP_FOLDER).glob("*.zip")))

    def _confirm(self, token):
        return self.client.post(f"/settings/backup/restore/confirm/{token}",
                                headers=csrf_headers(self.client, "/settings/backup"))

    def test_expired_and_canceled_confirmation_are_not_unknown_failures(self):
        expired, expired_stage = self._stage()
        old = time.time() - dlms.RESTORE_STAGING_STALE_SECONDS - 1
        os.utime(expired_stage, (old, old))
        self.assertEqual(1, dlms._cleanup_stale_restore_staging()["removed"])
        canceled, _stage = self._stage()
        self.client.post(f"/settings/backup/restore/cancel/{canceled}",
                         headers=csrf_headers(self.client, "/settings/backup"))
        for token in (expired, canceled):
            response = self._confirm(token)
            self.assertEqual(410, response.status_code)
            self.assertIn(b"Prepare a new restore", response.data)
        self.assertFalse(list(Path(dlms.BACKUP_FOLDER).glob("*.zip")))
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def test_stage_setup_disk_full_is_actionable_without_writing_live_data(self):
        archive = self._archive()
        for owner, name in ((dlms._backup_service, "create_backup_restore_stage"),
                            (dlms, "_stage_dlms_backup")):
            with self.subTest(step=name), archive.open("rb") as upload, mock.patch.object(
                owner, name, side_effect=OSError(errno.ENOSPC, "private diagnostic")
            ):
                response = self.client.post("/settings/backup/restore/stage",
                    data={"backup_file": (upload, "backup.zip")},
                    headers=csrf_headers(self.client, "/settings/backup"))
                self.assertEqual(409, response.status_code)
                self.assertIn(b"not enough disk space", response.data)
                self.assertIn(b"No DLMS data was changed", response.data)
                self.assertNotIn(b"private diagnostic", response.data)
        self.assertEqual([], list(Path(dlms.BACKUP_RESTORE_STAGING_FOLDER).iterdir()))
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))

    def _assert_initial_restore_state(self):
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text())
        self.assertEqual("Original Live", json.loads(Path(dlms.PORTAL_CONFIG).read_text())["title"])
        with sqlite3.connect(dlms.DB_PATH) as db:
            self.assertEqual([("ok",)], db.execute("PRAGMA integrity_check").fetchall())
            self.assertEqual([], db.execute("SELECT title FROM quizzes").fetchall())
        backups = sorted(Path(dlms.BACKUP_FOLDER).glob("*.zip"))
        self.assertTrue(backups)
        for backup in backups:
            with zipfile.ZipFile(backup) as archive:
                self.assertIsNone(archive.testzip())
        return backups

    def _restart_synthetic_profile(self, *, succeeds):
        env = dict(os.environ, QUIZAPP_DATA_DIR=str(self.live))
        env.pop("DLMS_TEST_DATA_ROOT", None)
        restarted = subprocess.run(
            [sys.executable, "-B", "-c", "import app; print('STARTED')"],
            cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True,
            text=True, timeout=30,
        )
        if succeeds:
            self.assertEqual(0, restarted.returncode, restarted.stdout + restarted.stderr)
            self.assertIn("STARTED", restarted.stdout)
        else:
            self.assertNotEqual(0, restarted.returncode)
            self.assertIn("recovery needs inspection", restarted.stdout + restarted.stderr)

    def test_handled_initial_write_and_replace_failure_do_not_lock_out_restart(self):
        real_dump = json.dump
        real_load = json.load
        real_fsync = os.fsync
        real_replace = os.replace
        journal_root = Path(dlms._restore_operation_root())

        def dump_partial(value, handle, *args, **kwargs):
            if isinstance(value, dict) and value.get("state") == "safety_backup_created":
                handle.write('{"partial":')
                handle.flush()
                raise OSError(errno.ENOSPC, "private partial write diagnostic")
            return real_dump(value, handle, *args, **kwargs)

        def fail_replace(source, target, *args, **kwargs):
            if Path(target).parent == journal_root:
                self.assertEqual("safety_backup_created", json.loads(Path(source).read_text())["state"])
                raise OSError(errno.ENOSPC, "private replace diagnostic")
            return real_replace(source, target, *args, **kwargs)

        def fail_file_sync(fd):
            # Target only the freshly created journal file, not unrelated backup writes.
            for entry in journal_root.glob("restore_*.json.tmp"):
                if os.path.samestat(os.fstat(fd), entry.stat()):
                    raise OSError(errno.ENOSPC, "private journal sync diagnostic")
            return real_fsync(fd)

        def fail_readback(handle, *args, **kwargs):
            name = getattr(handle, "name", None)
            if isinstance(name, str) and Path(name).parent == journal_root:
                raise OSError(errno.ENOSPC, "private journal readback diagnostic")
            return real_load(handle, *args, **kwargs)

        for owner, name, failure in (
            (json, "dump", dump_partial), (os, "fsync", fail_file_sync),
            (json, "load", fail_readback), (os, "replace", fail_replace),
        ):
            with self.subTest(step=name):
                token, stage = self._stage()
                with mock.patch.object(owner, name, side_effect=failure), mock.patch.object(
                    dlms, "_apply_restored_data",
                ) as apply:
                    response = self._confirm(token)
                apply.assert_not_called()
                self.assertEqual(409, response.status_code)
                self.assertIn(b"stopped before changing live data", response.data)
                self.assertNotIn(b"recovery needs attention", response.data)
                self.assertNotIn(b"private ", response.data)
                self.assertFalse(stage.exists())
                self.assertEqual([], list(journal_root.iterdir()))
                self.assertEqual(410, self._confirm(token).status_code)
                backups = self._assert_initial_restore_state()
                self._restart_synthetic_profile(succeeds=True)
                self.assertEqual(backups, self._assert_initial_restore_state())

    def test_initial_failure_preserves_unproven_replacement_and_staging(self):
        token, stage = self._stage()
        journal_root = Path(dlms._restore_operation_root())
        real_replace = os.replace
        replacement = self.root / "replacement"
        replacement.write_text("unrelated synthetic contents")
        def fail_replace(source, target, *args, **kwargs):
            if Path(target).parent == journal_root:
                real_replace(replacement, source)
                raise OSError(errno.EIO, "private replace diagnostic")
            return real_replace(source, target, *args, **kwargs)
        with mock.patch.object(os, "replace", side_effect=fail_replace), mock.patch.object(
            dlms, "_apply_restored_data",
        ) as apply:
            response = self._confirm(token)
        apply.assert_not_called()
        self.assertEqual(409, response.status_code)
        self.assertIn(b"Restore recovery needs attention", response.data)
        temp, = journal_root.iterdir()
        self.assertEqual("unrelated synthetic contents", temp.read_text())
        self.assertTrue(stage.exists())
        self._assert_initial_restore_state()
        self._restart_synthetic_profile(succeeds=False)

    def test_initial_writer_refuses_existing_unowned_temporary_entry(self):
        root = self.root / "collision"
        root.mkdir()
        canonical = root / ("restore_" + "a" * 32 + ".json")
        temp = Path(str(canonical) + ".tmp")
        temp.write_text("unrelated prior evidence")
        with self.assertRaises(FileExistsError):
            dlms._restore_service.write_restore_operation_journal(
                str(canonical), {"state": "safety_backup_created"},
                fsync_directory=lambda _path: None, initial=True,
            )
        self.assertEqual("unrelated prior evidence", temp.read_text())
        self.assertFalse(canonical.exists())

    def test_initial_failure_preserves_symlink_hardlink_changed_mode_unknown_and_cleanup_denied(self):
        # The writer is exercised directly inside a private operation directory.
        # These injected changes must never make an unknown entry eligible for removal.
        service = dlms._restore_service
        real_replace = os.replace
        real_unlink = os.unlink
        scenarios = ["symlink", "hardlink", "mode", "unknown", "unlink_denied"]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                root = self.root / scenario
                root.mkdir()
                canonical = root / ("restore_" + "a" * 32 + ".json")
                target = self.root / (scenario + "-sentinel")
                target.write_text("preserve")
                temp = Path(str(canonical) + ".tmp")
                if scenario == "symlink":
                    # Windows may not grant link-creation privileges; don't alter settings.
                    probe = self.root / "symlink-probe"
                    try:
                        probe.symlink_to(target)
                    except OSError:
                        continue
                    probe.unlink()
                elif scenario == "hardlink":
                    probe = self.root / "hardlink-probe"
                    try:
                        os.link(target, probe)
                    except OSError:
                        continue
                    probe.unlink()
                def fail_replace(source, destination):
                    self.assertEqual(canonical, Path(destination))
                    if scenario == "symlink":
                        Path(source).unlink()
                        Path(source).symlink_to(target)
                    elif scenario == "hardlink":
                        os.link(source, root / "another-link")
                    elif scenario == "mode":
                        Path(source).chmod(0o400)
                    elif scenario == "unknown":
                        (root / "unknown").write_text("untouched")
                    raise OSError(errno.EIO, "synthetic initial replace failure")
                def deny_unlink(path, *args, **kwargs):
                    if scenario == "unlink_denied" and Path(path) == temp:
                        raise OSError(errno.EACCES, "synthetic cleanup denial")
                    return real_unlink(path, *args, **kwargs)
                with mock.patch.object(os, "replace", side_effect=fail_replace), mock.patch.object(
                    os, "unlink", side_effect=deny_unlink,
                ), self.assertRaises(service.RestoreFailure) as held:
                    service.write_restore_operation_journal(
                        str(canonical), {"state": "safety_backup_created"},
                        fsync_directory=lambda _path: None, initial=True,
                    )
                self.assertEqual("operation_pending", held.exception.outcome)
                self.assertFalse(canonical.exists())
                self.assertTrue(temp.exists())
                self.assertEqual("preserve", target.read_text())
                if scenario == "mode":
                    # Allow the test fixture to remove a read-only temp on Windows.
                    temp.chmod(0o600)

    def test_initial_failure_after_publication_keeps_canonical_and_staging(self):
        token, stage = self._stage()
        journal_root = Path(dlms._restore_operation_root())
        real_replace = os.replace
        def fail_after_replace(source, target, *args, **kwargs):
            result = real_replace(source, target, *args, **kwargs)
            if Path(target).parent == journal_root:
                raise OSError(errno.EIO, "private post-publication diagnostic")
            return result
        with mock.patch.object(os, "replace", side_effect=fail_after_replace), mock.patch.object(
            dlms, "_apply_restored_data",
        ) as apply:
            response = self._confirm(token)
        apply.assert_not_called()
        self.assertEqual(409, response.status_code)
        self.assertIn(b"Restore recovery needs attention", response.data)
        canonical, = journal_root.iterdir()
        self.assertEqual(".json", canonical.suffix)
        self.assertEqual("safety_backup_created", json.loads(canonical.read_text())["state"])
        self.assertTrue(stage.exists())
        self._assert_initial_restore_state()
        # The intact sealed pre-mutation record still follows normal startup recovery.
        self._restart_synthetic_profile(succeeds=True)
        self.assertFalse(canonical.exists())
        self.assertFalse(stage.exists())
        self._assert_initial_restore_state()

    def test_abrupt_initial_write_keeps_orphan_for_fail_closed_startup(self):
        class SimulatedCrash(BaseException):
            pass
        token, stage = self._stage()
        journal_root = Path(dlms._restore_operation_root())
        real_dump = json.dump
        def interrupted_dump(value, handle, *args, **kwargs):
            if isinstance(value, dict) and value.get("state") == "safety_backup_created":
                handle.write('{"partial":')
                handle.flush()
                raise SimulatedCrash()
            return real_dump(value, handle, *args, **kwargs)
        with mock.patch.object(json, "dump", side_effect=interrupted_dump), mock.patch.object(
            dlms, "_apply_restored_data",
        ) as apply, self.assertRaises(SimulatedCrash):
            self._confirm(token)
        apply.assert_not_called()
        temp, = journal_root.iterdir()
        self.assertEqual('{"partial":', temp.read_text())
        self.assertTrue(stage.exists())
        self._assert_initial_restore_state()
        self._restart_synthetic_profile(succeeds=False)

    def test_disk_full_after_apply_rolls_back_once_and_keeps_safety(self):
        token, stage = self._stage()
        apply = dlms._apply_restored_data
        calls = []

        def apply_then_fail_once(data):
            apply(data)
            calls.append(data)
            if len(calls) == 1:
                raise OSError(errno.ENOSPC, "private diagnostic")

        with mock.patch.object(dlms, "_apply_restored_data", side_effect=apply_then_fail_once):
            response = self._confirm(token)
        self.assertEqual(409, response.status_code)
        self.assertIn(b"verified rollback", response.data)
        self.assertNotIn(b"private diagnostic", response.data)
        self.assertEqual(2, len(calls))
        self.assertFalse(stage.exists())
        self.assertEqual(410, self._confirm(token).status_code)
        self.assertEqual(1, len(list(Path(dlms.BACKUP_FOLDER).glob("*.zip"))))
        self.assertEqual('{"state":"original"}', self.live_sentinel.read_text(encoding="utf-8"))
        self.assertEqual("Original Live", json.loads(Path(dlms.PORTAL_CONFIG).read_text())["title"])

    def test_repeat_confirm_does_not_touch_held_restore_after_unverified_rollback(self):
        token, stage = self._stage()
        apply = dlms._apply_restored_data

        def apply_then_fail(data):
            apply(data)
            raise OSError(errno.ENOSPC, "private diagnostic")

        with (
            mock.patch.object(dlms, "_apply_restored_data", side_effect=apply_then_fail),
            mock.patch.object(dlms, "_recover_one_restore_operation", side_effect=OSError("failed verification")),
        ):
            failed = self._confirm(token)
        self.assertEqual(409, failed.status_code)
        self.assertIn(b"Recovery is still required", failed.data)
        self.assertNotIn(b"verified rollback", failed.data)
        journal, = Path(dlms._restore_operation_root()).glob("restore_*.json")
        before = journal.read_bytes()
        staged = (stage / "restore.zip").read_bytes()
        backups = sorted(Path(dlms.BACKUP_FOLDER).glob("*.zip"))
        self.assertEqual(1, len(backups))
        with mock.patch.object(dlms, "_create_dlms_backup", wraps=dlms._create_dlms_backup) as backup:
            replay = self._confirm(token)
        self.assertEqual(409, replay.status_code)
        self.assertIn(b"still needs recovery or cleanup", replay.data)
        backup.assert_not_called()
        self.assertEqual(before, journal.read_bytes())
        self.assertEqual(staged, (stage / "restore.zip").read_bytes())
        self.assertEqual(backups, sorted(Path(dlms.BACKUP_FOLDER).glob("*.zip")))

    def test_publication_attention_is_sanitized_and_settings_does_not_reconcile(self):
        offline_root = Path(dlms._quiz_publication_staging_root())
        offline_root.mkdir()
        journal = offline_root / ("publication_" + "c" * 32 + ".json")
        journal.write_text("private malformed synthetic journal", encoding="utf-8")
        self.assertEqual(1, dlms.reconcile_quiz_publications()["unsafe"])
        with mock.patch.object(dlms, "reconcile_quiz_publications", side_effect=AssertionError("GET must not recover")):
            for endpoint in ("/settings/backup", "/library", "/settings/backup"):
                page = self.client.get(endpoint)
                self.assertEqual(200, page.status_code)
                self.assertIn(b"Quiz publication recovery needs attention", page.data)
                self.assertNotIn(journal.name.encode(), page.data)
                self.assertNotIn(b"private malformed", page.data)
        self.assertEqual("private malformed synthetic journal", journal.read_text(encoding="utf-8"))

    def test_post_commit_cleanup_failure_reports_success_and_defers_cleanup(self):
        token, stage_dir = self._stage()

        with mock.patch.object(
            dlms,
            "_finish_restore_operation_cleanup",
            side_effect=OSError("simulated cleanup failure"),
        ):
            response = self.client.post(
                f"/settings/backup/restore/confirm/{token}",
                headers=csrf_headers(self.client, "/settings/backup"),
            )

        self.assertEqual(200, response.status_code)
        self.assertIn(b"Restore complete", response.data)
        self.assertIn(b"Cleanup will finish automatically", response.data)
        self.assertFalse(self.live_sentinel.exists())
        self.assertTrue(stage_dir.exists())
        journals = list(Path(dlms._restore_operation_root()).glob("restore_*.json"))
        self.assertEqual(1, len(journals))
        journal = json.loads(journals[0].read_text(encoding="utf-8"))
        self.assertEqual("complete", journal["state"])

        recovery = dlms.reconcile_restore_operations()
        self.assertEqual(1, recovery["preserved"])
        self.assertFalse(stage_dir.exists())
        self.assertFalse(journals[0].exists())
        self.assertFalse(self.live_sentinel.exists())


if __name__ == "__main__":
    unittest.main()
