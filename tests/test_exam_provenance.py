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

    def edit(self, *, stem='New stem', texts=('O', 'I', 'X'), key='AB', title_only=False):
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
        if title_only:
            self.assertEqual(self.original, self.fingerprint(self.quiz))
        else:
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

    def test_unversioned_misses_cannot_prove_the_wording_seen_in_an_old_tab(self):
        for attempt in ('old1', 'old2'):
            data = self.payload(attempt)
            del data['fingerprint']
            self.assertEqual(self.submit(data).status_code, 200)
        with closing(dlms.get_db()) as db, db:
            for row in db.execute("SELECT id,response_json FROM learning_events WHERE event_type='exam_answer'").fetchall():
                payload = json.loads(row['response_json'])
                legacy = {key: payload[key] for key in ('question_number', 'question_type', 'selected')}
                db.execute('UPDATE learning_events SET response_json=? WHERE id=?', (json.dumps(legacy), row['id']))
        # Old releases saved the choices at submit time. Even a perfect match
        # can describe an edit made after the learner opened the Exam.
        before = self.records()
        result = self.diagnostics()
        self.assertEqual(result['questions'][0]['evidence'], 0)
        self.assertEqual(result['summary']['excluded_exam_answers'], 2)
        self.assertEqual(result['confusions'], [])
        self.assertEqual(self.client.get('/api/attempts/old1').json['percent'], 0)
        miss, = self.client.get('/api/missed_questions?attempt=old1').json
        self.assertIn('Gamma', miss['selected_text'])
        self.assertIn('Beta', miss['correct_text'])
        self.assertEqual(self.records(), before)

        # Neither the threshold nor the frequency should include the old rows.
        for count, attempt in enumerate(('new1', 'new2'), start=1):
            self.assertEqual(self.submit(self.payload(attempt)).status_code, 200)
            result = self.diagnostics()
            self.assertEqual(result['questions'][0]['evidence'], count)
            self.assertEqual(result['summary']['excluded_exam_answers'], 2)
            if count == 1:
                self.assertEqual(result['confusions'], [])
            else:
                pair, = result['confusions']
                self.assertEqual((pair['selected_text'], pair['correct_text'], pair['count']),
                                 ('Gamma', 'Beta', 2))

        with closing(dlms.get_db()) as db, db:
            db.execute("UPDATE missed_questions SET choices_text=NULL WHERE attempt_id='old1'")
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 2)
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 2)
        self.edit()
        self.assertEqual(self.diagnostics()['questions'][0]['evidence'], 0)
        before = self.records()
        stale = self.payload('legacy-tab')
        del stale['fingerprint']
        self.assertEqual(self.submit(stale).status_code, 409)
        self.assertEqual(self.records(), before)

    def test_current_exam_estimates_follow_the_question_not_the_quiz_title(self):
        for index in range(3):
            self.assertEqual(self.submit(self.payload(f'original-{index}')).status_code, 200)

        def check(expected):
            before = self.records()
            self.assertEqual(self.client.get('/api/review-schedule').json['questions'][0]['responses'], expected)
            with closing(dlms.get_db()) as db:
                self.assertEqual(dlms._adaptive_study_candidates(db.cursor())[0]['evidence'], expected)
            self.assertEqual(self.diagnostics()['questions'][0]['evidence'], expected)
            self.assertEqual(self.records(), before)

        # Retitling and reformatting the exported JSON leave the assessment alone.
        check(3)
        self.edit(stem='Review this question.', texts=('Alpha', 'Beta', 'Gamma'), title_only=True)
        entry, = dlms.load_registry()
        artifact = Path(dlms.DATA_FOLDER) / dlms._quiz_artifact_names(entry)[1]
        artifact.write_text(json.dumps(json.loads(artifact.read_bytes()), indent=4, sort_keys=True))
        check(3)

        # The same labels now mean something different, even with the same key.
        self.edit(stem='Review this question.', texts=('Beta', 'Alpha', 'Gamma'))
        check(0)
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 3)
        fresh = self.payload('fresh')
        fresh.update(fingerprint=self.fingerprint(self.quiz), missedDetails=[dict(attemptQuestionNumber=1)])
        self.assertEqual(self.submit(fresh).status_code, 200)
        check(1)
        self.edit(stem='Review this question.', texts=('Beta', 'Alpha', 'Gamma'), key='AC')
        check(0)
        self.assertEqual(self.client.get('/api/learning-profile').json['activity']['exam_answers'], 4)

    def test_generated_exam_needs_the_same_source_and_answer_choices(self):
        with closing(dlms.get_db()) as db:
            source = db.execute('SELECT id FROM questions WHERE quiz_id=?', (self.quiz,)).fetchone()[0]
            item = dlms._question_payload_from_db(db.cursor(), source)
        # A mixed quiz adds provenance to the copy without changing the answer.
        item.update(source_number=17, composition_sources=[{'title': 'Exam revision'}],
                    concepts=['Copy-only tag'])
        copy, _ = self.publish('Generated mix', [item], kind='mixed_quiz')
        data = self.payload('mixed')
        data.update(quizId=copy, fingerprint=self.fingerprint(copy))
        self.assertEqual(self.submit(data).status_code, 200)

        def schedule():
            return self.client.get('/api/review-schedule').json['questions']

        # The copy's extra tags cannot turn into a topic that has no source.
        topics = self.client.get('/api/learning-intelligence/topics').json['topics']
        self.assertFalse(any(t['evidence'] for t in topics if t['name'] == 'Copy-only tag'))
        self.assertEqual([q['responses'] for q in schedule()], [1])
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 0)

        # The generated quiz still has its old revision when the source changes.
        self.edit(stem='Review this question.', texts=('Alpha', 'Beta', 'Changed'))
        self.assertEqual([q['responses'] for q in schedule()], [0])
        self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 1)
        self.assertEqual(self.client.get('/api/attempts/mixed').json['percent'], 0)

    def test_deleted_source_cannot_be_replaced_by_an_identical_looking_quiz(self):
        with closing(dlms.get_db()) as db:
            source = db.execute('SELECT id FROM questions WHERE quiz_id=?', (self.quiz,)).fetchone()[0]
            item = dlms._question_payload_from_db(db.cursor(), source)
        copy, _ = self.publish('Generated practice', [item], kind='smart_review')
        data = self.payload('orphan')
        data.update(quizId=copy, fingerprint=self.fingerprint(copy))
        self.assertEqual(self.submit(data).status_code, 200)
        self.assertEqual(self.diagnostics()['summary']['questions_with_evidence'], 1)
        self.publish('Different source', [item], kind=None)
        with closing(dlms.get_db()) as db, db:
            db.execute('DELETE FROM questions WHERE id=?', (source,))
        before = self.records()
        self.assertEqual(self.diagnostics()['summary']['questions_with_evidence'], 0)
        self.assertEqual(self.client.get('/api/review-schedule').json['questions'][0]['responses'], 0)
        self.assertEqual(self.client.get('/api/attempts/orphan').json['percent'], 0)
        self.assertEqual(self.records(), before)

    def test_unverifiable_exam_payloads_never_become_current_evidence(self):
        self.assertEqual(self.submit(self.payload('legacy')).status_code, 200)
        # A Study contract marker in a damaged Exam must not bypass the Exam check.
        for raw in ('{', '[]', '{}', '{"question_revision":null}', '{"contract":2,"sequence":"bad"}'):
            with self.subTest(raw=raw):
                with closing(dlms.get_db()) as db, db:
                    db.execute("UPDATE learning_events SET response_json=? WHERE event_type='exam_answer'", (raw,))
                self.assertEqual(self.diagnostics()['summary']['excluded_exam_answers'], 1)
                self.assertEqual(self.client.get('/api/review-schedule').json['questions'][0]['responses'], 0)
