"""A correction must never become evidence that the revised item was studied."""
from contextlib import closing
from datetime import datetime, timezone
import unittest
from unittest import mock

from tests import test_study_sessions as baseline
from dlms.services import exam_plans, study_sessions as study


class StudyQuestionEditTests(unittest.TestCase):
    setUp = baseline.StudySessionTests.setUp
    choice = staticmethod(baseline.StudySessionTests.choice)
    matching = staticmethod(baseline.StudySessionTests.matching)
    publish = baseline.StudySessionTests.publish
    fingerprint = baseline.StudySessionTests.fingerprint
    payload = baseline.StudySessionTests.payload
    save = baseline.StudySessionTests.save
    finish = baseline.StudySessionTests.finish
    facts = baseline.StudySessionTests.facts

    def edit(self, **fields):
        credentials = {**self.payload(1), "position": 0, "carrierFingerprint": self.claim_data["fingerprint"], **fields}
        return self.client.post("/api/study/question-edit", json=credentials, headers=self.headers)

    def test_edit_is_immediate_but_saved_old_grade_and_revision_remain(self):
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        old = self.facts()
        edit = self.edit()
        self.assertEqual(edit.status_code, 200, edit.json)
        question = edit.json["question"]
        self.assertIn("A", question["correct"])
        corrected = {"question": "Which corrected synthetic answer is now right?",
                     "choices": question["choices"], "correct": ["C"], "explanation": "New reviewed explanation."}
        expected = dict(editId="edit-one", questionUid=question["uid"],
                        expectedRevision=question["revision"], correction=corrected)
        saved = self.edit(**expected)
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertTrue(saved.json["saved"])
        self.assertNotEqual(self.fingerprint(self.quiz_id), self.claim_data["fingerprint"])
        self.assertEqual(self.edit(**expected).json, saved.json)  # simulate a lost acknowledgement
        self.assertEqual(self.edit(**(expected | {"correction": corrected | {"question": "Different retry"}})).status_code, 409)
        self.assertEqual(self.facts()["answers"], old["answers"])
        self.assertEqual(self.facts()["observations"], old["observations"])
        self.assertEqual(self.facts()["assessment_revision"], old["assessment_revision"])
        self.assertEqual(self.finish(1).status_code, 200)
        with closing(baseline.dlms.get_db()) as conn:
            cur = conn.cursor()
            qid = cur.execute("SELECT id FROM questions WHERE quiz_id=?", (self.quiz_id,)).fetchone()[0]
            result, reviewed, _, _ = exam_plans.coverage(cur, {str(qid): {}}, {}, datetime.now(timezone.utc))
            self.assertEqual(reviewed, set())  # not current completion for the revised item
            self.assertEqual(result["historical"], 1)
        another = {**self.claim_data, "sessionId": "future-session", "owner": "future-owner", "fingerprint": self.fingerprint(self.quiz_id)}
        started = self.client.post("/api/study/session", json=another, headers=self.headers)
        self.assertEqual(started.status_code, 200)
        response = {**self.payload(1, selected=["C"]), **another, "eventId": "future-answer",
                    "assessmentRevision": started.json["session"]["assessment_revision"]}
        self.assertEqual(self.save(response).status_code, 200)

    def test_guard_rejects_unanswered_stale_owner_and_unacknowledged_sequence(self):
        self.assertEqual(self.edit().status_code, 409)
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        self.assertEqual(self.edit(owner="other-owner").status_code, 409)
        self.assertEqual(self.edit(sequence=0).status_code, 409)
        self.assertEqual(self.edit(position=1).status_code, 400)

    def test_publication_failure_rolls_back_source_session_and_facts(self):
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        old = self.facts()
        question = self.edit().json["question"]
        for target in ("_promote_quiz_mutation_artifacts", "_commit_quiz_mutation"):
            with self.subTest(failure=target):
                with mock.patch.object(baseline.dlms, target, side_effect=RuntimeError("synthetic write failure")):
                    saved = self.edit(editId="failed-write", questionUid=question["uid"], expectedRevision=question["revision"],
                                      correction={"question": "Not persisted", "choices":question["choices"], "correct":["C"], "explanation":""})
                self.assertEqual(saved.status_code, 500)
                self.assertEqual(self.facts(), old)
                self.assertEqual(self.fingerprint(self.quiz_id), self.claim_data["fingerprint"])

    def test_fence_never_revives_other_reviews_or_survives_a_later_edit(self):
        other = {**self.claim_data, "sessionId": "different-review", "owner": "different-owner"}
        self.assertEqual(self.client.post("/api/study/session", json=other, headers=self.headers).status_code, 200)
        other_event = self.payload(1) | {"sessionId": other["sessionId"], "owner": other["owner"], "eventId": "other-first-event"}
        self.assertEqual(self.save(other_event).status_code, 200)
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        question = self.edit().json["question"]
        request = {"editId": "first-correction", "questionUid": question["uid"],
                   "expectedRevision": question["revision"], "correction": {
                       "question": "Published for the next review?", "choices": question["choices"],
                       "correct": ["C"], "explanation": "Future answers only."}}
        old_event = self.payload(1)
        self.assertEqual(self.edit(**request).status_code, 200)
        self.assertTrue(self.save(old_event).json["already_recorded"])
        self.assertEqual(self.save(self.payload(2)).status_code, 409)  # old answered card is read-only
        route = f"/api/study/quiz/{self.quiz_id}?recover=1"
        self.assertEqual(self.client.get(route + "&resumeId=different-review").json["recovery_blocked"], "older_revision")
        self.assertEqual(self.client.get(route + "&resumeId=session-one").json["session"]["id"], "session-one")
        stale_other = old_event | {"sessionId": other["sessionId"], "owner": other["owner"], "eventId": "other-event"}
        self.assertEqual(self.save(stale_other).status_code, 409)
        with closing(baseline.dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET explanation='Unrelated later source edit' WHERE quiz_id=?", (self.quiz_id,))
        self.assertEqual(self.finish(1).status_code, 409)
        self.assertEqual(self.edit(**request).status_code, 409)
        self.assertEqual(self.client.get(route + "&resumeId=session-one").json["recovery_blocked"], "older_revision")
        self.assertIsNone(self.facts()["completed_at"])

    def test_actual_sequence_gap_blocks_correction_even_if_client_reports_no_pending(self):
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        self.assertEqual(self.save(self.payload(3)).status_code, 200)
        before = self.fingerprint(self.quiz_id)
        self.assertEqual(self.edit(sequence=3).status_code, 409)
        self.assertEqual(self.fingerprint(self.quiz_id), before)

    def test_fenced_position_rejects_an_artifact_only_change(self):
        self.quiz_id, self.html = self.publish(
            questions=[self.choice(), self.choice() | {"number": 2, "question": "Another choice"}], kind=None)
        self.claim_data = self.claim_data | {"quizId": self.quiz_id, "sessionId": "artifact-position",
                                             "fingerprint": self.fingerprint(self.quiz_id)}
        started = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(started.status_code, 200, started.json)
        self.session = started.json["session"]
        # Keep the shared fixture’s default Study credentials pointed at this run.
        base_payload = self.payload
        self.payload = lambda *args, **kwargs: base_payload(*args, **kwargs) | {"sessionId": "artifact-position"}
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        question = self.edit().json["question"]
        edited = self.edit(editId="publish-one", questionUid=question["uid"], expectedRevision=question["revision"],
                           correction={"question":"Changed", "choices":question["choices"], "correct":["C"], "explanation":""})
        self.assertEqual(edited.status_code, 200, edited.json)
        prior = self.facts()["position"]
        from pathlib import Path
        registry = next(q for q in baseline.dlms.load_registry() if q["id"] == self.quiz_id)
        _, name = baseline.dlms._quiz_artifact_names(registry)
        file = Path(baseline.dlms.DATA_FOLDER) / name
        with file.open("ab") as f:
            f.write(b" ")  # Still valid JSON; exact raw artifact no longer matches.
        response = self.client.post("/api/study/position", json=self.payload(1) | {"position": 1}, headers=self.headers)
        self.assertEqual(response.status_code, 409, response.json)
        self.assertEqual(self.facts()["position"], prior)

    def test_trusted_desktop_local_backend_hides_and_refuses_edit(self):
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        self.assertEqual(self.edit().status_code, 200)
        with mock.patch.dict("os.environ", {"DLMS_DESKTOP_PROFILE": "/owned/synthetic-profile"}):
            self.assertEqual(self.edit().status_code, 409)
            self.assertNotIn("editable_question_positions", self.facts())
            # Existing native Local Study is not disabled by the edit gate.
            self.assertEqual(self.save(self.payload(2)).status_code, 200)
            self.assertEqual(self.finish(2).status_code, 200)

    def test_wrong_key_retains_history_but_not_stale_study_next_mistakes_or_mark_exports(self):
        from dlms.services import learning, review_marks, study_mistakes

        self.quiz_id, self.html = self.publish(kind=None, questions=[
            self.choice() | {"number": 1, "question": "Incorrect original key?", "correct": ["A"], "concepts": ["Old key"]},
            self.choice() | {"number": 2, "question": "Unrelated real miss?", "correct": ["A"], "concepts": ["Unrelated"]},
        ])
        self.claim_data = self.claim_data | {"quizId": self.quiz_id, "sessionId": "wrong-key",
                                             "fingerprint": self.fingerprint(self.quiz_id)}
        started = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(started.status_code, 200, started.json)
        self.session = started.json["session"]
        base_payload = self.payload
        self.payload = lambda *args, **kwargs: base_payload(*args, **kwargs) | {"sessionId": "wrong-key"}
        self.assertEqual(self.save(self.payload(1, correct=False, selected=["C"])).status_code, 200)
        self.assertEqual(self.save(self.payload(2, correct=False, selected=["B"]) | {"questionOrdinal": 2}).status_code, 200)
        before = self.facts()
        dlms = baseline.dlms
        scope = study_mistakes.scope([], [self.quiz_id])
        with closing(dlms.get_db()) as conn:
            cur = conn.cursor()
            pool = study_mistakes.pool(cur, scope, dlms._study_mistake_options())
            pass_generation = study_mistakes.state(cur)
        older_copy = self.client.post("/api/quiz-composer/study-mistakes/create", headers=self.headers, json={
            "scope": scope, "generation": pass_generation, "fingerprint": pool["fingerprint"],
            "request_id": "original-key-copy", "title": "As taken synthetic copy",
            "mode": "random", "count": 2, "pass_id": None,
        })
        self.assertEqual(older_copy.status_code, 200, older_copy.json)
        copy_url = older_copy.json["url"]
        from pathlib import Path
        copy_path = Path(dlms.QUIZ_FOLDER) / copy_url.split("/")[-1]
        copy_bytes = copy_path.read_bytes()
        self.assertNotIn(b"generatedAnswerSnapshotNotice", self.client.get(copy_url).data)
        mark_context = self.client.post("/api/review-marks/context",
            json={"quiz_id": self.quiz_id, "fingerprint": self.fingerprint(self.quiz_id)}, headers=self.headers).json
        mark = {**{name: mark_context[name] for name in ("generation", "revision", "assessment_revision")},
                "quiz_id":self.quiz_id, "fingerprint": self.fingerprint(self.quiz_id), "request_id":"before-edit-marks",
                "action":"mark", "indexes":[0,1], "marked": True}
        self.assertEqual(self.client.post("/api/review-marks/save", json=mark, headers=self.headers).status_code, 200)
        question = self.edit(sequence=2).json["question"]
        accepted = self.edit(sequence=2, editId="accepted-key", questionUid=question["uid"], expectedRevision=question["revision"],
                             correction={"question":question["question"],"choices":question["choices"],"correct":["C"],"explanation":"Verified new key."})
        self.assertEqual(accepted.status_code, 200, accepted.json)
        launch = self.client.get(copy_url)
        self.assertEqual(200, launch.status_code)
        self.assertIn(b"generatedAnswerSnapshotNotice", launch.data)
        self.assertIn(b"still use its saved answers", launch.data)
        self.assertIn(b"Open a current source quiz instead", launch.data)
        self.assertEqual(copy_bytes, copy_path.read_bytes())
        import io
        import sqlite3
        import zipfile
        with closing(dlms.get_db()) as conn:
            generated_id = conn.execute("SELECT id FROM quizzes WHERE title='As taken synthetic copy'").fetchone()[0]
            copy_id = conn.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number", (generated_id,)).fetchone()[0]
            current_id = conn.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number", (self.quiz_id,)).fetchone()[0]
        self.assertIn(b"As saved", self.client.get(f"/anki?source=quiz&quiz_id={generated_id}").data)
        self.assertIn(b"As saved", self.client.get("/anki/custom").data)
        for endpoint, payload, count in (
            ("/anki/export/quiz", {"quiz_id": generated_id}, 2),
            ("/anki/export/custom", {"quiz_cards": [f"quiz:{generated_id}:{copy_id}", f"quiz:{self.quiz_id}:{current_id}"]}, 2),
        ):
            exported = self.client.post(endpoint, data=payload, headers=self.headers)
            self.assertEqual(200, exported.status_code, exported.data[:300])
            with zipfile.ZipFile(io.BytesIO(exported.data)) as package:
                with closing(sqlite3.connect(":memory:")) as deck:
                    deck.deserialize(package.read("collection.anki2"))
                    notes = [row[0] for row in deck.execute("SELECT flds FROM notes")]
            self.assertEqual(len(notes), count)
            saved_notes = [note for note in notes if "Correct Answer (as saved)" in note]
            self.assertEqual(len(saved_notes), 2 if endpoint.endswith("/quiz") else 1)
            self.assertTrue(all("not verified as current" in note for note in saved_notes))
            exported.close()
        legacy_tsv = self.client.get(f"/export/anki/quiz/{generated_id}")
        self.assertEqual(200, legacy_tsv.status_code)
        self.assertIn(b"Correct answer (as saved)", legacy_tsv.data)
        self.assertIn(b"not verified as current", legacy_tsv.data)
        self.assertEqual(copy_bytes, copy_path.read_bytes())
        self.assertEqual(self.facts()["observations"], before["observations"])
        self.assertEqual(self.finish(2).status_code, 200)
        dlms = baseline.dlms
        with closing(dlms.get_db()) as conn:
            cur=conn.cursor()
            rows=[r["id"] for r in cur.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number", (self.quiz_id,))]
            evidence = learning._deduplicated_learning_answer_events(cur)
            self.assertEqual([r["question_id"] for r in evidence if r["quiz_id"]==self.quiz_id], [rows[1]])
            scope = study_mistakes.scope([], [self.quiz_id])
            pool = study_mistakes.pool(cur, scope, dlms._study_mistake_options())
            pass_generation = study_mistakes.state(cur)
            self.assertEqual([r["question_id"] for r in pool["eligible"]], [rows[1]])
            self.assertEqual([r["question_id"] for r in pool["unavailable"]], [rows[0]])
            self.assertIn("changed",pool["unavailable"][0]["reason"])
            marked = review_marks.catalog(cur, dlms._exam_plan_options(cur), self.quiz_id)
            by_number={r["question_number"]:r for r in marked}
            self.assertTrue(by_number[1]["anki_reason"] and by_number[1]["practice_reason"])
            self.assertFalse(by_number[2]["anki_reason"] or by_number[2]["practice_reason"])
            self.assertEqual([tuple(r) for r in cur.execute("SELECT ordinal,was_correct FROM study_responses WHERE session_id='wrong-key' ORDER BY sequence")],[(1,0),(2,0)])
        state = self.client.post("/api/review-marks/context", json={"quiz_id":self.quiz_id,"fingerprint":self.fingerprint(self.quiz_id)}, headers=self.headers).json
        for action in ("generate","anki"):
            request={"generation":state["generation"],"revision":state["revision"],"request_id":"retired-mark-"+action,"ids":[by_number[1]["id"]]}
            self.assertEqual(self.client.post("/api/review-marks/"+action,json=request,headers=self.headers).status_code,409)
        due = self.client.get("/api/review-schedule").json
        rows_by_id={q["question_id"]:q for q in due["questions"]}
        self.assertEqual(rows_by_id[rows[0]]["schedule_state"], "unscheduled")
        self.assertNotEqual(rows_by_id[rows[1]]["schedule_state"], "unscheduled")
        self.assertEqual(self.client.get("/api/daily-review-plan").status_code,200)
        generated = self.client.post("/api/quiz-composer/study-mistakes/create", headers=self.headers, json={
            "scope": scope, "generation": pass_generation, "fingerprint": pool["fingerprint"],
            "request_id": "only-unrelated-miss", "title": "Synthetic corrected-key follow-up",
            "mode": "random", "count": 1, "pass_id": None,
        })
        self.assertEqual(generated.status_code, 200, generated.json)
        with closing(dlms.get_db()) as conn:
            names = [row[0] for row in conn.execute("""SELECT q.question_text FROM questions q
                JOIN quizzes z ON z.id=q.quiz_id WHERE z.title='Synthetic corrected-key follow-up'""")]
            self.assertEqual(names, ["Unrelated real miss?"])
