"""DLMS-082 server-side quiz attempt and learning-event validation."""
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation


ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers


class ExamHotspotTests(unittest.TestCase):
    def test_exam_retains_study_boundary_rules(self):
        from dlms.services.attempts import _grade_exam_hotspots, LearningPayloadError
        circle = dict(type='circle', x=.5, y=.5, radius=.5)
        polygon = dict(type='polygon', points=[[0, 0], [1, 0], [1, 1], [0, 1]])
        for shape, x, y, correct in (
            (circle, 0, .5, True), (circle, 1, .5, True), (circle, 1, .501, False),
            (polygon, 0, .5, True), (polygon, .5, 0, True), (polygon, .5, .5, True),
            (polygon, 1, .5, False), (polygon, .5, 1, False),
        ):
            with self.subTest(shape=shape['type'], x=x, y=y):
                response = dict(questionType='hotspot', selected=dict(x=x, y=y), wasCorrect=correct)
                _grade_exam_hotspots({1: response}, {1: dict(target=shape)})
                response['wasCorrect'] = not correct
                with self.assertRaises(LearningPayloadError):
                    _grade_exam_hotspots({1: response}, {1: dict(target=shape)})

    def test_exam_accepts_only_one_normalized_point_or_no_answer(self):
        from dlms.services.attempts import _hotspot_response, LearningPayloadError
        self.assertIsNone(_hotspot_response(None, study=False))
        self.assertEqual(_hotspot_response(dict(x=0, y=1), study=False), dict(x=0, y=1))
        for value in (True, '0', None, float('nan'), float('inf'), -.001, 1.001, 10**400):
            with self.subTest(value=value), self.assertRaises(LearningPayloadError):
                _hotspot_response(dict(x=.5, y=value), study=False)
        with self.assertRaises(LearningPayloadError):
            _hotspot_response([dict(x=.5, y=.5), dict(x=1, y=1)], study=False)


class AttemptValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._data = tempfile.TemporaryDirectory(prefix="dlms-attempt-validation-")
        cls._previous_app_data_dir = dlms.APP_DATA_DIR
        cls._previous_db_path = dlms.DB_PATH
        cls._previous_registry = dlms.QUIZ_REGISTRY
        root = Path(cls._data.name)
        dlms._initialize_data_root_ownership(str(root))
        dlms.APP_DATA_DIR = str(root)
        dlms.DB_PATH = str(root / "results.db")
        # This fixture has only DB surrogates. Never inherit a registered quiz from another profile.
        dlms.QUIZ_REGISTRY = str(root / "quizzes.json")
        dlms.ensure_db_initialized()

    @classmethod
    def tearDownClass(cls):
        dlms.APP_DATA_DIR = cls._previous_app_data_dir
        dlms.DB_PATH = cls._previous_db_path
        dlms.QUIZ_REGISTRY = cls._previous_registry
        cls._data.cleanup()

    def setUp(self):
        conn = dlms.get_db()
        for table in (
            "missed_questions", "attempt_answers", "learning_events", "attempts",
            "matching_pairs", "choices", "question_concepts", "concepts",
            "questions", "quizzes",
        ):
            conn.execute(f"DELETE FROM {table}")
        conn.execute(
            "INSERT INTO quizzes(title, source_file, registry_id) VALUES (?, ?, ?)",
            ("Validation Quiz", "dlms082-validation.html", 82082),
        )
        self.quiz_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        conn.execute(
            """
            INSERT INTO questions(quiz_id, question_number, question_text, question_type)
            VALUES (?, 1, 'Choice question', 'choice')
            """,
            (self.quiz_id,),
        )
        self.choice_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.executemany(
            "INSERT INTO choices(question_id, label, text, is_correct) VALUES (?, ?, ?, ?)",
            [
                (self.choice_id, "A", "Correct", 1),
                (self.choice_id, "B", "Incorrect", 0),
            ],
        )

        conn.execute(
            """
            INSERT INTO questions(quiz_id, question_number, question_text, question_type)
            VALUES (?, 2, 'Matching question', 'matching')
            """,
            (self.quiz_id,),
        )
        self.matching_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.executemany(
            """
            INSERT INTO matching_pairs(question_id, pair_order, left_text, right_text)
            VALUES (?, ?, ?, ?)
            """,
            [
                (self.matching_id, 1, "Left 1", "Right 1"),
                (self.matching_id, 2, "Left 2", "Right 2"),
            ],
        )

        conn.execute(
            """
            INSERT INTO questions(quiz_id, question_number, question_text, question_type)
            VALUES (?, 3, 'Hotspot question [Image hotspot]', 'choice')
            """,
            (self.quiz_id,),
        )
        self.hotspot_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO choices(question_id, label, text, is_correct) VALUES (?, 'A', 'Target', 1)",
            (self.hotspot_id,),
        )
        conn.commit()
        conn.close()
        self.client = dlms.app.test_client()
        self.headers = csrf_headers(self.client)

    def _payload(self, attempt_id="attempt-1"):
        return {
            "quizId": self.quiz_id,
            "attemptId": attempt_id,
            "score": 1,
            "total": 3,
            "percent": 33,
            "mode": "Exam",
            "startedAt": "2026-09-02T10:00:00+00:00",
            "completedAt": "2026-09-02T10:05:00+00:00",
            "timeRemaining": 300,
            "sessionId": "session-1",
            "responseDetails": [
                {
                    "attemptQuestionNumber": 1,
                    "questionType": "choice",
                    "wasCorrect": True,
                    "selected": ["A"],
                },
                {
                    "attemptQuestionNumber": 2,
                    "questionType": "matching",
                    "wasCorrect": False,
                    "selected": {"0": 1, "1": 0},
                },
                {
                    "attemptQuestionNumber": 3,
                    "questionType": "hotspot",
                    "wasCorrect": False,
                    "selected": {"x": 0.1, "y": 0.2},
                },
            ],
            "missedDetails": [],
        }

    def _post_attempt(self, payload):
        return self.client.post("/record_attempt", json=payload, headers=self.headers)

    def _attempt_write_counts(self, attempt_id):
        conn = dlms.get_db()
        try:
            return {
                "attempts": conn.execute(
                    "SELECT COUNT(*) FROM attempts WHERE id = ?",
                    (attempt_id,),
                ).fetchone()[0],
                "learning_events": conn.execute(
                    "SELECT COUNT(*) FROM learning_events WHERE attempt_id = ?", (attempt_id,)
                ).fetchone()[0],
                "missed_questions": conn.execute(
                    """
                    SELECT COUNT(*) FROM missed_questions
                    WHERE CAST(attempt_id AS TEXT) IN (
                        SELECT CAST(id AS TEXT) FROM attempts WHERE id = ?
                    )
                    """,
                    (attempt_id,),
                ).fetchone()[0],
            }
        finally:
            conn.close()

    def _assert_rejected_without_writes(self, payload):
        response = self._post_attempt(payload)
        self.assertEqual(400, response.status_code, response.get_data(as_text=True))
        self.assertEqual(
            {"attempts": 0, "learning_events": 0, "missed_questions": 0},
            self._attempt_write_counts(payload.get("attemptId")),
        )

    def test_reproduced_malformed_audit_payload_is_rejected_atomically(self):
        payload = self._payload("audit-malformed")
        payload.update({"score": 99, "total": -3, "percent": 987, "mode": "attacker-mode"})
        payload["responseDetails"][0].update({
            "wasCorrect": {"truthy": "not-a-boolean"},
            "selected": {"bad": "shape"},
        })
        self._assert_rejected_without_writes(payload)

    def test_correct_reduced_matching_round_saves_and_retry_is_idempotent(self):
        with closing(dlms.get_db()) as conn, conn:
            conn.execute('UPDATE questions SET matching_round_size=2,matching_direction=? WHERE id=?', ('random', self.matching_id))
            for index in range(2, 5):
                conn.execute('INSERT INTO matching_pairs(question_id,pair_order,left_text,right_text) VALUES(?,?,?,?)',
                             (self.matching_id, index + 1, f'Term {index}', f'Definition {index}'))
        payload = self._payload('reduced-matching')
        payload.update(score=2, percent=67)
        payload['responseDetails'][1].update(wasCorrect=True, selected={'0': 0, '1': 1},
            matchingVariant={'sourcePairIndexes': [4, 1], 'direction': 'definition_to_term'})
        response = self._post_attempt(payload)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self._post_attempt(payload).status_code, 200)
        self.assertEqual(self._attempt_write_counts('reduced-matching')['attempts'], 1)
        with closing(dlms.get_db()) as conn, conn:
            import json
            event = conn.execute('SELECT response_json FROM learning_events WHERE question_id=? AND event_type=?',
                                 (self.matching_id, 'exam_answer')).fetchone()
            self.assertEqual(json.loads(event[0])['matching_variant'], payload['responseDetails'][1]['matchingVariant'])
        changed = self._payload('reduced-matching')
        changed.update(score=2, percent=67)
        changed['responseDetails'][1].update(wasCorrect=True, selected={'0': 0, '1': 1},
            matchingVariant={'sourcePairIndexes': [3, 0], 'direction': 'definition_to_term'})
        self.assertEqual(self._post_attempt(changed).status_code, 400)

    def test_matching_round_rejects_tampered_identity_and_scoring(self):
        import copy
        with closing(dlms.get_db()) as conn, conn:
            conn.execute('UPDATE questions SET matching_round_size=2,matching_direction=? WHERE id=?', ('term_to_definition', self.matching_id))
            conn.execute('INSERT INTO matching_pairs(question_id,pair_order,left_text,right_text) VALUES(?,?,?,?)',
                         (self.matching_id, 3, 'Third', 'Third definition'))
        payload = self._payload('invalid-matching')
        payload.update(score=2, percent=67)
        payload['responseDetails'][1].update(wasCorrect=True, selected={'0': 0, '1': 1},
            matchingVariant={'sourcePairIndexes': [2, 0], 'direction': 'term_to_definition'})
        variants = [None, {}, {'sourcePairIndexes': [2, 0, 1], 'direction': 'term_to_definition'},
            {'sourcePairIndexes': [2, 2], 'direction': 'term_to_definition'},
            {'sourcePairIndexes': [2, 3], 'direction': 'term_to_definition'},
            {'sourcePairIndexes': [True, 0], 'direction': 'term_to_definition'},
            {'sourcePairIndexes': [2, 0], 'direction': 'definition_to_term'}]
        for variant in variants:
            with self.subTest(variant=variant):
                invalid = copy.deepcopy(payload)
                invalid['responseDetails'][1]['matchingVariant'] = variant
                self.assertEqual(self._post_attempt(invalid).status_code, 400)
                self.assertEqual(self._attempt_write_counts('invalid-matching')['attempts'], 0)
        incorrect = copy.deepcopy(payload)
        incorrect['responseDetails'][1]['selected'] = {'0': 1, '1': 0}
        self.assertEqual(self._post_attempt(incorrect).status_code, 400)
        incomplete = copy.deepcopy(payload)
        incomplete['responseDetails'][1]['selected'] = {'0': 0}
        self.assertEqual(self._post_attempt(incomplete).status_code, 400)
        self.assertEqual(self._post_attempt(payload).status_code, 200)

    def test_legacy_matching_ack_retry_preserves_unrecorded_round_identity(self):
        import copy
        import json
        payload = self._payload('legacy-matching-ack')
        self.assertEqual(self._post_attempt(payload).status_code, 200)
        with closing(dlms.get_db()) as conn, conn:
            before = conn.execute(
                "SELECT response_json FROM learning_events WHERE question_id=? AND event_type='exam_answer'",
                (self.matching_id,),
            ).fetchone()[0]
        self.assertNotIn('matching_variant', json.loads(before))
        counts = self._attempt_write_counts(payload['attemptId'])
        retry = copy.deepcopy(payload)
        retry['responseDetails'][1]['matchingVariant'] = {
            'sourcePairIndexes': [0, 1], 'direction': 'term_to_definition'}
        response = self._post_attempt(retry)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.json['already_recorded'])
        with closing(dlms.get_db()) as conn, conn:
            after = conn.execute(
                "SELECT response_json FROM learning_events WHERE question_id=? AND event_type='exam_answer'",
                (self.matching_id,),
            ).fetchone()[0]
        self.assertEqual(after, before)
        self.assertEqual(self._attempt_write_counts(payload['attemptId']), counts)
        retry['responseDetails'][1]['matchingVariant']['sourcePairIndexes'] = [0, 0]
        self.assertEqual(self._post_attempt(retry).status_code, 400)
        self.assertEqual(self._attempt_write_counts(payload['attemptId']), counts)

    def test_modern_full_matching_retry_requires_saved_identity_and_valid_json(self):
        import copy
        payload = self._payload('modern-full-matching-ack')
        payload['responseDetails'][1]['matchingVariant'] = {
            'sourcePairIndexes': [0, 1], 'direction': 'term_to_definition'}
        self.assertEqual(self._post_attempt(payload).status_code, 200)
        counts = self._attempt_write_counts(payload['attemptId'])
        retry = copy.deepcopy(payload)
        del retry['responseDetails'][1]['matchingVariant']
        self.assertEqual(self._post_attempt(retry).status_code, 400)
        retry = copy.deepcopy(payload)
        retry['responseDetails'][1]['matchingVariant']['sourcePairIndexes'] = [1, 0]
        self.assertEqual(self._post_attempt(retry).status_code, 400)
        self.assertEqual(self._post_attempt(payload).status_code, 200)
        for malformed in ('null', 'false', '1', '[]', '{broken'):
            with self.subTest(response_json=malformed):
                with closing(dlms.get_db()) as conn, conn:
                    conn.execute("UPDATE learning_events SET response_json=? WHERE question_id=? AND event_type='exam_answer'",
                                 (malformed, self.matching_id))
                self.assertEqual(self._post_attempt(payload).status_code, 400)
                self.assertEqual(self._attempt_write_counts(payload['attemptId']), counts)

    def test_reduced_matching_missed_review_uses_selected_reversed_pairs(self):
        with closing(dlms.get_db()) as conn, conn:
            conn.execute('UPDATE questions SET matching_round_size=2,matching_direction=? WHERE id=?', ('definition_to_term', self.matching_id))
            conn.execute('INSERT INTO matching_pairs(question_id,pair_order,left_text,right_text) VALUES(?,?,?,?)',
                         (self.matching_id, 3, 'Third', 'Third definition'))
        payload = self._payload('matching-missed')
        payload['responseDetails'][1]['matchingVariant'] = {'sourcePairIndexes': [2, 0], 'direction': 'definition_to_term'}
        payload['missedDetails'] = [{'attemptQuestionNumber': 2, 'questionType': 'matching'}]
        response = self._post_attempt(payload)
        self.assertEqual(response.status_code, 200, response.json)
        with closing(dlms.get_db()) as conn, conn:
            import json
            row = conn.execute('SELECT response_json,choices_text,correct_text,selected_text FROM missed_questions WHERE attempt_question_number=2').fetchone()
            record = json.loads(row['response_json'])
            self.assertEqual(record['matching_variant'], payload['responseDetails'][1]['matchingVariant'])
            self.assertEqual(record['selected'], payload['responseDetails'][1]['selected'])
            self.assertEqual(row['choices_text'], row['correct_text'])
            self.assertEqual(len(row['choices_text'].splitlines()), 2)
            self.assertEqual(row['correct_text'].splitlines()[0], 'Third definition ↔ Third')
            self.assertTrue(row['selected_text'].startswith('Third definition ↔ '))

    def test_attempt_scalar_types_ranges_and_cross_field_values_are_rejected(self):
        mutations = {
            "negative score": lambda p: p.update(score=-1),
            "boolean score": lambda p: p.update(score=True),
            "score above total": lambda p: p.update(score=4),
            "negative total": lambda p: p.update(total=-1),
            "wrong total": lambda p: p.update(total=2),
            "boolean total": lambda p: p.update(total=True),
            "negative percent": lambda p: p.update(percent=-1),
            "percent above 100": lambda p: p.update(percent=101),
            "string percent": lambda p: p.update(percent="33"),
            "inconsistent percent": lambda p: p.update(percent=34),
            "unknown mode": lambda p: p.update(mode="Practice"),
            "empty mode": lambda p: p.update(mode=""),
            "negative time remaining": lambda p: p.update(timeRemaining=-1),
            "excessive time remaining": lambda p: p.update(timeRemaining=86401),
            "malformed timestamp": lambda p: p.update(startedAt="yesterday"),
            "reversed timestamps": lambda p: p.update(
                startedAt="2026-09-02T11:00:00+00:00",
                completedAt="2026-09-02T10:00:00+00:00",
            ),
        }
        for index, (name, mutate) in enumerate(mutations.items()):
            with self.subTest(name=name):
                payload = self._payload(f"invalid-scalar-{index}")
                mutate(payload)
                self._assert_rejected_without_writes(payload)

    def test_malformed_or_inconsistent_response_details_are_rejected(self):
        def mutate_response(index, **changes):
            return lambda payload: payload["responseDetails"][index].update(changes)

        mutations = {
            "not an array": lambda p: p.update(responseDetails={}),
            "missing response": lambda p: p["responseDetails"].pop(),
            "non-object response": lambda p: p["responseDetails"].__setitem__(0, "bad"),
            "duplicate question": mutate_response(1, attemptQuestionNumber=1),
            "unknown question": mutate_response(1, attemptQuestionNumber=99),
            "unknown type": mutate_response(0, questionType="essay"),
            "mismatched type": mutate_response(0, questionType="matching"),
            "non-boolean correctness": mutate_response(0, wasCorrect="true"),
            "object correctness": mutate_response(0, wasCorrect={"truthy": True}),
            "choice object selection": mutate_response(0, selected={"A": True}),
            "unknown choice": mutate_response(0, selected=["Z"], wasCorrect=False),
            "duplicate choice": mutate_response(0, selected=["A", "A"]),
            "incorrect claimed correct": mutate_response(0, selected=["B"], wasCorrect=True),
            "matching out of range": mutate_response(1, selected={"0": 2}),
            "matching answer reuse": mutate_response(1, selected={"0": 1, "1": 1}),
            "incorrect matching claim": mutate_response(
                1, selected={"0": 0, "1": 1}, wasCorrect=False
            ),
            "hotspot extra field": mutate_response(
                2, selected={"x": 0.1, "y": 0.2, "z": 0.3}
            ),
            "hotspot coordinate out of range": mutate_response(
                2, selected={"x": -0.1, "y": 0.2}
            ),
            "missed details not array": lambda p: p.update(missedDetails={}),
            "correct response listed as missed": lambda p: p.update(missedDetails=[{
                "attemptQuestionNumber": 1, "questionType": "choice",
            }]),
        }
        for index, (name, mutate) in enumerate(mutations.items()):
            with self.subTest(name=name):
                payload = self._payload(f"invalid-response-{index}")
                mutate(payload)
                self._assert_rejected_without_writes(payload)

    def test_valid_exam_attempt_persists_recomputed_summary_and_events(self):
        response = self._post_attempt(self._payload("valid-exam"))
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        conn = dlms.get_db()
        try:
            attempt = conn.execute(
                "SELECT score, total, percent, mode FROM attempts WHERE id = ?",
                ("valid-exam",),
            ).fetchone()
            events = conn.execute(
                """
                SELECT event_type, was_correct FROM learning_events
                WHERE attempt_id = ? ORDER BY id
                """,
                ("valid-exam",),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual((1, 3, 33, "Exam"), tuple(attempt))
        self.assertEqual(
            [("attempt_completed", None), ("exam_answer", 1), ("exam_answer", 0), ("exam_answer", 0)],
            [(row["event_type"], row["was_correct"]) for row in events],
        )

    def test_attempt_mid_write_failure_rolls_back_all_rows(self):
        payload = self._payload("attempt-rollback")
        original_record_learning_event = dlms._record_learning_event
        calls = 0

        def fail_after_first_event(cur, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated event write failure")
            return original_record_learning_event(cur, **kwargs)

        with mock.patch.object(
            dlms, "_record_learning_event", side_effect=fail_after_first_event
        ):
            response = self._post_attempt(payload)

        self.assertEqual(500, response.status_code, response.get_data(as_text=True))
        self.assertEqual(
            {"attempts": 0, "learning_events": 0, "missed_questions": 0},
            self._attempt_write_counts(payload["attemptId"]),
        )

    def test_attempt_commit_failure_rolls_back_and_closes_connection(self):
        payload = self._payload("attempt-commit-failure")
        real_connection = dlms.get_db()

        class CommitFailingConnection:
            def __init__(self, connection):
                self.connection = connection
                self.rollback_called = False
                self.close_called = False

            def cursor(self):
                return self.connection.cursor()

            def commit(self):
                raise OSError("simulated commit failure")

            def rollback(self):
                self.rollback_called = True
                return self.connection.rollback()

            def close(self):
                self.close_called = True
                return self.connection.close()

        connection = CommitFailingConnection(real_connection)
        with mock.patch.object(dlms, "get_db", return_value=connection):
            response = self._post_attempt(payload)

        self.assertEqual(500, response.status_code, response.get_data(as_text=True))
        self.assertTrue(connection.rollback_called)
        self.assertTrue(connection.close_called)
        self.assertEqual(
            {"attempts": 0, "learning_events": 0, "missed_questions": 0},
            self._attempt_write_counts(payload["attemptId"]),
        )

    def test_attempt_route_uses_app_level_validation_hook(self):
        payload = self._payload("patched-validation")
        with mock.patch.object(
            dlms,
            "_validate_attempt_payload",
            side_effect=dlms.LearningPayloadError("patched validation failure"),
        ) as validate:
            response = self._post_attempt(payload)

        self.assertEqual(400, response.status_code, response.get_data(as_text=True))
        self.assertEqual({"error": "patched validation failure"}, response.get_json())
        validate.assert_called_once()
        self.assertEqual(
            {"attempts": 0, "learning_events": 0, "missed_questions": 0},
            self._attempt_write_counts(payload["attemptId"]),
        )

    def test_valid_missed_snapshot_uses_canonical_matching_answers(self):
        payload = self._payload("valid-missed")
        payload["missedDetails"] = [{
            "attemptQuestionNumber": 2,
            "questionType": "matching",
            "correctText": ["attacker supplied"],
            "selectedText": ["attacker supplied"],
        }]
        response = self._post_attempt(payload)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))

        conn = dlms.get_db()
        try:
            missed = conn.execute(
                """
                SELECT question_type, correct_text, selected_text
                FROM missed_questions WHERE attempt_id = ?
                """,
                ("valid-missed",),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual("matching", missed["question_type"])
        self.assertEqual("Left 1 ↔ Right 1\nLeft 2 ↔ Right 2", missed["correct_text"])
        self.assertEqual("Left 1 ↔ Right 2\nLeft 2 ↔ Right 1", missed["selected_text"])
        self.assertNotIn("attacker supplied", missed["correct_text"] + missed["selected_text"])

    def test_nonsequential_stored_numbers_use_runtime_ordinals_end_to_end(self):
        conn = dlms.get_db()
        try:
            conn.executemany(
                "UPDATE questions SET question_number = ? WHERE id = ?",
                [(10, self.choice_id), (20, self.matching_id), (30, self.hotspot_id)],
            )
            conn.commit()
        finally:
            conn.close()

        payload = self._payload("nonsequential-attempt")
        payload["missedDetails"] = [{
            "attemptQuestionNumber": 2,
            "questionType": "matching",
        }]
        response = self._post_attempt(payload)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        self.assertEqual(
            {"attempts": 1, "learning_events": 4, "missed_questions": 1},
            self._attempt_write_counts("nonsequential-attempt"),
        )

        summary = self.client.get("/api/attempts/nonsequential-attempt")
        self.assertEqual(200, summary.status_code, summary.get_data(as_text=True))
        self.assertEqual("nonsequential-attempt", summary.get_json()["id"])
        missed = self.client.get(
            "/api/missed_questions?attempt=nonsequential-attempt"
        )
        self.assertEqual(200, missed.status_code, missed.get_data(as_text=True))
        self.assertEqual(2, missed.get_json()[0]["attempt_question_number"])

        conn = dlms.get_db()
        try:
            event_question_ids = [
                row[0]
                for row in conn.execute(
                    """
                    SELECT question_id FROM learning_events
                    WHERE attempt_id = ? AND event_type = 'exam_answer'
                    ORDER BY id
                    """,
                    ("nonsequential-attempt",),
                ).fetchall()
            ]
        finally:
            conn.close()
        self.assertEqual(
            [self.choice_id, self.matching_id, self.hotspot_id], event_question_ids
        )

    def test_duplicate_stored_numbers_remain_unambiguous_by_runtime_ordinal(self):
        conn = dlms.get_db()
        try:
            conn.execute(
                "UPDATE questions SET question_number = 1 WHERE id = ?",
                (self.matching_id,),
            )
            conn.commit()
        finally:
            conn.close()

        payload = self._payload("duplicate-number-attempt")
        payload["missedDetails"] = [{
            "attemptQuestionNumber": 2,
            "questionType": "matching",
        }]
        response = self._post_attempt(payload)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))

        conn = dlms.get_db()
        try:
            event_question_ids = [
                row[0]
                for row in conn.execute(
                    """
                    SELECT question_id FROM learning_events
                    WHERE attempt_id = ? AND event_type = 'exam_answer'
                    ORDER BY id
                    """,
                    ("duplicate-number-attempt",),
                ).fetchall()
            ]
            missed_number = conn.execute(
                """
                SELECT attempt_question_number FROM missed_questions
                WHERE attempt_id = ?
                """,
                ("duplicate-number-attempt",),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(
            [self.choice_id, self.matching_id, self.hotspot_id], event_question_ids
        )
        self.assertEqual(2, missed_number)

    def test_exact_attempt_retry_is_idempotent_but_conflicting_retry_is_rejected(self):
        payload = self._payload("retry-attempt")
        payload["missedDetails"] = [{
            "attemptQuestionNumber": 2,
            "questionType": "matching",
        }]
        first = self._post_attempt(payload)
        self.assertEqual(200, first.status_code, first.get_data(as_text=True))
        before = self._attempt_write_counts("retry-attempt")

        retry = self._post_attempt(payload)
        self.assertEqual(200, retry.status_code, retry.get_data(as_text=True))
        self.assertTrue(retry.get_json()["already_recorded"])
        self.assertEqual(before, self._attempt_write_counts("retry-attempt"))

        conflicting = self._payload("retry-attempt")
        conflicting.update(score=0, percent=0)
        conflicting["responseDetails"][0].update(selected=["B"], wasCorrect=False)
        rejected = self._post_attempt(conflicting)
        self.assertEqual(400, rejected.status_code, rejected.get_data(as_text=True))
        self.assertIn("different attempt", rejected.get_json()["error"])
        self.assertEqual(before, self._attempt_write_counts("retry-attempt"))

    def test_zero_full_and_study_mode_attempt_boundaries_remain_valid(self):
        zero = self._payload("valid-zero")
        zero.update(score=0, percent=0)
        zero["responseDetails"][0].update(selected=["B"], wasCorrect=False)
        self.assertEqual(200, self._post_attempt(zero).status_code)

        full = self._payload("valid-full")
        full.update(score=3, percent=100)
        full["responseDetails"][1].update(selected={"0": 0, "1": 1}, wasCorrect=True)
        full["responseDetails"][2]["wasCorrect"] = True
        self.assertEqual(200, self._post_attempt(full).status_code)

        study = self._payload("valid-study")
        study["mode"] = "study"
        self.assertEqual(200, self._post_attempt(study).status_code)
        conn = dlms.get_db()
        try:
            modes = [
                row[0] for row in conn.execute(
                    "SELECT mode FROM attempts WHERE id IN (?, ?, ?)",
                    ("valid-zero", "valid-full", "valid-study"),
                ).fetchall()
            ]
        finally:
            conn.close()
        self.assertCountEqual(["Exam", "Exam", "Study"], modes)

    def test_valid_study_response_is_recomputed_and_invalid_followup_does_not_write(self):
        valid = {
            "quizId": self.quiz_id,
            "questionNumber": 1,
            "questionType": "choice",
            "sessionId": "study-session",
            "wasCorrect": False,
            "selected": ["B"],
        }
        response = self.client.post(
            "/api/learning-events/study-response", json=valid, headers=self.headers
        )
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))

        invalid = dict(valid, wasCorrect=True)
        response = self.client.post(
            "/api/learning-events/study-response", json=invalid, headers=self.headers
        )
        self.assertEqual(400, response.status_code, response.get_data(as_text=True))

        conn = dlms.get_db()
        try:
            rows = conn.execute(
                """
                SELECT mode, was_correct, response_json FROM learning_events
                WHERE event_type = 'study_answer' AND session_id = ?
                """,
                ("study-session",),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(1, len(rows))
        self.assertEqual(("Study", 0), (rows[0]["mode"], rows[0]["was_correct"]))
        self.assertIn('"selected": ["B"]', rows[0]["response_json"])

    def test_study_event_exact_retry_is_idempotent_and_reaches_learning_intelligence(self):
        conn = dlms.get_db()
        try:
            dlms._set_question_concepts(conn.cursor(), self.choice_id, ["DLMS-095"])
            conn.commit()
        finally:
            conn.close()

        payload = {
            "quizId": self.quiz_id,
            "questionOrdinal": 1,
            "questionType": "choice",
            "eventId": "study-event-idempotent",
            "sessionId": "study-session-idempotent",
            "wasCorrect": False,
            "selected": ["B"],
        }
        first = self.client.post(
            "/api/learning-events/study-response", json=payload, headers=self.headers
        )
        retry = self.client.post(
            "/api/learning-events/study-response", json=payload, headers=self.headers
        )

        self.assertEqual(200, first.status_code, first.get_data(as_text=True))
        self.assertEqual(
            {
                "ok": True,
                "event_id": "study-event-idempotent",
                "already_recorded": False,
            },
            first.get_json(),
        )
        self.assertEqual(200, retry.status_code, retry.get_data(as_text=True))
        self.assertTrue(retry.get_json()["already_recorded"])

        conn = dlms.get_db()
        try:
            durable_count = conn.execute(
                """
                SELECT COUNT(*) FROM learning_events
                WHERE event_type = 'study_answer' AND attempt_id = ?
                """,
                (payload["eventId"],),
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(1, durable_count)

        intelligence = self.client.get("/api/learning-intelligence/topics")
        self.assertEqual(200, intelligence.status_code)
        topic = next(
            item for item in intelligence.get_json()["topics"]
            if item["name"] == "DLMS-095"
        )
        self.assertEqual(1, topic["evidence"])
        self.assertEqual(0, topic["correct"])

    def test_study_event_id_is_validated_before_any_write(self):
        base = {
            "quizId": self.quiz_id,
            "questionOrdinal": 1,
            "questionType": "choice",
            "sessionId": "study-session-invalid-event-id",
            "wasCorrect": True,
            "selected": ["A"],
        }
        for event_id in ("", 42, "x" * 129):
            with self.subTest(event_id=event_id):
                response = self.client.post(
                    "/api/learning-events/study-response",
                    json=dict(base, eventId=event_id),
                    headers=self.headers,
                )
                self.assertEqual(400, response.status_code, response.get_data(as_text=True))

        conn = dlms.get_db()
        try:
            self.assertEqual(
                0,
                conn.execute(
                    """
                    SELECT COUNT(*) FROM learning_events
                    WHERE session_id = ?
                    """,
                    (base["sessionId"],),
                ).fetchone()[0],
            )
        finally:
            conn.close()

    def test_study_event_conflicting_retry_is_rejected_without_duplicate(self):
        event_id = "study-event-conflict"
        original = {
            "quizId": self.quiz_id,
            "questionOrdinal": 1,
            "questionType": "choice",
            "eventId": event_id,
            "sessionId": "study-session-conflict",
            "wasCorrect": False,
            "selected": ["B"],
        }
        first = self.client.post(
            "/api/learning-events/study-response", json=original, headers=self.headers
        )
        self.assertEqual(200, first.status_code, first.get_data(as_text=True))

        conflicting = dict(original, wasCorrect=True, selected=["A"])
        rejected = self.client.post(
            "/api/learning-events/study-response", json=conflicting, headers=self.headers
        )
        self.assertEqual(400, rejected.status_code, rejected.get_data(as_text=True))
        self.assertIn("different learning event", rejected.get_json()["error"])

        conn = dlms.get_db()
        try:
            rows = conn.execute(
                """
                SELECT was_correct, response_json FROM learning_events
                WHERE event_type = 'study_answer' AND attempt_id = ?
                """,
                (event_id,),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(1, len(rows))
        self.assertEqual(0, rows[0]["was_correct"])
        self.assertIn('"selected": ["B"]', rows[0]["response_json"])

    def test_study_event_repeated_write_failure_can_retry_successfully(self):
        payload = {
            "quizId": self.quiz_id,
            "questionOrdinal": 1,
            "questionType": "choice",
            "eventId": "study-event-write-retry",
            "sessionId": "study-session-write-retry",
            "wasCorrect": True,
            "selected": ["A"],
        }
        with mock.patch.object(
            dlms, "_record_learning_event", side_effect=OSError("simulated disk failure")
        ):
            for _ in range(2):
                failed = self.client.post(
                    "/api/learning-events/study-response",
                    json=payload,
                    headers=self.headers,
                )
                self.assertEqual(500, failed.status_code, failed.get_data(as_text=True))
                self.assertFalse(failed.get_json().get("ok", False))

        conn = dlms.get_db()
        try:
            self.assertEqual(
                0,
                conn.execute(
                    "SELECT COUNT(*) FROM learning_events WHERE attempt_id = ?",
                    (payload["eventId"],),
                ).fetchone()[0],
            )
        finally:
            conn.close()

        saved = self.client.post(
            "/api/learning-events/study-response", json=payload, headers=self.headers
        )
        self.assertEqual(200, saved.status_code, saved.get_data(as_text=True))
        self.assertEqual(payload["eventId"], saved.get_json()["event_id"])

        conn = dlms.get_db()
        try:
            self.assertEqual(
                1,
                conn.execute(
                    "SELECT COUNT(*) FROM learning_events WHERE attempt_id = ?",
                    (payload["eventId"],),
                ).fetchone()[0],
            )
        finally:
            conn.close()

    def test_study_event_ids_cover_multi_select_matching_and_hotspot(self):
        conn = dlms.get_db()
        try:
            conn.execute(
                """
                INSERT INTO questions(
                    quiz_id, question_number, question_text, question_type
                ) VALUES (?, 4, 'Multi-select question', 'choice')
                """,
                (self.quiz_id,),
            )
            multi_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.executemany(
                """
                INSERT INTO choices(question_id, label, text, is_correct)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (multi_id, "A", "Correct A", 1),
                    (multi_id, "B", "Incorrect", 0),
                    (multi_id, "C", "Correct C", 1),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        payloads = [
            {
                "quizId": self.quiz_id,
                "questionOrdinal": 4,
                "questionType": "choice",
                "eventId": "study-event-multi",
                "sessionId": "study-session-types",
                "wasCorrect": True,
                "selected": ["A", "C"],
            },
            {
                "quizId": self.quiz_id,
                "questionOrdinal": 2,
                "questionType": "matching",
                "eventId": "study-event-matching",
                "sessionId": "study-session-types",
                "wasCorrect": True,
                "selected": {"0": 0, "1": 1},
            },
            {
                "quizId": self.quiz_id,
                "questionOrdinal": 3,
                "questionType": "hotspot",
                "eventId": "study-event-hotspot",
                "sessionId": "study-session-types",
                "wasCorrect": False,
                "selected": {"x": 0.1, "y": 0.2},
            },
        ]
        for payload in payloads:
            with self.subTest(question_type=payload["questionType"]):
                response = self.client.post(
                    "/api/learning-events/study-response",
                    json=payload,
                    headers=self.headers,
                )
                self.assertEqual(200, response.status_code, response.get_data(as_text=True))
                self.assertEqual(payload["eventId"], response.get_json()["event_id"])

        conn = dlms.get_db()
        try:
            rows = conn.execute(
                """
                SELECT attempt_id, question_id FROM learning_events
                WHERE event_type = 'study_answer' AND session_id = ?
                ORDER BY id
                """,
                ("study-session-types",),
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(
            [
                ("study-event-multi", multi_id),
                ("study-event-matching", self.matching_id),
                ("study-event-hotspot", self.hotspot_id),
            ],
            [tuple(row) for row in rows],
        )

    def test_study_response_resolves_duplicate_source_number_by_runtime_ordinal(self):
        conn = dlms.get_db()
        try:
            conn.execute(
                "UPDATE questions SET question_number = 1 WHERE id = ?",
                (self.matching_id,),
            )
            conn.commit()
        finally:
            conn.close()

        response = self.client.post(
            "/api/learning-events/study-response",
            json={
                "quizId": self.quiz_id,
                "questionOrdinal": 2,
                "questionType": "matching",
                "sessionId": "duplicate-study",
                "wasCorrect": True,
                "selected": {"0": 0, "1": 1},
            },
            headers=self.headers,
        )
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        conn = dlms.get_db()
        try:
            row = conn.execute(
                """
                SELECT question_id, response_json FROM learning_events
                WHERE session_id = 'duplicate-study'
                """
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(self.matching_id, row["question_id"])
        self.assertIn('"question_number": 2', row["response_json"])

    def test_incomplete_matching_study_response_preserves_unknown_correctness(self):
        response = self.client.post(
            "/api/learning-events/study-response",
            json={
                "quizId": self.quiz_id,
                "questionNumber": 2,
                "questionType": "matching",
                "sessionId": "matching-study",
                "wasCorrect": None,
                "selected": {"0": 0},
            },
            headers=self.headers,
        )
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        conn = dlms.get_db()
        try:
            correctness = conn.execute(
                "SELECT was_correct FROM learning_events WHERE session_id = 'matching-study'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertIsNone(correctness)


if __name__ == "__main__":
    unittest.main()
