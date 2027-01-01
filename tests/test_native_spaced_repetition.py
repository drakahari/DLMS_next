"""DLMS-129 native spaced-repetition scheduling regressions."""

import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation


ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers
from tests.current_schema import seed_current_quiz
from dlms.services.study_sessions import question_revision


class NativeSpacedRepetitionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-129-")
        self.addCleanup(self.temporary.cleanup)
        self.data_root = Path(self.temporary.name)
        self.app_data_patch = mock.patch.object(
            dlms, "APP_DATA_DIR", str(self.data_root)
        )
        self.db_patch = mock.patch.object(
            dlms, "DB_PATH", str(self.data_root / "results.db")
        )
        self.app_data_patch.start()
        self.db_patch.start()
        self.addCleanup(self.app_data_patch.stop)
        self.addCleanup(self.db_patch.stop)
        self.assertTrue(dlms._initialize_data_root_ownership(str(self.data_root)))
        dlms.ensure_db_initialized()
        self.now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)

    @staticmethod
    def _question(text, concepts=None):
        return {
            "number": 1,
            "question": text,
            "choices": [
                {"label": "A", "text": "Expected", "is_correct": True},
                {"label": "B", "text": "Alternative", "is_correct": False},
            ],
            "concepts": concepts or [],
        }

    def _seed(self, title, source_file, text, concepts=None):
        quiz_id = seed_current_quiz(
            dlms.get_db,
            title,
            source_file,
            [self._question(text, concepts)],
        )
        conn = dlms.get_db()
        try:
            question_id = conn.execute(
                "SELECT id FROM questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()[0]
        finally:
            conn.close()
        return quiz_id, question_id

    @staticmethod
    def _record(cur, quiz_id, question_id, correct, occurred_at, index=1):
        dlms._record_learning_event(
            cur,
            response={"question_revision": question_revision(cur, question_id)},
            event_type="exam_answer",
            quiz_id=quiz_id,
            question_id=question_id,
            attempt_id=f"native-{question_id}-{index}-{uuid.uuid4()}",
            mode="Exam",
            was_correct=correct,
        )
        cur.execute(
            "UPDATE learning_events SET occurred_at = ? WHERE id = ?",
            (occurred_at.isoformat(), cur.lastrowid),
        )

    def _schedule(self):
        conn = dlms.get_db()
        try:
            return dlms._native_spaced_repetition_schedule(
                conn.cursor(), now=self.now
            )
        finally:
            conn.close()

    def test_unseen_question_is_visible_but_not_yet_scheduled(self):
        _quiz_id, question_id = self._seed(
            "Unseen Source", "unseen-source.html", "Unseen source question?"
        )

        payload = self._schedule()

        self.assertEqual(1, payload["summary"]["eligible_questions"])
        self.assertEqual(1, payload["summary"]["unscheduled"])
        self.assertEqual(question_id, payload["questions"][0]["question_id"])
        self.assertEqual("unscheduled", payload["questions"][0]["schedule_state"])
        self.assertIsNone(payload["questions"][0]["next_review"])

    def test_successful_review_streak_progresses_through_bounded_intervals(self):
        expected = {1: 1, 2: 3, 3: 7, 4: 14, 5: 30, 6: 30}
        for streak, interval in expected.items():
            with self.subTest(streak=streak):
                events = [
                    {"was_correct": 1, "occurred_at": self.now.isoformat()}
                    for _ in range(streak)
                ]
                entry = dlms._learning_service._native_question_schedule_entry(
                    events, now=self.now
                )
                self.assertEqual(interval, entry["review_interval_days"])
                self.assertEqual(streak, entry["correct_streak"])
                self.assertEqual("upcoming", entry["schedule_state"])

    def test_failed_review_resets_schedule_to_one_day(self):
        events = [
            {
                "was_correct": 1,
                "occurred_at": (self.now - timedelta(days=5)).isoformat(),
            },
            {"was_correct": 0, "occurred_at": self.now.isoformat()},
        ]

        entry = dlms._learning_service._native_question_schedule_entry(
            events, now=self.now
        )

        self.assertEqual(1, entry["review_interval_days"])
        self.assertEqual(0, entry["correct_streak"])
        self.assertEqual("incorrect", entry["last_result"])
        self.assertEqual("upcoming", entry["schedule_state"])

    def test_exact_review_time_is_due_now(self):
        entry = dlms._learning_service._native_question_schedule_entry(
            [
                {
                    "was_correct": 1,
                    "occurred_at": (self.now - timedelta(days=1)).isoformat(),
                }
            ],
            now=self.now,
        )

        self.assertEqual("due", entry["schedule_state"])
        self.assertEqual("Due now", entry["schedule_state_label"])
        self.assertTrue(entry["is_due"])
        self.assertEqual(0, entry["days_overdue"])

    def test_overdue_and_upcoming_states_are_derived_from_review_date(self):
        overdue_quiz, overdue_question = self._seed(
            "Overdue Source", "overdue-source.html", "Overdue source question?"
        )
        upcoming_quiz, upcoming_question = self._seed(
            "Upcoming Source", "upcoming-source.html", "Upcoming source question?"
        )
        conn = dlms.get_db()
        cur = conn.cursor()
        self._record(
            cur,
            overdue_quiz,
            overdue_question,
            False,
            self.now - timedelta(days=4),
        )
        self._record(
            cur,
            upcoming_quiz,
            upcoming_question,
            True,
            self.now - timedelta(hours=12),
        )
        conn.commit()
        conn.close()

        payload = self._schedule()
        by_id = {item["question_id"]: item for item in payload["questions"]}

        self.assertEqual("overdue", by_id[overdue_question]["schedule_state"])
        self.assertEqual(3, by_id[overdue_question]["days_overdue"])
        self.assertEqual("upcoming", by_id[upcoming_question]["schedule_state"])
        self.assertEqual(1, by_id[upcoming_question]["days_until_review"])
        self.assertEqual(1, payload["summary"]["due_now"])
        self.assertEqual(1, payload["summary"]["due_next_7_days"])

    def test_legacy_sources_with_different_keys_keep_their_own_exam_evidence(self):
        first, qid = self._seed("First", "first.html", "Same prompt?", ["One"])
        _, other = self._seed("Second", "second.html", "Same prompt?", ["Two"])
        with dlms.get_db() as conn:
            cur = conn.cursor()
            cur.execute("UPDATE choices SET is_correct=1-is_correct WHERE question_id=?", (other,))
            self._record(cur, first, qid, False, self.now - timedelta(days=3))
            # An unrelated question must neither inherit nor erase a real miss.
            for rows, field in ((dlms._native_spaced_repetition_schedule(cur, now=self.now)["questions"], "responses"),
                                (dlms._adaptive_study_candidates(cur, now=self.now), "evidence")):
                self.assertEqual({row["question_id"]: row[field] for row in rows}, {qid: 1, other: 0})
            topics = dlms._learning_intelligence_topics(cur, now=self.now)
            self.assertEqual({t["name"]: t["evidence"] for t in topics}, {"One": 1, "Two": 0})
        conn.close()

    def test_generated_copy_contributes_history_without_becoming_a_source(self):
        source_quiz, source_question = self._seed(
            "Canonical Source",
            "canonical-source.html",
            "Shared canonical question?",
            ["Shared Concept"],
        )
        generated_quiz, generated_question = self._seed(
            "Spaced Review — Earlier",
            "spaced_review_native_previous.html",
            "  shared   canonical QUESTION? ",
            ["Generated Metadata"],
        )
        conn = dlms.get_db()
        cur = conn.cursor()
        self._record(
            cur,
            generated_quiz,
            generated_question,
            False,
            self.now - timedelta(days=3),
        )
        # A versioned Exam on an unlinked copy cannot prove its source from
        # similar text. Legacy Study retains its documented text fallback.
        self.assertEqual(0, dlms._native_spaced_repetition_schedule(
            cur, now=self.now)["questions"][0]["responses"])
        dlms._record_learning_event(cur, event_type="study_answer", quiz_id=generated_quiz,
                                    question_id=generated_question, session_id="legacy-copy",
                                    mode="Study", was_correct=False)
        conn.commit()
        conn.close()

        payload = self._schedule()

        self.assertEqual(1, len(payload["questions"]))
        item = payload["questions"][0]
        self.assertEqual(source_question, item["question_id"])
        self.assertEqual(source_quiz, item["quiz_id"])
        self.assertEqual([source_question], item["source_question_ids"])
        self.assertEqual(1, item["responses"])
        self.assertEqual(["Shared Concept"], item["concepts"])

    def test_question_without_concepts_or_history_is_handled_deterministically(self):
        self._seed(
            "Plain Source", "plain-source.html", "Question without metadata?"
        )

        first = self._schedule()
        second = self._schedule()

        self.assertEqual(first, second)
        self.assertEqual([], first["questions"][0]["concepts"])
        self.assertIsNone(first["questions"][0]["accuracy"])

    def test_review_schedule_api_preserves_concept_schedule_and_adds_questions(self):
        self._seed("API Source", "api-source.html", "API source question?")
        response = dlms.app.test_client().get("/api/review-schedule")

        self.assertEqual(200, response.status_code)
        payload = response.get_json()
        for key in ("topics", "summary", "model"):
            self.assertIn(key, payload)
        for key in ("questions", "question_summary", "question_model"):
            self.assertIn(key, payload)
        self.assertEqual(1, payload["question_summary"]["unscheduled"])

    def test_due_session_creates_a_normal_quiz_in_schedule_order(self):
        first_quiz, first_question = self._seed(
            "First Due", "first-due.html", "First due question?"
        )
        second_quiz, second_question = self._seed(
            "Second Due", "second-due.html", "Second due question?"
        )
        conn = dlms.get_db()
        cur = conn.cursor()
        self._record(
            cur,
            first_quiz,
            first_question,
            False,
            self.now - timedelta(days=3),
        )
        self._record(
            cur,
            second_quiz,
            second_question,
            False,
            self.now - timedelta(days=5),
        )
        conn.commit()
        conn.close()
        schedule = self._schedule()
        self.assertEqual(
            [second_question, first_question],
            [item["question_id"] for item in schedule["questions"]],
        )

        client = dlms.app.test_client()
        with mock.patch.object(
            dlms, "_review_schedule_payload", return_value=schedule
        ), mock.patch.object(
            dlms, "_publish_quiz", return_value=(129, "native-review.html")
        ) as publisher:
            response = client.post(
                "/native-spaced-review/generate",
                data={"question_count": "20"},
                headers=csrf_headers(client),
            )

        self.assertEqual(302, response.status_code)
        self.assertEqual("/quizzes/native-review.html", response.location)
        args, kwargs = publisher.call_args
        self.assertEqual("Spaced Review — Due Questions", args[0])
        self.assertEqual(
            ["Second due question?", "First due question?"],
            [question["question"] for question in args[1]],
        )
        self.assertEqual([1, 2], [question["number"] for question in args[1]])
        self.assertEqual("spaced_review_native", kwargs["filename_prefix"])
        self.assertEqual("native_spaced_review", kwargs["generation_kind"])
        self.assertEqual(90, kwargs["exam_minutes"])
        self.assertTrue(kwargs["snapshot_existing_assets"])

    def test_completed_twenty_question_batch_leaves_only_remaining_due_source(self):
        questions = []
        for number in range(1, 22):
            question = self._question(f"Batch source question {number}?")
            question["number"] = number
            questions.append(question)
        quiz_id = seed_current_quiz(
            dlms.get_db,
            "Twenty-one Due Sources",
            "twenty-one-due-sources.html",
            questions,
        )
        connection = dlms.get_db()
        cursor = connection.cursor()
        question_ids = [
            row[0]
            for row in cursor.execute(
                "SELECT id FROM questions WHERE quiz_id = ? ORDER BY question_number",
                (quiz_id,),
            ).fetchall()
        ]
        for event_index, question_id in enumerate(question_ids, 1):
            self._record(
                cursor,
                quiz_id,
                question_id,
                False,
                self.now - timedelta(days=3),
                event_index,
            )
        connection.commit()
        connection.close()

        before = self._schedule()
        self.assertEqual(21, before["summary"]["due_now"])

        connection = dlms.get_db()
        cursor = connection.cursor()
        for event_index, question_id in enumerate(question_ids[:20], 100):
            self._record(
                cursor,
                quiz_id,
                question_id,
                True,
                self.now,
                event_index,
            )
        connection.commit()
        connection.close()

        after = self._schedule()
        remaining_due = [
            question
            for question in after["questions"]
            if question["schedule_state"] in {"due", "overdue"}
        ]
        self.assertEqual(1, after["summary"]["due_now"])
        self.assertEqual(question_ids[-1], remaining_due[0]["question_id"])

        connection = dlms.get_db()
        try:
            remaining_plan = dlms._daily_review_plan(
                connection.cursor(), now=self.now
            )
        finally:
            connection.close()
        due_action = next(
            item for item in remaining_plan["items"] if item["kind"] == "native_due"
        )
        self.assertEqual("1", due_action["action"]["fields"]["question_count"])
        self.assertIn("1 source question is due now.", due_action["reason"])
        self.assertNotIn("Next review:", due_action["reason"])

        connection = dlms.get_db()
        cursor = connection.cursor()
        self._record(
            cursor,
            quiz_id,
            question_ids[-1],
            True,
            self.now,
            999,
        )
        connection.commit()
        final_schedule = dlms._native_spaced_repetition_schedule(
            cursor, now=self.now
        )
        final_plan = dlms._daily_review_plan(cursor, now=self.now)
        connection.close()
        self.assertEqual(0, final_schedule["summary"]["due_now"])
        self.assertFalse(
            any(item["kind"] == "native_due" for item in final_plan["items"])
        )
        self.assertEqual(0, final_plan["summary"]["next_due_batch_questions"])

    def test_no_due_questions_returns_without_publication(self):
        self._seed(
            "Unscheduled Source",
            "unscheduled-source.html",
            "Not due source question?",
        )
        client = dlms.app.test_client()
        with mock.patch.object(dlms, "_publish_quiz") as publisher:
            response = client.post(
                "/native-spaced-review/generate",
                data={"question_count": "20"},
                headers=csrf_headers(client),
            )

        self.assertEqual(302, response.status_code)
        self.assertEqual("/review-schedule", response.location)
        publisher.assert_not_called()

    def test_existing_concept_spaced_review_route_remains_available(self):
        rules = {
            (rule.rule, frozenset(rule.methods - {"HEAD", "OPTIONS"}))
            for rule in dlms.app.url_map.iter_rules()
        }
        self.assertIn(("/spaced-review/generate", frozenset({"POST"})), rules)
        self.assertIn(
            ("/native-spaced-review/generate", frozenset({"POST"})), rules
        )

    def test_review_schedule_page_explains_optional_native_workflow(self):
        page = (Path(dlms.STATIC_ROOT) / "review-schedule.html").read_text(
            encoding="utf-8"
        )
        self.assertIn("Due Questions &amp; Topic Retention", page)
        self.assertIn("Question-level schedule", page)
        self.assertIn("Topic Retention Schedule", page)
        self.assertNotIn("DLMS-129", page)
        self.assertIn('action="/native-spaced-review/generate"', page)
        self.assertIn("Review Due Questions", page)
        self.assertNotIn("Start Due Review", page)
        self.assertIn('id="nrsBatchSize"', page)
        self.assertIn('aria-describedby="nrsBatchSummary"', page)
        self.assertIn(
            'id="nrsBatchSummary" class="native-review-batch-summary" role="status" aria-live="polite" aria-atomic="true"',
            page,
        )
        self.assertIn("function updateNativeBatchSummary()", page)
        self.assertIn(
            "addEventListener('change',updateNativeBatchSummary)", page
        )
        self.assertIn("does not replace Anki export", page)
        self.assertIn("Generated practice history", page)
        self.assertNotIn("Canonical identity", page)
        self.assertIn('action="/spaced-review/generate"', page)


if __name__ == "__main__":
    unittest.main()
