"""Characterization coverage for Backup & Restore settings views."""

import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from markupsafe import escape

from tests._isolation import ensure_test_data_isolation


ensure_test_data_isolation()
import app as dlms
from dlms.routes import maintenance as maintenance_routes
from tests.csrf_test_utils import csrf_headers


class BackupSettingsTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-backup-template-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.client = dlms.app.test_client()
        self.backup_folder = mock.patch.object(dlms, "BACKUP_FOLDER", str(self.backups))
        self.backup_folder.start()
        self.addCleanup(self.backup_folder.stop)

    @staticmethod
    def _assert_settings_shell(page):
        assert 'class="dashboard-shell"' in page
        assert 'id="dashboardSidebar"' in page
        assert 'class="dashboard-menu-button"' in page
        assert 'aria-controls="dashboardSidebar"' in page
        assert '<script src="/static/nav-normalize.js"></script>' in page

    def _post_stage(self, *, stage_result=None, stage_error=None, token="a" * 32):
        stage_dir = self.root / "restore-stage" / token

        def create_stage(path):
            Path(path).mkdir(parents=True)

        if stage_error is not None:
            stage_patch = mock.patch.object(
                dlms, "_stage_dlms_backup", side_effect=stage_error
            )
        else:
            stage_patch = mock.patch.object(
                dlms, "_stage_dlms_backup", return_value=stage_result
            )
        with mock.patch.object(dlms.secrets, "token_hex", return_value=token), \
             mock.patch.object(dlms, "_restore_staging_dir", return_value=str(stage_dir)), \
             mock.patch.object(
                 dlms._backup_service,
                 "create_backup_restore_stage",
                 side_effect=create_stage,
             ), \
             stage_patch:
            return self.client.post(
                "/settings/backup/restore/stage",
                data={"backup_file": (io.BytesIO(b"PK fake backup"), "backup.zip")},
                headers=csrf_headers(self.client, "/settings/backup"),
            )

    def test_get_renders_forms_recent_backups_banners_and_escaped_filenames(self):
        names = [
            'DLMS-backup-20260921-120000-pre-reset-image&name.zip',
            "DLMS-backup-20260921-110000-pre-restore.zip",
            "DLMS-backup-20260921-100000-rollback-safety.zip",
            "DLMS-backup-20260921-090000-semantic-safety.zip",
            "DLMS-backup-20260921-080000-manual.zip",
            "DLMS-backup-20260921-070000-sixth-is-hidden.zip",
        ]
        for index, name in enumerate(names):
            path = self.backups / name
            path.write_bytes(b"x" * (index + 1))
            timestamp = 1_700_000_000 - index
            os.utime(path, (timestamp, timestamp))

        with mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            response = self.client.get(
                "/settings/backup?restore_error=not-zip&restore_cancelled=1"
            )
        page = response.get_data(as_text=True)

        self.assertEqual(200, response.status_code)
        render_template.assert_called_once()
        self.assertEqual(("settings/backup.html",), render_template.call_args.args)
        self.assertIn("recent_backups", render_template.call_args.kwargs)
        self._assert_settings_shell(page)
        self.assertIn("SETTINGS / BACKUP &amp; RESTORE", page)
        self.assertIn(
            '<form method="POST" action="/settings/backup/create">', page
        )
        self.assertIn(
            '<form method="POST" action="/settings/backup/restore/stage" enctype="multipart/form-data">',
            page,
        )
        self.assertIn(
            '<input id="backupFile" class="settings-file-input" type="file" name="backup_file" accept=".zip,application/zip" required>',
            page,
        )
        self.assertIn("Restore file not accepted", page)
        self.assertIn("Restore cancelled", page)
        self.assertIn('class="settings-critical-panel" role="alert"', page)
        self.assertIn(
            'class="settings-warning-panel" role="status" aria-live="polite"',
            page,
        )
        self.assertIn(
            '<div class="settings-warning-panel"><strong>Restore is deliberately cautious.',
            page,
        )
        self.assertIn("No DLMS data was changed.", page)
        self.assertIn(str(escape(names[0])), page)
        self.assertNotIn(names[0], page)
        inventory = render_template.call_args.kwargs["recent_backups"]
        self.assertEqual(names[:5], [item["name"] for item in inventory])
        self.assertEqual(
            ["Pre-reset Image&amp;name", "Pre-restore", "Rollback Safety", "Semantic Safety", "Manual"],
            [str(escape(item["label"])) for item in inventory],
        )
        self.assertRegex(inventory[0]["created_iso"], r"^2023-11-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual("1 B", inventory[0]["size"])
        self.assertIn('<table class="backup-inventory-table">', page)
        self.assertIn('<caption>Up to five newest ZIPs in the DLMS data folder, including manual exports and automatic safety backups.</caption>', page)
        self.assertIn('<th scope="col">Backup</th>', page)
        self.assertIn('<th scope="row">', page)
        self.assertIn('<time datetime="', page)
        self.assertIn('aria-hidden="true">Size</span>', page)
        for name in names[1:5]:
            self.assertIn(name, page)
        self.assertNotIn(names[5], page)
        self.assertIn("/settings/reset-remove", page)

        plain = self.client.get("/settings/backup").get_data(as_text=True)
        self.assertNotIn("Restore file not accepted", plain)
        self.assertNotIn("Restore cancelled", plain)

    def test_empty_backup_inventory_has_read_only_empty_state(self):
        page = self.client.get("/settings/backup").get_data(as_text=True)
        self.assertIn("Recent backups kept where DLMS runs", page)
        self.assertIn("No backups are currently stored", page)
        self.assertNotIn('class="backup-inventory-table"', page)
        self.assertNotIn("Delete backup", page)

    def test_backup_download_discloses_privacy_and_server_copy_before_action(self):
        page = self.client.get("/settings/backup").get_data(as_text=True)
        action = page.index('<form method="POST" action="/settings/backup/create">')
        for phrase in (
            "This ZIP is not encrypted.", "Keep it private.",
            "other files in the DLMS data folder",
            "DLMS also keeps a copy on the computer running DLMS.",
            "that copy stays on the server",
        ):
            self.assertLess(page.index(phrase), action)

    def test_backup_attachment_is_private_on_both_routes(self):
        path = self.backups / "private-archive.zip"
        contents = b"synthetic download contents"
        path.write_bytes(contents)
        for endpoint in ("/settings/backup/create", "/settings/data/backup/create"):
            with self.subTest(endpoint=endpoint), mock.patch.object(
                dlms, "_create_dlms_backup", return_value=(str(path), {})
            ):
                response = self.client.post(endpoint, headers=csrf_headers(self.client))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                self.assertIn("attachment;", response.headers["Content-Disposition"])
                self.assertEqual(response.get_data(), contents)
                response.close()

    def test_long_backup_name_remains_visible_and_escaped(self):
        name = "DLMS-backup-20260921-120000-pre-reset-" + "very-long-label-" * 8 + "&'name'.zip"
        (self.backups / name).write_bytes(b"backup")
        page = self.client.get("/settings/backup").get_data(as_text=True)
        escaped = str(escape(name))
        self.assertGreaterEqual(page.count(escaped), 2)  # visible text and optional title
        self.assertNotIn(name, page)
        self.assertIn("overflow-wrap", (Path(dlms.__file__).parent / "static" / "storage-health.css").read_text())

    def test_backup_view_escapes_hostile_inventory_metadata_without_invalid_disk_names(self):
        # Exercise literal HTML/quote escaping without trying to create a name
        # forbidden by Windows. Real inventory/ordering remains tested above.
        name = 'DLMS-backup-20260921-120000-pre-reset-<img onerror="attack">.zip'
        label = dlms._backup_service.backup_display_label(name)
        self.assertEqual(label, 'Pre-reset <img Onerror="attack">')
        inventory = [{"name": name, "label": label, "size": "1 B",
                      "created": "Nov 14, 2023 04:13 PM", "created_iso": "2023-11-14T16:13:20-06:00"}]
        with mock.patch.object(dlms, '_settings_recent_backups', return_value=inventory):
            response = self.client.get('/settings/backup')
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn(str(escape(name)), page)
        self.assertIn(str(escape(label)), page)
        self.assertNotIn(name, page)
        self.assertNotIn(label, page)

    def test_backup_download_success_and_failure_view_keep_existing_contracts(self):
        archive = self.backups / "DLMS-backup.zip"
        archive.write_bytes(b"portable backup")
        with mock.patch.object(
            dlms, "_create_dlms_backup", return_value=(str(archive), {})
        ):
            success = self.client.post(
                "/settings/backup/create",
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        try:
            self.assertEqual(200, success.status_code)
            self.assertEqual(b"portable backup", success.data)
            self.assertIn("attachment", success.headers["Content-Disposition"])
            self.assertIn("DLMS-backup.zip", success.headers["Content-Disposition"])
        finally:
            success.close()

        with mock.patch.object(
            dlms, "_create_dlms_backup", side_effect=OSError("private path detail")
        ), mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            failure = self.client.post(
                "/settings/backup/create",
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        page = failure.get_data(as_text=True)
        self.assertEqual(500, failure.status_code)
        self.assertEqual(
            mock.call(
                "settings/backup-failed.html",
                error="DLMS could not create the backup. Check available disk space and data-folder access, then retry. Keep any existing backups.",
            ),
            render_template.call_args,
        )
        self._assert_settings_shell(page)
        self.assertIn("Backup failed", page)
        self.assertIn('class="settings-critical-panel" role="alert"', page)
        self.assertIn("DLMS did not modify your existing data.", page)
        self.assertIn(
            "DLMS could not create the backup. Check available disk space and data-folder access, then retry. Keep any existing backups.",
            page,
        )
        self.assertNotIn("private path detail", page)
        self.assertIn("location.href='/settings/backup'", page)

    def test_stage_redirects_and_validation_failure_message_are_unchanged(self):
        no_file = self.client.post(
            "/settings/backup/restore/stage",
            headers=csrf_headers(self.client, "/settings/backup"),
        )
        wrong_type = self.client.post(
            "/settings/backup/restore/stage",
            data={"backup_file": (io.BytesIO(b"text"), "backup.txt")},
            headers=csrf_headers(self.client, "/settings/backup"),
        )
        self.assertEqual(302, no_file.status_code)
        self.assertEqual(
            "/settings/backup?restore_error=no-file", no_file.headers["Location"]
        )
        self.assertEqual(302, wrong_type.status_code)
        self.assertEqual(
            "/settings/backup?restore_error=not-zip", wrong_type.headers["Location"]
        )

        with mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            failure = self._post_stage(
                stage_error=ValueError("private archive detail")
            )
        page = failure.get_data(as_text=True)
        self.assertEqual(400, failure.status_code)
        self.assertEqual(
            mock.call(
                "settings/restore-validation-failed.html",
                error="The backup failed validation and was not accepted. Select an intact DLMS backup ZIP or copy it again from its original location.",
            ),
            render_template.call_args,
        )
        self._assert_settings_shell(page)
        self.assertIn("Backup rejected", page)
        self.assertIn('class="settings-critical-panel" role="alert"', page)
        self.assertIn("No DLMS data was changed.", page)
        self.assertIn(
            "The backup failed validation and was not accepted. Select an intact DLMS backup ZIP or copy it again from its original location.",
            page,
        )
        self.assertNotIn("private archive detail", page)
        self.assertIn("location.href='/settings/backup'", page)

    def test_restore_confirmation_preserves_metadata_forms_summary_and_warning(self):
        attack = '<img src=x onerror="attack"> & \'quoted\''
        manifest = {
            "created_at": f"Created {attack}",
            "dlms_version": f"Version {attack}",
            "summary": {
                "quizzes": f"7 {attack}",
                "attempts": 8,
                "content_packs": 9,
                "pdf_question_banks": 10,
                "pdf_terminology_banks": 11,
            },
        }
        report = {
            "manifest": manifest,
            "file_count": f"12 {attack}",
            "uncompressed_bytes": 1572864,
        }
        semantic = {"portal_config": {"status": "normalized"}}
        token = "b" * 32

        with mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            response = self._post_stage(stage_result=(report, semantic), token=token)
        page = response.get_data(as_text=True)

        self.assertEqual(200, response.status_code)
        self.assertEqual(
            mock.call(
                "settings/restore-confirm.html",
                manifest=manifest,
                report=report,
                semantic_validation=semantic,
                summary=manifest["summary"],
                token=token,
            ),
            render_template.call_args,
        )
        self._assert_settings_shell(page)
        self.assertIn("Review backup before restore", page)
        self.assertIn("Nothing has been restored yet.", page)
        self.assertIn(f"Created {escape(attack)}", page)
        self.assertIn(f"Version {escape(attack)}", page)
        self.assertIn(f"12 {escape(attack)}", page)
        self.assertIn(f"7 {escape(attack)} quizzes", page)
        self.assertNotIn(attack, page)
        self.assertIn("Uncompressed data:</strong> 1.5 MB", page)
        self.assertIn(
            "7 &lt;img src=x onerror=&#34;attack&#34;&gt; &amp; &#39;quoted&#39; quizzes · 8 attempts · 9 Content Packs · 10 question banks · 11 terminology banks",
            page,
        )
        self.assertIn("Custom AI URL will be cleared", page)
        self.assertIn("Automatic safety backup", page)
        self.assertEqual(
            2,
            page.count(
                f'<form method="POST" action="/settings/backup/restore/cancel/{token}">'
            ),
        )
        self.assertIn(
            f'<form method="POST" action="/settings/backup/restore/confirm/{token}">',
            page,
        )
        self.assertNotIn('type="hidden"', page)

        report["manifest"] = dict(manifest, summary={})
        without_warning = self._post_stage(
            stage_result=(report, {"portal_config": {"status": "valid"}}),
            token="c" * 32,
        ).get_data(as_text=True)
        self.assertNotIn("Custom AI URL will be cleared", without_warning)
        self.assertIn("0 quizzes · 0 attempts · 0 Content Packs", without_warning)

    def test_restore_complete_escapes_safety_name_and_conditions_cleanup_message(self):
        safety_name = '<safety onmouseover="attack">-&-\'.zip'
        with mock.patch.object(
            dlms,
            "_complete_staged_restore",
            return_value={
                "safety_path": str(self.root / safety_name),
                "cleanup_pending": True,
            },
        ), mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            response = self.client.post(
                "/settings/backup/restore/confirm/" + "d" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        page = response.get_data(as_text=True)
        self.assertEqual(200, response.status_code)
        self.assertEqual(
            mock.call(
                "settings/restore-complete.html",
                safety_name=safety_name,
                cleanup_pending=True,
            ),
            render_template.call_args,
        )
        self._assert_settings_shell(page)
        self.assertIn("Restore complete", page)
        self.assertIn(str(escape(safety_name)), page)
        self.assertNotIn(safety_name, page)
        self.assertIn("Pre-restore safety backup preserved", page)
        self.assertIn("Cleanup will finish automatically", page)
        self.assertIn("location.href='/'", page)
        self.assertIn("location.href='/settings/backup'", page)

        with mock.patch.object(
            dlms,
            "_complete_staged_restore",
            return_value={"safety_path": "/tmp/safety.zip", "cleanup_pending": False},
        ):
            without_cleanup = self.client.post(
                "/settings/backup/restore/confirm/" + "e" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            ).get_data(as_text=True)
        self.assertNotIn("Cleanup will finish automatically", without_cleanup)

    def test_restore_failure_escapes_public_errors_and_hides_internal_errors(self):
        public_error = 'Restore rejected <script>attack()</script> & "quoted"'
        with mock.patch.object(
            dlms,
            "_complete_staged_restore",
            side_effect=dlms.RestoreFutureSchemaError(public_error),
        ), mock.patch.object(
            maintenance_routes,
            "render_template",
            wraps=maintenance_routes.render_template,
        ) as render_template:
            public = self.client.post(
                "/settings/backup/restore/confirm/" + "f" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        public_page = public.get_data(as_text=True)
        self.assertEqual(400, public.status_code)
        self.assertEqual(
            mock.call("settings/restore-failed.html", error=dlms._settings_restore_error(dlms.RestoreFutureSchemaError(public_error))[0]),
            render_template.call_args,
        )
        self._assert_settings_shell(public_page)
        self.assertIn("Restore failed", public_page)
        self.assertIn('class="settings-critical-panel" role="alert"', public_page)
        self.assertIn("requires a newer DLMS version", public_page)
        self.assertNotIn(public_error, public_page)
        self.assertIn(
            "Keep any existing safety backups and recovery files.",
            public_page,
        )

        ownership_error = dlms.DataRootOwnershipError(
            'DLMS data root "/tmp/<unsafe>&" is not verified'
        )
        with mock.patch.object(
            dlms, "_complete_staged_restore", side_effect=ownership_error
        ):
            ownership = self.client.post(
                "/settings/backup/restore/confirm/" + "0" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        ownership_page = ownership.get_data(as_text=True)
        self.assertEqual(409, ownership.status_code)
        self.assertIn("could not verify its data-folder ownership", ownership_page)
        self.assertNotIn(str(ownership_error), ownership_page)

        with mock.patch.object(
            dlms,
            "_complete_staged_restore",
            side_effect=OSError("private database path and journal detail"),
        ):
            internal = self.client.post(
                "/settings/backup/restore/confirm/" + "1" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        internal_page = internal.get_data(as_text=True)
        self.assertEqual(500, internal.status_code)
        self.assertIn(
            "DLMS could not confirm the restore outcome.",
            internal_page,
        )
        self.assertNotIn("private database path and journal detail", internal_page)

    def test_legacy_backup_urls_and_cancel_redirect_remain_available(self):
        legacy_page = self.client.get("/settings/data")
        self.assertEqual(302, legacy_page.status_code)
        self.assertEqual("/settings/backup", legacy_page.headers["Location"])

        with mock.patch.object(
            dlms, "_cancel_validated_restore_stage", return_value="missing"
        ):
            cancelled = self.client.post(
                "/settings/backup/restore/cancel/" + "2" * 32,
                headers=csrf_headers(self.client, "/settings/backup"),
            )
        self.assertEqual(302, cancelled.status_code)
        self.assertEqual(
            "/settings/backup?restore_cancelled=1", cancelled.headers["Location"]
        )

    def test_all_backup_workflow_templates_exist_under_template_root(self):
        for name in (
            "backup.html",
            "backup-failed.html",
            "restore-validation-failed.html",
            "restore-confirm.html",
            "restore-complete.html",
            "restore-failed.html",
        ):
            with self.subTest(name=name):
                self.assertTrue((Path(dlms.TEMPLATE_ROOT) / "settings" / name).is_file())


if __name__ == "__main__":
    unittest.main()
