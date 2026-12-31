"""Exact completed Study review practice, isolated synthetic sources only."""
from contextlib import closing
import json
from concurrent.futures import ThreadPoolExecutor
from unittest import mock, TestCase

from tests import test_study_sessions as foundation
from tests.csrf_test_utils import csrf_headers
from dlms.services import restore, session_misses
from dlms.persistence.study_mistake_schema import validate

dlms = foundation.dlms


class SessionMissTests(TestCase):
    setUp = foundation.StudySessionTests.setUp
    @staticmethod
    def choice(**kwargs):
        question = foundation.StudySessionTests.choice(**kwargs)
        question["correct"] = [c["label"] for c in question["choices"] if c["is_correct"]]
        return question
    publish = foundation.StudySessionTests.publish
    fingerprint = foundation.StudySessionTests.fingerprint
    payload = foundation.StudySessionTests.payload
    save = foundation.StudySessionTests.save
    finish = foundation.StudySessionTests.finish
    def credentials(self):
        return {key: self.claim_data[key] for key in ("quizId", "sessionId", "owner", "generation")} | {
            "assessmentRevision": self.session["assessment_revision"]
        }

    def practice(self, data=None, client=None):
        client = client or self.client
        return client.post("/api/study/practice-misses", json=data or self.credentials(),
                           headers=csrf_headers(client))

    def test_wrong_then_right_once_and_retry_does_not_change_history(self):
        self.assertEqual(self.practice().status_code, 409)
        self.assertEqual(self.save(self.payload(1, correct=False)).status_code, 200)
        self.assertEqual(self.save(self.payload(2, correct=False)).status_code, 200)
        self.assertEqual(self.save(self.payload(3)).status_code, 200)
        self.assertTrue(self.finish(3).json["missed_practice_available"])
        with closing(dlms.get_db()) as db:
            before = {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in
                      ("study_sessions", "study_responses", "learning_events", "study_mistake_passes", "study_mistake_members")}
        def request():
            return self.practice(client=dlms.app.test_client()).json
        with ThreadPoolExecutor(2) as pool:
            first, retry = list(pool.map(lambda _: request(), range(2)))
        self.assertEqual(first["url"], retry["url"])
        self.assertEqual((first["recorded"], first["included"], first["skipped"]), (1, 1, 0))
        self.assertIn(True, (first["replayed"], retry["replayed"]))
        with closing(dlms.get_db()) as db:
            validate(db)
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0], 1)
            for table, rows in before.items():
                self.assertEqual(db.execute(f"SELECT * FROM {table}").fetchall(), rows)
        self.assertEqual(self.practice({**self.credentials(), "owner": "other-tab"}).status_code, 409)
        restore.delete_study_history_core(dlms.DB_PATH)
        self.assertEqual(self.practice().status_code, 409)

    def test_prior_session_miss_does_not_leak_to_current(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        self.claim_data = {**self.claim_data, "sessionId": "session-two"}
        claimed = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(claimed.status_code, 200, claimed.json)
        self.session = claimed.json["session"]
        answer = {**self.payload(1), "sessionId": "session-two", "eventId": "session-two-1"}
        self.assertEqual(self.save(answer).status_code, 200)
        self.assertEqual(self.save({**answer, "sequence": 2, "eventId": "session-two-action", "kind": "ai_open",
                                    "selected": None, "wasCorrect": None}).status_code, 200)
        self.assertEqual(self.client.post("/api/study/finish", json={**answer, "sequence": 2},
                                          headers=self.headers).status_code, 200)
        response = self.practice()
        self.assertEqual(response.json, {"ok": True, "url": None, "recorded": 0, "included": 0, "skipped": 0})

    def test_changed_source_skips_and_local_denies(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        with closing(dlms.get_db()) as db, db:
            db.execute("UPDATE questions SET question_text='Revised' WHERE quiz_id=?", (self.quiz_id,))
        response = self.practice()
        self.assertEqual(response.json, {"ok": True, "url": None, "recorded": 1, "included": 0, "skipped": 1})
        with mock.patch.object(session_misses.study, "inline_question_edit_allowed", return_value=False):
            self.assertEqual(self.practice().status_code, 409)

    def test_partial_multiselect_and_prior_wrong_answers_are_separate(self):
        qid, _ = self.publish("Two selections", [self.choice(multi=True)], kind=None)
        self.claim_data = {**self.claim_data, "quizId": qid, "sessionId": "multi-review",
                           "fingerprint": self.fingerprint(qid)}
        claim = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(claim.status_code, 200, claim.json)
        self.quiz_id = qid
        self.session = claim.json["session"]
        for seq, selected, correctness in ((1, ["A"], None), (2, ["A", "B"], True)):
            data = {**self.payload(seq, selected=selected, correct=correctness),
                    "sessionId": "multi-review", "eventId": f"multi-{seq}"}
            self.assertEqual(self.save(data).status_code, 200)
        self.assertEqual(self.client.post("/api/study/finish", json={**data, "sequence": 2},
                                          headers=self.headers).status_code, 200)
        self.assertEqual(self.practice().json["recorded"], 0)

    def test_generated_practice_maps_back_to_exact_original(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        generated = self.practice()
        self.assertEqual(generated.status_code, 200, generated.json)
        with closing(dlms.get_db()) as db:
            qid = db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]
            source_uid = db.execute("SELECT question_uid FROM questions WHERE quiz_id=?", (self.quiz_id,)).fetchone()[0]
        self.claim_data = {**self.claim_data, "quizId": qid, "sessionId": "generated-review",
                           "fingerprint": self.fingerprint(qid)}
        claim = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(claim.status_code, 200, claim.json)
        self.quiz_id = qid
        self.session = claim.json["session"]
        data = {**self.payload(1, correct=False), "sessionId": "generated-review", "eventId": "generated-review-1"}
        self.assertEqual(self.save(data).status_code, 200)
        self.assertEqual(self.client.post("/api/study/finish", json=data, headers=self.headers).status_code, 200)
        next_practice = self.practice()
        self.assertEqual(next_practice.status_code, 200, next_practice.json)
        self.assertEqual(next_practice.json["included"], 1)
        with closing(dlms.get_db()) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT source_question_uid FROM questions WHERE is_generated_copy=1")],
                             [source_uid, source_uid])

    def test_large_session_refuses_without_partial_publication(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        # Lower the boundary in this synthetic fixture to exercise the same
        # refusal without generating a large bank unnecessarily.
        with mock.patch.object(session_misses.mistakes, "MAX_BATCH", 0):
            response = self.practice()
        self.assertEqual(response.status_code, 400, response.json)
        self.assertIn("No questions were truncated", response.json["error"])
        with closing(dlms.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM study_mistake_actions").fetchone()[0], 0)

    def test_prefeature_composer_receipt_collision_fails_closed(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        mixed_id, mixed_html = self.publish("Unrelated mixed quiz", kind="mixed_quiz")
        with closing(dlms.get_db()) as db, db:
            cur = db.cursor()
            session, groups = session_misses.completed_facts(cur, self.credentials())
            epoch = session_misses.mistakes.state(cur)
            rid = session_misses.PREFIX + session_misses.mistakes.digest([session["id"], session["generation"], epoch])
            selected = {str(qid): "a"*64 for qid in groups}
            correct_fingerprint = session_misses.mistakes.digest([session["id"], session["completed_at"], selected, len(groups)])
            original = dict(request_id=rid, generation=epoch, scope={"folders": [], "quizzes": [self.quiz_id]},
                            fingerprint=correct_fingerprint, mode="random", count=len(selected),
                            title="Study missed questions", pass_id=None)
            for variant in ({"title": "Generic composer", "fingerprint": "b"*64},
                            {"fingerprint": "b"*64}, {"count": 2}, {}):
                with self.subTest(variant=variant):
                    data = {**original, **variant}
                    db.execute("DELETE FROM study_mistake_actions WHERE request_id=?", (rid,))
                    db.execute("INSERT INTO study_mistake_actions VALUES(?,?,?,?,?,?,?, ?,?)",
                               (rid, epoch, session_misses.mistakes.digest(data), json.dumps(data),
                                json.dumps(selected), None, "published", mixed_id, mixed_html))
                    db.commit()
                    response = self.practice()
                    self.assertEqual(response.status_code, 409, response.json)
                    self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT quiz_id FROM study_mistake_actions WHERE request_id=?", (rid,)).fetchone()[0], mixed_id)

    def test_published_replay_revalidates_sources_and_destination(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        first = self.practice()
        self.assertEqual(first.status_code, 200, first.json)
        with closing(dlms.get_db()) as db, db:
            target = db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]
            original = db.execute("SELECT * FROM study_responses").fetchall()
            db.execute("UPDATE questions SET explanation='Improved explanation' WHERE quiz_id=?", (self.quiz_id,))
            db.commit()
            replay = self.practice()
            self.assertEqual(replay.status_code, 200, replay.json)
            self.assertTrue(replay.json["replayed"])
            self.assertEqual(replay.json["url"], first.json["url"])
            # A changed generated destination is not safe to auto-launch.
            db.execute("UPDATE questions SET question_text='Edited practice' WHERE quiz_id=?", (target,))
            db.commit()
            self.assertEqual(self.practice().status_code, 409)
            db.execute("UPDATE questions SET question_text='Review this question.' WHERE quiz_id=?", (target,))
            db.execute("UPDATE questions SET question_text='Changed grading stem' WHERE quiz_id=?", (self.quiz_id,))
            db.commit()
            response = self.practice()
            self.assertEqual(response.status_code, 409, response.json)
            self.assertIn("grading content changed", response.json["error"])
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT * FROM study_responses").fetchall(), original)

    def test_confirmed_publication_rollback_retries_same_selection(self):
        self.save(self.payload(1, correct=False))
        self.finish(1)
        with mock.patch.object(dlms, "build_quiz_html", side_effect=OSError("synthetic failure")):
            self.assertEqual(self.practice().status_code, 503)
        again = self.practice()
        self.assertEqual(again.status_code, 200, again.json)
        self.assertEqual(again.json["included"], 1)
