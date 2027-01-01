"""Synthetic proof of the native continuation journal, without enabling Local editing."""
from contextlib import closing
import json
from pathlib import Path
import unittest
import threading
from unittest import mock

from desktop.recovery import DurableActions, RecoveryFailure, digest
from tests import test_study_sessions as baseline
from tests import test_study_question_edit as edit_tests
from desktop.study_edit_status import study_edit_status
from desktop.requests import PendingRequests


class NativeStudyContinuationTests(unittest.TestCase):
    setUp = baseline.StudySessionTests.setUp
    choice = staticmethod(baseline.StudySessionTests.choice)
    matching = staticmethod(baseline.StudySessionTests.matching)
    publish = baseline.StudySessionTests.publish
    fingerprint = baseline.StudySessionTests.fingerprint
    payload = baseline.StudySessionTests.payload
    save = baseline.StudySessionTests.save
    finish = baseline.StudySessionTests.finish
    facts = baseline.StudySessionTests.facts
    edit = edit_tests.StudyQuestionEditTests.edit

    def corrected(self, *, edit_id="first-correction", before_edit=None):
        self.quiz_id, _ = self.publish(questions=[
            self.choice(), self.choice() | {"number": 2, "question": "A different synthetic question"},
        ], kind=None)
        self.claim_data |= {"quizId": self.quiz_id, "fingerprint": self.fingerprint(self.quiz_id),
                            "sessionId": "native-continuation"}
        result = self.client.post("/api/study/session", json=self.claim_data, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        self.session = result.json["session"]
        base = self.payload
        self.payload = lambda *args, **kwargs: base(*args, **kwargs) | {"sessionId": "native-continuation"}
        actions = DurableActions({"root": Path(baseline.dlms.APP_DATA_DIR)}, "synthetic", baseline.dlms)
        # This is a disposable browser correction to exercise the future journal
        # branch. The protected Desktop Local edit gate itself is not changed.
        authority = {"uuid": "test", "epoch": 7}
        patcher = mock.patch.object(actions, "_manifest", return_value=authority)
        patcher.start()
        self.addCleanup(patcher.stop)
        first = self.payload(1, correct=False)
        out, code = actions.accept(self.envelope(first))
        self.assertEqual(code, 200, out)
        before = self.facts()
        question = self.edit().json["question"]
        self.edit_fields = {"editId": edit_id, "questionUid": question["uid"],
                            "expectedRevision": question["revision"],
                            "correction": {"question": "Changed for future reviews?", "choices": question["choices"],
                                           "correct": ["C"], "explanation": "New source explanation"}}
        self.edit_payload = self.payload(1) | {"position": 0, "carrierFingerprint": self.claim_data["fingerprint"]} | self.edit_fields
        self.assertEqual(self.status(self.edit_payload)["state"], "absent")
        if before_edit:
            before_edit()
        result = self.edit(**self.edit_fields)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(self.facts()["assessment_revision"], before["assessment_revision"])
        self.assertEqual(self.facts()["answers"], before["answers"])
        self.assertEqual(self.facts()["observations"], before["observations"])
        return actions, authority, first

    def status(self, payload, pending=False):
        with closing(baseline.dlms.get_db()) as conn:
            return study_edit_status(baseline.dlms, conn, payload, publication_pending=lambda: pending)

    def test_missing_carrier_is_not_absent_before_first_edit(self):
        def verify():
            for carrier in (None, "", 123):
                with self.subTest(carrier=carrier):
                    self.assertEqual(self.status(self.edit_payload | {"carrierFingerprint": carrier})["state"], "stale")
                    self.assertEqual(self.edit(**(self.edit_fields | {"carrierFingerprint": carrier})).status_code, 409)
            without = {k: v for k, v in self.edit_payload.items() if k != "carrierFingerprint"}
            self.assertEqual(self.status(without)["state"], "stale")
            self.assertEqual(self.client.post("/api/study/question-edit", json=without, headers=self.headers).status_code, 409)
        self.corrected(before_edit=verify)

    def test_normalized_receipt_id_reconciles_exact_lost_ack(self):
        self.corrected(edit_id=" review-test ")
        actual = self.status(self.edit_payload)
        self.assertEqual(actual["state"], "committed")
        self.assertEqual(actual["request_id"], "review-test")
        self.assertEqual(self.status(self.edit_payload, pending=True)["request_id"], "review-test")
        self.assertEqual(self.status(self.edit_payload | {"editId": "review-test"}), actual)
        self.assertEqual(self.edit(**self.edit_fields).json, actual["result"])

    def test_divergent_display_is_not_safe_absent_even_with_exact_artifact_hash(self):
        # Build a fresh claim against internally divergent but self-consistent
        # page bytes, so the normal artifact fingerprint alone is not enough.
        for mismatch in ("stem", "choice", "key"):
            with self.subTest(mismatch=mismatch):
                self.quiz_id, _ = self.publish(questions=[self.choice()], kind=None)
                entry = next(e for e in baseline.dlms.load_registry() if e["id"] == self.quiz_id)
                _, filename = baseline.dlms._quiz_artifact_names(entry)
                file = Path(baseline.dlms.DATA_FOLDER) / filename
                questions = json.loads(file.read_text())
                displayed = questions[0]
                if mismatch == "stem":
                    displayed["question"] = "Divergent displayed stem"
                elif mismatch == "choice":
                    displayed["choices"][0]["text"] = "Divergent displayed choice"
                else:
                    displayed["correct"] = ["C"]
                    for choice in displayed["choices"]:
                        choice["is_correct"] = choice["label"] == "C"
                file.write_text(json.dumps(questions))
                fingerprint = self.fingerprint(self.quiz_id)
                session_id = "divergent-" + mismatch
                claim = self.claim_data | {"quizId": self.quiz_id, "fingerprint": fingerprint, "sessionId": session_id}
                response = self.client.post("/api/study/session", json=claim, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.json)
                self.session = response.json["session"]
                with closing(baseline.dlms.get_db()) as conn:
                    row = conn.execute("SELECT id,question_uid FROM questions WHERE quiz_id=?", (self.quiz_id,)).fetchone()
                    revision = baseline.study.question_revision(conn.cursor(), row["id"])
                payload = self.payload(1, correct=True) | {"sessionId": session_id, "eventId": "divergent-event-" + mismatch}
                saved = self.save(payload)
                self.assertEqual(saved.status_code, 200, saved.json)
                edit_payload = payload | {"position": 0, "carrierFingerprint": fingerprint, "editId": "divergent-edit-" + mismatch,
                    "questionUid": row["question_uid"], "expectedRevision": revision,
                    "correction": {"question": "A proposed new stem", "choices": [
                        {"label": q["label"], "text": q["text"]} for q in displayed["choices"]],
                        "correct": ["A"], "explanation": ""}}
                self.assertEqual(self.status(edit_payload)["state"], "stale")
                result = self.client.post("/api/study/question-edit", json=edit_payload, headers=self.headers)
                self.assertEqual(result.status_code, 409, result.json)

    def test_divergent_display_explanation_cannot_overwrite_stored_explanation(self):
        """A fresh artifact fingerprint alone cannot certify the DB explanation."""
        self.quiz_id, _ = self.publish(questions=[self.choice() | {'explanation': 'Stored rationale'}], kind=None)
        entry = next(e for e in baseline.dlms.load_registry() if e['id'] == self.quiz_id)
        _, filename = baseline.dlms._quiz_artifact_names(entry)
        path = Path(baseline.dlms.DATA_FOLDER) / filename
        displayed = json.loads(path.read_text())
        displayed[0]['explanation'] = 'Stale displayed rationale'
        path.write_text(json.dumps(displayed))
        self.claim_data |= {'quizId': self.quiz_id, 'fingerprint': self.fingerprint(self.quiz_id), 'sessionId': 'explanation-divergent'}
        result = self.client.post('/api/study/session', json=self.claim_data, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        self.session = result.json['session']
        payload = self.payload(1) | {'sessionId': 'explanation-divergent', 'eventId': 'explanation-answer'}
        self.assertEqual(self.save(payload).status_code, 200)
        with closing(baseline.dlms.get_db()) as conn:
            row = conn.execute('SELECT id,question_uid FROM questions WHERE quiz_id=?', (self.quiz_id,)).fetchone()
            revision = baseline.study.question_revision(conn.cursor(), row['id'])
            before = list(conn.iterdump())
        original_bytes = path.read_bytes()
        payload |= {'position': 0, 'carrierFingerprint': self.claim_data['fingerprint']}
        self.assertEqual(self.client.post('/api/study/question-edit', json=payload, headers=self.headers).status_code, 409)
        payload |= {'editId': 'explanation-correction', 'questionUid': row['question_uid'], 'expectedRevision': revision,
                    'correction': {'question': 'Changed stem only', 'choices': [{'label': r['label'], 'text': r['text']} for r in displayed[0]['choices']], 'correct': ['A'], 'explanation': displayed[0]['explanation']}}
        self.assertEqual(self.status(payload)['state'], 'stale')
        self.assertEqual(self.client.post('/api/study/question-edit', json=payload, headers=self.headers).status_code, 409)
        self.assertEqual(path.read_bytes(), original_bytes)
        with closing(baseline.dlms.get_db()) as conn:
            self.assertEqual(before, list(conn.iterdump()))

    def test_single_real_choice_study_exam_valid_but_inline_editor_unavailable(self):
        item = self.choice()
        item['choices'] = item['choices'][:1]
        self.quiz_id, _ = self.publish(questions=[item], kind=None)
        self.claim_data |= {'quizId': self.quiz_id, 'fingerprint': self.fingerprint(self.quiz_id), 'sessionId': 'single-choice'}
        result = self.client.post('/api/study/session', json=self.claim_data, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        self.session = result.json['session']
        self.assertNotIn(0, self.session.get('editable_question_positions', []))
        payload = self.payload(1) | {'sessionId': 'single-choice', 'eventId': 'single-choice-answer'}
        self.assertEqual(self.save(payload).status_code, 200)
        with closing(baseline.dlms.get_db()) as conn, conn:
            # Reproduce old saved eligibility, not a changed answer or grade.
            manifest = json.loads(conn.execute("SELECT manifest_json FROM study_sessions WHERE id='single-choice'").fetchone()[0])
            manifest[0]['study_editable_source'] = True
            conn.execute("UPDATE study_sessions SET manifest_json=? WHERE id='single-choice'", (baseline.study.encode(manifest),))
            row = conn.execute('SELECT * FROM questions WHERE quiz_id=?', (self.quiz_id,)).fetchone()
            revision = baseline.study.question_revision(conn.cursor(), row['id'])
        self.assertNotIn(0, self.facts().get('editable_question_positions', []))
        payload |= {'position': 0, 'carrierFingerprint': self.claim_data['fingerprint']}
        self.assertEqual(self.client.post('/api/study/question-edit', json=payload, headers=self.headers).status_code, 409)
        correction = payload | {'editId': 'single-choice-correction', 'questionUid': row['question_uid'], 'expectedRevision': revision,
            'correction': {'question': 'Changed wording', 'choices': [{'label': 'A', 'text': 'Alpha'}], 'correct': ['A'], 'explanation': ''}}
        self.assertEqual(self.status(correction)['state'], 'stale')
        self.assertEqual(self.client.post('/api/study/question-edit', json=correction, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post('/api/study/finish', json=payload, headers=self.headers).status_code, 200)
        exam = self.client.post('/record_attempt', json={'quizId': self.quiz_id, 'attemptId': 'single-choice-exam',
            'fingerprint': self.fingerprint(self.quiz_id), 'mode': 'Exam', 'score': 1, 'total': 1, 'percent': 100,
            'responseDetails': [{'attemptQuestionNumber': 1, 'questionType': 'choice', 'selected': ['A'], 'wasCorrect': True}], 'missedDetails': []}, headers=self.headers)
        self.assertEqual(exam.status_code, 200, exam.json)
        with closing(baseline.dlms.get_db()) as conn:
            self.assertEqual(conn.execute("SELECT was_correct FROM study_responses WHERE session_id='single-choice'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT score FROM attempts WHERE id='single-choice-exam'").fetchone()[0], 1)

    def test_discard_requires_exact_positive_no_write_proof_and_archives(self):
        def verify():
            root = {"root": Path(baseline.dlms.APP_DATA_DIR)}
            authority = {"uuid": "test", "epoch": 7}
            with mock.patch("desktop.requests.read_manifest", return_value=authority):
                requests = PendingRequests(root, "synthetic", baseline.dlms, threading.RLock())
                envelope = {"kind": "study_question_edit", "payload": self.edit_payload,
                            "context": {"profile_uuid": "test", "epoch": 7}}
                before = self.facts()
                self.assertEqual(requests.status(envelope)["state"], "absent")
                requests.accept(envelope)
                active = requests._path("study_question_edit", self.edit_fields["editId"])
                original = active.read_bytes()
                with self.assertRaises(RecoveryFailure):
                    requests.discard_study_edit(envelope | {"payload": self.edit_payload | {"owner": "other-owner"}})
                with mock.patch.object(requests, "_source_journals", return_value=True):
                    self.assertEqual(requests.status(envelope)["state"], "unknown")
                    with self.assertRaises(RecoveryFailure):
                        requests.discard_study_edit(envelope)
                with closing(baseline.dlms.get_db()) as conn, conn:
                    conn.execute("UPDATE study_sessions SET owner='other-owner' WHERE id='native-continuation'")
                self.assertEqual(requests.status(envelope)["state"], "stale")
                with self.assertRaises(RecoveryFailure):
                    requests.discard_study_edit(envelope)
                with closing(baseline.dlms.get_db()) as conn, conn:
                    conn.execute("UPDATE study_sessions SET owner=? WHERE id='native-continuation'", (self.edit_payload["owner"],))
                self.assertEqual(active.read_bytes(), original)
                self.assertEqual(requests.discard_study_edit(envelope), {"ok": True, "discarded_unsaved": True})
                self.assertFalse(active.exists())
                archived = requests._rejected_edit_path(self.edit_fields["editId"])
                self.assertEqual(archived.read_bytes(), original)
                self.assertEqual(requests.status(envelope)["state"], "rejected")
                self.assertTrue(requests.discard_study_edit(envelope)["already_cleared"])
                with self.assertRaises(RecoveryFailure):
                    requests.accept(envelope)
                self.assertEqual(self.facts(), before)
        self.corrected(before_edit=verify)

    def test_committed_edit_cannot_be_discarded_only_acknowledged(self):
        authority = {"uuid": "test", "epoch": 7}
        with mock.patch("desktop.requests.read_manifest", return_value=authority):
            def retain():
                self.pending_requests = PendingRequests({"root": Path(baseline.dlms.APP_DATA_DIR)},
                    "synthetic", baseline.dlms, threading.RLock())
                self.envelope_for_edit = {"kind": "study_question_edit", "payload": self.edit_payload,
                                          "context": {"profile_uuid": "test", "epoch": 7}}
                self.pending_requests.accept(self.envelope_for_edit)
            self.corrected(before_edit=retain)
            self.assertEqual(self.pending_requests.status(self.envelope_for_edit)["state"], "committed")
            with self.assertRaises(RecoveryFailure):
                self.pending_requests.discard_study_edit(self.envelope_for_edit)
            self.assertEqual(self.pending_requests.count(), 1)
            self.assertTrue(self.pending_requests.acknowledge(self.envelope_for_edit)["ok"])
            self.assertEqual(self.pending_requests.count(), 0)

    def test_exact_edit_status_is_read_only_across_owner_takeover_and_publication(self):
        self.corrected()
        before = self.facts()
        verified = self.status(self.edit_payload)
        self.assertEqual(verified["state"], "committed")
        self.assertEqual(verified["assessment_revision"], self.edit_payload["assessmentRevision"])
        self.assertEqual(verified["continuation_fingerprint"], self.fingerprint(self.quiz_id))
        self.assertTrue(verified["owner_current"])
        self.assertEqual(self.status(self.edit_payload, pending=True)["state"], "unknown")
        self.assertEqual(self.status(self.edit_payload | {"generation": -1})["state"], "stale")
        self.assertEqual(self.status(self.edit_payload | {"correction": self.edit_payload["correction"] | {"explanation": "Different"}})["state"], "stale")
        self.assertEqual(self.facts(), before)
        with closing(baseline.dlms.get_db()) as conn, conn:
            conn.execute("UPDATE study_sessions SET owner='new-owner' WHERE id='native-continuation'")
        verified = self.status(self.edit_payload)
        self.assertEqual(verified["state"], "committed")
        self.assertFalse(verified["owner_current"])
        self.assertEqual(self.status(self.edit_payload | {"editId": "new-correction"})["state"], "stale")
        with closing(baseline.dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET explanation='Later edit' WHERE quiz_id=?", (self.quiz_id,))
        self.assertEqual(self.status(self.edit_payload)["state"], "unknown")

    def envelope(self, payload, carrier=None):
        return {"kind": "study", "payload": payload, "fingerprint": carrier or self.claim_data["fingerprint"]}

    def corrected_answer(self, sequence=2, correct=True):
        return self.payload(sequence, correct=correct) | {"questionOrdinal": 2}

    def test_old_and_new_carrier_continue_and_retry_preserving_history(self):
        actions, _, first = self.corrected()
        out, code = actions.accept(self.envelope(first))
        self.assertEqual(code, 200, out)
        self.assertTrue(out["already_recorded"])
        wrong = self.corrected_answer(correct=False)
        outcome, code = actions.accept(self.envelope(wrong))
        self.assertEqual(code, 200, outcome)
        self.assertFalse(outcome["already_recorded"])
        right = self.corrected_answer(3)
        outcome, code = actions.accept(self.envelope(right, self.fingerprint(self.quiz_id)))
        self.assertEqual(code, 200, outcome)
        self.assertFalse(outcome["already_recorded"])
        self.assertTrue(actions.accept(self.envelope(right))[0]["already_recorded"])
        self.assertEqual(self.finish(3).status_code, 200)
        self.assertFalse(self.facts()["observations"]["0"]["first"]["correct"])
        self.assertFalse(self.facts()["observations"]["1"]["first"]["correct"])
        self.assertEqual(actions.pending_summary()["count"], 0)

    def test_stale_carrier_owner_and_changed_actual_source_are_not_retained(self):
        actions, _, _ = self.corrected()
        event = self.corrected_answer()
        with self.assertRaises(RecoveryFailure):
            actions.accept(self.envelope(event, "sha256:" + "a" * 64))
        with self.assertRaises(RecoveryFailure):
            actions.accept(self.envelope(event | {"owner": "other"}))
        with closing(baseline.dlms.get_db()) as conn, conn:
            conn.execute("UPDATE questions SET explanation='Later independent edit' WHERE quiz_id=?", (self.quiz_id,))
        with self.assertRaises(RecoveryFailure):
            actions.accept(self.envelope(event))
        self.assertEqual(actions.pending_summary()["count"], 0)

    def test_v2_record_replays_after_restart_and_exact_ack(self):
        actions, authority, _ = self.corrected()
        event = self.corrected_answer()
        with mock.patch.object(baseline.dlms, "_persist_study_response", side_effect=RuntimeError("synthetic interrupted commit")):
            result, code = actions.accept(self.envelope(event))
            self.assertEqual(code, 202, result)
            self.assertTrue(result["retained"])
        path = actions._path("study", event["eventId"])
        record = actions._read(path)
        self.assertEqual(record["version"], 2)
        self.assertEqual(record["assessment_revision"], event["assessmentRevision"])
        self.assertEqual(record["fingerprint"], self.claim_data["fingerprint"])
        self.assertEqual(record["continuation_fingerprint"], self.fingerprint(self.quiz_id))
        restarted = DurableActions(actions.paths, actions.name, baseline.dlms)
        with mock.patch("desktop.recovery.read_manifest", return_value=authority):
            restarted.reconcile()
            result, code = restarted.accept(self.envelope(event))
        self.assertEqual(code, 200, result)
        self.assertTrue(result["already_recorded"])
        self.assertFalse(path.exists())

    def test_stale_and_corrupt_journals_never_replay(self):
        actions, authority, _ = self.corrected()
        event = self.corrected_answer()
        with mock.patch.object(baseline.dlms, "_persist_study_response", side_effect=RuntimeError("synthetic interrupted commit")):
            self.assertEqual(actions.accept(self.envelope(event))[1], 202)
        path = actions._path("study", event["eventId"])
        root = actions._read(path)
        tampered = root | {"continuation_fingerprint": "wrong"}
        tampered["record_hash"] = digest({k:v for k,v in tampered.items() if k != "record_hash"})
        path.write_text(json.dumps(tampered))
        with self.assertRaises(RecoveryFailure):
            actions._read(path)
        path.write_text(json.dumps(root))
        entry = next(e for e in baseline.dlms.load_registry() if e["id"] == self.quiz_id)
        _, filename = baseline.dlms._quiz_artifact_names(entry)
        with (Path(baseline.dlms.DATA_FOLDER) / filename).open("ab") as f:
            f.write(b" ")
        with mock.patch("desktop.recovery.read_manifest", return_value=authority):
            actions.reconcile()
        self.assertFalse(path.exists())
        self.assertTrue((actions.quarantine / path.name).exists())
        self.assertNotIn("1", self.facts()["answers"])

    def test_local_policy_remains_fail_closed(self):
        actions, _, _ = self.corrected()
        with mock.patch.dict("os.environ", {"DLMS_DESKTOP_PROFILE": "/owned/synthetic"}):
            with self.assertRaises(RecoveryFailure):
                actions.accept(self.envelope(self.corrected_answer()))
            self.assertEqual(self.edit().status_code, 409)
        self.assertEqual(actions.pending_summary()["count"], 0)
