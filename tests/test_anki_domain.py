"""Golden characterization coverage for the Anki domain/export helpers."""

import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from tests.current_schema import bootstrap_current_schema_database


def seed_exam_proof(conn, attempt, quiz_id, qid, slot, correct, instant, *, include_uid=True):
    """Attach the same server facts that the ordinary Exam route now saves."""
    from dlms.services.question_identity import new_question_uid
    from dlms.services.study_sessions import question_revision

    row = conn.execute("SELECT question_uid FROM questions WHERE id=?", (qid,)).fetchone()
    uid = row[0] or new_question_uid()
    conn.execute("UPDATE questions SET question_uid=?,canonical_question_uid=? WHERE id=?", (uid, uid, qid))
    proof = dict(question_number=slot, question_type="choice", question_revision=question_revision(conn.cursor(), qid))
    if include_uid:
        proof["question_uid"] = uid
    conn.execute("""INSERT INTO learning_events
        (event_type,quiz_id,question_id,attempt_id,mode,was_correct,response_json,occurred_at)
        VALUES ('exam_answer',?,?,?,'Exam',?,?,?)""", (quiz_id,qid,attempt,correct,json.dumps(proof),instant))


class AnkiDomainTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-anki-domain-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _database(self, name):
        return bootstrap_current_schema_database(
            self.root / name,
            bootstrap_database=dlms.bootstrap_database,
        )

    def test_quiz_rows_preserve_schema_field_order_and_card_order(self):
        database = self._database("quiz-rows.db")
        database.seed_quiz(
            "Network Review",
            "network-review.html",
            [
                {"id": 72, "number": 2, "question": " Second? "},
                {
                    "id": 71,
                    "number": 1,
                    "question": " First? ",
                    "choices": [
                        {"label": "B", "text": " Beta ", "is_correct": True},
                        {"label": "A", "text": " Alpha ", "is_correct": False},
                    ],
                },
            ],
            quiz_id=7,
        )

        with mock.patch.object(dlms, "get_db", side_effect=database.connect):
            title, rows = dlms.build_anki_rows_for_quiz("7")

        self.assertEqual("Network Review", title)
        self.assertEqual([1, 2], [row["question_number"] for row in rows])
        self.assertEqual(
            ["front", "back", "question_number", "question_id", "quiz_id"],
            list(rows[0]),
        )
        self.assertEqual("First?\n\nB. Beta\nA. Alpha", rows[0]["front"])
        self.assertEqual("Correct Answer\nB. Beta", rows[0]["back"])
        self.assertEqual("Second?", rows[1]["front"])
        self.assertEqual("Correct Answer", rows[1]["back"])

        self.assertEqual((None, []), dlms.build_anki_rows_for_quiz("not-an-id"))

    def test_missed_rows_preserve_schema_status_text_and_sorting(self):
        database = self._database("missed-rows.db")
        database.seed_quiz(
            "Security Quiz",
            "security-quiz.html",
            [
                {"id": i, "number": i - 10, "question": prompt,
                 "choices": [{"label": "A", "text":"No"}, {"label":"B", "text":"Yes", "is_correct":True}]}
                for i, prompt in [(11, "Recovered?"), (12, "Weak?")]
            ],
            quiz_id=1,
        )
        connection = database.connect()
        try:
            connection.executemany(
                """
                INSERT INTO attempts (
                    id, quiz_id, completed_at, score, total, percent, mode
                ) VALUES (?, ?, ?, 0, 1, 0, 'Exam')
                """,
                [
                    ("a1", 1, "2026-01-01T10:00:00"),
                    ("a2", 1, "2026-01-02T10:00:00"),
                    ("a3", 1, "2026-01-03T10:00:00"),
                ],
            )
            connection.executemany(
                """
                INSERT INTO missed_questions (
                    id, attempt_id, owner_attempt_id, question_id, live_question_id, attempt_question_number,
                    question_text, choices_text, correct_text, correct_letters
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (1, "a1", "a1", 11, 11, 1, "Recovered?", "A. No\nB. Yes", "B. Yes", "B"),
                    (2, "a2", "a2", 12, 12, 2, "Weak?", "A. No\nB. Yes", "B. Yes", "B"),
                    (3, "a3", "a3", 12, 12, 2, "Weak?", "A. No\nB. Yes", "B. Yes", "B"),
                ],
            )
            seed_exam_proof(connection, "a1", 1, 11, 1, 0, "2026-01-01 10:00:00")
            seed_exam_proof(connection, "a2", 1, 11, 1, 1, "2026-01-01T11:00:00-01:00")
            seed_exam_proof(connection, "a2", 1, 12, 2, 0, "2026-01-02 10:00:00")
            seed_exam_proof(connection, "a3", 1, 12, 2, 0, "2026-01-03 10:00:00")
            connection.commit()
        finally:
            connection.close()

        with mock.patch.object(dlms, "get_db", side_effect=database.connect):
            rows = dlms.build_anki_rows_for_missed(None, 1, "all")

        self.assertEqual(["currently_weak", "recovered"], [row["recovery_status"] for row in rows])
        self.assertEqual(
            [
                "front", "back", "quiz_title", "quiz_id", "question_number",
                "question_id", "miss_count", "recovery_status",
            ],
            list(rows[0]),
        )
        self.assertEqual("Weak?\n\nA — No\nB — Yes", rows[0]["front"])
        self.assertEqual(
            "Correct Answer (current)\nB — Yes\n\nMissed in DLMS: 2 times\n"
            "DLMS status: Recovery not verified",
            rows[0]["back"],
        )
        self.assertEqual(2, rows[0]["miss_count"])
        self.assertEqual("DLMS status: Recovered Later", rows[1]["back"].splitlines()[-1])

    def test_missed_current_export_fails_closed_and_uses_server_utc(self):
        from contextlib import closing
        from dlms.services.question_identity import new_question_uid

        database = self._database("strict-misses.db")
        database.seed_quiz("Synthetic", "synthetic.html", [{
            "id": 11, "number": 1, "question": "Verified prompt?",
            "choices": [{"label": "A", "text": "First", "is_correct": True},
                        {"label": "B", "text": "Second"}],
        }], quiz_id=1)
        with closing(database.connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO attempts(id,quiz_id,score,total,percent,mode,completed_at) VALUES(?,1,0,1,0,'Exam',?)",
                [("miss-1", "2026-01-02T06:00:00+08:00"),
                 ("miss-2", "2026-01-01T23:00:00-02:00"),
                 ("success", "2026-01-03T00:00:00+00:00"),
                 ("no-identity", "2026-01-04T00:00:00+00:00")])
            conn.executemany("""INSERT INTO missed_questions
                (attempt_id,owner_attempt_id,attempt_question_number,question_text) VALUES (?,?,1,'Original')""",
                [("miss-1","miss-1"), ("miss-2","miss-2"), ("no-identity","no-identity")])
            seed_exam_proof(conn, "miss-1", 1, 11, 1, 0, "2026-01-02T06:00:00+08:00")
            seed_exam_proof(conn, "miss-2", 1, 11, 1, 0, "2026-01-01T23:00:00-02:00")
            seed_exam_proof(conn, "success", 1, 11, 1, 1, "2026-01-02T02:00:00+02:00")

        with mock.patch.object(dlms, "get_db", side_effect=database.connect):
            rows = dlms.build_anki_rows_for_missed(1)
            self.assertEqual(1, rows.skipped_misses)
            self.assertEqual(2, rows[0]["miss_count"])
            self.assertIn("Recovery not verified", rows[0]["back"])
            with closing(database.connect()) as conn, conn:
                # A tie after normalizing offsets still does not prove later recovery.
                conn.execute("UPDATE learning_events SET occurred_at='2026-01-02T03:00:00+02:00' WHERE attempt_id='success'")
            self.assertEqual([], dlms.build_anki_rows_for_missed(1, 1, "recovered"))
            with closing(database.connect()) as conn, conn:
                # Two claims for one ordinal do not identify which answer was graded.
                seed_exam_proof(conn, "miss-2", 1, 11, 1, 0, "2026-01-02 01:00:00")
            rows = dlms.build_anki_rows_for_missed(1)
            self.assertEqual(2, rows.skipped_misses)
            self.assertEqual(1, rows[0]["miss_count"])
            with closing(database.connect()) as conn, conn:
                uid = new_question_uid()
                conn.execute("UPDATE questions SET question_uid=?,canonical_question_uid=?", (uid, uid))
            rows = dlms.build_anki_rows_for_missed(1)
            self.assertEqual([], rows)
            self.assertEqual(3, rows.skipped_misses)

    def test_law_parser_preserves_aliases_headings_unicode_and_schema(self):
        cards = dlms.parse_law_flashcards_text(
            """
            **Flashcard #1:**
            **Front:** Café duty?
            **Back:** Reasonable care & prudence.

            Flashcard 2
            Q: What is consideration?
            Continued question text.
            A: A bargained-for exchange.

            Front: Incomplete card
            """
        )

        self.assertEqual(
            [
                {"front": "** Café duty?", "back": "** Reasonable care & prudence."},
                {
                    "front": "What is consideration?\nContinued question text.",
                    "back": "A bargained-for exchange.",
                },
            ],
            cards,
        )
        self.assertEqual(["front", "back"], list(cards[0]))
        self.assertEqual([], dlms.parse_law_flashcards_text("unlabeled text"))

    def test_law_selection_preserves_case_order_prefixes_and_metadata(self):
        law_cases = [
            {"id": "b", "title": "Beta", "course": "Contracts"},
            {"id": "a", "title": "Alpha", "course": "Contracts"},
        ]
        loaded = {
            "a": ({"id": "a", "title": "Alpha", "course": "Contracts"}, [{"front": "A?", "back": "A."}]),
            "b": ({"id": "b", "title": "Beta", "course": "Contracts"}, [{"front": "B?", "back": "B."}]),
        }

        with mock.patch.object(dlms, "get_anki_law_case_choices", return_value=law_cases), mock.patch.object(
            dlms, "load_law_flashcards_for_case", side_effect=lambda case_id: loaded[case_id]
        ):
            metadata, rows = dlms.load_law_flashcards_for_selection(case_ids=["a", "b"])

        self.assertEqual(
            {"course": None, "case_count": 2, "case_titles": ["Beta", "Alpha"]},
            metadata,
        )
        self.assertEqual(["Beta\n\nB?", "Alpha\n\nA?"], [row["front"] for row in rows])

    def test_custom_rows_preserve_source_order_tokens_and_deduplication(self):
        quiz_card = {"front": "Question?", "back": "Answer", "question_id": 10}
        missed_card = {
            "front": "Question?", "back": "Answer", "quiz_title": "Quiz One",
            "quiz_id": 1, "question_id": 10, "question_number": 1,
        }
        law_card = {"front": "Rule?", "back": "Rule."}

        with mock.patch.object(dlms, "get_anki_quiz_choices", return_value=[{"id": 1}]), mock.patch.object(
            dlms, "build_anki_rows_for_quiz", return_value=("Quiz One", [quiz_card])
        ), mock.patch.object(
            dlms, "build_anki_rows_for_missed", return_value=[missed_card]
        ), mock.patch.object(
            dlms,
            "get_anki_law_case_choices",
            return_value=[{"id": "case", "title": "Case", "course": "Law"}],
        ), mock.patch.object(
            dlms,
            "load_law_flashcards_for_case",
            return_value=({"title": "Case", "course": "Law"}, [law_card]),
        ):
            rows = dlms.build_custom_anki_rows(
                ["quiz:1:10"], ["missed:1:10"], ["law:case:1"]
            )

        self.assertEqual(2, len(rows))
        self.assertEqual("Quiz One\n\nQuestion?", rows[0]["front"])
        self.assertEqual("Law · Case\n\nRule?", rows[1]["front"])
        self.assertEqual([], dlms.build_custom_anki_rows())

    def test_quiz_tsv_escapes_literal_html_and_preserves_delimiters_and_newlines(self):
        database = self._database("quiz-tsv.db")
        database.seed_quiz(
            "Quiz One",
            "quiz-one.html",
            [{
                "id": 31,
                "number": 1,
                "question": "What\tis <x>?",
                "choices": [
                    {"label": "A", "text": "Alpha\tvalue", "is_correct": False},
                    {"label": "B", "text": "Beta", "is_correct": True},
                ],
            }],
            quiz_id=3,
        )

        with mock.patch.object(dlms, "get_db", side_effect=database.connect):
            tsv = dlms.export_anki_tsv_for_quiz(3)

        self.assertEqual(
            "Front\tBack\tTags\n"
            "<b>What is &lt;x&gt;?</b><br><br>A. Alpha value<br>B. Beta\t"
            "<b>Correct answer:</b> B<br><br>B. Beta\tQuiz_One",
            tsv,
        )
        self.assertFalse(tsv.endswith("\n"))

        empty_database = self._database("empty-quiz-tsv.db")
        with mock.patch.object(
            dlms, "get_db", side_effect=empty_database.connect
        ):
            self.assertEqual(
                "Front\tBack\tTags", dlms.export_anki_tsv_for_quiz(99)
            )

    def test_apkg_generation_preserves_model_deck_notes_and_html_escaping(self):
        observed = {}

        class Model:
            def __init__(self, model_id, name, *, fields, templates):
                observed["model"] = (model_id, name, fields, templates)

        class Deck:
            def __init__(self, deck_id, name):
                observed["deck"] = (deck_id, name)
                self.notes = []

            def add_note(self, note):
                self.notes.append(note)

        class Note:
            def __init__(self, *, model, fields):
                observed.setdefault("notes", []).append((model, fields))

        class Package:
            def __init__(self, deck):
                observed["package_deck"] = deck

            def write_to_file(self, path):
                Path(path).write_bytes(b"representative-apkg")

        fake_genanki = types.SimpleNamespace(
            Model=Model, Deck=Deck, Note=Note, Package=Package
        )

        with mock.patch.object(dlms, "genanki", fake_genanki), mock.patch.object(
            dlms.random, "randrange", return_value=1234567890
        ):
            path = dlms.export_quiz_to_apkg(
                "Deck::Name",
                [{"front": "<b>&\nTwo", "back": '"Answer"'}],
            )

        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        self.assertTrue(path.endswith(".apkg"))
        self.assertEqual(b"representative-apkg", Path(path).read_bytes())
        self.assertEqual(
            (
                1607392319,
                "AutoQuiz Model",
                [{"name": "Front"}, {"name": "Back"}],
                [{"name": "Card 1", "qfmt": "{{Front}}", "afmt": "<hr id='answer'>{{Back}}"}],
            ),
            observed["model"],
        )
        self.assertEqual((1234567890, "Deck::Name"), observed["deck"])
        self.assertEqual(
            ["&lt;b&gt;&amp;<br>Two", "&quot;Answer&quot;"],
            observed["notes"][0][1],
        )
        self.assertIsInstance(observed["package_deck"].notes[0], Note)

        observed.clear()
        with mock.patch.object(dlms, "genanki", fake_genanki), mock.patch.object(
            dlms.random, "randrange", return_value=1234567890
        ):
            empty_path = dlms.export_quiz_to_apkg("Empty Deck", [])
        self.addCleanup(
            lambda: os.path.exists(empty_path) and os.remove(empty_path)
        )
        self.assertEqual([], observed["package_deck"].notes)


if __name__ == "__main__":
    unittest.main()
