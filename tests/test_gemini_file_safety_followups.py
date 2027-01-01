"""Synthetic regressions for separately verified combined-candidate audit findings."""
from contextlib import ExitStack, closing
import io
import json
from pathlib import Path
import unittest
from unittest import mock
import os

from tests import test_study_edit_crash_recovery as crash
from tests import test_hotspot_preservation as hotspot
from tests import test_external_ai_review as external
from dlms.services import study_edit_recovery as recovery
from dlms.routes import pdf_import
from dlms.rendering import quiz_artifacts

app = crash.app


class AuditFileSafetyTests(unittest.TestCase):
    def fixture(self, cls):
        fixture = cls()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    @unittest.skipUnless(hasattr(os, "fork"), "process termination tests use fork")
    def test_alias_root_edit_recovery_and_legacy_preview(self):
        t = self.fixture(crash.StudyEditCrashRecoveryTests)
        request = t.prepared()
        root = Path(app.APP_DATA_DIR).resolve()
        alias = root.with_name(root.name + "-parent-alias")
        alias.symlink_to(root.parent, target_is_directory=True)
        self.addCleanup(alias.unlink)
        # Existing identity-repair source remains eligible through the same
        # configured alias; it must not become unverified solely due to /var alias.
        legacy, _ = t.publish("Legacy alias source", kind="source")
        with closing(app.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET question_uid=NULL,canonical_question_uid=NULL WHERE quiz_id=?", (legacy,))
        t.client.get("/api/maintenance/legacy-question-identities/preview")
        with ExitStack() as stack:
            for name in ("APP_DATA_DIR","DB_PATH","DATA_FOLDER","QUIZ_FOLDER","CONFIG_FOLDER","QUIZ_REGISTRY","PORTAL_CONFIG","QUIZ_ASSET_FOLDER","LOGO_FOLDER","BACKUP_FOLDER"):
                old = Path(getattr(app, name))
                stack.enter_context(mock.patch.object(app, name, str(alias / root.name / old.relative_to(root))))
            t.kill_edit("before-commit", request)
            self.assertEqual(app.reconcile_quiz_publications()["rolled_back"], 1)
            self.assertEqual(t.edit(**request).status_code, 200)
            preview = t.client.get("/api/maintenance/legacy-question-identities/preview")
            self.assertEqual(preview.status_code, 200, preview.json)
            self.assertEqual(preview.json["eligible_questions"], 1)
        rooted = root / "data" / "synthetic-link"
        rooted.symlink_to(root / "results.db")
        with self.assertRaises(recovery.RecoveryRequired):
            recovery.safe_path(alias / root.name, alias / root.name / "data/synthetic-link")
        root_alias = root.with_name(root.name + "-root-link")
        root_alias.symlink_to(root, target_is_directory=True)
        self.addCleanup(root_alias.unlink)
        with self.assertRaises(recovery.RecoveryRequired):
            recovery.safe_path(root_alias, root_alias / "results.db")

    def test_legacy_external_ai_mode_preserves_exact_bytes_and_conflicts_refuse(self):
        t = self.fixture(external.ExternalAIReviewRouteTests)
        did, review, _ = t._stage(external._question(), external._question("Pick both neutral things?", mode="multiple", count=4, correct=(0,1)))
        self.assertEqual(t._post(did, review).status_code, 302)
        entry = app.load_registry()[0]
        path = Path(app.DATA_FOLDER, app._quiz_artifact_names(entry)[1])
        cards = json.loads(path.read_bytes())
        self.assertFalse(any("answer_mode" in c for c in cards))
        # Recreate the exact redundant modes used by earlier published files.
        for card in cards:
            card["answer_mode"] = "single" if len(card["correct"]) == 1 else "multiple"
        path.write_text(json.dumps(cards, indent=2))
        before = path.read_bytes()
        self.assertEqual(app._rebuild_registered_quiz_artifacts()["failed"], [])
        self.assertEqual(path.read_bytes(), before)
        cards[0]["answer_mode"] = "multiple"
        path.write_text(json.dumps(cards))
        conflict = path.read_bytes()
        self.assertEqual(app._rebuild_registered_quiz_artifacts()["failed"], [entry["id"]])
        self.assertEqual(path.read_bytes(), conflict)

    def test_upload_never_treats_text_as_path_and_logs_separate_requests(self):
        t = self.fixture(crash.fixture_module.StudyQuestionEditTests)
        # A harmless sentinel file we created inside this disposable fixture.
        source = Path(app.APP_DATA_DIR) / "private-test-quiz.txt"
        content = b"1. Unique synthetic file sentinel 8372?\nA. Alpha\nB. Beta\nCorrect Answer: A\n"
        source.write_bytes(content)
        count = len(app.load_registry())
        for raw, expected in ((str(source).encode(), 400), (content, 302)):
            response = t.client.post("/process", data={"file": (io.BytesIO(raw), "synthetic.txt"), "quiz_title":"Synthetic upload"}, headers=t.headers)
            self.assertEqual(response.status_code, expected)
        self.assertEqual(len(app.load_registry()), count + 1)
        logs = list(Path(app.DATA_FOLDER).glob("parse_log_*.txt"))
        self.assertEqual(len(logs), 2)
        data = [t.client.get("/data/" + p.name).data for p in logs]
        self.assertEqual(sum(b"Unique synthetic file sentinel 8372" in log for log in data), 1)

    def test_terminology_ambiguous_matching_fails_before_generation_and_mc_distinct(self):
        t = self.fixture(crash.fixture_module.StudyQuestionEditTests)
        bank_dir = Path(app.APP_DATA_DIR) / "terms"
        bank_dir.mkdir()
        bank = {"id":"synthetic-terms","title":"Synthetic terms","terms":[
            {"number":i,"term":term,"definition":definition,"active":True}
            for i,(term,definition) in enumerate((("Alpha","Definition A"),("Alpha","Definition B"),("Beta","Definition C"),("Gamma","Definition D"),("Delta","Definition E")), 1)
        ]}
        with mock.patch.object(app, "PDF_TERMINOLOGY_BANK_FOLDER", str(bank_dir)):
            app._save_pdf_terminology_bank(bank)
            count = len(app.load_registry())
            response = t.client.post("/pdf-import/terms/synthetic-terms/generate", data={
                "quiz_title":"Duplicate matching", "practice_type":"matching", "selection_mode":"random", "term_count":"5",
            }, headers=t.headers, follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"Review the bank or select distinct terms", response.data)
            self.assertEqual(len(app.load_registry()), count)
            self.assertEqual(app._load_pdf_terminology_bank("synthetic-terms").get("used_term_numbers"), None)
            questions, _ = pdf_import._pdf_terms_mc_questions(bank, bank["terms"][:1], "definition_to_term")
            self.assertEqual(len({c["text"] for c in questions[0]["choices"]}), 4)
            with self.assertRaisesRegex(ValueError, "ambiguous prompts"):
                pdf_import._pdf_terms_mc_questions(bank, bank["terms"][:1], "term_to_definition")

    def test_html_recovery_notice_preserves_json_api_and_fence(self):
        t = self.fixture(crash.fixture_module.StudyQuestionEditTests)
        root = Path(app._quiz_publication_staging_root())
        root.mkdir(exist_ok=True)
        journal = root / ("study_edit_" + "a"*32 + ".json")
        journal.write_bytes(b"{bad")
        for path in ("/", "/settings/backup"):
            response = t.client.get(path, headers={"Accept":"text/html"})
            self.assertEqual(response.status_code, 503)
            self.assertIn(b"Study correction recovery needed", response.data)
            self.assertIn("text/html", response.content_type)
        api = t.client.get(f"/api/study/quiz/{t.quiz_id}", headers={"Accept":"text/html"})
        self.assertEqual(api.status_code, 503)
        self.assertTrue(api.is_json)
        self.assertEqual(journal.read_bytes(), b"{bad")

    def test_hotspot_title_timer_save_preserves_geometry_and_question_edit_refused(self):
        t = self.fixture(hotspot.HotspotPreservationTests)
        entry, path, payload = t.pack_quiz()
        raw = path.read_bytes()
        fields = {"quiz_title":"Renamed image quiz","exam_minutes":"37","action":"save"}
        with closing(app.get_db()) as conn:
            for row in conn.execute("SELECT * FROM questions WHERE quiz_id=?", (entry["id"],)):
                fields[f"question_{row['id']}"] = row["question_text"]
                fields[f"explanation_{row['id']}"] = row["explanation"] or ""
                fields[f"concepts_{row['id']}"] = ", ".join(app._question_concepts(conn.cursor(), row["id"]))
                for c in conn.execute("SELECT * FROM choices WHERE question_id=?", (row["id"],)):
                    fields[f"choice_{c['id']}"] = c["text"]
                    fields[f"label_{c['id']}"] = c["label"]
                    if c["is_correct"]:
                        fields[f"correct_{c['id']}"] = "on"
        route = f"/edit_quiz/{entry['id']}"
        self.assertEqual(t.client.post(route, data=fields, headers=t.headers).status_code, 302)
        updated = next(e for e in app.load_registry() if e["id"] == entry["id"])
        self.assertEqual((updated["title"], updated["exam_minutes"]), ("Renamed image quiz", 37))
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(app._rebuild_registered_quiz_artifacts()["failed"], [])
        self.assertEqual(path.read_bytes(), raw)
        records = t.database()
        fields[next(k for k in fields if k.startswith("question_"))] = "Unsupported question edit"
        response = t.client.post(route, data=fields, headers=t.headers, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"spatial questions cannot be changed", response.data)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(t.database(), records)
        self.assertEqual(t.client.get("/quizzes/" + entry["html"]).status_code, 200)
