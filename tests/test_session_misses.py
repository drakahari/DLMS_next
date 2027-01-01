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
        finished = self.finish(3)
        self.assertTrue(finished.json["missed_practice_available"])
        self.assertEqual(finished.json["recorded_incorrect_responses"], 2)
        self.assertEqual(self.finish(3).json["recorded_incorrect_responses"], 2)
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

    def test_first_try_correct_completion_reports_zero_without_generating_practice(self):
        self.assertEqual(self.save(self.payload(1)).status_code, 200)
        action = {**self.payload(2), "kind": "ai_open", "selected": None, "wasCorrect": None}
        self.assertEqual(self.save(action).status_code, 200)
        finished = self.finish(2)
        self.assertEqual(finished.status_code, 200, finished.json)
        self.assertTrue(finished.json["session"]["completed_at"])
        self.assertEqual(finished.json["recorded_incorrect_responses"], 0)
        self.assertTrue(finished.json["missed_practice_available"])
        # The existing Local capability gate is unchanged, even when its
        # completion response carries the same authoritative factual count.
        with mock.patch.object(session_misses.study, "inline_question_edit_allowed", return_value=False):
            local = self.finish(2)
            self.assertEqual(local.status_code, 200, local.json)
            self.assertFalse(local.json["missed_practice_available"])
            self.assertEqual(local.json["recorded_incorrect_responses"], 0)
        with closing(dlms.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0], 0)

    def _correct_missed_card(self, sequence, *, position=0, key=("C",), question="Corrected training question?", explanation="Verified correction"):
        credentials={**self.payload(sequence),"position":position,"carrierFingerprint":self.claim_data["fingerprint"]}
        opened=self.client.post("/api/study/question-edit",json=credentials,headers=self.headers)
        self.assertEqual(opened.status_code,200,opened.json)
        original=opened.json["question"]
        body=credentials | {"editId":f"edit-{position}","questionUid":original["uid"],"expectedRevision":original["revision"],
            "correction":{"question":question,"choices":original["choices"],"correct":list(key),"explanation":explanation}}
        saved=self.client.post("/api/study/question-edit",json=body,headers=self.headers)
        self.assertEqual(saved.status_code,200,saved.json)
        self.assertEqual(self.client.post("/api/study/question-edit",json=body,headers=self.headers).json,saved.json)
        return original

    def test_corrected_missed_card_fresh_practice_and_replay_preserve_original_facts(self):
        self.assertEqual(self.save(self.payload(1,correct=False)).status_code,200)
        self.assertEqual(self.save(self.payload(2)).status_code,200)
        self._correct_missed_card(2)
        self.assertEqual(self.finish(2).status_code,200)
        with closing(dlms.get_db()) as db:
            before={t:db.execute(f"SELECT * FROM {t}").fetchall() for t in ("study_sessions","study_responses","learning_events")}
        first=self.practice();self.assertEqual(first.status_code,200,first.json)
        self.assertEqual((first.json["recorded"],first.json["included"],first.json["corrected"],first.json["skipped"]),(1,1,1,0))
        retry=self.practice();self.assertEqual(retry.json["url"],first.json["url"]);self.assertTrue(retry.json["replayed"]);self.assertEqual(retry.json["corrected"],1)
        with closing(dlms.get_db()) as db:
            target,=db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()
            row=db.execute("SELECT id,question_text,source_question_uid FROM questions WHERE quiz_id=?",(target,)).fetchone()
            source=db.execute("SELECT question_uid FROM questions WHERE quiz_id=?",(self.quiz_id,)).fetchone()[0]
            self.assertEqual((row["question_text"],row["source_question_uid"]),("Corrected training question?",source))
            self.assertEqual([r[0] for r in db.execute("SELECT label FROM choices WHERE question_id=? AND is_correct=1",(row["id"],))],["C"])
            for table,rows in before.items():self.assertEqual(db.execute(f"SELECT * FROM {table}").fetchall(),rows)
        claim={**self.claim_data,"quizId":target,"sessionId":"new-corrected-practice","fingerprint":self.fingerprint(target)}
        started=self.client.post("/api/study/session",json=claim,headers=self.headers)
        self.assertEqual(started.status_code,200,started.json)
        answer={**self.payload(1,selected=["C"]),**claim,"eventId":"new-corrected-answer","assessmentRevision":started.json["session"]["assessment_revision"]}
        self.assertEqual(self.save(answer).status_code,200)

    def test_corrected_without_miss_not_included(self):
        self.assertEqual(self.save(self.payload(1)).status_code,200)
        self._correct_missed_card(1)
        self.assertEqual(self.finish(1).status_code,200)
        self.assertEqual(self.practice().json,{"ok":True,"url":None,"recorded":0,"included":0,"skipped":0})

    def test_out_of_band_edit_after_finish_skips_corrected_card(self):
        self.save(self.payload(1,correct=False));self._correct_missed_card(1);self.finish(1)
        with closing(dlms.get_db()) as db,db:
            db.execute("UPDATE questions SET explanation='Unrelated later edit' WHERE quiz_id=?",(self.quiz_id,))
        self.assertEqual(self.practice().json,{"ok":True,"url":None,"recorded":1,"included":0,"skipped":1})

    def test_changed_identity_after_finish_skips_even_unchanged_text(self):
        self.save(self.payload(1,correct=False));self._correct_missed_card(1);self.finish(1)
        with closing(dlms.get_db()) as db,db:
            db.execute("UPDATE questions SET question_uid=?,canonical_question_uid=? WHERE quiz_id=?",("f"*32,"f"*32,self.quiz_id))
        self.assertEqual(self.practice().json,{"ok":True,"url":None,"recorded":1,"included":0,"skipped":1})

    def test_explanation_only_same_session_edit_includes_miss(self):
        self.save(self.payload(1,correct=False));self._correct_missed_card(1,key=("A",),question="Review this question.",explanation="New explanation")
        self.assertEqual(self.finish(1).status_code,200)
        response=self.practice();self.assertEqual(response.status_code,200,response.json);self.assertEqual(response.json["corrected"],1)

    def test_multi_answer_count_change_uses_old_key_to_prove_miss(self):
        qid,_=self.publish("Multi original",[self.choice(multi=True)],kind=None)
        self.quiz_id=qid;self.claim_data={**self.claim_data,"quizId":qid,"sessionId":"session-one-multi","fingerprint":self.fingerprint(qid)}
        claimed=self.client.post("/api/study/session",json=self.claim_data,headers=self.headers)
        self.assertEqual(claimed.status_code,200,claimed.json);self.session=claimed.json["session"]
        # Use the claimed session id in shared fixture payloads.
        original=self.payload;self.payload=lambda *a,**kw: original(*a,**kw)|{"sessionId":"session-one-multi"}
        self.assertEqual(self.save(self.payload(1,correct=False,selected=["A","C"])).status_code,200)
        self.assertEqual(self.save(self.payload(2,selected=["A","B"])).status_code,200)
        self._correct_missed_card(2,key=("A","B","C"))
        self.assertEqual(self.finish(2).status_code,200)
        response=self.practice();self.assertEqual(response.status_code,200,response.json);self.assertEqual(response.json["corrected"],1)
        with closing(dlms.get_db()) as db:
            keys=[r[0] for r in db.execute("SELECT c.label FROM choices c JOIN questions q ON q.id=c.question_id JOIN quizzes z ON z.id=q.quiz_id WHERE z.generation_kind='smart_review' AND c.is_correct=1 ORDER BY c.choice_order")]
            self.assertEqual(keys,["A","B","C"])

    def test_existing_published_subset_remains_immutable_when_corrected_card_now_eligible(self):
        qid,_=self.publish("Two originals",[self.choice(),self.choice()|{"number":2,"question":"Other missed original?"}],kind=None)
        self.quiz_id=qid;self.claim_data={**self.claim_data,"quizId":qid,"fingerprint":self.fingerprint(qid)}
        # Different session since the fixture already claims session-one.
        self.claim_data["sessionId"]="two-misses"
        claimed=self.client.post("/api/study/session",json=self.claim_data,headers=self.headers)
        self.assertEqual(claimed.status_code,200,claimed.json);self.session=claimed.json["session"]
        original=self.payload;self.payload=lambda *a,**kw:original(*a,**kw)|{"sessionId":"two-misses"}
        self.assertEqual(self.save(self.payload(1,correct=False)).status_code,200)
        self._correct_missed_card(1)
        self.assertEqual(self.client.post("/api/study/position",json=self.payload(1)|{"position":1},headers=self.headers).status_code,200)
        self.assertEqual(self.save(self.payload(2,correct=False)|{"questionOrdinal":2}).status_code,200)
        self.assertEqual(self.finish(2).status_code,200)
        # Model the old released path where an edited card was excluded.
        with mock.patch.object(session_misses,"_corrected_source",return_value=None):
            first=self.practice()
        self.assertEqual((first.json["recorded"],first.json["included"],first.json["skipped"]),(2,1,1))
        with closing(dlms.get_db()) as db:before=db.execute("SELECT * FROM study_mistake_actions").fetchall()
        retry=self.practice();self.assertEqual(retry.status_code,200,retry.json)
        self.assertEqual(retry.json["url"],first.json["url"]);self.assertTrue(retry.json["replayed"])
        self.assertEqual((retry.json["included"],retry.json["skipped"]),(1,1));self.assertNotIn("corrected",retry.json)
        with closing(dlms.get_db()) as db:
            self.assertEqual(db.execute("SELECT * FROM study_mistake_actions").fetchall(),before)
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0],1)

    def test_edited_miss_replay_does_not_replace_changed_source(self):
        self.save(self.payload(1,correct=False));self._correct_missed_card(1);self.finish(1)
        first=self.practice();self.assertEqual(first.status_code,200,first.json)
        with closing(dlms.get_db()) as db,db:
            before=db.execute("SELECT * FROM study_mistake_actions").fetchall()
            db.execute("UPDATE questions SET question_text='Different later change' WHERE quiz_id=?",(self.quiz_id,))
        self.assertEqual(self.practice().status_code,409)
        with closing(dlms.get_db()) as db:
            self.assertEqual(db.execute("SELECT * FROM study_mistake_actions").fetchall(),before)
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0],1)

    def test_detached_historical_response_does_not_relink_to_same_id(self):
        self.save(self.payload(1,correct=False));self._correct_missed_card(1);self.finish(1)
        with closing(dlms.get_db()) as db,db:
            # Simulate actual source deletion/recreation with identical DB
            # bytes including UID; SET NULL is the immutable old-fact fence.
            question=db.execute("SELECT * FROM questions WHERE quiz_id=?",(self.quiz_id,)).fetchone()
            choices=db.execute("SELECT * FROM choices WHERE question_id=?",(question["id"],)).fetchall()
            db.execute("DELETE FROM questions WHERE id=?",(question["id"],))
            for table, rows in (("questions",[question]),("choices",choices)):
                for row in rows:
                    db.execute(f"INSERT INTO {table}({','.join(row.keys())}) VALUES({','.join('?' for _ in row.keys())})",tuple(row))
            self.assertIsNone(db.execute("SELECT live_question_id FROM study_responses").fetchone()[0])
        self.assertEqual(self.practice().json,{"ok":True,"url":None,"recorded":1,"included":0,"skipped":1})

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
            if seq == 1:
                incomplete = self.client.post("/api/study/finish", json=data, headers=self.headers)
                self.assertGreaterEqual(incomplete.status_code, 400)
                self.assertNotIn("recorded_incorrect_responses", incomplete.json)
        finished = self.client.post("/api/study/finish", json={**data, "sequence": 2}, headers=self.headers)
        self.assertEqual(finished.status_code, 200, finished.json)
        self.assertEqual(finished.json["recorded_incorrect_responses"], 0)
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

    def test_virtual_practice_group_does_not_collide_with_real_folder_or_move_existing_quizzes(self):
        from html.parser import HTMLParser
        class LibraryGroups(HTMLParser):
            def __init__(self):super().__init__();self.stack=[];self.cards={}
            def handle_starttag(self,tag,attrs):
                a=dict(attrs)
                if tag!="article":return
                self.stack.append((a.get("data-folder-label"),a.get("data-folder-name")) if "data-folder-label" in a else None)
                if "data-quiz-id" in a:self.cards[int(a["data-quiz-id"])]=next((g for g in reversed(self.stack) if g),None)
            def handle_endtag(self,tag):
                if tag=="article" and self.stack:self.stack.pop()
        def groups(url):
            parser=LibraryGroups();response=self.client.get(url);self.assertEqual(response.status_code,200);parser.feed(response.get_data(as_text=True));return parser.cards
        self.save(self.payload(1,correct=False));self.finish(1);first=self.practice();self.assertEqual(first.status_code,200)
        with closing(dlms.get_db()) as db:
            target=db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]
        # An existing user folder may have the same legacy virtual key. It
        # retains its own identity; the automatic group's key stays distinct.
        collision="__dlms_generated_practice__"
        self.assertEqual(self.client.post('/add_quiz_folder',data={"folder":collision},headers=self.headers).status_code,302)
        other,_=self.publish("Unrelated generated practice",kind="adaptive_study")
        self.assertEqual(self.client.post('/move_quiz_folder',data={"id":other,"folder":collision},headers=self.headers).status_code,302)
        groups('/library') # ordinary missing folder normalization predates this change
        before=dlms.load_registry()
        for url in ('/library','/library?smart=generated-practice','/library?smart=recently-added','/library?smart=unfinished'):
            result=groups(url)
            self.assertEqual(result[target][0],"Generated Practice")
            self.assertNotEqual(result[target][1],collision)
            self.assertEqual(result[other],(collision,collision))
            self.assertEqual(dlms.load_registry(),before)
        self.assertEqual(self.client.post('/rename_quiz_folder',data={"old_folder":collision,"new_folder":"My practice"},headers=self.headers).status_code,302)
        result=groups('/library?smart=generated-practice')
        self.assertEqual(result[target][0],"Generated Practice")
        self.assertEqual(result[other],("My practice","My practice"))
        # Replaying the original completed review still opens its same saved quiz.
        again=self.practice();self.assertTrue(again.json["replayed"]);self.assertEqual(again.json["url"],first.json["url"])

    def test_deleting_generated_practice_removes_its_evidence_not_original_or_descendant(self):
        from dlms.services import learning
        self.assertEqual(self.save(self.payload(1,correct=False)).status_code,200)
        self.assertEqual(self.finish(1).status_code,200)
        self.assertEqual(self.practice().status_code,200)
        original_credentials=self.credentials();source=self.quiz_id
        with closing(dlms.get_db()) as db:
            target=db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]
        self.claim_data={**self.claim_data,"quizId":target,"sessionId":"generated-delete-test","fingerprint":self.fingerprint(target)}
        claim=self.client.post("/api/study/session",json=self.claim_data,headers=self.headers)
        self.assertEqual(claim.status_code,200,claim.json)
        self.quiz_id=target;self.session=claim.json["session"]
        answer={**self.payload(1,correct=False),"sessionId":"generated-delete-test","eventId":"generated-delete-answer"}
        self.assertEqual(self.save(answer).status_code,200)
        self.assertEqual(self.client.post("/api/study/finish",json=answer,headers=self.headers).status_code,200)
        self.assertEqual(self.practice().status_code,200)
        with closing(dlms.get_db()) as db:
            descendant=db.execute("SELECT id FROM quizzes WHERE generation_kind='smart_review' AND id!=?",(target,)).fetchone()[0]
            original_facts=db.execute("SELECT * FROM study_responses WHERE session_id=?",(original_credentials["sessionId"],)).fetchall()
            receipts=db.execute("SELECT * FROM study_mistake_actions ORDER BY request_id").fetchall()
            events=learning._deduplicated_learning_answer_events(db.cursor())
            self.assertEqual({r["quiz_id"] for r in events},{source,target})
            original_events=[e for e in events if e["quiz_id"]==source]
        # Hide/unhide is the non-destructive way to clean the Library.
        self.assertEqual(self.client.post('/toggle_hidden',data={"id":target,"view":"visible"},headers=self.headers).status_code,302)
        with closing(dlms.get_db()) as db:
            self.assertEqual(learning._deduplicated_learning_answer_events(db.cursor()),events)
        self.assertEqual(self.client.post('/toggle_hidden',data={"id":target,"view":"hidden"},headers=self.headers).status_code,302)
        self.assertEqual(self.client.post(f'/delete_quiz/{target}',headers=self.headers).status_code,302)
        with closing(dlms.get_db()) as db:
            self.assertEqual(db.execute("SELECT * FROM study_responses WHERE session_id=?",(original_credentials["sessionId"],)).fetchall(),original_facts)
            self.assertEqual(db.execute("SELECT * FROM study_mistake_actions ORDER BY request_id").fetchall(),receipts)
            self.assertEqual(learning._deduplicated_learning_answer_events(db.cursor()),original_events)
            self.assertIsNone(db.execute("SELECT 1 FROM study_sessions WHERE id='generated-delete-test'").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM quizzes WHERE id IN (?,?)",(source,descendant)).fetchone()[0],2)
        recovery=self.client.get(f'/api/study/quiz/{target}?recover=1&resumeId=generated-delete-test').json
        self.assertEqual(recovery["recovery_blocked"],"missing")
        retry=self.practice(original_credentials);self.assertEqual(retry.status_code,409);self.assertIn("No replacement quiz was created",retry.json["error"])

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
