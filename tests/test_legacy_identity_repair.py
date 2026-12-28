"""Library identity repair only changes verified null fields after a fresh backup."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import zipfile

from tests import test_study_sessions as fixture

dlms = fixture.dlms
PREVIEW = "/api/maintenance/legacy-question-identities/preview"
APPLY = "/api/maintenance/legacy-question-identities/apply"


class LegacyIdentityRepairTests(unittest.TestCase):
    setUp = fixture.StudySessionTests.setUp
    choice = staticmethod(fixture.StudySessionTests.choice)
    publish = fixture.StudySessionTests.publish
    fingerprint = fixture.StudySessionTests.fingerprint
    payload = fixture.StudySessionTests.payload
    save = fixture.StudySessionTests.save
    facts = fixture.StudySessionTests.facts

    def _add(self, title, *, kind="source", amount=1):
        quiz, html = self.publish(title, [self.choice() | {"number":n+1} for n in range(amount)], kind=kind)
        with closing(dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET question_uid=NULL,canonical_question_uid=NULL WHERE quiz_id=?", (quiz,))
        return quiz, html

    def _preview(self):
        result = self.client.get(PREVIEW)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        return result.json

    def _apply(self, plan, **more):
        return self.client.post(APPLY, json={"confirmation":"repair-legacy-question-identities",
                                            "plan_token":plan["plan_token"]} | more, headers=self.headers)

    def _backups(self):
        return set(Path(dlms.BACKUP_FOLDER).glob("*.zip"))

    def test_multi_quiz_preview_apply_verified_official_backup_and_exact_columns(self):
        first = self._add("First physical source", amount=2)
        second = self._add("Second physical source")
        generated = self._add("Generated source exclusion", kind="smart_review")
        self.assertEqual(self.save(self.payload(1, correct=False)).status_code, 200)
        old_study = self.facts()
        with closing(dlms.get_db()) as conn:
            before = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM questions")}
            facts_before = [tuple(r) for r in conn.execute("SELECT * FROM study_responses")]
            manifest_before = [tuple(r) for r in conn.execute("SELECT * FROM study_sessions")]
        artifact_files = [Path(dlms.DATA_FOLDER) / (html[:-5] + ".json") for _,html in (first,second,generated)]
        artifact_sha = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in artifact_files}
        preview = self._preview()
        self.assertEqual(preview["eligible_questions"],3)
        self.assertEqual(preview["eligible_quizzes"],2)
        self.assertEqual(preview["skipped"]["generated_or_linked"],1)
        self.assertNotIn("quiz_id", preview)
        self.assertEqual(self._backups(),set())
        self.assertEqual(self._apply(preview, confirmation="ignore").status_code,400)
        invalid = preview | {"plan_token":preview["plan_token"] + "x"}
        self.assertEqual(self._apply(invalid).status_code,409)
        self.assertEqual(self.client.post(APPLY, json={"confirmation":"repair-legacy-question-identities",
                                                      "plan_token":preview["plan_token"]}).status_code,400)
        result = self._apply(preview)
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual((result.json["repaired_questions"], result.json["repaired_quizzes"]),(3,2))
        path = Path(dlms.BACKUP_FOLDER)/result.json["backup"]
        self.assertEqual(self._backups(),{path})
        dlms._validate_dlms_backup(path)
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as work:
            backup_db=Path(work)/"results.db"
            backup_db.write_bytes(archive.read("DLMS_DATA/results.db"))
            with closing(sqlite3.connect(backup_db)) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM questions WHERE quiz_id IN (?,?) AND question_uid IS NULL",
                                              (first[0],second[0])).fetchone()[0],3)
        self.assertEqual({p: hashlib.sha256(p.read_bytes()).hexdigest() for p in artifact_files},artifact_sha)
        with closing(dlms.get_db()) as conn:
            seen = set()
            for row in conn.execute("SELECT * FROM questions"):
                prior = before[row["id"]]
                if row["quiz_id"] in (first[0],second[0]):
                    uid=row["question_uid"]
                    self.assertRegex(uid, "^[a-f0-9]{32}$")
                    self.assertNotIn(uid,seen)
                    seen.add(uid)
                    prior |= {"question_uid":uid,"canonical_question_uid":uid}
                self.assertEqual(dict(row),prior)
            self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM study_responses")],facts_before)
            self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM study_sessions")],manifest_before)
        self.assertEqual(self.facts(),old_study)
        self.assertEqual(self._preview()["eligible_questions"],0)
        self.assertEqual(self._apply(preview).status_code,409)
        self.assertEqual(self._backups(),{path})

    def test_skip_reasons_and_artifact_alignment(self):
        partial, _ = self._add("Partial explicit identity")
        linked, _ = self._add("Linked original cannot be guessed")
        media, _ = self._add("Metadata is out of scope")
        malformed, _ = self._add("Duplicate media keys")
        mt, _ = self._add("Non-choice DB metadata")
        mismatch, mismatch_html = self._add("Mismatched saved answer")
        badpage, badpage_html = self._add("Bad page binding")
        generated, _ = self._add("Smart review — historic title")
        with closing(dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET question_uid=? WHERE quiz_id=?",("a"*32,partial))
            conn.execute("UPDATE questions SET source_question_uid='' WHERE quiz_id=?",(linked,))
            conn.execute("UPDATE questions SET media_json=? WHERE quiz_id=?", ('{"source_number":14}',media))
            conn.execute("UPDATE questions SET media_json=? WHERE quiz_id=?", ('{"x":0,"x":1}',malformed))
            conn.execute("UPDATE questions SET question_type='matching' WHERE quiz_id=?", (mt,))
            conn.execute("UPDATE quizzes SET generation_kind=NULL WHERE id=?", (generated,))
        file=Path(dlms.DATA_FOLDER)/(mismatch_html[:-5]+".json")
        cards=json.loads(file.read_text())
        cards[0]["correct"]=["B"]
        file.write_text(json.dumps(cards))
        page=Path(dlms.QUIZ_FOLDER)/badpage_html
        page.write_text(page.read_text().replace(f"window.QUIZ_ID = {badpage};","window.QUIZ_ID = 999999;"))
        plan=self._preview()
        self.assertEqual(plan["eligible_questions"],0)
        self.assertEqual(plan["skipped"], dict(
            already_identified=1, generated_or_linked=2, unsupported_question_type=1,
            media_or_metadata=1, malformed_metadata=1, incomplete_identity=1,
            unverified_artifact=1, unverified_source=1,
        ))
        self.assertEqual(self._apply(plan).status_code,409)
        self.assertEqual(self._backups(),set())

    def test_stale_backup_failure_local_and_unsafe_never_write(self):
        quiz, _ = self._add("Stale review")
        initial = self._preview()
        with closing(dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET explanation='A concurrent change' WHERE quiz_id=?", (quiz,))
        self.assertEqual(self._apply(initial).status_code,409)
        self.assertEqual(self._backups(),set())
        fresh = self._preview()
        with mock.patch.object(dlms,"_create_dlms_backup",side_effect=OSError("simulated capacity error")):
            result=self._apply(fresh)
        self.assertEqual(result.status_code,500)
        self.assertIn("No question identities were changed",result.json["error"])
        with mock.patch.dict("os.environ", {"DLMS_DESKTOP_PROFILE":"/synthetic/desktop"}):
            self.assertEqual(self.client.get(PREVIEW).status_code,409)
            self.assertEqual(self._apply(fresh).status_code,409)
        with mock.patch.object(dlms,"_restore_operation_state_exists", return_value=True):
            self.assertEqual(self.client.get(PREVIEW).status_code,409)
            self.assertEqual(self._apply(fresh).status_code,409)
        self.assertEqual(self._backups(),set())
        with closing(dlms.get_db()) as conn:
            self.assertEqual(tuple(conn.execute("SELECT question_uid,canonical_question_uid FROM questions WHERE quiz_id=?",(quiz,)).fetchone()),(None,None))

    def test_transaction_failure_rolls_back_every_candidate_after_verified_backup(self):
        quiz, _ = self._add("Transaction rollback", amount=2)
        reviewed = self._preview()
        # The mutation succeeds on its first row and aborts on the second row.
        with closing(dlms.get_db()) as conn, conn:
            conn.execute(f"""CREATE TRIGGER protect_second BEFORE UPDATE OF question_uid ON questions
              WHEN OLD.quiz_id={quiz} AND OLD.question_number=2
              BEGIN SELECT RAISE(ABORT, 'synthetic transaction abort'); END""")
        failed=self._apply(reviewed)
        self.assertEqual(failed.status_code,500)
        self.assertEqual(len(self._backups()),1)
        with closing(dlms.get_db()) as conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT question_uid,canonical_question_uid FROM questions WHERE quiz_id=?",(quiz,))],[(None,None),(None,None)])


    def test_preexisting_legacy_review_remains_pinned_and_fresh_review_enters_exact_edit(self):
        quiz, _ = self._add("Resume boundary")
        claim = self.claim_data | {"quizId":quiz,"fingerprint":self.fingerprint(quiz)}
        prior = self.client.post("/api/study/session", json=claim | {"sessionId":"legacy-review"}, headers=self.headers)
        self.assertEqual(prior.status_code,200,prior.json)
        old = prior.json["session"]
        self.assertNotIn("editable_question_positions",old)
        response = self.payload(1,correct=False) | {
            "quizId":quiz,"sessionId":"legacy-review","assessmentRevision":old["assessment_revision"]}
        self.assertEqual(self.save(response).status_code,200)
        self.assertEqual(self._apply(self._preview()).status_code,200)
        resumed = self.client.post("/api/study/session", json=claim | {
            "sessionId":"legacy-review","owner":"other-resume","takeover":True}, headers=self.headers)
        self.assertEqual(resumed.status_code,200,resumed.json)
        self.assertEqual(resumed.json["session"]["answers"]["0"]["was_correct"],0)
        self.assertNotIn("editable_question_positions",resumed.json["session"])
        fresh = self.client.post("/api/study/session",json=claim | {"sessionId":"fresh-review"},headers=self.headers)
        self.assertEqual(fresh.status_code,200,fresh.json)
        self.assertEqual(fresh.json["session"]["editable_question_positions"],[0])
        answered = response | {"sessionId":"fresh-review","eventId":"fresh-wrong"}
        self.assertEqual(self.save(answered).status_code,200)
        edit=self.client.post("/api/study/question-edit", json=answered | {
            "position":0,"carrierFingerprint":claim["fingerprint"]}, headers=self.headers)
        self.assertEqual(edit.status_code,200,edit.json)
        self.assertEqual(edit.json["question"]["correct"],["A"])

    def test_incomplete_per_choice_flags_cannot_substitute_for_proven_key(self):
        valid, valid_html = self._add("Old exact flags")
        broken, broken_html = self._add("Fragmentary flags")
        for quiz,html in ((valid,valid_html),(broken,broken_html)):
            path=Path(dlms.DATA_FOLDER)/(html[:-5]+".json")
            cards=json.loads(path.read_text())
            cards[0].pop("correct",None)
            key=["A"]
            for choice in cards[0]["choices"]:
                choice["is_correct"]=choice["label"] in key
            if quiz==broken:
                cards[0]["choices"][-1].pop("is_correct")
            path.write_text(json.dumps(cards))
        plan=self._preview()
        self.assertEqual(plan["eligible_questions"],1)
        self.assertEqual(plan["skipped"]["unverified_source"],1)


    def test_unexpected_after_trigger_side_effect_rolls_back_entire_repair(self):
        quiz, _ = self._add("After trigger rollback", amount=2)
        reviewed = self._preview()
        with closing(dlms.get_db()) as conn, conn:
            conn.execute(f"""CREATE TRIGGER mutate_neighbor AFTER UPDATE OF question_uid ON questions
              WHEN OLD.quiz_id={quiz} AND OLD.question_number=2
              BEGIN UPDATE questions SET explanation='Unexpected side effect'
                    WHERE quiz_id={quiz} AND question_number=1; END""")
            before = [tuple(r) for r in conn.execute("SELECT * FROM questions ORDER BY id")]
        failed = self._apply(reviewed)
        self.assertEqual(failed.status_code,409,failed.json)
        self.assertIn("unexpected data",failed.json["error"])
        self.assertEqual(len(self._backups()),1)
        with closing(dlms.get_db()) as conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM questions ORDER BY id")],before)
