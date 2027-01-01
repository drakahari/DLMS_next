"""Keep the supported Anki decks and full-quiz TSV working on the current schema."""

import io
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation


ensure_test_data_isolation()
import app as dlms
from tests.current_schema import seed_current_quiz
from tests.csrf_test_utils import csrf_token


class AnkiTsvCurrentSchemaTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-anki-tsv-schema-")
        self.addCleanup(self.temporary.cleanup)
        self.db_path = Path(self.temporary.name) / "results.db"
        dlms.bootstrap_database(str(self.db_path), require_owned_root=False)

        db_path_patch = mock.patch.object(dlms, "DB_PATH", str(self.db_path))
        db_path_patch.start()
        self.addCleanup(db_path_patch.stop)
        self.client = dlms.app.test_client()

        conn = sqlite3.connect(self.db_path)
        try:
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(questions)")
            }
        finally:
            conn.close()
        self.assertIn("question_number", columns)
        self.assertIn("question_text", columns)
        self.assertNotIn("number", columns)
        self.assertNotIn("text", columns)

    def _insert_quiz_question(self):
        seed_current_quiz(
            dlms.get_db,
            "Quiz One",
            "quiz-one.html",
            [{
                "id": 31,
                "number": 9,
                "question": "What\tis <x>?",
                "choices": [
                    {"label": "A", "text": "Alpha\tvalue", "is_correct": False},
                    {"label": "B", "text": "Beta", "is_correct": True},
                ],
            }],
            quiz_id=3,
        )

    def _insert_missed_attempt(self):
        self._insert_quiz_question()
        conn = sqlite3.connect(self.db_path)
        try:
            # One repeated miss and one different question in the same attempt
            # let the two live export paths prove their selection rules.
            conn.execute("INSERT INTO questions (id, quiz_id, question_number, question_text) VALUES (32, 3, 2, 'Other synthetic question')")
            conn.executemany(
                """
                INSERT INTO attempts (
                    id, quiz_id, score, total, percent, mode, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [("attempt-current", 3, 0, 2, 0, "Exam", "2026-01-01T10:00:00"),
                 ("attempt-previous", 3, 0, 1, 0, "Exam", "2025-12-20T10:00:00")],
            )
            conn.executemany(
                """
                INSERT INTO missed_questions (
                    attempt_id, owner_attempt_id, question_id, live_question_id, attempt_question_number,
                    question_text, choices_text, correct_text, correct_letters
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [("attempt-current", "attempt-current", 31, 31, 1, "What is <x>?", "A. Alpha value\nB. Beta", "B. Beta", "B"),
                 ("attempt-current", "attempt-current", 32, 32, 2, "Other synthetic question", "A. Other A\nB. Other B", "A. Other A", "A"),
                 ("attempt-previous", "attempt-previous", 31, 31, 1, "What is <x>?", "A. Alpha value\nB. Beta", "B. Beta", "B")],
            )
            conn.row_factory = sqlite3.Row
            from tests.test_anki_domain import seed_exam_proof
            seed_exam_proof(conn, "attempt-current", 3, 31, 1, 0, "2026-01-01 10:00:00")
            seed_exam_proof(conn, "attempt-previous", 3, 31, 1, 0, "2025-12-20 10:00:00", include_uid=False)
            conn.commit()
        finally:
            conn.close()

    def test_quiz_tsv_succeeds_and_preserves_content_on_current_schema(self):
        self._insert_quiz_question()

        response = self.client.get("/export/anki/quiz/3")

        self.assertEqual(200, response.status_code)
        self.assertEqual(
            "Front\tBack\tTags\n"
            "<b>What is <x>?</b><br><br>A. Alpha value<br>B. Beta\t"
            "<b>Correct answer:</b> B<br><br>B. Beta\tQuiz_One",
            response.get_data(as_text=True),
        )
        self.assertEqual(
            "attachment; filename=quiz_3_anki.tsv",
            response.headers["Content-Disposition"],
        )

    def test_quiz_tsv_empty_database_preserves_header_only_response(self):
        response = self.client.get("/export/anki/quiz/99")

        self.assertEqual(200, response.status_code)
        self.assertEqual("Front\tBack\tTags", response.get_data(as_text=True))
        self.assertEqual(
            "attachment; filename=quiz_99_anki.tsv",
            response.headers["Content-Disposition"],
        )

    def test_obsolete_missed_tsv_post_is_not_registered(self):
        response = self.client.post(
            "/export/anki/missed",
            json={"attempt_id": "attempt-current", "attempt_question_numbers": [1]},
            headers={"X-CSRFToken": csrf_token(self.client)},
        )
        self.assertEqual(404, response.status_code)
        self.assertNotIn("Content-Disposition", response.headers)
        self.assertNotIn(b"Front\tBack\tTags", response.data)
        self.assertNotEqual(b"PK", response.data[:2])

    def _assert_anki_deck_download(self, response, separator=". "):
        self.assertEqual(200, response.status_code)
        self.assertIn(".apkg", response.headers["Content-Disposition"])
        try:
            with zipfile.ZipFile(io.BytesIO(response.get_data())) as deck:
                self.assertIsNone(deck.testzip())
                collection = Path(self.temporary.name) / "collection.anki2"
                collection.write_bytes(deck.read("collection.anki2"))
        finally:
            response.close()
        with closing(sqlite3.connect(collection)) as conn:
            self.assertEqual(("ok",), conn.execute("PRAGMA quick_check").fetchone())
            (fields,), = conn.execute("SELECT flds FROM notes JOIN cards ON notes.id = cards.nid")
        front, back = (field.replace("\t", " ") for field in fields.split(chr(31)))
        self.assertIn("What is &lt;x&gt;?", front)
        self.assertNotIn("<x>", front)
        self.assertLess(front.index("A" + separator + "Alpha value"), front.index("B" + separator + "Beta"))
        self.assertIn("B" + separator + "Beta", back)
        self.assertNotIn("A" + separator + "Alpha value", back)

    def test_exam_review_exports_selected_missed_questions_as_apkg(self):
        self._insert_missed_attempt()
        self._assert_anki_deck_download(self.client.post(
            "/export/anki",
            json={"attempt_id": "attempt-current", "attempt_question_numbers": [1]},
            headers={"X-CSRFToken": csrf_token(self.client)},
        ))

    def test_anki_tools_exports_filtered_missed_questions_as_apkg(self):
        self._insert_missed_attempt()
        self._assert_anki_deck_download(self.client.post(
            "/anki/export/missed",
            data={"quiz_id": "3", "min_misses": "2", "missed_status": "all"},
            headers={"X-CSRFToken": csrf_token(self.client, "/anki")},
        ), separator=" — ")


if __name__ == "__main__":
    unittest.main()
