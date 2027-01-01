import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from dlms.routes import pdf_import as pdf_routes
from dlms.parsing.smart_pdf import pdf_explicit_answer_count
from tests.csrf_test_utils import csrf_token


class SmartPDFReviewContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dlms-pdf-review-contract-")
        root = Path(self.temp.name)
        self.drafts = root / "drafts"
        self.banks = root / "banks"
        self.patchers = [
            mock.patch.object(dlms, "PDF_IMPORT_DRAFT_FOLDER", str(self.drafts)),
            mock.patch.object(dlms, "PDF_QUESTION_BANK_FOLDER", str(self.banks)),
        ]
        for patcher in self.patchers:
            patcher.start()
        self.client = dlms.app.test_client()

    def tearDown(self):
        for patcher in reversed(self.patchers):
            patcher.stop()
        self.temp.cleanup()

    def _draft(self, draft_id, choices, correct="A", **question_fields):
        question = {
            "number": 1,
            "question": "Which choices are correct?",
            "choices": choices,
            "correct": correct,
            "declared_answer_text": "",
            "explanation": "Explanation",
            "choice_feedback": {},
            "pages": [1],
            "status": "complete",
            "issues": [],
        }
        question.update(question_fields)
        draft = {
            "id": draft_id,
            "document_type": "question_bank",
            "source_name": "source.pdf",
            "page_count": 1,
            "quiz_title": "Review Contract",
            "exam_minutes": 30,
            "summary": {"detected": 1, "complete": 1, "review": 0, "incomplete": 0},
            "detection": {"recovery_mode": False},
            "questions": [question],
        }
        dlms._save_pdf_import_draft(draft)
        return draft

    @staticmethod
    def _choices(count):
        return [
            {"label": chr(ord("A") + index), "text": f"Choice {index + 1}"}
            for index in range(count)
        ]

    def _save(self, draft_id, choices, answers, mode="single", **payload_fields):
        payload = {
            "index": 0,
            "delete": False,
            "question": "Which choices are correct?",
            "choices": choices,
            "correct_answers": answers,
            "answer_mode": mode,
            "correctness_confirmed": True,
            "explanation": "Explanation",
            "feedback": {},
        }
        payload.update(payload_fields)
        return self.client.post(
            f"/pdf-import/save/{draft_id}",
            data={
                "quiz_title": "Review Contract",
                "exam_minutes": "30",
                "review_payload": json.dumps([payload]),
                "csrf_token": csrf_token(self.client),
            },
        )

    def _saved_bank(self, response):
        bank_id = response.headers["Location"].rsplit("/", 1)[-1]
        return dlms._load_pdf_question_bank(bank_id)

    def test_import_preserves_grading_symbols_and_stops_contradictory_keys(self):
        for declared, selected in (("-2", "2"), ("2.5", "25"), ("5%", "5"),
                                   ("C++", "C"), ("Saturn", "Earth"), ("<", ">")):
            for heading in ("Correct Answer", "Answer"):
                with self.subTest(declared=declared, heading=heading):
                    lines = ["Question 1", "Which value?", f"A) {declared}", f"B) {selected}",
                             f"{heading}: B - {declared}"]
                    question, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                    self.assertEqual("review", question["status"])
                    self.assertEqual([], question["correct_answers"])
                    self.assertEqual("", question["correct"])
                    self.assertTrue(question["correctness_confirmation_required"])
                    self.assertFalse(question["correctness_confirmed"])
                    self.assertEqual(declared, question["declared_answer_text"])
                    self.assertEqual(selected, question["choices"][1]["text"])
                    lines[-1] = f"Correct Answer: A - {declared}"
                    matched, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                    self.assertEqual(["A"], matched["correct_answers"])
                    self.assertEqual("complete", matched["status"])

    def test_multiple_instruction_with_one_key_needs_review(self):
        lines = ["Question 1", "Select two even numbers.", "A. 2", "B. 3", "C. 4", "Answer: A"]
        question, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
        self.assertEqual("review", question["status"])
        self.assertEqual("multiple", question["answer_mode"])
        self.assertEqual([], question["correct_answers"])
        self.assertTrue(question["correctness_confirmation_required"])
        self.assertIn("Answer: A", " ".join(question["issues"]))

    def test_multiple_key_conflicts_require_an_explicit_set_not_a_guess(self):
        for declarations in (
            ["Correct Answers: A, B", "Answer: C"],
            ["Answers: A and C", "Correct Answer: B"],
            ["Answer: A, C", "Answer: B"],
            ["Correct Answers: A and C - One and two"],
        ):
            with self.subTest(keys=declarations):
                lines = ["Question 1", "Which numbers?", "A. One", "B. Two", "C. Three",
                         *declarations, "Check the arithmetic."]
                question, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual("review", question["status"])
                self.assertTrue(question["correctness_confirmation_required"])
                self.assertEqual([], question["correct_answers"])
                self.assertEqual("multiple", question["answer_mode"])
                self.assertEqual("Check the arithmetic.", question["explanation"])
                self.assertTrue(all(key in " ".join(question["issues"]) for key in declarations))

    def test_later_answer_text_or_malformed_label_does_not_reuse_first_key(self):
        for second in ("Answer: Rain gauge", "Answer: B, /", "Answer: (B)"):
            with self.subTest(second=second):
                lines = ["Question 1", "Which tool measures temperature?",
                         "A. Thermometer", "B. Rain gauge", "Correct Answer: A", second]
                q, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual("review", q["status"])
                self.assertEqual([], q["correct_answers"])
                self.assertTrue(q["correctness_confirmation_required"])
                self.assertIn(second, " ".join(q["issues"]))
                self.assertNotIn(second, q["explanation"])
        lines[-2:] = ["Answer: Rain gauge", "Correct Answer: A"]
        q, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
        self.assertEqual([], q["correct_answers"])
        self.assertTrue(q["correctness_confirmation_required"])
        self.assertEqual("Rain gauge", q["choices"][1]["text"])
        for prose in ("this note describes the reasoning.", "A/B testing compares alternatives.",
                      "C++ is irrelevant here.", "A and B tests are outside scope."):
            with self.subTest(prose=prose):
                lines[-2:] = ["Correct Answer: A", f"Answer: {prose}"]
                q, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual(["A"], q["correct_answers"])
                self.assertIn(lines[-1], q["explanation"])

    def test_terminal_key_attaches_by_unique_number_and_not_row_order(self):
        prompt = [
            "11. Which tool measures temperature?",
            "A. Thermometer", "B. Rain gauge",
            "29. Which tool measures rainfall?",
            "A. Thermometer", "B. Rain gauge",
        ]
        for rows, expected in (
            (["29. B", "11. A"], [["A"], ["B"]]),
            (["29. B"], [[], ["B"]]),
            (["11. B", "29. B", "11. A"], [[], ["B"]]),
            (["29. B", "11. C"], [[], ["B"]]),
            (["29. B", "11. A/B"], [[], ["B"]]),
        ):
            with self.subTest(rows=rows):
                pages = [{"page": 1, "lines": prompt},
                         {"page": 2, "lines": ["Answer Key", *rows]}]
                result = dlms._pdf_parse_question_bank(pages)
                self.assertEqual([11, 29], [q["number"] for q in result["questions"]])
                self.assertEqual(expected, [q["correct_answers"] for q in result["questions"]])
                self.assertEqual("Rain gauge", result["questions"][-1]["choices"][-1]["text"])
                self.assertEqual("question_bank", dlms._pdf_detect_document_type(pages)[0])
        single = [{"page": 1, "lines": [*prompt[:3], "Answer Key", "11. A"]}]
        self.assertEqual(["A"], dlms._pdf_parse_question_bank(single)["questions"][0]["correct_answers"])

    def test_terminal_key_does_not_override_conflict_or_make_fake_rows(self):
        lines = ["1. Which tool measures temperature?", "A. Thermometer", "B. Rain gauge",
                 "Correct Answer: A", "2. Which tool measures rainfall?",
                 "A. Thermometer", "B. Rain gauge", "Answer: B",
                 "Answer Key", "2. A", "1. A", "99. B"]
        result = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])
        q1, q2 = result["questions"]
        self.assertEqual(["A"], q1["correct_answers"])
        self.assertEqual([], q2["correct_answers"])
        self.assertTrue(q2["correctness_confirmation_required"])
        self.assertIn("inline answer (B)", " ".join(q2["issues"]))
        self.assertIn("2. A", " ".join(q2["issues"]))
        self.assertEqual("", q2["explanation"])
        self.assertIn("99. B", result["unassigned_text"])
        self.assertNotIn("2. A", result["unassigned_text"])

    def test_terminal_key_repeated_headings_remain_visible_and_conflict(self):
        pages = [
            {"page": 1, "lines": [
                "1. Which tool measures temperature? Select 1 option.",
                "A. Thermometer", "B. Rain gauge",
                "2. Which tool measures rainfall?", "A. Thermometer", "B. Rain gauge",
            ]},
            {"page": 2, "lines": ["Answer Key", "1. A"]},
            {"page": 3, "lines": ["Answer Key", "1. B", "2. B"]},
        ]
        cleaned, removed = dlms._pdf_suppress_repeated_margins(pages)
        self.assertNotIn("Answer Key", removed)
        q1, q2 = dlms._pdf_parse_question_bank(cleaned)["questions"]
        self.assertEqual([], q1["correct_answers"])
        self.assertTrue(q1["correctness_confirmation_required"])
        self.assertIn("1. A; 1. B", " ".join(q1["issues"]))
        self.assertEqual(["B"], q2["correct_answers"])
        self.assertEqual("Rain gauge", q2["choices"][1]["text"])

    def test_low_confidence_terminal_key_text_is_preserved_for_manual_repair(self):
        pages = [{"page": 1, "lines": [
            "1. Photosynthesis in leaves", "A. Light", "B. Water", "Answer Key", "1. A",
        ]}]
        result = dlms._pdf_question_recovery_result(pages)
        q, = result["questions"]
        self.assertEqual("incomplete", q["status"])
        self.assertEqual([], q["correct_answers"])
        self.assertIn("Answer Key", result["unassigned_text"])
        self.assertIn("1. A", result["unassigned_text"])

    def test_quantity_and_nonexact_phrasing_do_not_impose_a_count(self):
        for stem in (
            "Select 3% concentration.", "Select 5 V output.", "Select 3.3 volts.",
            "Select 3,000 bytes.", "Select 3:1 ratio.",
            "Select two choices or more.", "Choose two answers, or three if allowed.",
            "Choose two correct answers as a minimum.", "Choose 2–3 answers.",
            "Select up to three.", "Choose two-factor authentication.",
        ):
            with self.subTest(stem=stem):
                self.assertIsNone(pdf_explicit_answer_count(stem))
        self.assertEqual(3, pdf_explicit_answer_count("Which work? Select exactly three."))
        self.assertEqual(3, pdf_explicit_answer_count("Select 3 available boards."))
        self.assertEqual(1, pdf_explicit_answer_count("Select 1 available board."))

    def test_malformed_label_run_never_guesses_a_key(self):
        for labels in ("ABD", "ABBCD", "BCD"):
            with self.subTest(labels=labels):
                lines = ["Question 1", "Which option?",
                         *[f"{label}. Choice {i}" for i, label in enumerate(labels)],
                         "Correct Answer: B"]
                q, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual([], q["correct_answers"])
                self.assertTrue(q["correctness_confirmation_required"])
                self.assertIn("not a clear A/B/C sequence", " ".join(q["issues"]))

    def test_prompt_exact_count_checked_on_parse_and_review_save(self):
        for prompt, key, expected in (
            ("Which fit? Choose two.", "A, B, C", []),
            ("Which fit? (Select 3)", "A, B", []),
            ("Select 1 answer.", "A", ["A"]),
            ("Select all that apply.", "A, B, C", ["A", "B", "C"]),
            ("Choose two answers.", "A, C", ["A", "C"]),
            ("Is Select 2.5 an example phrase?", "A, C", ["A", "C"]),
            ("Choose 2–3 answers.", "A, B, C", ["A", "B", "C"]),
        ):
            with self.subTest(prompt=prompt):
                lines = ["Question 1", prompt, "A. One", "B. Two", "C. Three",
                         f"Correct Answer: {key}"]
                q, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual(expected, q["correct_answers"])
        choices = self._choices(4)
        self._draft("count", choices)
        prompt = "Which fit? Choose two."
        rejected = self._save("count", choices, ["A", "B", "C"], mode="multiple", question=prompt,
                              explanation="Keep this repaired explanation")
        self.assertEqual("/pdf-import/review/count", rejected.location)
        self.assertFalse(list(self.banks.glob("*.json")))
        html = self.client.get(rejected.location).get_data(as_text=True)
        self.assertIn("exactly 2 correct", html)
        self.assertIn("Keep this repaired explanation", html)
        saved = self._saved_bank(self._save("count", choices, ["A", "C"], mode="multiple", question=prompt))
        self.assertEqual(["A", "C"], saved["questions"][0]["correct_answers"])

    def test_duplicate_choice_rejected_in_normal_and_fallback_saves(self):
        choices = [{"label": "A", "text": "Two words"}, {"label": "B", "text": " Two  words "}]
        draft = self._draft("dupes", choices)
        response = self.client.post("/pdf-import/save/dupes", data={
            "quiz_title": "Duplicate", "csrf_token": csrf_token(self.client),
        })
        self.assertEqual("/pdf-import/review/dupes", response.location)
        self.assertIn("duplicate", self.client.get(response.location).get_data(as_text=True))
        response = self._save("dupes", choices, ["A"])
        self.assertEqual("/pdf-import/review/dupes", response.location)
        self.assertFalse(list(self.banks.glob("*.json")))
        response = self._save("dupes", choices, ["A"], delete=True)
        self.assertFalse(self._saved_bank(response)["questions"][0]["active"])
        self.assertEqual(draft["questions"][0]["choices"], choices)

    def test_validation_retains_earlier_and_later_repairs_until_corrected(self):
        draft = self._draft("repairs", self._choices(3), correctness_confirmation_required=True)
        draft["questions"] = [dict(draft["questions"][0], number=n) for n in (1, 2, 3)]
        dlms._save_pdf_import_draft(draft)
        rows = [{
            "index": n, "delete": n == 2, "question": f"Repaired question {n}?",
            "choices": list(reversed(self._choices(3))), "answer_mode": "multiple",
            "correct_answers": ["C", "B"], "correctness_confirmed": n != 1,
            "feedback": {"C": "Moved note"}, "explanation": f"Reviewed {n}",
        } for n in range(3)]
        def submit():
            return self.client.post("/pdf-import/save/repairs", data={
                "quiz_title": "Edited title", "exam_minutes": "17", "csrf_token": csrf_token(self.client),
                "review_payload": json.dumps(rows),
            })
        response = submit()
        self.assertEqual("/pdf-import/review/repairs", response.location)
        html = self.client.get(response.location).get_data(as_text=True)
        self.assertIn('value="Edited title"', html)
        self.assertIn('value="17"', html)
        self.assertEqual(3, html.count('value="multiple" selected'))
        self.assertEqual(2, html.count('data-pdf-role="correctness-confirmed" checked'))
        self.assertIn('data-pdf-role="delete" checked', html)
        for i in range(3):
            self.assertIn(f"Repaired question {i}?", html)
            self.assertIn(f"Reviewed {i}", html)
            self.assertIn(f'name="choice_{i}_A" value="Choice 3"', html)
            self.assertIn(f'name="feedback_{i}_A"', html)
        self.assertEqual(3, html.count('value="A" checked data-pdf-role="multiple-correct"'))
        self.assertEqual(3, html.count('value="B" checked data-pdf-role="multiple-correct"'))
        self.assertEqual(3, html.count('data-choice-label="A">Moved note</textarea>'))
        self.assertFalse(list(self.banks.glob("*.json")))
        rows[1]["correctness_confirmed"] = True
        bank = self._saved_bank(submit())
        self.assertEqual([True, True, False], [q["active"] for q in bank["questions"]])
        for question in bank["questions"]:
            self.assertEqual(["A", "B"], question["correct_answers"])
            self.assertEqual({"A": "Moved note"}, question["choice_feedback"])
            self.assertEqual(1, question["explanation"].count("Moved note"))

    def test_sign_attached_to_numeric_key_is_not_mistaken_for_a_separator(self):
        for key in ("Correct Answer: B -2", "Answer: B -.25"):
            with self.subTest(key=key):
                value = key.split()[-1]
                lines = ["Question 1", "Which value?", f"A) {value}", f"B) {value[1:]}", key]
                question, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
                self.assertEqual("review", question["status"])
                self.assertEqual([], question["correct_answers"])
                self.assertTrue(question["correctness_confirmation_required"])
                self.assertIn(key, " ".join(question["issues"]))

    def test_duplicate_import_starts_unconfirmed_but_distinct_symbols_are_valid(self):
        lines = ["Question 1", "Which value?", "A) Two", "B) Two", "Correct Answer: A"]
        question, = dlms._pdf_parse_question_bank([{"page": 1, "lines": lines}])["questions"]
        self.assertEqual("review", question["status"])
        self.assertEqual([], question["correct_answers"])
        self.assertTrue(question["correctness_confirmation_required"])
        self.assertIn("duplicate", " ".join(question["issues"]).lower())
        choices = [{"label": label, "text": text} for label, text in zip("ABCDEFGH", (
            "2", "-2", "2.5", "25", "m", "M", "C", "C++",
        ))]
        self._draft("symbols", choices)
        self.assertEqual(choices, self._saved_bank(self._save("symbols", choices, ["A"]))["questions"][0]["choices"])

    def test_ordinary_form_retry_preserves_alternate_question_edits_not_glossary(self):
        draft = self._draft("alternate", self._choices(3), correctness_confirmation_required=True,
                            choice_feedback={"B": "Original note"})
        original = dict(draft, document_type="glossary", source_kind="user-provided-pdf", terms=[],
                        alternate_review={"document_type": "question_bank", "questions": draft["questions"],
                                          "summary": draft["summary"]})
        del original["questions"]
        dlms._save_pdf_import_draft(original)
        url = "/pdf-import/save/alternate?review_as=question_bank"
        form = {
            "quiz_title": "Changed", "exam_minutes": "23", "question_0": "Updated?",
            "choice_0_B": "Corrected", "choice_0_C": "Corrected", "feedback_0_B": "",
            "correct_0": ["A", "C"], "answer_mode_0": "multiple", "explanation_0": "",
            "confirmed_0": "1", "csrf_token": csrf_token(self.client),
        }
        response = self.client.post(url, data=form)
        self.assertEqual("/pdf-import/review/alternate?review_as=question_bank", response.location)
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Updated?", page)
        self.assertIn('name="feedback_0_B"', page)
        self.assertNotIn("Original note", page)
        self.assertIn('data-pdf-role="correctness-confirmed" checked', page)
        self.assertIn('value="multiple" selected', page)
        glossary = self.client.get("/pdf-import/review/alternate").get_data(as_text=True)
        self.assertIn('value="Review Contract"', glossary)
        self.assertNotIn("Updated?", glossary)
        self.assertEqual(original["alternate_review"], dlms._load_pdf_import_draft("alternate")["alternate_review"])
        form["choice_0_C"] = "Other"
        form.pop("confirmed_0")
        self.assertEqual(response.location, self.client.post(url, data=form).location)
        form["confirmed_0"] = "1"
        question, = self._saved_bank(self.client.post(url, data=form))["questions"]
        self.assertEqual(["A", "C"], question["correct_answers"])
        self.assertEqual("", question["explanation"])
        self.assertEqual({}, question["choice_feedback"])

    def test_retry_preserves_ocr_metadata_and_explicit_reconfirmation(self):
        draft = self._draft("ocr_retry", self._choices(3), correctness_confirmation_required=True,
                            ocr_metadata={"page_number": 2, "source_type": "pdf_page",
                                          "source_id": "page2", "label_origin": "source"})
        draft.update(source_kind="user-provided-pdf-ocr", ocr_batch={
            "sources": [{"id": "page2", "status": "processed", "page": 2}], "total": 1,
        })
        dlms._save_pdf_import_draft(draft)
        response = self._save("ocr_retry", self._choices(3), ["B"], question="Edited OCR?",
                              correctness_confirmed=False, feedback={"A": "Check OCR"})
        self.assertEqual("/pdf-import/review/ocr_retry", response.location)
        stored = dlms._load_pdf_import_draft("ocr_retry")
        self.assertEqual(draft["questions"], stored["questions"])
        self.assertEqual(draft["ocr_batch"], stored["ocr_batch"])
        with mock.patch.object(dlms, "_pdf_ocr_page_preview_path", return_value=Path(self.temp.name)):
            page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Temporary preview of PDF page 2", page)
        self.assertIn("Edited OCR?", page)
        self.assertIn("Check OCR", page)
        self.assertIn('value="B" checked data-pdf-role="single-correct"', page)
        self.assertNotIn('data-pdf-role="correctness-confirmed" checked', page)

    # Existing banks must remain readable without rewriting stored answer formats.
    def test_legacy_scalar_correct_loads_as_single_answer_without_rewriting_draft(self):
        choices = self._choices(4)
        original = self._draft("legacy_scalar", choices, correct="B")
        before = (self.drafts / "legacy_scalar.json").read_bytes()

        response = self.client.get("/pdf-import/review/legacy_scalar")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('value="single" selected', html)
        self.assertIn('value="B" checked data-pdf-role="single-correct"', html)
        self.assertEqual(before, (self.drafts / "legacy_scalar.json").read_bytes())
        self.assertEqual("B", original["questions"][0]["correct"])

    def test_new_banks_save_list_answers_for_supported_choice_counts(self):
        for count in (2, 6, 8, 26):
            with self.subTest(count=count):
                draft_id = f"choice_count_{count}"
                choices = self._choices(count)
                self._draft(draft_id, choices, correct="A")
                response = self._save(draft_id, choices, ["A"])
                self.assertEqual(response.status_code, 302)
                bank = self._saved_bank(response)
                question = bank["questions"][0]
                self.assertEqual(bank["schema_version"], 2)
                self.assertEqual(len(question["choices"]), count)
                self.assertEqual(question["choices"][-1]["label"], chr(64 + count))
                self.assertEqual(question["correct_answers"], ["A"])
                self.assertNotIn("correct", question)
                runtime = pdf_routes._pdf_bank_question_to_quiz(question, 1, bank)
                self.assertEqual(len(runtime["choices"]), count)
                self.assertEqual(runtime["correct"], ["A"])

    def test_more_than_26_choices_is_rejected_without_truncation_or_bank_save(self):
        draft_choices = self._choices(26)
        self._draft("too_many", draft_choices)
        submitted = draft_choices + [{"label": "AA", "text": "Choice 27"}]
        response = self._save("too_many", submitted, ["A"])
        self.assertTrue(response.headers["Location"].endswith("/pdf-import/review/too_many"))
        self.assertTrue((self.drafts / "too_many.json").exists())
        self.assertEqual([], list(self.banks.glob("*.json")))
        with self.client.session_transaction() as session:
            messages = [message for _category, message in session.get("_flashes", [])]
        self.assertTrue(any("more than 26" in message for message in messages))

    # Trace approved answer sets into the quiz runtime, where correctness affects grading.
    def test_multiple_answer_sets_convert_to_independent_runtime_correctness(self):
        for answers in (["A", "C"], ["A", "C", "F"]):
            with self.subTest(answers=answers):
                question = {
                    "number": 1,
                    "original_number": 1,
                    "question": "Select all.",
                    "choices": self._choices(6),
                    "correct_answers": answers,
                    "answer_mode": "multiple",
                }
                runtime = pdf_routes._pdf_bank_question_to_quiz(
                    question, 1, {"title": "Bank"}
                )
                self.assertEqual(runtime["correct"], answers)
                self.assertEqual(
                    [choice["label"] for choice in runtime["choices"] if choice["is_correct"]],
                    answers,
                )

    def test_legacy_duplicate_choice_blocks_generation_before_publication_or_accounting(self):
        bank = {
            "id": "legacy_dupes", "title": "Legacy",
            "questions": [
                {"number": 1, "question": "Valid?", "correct": "A", "choices": self._choices(2)},
                {"number": 2, "question": "Which is even?", "correct": "A", "choices": [
                    {"label": "A", "text": "Two"}, {"label": "B", "text": "Two"},
                ]},
            ],
        }
        self.banks.mkdir(exist_ok=True)
        path = self.banks / "legacy_dupes.json"
        path.write_text(json.dumps(bank), encoding="utf-8")
        before = path.read_bytes()
        with mock.patch.object(dlms, "_publish_quiz", return_value=(1, "legacy.html")) as publish, \
                mock.patch.object(dlms, "_save_pdf_question_bank") as save:
            response = self.client.post("/pdf-import/bank/legacy_dupes/generate", data={
                "quiz_title": "Practice", "selection_mode": "all", "csrf_token": csrf_token(self.client),
            })
        publish.assert_not_called()
        save.assert_not_called()
        self.assertEqual(before, path.read_bytes())
        self.assertEqual("/pdf-import/bank/legacy_dupes", response.location)
        with self.client.session_transaction() as session:
            message = session["_flashes"][-1][1].lower()
        self.assertIn("question 2", message)
        self.assertIn("duplicate", message)

    def test_legacy_bank_conversion_remains_supported(self):
        question = {
            "number": 1,
            "question": "Legacy?",
            "choices": self._choices(2),
            "correct": "B",
        }
        runtime = pdf_routes._pdf_bank_question_to_quiz(question, 1, {"title": "Legacy"})
        self.assertEqual(runtime["correct"], ["B"])

        self.banks.mkdir(exist_ok=True)
        (self.banks / "legacy.json").write_text(
            json.dumps({"id": "legacy", "questions": [question]}), encoding="utf-8"
        )
        loaded = dlms._load_pdf_question_bank("legacy")
        self.assertEqual(loaded["questions"][0]["correct"], "B")
        self.assertNotIn("correct_answers", loaded["questions"][0])

    def test_reorder_relabels_and_preserves_selected_choice_identity(self):
        choices = [
            {"label": "C", "text": "Third"},
            {"label": "A", "text": "First"},
            {"label": "B", "text": "Second"},
        ]
        self._draft("reordered", self._choices(3), correct="A")
        response = self._save("reordered", choices, ["C"])
        bank = self._saved_bank(response)
        question = bank["questions"][0]
        self.assertEqual(
            question["choices"],
            [
                {"label": "A", "text": "Third"},
                {"label": "B", "text": "First"},
                {"label": "C", "text": "Second"},
            ],
        )
        self.assertEqual(question["correct_answers"], ["A"])

    def test_single_and_multiple_modes_require_a_deliberate_valid_answer_set(self):
        for draft_id, mode, answers, expected in (
            ("single_many", "single", ["A", "B"], "exactly one"),
            ("multiple_one", "multiple", ["A"], "at least two"),
            ("none", "single", [], "at least one"),
        ):
            with self.subTest(mode=mode, answers=answers):
                choices = self._choices(3)
                self._draft(draft_id, choices)
                response = self._save(draft_id, choices, answers, mode=mode)
                self.assertTrue(response.headers["Location"].endswith(f"/pdf-import/review/{draft_id}"))
                with self.client.session_transaction() as session:
                    messages = [message for _category, message in session.get("_flashes", [])]
                self.assertTrue(any(expected in message for message in messages))

    def test_future_confirmation_requirement_is_enforced_but_normal_pdf_is_not_gated(self):
        choices = self._choices(2)
        self._draft(
            "confirmation_required",
            choices,
            correct="A",
            correctness_confirmation_required=True,
            correctness_confirmed=False,
        )
        response = self._save(
            "confirmation_required", choices, ["A"], correctness_confirmed=False
        )
        self.assertTrue(response.headers["Location"].endswith("/pdf-import/review/confirmation_required"))

        self._draft("normal_not_gated", choices, correct="A")
        response = self._save(
            "normal_not_gated", choices, ["A"], correctness_confirmed=False
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/pdf-import/bank/", response.headers["Location"])

    def test_dynamic_editor_contract_has_add_delete_reorder_and_mode_safeguard(self):
        self._draft("editor_contract", self._choices(2), correct="A")
        html = self.client.get("/pdf-import/review/editor_contract").get_data(as_text=True)
        for token in (
            'data-pdf-action="choice-add"',
            'data-pdf-action="choice-delete"',
            'data-pdf-action="choice-up"',
            'data-pdf-action="choice-down"',
            'data-pdf-role="single-correct"',
            'data-pdf-role="multiple-correct"',
            'id="questionReviewConfirmSelected" disabled',
            'id="questionReviewBulkConfirmationStatus" role="status" aria-live="polite" hidden',
            'id="questionReviewSkippedDetails" hidden',
            'id="questionReviewSkippedList"',
            'data-review-reset-confirmation-on-edit="true"',
            "Choose one correct answer before switching to single-answer mode.",
            'aria-live="polite"',
        ):
            self.assertIn(token, html)

        styles = Path(dlms.resource_path("static/style.css")).read_text(encoding="utf-8")
        editor_styles = styles[
            styles.index(".pdf-choice-editor-row {"):
            styles.index(".pdf-choice-field span")
        ]
        for token in (
            "var(--semantic-section-border)",
            "var(--semantic-section-surface)",
            "var(--theme-page-text",
            "var(--theme-accent",
        ):
            self.assertIn(token, editor_styles)

    def test_correctness_controls_render_only_the_active_mode_enabled(self):
        choices = self._choices(2)
        self._draft("single_controls", choices, correct="A", answer_mode="single")
        single_html = self.client.get(
            "/pdf-import/review/single_controls"
        ).get_data(as_text=True)
        self.assertEqual(0, single_html.count('data-pdf-role="single-correct-control" hidden'))
        self.assertEqual(2, single_html.count('data-pdf-role="multiple-correct-control" hidden'))
        self.assertEqual(2, single_html.count('disabled data-pdf-role="multiple-correct"'))

        self._draft(
            "multiple_controls",
            choices,
            correct=["A", "B"],
            answer_mode="multiple",
        )
        multiple_html = self.client.get(
            "/pdf-import/review/multiple_controls"
        ).get_data(as_text=True)
        self.assertEqual(2, multiple_html.count('data-pdf-role="single-correct-control" hidden'))
        self.assertEqual(0, multiple_html.count('data-pdf-role="multiple-correct-control" hidden'))
        self.assertEqual(2, multiple_html.count('disabled data-pdf-role="single-correct"'))

        styles = Path(dlms.resource_path("static/style.css")).read_text(encoding="utf-8")
        script = Path(dlms.resource_path("static/question-review.js")).read_text(
            encoding="utf-8"
        )
        self.assertIn(".pdf-correctness-controls [hidden] { display:none; }", styles)
        self.assertIn('singleInput.disabled = mode !== "single"', script)
        self.assertIn('multipleInput.disabled = mode !== "multiple"', script)
        self.assertIn("skippedList.replaceChildren()", script)
        self.assertIn("detail.textContent = `Question ${item.number}: ${item.reason}.`", script)


if __name__ == "__main__":
    unittest.main()
