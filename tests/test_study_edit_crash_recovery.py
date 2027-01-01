"""Real process termination around the inline-edit transaction (Linux/macOS).
All data belongs to disposable fixtures; no application server or user data.
"""
from contextlib import closing
import json
import os
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest import mock

from tests import test_study_question_edit as fixture_module
fixture = fixture_module.StudyQuestionEditTests
baseline = fixture_module.baseline
from dlms.services import study_edit_recovery as recovery

app = baseline.dlms


@unittest.skipUnless(hasattr(os, "fork"), "real process-death fixture uses fork")
class StudyEditCrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.__dict__.pop("payload", None)
        fixture_module.StudyQuestionEditTests.setUp(self)
    choice = staticmethod(fixture.choice)
    matching = staticmethod(fixture.matching)
    publish = fixture.publish
    fingerprint = fixture.fingerprint
    payload = fixture.payload
    save = fixture.save
    facts = fixture.facts
    finish = fixture.finish
    edit = fixture.edit

    def prepared(self):
        # Two items prove subsequent answers continue with the original review.
        self.quiz_id, self.html = self.publish(kind=None, questions=[
            self.choice(), self.choice() | {"number":2, "question":"Independent second item"}])
        self.claim_data |= {"quizId":self.quiz_id, "sessionId":"session-one-new", "fingerprint":self.fingerprint(self.quiz_id)}
        response = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.session = response.json["session"]
        original = self.payload
        self.payload = lambda *args, **kwargs: original(*args, **kwargs) | {"sessionId":"session-one-new"}
        self.assertEqual(self.save(self.payload(1, correct=False)).status_code, 200)
        # Existing startup normalizes old missing folder fields independently.
        app._study_mistake_options()
        question = self.edit().json["question"]
        request = {"editId":"crash-proof-edit", "questionUid":question["uid"], "expectedRevision":question["revision"],
                   "correction":{"question":"Corrected synthetic question", "choices":question["choices"], "correct":["C"],"explanation":"New explanation"}}
        return request

    def kill_edit(self, phase, request):
        pid = os.fork()
        if pid == 0:
            def checkpoint(name):
                if name == phase:
                    os._exit(77)
            with mock.patch.object(recovery, "checkpoint", side_effect=checkpoint):
                self.edit(**request)
            os._exit(99)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 77, phase)

    def files(self):
        entry = next(e for e in app.load_registry() if e["id"] == self.quiz_id)
        html, name = app._quiz_artifact_names(entry)
        return [Path(app.DATA_FOLDER)/name, Path(app.QUIZ_FOLDER)/html, Path(app.QUIZ_REGISTRY)]

    def journals(self):
        return list(Path(app._quiz_publication_staging_root()).glob("study_edit_*.json"))

    def check_fences(self):
        for path in ["/", "/library", f"/api/study/quiz/{self.quiz_id}", f"/quizzes/{self.html}"]:
            self.assertEqual(self.client.get(path).status_code, 503, path)
        self.assertEqual(self.edit().status_code, 503)
        with self.assertRaisesRegex(ValueError, "Study correction needs recovery"):
            app._create_dlms_backup("blocked-crash")
        with self.assertRaisesRegex(ValueError, "Study correction needs recovery"):
            app._run_reset_with_backup("blocked-crash", lambda: self.fail("reset executed"))
        with self.assertRaisesRegex(ValueError, "Study correction needs recovery"):
            app._complete_staged_restore("invalid")

    def test_each_real_process_death_boundary(self):
        # Each subtest gets a new disposable profile. setUp/cleanup are managed
        # manually within the matrix because the fixture paths are patched.
        for phase in ("scratch-reserved", "scratch-created", "before-journal", "journal", "promoted-json", "promoted-html", "registry", "before-commit", "committed"):
            with self.subTest(phase=phase):
                self.doCleanups()
                self.setUp()
                request = self.prepared()
                before = self.facts()
                # Fresh synthetic profiles use v14; an interrupted edit must
                # not migrate or otherwise change that schema version.
                with closing(app.get_db()) as conn:
                    initial_schema = conn.execute("SELECT version FROM schema_meta").fetchone()[0]
                self.assertEqual(initial_schema, 14)
                paths = self.files()
                old_bytes = [p.read_bytes() for p in paths]
                other = Path(app.DATA_FOLDER)/"unrelated-sentinel.txt"
                other.write_bytes(b"keep this exact unrelated file")
                self.kill_edit(phase, request)
                if phase not in ("scratch-reserved", "scratch-created", "before-journal"):
                    self.assertEqual(len(self.journals()), 1)
                    self.check_fences()
                else:
                    self.assertEqual(self.journals(), [])
                first = app.reconcile_quiz_publications()
                second = app.reconcile_quiz_publications()
                self.assertEqual(first["unsafe"] + first["failed"], 0, first)
                self.assertEqual(second["processed"], 0)
                self.assertEqual(self.journals(), [])
                self.assertEqual(other.read_bytes(), b"keep this exact unrelated file")
                if phase == "committed":
                    self.assertEqual(first["preserved"], 1)
                    self.assertNotEqual(paths[0].read_bytes(), old_bytes[0])
                else:
                    self.assertEqual(first["rolled_back"], int(phase not in ("scratch-reserved", "scratch-created", "before-journal")))
                    self.assertEqual([p.read_bytes() for p in paths], old_bytes)
                self.assertEqual(self.facts()["answers"], before["answers"])
                self.assertEqual(self.facts()["observations"], before["observations"])
                # Same ID retries exactly one correction (whether committed or rolled back).
                saved = self.edit(**request)
                self.assertEqual(saved.status_code, 200, saved.json)
                self.assertEqual(self.edit(**request).json, saved.json)
                # A genuinely stale owner cannot mutate the resumed source.
                self.assertEqual(self.edit(**(request | {"owner":"other-owner"})).status_code, 409)
                self.assertEqual(len(self.facts()["edited_question_snapshots"]), 1)
                self.assertEqual(self.facts()["answers"], before["answers"])
                # Existing answered card retains its grade; next question is writable.
                self.assertEqual(self.save(self.payload(2) | {"questionOrdinal":2}).status_code, 200)
                self.assertEqual(self.finish(2).status_code, 200)
                with closing(app.get_db()) as conn:
                    self.assertEqual(conn.execute("SELECT version FROM schema_meta").fetchone()[0], initial_schema)
                    rows = conn.execute("SELECT question_text FROM questions WHERE quiz_id=? ORDER BY question_number", (self.quiz_id,)).fetchall()
                    self.assertEqual([row[0] for row in rows], ["Corrected synthetic question","Independent second item"])

    def test_recovery_death_is_itself_idempotent(self):
        request = self.prepared()
        old_bytes = [p.read_bytes() for p in self.files()]
        self.kill_edit("before-commit", request)
        pid = os.fork()
        if pid == 0:
            def checkpoint(name):
                if name == "recovery-json":
                    os._exit(78)
            with mock.patch.object(recovery, "checkpoint", side_effect=checkpoint):
                app.reconcile_quiz_publications()
            os._exit(99)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]),78)
        self.assertEqual(len(self.journals()),1)
        self.assertEqual(app.reconcile_quiz_publications()["rolled_back"],1)
        self.assertEqual([p.read_bytes() for p in self.files()],old_bytes)

    def test_corrupt_record_third_state_generation_and_forged_identity_fail_closed(self):
        variants = ("corrupt", "third_state", "generation", "forged_identity", "signed_wrong_identity", "signed_traversal", "symlink", "missing_target")
        for variant in variants:
            with self.subTest(variant=variant):
                self.doCleanups(); self.setUp()
                request = self.prepared()
                paths = self.files()
                self.kill_edit("promoted-json", request)
                journal = self.journals()[0]
                if variant == "corrupt":
                    journal.write_text("{")
                elif variant == "third_state":
                    paths[1].write_bytes(b"third-state file, not an authorized version")
                elif variant == "generation":
                    with closing(app.get_db()) as conn, conn:
                        conn.execute("UPDATE study_state SET generation='different-generation'")
                elif variant in ("forged_identity", "signed_wrong_identity"):
                    record=json.loads(journal.read_text())
                    record["operation"]["question_id"] += 1
                    body={k:v for k,v in record.items() if k!="record_hash"}
                    record["record_hash"]=(recovery.signature(body, app.app.secret_key) if variant=="signed_wrong_identity" else recovery.digest(body))
                    journal.write_text(json.dumps(record))
                elif variant == "signed_traversal":
                    record=json.loads(journal.read_text())
                    for state in ("old", "new"):
                        registry=json.loads(recovery._decoded(record["files"]["registry"][state]))
                        next(e for e in registry if e["id"]==self.quiz_id)["html"]="../unrelated.html"
                        record["files"]["registry"][state]=recovery._encoded(json.dumps(registry).encode())
                    record["record_hash"]=recovery.signature({k:v for k,v in record.items() if k!="record_hash"}, app.app.secret_key)
                    journal.write_text(json.dumps(record))
                elif variant == "symlink":
                    other = paths[1].with_name("unrelated-target.html")
                    other.write_bytes(b"untouched")
                    paths[1].unlink(); paths[1].symlink_to(other)
                elif variant == "missing_target":
                    paths[1].unlink()
                values = [(p.is_symlink(), p.read_bytes() if p.exists() else None) for p in paths]
                outcome=app.reconcile_quiz_publications()
                self.assertGreater(outcome["unsafe"]+outcome["failed"],0,outcome)
                self.assertTrue(journal.exists())
                self.assertEqual([(p.is_symlink(),p.read_bytes() if p.exists() else None) for p in paths],values)
                self.assertEqual(self.client.get("/library").status_code,503)

    def test_actual_fresh_application_startup_recovers_precommit_and_committed(self):
        for phase in ("scratch-reserved", "scratch-created", "before-journal", "before-commit", "committed"):
            with self.subTest(phase=phase):
                self.doCleanups(); self.setUp()
                request=self.prepared()
                # The fixture patches the data root after importing app; give
                # the new process the same synthetic installation's secret.
                Path(app.APP_DATA_DIR, ".secret_key").write_text(app.app.secret_key)
                self.kill_edit(phase, request)
                env=os.environ.copy()
                env.pop("DLMS_SECRET_KEY", None)
                env["QUIZAPP_DATA_DIR"]=str(app.APP_DATA_DIR)
                env["DLMS_TEST_DATA_ROOT"]=str(app.APP_DATA_DIR)
                result=subprocess.run([sys.executable,"-B","-c",
                    "import app,json; print(json.dumps({'report':app._quiz_publication_startup_report,"
                    "'status':app.app.test_client().get('/library').status_code}))"],
                    env=env, capture_output=True, text=True, timeout=30, check=True)
                outcome=json.loads(result.stdout.splitlines()[-1])
                self.assertEqual(outcome["status"],200,outcome)
                if phase in ("before-commit", "committed"):
                    self.assertEqual(outcome["report"]["preserved" if phase=="committed" else "rolled_back"],1,outcome)
                else:
                    self.assertEqual(outcome["report"]["processed"],0,outcome)
                self.assertEqual(self.journals(),[])
                self.assertFalse(recovery.scratch_pending(app._quiz_publication_staging_root()))
                self.assertEqual(self.edit(**request).status_code,200)

    def test_concurrent_reader_waits_until_edit_publishes(self):
        request=self.prepared()
        reached=threading.Event(); release=threading.Event(); entered=threading.Event()
        def checkpoint(name):
            if name=="promoted-json":
                reached.set()
                if not release.wait(5):
                    raise RuntimeError("synthetic concurrency check timed out")
        def read():
            entered.set()
            return app.app.test_client().get("/library")
        with mock.patch.object(recovery,"checkpoint",side_effect=checkpoint), ThreadPoolExecutor(max_workers=2) as workers:
            writer=workers.submit(self.edit,**request)
            try:
                self.assertTrue(reached.wait(3))
                reader=workers.submit(read)
                self.assertTrue(entered.wait(3))
                # A separate request must not return while the source is split.
                self.assertFalse(reader.done())
            finally:
                release.set()
            self.assertEqual(writer.result(5).status_code,200)
            self.assertEqual(reader.result(5).status_code,200)

    def test_same_edit_id_in_distinct_session_is_not_an_existing_receipt(self):
        request=self.prepared()
        self.assertEqual(self.edit(**request).status_code,200)
        original=self.facts()
        newer=self.claim_data | {"sessionId":"another-study-session","owner":"another-owner",
                                 "fingerprint":self.fingerprint(self.quiz_id)}
        claim=self.client.post("/api/study/session",json=newer,headers=self.headers)
        self.assertEqual(claim.status_code,200,claim.json)
        credentials={"sessionId":newer["sessionId"],"owner":newer["owner"],
                     "assessmentRevision":claim.json["session"]["assessment_revision"]}
        event=self.payload(1,correct=True,selected=["C"]) | credentials | {"eventId":"new-response"}
        self.assertEqual(self.save(event).status_code,200)
        self.claim_data=newer
        q=self.edit(**credentials).json["question"]
        second=request | credentials | {"questionUid":q["uid"],"expectedRevision":q["revision"],
            "correction":request["correction"] | {"question":"Second distinct session correction","correct":["A"]}}
        self.assertEqual(self.edit(**second).status_code,200)
        self.assertEqual(self.edit(**second).status_code,200)
        with closing(app.get_db()) as conn:
            row=conn.execute("SELECT manifest_json FROM study_sessions WHERE id=?",(original["id"],)).fetchone()
            self.assertEqual(json.loads(row[0])[0]["study_edit"]["id"],request["editId"])
            self.assertEqual(conn.execute("SELECT count(*) FROM study_responses WHERE session_id=?",(original["id"],)).fetchone()[0],1)

    def test_prejournal_scratch_never_enters_portable_backup(self):
        request=self.prepared()
        self.kill_edit("before-journal",request)
        self.assertEqual(self.journals(),[])
        scratch=list(Path(app._quiz_publication_staging_root()).glob(".studyedit-scratch-*"))
        self.assertEqual(len(scratch),2)
        with self.assertRaisesRegex(ValueError,"Study correction needs recovery"):
            app._create_dlms_backup("before-restart")
        self.assertEqual(app.reconcile_quiz_publications()["unsafe"],0)
        self.assertFalse(any(p.exists() for p in scratch))
        archive,_=app._create_dlms_backup("prejournal-safe")
        with zipfile.ZipFile(archive) as z:
            self.assertFalse(any(".studyedit-scratch-" in name or "study_edit_" in name for name in z.namelist()))
        self.assertEqual(self.edit(**request).status_code,200)

    def test_legacy_preview_and_confirm_after_verified_scratch_restarts(self):
        preview_url="/api/maintenance/legacy-question-identities/preview"
        apply_url="/api/maintenance/legacy-question-identities/apply"
        for phase in ("scratch-reserved", "scratch-created", "before-journal", "interrupted-recovery"):
            with self.subTest(phase=phase):
                self.doCleanups(); self.setUp()
                request=self.prepared()
                legacy_id,_=self.publish("Legacy source",kind="source")
                with closing(app.get_db()) as conn, conn:
                    conn.execute("UPDATE questions SET question_uid=NULL,canonical_question_uid=NULL WHERE quiz_id=?",(legacy_id,))
                app._study_mistake_options()
                if phase=="interrupted-recovery":
                    self.kill_edit("before-commit",request)
                    pid=os.fork()
                    if pid==0:
                        def crash(name):
                            if name=="scratch-directory-cleaned": os._exit(78)
                        with mock.patch.object(recovery,"checkpoint",side_effect=crash):
                            app.reconcile_quiz_publications()
                        os._exit(99)
                    self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]),78)
                else:
                    self.kill_edit(phase,request)
                first=app.reconcile_quiz_publications()
                second=app.reconcile_quiz_publications()
                self.assertEqual(first["unsafe"]+first["failed"],0,first)
                self.assertEqual(second["unsafe"]+second["failed"],0,second)
                self.assertFalse(recovery.scratch_pending(app._quiz_publication_staging_root()))
                preview=self.client.get(preview_url)
                self.assertEqual(preview.status_code,200,preview.json)
                self.assertEqual(preview.json["eligible_questions"],1)
                repaired=self.client.post(apply_url,json={"confirmation":"repair-legacy-question-identities",
                            "plan_token":preview.json["plan_token"]},headers=self.headers)
                self.assertEqual(repaired.status_code,200,repaired.json)
                self.assertEqual(repaired.json["repaired_questions"],1)
                self.assertEqual(self.client.get(preview_url).json["eligible_questions"],0)

    def test_unknown_or_linked_scratch_is_never_deleted_or_excluded(self):
        preview_url="/api/maintenance/legacy-question-identities/preview"
        for kind in ("unsigned", "corrupt", "extra-file", "symlink", "hardlink", "unknown-name"):
            with self.subTest(kind=kind):
                self.doCleanups(); self.setUp()
                request=self.prepared()
                self.kill_edit("before-journal",request)
                root=Path(app._quiz_publication_staging_root())
                directory=next(p for p in root.iterdir() if recovery.SCRATCH_NAME.fullmatch(p.name))
                marker=directory.with_suffix(".reservation.json")
                folder=next(directory.iterdir())
                if kind=="unsigned":
                    marker.unlink()
                elif kind=="corrupt":
                    marker.write_text("{invalid")
                elif kind=="extra-file":
                    (folder/"not-helper-owned.txt").write_bytes(b"untouched")
                elif kind=="symlink":
                    outside=Path(app.APP_DATA_DIR)/"unrelated-evidence.txt"
                    outside.write_bytes(b"untouched")
                    (folder/".study-edit-writing-abcdefgh").symlink_to(outside)
                elif kind=="hardlink":
                    outside=Path(app.APP_DATA_DIR)/"unrelated-evidence.txt"
                    outside.write_bytes(b"untouched")
                    os.link(outside,folder/".study-edit-writing-abcdefgh")
                elif kind=="unknown-name":
                    (root/".studyedit-scratch-not-a-reservation").mkdir()
                def snapshot():
                    return {str(p.relative_to(root)):(p.is_symlink(), p.read_bytes() if p.is_file() else None)
                            for p in root.rglob("*")}
                before=snapshot()
                outcome=app.reconcile_quiz_publications()
                self.assertGreater(outcome["unsafe"]+outcome["failed"],0,outcome)
                self.assertEqual(snapshot(),before)
                self.assertEqual(self.client.get(preview_url).status_code,409)
                with self.assertRaisesRegex(ValueError,"Study correction needs recovery"):
                    app._create_dlms_backup("unknown-scratch")
                self.assertFalse(app._backup_rel_is_excluded(str(directory.relative_to(app.APP_DATA_DIR))))

del fixture  # do not collect the imported baseline TestCase twice
