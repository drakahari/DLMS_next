"""Real pack-generator regressions; no historical quiz repair or migration."""
from contextlib import closing
import copy
import json
import os
from pathlib import Path
import unittest
from unittest import mock
import zipfile

from tests import test_study_sessions as foundation

dlms = foundation.dlms
PACK_ID = 'workflow_audit_it_20261018'
FIXTURE = Path(__file__).parent / 'fixtures/hotspot-preservation/synthetic-pack.zip'


class HotspotPreservationTests(unittest.TestCase):
    setUp = foundation.StudySessionTests.setUp
    publish = foundation.StudySessionTests.publish
    fingerprint = foundation.StudySessionTests.fingerprint
    choice = staticmethod(foundation.StudySessionTests.choice)

    def pack_quiz(self):
        root = Path(dlms.APP_DATA_DIR)
        for name in ('CONTENT_PACK_FOLDER', 'CONTENT_PACK_STAGING_FOLDER'):
            path = root / name.lower()
            path.mkdir(exist_ok=True)
            patch = mock.patch.object(dlms, name, str(path))
            patch.start(); self.addCleanup(patch.stop)
        with zipfile.ZipFile(FIXTURE) as archive:
            archive.extractall(dlms.CONTENT_PACK_FOLDER)  # trusted, committed synthetic fixture
        response = self.client.post('/study-packs/image/generate', data={
            'pack_id': PACK_ID, 'dataset_id': 'lab_targets',
        }, headers=self.headers)
        self.assertEqual(response.status_code, 302)
        entry = next(e for e in dlms.load_registry() if response.location.endswith(e['html']))
        path = Path(dlms.DATA_FOLDER, dlms._quiz_artifact_names(entry)[1])
        payload = json.loads(path.read_bytes())
        self.assertEqual({q['target']['type'] for q in payload}, {'circle', 'polygon'})
        return entry, path, payload

    def database(self):
        with closing(dlms.get_db()) as conn:
            return '\n'.join(conn.iterdump())

    def mark(self, qid, indexes=(0, 1)):
        fingerprint = self.fingerprint(qid)
        context = self.client.post('/api/review-marks/context', json={
            'quiz_id': qid, 'fingerprint': fingerprint,
        }, headers=self.headers)
        self.assertEqual(context.status_code, 200, context.json)
        import uuid
        data = dict(action='mark', request_id=uuid.uuid4().hex, quiz_id=qid,
                    fingerprint=fingerprint, generation=context.json['generation'],
                    revision=context.json['revision'],
                    assessment_revision=context.json['assessment_revision'],
                    indexes=list(indexes), marked=True)
        result = self.client.post('/api/review-marks/save', json=data, headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json, self.client.post('/api/review-marks/save', json=data, headers=self.headers).json)
        return data

    def test_hotspot_surrogates_excluded_from_all_generated_practice(self):
        """Use the actual source pack and all six generators, plus Exam Plans."""
        from dlms.services import exam_plans as plans, quiz_composition
        from datetime import datetime, timezone
        entry, path, payload = self.pack_quiz()
        original_bytes = path.read_bytes()
        hid = entry['id']
        self.mark(hid)  # Direct source spatial marks remain supported.
        ordinary, _ = self.publish(title='One real choice', questions=[{
            'type': 'choice', 'number': 1, 'question': 'A single real choice?',
            'concepts': payload[0]['concepts'],
            'choices': [{'label': 'A', 'text': 'Yes', 'is_correct': True}],
        }], kind=None)
        with closing(dlms.get_db()) as conn, conn:
            cur = conn.cursor()
            hotspot_ids = {r[0] for r in cur.execute('SELECT id FROM questions WHERE quiz_id=?', (hid,))}
            hot_id = min(hotspot_ids)
            valid_id = cur.execute('SELECT id FROM questions WHERE quiz_id=?', (ordinary,)).fetchone()[0]
            other_id = cur.execute('SELECT id FROM questions WHERE quiz_id=?', (self.quiz_id,)).fetchone()[0]
            concept_id = cur.execute('SELECT concept_id FROM question_concepts WHERE question_id=?', (hot_id,)).fetchone()[0]
            for qid, quiz in ((hot_id, hid), (valid_id, ordinary)):
                for index in range(3):
                    cur.execute("INSERT INTO learning_events(event_type,quiz_id,question_id,session_id,mode,was_correct,occurred_at) VALUES('study_answer',?,?,?,'Study',0,'2026-10-01T12:00:00+00:00')", (quiz, qid, f'synthetic-{qid}-{index}'))
            catalog = quiz_composition.build_mixed_quiz_catalog(cur, dlms.load_registry())
            allowed = {row['question_id'] for row in catalog}
            self.assertFalse(hotspot_ids & allowed)
            self.assertIn(valid_id, allowed)
            self.assertFalse(hotspot_ids & {c['question_id'] for c in dlms._adaptive_study_candidates(cur)})
            schedule = dlms._review_schedule_payload(cur)
            self.assertEqual(schedule['question_summary']['unsupported_hotspots'], 2)
            self.assertFalse(hotspot_ids & {c['question_id'] for c in schedule['questions']})
            config = {**plans.DEFAULTS, 'name': 'Synthetic plan', 'exam_date': '2027-01-30',
                'calendar_timezone': 'America/Chicago', 'folders': ['uncategorized'], 'weekdays': list(range(7))}
            report = plans.summary(cur, dict(config=config, revision=0, snapshot={}), **dlms._exam_plan_options(cur))
            self.assertEqual(report['stats']['unavailable'], 2)
            self.assertEqual(report['stats']['eligible'], 2)
            self.assertFalse(hotspot_ids & {c['question_id'] for c in report['candidates']})
            conn.commit()  # finish synthetic fixture inserts before starting plan authority
            pid = plans.save(conn, config, generation=plans.state(cur)['generation'], known_folders=['uncategorized'],
                snapshot=report['snapshot'], active=True, expected_dashboard=plans.dashboard_selection(cur))
            report = plans.summary(cur, plans.get(cur, pid), **dlms._exam_plan_options(cur))
            history_before = list(map(tuple, cur.execute('SELECT * FROM learning_events ORDER BY id')))
        before = {e['id'] for e in dlms.load_registry()}
        refused = self.client.post('/quiz-composer/create', data={'title': 'No surrogate', 'question_ids': [str(other_id), str(hot_id)]}, headers=self.headers)
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(before, {e['id'] for e in dlms.load_registry()})
        routes = [
            ('/quiz-composer/create', {'title': 'Valid mix', 'question_ids': [str(valid_id), str(other_id)]}),
            ('/adaptive-study/generate', {'question_count': 20}),
            ('/smart-review/generate', {'question_count': 20}),
            ('/concept-review/generate', {'question_count': 20, 'concept_id': concept_id}),
            ('/spaced-review/generate', {'question_count': 20, 'scope': 'due'}),
            ('/native-spaced-review/generate', {'question_count': 20}),
        ]
        def verify(url):
            generated = next(e for e in dlms.load_registry() if url.endswith(e['html']))
            items = json.loads(Path(dlms.DATA_FOLDER, dlms._quiz_artifact_names(generated)[1]).read_text())
            self.assertTrue(items)
            self.assertTrue(any(q.get('question') == 'A single real choice?' for q in items))
            self.assertFalse(any(q.get('question', '').endswith('[Image hotspot]') for q in items))
        for route, data in routes:
            with self.subTest(route=route):
                response = self.client.post(route, data=data, headers=self.headers)
                self.assertEqual(response.status_code, 302, response.data[:300])
                verify(response.location)
        plan_response = self.client.post(f'/api/exam-plans/{pid}/generate', json={
            'request_id': 'synthetic-hotspot-plan-0001', 'revision': report['plan']['revision'],
            'generation': report['generation'], 'fingerprint': report['fingerprint'], 'mode': 'focused', 'count': 20,
        }, headers=self.headers)
        self.assertEqual(plan_response.status_code, 200, plan_response.json)
        verify(plan_response.json['url'])
        with closing(dlms.get_db()) as conn:
            self.assertEqual(history_before, list(map(tuple, conn.execute('SELECT * FROM learning_events ORDER BY id'))))
        self.assertEqual(path.read_bytes(), original_bytes)
        self.assertEqual(self.client.post('/api/review-marks/context', json={'quiz_id': hid, 'fingerprint': self.fingerprint(hid)}, headers=self.headers).status_code, 200)
        # Even if a caller bypasses selection the final publisher rejects the
        # reserved marker; previously saved/direct spatial quizzes are untouched.
        with self.assertRaisesRegex(ValueError, 'Image hotspots'):
            dlms._publish_quiz('Invalid generated copy', [{'type': 'choice', 'number': 1,
                'question': 'Find target [Image hotspot]', 'choices': [{'label': 'A', 'text': 'Target', 'is_correct': True}]}],
                generation_kind='adaptive_study')

    def test_actual_image_pack_marks_and_rebuild_preserve_exact_runtime_and_database(self):
        entry, path, payload = self.pack_quiz()
        self.mark(entry['id'])
        before, records = path.read_bytes(), self.database()
        registry = copy.deepcopy(dlms.load_registry())
        result = dlms._rebuild_registered_quiz_artifacts()
        self.assertEqual(result['failed'], [], result)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.database(), records)
        self.assertEqual(dlms.load_registry(), registry)
        self.assertEqual(self.client.get('/quizzes/' + entry['html']).status_code, 200)
        self.assertEqual(json.loads(path.read_bytes()), payload)

    def test_actual_pack_rebuild_without_marking_preserves_spatial_assessment(self):
        entry, path, payload = self.pack_quiz()
        before = path.read_bytes()
        result = dlms._rebuild_registered_quiz_artifacts()
        self.assertEqual(result['failed'], [], result)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(json.loads(path.read_bytes()), payload)

    def exam(self, entry, questions, attempt_id, answers):
        details = []
        for ordinal, question in enumerate(questions, 1):
            point, correct = answers[question['target']['type']]
            details.append(dict(attemptQuestionNumber=ordinal, questionType='hotspot',
                                selected=point, wasCorrect=correct))
        score = sum(item['wasCorrect'] for item in details)
        return dict(quizId=entry['id'], attemptId=attempt_id, mode='Exam',
                    score=score, total=2, percent=score * 50,
                    responseDetails=details, missedDetails=[])

    def post_exam(self, data, expected=200):
        response = self.client.post('/record_attempt', json=data, headers=self.headers)
        self.assertEqual(response.status_code, expected, response.json)
        return response.json

    def test_exam_rejects_forged_hotspot_grades_and_choice_surrogate(self):
        entry, path, questions = self.pack_quiz()
        before = self.database()
        cases = [(dict(x=0, y=1), True), (dict(x=.25, y=.5), False),
                 (None, True), ([dict(x=.25, y=.5)], True)]
        for index, (point, claimed) in enumerate(cases):
            with self.subTest(point=point):
                data = self.exam(entry, questions, f'forged-{index}', {
                    'circle': (point, claimed), 'polygon': (None, False)})
                self.post_exam(data, 400)
        data = self.exam(entry, questions, 'surrogate', {
            'circle': (None, True), 'polygon': (None, True)})
        for response in data['responseDetails']:
            response.update(questionType='choice', selected=['A'])
        self.post_exam(data, 400)
        self.assertEqual(self.database(), before)

    def test_exam_saved_grade_and_missed_review_use_the_same_saved_targets(self):
        entry, path, questions = self.pack_quiz()
        circle = next(i for i, q in enumerate(questions, 1) if q['target']['type'] == 'circle')
        polygon = 3 - circle
        outside = dict(x=1, y=0)
        for attempt, point in [('outside', outside), ('unanswered', None)]:
            data = self.exam(entry, questions, attempt, {
                'circle': (dict(x=.25, y=.5), True), 'polygon': (point, False)})
            # Use runtime ordinals even if responses arrive out of order.
            data['responseDetails'].reverse()
            if point:
                data['missedDetails'] = [dict(attemptQuestionNumber=polygon, questionType='hotspot',
                    hotspot=dict(selected=point, target=dict(type='circle', x=1, y=0, radius=.1),
                                 targetLabel='Untrusted', imageUrl='/wrong'))]
            self.post_exam(data)
            self.assertTrue(self.post_exam(data)['already_recorded'])
            summary = self.client.get('/api/attempts/' + attempt).json
            self.assertEqual((summary['score'], summary['total'], summary['percent']), (1, 2, 50))
            missed = self.client.get('/api/missed_questions?attempt=' + attempt).json
            self.assertEqual([item['attempt_question_number'] for item in missed], [polygon])
            question = questions[polygon - 1]
            snapshot = missed[0]['response_data']
            self.assertEqual(snapshot['selected'], point)
            self.assertEqual(snapshot['target'], question['target'])
            self.assertEqual(snapshot['targetLabel'], question['target_label'])
            self.assertEqual(snapshot['imageUrl'], question['image_url'])
            self.assertEqual(missed[0]['selected_text'], 'Image location selected' if point else '[No answer]')
        before = self.database()
        questions[circle - 1]['target']['x'] = .8
        path.write_text(json.dumps(questions))
        self.assertTrue(self.post_exam(data)['already_recorded'])
        self.post_exam(dict(data, attemptId='new-answer'), 400)
        data['responseDetails'][0]['selected'] = dict(x=.01, y=.01)
        self.post_exam(data, 400)
        self.assertEqual(self.database(), before)

    def test_exam_uses_unrounded_circle_boundary_and_saves_both_misses(self):
        entry, path, questions = self.pack_quiz()
        circle = next(q for q in questions if q['target']['type'] == 'circle')
        circle['target']['radius'] = .1199999
        path.write_text(json.dumps(questions))
        # This point would be marked correct if the radius were rounded to six places.
        data = self.exam(entry, questions, 'precision', {
            'circle': (dict(x=.37, y=.5), False), 'polygon': (None, False)})
        self.post_exam(data)
        self.assertEqual(self.client.get('/api/attempts/precision').json['score'], 0)
        missed = self.client.get('/api/missed_questions?attempt=precision').json
        self.assertEqual([m['attempt_question_number'] for m in missed], [1, 2])
        self.assertEqual([m['response_data']['target'] for m in missed],
                         [q['target'] for q in questions])

    def test_exam_rejects_invalid_or_misaligned_registered_geometry(self):
        entry, path, questions = self.pack_quiz()
        data = self.exam(entry, questions, 'unsafe', {
            'circle': (dict(x=.25, y=.5), True), 'polygon': (None, False)})
        before = self.database()
        invalid = copy.deepcopy(questions)
        invalid[0]['target'] = dict(type='circle', x=True, y=.5, radius=.1)
        path.unlink()
        self.post_exam(data, 400)
        for contents in ('{', json.dumps(questions[::-1]), json.dumps(invalid)):
            with self.subTest(contents=contents[:20]):
                path.write_text(contents)
                self.post_exam(data, 400)
        self.assertEqual(self.database(), before)

    def test_exam_mixed_multi_select_and_hotspot(self):
        self.pack_quiz()
        dataset = dlms.load_content_pack_image_dataset(PACK_ID, 'lab_targets')
        dataset['questions'] = [dict(type='hotspot', question='Find blue',
                                     image_id='lab_diagram', hotspot_id='blue_circle')]
        with dlms.app.test_request_context():
            runtime, saved = dlms._quiz_dataset_runtime(PACK_ID, dataset)
        multi = dict(self.choice(multi=True), number=2)
        qid, _ = dlms._publish_quiz('Mixed Exam', runtime + [multi], saved + [multi])
        data = dict(quizId=qid, attemptId='mixed', mode='Exam', score=1, total=2, percent=50,
                    responseDetails=[
                        dict(attemptQuestionNumber=1, questionType='hotspot',
                             selected=dict(x=0, y=0), wasCorrect=False),
                        dict(attemptQuestionNumber=2, questionType='choice',
                             selected=['B', 'A'], wasCorrect=True)])
        self.post_exam(data)
        missed = self.client.get('/api/missed_questions?attempt=mixed').json
        self.assertEqual([item['attempt_question_number'] for item in missed], [1])
        data['responseDetails'][1]['selected'] = ['A']
        self.post_exam(dict(data, attemptId='partial'), 400)

    def save_hotspot_history(self, qid, payload):
        claim = dict(quizId=qid, sessionId='hotspot-history', owner='hotspot-owner',
                     generation=self.generation, fingerprint=self.fingerprint(qid), variants={})
        response = self.client.post('/api/study/session', json=claim, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        session = response.json['session']
        details = []
        for ordinal, question in enumerate(payload, 1):
            point = {'x': .25 if question['target']['type'] == 'circle' else .75, 'y': .5}
            event = dict(contract=2, quizId=qid, sessionId=claim['sessionId'], owner=claim['owner'],
                         generation=self.generation, assessmentRevision=session['assessment_revision'],
                         eventId=f'hotspot-event-{ordinal}', sequence=ordinal, questionOrdinal=ordinal,
                         questionType='hotspot', selected=point, wasCorrect=True, kind='response')
            result = self.client.post('/api/learning-events/study-response', json=event, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.json)
            details.append(dict(attemptQuestionNumber=ordinal, questionType='hotspot', selected=point, wasCorrect=True))
        attempt = dict(quizId=qid, attemptId='hotspot-exam', score=2, total=2, percent=100,
                       mode='Exam', startedAt='2026-10-18T10:00:00+00:00',
                       completedAt='2026-10-18T10:01:00+00:00', timeRemaining=60,
                       sessionId='hotspot-exam-session', responseDetails=details, missedDetails=[])
        saved = self.client.post('/record_attempt', json=attempt, headers=self.headers)
        self.assertEqual(saved.status_code, 200, saved.json)
        return claim, event

    def test_saved_study_exam_mark_identity_grading_and_resume_survive_rebuild(self):
        entry, path, payload = self.pack_quiz()
        claim, event = self.save_hotspot_history(entry['id'], payload)
        self.mark(entry['id'])
        raw, records = path.read_bytes(), self.database()
        for _ in range(2):
            self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [])
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(self.database(), records)
        # A new HTTP client/SQLite connection reopens the original session;
        # separate-process/browser reopen is covered by the packaged exercise.
        client = dlms.app.test_client()
        from tests.csrf_test_utils import csrf_headers
        resumed = client.post('/api/study/session', json=claim, headers=csrf_headers(client))
        self.assertEqual(resumed.status_code, 200, resumed.json)
        self.assertEqual(resumed.json['session']['id'], claim['sessionId'])
        self.assertEqual(resumed.json['session']['reviewed'], 2)
        self.assertEqual(client.post('/api/learning-events/study-response', json=event,
                                    headers=csrf_headers(client)).status_code, 200)
        from dlms.services.study_sessions import hotspot_result
        for question in payload:
            target = question['target']
            self.assertTrue(hotspot_result({'x': .25 if target['type']=='circle' else .75, 'y': .5}, target))
            self.assertFalse(hotspot_result({'x': .01, 'y': .01}, target))

    def test_absent_corrupt_degraded_or_invalid_authority_is_refused_per_item(self):
        entry, path, payload = self.pack_quiz()
        html = Path(dlms.QUIZ_FOLDER, entry['html'])
        original, previous_html, records = path.read_bytes(), html.read_bytes(), self.database()
        invalid_target = copy.deepcopy(payload)
        invalid_target[0]['target'] = {'type':'circle', 'x':2, 'y':.5, 'radius':.1}
        degraded = copy.deepcopy(payload)
        degraded[0] = {'type':'choice', 'question':payload[0]['question']+' [Image hotspot]',
                       'choices':[dict(label='A', text=payload[0]['target_label'], is_correct=True)]}
        changed_media = copy.deepcopy(payload)
        changed_media[0]['image_alt'] = 'not the saved source'
        string_coordinates = copy.deepcopy(payload)
        circle = next(q for q in string_coordinates if q['target']['type']=='circle')
        circle['target']['x'] = str(circle['target']['x'])
        for data in (None, b'{broken', b'{}', b'[{"stale":true}]', json.dumps(invalid_target).encode(),
                     json.dumps(degraded).encode(), json.dumps(changed_media).encode(),
                     json.dumps(string_coordinates).encode()):
            with self.subTest(data=data):
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
                result = dlms._rebuild_registered_quiz_artifacts()
                self.assertEqual(result['rebuilt'], 1)  # unrelated ordinary quiz
                self.assertEqual(result['failed'], [entry['id']])
                self.assertIn('hotspot', result['failure_details'][0]['message'])
                self.assertEqual(path.read_bytes() if path.exists() else None, data)
                self.assertEqual(html.read_bytes(), previous_html)
                self.assertEqual(self.database(), records)
                path.write_bytes(original)

    def test_missing_and_invalid_image_are_refused_without_replacement(self):
        entry, path, payload = self.pack_quiz()
        original = path.read_bytes()
        image = Path(dlms._portable_quiz_media_source(payload[0]['image_url']))
        old_image = image.read_bytes()
        image.unlink()
        self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [entry['id']])
        self.assertEqual(path.read_bytes(), original)
        image.write_bytes(b'not a raster')
        self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [entry['id']])
        self.assertEqual(path.read_bytes(), original)

    def test_symlink_runtime_is_refused_without_replacement(self):
        entry, path, payload = self.pack_quiz()
        original = path.read_bytes()
        other = path.with_suffix('.retained')
        path.rename(other)
        try:
            path.symlink_to(other)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                self.skipTest('Windows account lacks symlink privilege; equivalent fixture runs on Linux')
            raise
        self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [entry['id']])
        self.assertTrue(path.is_symlink())
        self.assertEqual(other.read_bytes(), original)

    def test_staging_and_second_promotion_failure_keep_previous_pair_and_history(self):
        entry, path, payload = self.pack_quiz()
        self.save_hotspot_history(entry['id'], payload)
        html = Path(dlms.QUIZ_FOLDER, entry['html'])
        raw, previous_html, records = path.read_bytes(), html.read_bytes(), self.database()
        with mock.patch('dlms.services.hotspot_artifacts.write_preserved_hotspot_json', side_effect=OSError('bounded write fault')):
            self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [entry['id']])
        real_replace = os.replace
        def fail_html(source, destination):
            if Path(destination) == html and not Path(source).name.startswith('previous_'):
                raise OSError('bounded promotion fault')
            return real_replace(source, destination)
        with mock.patch.object(dlms.os, 'replace', side_effect=fail_html):
            self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [entry['id']])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(html.read_bytes(), previous_html)
        self.assertEqual(self.database(), records)

    def test_changed_target_and_changed_surrogate_reject_stale_mark_requests(self):
        entry, path, payload = self.pack_quiz()
        old = self.mark(entry['id'])
        changed = copy.deepcopy(payload)
        changed[0]['target']['type'] = 'polygon'
        changed[0]['target'] = {'type':'polygon', 'points':[[.1,.1],[.3,.1],[.3,.3]]}
        path.write_text(json.dumps(changed))
        import uuid
        rejected = self.client.post('/api/review-marks/save', json={**old, 'request_id':uuid.uuid4().hex}, headers=self.headers)
        self.assertEqual(rejected.status_code, 409)
        with closing(dlms.get_db()) as conn, conn:
            conn.execute("UPDATE choices SET text='Changed target' WHERE question_id IN (SELECT id FROM questions WHERE quiz_id=?)", (entry['id'],))
        response = self.client.post('/api/review-marks/context', json={
            'quiz_id':entry['id'], 'fingerprint':self.fingerprint(entry['id'])}, headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_image_builder_projection_and_ordinary_multi_answer_control(self):
        entry, path, payload = self.pack_quiz()
        data = dlms.load_content_pack_image_dataset(PACK_ID, 'lab_targets')
        data['questions'] = [dict(type='hotspot', question='Builder target',
                                  image_id='lab_diagram', hotspot_id='blue_circle',
                                  concepts=['synthetic diagram'], explanation='Builder explanation')]
        with dlms.app.test_request_context():
            runtime, saved = dlms._quiz_dataset_runtime(PACK_ID, data)
        qid, _ = dlms._publish_quiz('Image builder control', runtime, saved, filename_prefix='builder_control')
        self.mark(qid, (0,))
        multi_id, _ = self.publish(title='Multi-answer control', questions=[self.choice(multi=True)], kind=None)
        self.mark(multi_id, (0,))
        builder_entry = next(e for e in dlms.load_registry() if e['id']==qid)
        builder_path = Path(dlms.DATA_FOLDER, dlms._quiz_artifact_names(builder_entry)[1])
        raw, records = builder_path.read_bytes(), self.database()
        self.assertEqual(dlms._rebuild_registered_quiz_artifacts()['failed'], [])
        self.assertEqual(builder_path.read_bytes(), raw)
        self.assertEqual(self.database(), records)


if __name__ == '__main__':
    unittest.main()
