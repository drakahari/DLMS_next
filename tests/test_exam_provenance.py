"""Historical exam evidence and browser submissions across quiz edits."""

from contextlib import closing
import json
from pathlib import Path
import unittest
from unittest import mock

from tests import test_generated_practice_lifecycle as lifecycle
from tests.test_generated_practice_lifecycle import dlms


class ExamProvenanceTests(unittest.TestCase):
    choice = staticmethod(lifecycle.GeneratedPracticeLifecycleTests.choice)
    publish = lifecycle.GeneratedPracticeLifecycleTests.publish
    fingerprint = lifecycle.GeneratedPracticeLifecycleTests.fingerprint

    def setUp(self):
        lifecycle.GeneratedPracticeLifecycleTests.setUp(self)
        portal = Path(dlms.PORTAL_CONFIG)
        portal.rmdir()
        portal.write_text('{}')
        question = self.choice(multi=True)
        question['correct'] = ['A', 'B']
        self.quiz, _ = self.publish('Exam revision', [question], kind=None)
        self.original = self.fingerprint(self.quiz)

    def payload(self, attempt):
        return dict(
            quizId=self.quiz, attemptId=attempt, mode='Exam', score=0, total=1,
            percent=0, fingerprint=self.original, answerEncoding='choice-labels-v1',
            responseDetails=[dict(attemptQuestionNumber=1, questionType='choice',
                                  wasCorrect=False, selected=['A', 'C'])],
            missedDetails=[dict(attemptQuestionNumber=1, question='Review this question.',
                                choices=[dict(label=c['label'], text=c['text'])
                                         for c in self.choice()['choices']],
                                correctLetters=['A', 'B'], selectedLetters=['A', 'C'])],
        )

    def submit(self, data):
        return self.client.post('/record_attempt', json=data, headers=self.headers)

    def edit(self, *, stem='New stem', texts=('O', 'I', 'X'), key='AB'):
        with closing(dlms.get_db()) as db:
            qid = db.execute('SELECT id FROM questions WHERE quiz_id=?', (self.quiz,)).fetchone()[0]
            form = {'quiz_title': 'Updated title', 'exam_minutes': '90', f'question_{qid}': stem}
            rows = db.execute('SELECT id,label FROM choices WHERE question_id=? ORDER BY label', (qid,))
            for (cid, label), text in zip(rows, texts, strict=True):
                form[f'choice_{cid}'] = text
                if label in key:
                    form[f'correct_{cid}'] = 'on'
        saved = self.client.post(f'/edit_quiz/{self.quiz}', data=form, headers=self.headers)
        self.assertEqual(saved.status_code, 302)
        self.assertNotEqual(self.original, self.fingerprint(self.quiz))

    def diagnostics(self):
        return self.client.get('/api/learning-diagnostics').json

    def records(self):
        with closing(dlms.get_db()) as db:
            return list(db.iterdump())

    def test_stale_stem_and_missing_artifact_rejected_before_writes(self):
        data = self.payload('stale')
        self.edit(texts=('Alpha', 'Beta', 'Gamma'))
        for fingerprint in (self.original, None, self.fingerprint(self.quiz)):
            with self.subTest(fingerprint=fingerprint):
                if fingerprint == self.fingerprint(self.quiz):
                    dlms.save_registry([])
                before = self.records()
                response = self.submit({**data, 'fingerprint': fingerprint})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json['code'], 'exam_source_changed')
                self.assertEqual(self.records(), before)

    def test_exact_acknowledgement_after_key_change_and_conflicting_retry(self):
        data = self.payload('retry')
        self.assertEqual(self.submit(data).status_code, 200)
        self.assertTrue(self.submit(data).json['already_recorded'])
        self.edit(key='AC')
        before = self.records()
        self.assertTrue(self.submit(data).json['already_recorded'])
        self.assertNotEqual(self.submit({**data, 'timeRemaining': 1}).status_code, 200)
        self.assertEqual(self.records(), before)

    def test_legacy_choice_key_change_rejected_even_if_selection_is_still_wrong(self):
        old = self.payload('prior-tab')
        del old['fingerprint']
        self.edit(stem='Review this question.', texts=('Alpha', 'Beta', 'Gamma'), key='BC')
        before = self.records()
        self.assertEqual(self.submit(old).status_code, 409)
        self.assertEqual(self.records(), before)

    def test_new_request_for_changed_key_does_not_use_existing_receipt(self):
        self.assertEqual(self.submit(self.payload("prior")).status_code, 200)
        self.edit(key="AC")
        before = self.records()
        response = self.submit(self.payload("other"))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.records(), before)

    def test_title_metadata_can_change_during_retry(self):
        data = self.payload("renamed")
        self.assertEqual(self.submit({**data, "quizTitle": "Before"}).status_code, 200)
        self.assertTrue(self.submit({**data, "quizTitle": "After"}).json["already_recorded"])

    def test_desktop_envelope_preserves_durable_retry_and_diagnostics(self):
        from desktop.recovery import DurableActions

        actions = DurableActions({"root": Path(dlms.APP_DATA_DIR)}, "synthetic", dlms)
        data = self.payload('desktop')
        envelope = dict(kind="exam", fingerprint=data.pop("fingerprint"), payload=data)
        with mock.patch.object(actions, "_manifest", return_value={"uuid": "test", "epoch": 1}):
            result, status = actions.accept(envelope)
            self.assertEqual(status, 200, result)
            before = self.records()
            retry, status = actions.accept(envelope)
            self.assertTrue(retry["already_recorded"])
            self.assertEqual(self.records(), before)
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 1)
        self.edit()
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 0)

    def test_receipt_alone_cannot_acknowledge_removed_answer_evidence(self):
        data = self.payload('lost')
        self.assertEqual(self.submit(data).status_code, 200)
        with closing(dlms.get_db()) as db, db:
            db.execute("DELETE FROM learning_events WHERE event_type='exam_answer'")
        before = self.records()
        self.assertEqual(self.submit(data).status_code, 400)
        self.assertEqual(self.records(), before)
        self.edit()
        before = self.records()
        self.assertEqual(self.submit(data).status_code, 400)
        self.assertEqual(self.records(), before)

    def test_no_relabeling_after_edit_and_new_evidence_still_counts(self):
        for attempt in ('first', 'second'):
            self.assertEqual(self.submit(self.payload(attempt)).status_code, 200)
        self.assertEqual(self.diagnostics()['confusions'][0]['selected_text'], 'Gamma')
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 0)
        self.edit()
        self.assertEqual(self.diagnostics()['confusions'], [])
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 2)
        self.assertEqual(self.diagnostics()['summary']['questions_with_evidence'], 0)
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 0)
        self.assertEqual(self.client.get('/api/attempts/first').json['percent'], 0)
        miss = self.client.get('/api/missed_questions?attempt=first').json[0]
        self.assertIn('Gamma', miss['selected_text'])
        self.assertIn('Beta', miss['correct_text'])
        for attempt in ('third', 'fourth'):
            data = self.payload(attempt)
            data['fingerprint'] = self.fingerprint(self.quiz)
            data['missedDetails'] = [dict(attemptQuestionNumber=1)]
            self.assertEqual(self.submit(data).status_code, 200)
        pair, = self.diagnostics()['confusions']
        self.assertEqual((pair['selected_text'], pair['correct_text'], pair['count']), ('X', 'I', 2))

    def test_unversioned_history_requires_matching_saved_context(self):
        for attempt in ('old1', 'old2'):
            data = self.payload(attempt)
            del data['fingerprint']
            self.assertEqual(self.submit(data).status_code, 200)
        with closing(dlms.get_db()) as db, db:
            for row in db.execute("SELECT id,response_json FROM learning_events WHERE event_type='exam_answer'").fetchall():
                payload = json.loads(row['response_json'])
                legacy = {key: payload[key] for key in ('question_number', 'question_type', 'selected')}
                db.execute('UPDATE learning_events SET response_json=? WHERE id=?', (json.dumps(legacy), row['id']))
        self.assertEqual(self.diagnostics()['confusions'][0]['count'], 2)
        with closing(dlms.get_db()) as db, db:
            db.execute("UPDATE missed_questions SET choices_text=NULL WHERE attempt_id='old1'")
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 1)
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 1)
        self.edit()
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 0)
        before = self.records()
        stale = self.payload('legacy-tab')
        del stale['fingerprint']
        self.assertEqual(self.submit(stale).status_code, 409)
        self.assertEqual(self.records(), before)
