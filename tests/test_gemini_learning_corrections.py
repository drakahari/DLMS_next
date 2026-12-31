"""Synthetic route regressions for the independent learning-integrity audit."""
from contextlib import closing
from datetime import datetime, timezone
import json
import unittest
from tests import test_study_question_edit as edits, test_review_marks as marks, test_session_misses as misses
from tests import test_generated_practice_lifecycle as lifecycle
from dlms.services import exam_plans, study_sessions as study, learning, study_history
from dlms.services.quiz_readiness import quiz_readiness
from tests.test_history_v14_migration import project as _history_projection

app = edits.baseline.dlms


class LearningCorrections(unittest.TestCase):
    def fixture(self, cls):
        t = cls()
        t.setUp()
        self.addCleanup(t.doCleanups)
        return t

    def claim(self, t, qid, sid):
        t.quiz_id = qid
        t.claim_data |= {"quizId":qid, "sessionId":sid, "fingerprint":t.fingerprint(qid)}
        response=t.client.post("/api/study/session",json=t.claim_data,headers=t.headers)
        self.assertEqual(response.status_code,200,response.json)
        t.session=response.json["session"]
        original=t.payload
        t.payload=lambda *args,**kw:original(*args,**kw)|{"sessionId":sid}

    def source_ids(self,qid):
        with closing(app.get_db()) as conn:
            return [r[0] for r in conn.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number,id",(qid,))]

    def coverage(self,ids):
        with closing(app.get_db()) as conn:
            cur=conn.cursor()
            members={str(i):{} for i in ids}
            revisions={i:study.question_revision(cur,i) for i in ids}
            counts,reviewed,_,_=exam_plans.coverage(cur,members,revisions,datetime.now(timezone.utc))
            current={r["question_id"] for r in learning._deduplicated_learning_answer_events(cur)}
            return counts,reviewed,current

    def test_completed_question_deletion_preserves_saved_sequence_and_remaining_misses(self):
        t=self.fixture(edits.StudyQuestionEditTests)
        qid,_=t.publish("Three",questions=[t.choice()|{"number":i,"question":f"Question {i}?","correct":["A"]} for i in (1,2,3)],kind=None)
        self.claim(t,qid,"three-saved"); ids=self.source_ids(qid)
        for i in (1,2,3):
            self.assertEqual(t.save(t.payload(i,correct=False)|{"questionOrdinal":i}).status_code,200)
        self.assertEqual(t.finish(3).status_code,200)
        with closing(app.get_db()) as conn:
            before=_history_projection(conn)
        self.assertEqual(t.client.post(f"/delete_question/{qid}/{ids[1]}",headers=t.headers).status_code,302)
        self.assertEqual(self.source_ids(qid),[ids[0],ids[2]])
        with closing(app.get_db()) as conn:
            self.assertEqual(_history_projection(conn),before)
            self.assertEqual([r[0] for r in conn.execute("SELECT live_question_id FROM study_responses WHERE session_id='three-saved' ORDER BY sequence")],[ids[0],None,ids[2]])
            sess=conn.execute("SELECT * FROM study_sessions WHERE id='three-saved'").fetchone()
            facts=study.public_session(conn.cursor(),sess)
        self.assertTrue(facts["sequence_complete"]); self.assertEqual(facts["reviewed"],3)
        self.assertEqual(self.coverage(ids[::2])[1],set(ids[::2]))
        self.assertEqual(self.coverage(ids[::2])[2],set(ids[::2]))
        credentials={"quizId":qid,"sessionId":"three-saved","owner":t.claim_data["owner"],
            "generation":t.claim_data["generation"],"assessmentRevision":t.session["assessment_revision"]}
        result=t.client.post("/api/study/practice-misses",json=credentials,headers=t.headers)
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual((result.json["recorded"],result.json["included"],result.json["skipped"]),(3,2,1))

    def test_detached_active_response_cannot_resume_after_same_numeric_id_content_reuse(self):
        t=self.fixture(edits.StudyQuestionEditTests)
        cards=[t.choice()|{"number":i,"question":f"Question {i}?","correct":["A"]} for i in (1,2)]
        qid,_=t.publish("Reuse",questions=cards,kind=None); self.claim(t,qid,"reuse-review")
        ids=self.source_ids(qid)
        self.assertEqual(t.save(t.payload(1,correct=False)).status_code,200)
        # Legacy receipt uses immutable request identity even after removal.
        legacy={"quizId":qid,"sessionId":"legacy-review","eventId":"legacy-reuse","questionOrdinal":1,
                "questionType":"choice","selected":["C"],"wasCorrect":False}
        self.assertEqual(t.save(legacy).status_code,200)
        with closing(app.get_db()) as conn,conn:
            row=dict(conn.execute("SELECT * FROM questions WHERE id=?",(ids[0],)).fetchone())
            choices=[dict(r) for r in conn.execute("SELECT * FROM choices WHERE question_id=?",(ids[0],))]
            original_revision=study.assessment_revision(conn.cursor(),qid)
            # Deliberately emulate an old manual row-ID reuse where the
            # current content revision and exact artifact fingerprint match.
            conn.execute("DELETE FROM questions WHERE id=?",(ids[0],))
            row['question_uid']=row['canonical_question_uid']='a'*32
            conn.execute("INSERT INTO questions("+','.join(row)+") VALUES("+','.join('?' for _ in row)+")",tuple(row.values()))
            for choice in choices:
                conn.execute("INSERT INTO choices("+','.join(choice)+") VALUES("+','.join('?' for _ in choice)+")",tuple(choice.values()))
            self.assertEqual(study.assessment_revision(conn.cursor(),qid),original_revision)
            self.assertTrue(study.has_detached_response(conn.cursor(),"reuse-review"))
        claimed=t.client.post("/api/study/session",json=t.claim_data|{"takeover":True},headers=t.headers)
        self.assertEqual(claimed.status_code,409,claimed.json)
        self.assertEqual(t.save(t.payload(2)|{"questionOrdinal":2}).status_code,409)
        # Exact legacy retry is an acknowledgment, not a new current grade.
        replay=t.save(legacy); self.assertEqual(replay.status_code,200,replay.json)
        self.assertTrue(replay.json["already_recorded"])
        self.assertEqual(t.save(legacy|{"selected":["A"],"wasCorrect":True}).status_code,400)
        self.assertEqual(self.coverage(ids)[1],set())
        self.assertEqual(self.coverage(ids)[2],set())

    def test_source_deletion_failure_rolls_back_detached_pointer(self):
        from unittest import mock
        t=self.fixture(edits.StudyQuestionEditTests)
        qid,_=t.publish("Rollback",questions=[t.choice()|{"number":i,"question":f"Question {i}?","correct":["A"]} for i in (1,2)],kind=None)
        self.claim(t,qid,"rollback-delete"); ids=self.source_ids(qid)
        self.assertEqual(t.save(t.payload(1,correct=False)).status_code,200)
        with mock.patch.object(app,"_finish_quiz_mutation",side_effect=OSError("synthetic failure")):
            # Dependency callback resolves app-level implementation at call time.
            response=t.client.post(f"/delete_question/{qid}/{ids[0]}",headers=t.headers)
            self.assertEqual(response.status_code,302)
        self.assertEqual(self.source_ids(qid),ids)
        with closing(app.get_db()) as conn:
            self.assertEqual(conn.execute("SELECT live_question_id FROM study_responses WHERE session_id='rollback-delete'").fetchone()[0],ids[0])

    def test_unstudied_question_deletion_and_last_question_guard(self):
        t=self.fixture(edits.StudyQuestionEditTests)
        other,_=t.publish("Unstudied",questions=[t.choice()|{"number":i,"question":f"Unused {i}?"} for i in (1,2)],kind=None)
        unused=self.source_ids(other)
        self.assertEqual(t.client.post(f"/delete_question/{other}/{unused[0]}",headers=t.headers).status_code,302)
        self.assertEqual(self.source_ids(other),unused[1:])
        response=t.client.post(f"/delete_question/{other}/{unused[1]}",headers=t.headers,follow_redirects=True)
        self.assertIn(b"playable quiz needs at least one question",response.data)
        self.assertEqual(self.source_ids(other),unused[1:])

    def test_live_edit_keeps_untouched_and_continued_verified_plan_coverage_only(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                # Each subtest owns and cleans up a disposable profile promptly.
                t=edits.StudyQuestionEditTests();t.setUp()
                try:
                    cards=[t.choice()|{"number":i,"question":f"Question {i}?"} for i in (1,2,3)]
                    if explicit:
                        for card in cards:card["correct"]=["A"]
                    qid,_=t.publish("Three",questions=cards,kind=None);self.claim(t,qid,"three-proof")
                    ids=self.source_ids(qid)
                    for i in (1,2):
                        self.assertEqual(t.save(t.payload(i,correct=False)|{"questionOrdinal":i}).status_code,200)
                    self.assertEqual(self.coverage(ids)[1],set(ids[:2]))
                    self.assertEqual(t.client.post("/api/study/position",json=t.payload(2)|{"position":0},headers=t.headers).status_code,200)
                    q=t.edit(sequence=2).json["question"]
                    self.assertEqual(t.edit(sequence=2,editId="edit-three-proof",questionUid=q["uid"],expectedRevision=q["revision"],
                        correction={"question":"Changed first grading stem","choices":q["choices"],"correct":["A"],"explanation":""}).status_code,200)
                    self.assertEqual(t.save(t.payload(3,correct=False)|{"questionOrdinal":3}).status_code,200)
                    self.assertEqual(t.finish(3).status_code,200)
                    counts,reviewed,evidence=self.coverage(ids)
                    self.assertEqual(reviewed,set(ids[1:]) if explicit else set())
                    self.assertEqual(evidence,set(ids[1:]) if explicit else set())
                    self.assertEqual(counts["historical"],3)
                    self.assertEqual(counts["full"],0)  # Do not claim current whole-quiz completion after revision.
                    self.assertEqual(len(t.facts()["answers"]),3)
                    self.assertTrue(t.facts()["sequence_complete"])
                finally:t.doCleanups()

    def test_mixed_source_and_source_number_marks_practice_export_and_plan(self):
        t=self.fixture(marks.ReviewMarkTests)
        source=self.source_ids(t.quiz_id)[0]
        with closing(app.get_db()) as db:
            payload=learning._question_payload_from_db(db.cursor(),source)
        payload["composition_sources"]=[{"quiz_id":t.quiz_id}]
        mixed,_=app._publish_quiz("Verified mix",[payload],generation_kind="mixed_quiz",filename_prefix="mixed_quiz")
        self.assertTrue(t.mark(mixed)["ok"])
        record=t.rows(mixed)[0]
        self.assertFalse(record["origin_only"])
        self.assertEqual(record["question_id"],source)
        self.assertFalse(record["practice_reason"])
        self.assertFalse(record["anki_reason"])
        numbered,_=t.publish("Imported number",questions=[t.choice()|{"number":17}],kind=None)
        self.assertTrue(t.mark(numbered)["ok"])
        record=t.rows(numbered)[0]
        self.assertFalse(record["practice_reason"])
        self.assertFalse(record["anki_reason"])
        self.assertEqual(t.client.post("/api/review-marks/generate",json=t.action_data(),headers=t.headers).status_code,200)
        response=t.client.post("/api/review-marks/anki",json=t.action_data(),headers=t.headers)
        self.assertEqual(response.status_code,200,response.json)
        response.close()
        self.claim(t,mixed,"mixed-proof")
        self.assertEqual(t.save(t.payload(1,correct=False)).status_code,200)
        self.assertEqual(self.coverage([source])[1],{source})
        with closing(app.get_db()) as db,db:
            db.execute("UPDATE questions SET question_text='Materially changed source' WHERE id=?",(source,))
        self.assertEqual(self.coverage([source])[1],set())

    def test_verified_legacy_mark_assigns_both_but_ambiguous_partial_remains_unrepaired(self):
        t=self.fixture(marks.ReviewMarkTests)
        with closing(app.get_db()) as db,db:
            db.execute("UPDATE questions SET question_uid=NULL,canonical_question_uid=NULL WHERE quiz_id=?",(t.quiz_id,))
        preview="/api/maintenance/legacy-question-identities/preview"
        self.assertEqual(t.client.get(preview).json["eligible_questions"],1)
        t.mark()
        with closing(app.get_db()) as db:
            row=db.execute("SELECT question_uid,canonical_question_uid FROM questions WHERE quiz_id=?",(t.quiz_id,)).fetchone()
            self.assertTrue(row[0]);self.assertEqual(row[0],row[1])
        self.assertEqual(t.client.get(preview).json["skipped"]["already_identified"],1)
        second,_=t.publish("Partial legacy",kind=None)
        with closing(app.get_db()) as db,db:
            db.execute("UPDATE questions SET canonical_question_uid=NULL WHERE quiz_id=?",(second,))
        self.assertEqual(t.client.get(preview).json["skipped"]["incomplete_identity"],1)
        t.mark(second)
        # An exact mark verifies the physical source but does not silently
        # change an existing partial UID until the user previews and confirms.
        plan=t.client.get(preview).json
        self.assertEqual(plan["eligible_questions"],1)
        with closing(app.get_db()) as db:
            old_uid=db.execute("SELECT question_uid FROM questions WHERE quiz_id=?",(second,)).fetchone()[0]
            before=db.execute("SELECT * FROM review_marks").fetchall()
            self.assertIsNone(db.execute("SELECT canonical_question_uid FROM questions WHERE quiz_id=?",(second,)).fetchone()[0])
        repaired=t.client.post("/api/maintenance/legacy-question-identities/apply",json={
            "confirmation":"repair-legacy-question-identities","plan_token":plan["plan_token"]},headers=t.headers)
        self.assertEqual(repaired.status_code,200,repaired.json)
        with closing(app.get_db()) as db:
            self.assertEqual(tuple(db.execute("SELECT question_uid,canonical_question_uid FROM questions WHERE quiz_id=?",(second,)).fetchone()),(old_uid,old_uid))
            self.assertEqual(db.execute("SELECT * FROM review_marks").fetchall(),before)
        third,_=t.publish("Stale mark",kind=None)
        with closing(app.get_db()) as db,db:
            db.execute("UPDATE questions SET canonical_question_uid=NULL WHERE quiz_id=?",(third,))
        t.mark(third)
        with closing(app.get_db()) as db,db:
            db.execute("UPDATE questions SET question_text='Changed since mark' WHERE quiz_id=?",(third,))
        self.assertEqual(t.client.get(preview).json["skipped"]["incomplete_identity"],1)

    def test_sole_correct_choice_guard_allows_saved_replacement_key(self):
        t=self.fixture(edits.StudyQuestionEditTests)
        qid=t.quiz_id;question=self.source_ids(qid)[0]
        with closing(app.get_db()) as db:
            choices=[dict(r) for r in db.execute("SELECT * FROM choices WHERE question_id=? ORDER BY choice_order",(question,))]
        a,b=choices[:2]
        url=f"/delete_choice/{qid}/{a['id']}"
        response=t.client.post(url,headers=t.headers,follow_redirects=True)
        self.assertIn(b"Select and save another correct answer",response.data)
        data={"quiz_title":"Replacement key","exam_minutes":"90",f"question_{question}":"Review this question.",
              f"explanation_{question}":"",f"correct_{b['id']}":"on"}
        data.update({f"choice_{r['id']}":r["text"] for r in choices})
        self.assertEqual(t.client.post(f"/edit_quiz/{qid}",data=data,headers=t.headers).status_code,302)
        self.assertEqual(t.client.post(url,headers=t.headers).status_code,302)
        with closing(app.get_db()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM choices WHERE id=?",(a["id"],)).fetchone())
            self.assertTrue(quiz_readiness(db.cursor(),qid)["ready"])
            self.assertEqual(db.execute("SELECT is_correct FROM choices WHERE id=?",(b["id"],)).fetchone()[0],1)

    def test_generated_exam_completion_uses_legacy_public_identity(self):
        t=self.fixture(lifecycle.GeneratedPracticeLifecycleTests)
        qid,_=t.publish()
        q=self.source_ids(qid)[0]
        with closing(app.get_db()) as db,db:
            db.execute("ALTER TABLE attempts ADD COLUMN attempt_id TEXT")
            db.execute("INSERT INTO attempts(id,attempt_id,quiz_id,score,total,percent,completed_at,mode) VALUES('internal-pk','public-id',?,1,1,100,'2026-01-01T12:00:00+00:00','Exam')",(qid,))
            db.execute("INSERT INTO learning_events(event_type,quiz_id,question_id,attempt_id,mode,was_correct,response_json) VALUES('exam_answer',?,?,'public-id','Exam',1,'{}')",(qid,q))
        self.assertEqual(t.complete(t.completion_payload(qid,mode="Exam",reference="internal-pk")).status_code,400)
        self.assertEqual(t.complete(t.completion_payload(qid,mode="Exam",reference="public-id")).status_code,200)
        self.assertTrue(t.marker(qid))

    def test_deleted_session_practice_retains_receipt_without_creating_replacement(self):
        t=self.fixture(misses.SessionMissTests)
        self.assertEqual(t.save(t.payload(1,correct=False)).status_code,200)
        self.assertEqual(t.finish(1).status_code,200)
        self.assertEqual(t.practice().status_code,200)
        with closing(app.get_db()) as db:
            target=db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]
            history=db.execute("SELECT * FROM study_responses").fetchall()
            receipt=db.execute("SELECT * FROM study_mistake_actions").fetchall()
        self.assertEqual(t.client.post(f"/delete_quiz/{target}",headers=t.headers).status_code,302)
        response=t.practice()
        self.assertEqual(response.status_code,409)
        self.assertIn("may have been deleted",response.json["error"])
        with closing(app.get_db()) as db:
            self.assertEqual(db.execute("SELECT * FROM study_responses").fetchall(),history)
            self.assertEqual(db.execute("SELECT * FROM study_mistake_actions").fetchall(),receipt)
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0],0)
