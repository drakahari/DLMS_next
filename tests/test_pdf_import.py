import json, os, tempfile, unittest
from pathlib import Path
from unittest import mock

_TEMP = tempfile.TemporaryDirectory(prefix="dlms-pdf-tests-")
os.environ["QUIZAPP_DATA_DIR"] = _TEMP.name
from tests._isolation import ensure_test_data_isolation
ensure_test_data_isolation()
import app as dlms
from dlms.routes import pdf_import as pdf_import_routes
from tests.csrf_test_utils import csrf_token

class PDFImportParserTests(unittest.TestCase):
    @staticmethod
    def _neutral_choice_question(answer_line, *, final_choice_lines=None):
        final_choice_lines = final_choice_lines or ["E. Extended setting"]
        return [{"page": 1, "lines": [
            "1. Which settings satisfy the neutral example?",
            "A. Alpha setting",
            "B. Beta setting",
            "C. Gamma setting",
            "D. Delta setting",
            *final_choice_lines,
            answer_line,
            "The identified settings satisfy the stated rule.",
            "Why The Other Options Are Incorrect",
            "B. Beta does not satisfy the stated rule.",
            "D. Delta does not satisfy the stated rule.",
        ]}]

    def test_landing_and_review_use_pdf_and_image_import_display_name(self):
        landing = dlms.app.test_client().get("/pdf-import").get_data(as_text=True)

        self.assertIn("<title>PDF &amp; Image Import - DLMS</title>", landing)
        self.assertIn('<div class="build-eyebrow">PDF &amp; IMAGE IMPORT</div>', landing)
        self.assertIn("<h1>PDF &amp; Image Import</h1>", landing)
        self.assertNotIn("Smart PDF", landing)

        review_template = (
            Path(dlms.__file__).resolve().parent
            / "templates"
            / "pdf_import"
            / "review-question-bank.html"
        ).read_text(encoding="utf-8")
        self.assertIn("PDF &amp; IMAGE IMPORT · REVIEW", review_template)
        self.assertIn("url_for('pdf_import.pdf_import_save'", review_template)

    def test_saved_bank_generators_use_back_navigation_wording(self):
        template_root = Path(dlms.__file__).resolve().parent / "templates" / "pdf_import"
        for template_name in ("question-bank.html", "terminology-bank.html"):
            with self.subTest(template=template_name):
                template = (template_root / template_name).read_text(encoding="utf-8")
                self.assertIn(
                    '<a class="build-secondary-link" href="/pdf-import">'
                    "← Back to PDF Banks</a>",
                    template,
                )
                self.assertNotIn(">All PDF Banks</a>", template)

    def test_empty_pages_preserve_exact_parser_and_detection_shapes(self):
        pages = [{"page": 1, "lines": []}, {"page": 2, "lines": []}]

        self.assertEqual(
            {
                "type": "multiple_choice_question_bank",
                "questions": [],
                "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0},
            },
            dlms._pdf_parse_question_bank(pages),
        )
        self.assertEqual(
            {"terms": [], "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0}},
            dlms._pdf_parse_glossary(pages),
        )
        self.assertEqual(
            (
                "unknown",
                {
                    "question_markers": 0,
                    "answer_markers": 0,
                    "question_records": 0,
                    "glossary_records": 0,
                },
            ),
            dlms._pdf_detect_document_type(pages),
        )

    def test_styled_glossary_metadata_preserves_exact_records_and_pages(self):
        terms = [
            ("Access Control", "Restricts access to authorized subjects."),
            ("Audit Trail", "Records system activities and events."),
            ("Encryption", "Transforms readable data into ciphertext."),
            ("Risk Appetite", "Describes the amount of risk accepted."),
        ]
        styled_lines = []
        for index, (term, definition) in enumerate(terms):
            styled_lines.append({
                "text": f"{term} {definition}",
                "y": 700 - index * 20,
                "fragments": [
                    {"text": term, "bold": True},
                    {"text": definition, "bold": False},
                ],
            })
        pages = [{"page": 3, "lines": [], "styled_lines": styled_lines}]

        result = dlms._pdf_parse_glossary(pages)

        self.assertEqual("style-aware", result["parser_mode"])
        self.assertEqual(
            {"detected": 4, "complete": 4, "review": 0, "incomplete": 0},
            result["summary"],
        )
        self.assertEqual(
            [
                {
                    "number": index,
                    "term": term,
                    "definition": definition,
                    "pages": [3],
                    "status": "complete",
                    "issues": [],
                }
                for index, (term, definition) in enumerate(terms, 1)
            ],
            result["terms"],
        )

    def test_repeated_margin_only_pages_become_empty_without_losing_page_numbers(self):
        pages = [
            {"page": 4, "lines": ["Course Header"]},
            {"page": 9, "lines": ["Course Header"]},
        ]

        cleaned, removed = dlms._pdf_suppress_repeated_margins(pages)

        self.assertEqual(["Course Header"], removed)
        self.assertEqual(
            [
                {"page": 4, "lines": [], "has_images": False},
                {"page": 9, "lines": [], "has_images": False},
            ],
            cleaned,
        )
        self.assertEqual([], dlms._pdf_question_recovery_result(cleaned)["questions"])
        self.assertEqual([], dlms._pdf_glossary_recovery_result(cleaned)["terms"])

    def test_document_detection_resolves_app_level_parser_helpers_at_call_time(self):
        pages = [{"page": 1, "lines": []}]
        question_result = {
            "questions": [],
            "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0},
        }
        glossary_result = {
            "terms": [],
            "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0},
        }

        with mock.patch.object(
            dlms, "_pdf_parse_question_bank", return_value=question_result
        ) as parse_questions, mock.patch.object(
            dlms, "_pdf_parse_glossary", return_value=glossary_result
        ) as parse_glossary:
            kind, detection = dlms._pdf_detect_document_type(pages)

        self.assertEqual("unknown", kind)
        self.assertEqual(0, detection["question_records"])
        parse_questions.assert_called_once_with(pages)
        parse_glossary.assert_called_once_with(pages)

    def test_question_bank_resolves_app_level_chunk_parser_at_call_time(self):
        pages = [{"page": 1, "lines": ["Question #8", "Question text"]}]
        parsed = {
            "number": 8,
            "question": "patched",
            "choices": [],
            "correct": "",
            "declared_answer_text": "",
            "explanation": "",
            "choice_feedback": {},
            "pages": [1],
            "status": "incomplete",
            "issues": [],
            "keep": True,
        }

        with mock.patch.object(dlms, "_pdf_parse_question_chunk", return_value=parsed) as parser:
            result = dlms._pdf_parse_question_bank(pages)

        self.assertEqual([parsed], result["questions"])
        parser.assert_called_once()

    def test_glossary_parser_resolves_app_level_styled_parser_at_call_time(self):
        pages = [{"page": 1, "lines": []}]
        styled = {
            "terms": [{"number": 1, "term": "Patched", "definition": "Result"}],
            "summary": {"detected": 1, "complete": 1, "review": 0, "incomplete": 0},
            "parser_mode": "style-aware",
        }

        with mock.patch.object(dlms, "_pdf_parse_glossary_styled", return_value=styled) as parser:
            result = dlms._pdf_parse_glossary(pages)

        self.assertIs(styled, result)
        parser.assert_called_once_with(pages)

    def test_question_answer_explanation_and_cross_page_feedback(self):
        pages = [
            {"page": 1, "lines": [
                "Question #1",
                "Which tool crafts packets?",
                "A. tcpdump",
                "B. Scapy",
                "C. dig",
                "D. grep",
                "Correct Answer: B — Scapy",
                "Scapy can craft packets.",
                "Why The Other Options Are Incorrect",
                "A. tcpdump captures packets.",
            ]},
            {"page": 2, "lines": [
                "C. dig queries DNS.",
                "D. grep searches text.",
                "Question #2",
                "Which value is two?",
                "A. one",
                "B. two",
                "Correct Answer: B — two",
                "Two is the requested value.",
            ]},
        ]
        result = dlms._pdf_parse_question_bank(pages)
        self.assertEqual(result["summary"]["detected"], 2)
        q1 = result["questions"][0]
        self.assertEqual(q1["correct"], "B")
        self.assertEqual(q1["correct_answers"], ["B"])
        self.assertEqual(q1["answer_mode"], "single")
        self.assertEqual(q1["choices"][1]["text"], "Scapy")
        self.assertIn("craft packets", q1["explanation"])
        self.assertIn("captures packets", q1["choice_feedback"]["A"])
        self.assertIn(2, q1["pages"])

    def test_parenthesized_feedback_stays_with_each_choice_across_pages(self):
        for first, second in (("B) ", "C) "), ("B.", "C)"), ("B)", "C. ")):
            with self.subTest(first=first, second=second):
                pages = [
                    {"page": 1, "lines": [
                        "Question #1", "Which letter comes first?",
                        "A) Alpha", "B) Beta", "C) Gamma", "Answer: A",
                        "Alpha comes first.", "Why The Other Options Are Incorrect",
                        first + "Beta comes",
                    ]},
                    {"page": 2, "lines": ["second.", second + "Gamma comes third."]},
                ]
                question, = dlms._pdf_parse_question_bank(pages)["questions"]
                self.assertEqual(question["correct_answers"], ["A"])
                self.assertEqual(question["explanation"], "Alpha comes first.")
                self.assertEqual(question["choice_feedback"], {
                    "B": "Beta comes second.", "C": "Gamma comes third.",
                })

    def test_explicit_multi_answer_key_forms_share_structural_parsing(self):
        cases = (
            ("Correct Answer: A, C", ["A", "C"]),
            ("Correct Answer: A, C, E", ["A", "C", "E"]),
            ("Correct Answers: A and C", ["A", "C"]),
            ("Correct Answer: A, C and E", ["A", "C", "E"]),
            ("✅ Correct Answer: A, E", ["A", "E"]),
            ("Correct Answers: B, D✅", ["B", "D"]),
        )

        for answer_line, expected in cases:
            with self.subTest(answer_line=answer_line):
                pages = self._neutral_choice_question(answer_line)
                result = dlms._pdf_parse_question_bank(pages)
                question = result["questions"][0]

                self.assertEqual(question["correct_answers"], expected)
                self.assertEqual(question["correct"], "")
                self.assertEqual(question["answer_mode"], "multiple")
                self.assertEqual(question["choices"][-1]["text"], "Extended setting")
                self.assertNotIn("Correct Answer", question["choices"][-1]["text"])
                self.assertEqual(
                    question["explanation"],
                    "The identified settings satisfy the stated rule.",
                )
                self.assertIn("does not satisfy", question["choice_feedback"]["B"])
                self.assertEqual(question["status"], "complete")

                kind, detection = dlms._pdf_detect_document_type(pages, result)
                self.assertEqual(kind, "question_bank")
                self.assertEqual(detection["answer_markers"], 1)

    def test_single_answer_text_and_check_glyph_behavior_is_preserved(self):
        pages = self._neutral_choice_question(
            "✅ Correct Answer: B — Beta setting✅"
        )

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]

        self.assertEqual(question["correct"], "B")
        self.assertEqual(question["correct_answers"], ["B"])
        self.assertEqual(question["answer_mode"], "single")
        self.assertEqual(question["declared_answer_text"], "Beta setting")
        self.assertEqual(question["choices"][-1]["text"], "Extended setting")

    def test_multi_answer_boundary_preserves_wrapped_final_choice_and_feedback(self):
        pages = self._neutral_choice_question(
            "Correct Answer: A, E",
            final_choice_lines=["E. Extended", "setting with a wrapped description"],
        )

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]

        self.assertEqual(
            question["choices"][-1]["text"],
            "Extended setting with a wrapped description",
        )
        self.assertEqual(question["correct_answers"], ["A", "E"])
        self.assertEqual(
            question["explanation"],
            "The identified settings satisfy the stated rule.",
        )
        self.assertEqual(
            sorted(question["choice_feedback"]),
            ["B", "D"],
        )

    def test_explicit_answer_lists_support_the_full_a_to_z_choice_range(self):
        pages = [{"page": 1, "lines": [
            "Question #26",
            "Which endpoints satisfy the neutral example?",
            *[
                f"{chr(65 + index)}. Neutral choice {index + 1}"
                for index in range(26)
            ],
            "Correct Answers: A and Z",
            "The first and final endpoints satisfy the stated rule.",
        ]}]

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]

        self.assertEqual(len(question["choices"]), 26)
        self.assertEqual(question["choices"][-1]["label"], "Z")
        self.assertEqual(question["correct_answers"], ["A", "Z"])
        self.assertEqual(question["answer_mode"], "multiple")

    def test_duplicate_answer_labels_are_deduplicated_with_review_warning(self):
        pages = self._neutral_choice_question("Correct Answer: A, A, C")

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]

        self.assertEqual(question["correct_answers"], ["A", "C"])
        self.assertEqual(question["answer_mode"], "multiple")
        self.assertEqual(question["status"], "review")
        self.assertTrue(any("repeats label" in issue for issue in question["issues"]))
        self.assertEqual(question["choices"][-1]["text"], "Extended setting")

    def test_invalid_answer_lists_remain_unknown_but_still_end_choices(self):
        cases = (
            ("Correct Answer: A, F", "do not match", "multiple"),
            ("Correct Answer: A,, C", "malformed or ambiguous", "single"),
        )

        for answer_line, issue_text, expected_mode in cases:
            with self.subTest(answer_line=answer_line):
                question = dlms._pdf_parse_question_bank(
                    self._neutral_choice_question(answer_line)
                )["questions"][0]

                self.assertEqual(question["correct"], "")
                self.assertEqual(question["correct_answers"], [])
                self.assertEqual(question["answer_mode"], expected_mode)
                self.assertEqual(question["status"], "review")
                self.assertTrue(
                    any(issue_text in issue for issue in question["issues"])
                )
                self.assertEqual(question["choices"][-1]["text"], "Extended setting")
                self.assertEqual(
                    question["explanation"],
                    "The identified settings satisfy the stated rule.",
                )

    def test_check_glyph_without_explicit_answer_text_is_not_correctness_evidence(self):
        pages = self._neutral_choice_question("✅")
        pages[0]["lines"][0] = "Question #1"

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]

        self.assertEqual(question["correct"], "")
        self.assertEqual(question["correct_answers"], [])
        self.assertTrue(
            any("marker was not detected" in issue for issue in question["issues"])
        )

    def test_embedded_content_cue_is_flagged_for_review(self):
        pages = [{"page": 1, "lines": [
            "Question #4",
            "Given the following payload:",
            "Which mitigation is best?",
            "A. Option one",
            "B. Option two",
            "Correct Answer: B — Option two",
        ]}]
        q = dlms._pdf_parse_question_bank(pages)["questions"][0]
        self.assertEqual(q["status"], "review")
        self.assertTrue(any("embedded" in issue.lower() for issue in q["issues"]))


    def test_plain_questions_do_not_get_embedded_content_warning(self):
        pages = [{"page": 1, "lines": [
            "Question #1",
            "Which of the following should the tester use?",
            "A. tcprelay",
            "B. Bluecrack",
            "C. Scapy",
            "D. tcpdump",
            "Correct Answer: C — Scapy",
            "Scapy can craft packets.",
        ]}]
        q = dlms._pdf_parse_question_bank(pages)["questions"][0]
        self.assertEqual(q["status"], "complete")
        self.assertFalse(any("embedded" in issue.lower() for issue in q["issues"]))

    def test_repeated_short_watermark_text_is_suppressed(self):
        pages = [
            {"page": 1, "lines": ["Question #1", "Daily Debrief", "A. one", "B. two"]},
            {"page": 2, "lines": ["Question #2", "Daily Debrief", "A. three", "B. four"]},
        ]
        cleaned, removed = dlms._pdf_suppress_repeated_margins(pages)
        self.assertIn("Daily Debrief", removed)
        self.assertNotIn("Daily Debrief", cleaned[0]["lines"])
        self.assertNotIn("Daily Debrief", cleaned[1]["lines"])


    def test_pdf_bank_selection_preserves_source_and_limits_quiz_size(self):
        bank = {
            "questions": [
                {
                    "number": i,
                    "original_number": i,
                    "question": f"Question {i}",
                    "choices": [{"label": "A", "text": "No"}, {"label": "B", "text": "Yes"}],
                    "correct": "B",
                    "active": True,
                }
                for i in range(1, 101)
            ],
            "used_question_numbers": [],
        }
        selected = pdf_import_routes._select_pdf_bank_questions(
            bank, mode="random", count=20
        )
        self.assertEqual(len(selected), 20)
        self.assertEqual(len(bank["questions"]), 100)

    def test_pdf_bank_unused_and_range_selection(self):
        bank = {
            "questions": [
                {
                    "number": i,
                    "original_number": i,
                    "question": f"Question {i}",
                    "choices": [{"label": "A", "text": "No"}, {"label": "B", "text": "Yes"}],
                    "correct": "B",
                    "active": True,
                }
                for i in range(1, 11)
            ],
            "used_question_numbers": [1, 2, 3, 4],
        }
        unused = pdf_import_routes._select_pdf_bank_questions(
            bank, mode="unused", count=3
        )
        self.assertTrue(all(q["original_number"] not in {1,2,3,4} for q in unused))
        ranged = pdf_import_routes._select_pdf_bank_questions(
            bank, mode="range", start_number=4, end_number=7
        )
        self.assertEqual([q["original_number"] for q in ranged], [4,5,6,7])

    def test_pdf_bank_excluded_questions_are_not_selected(self):
        bank = {
            "questions": [
                {"number": 1, "original_number": 1, "question": "One", "active": True},
                {"number": 2, "original_number": 2, "question": "Two", "active": False},
                {"number": 3, "original_number": 3, "question": "Three", "active": True},
            ]
        }
        selected = pdf_import_routes._select_pdf_bank_questions(
            bank, mode="all", count=50
        )
        self.assertEqual([q["original_number"] for q in selected], [1, 3])


    def test_numbered_dot_question_stems_are_parsed_and_auto_detected(self):
        pages = [{"page": 1, "lines": [
            "1. Which protocol provides secure remote administration?",
            "A. Telnet", "B. SSH", "C. FTP", "D. TFTP",
            "Correct Answer: B — SSH",
            "2. Which protocol resolves host names to IP addresses?",
            "A. DNS", "B. SMTP", "C. NTP", "D. SNMP",
            "Correct Answer: A — DNS",
        ]}]
        q_result = dlms._pdf_parse_question_bank(pages)
        self.assertEqual(q_result["summary"]["detected"], 2)
        self.assertEqual(q_result["questions"][0]["question"], "Which protocol provides secure remote administration?")
        self.assertEqual(q_result["questions"][1]["correct"], "A")
        kind, _ = dlms._pdf_detect_document_type(pages, q_result, dlms._pdf_parse_glossary(pages))
        self.assertEqual(kind, "question_bank")

    def test_numbered_paren_question_stems_are_parsed(self):
        pages = [{"page": 1, "lines": [
            "1) Which value is two?", "A. one", "B. two", "Correct Answer: B — two",
            "2) Which value is three?", "A. two", "B. three", "Correct Answer: B — three",
        ]}]
        result = dlms._pdf_parse_question_bank(pages)
        self.assertEqual(result["summary"]["detected"], 2)
        self.assertEqual(result["questions"][1]["question"], "Which value is three?")

    def test_extended_metadata_headings_require_a_valid_repeated_sequence(self):
        pages = [{"page": 1, "lines": [
            "Question #7 Topic 1 · Q7",
            "Which neutral value is first?", "A. Amber", "B. Blue",
            "Question #8 Topic 1 - Q8",
            "Which neutral value is second?", "A. Cedar", "B. Dune",
            "Question #9 Topic 2 – Q1",
            "Which neutral value is third?", "A. Elm", "B. Fern",
        ]}]

        result = dlms._pdf_parse_question_bank(pages)

        self.assertEqual(result["summary"]["detected"], 3)
        self.assertEqual([q["number"] for q in result["questions"]], [7, 8, 9])
        self.assertEqual(
            result["questions"][2]["source_heading"],
            {"kind": "extended_heading", "global_number": 9, "topic": 2, "local_number": 1},
        )

    def test_extended_heading_near_misses_and_same_topic_local_reset_are_rejected(self):
        near_miss_pages = [{"page": 1, "lines": [
            "Question #1 Topic 1 · Q1 draft",
            "Which value is first?", "A. One", "B. Two",
            "Question #2 Topic 1 / Q2",
            "Which value is second?", "A. Three", "B. Four",
        ]}]
        invalid_reset_pages = [{"page": 1, "lines": [
            "Question #1 Topic 1 · Q2",
            "Which value is first?", "A. One", "B. Two",
            "Question #2 Topic 1 · Q1",
            "Which value is second?", "A. Three", "B. Four",
        ]}]
        invalid_global_pages = [{"page": 1, "lines": [
            "Question #2 Topic 1 · Q1",
            "Which value is first?", "A. One", "B. Two",
            "Question #1 Topic 1 · Q2",
            "Which value is second?", "A. Three", "B. Four",
        ]}]

        self.assertEqual(
            dlms._pdf_parse_question_bank(near_miss_pages)["summary"]["detected"],
            0,
        )
        self.assertEqual(
            dlms._pdf_parse_question_bank(invalid_reset_pages)["summary"]["detected"],
            0,
        )
        self.assertEqual(
            dlms._pdf_parse_question_bank(invalid_global_pages)["summary"]["detected"],
            0,
        )

    def test_no_answer_bank_is_classified_without_inventing_correctness(self):
        pages = [{"page": 1, "lines": [
            "Question #1 Topic 1 · Q1",
            "Choose two neutral colors.", "A. Amber", "B. Blue", "C. Cedar",
            "Question #2 Topic 1 · Q2",
            "Which neutral shape is round?", "A. Circle", "B. Square",
            "Question #3 Topic 1 · Q3",
            "Fill in the blank:", "A short neutral prompt ____.",
            "Question #4 Topic 2 · Q1",
            "Which neutral texture is smooth?", "A. Glass", "B. Gravel",
        ]}]

        result = dlms._pdf_parse_question_bank(pages)
        kind, detection = dlms._pdf_detect_document_type(
            pages, result, dlms._pdf_parse_glossary(pages)
        )

        self.assertEqual(kind, "question_bank")
        self.assertTrue(detection["no_answer_question_bank"])
        self.assertEqual(detection["structured_question_ratio"], 1.0)
        self.assertEqual(result["summary"], {
            "detected": 4, "complete": 0, "review": 3, "incomplete": 1,
        })
        self.assertTrue(all(q["correct_answers"] == [] for q in result["questions"]))
        self.assertTrue(all(q["correct"] == "" for q in result["questions"]))

    def test_question_word_in_glossary_prose_does_not_trigger_no_answer_bank(self):
        pages = [{"page": 1, "lines": [
            "Question Design A method for writing clear assessment prompts.",
            "Question Review A process for checking an assessment before use.",
            "Question Timing A method for planning an assessment session.",
            "Question Scoring A method for evaluating submitted responses.",
        ]}]

        question_result = dlms._pdf_parse_question_bank(pages)
        kind, detection = dlms._pdf_detect_document_type(
            pages, question_result, dlms._pdf_parse_glossary(pages)
        )

        self.assertEqual(question_result["summary"]["detected"], 0)
        self.assertEqual(detection["question_markers"], 0)
        self.assertNotEqual(kind, "question_bank")

    def test_no_answer_classification_rejects_weak_heading_only_structure(self):
        pages = [{"page": 1, "lines": [
            "Question #1", "A prose section without answer choices.",
            "Question #2", "Another prose section without answer choices.",
            "Question #3", "Which neutral value is shown?", "A. One", "B. Two",
            "Question #4", "A final prose section without answer choices.",
        ]}]

        question_result = dlms._pdf_parse_question_bank(pages)
        kind, detection = dlms._pdf_detect_document_type(
            pages, question_result, dlms._pdf_parse_glossary(pages)
        )

        self.assertNotEqual(kind, "question_bank")
        self.assertNotIn("no_answer_question_bank", detection)

    def test_explicit_question_wording_sets_multiple_mode_without_answers(self):
        for wording in (
            "Choose two neutral values.",
            "Choose three neutral values.",
            "Select all that apply to the neutral rule.",
        ):
            with self.subTest(wording=wording):
                pages = [{"page": 1, "lines": [
                    "Question #1", wording, "A. Alpha", "B. Beta", "C. Gamma",
                ]}]
                question = dlms._pdf_parse_question_bank(pages)["questions"][0]

                self.assertEqual(question["answer_mode"], "multiple")
                self.assertEqual(question["answer_mode_evidence"], "explicit_instruction")
                self.assertEqual(question["correct_answers"], [])
                self.assertEqual(question["correct"], "")
                self.assertEqual(question["status"], "review")

    def test_fill_in_record_is_preserved_as_unsupported_and_incomplete(self):
        pages = [{"page": 4, "lines": [
            "Question #12", "Fill in the blank.", "A neutral process uses ____ steps.",
        ]}]

        question = dlms._pdf_parse_question_bank(pages)["questions"][0]
        review_question = dlms._pdf_add_question_review_slots(question)

        self.assertEqual(question["number"], 12)
        self.assertEqual(question["pages"], [4])
        self.assertIn("A neutral process uses ____ steps.", question["question"])
        self.assertEqual(question["source_question_type"], "fill_in")
        self.assertEqual(question["choices"], [])
        self.assertEqual(review_question["choices"], [])
        self.assertEqual(question["correct_answers"], [])
        self.assertEqual(question["status"], "incomplete")
        self.assertTrue(any("not supported" in issue for issue in question["issues"]))

    def test_extended_choices_continue_across_pages_and_numbered_questions_stay_separate(self):
        pages = [
            {"page": 1, "lines": [
                "Question #20 Topic 3 · Q4",
                "Which neutral sequence is valid?", "A. First value",
            ]},
            {"page": 2, "lines": [
                "continued detail", "B. Second value", "C. Third value",
                "Question #21 Topic 3 · Q5",
                "Which neutral sequence is valid?", "A. Fourth value", "B. Fifth value",
            ]},
        ]

        result = dlms._pdf_parse_question_bank(pages)

        self.assertEqual(result["summary"]["detected"], 2)
        self.assertEqual(result["questions"][0]["choices"][0]["text"], "First value continued detail")
        self.assertEqual([q["number"] for q in result["questions"]], [20, 21])
        self.assertEqual(
            [q["question"] for q in result["questions"]],
            ["Which neutral sequence is valid?", "Which neutral sequence is valid?"],
        )

    def test_final_trailing_matter_is_preserved_outside_last_question(self):
        pages = [
            {"page": 1, "lines": [
                "Question #1", "Which neutral value is first?", "A. One", "B. Two",
                "Question #2", "Which neutral value is second?", "A. Three", "B. Four",
            ]},
            {"page": 2, "lines": [
                "Appendix", "Further neutral resources", "https://example.invalid/resources",
            ]},
        ]

        result = dlms._pdf_parse_question_bank(pages)

        self.assertEqual(result["summary"]["detected"], 2)
        self.assertEqual(result["questions"][-1]["choices"][-1]["text"], "Four")
        self.assertNotIn("Appendix", result["questions"][-1]["question"])
        self.assertNotIn("Appendix", result["questions"][-1]["choices"][-1]["text"])
        self.assertIn("Appendix", result["unassigned_text"])
        self.assertEqual(result["unassigned_pages"], [2])

        draft = {
            "id": "synthetic_trailing_matter",
            "source_name": "synthetic.pdf",
            "source_kind": "user-provided-pdf",
            "page_count": 2,
            "document_type": "question_bank",
            "detection": {},
            "quiz_title": "Synthetic trailing matter",
            "exam_minutes": 30,
            **result,
        }
        dlms._save_pdf_import_draft(draft)
        html = dlms.app.test_client().get(
            "/pdf-import/review/synthetic_trailing_matter"
        ).get_data(as_text=True)
        self.assertIn("Unassigned document text", html)
        self.assertIn("Appendix", html)

    def test_numbered_supporting_prose_stays_inside_conventional_question(self):
        pages = [{"page": 1, "lines": [
            "Question #7",
            "Review these implementation details before choosing the best control:",
            "1. The service is reachable from the public network.",
            "2. Administrative access is still required.",
            "Which control best reduces exposure?",
            "A. Disable logging", "B. Restrict administrative access",
            "Correct Answer: B — Restrict administrative access",
        ]}]
        result = dlms._pdf_parse_question_bank(pages)
        self.assertEqual(result["summary"]["detected"], 1)
        self.assertEqual(result["questions"][0]["number"], 7)
        self.assertIn("1. The service is reachable", result["questions"][0]["question"])
        self.assertIn("2. Administrative access", result["questions"][0]["question"])
        self.assertEqual(result["questions"][0]["correct"], "B")

    def test_arbitrary_numbered_prose_is_not_promoted_without_mcq_structure(self):
        pages = [{"page": 1, "lines": [
            "1. Introduction to access control",
            "This section explains authorization concepts.",
            "2. Authentication overview",
            "This section explains identity verification.",
        ]}]
        result = dlms._pdf_parse_question_bank(pages)
        self.assertEqual(result["summary"]["detected"], 0)

    def test_question_recovery_preserves_text_and_adds_editable_choice_slots(self):
        pages = [{"page": 1, "lines": [
            "1. Which control should be selected?",
            "The source uses an unusual answer layout that DLMS cannot structure automatically.",
        ]}]
        result = dlms._pdf_question_recovery_result(pages)
        self.assertTrue(result["recovery_mode"])
        self.assertGreaterEqual(result["summary"]["detected"], 1)
        q = result["questions"][0]
        self.assertEqual(q["status"], "incomplete")
        self.assertEqual([c["label"] for c in q["choices"]], ["A", "B", "C", "D"])
        self.assertEqual(q["correct"], "")
        self.assertTrue(any("recovery" in issue.lower() for issue in q["issues"]))

    def test_recovery_review_correct_answer_starts_blank(self):
        draft = {
            "id": "blank_correct_review", "source_name": "recovery.pdf", "page_count": 1,
            "document_type": "question_bank", "detection": {"recovery_mode": True},
            "recovery_mode": True, "quiz_title": "Recovery", "exam_minutes": 30,
            "summary": {"detected": 1, "complete": 0, "review": 0, "incomplete": 1},
            "questions": [{
                "number": 1, "question": "Recovered question?", "correct": "",
                "declared_answer_text": "", "explanation": "", "choice_feedback": {},
                "choices": [{"label": "A", "text": "One"}, {"label": "B", "text": "Two"}],
                "pages": [1], "status": "incomplete", "issues": [],
            }],
        }
        dlms._save_pdf_import_draft(draft)
        response = dlms.app.test_client().get("/pdf-import/review/blank_correct_review")
        html = response.get_data(as_text=True)
        self.assertIn('data-pdf-role="answer-mode"', html)
        self.assertNotIn('checked data-pdf-role="single-correct"', html)
        self.assertNotIn('<option value="A" selected>', html)

    def test_review_pages_explain_bulk_selection_scope_and_commit_timing(self):
        question_draft = {
            "id": "bulk_help_questions", "source_name": "questions.pdf", "page_count": 1,
            "document_type": "question_bank", "detection": {}, "recovery_mode": False,
            "quiz_title": "Questions", "exam_minutes": 30,
            "summary": {"detected": 1, "complete": 1, "review": 0, "incomplete": 0},
            "questions": [{
                "number": 1, "question": "Which?", "correct": "A", "declared_answer_text": "",
                "explanation": "Because.", "choice_feedback": {},
                "choices": [{"label": "A", "text": "One"}, {"label": "B", "text": "Two"}],
                "pages": [1], "status": "complete", "issues": [],
            }],
        }
        glossary_draft = {
            "id": "bulk_help_terms", "source_name": "terms.pdf", "page_count": 1,
            "document_type": "glossary", "detection": {}, "recovery_mode": False,
            "quiz_title": "Terms", "exam_minutes": 30,
            "summary": {"detected": 1, "complete": 1, "review": 0, "incomplete": 0},
            "terms": [{
                "number": 1, "term": "Access control", "definition": "Restricts access.",
                "pages": [1], "status": "complete", "issues": [],
            }],
        }
        dlms._save_pdf_import_draft(question_draft)
        dlms._save_pdf_import_draft(glossary_draft)
        client = dlms.app.test_client()

        question_html = client.get("/pdf-import/review/bulk_help_questions").get_data(as_text=True)
        self.assertIn("How filters and bulk actions work", question_html)
        self.assertIn("selects only cards in the current filtered view", question_html)
        self.assertIn("Mark Selected for Deletion", question_html)
        self.assertIn("Confirm Selected as Reviewed", question_html)
        self.assertIn("only after comparing each selected draft with its source", question_html)
        self.assertIn("Save Reviewed Question Bank", question_html)
        self.assertIn('class="pdf-review-bulk-actions"', question_html)
        self.assertIn('id="pdfSelectionCount" aria-live="polite"', question_html)
        self.assertIn('id="questionReviewConfirmSelected" disabled', question_html)
        self.assertIn(
            'id="questionReviewBulkConfirmationStatus" role="status" aria-live="polite" hidden',
            question_html,
        )
        self.assertIn(
            'id="questionReviewSkippedDetails" hidden', question_html
        )
        self.assertIn(
            'id="questionReviewSkippedSummary">Show skipped questions</summary>',
            question_html,
        )
        self.assertIn('id="questionReviewSkippedList"', question_html)
        self.assertIn('data-review-reset-confirmation-on-edit="true"', question_html)
        self.assertIn('data-review-require-explanation="false"', question_html)
        self.assertIn('data-review-reject-duplicate-questions="false"', question_html)
        styles = Path(dlms.STATIC_ROOT, "style.css").read_text(encoding="utf-8")
        default_style = styles[
            styles.index(".pdf-import-page #pdfDeleteSelected {"):
            styles.index(".pdf-import-page .pdf-review-bulk-status")
        ]
        for token in (
            "color:var(--semantic-secondary-control-text)",
            "background:var(--semantic-secondary-control-surface)",
            "border-color:var(--semantic-secondary-control-border)",
        ):
            self.assertIn(token, default_style)
        self.assertNotIn("#ef4444", default_style)
        self.assertNotIn(".pdf-import-page #pdfDeleteSelected:hover", styles)
        self.assertNotIn(".pdf-import-page #pdfDeleteSelected:focus-visible", styles)

        glossary_html = client.get("/pdf-import/review/bulk_help_terms").get_data(as_text=True)
        self.assertIn("How filters and bulk actions work", glossary_html)
        self.assertIn("selections remain when you switch filters", glossary_html)
        self.assertIn("Exclude Selected", glossary_html)
        self.assertIn("Save Reviewed Terminology Bank", glossary_html)
        self.assertIn('class="pdf-review-bulk-actions"', glossary_html)
        self.assertIn('id="pdfTermSelectionCount" aria-live="polite"', glossary_html)
        self.assertIn('class="pdf-status complete">COMPLETE</span>', glossary_html)
        self.assertIn('<span>Exclude term</span>', glossary_html)
        self.assertIn(
            'class="build-secondary-link" id="pdfTermExcludeSelected">Exclude Selected</button>',
            glossary_html,
        )
        self.assertNotIn(
            'class="build-secondary-link pdf-review-danger-action" id="pdfTermExcludeSelected"',
            glossary_html,
        )
        self.assertIn(
            "confirm(`Exclude ${cards.length} selected term(s) from generated practice?`)",
            glossary_html,
        )
        shared_bulk_style = styles[
            styles.index(".pdf-import-page .pdf-review-bulk-bar button {"):
            styles.index(".pdf-import-page .pdf-review-bulk-bar .pdf-review-danger-action")
        ]
        for token in (
            "color:var(--theme-page-text",
            "background:color-mix(in srgb,var(--theme-accent",
            "border-color:var(--theme-border-soft",
        ):
            self.assertIn(token, shared_bulk_style)
        for state in ("", ":hover", ":focus", ":focus-visible", ":disabled"):
            self.assertNotIn(f"#pdfTermExcludeSelected{state}", styles)

    def test_save_rejects_recovery_question_without_deliberate_correct_answer(self):
        draft = {
            "id": "blank_correct_save", "source_name": "recovery.pdf", "page_count": 1,
            "document_type": "question_bank", "detection": {"recovery_mode": True},
            "recovery_mode": True, "quiz_title": "Recovery", "exam_minutes": 30,
            "questions": [{
                "number": 1, "question": "Recovered question?", "correct": "",
                "choices": [{"label": "A", "text": "One"}, {"label": "B", "text": "Two"}],
                "pages": [1], "status": "incomplete", "issues": [],
            }],
        }
        dlms._save_pdf_import_draft(draft)
        payload = [{
            "index": 0, "delete": False, "question": "Recovered question?",
            "choices": [{"label": "A", "text": "One"}, {"label": "B", "text": "Two"}],
            "correct": "", "explanation": "", "feedback": {},
        }]
        client = dlms.app.test_client()
        response = client.post("/pdf-import/save/blank_correct_save", data={
            "quiz_title": "Recovery", "exam_minutes": "30",
            "review_payload": json.dumps(payload),
            "csrf_token": csrf_token(client),
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/pdf-import/review/blank_correct_save"))
        with client.session_transaction() as session:
            messages = [message for _category, message in session.get("_flashes", [])]
        self.assertTrue(any("correct answer" in message for message in messages))

    def test_standalone_short_keys_and_numbered_no_key_banks_keep_source_text(self):
        for separator in (".", ")"):
            for keyed in (True, False):
                with self.subTest(separator=separator, keyed=keyed):
                    lines = []
                    for number in (1, 2):
                        lines += [
                            f"{number}. Which item belongs to group {number}?",
                            f"A{separator} First choice",
                            f"B{separator} Second choice",
                            "continued on the next line",
                            f"C{separator} Third choice",
                        ]
                        if keyed:
                            lines.append("Answer: B")
                    pages = [{"page": 1, "lines": lines}]
                    kind, _ = dlms._pdf_detect_document_type(pages)
                    self.assertEqual(kind, "question_bank")
                    questions = dlms._pdf_parse_question_bank(pages)["questions"]
                    self.assertEqual(len(questions), 2)
                    for question in questions:
                        self.assertEqual(
                            [item["text"] for item in question["choices"]],
                            ["First choice", "Second choice continued on the next line", "Third choice"],
                        )
                        self.assertEqual(question["correct_answers"], ["B"] if keyed else [])
                        self.assertEqual(question["status"], "complete" if keyed else "review")

    def test_short_answer_inside_option_is_not_promoted(self):
        pages = [{"page": 1, "lines": [
            "Question 1", "Which source is being quoted?", "A. First choice", "B. Sample output includes:",
            "Answer: B", "C. Third choice",
        ]}]
        question = dlms._pdf_parse_question_bank(pages)["questions"][0]
        self.assertEqual(question["correct_answers"], [])
        self.assertEqual(question["choices"][1]["text"], "Sample output includes: Answer: B")
        self.assertEqual(question["choices"][2]["text"], "Third choice")

    def test_conflicting_declarations_are_visible_but_never_preselected(self):
        for markers in (("Correct Answer: D", "Correct Answer: A"), ("Answer: A", "Correct Answer: D"),
                        ("Correct Answer: A", "Correct Answer: A"), ("Correct Answer: A", "Correct Answer: ,")):
            with self.subTest(markers=markers):
                pages = [{"page": 1, "lines": [
                    "1. Which instrument measures temperature?",
                    "A. Thermometer", "B. Rain gauge", "C. Wind vane", "D. Compass",
                    *markers, "An instrument measures air temperature.",
                ]}]
                question = dlms._pdf_parse_question_bank(pages)["questions"][0]
                self.assertEqual(question["status"], "review")
                self.assertEqual(question["correct_answers"], [])
                self.assertEqual(question["correct"], "")
                self.assertTrue(question["correctness_confirmation_required"])
                self.assertFalse(question["correctness_confirmed"])
                self.assertIn(markers[0], question["issues"][0])
                self.assertIn(markers[1], question["issues"][0])
                self.assertEqual(question["explanation"], "An instrument measures air temperature.")

    def test_alternate_review_can_switch_back_and_save_with_the_same_draft(self):
        import io
        pages = [{"page": 1, "lines": [
            "1. Which tool measures temperature?", "A) Thermometer", "B) Wind vane", "C) Rain gauge",
            "Answer: A", "Why The Other Options Are Incorrect",
            "B) Measures wind direction.", "C) Measures rainfall.",
        ]}]
        client = dlms.app.test_client()
        with mock.patch.object(dlms, "_pdf_extract_pages", return_value=pages):
            upload = client.post("/pdf-import/analyze", data={
                "pdf_file": (io.BytesIO(b"%PDF-synthetic-fixture"), "source.pdf"),
                "quiz_title": "Switch once", "pdf_content_type": "glossary", "rights_ok": "1",
                "csrf_token": csrf_token(client),
            })
        original = upload.headers["Location"]
        self.assertIn("/pdf-import/review/", original)
        self.assertIn("Review as Question bank", client.get(original).get_data(as_text=True))
        alternative = client.get(original + "?review_as=question_bank").get_data(as_text=True)
        self.assertIn("Review as Glossary / terminology", alternative)
        self.assertIn("Thermometer", alternative)
        feedback = {"B": "Measures wind direction.", "C": "Measures rainfall."}
        for label, note in feedback.items():
            self.assertIn(f'data-choice-label="{label}">{note}</textarea>', alternative)
        self.assertIn("?review_as=question_bank", alternative)
        self.assertIn("Review as Question bank", client.get(original + "?review_as=glossary").get_data(as_text=True))
        self.assertEqual(client.get(original + "?review_as=external").headers["Location"], "/pdf-import")
        save_url = original.replace("/review/", "/save/") + "?review_as=question_bank"
        denied = client.post(save_url, data={"csrf_token": csrf_token(client)})
        self.assertEqual(denied.headers["Location"], original + "?review_as=question_bank")
        saved = client.post(save_url, data={"quiz_title": "Switch once", "csrf_token": csrf_token(client)})
        self.assertIn("/pdf-import/bank/", saved.headers["Location"])
        bank = dlms._load_pdf_question_bank(saved.headers["Location"].rsplit("/", 1)[-1])
        self.assertEqual(bank["questions"][0]["choice_feedback"], feedback)

    def test_conflict_save_requires_real_checkbox_and_deliberate_key(self):
        pages = [{"page": 1, "lines": [
            "1. Which tool measures temperature?", "A. Thermometer", "B. Wind vane",
            "Correct Answer: B", "Correct Answer: A",
        ]}]
        parsed = dlms._pdf_parse_question_bank(pages)
        draft_id = "conflict_confirmation_gate"
        dlms._save_pdf_import_draft({
            **parsed, "id": draft_id, "source_name": "fixture.pdf", "page_count": 1,
            "source_kind": "user-provided-pdf", "document_type": "question_bank",
            "detection": {}, "quiz_title": "Conflict fixture", "exam_minutes": 30,
        })
        client = dlms.app.test_client()
        payload = {
            "index": 0, "question": "Which tool measures temperature?", "answer_mode": "single",
            "choices": [{"label": "A", "text": "Thermometer"}, {"label": "B", "text": "Wind vane"}],
        }
        for confirmation, labels in ((False, []), (False, ["A"]), ("false", ["A"]), (True, []), (True, ["A"])):
            with self.subTest(confirmation=confirmation, labels=labels):
                response = client.post(f"/pdf-import/save/{draft_id}", data={
                    "quiz_title": "Conflict fixture", "exam_minutes": "30", "csrf_token": csrf_token(client),
                    "review_payload": json.dumps([{**payload, "correct_answers": labels,
                                                   "correctness_confirmed": confirmation}]),
                })
                self.assertEqual(response.status_code, 302)
                expected = "/pdf-import/bank/" if confirmation is True and labels else "/pdf-import/review/"
                self.assertIn(expected, response.headers["Location"])

    def test_glossary_recovery_preserves_page_text_for_manual_repair(self):
        pages = [{"page": 1, "lines": ["Odd layout", "Definition material that could not be split automatically."]}]
        result = dlms._pdf_glossary_recovery_result(pages)
        self.assertTrue(result["recovery_mode"])
        self.assertEqual(result["summary"]["detected"], 1)
        self.assertEqual(result["terms"][0]["term"], "")
        self.assertIn("Definition material", result["terms"][0]["definition"])

    def test_pdf_auto_detects_question_bank_and_glossary(self):
        q_pages = [{"page": 1, "lines": [
            "Question #1", "Which one?", "A. One", "B. Two",
            "Correct Answer: B — Two", "Question #2", "Which next?",
            "A. Three", "B. Four", "Correct Answer: A — Three",
        ]}]
        q_result = dlms._pdf_parse_question_bank(q_pages)
        g_result = dlms._pdf_parse_glossary(q_pages)
        kind, _ = dlms._pdf_detect_document_type(q_pages, q_result, g_result)
        self.assertEqual(kind, "question_bank")

        g_pages = [{"page": 1, "lines": [
            "Access Control A process used to restrict access to authorized subjects.",
            "Audit Trail A chronological record of system activities and events.",
            "Business Continuity A capability that enables essential operations to continue after disruption.",
            "Data Classification A process for organizing information according to sensitivity and handling requirements.",
            "Encryption A method used to transform readable information into protected ciphertext.",
        ]}]
        q_result = dlms._pdf_parse_question_bank(g_pages)
        g_result = dlms._pdf_parse_glossary(g_pages)
        kind, _ = dlms._pdf_detect_document_type(g_pages, q_result, g_result)
        self.assertEqual(kind, "glossary")

    def test_pdf_auto_detects_structured_single_question_bank(self):
        pages = [{"page": 1, "lines": [
            "Question #1", "Which value is two?", "A. One", "B. Two",
            "Correct Answer: B — Two",
        ]}]
        q_result = dlms._pdf_parse_question_bank(pages)
        g_result = dlms._pdf_parse_glossary(pages)
        kind, detection = dlms._pdf_detect_document_type(pages, q_result, g_result)
        self.assertEqual(kind, "question_bank")
        self.assertEqual(detection["question_records"], 1)

    def test_glossary_parser_handles_inline_and_standalone_terms(self):
        pages = [{"page": 1, "lines": [
            "Access Control A process used to restrict access to authorized subjects.",
            "Audit Trail",
            "A chronological record of system activities and events.",
            "Encryption A method used to transform readable information into protected ciphertext.",
            "Risk Appetite The amount and type of risk an organization is willing to pursue or retain.",
        ]}]
        result = dlms._pdf_parse_glossary(pages)
        found = {x["term"]: x for x in result["terms"]}
        self.assertIn("Access Control", found)
        self.assertIn("Audit Trail", found)
        self.assertIn("chronological record", found["Audit Trail"]["definition"])
        self.assertIn("Encryption", found)

    def test_pdf_terminology_bank_selection_preserves_full_bank(self):
        bank = {
            "terms": [
                {"number": i, "term": f"Term {i}", "definition": f"Definition {i}", "active": True}
                for i in range(1, 41)
            ],
            "used_term_numbers": [1, 2, 3],
        }
        selected = pdf_import_routes._select_pdf_term_bank_items(
            bank, mode="random", count=10
        )
        self.assertEqual(len(selected), 10)
        self.assertEqual(len(bank["terms"]), 40)
        unused = pdf_import_routes._select_pdf_term_bank_items(
            bank, mode="unused", count=5
        )
        self.assertTrue(all(t["number"] not in {1, 2, 3} for t in unused))

    def test_pdf_terminology_generates_matching_and_multiple_choice(self):
        bank = {
            "title": "Terms",
            "source_name": "terms.pdf",
            "terms": [
                {"number": i, "term": f"Term {i}", "definition": f"Definition {i}", "active": True}
                for i in range(1, 7)
            ],
        }
        selected = bank["terms"][:4]
        runtime, dbq = pdf_import_routes._pdf_terms_matching_questions(
            bank, selected, "term_to_definition"
        )
        self.assertEqual(runtime[0]["type"], "matching")
        self.assertEqual(len(runtime[0]["pairs"]), 4)

        runtime, dbq = pdf_import_routes._pdf_terms_mc_questions(
            bank, selected[:2], "definition_to_term"
        )
        self.assertEqual(len(runtime), 2)
        self.assertTrue(all(q["type"] == "choice" for q in runtime))
        self.assertTrue(all(len(q["choices"]) == 4 for q in runtime))
        self.assertTrue(all(len(q["correct"]) == 1 for q in runtime))


    def test_glossary_standalone_heading_uses_following_definition(self):
        pages = [{"page": 1, "lines": [
            "Audit Trail",
            "A chronological record of system activities and events.",
            "Encryption",
            "A method used to transform readable information into protected ciphertext.",
        ]}]
        result = dlms._pdf_parse_glossary(pages)
        found = {x["term"]: x["definition"] for x in result["terms"]}
        self.assertEqual(
            found["Audit Trail"],
            "A chronological record of system activities and events."
        )
        self.assertEqual(
            found["Encryption"],
            "A method used to transform readable information into protected ciphertext."
        )


    def test_glossary_definition_sentence_is_not_promoted_to_inline_term(self):
        pages = [{"page": 1, "lines": [
            "Audit Trail",
            "A chronological record of system activities and events.",
            "Encryption",
            "A method used to transform readable information into protected ciphertext.",
        ]}]
        result = dlms._pdf_parse_glossary(pages)
        terms = [x["term"] for x in result["terms"]]
        self.assertEqual(terms, ["Audit Trail", "Encryption"])


    def test_glossary_inline_term_with_definition_prose_is_preserved(self):
        pages = [{"page": 1, "lines": [
            "Access Control A process used to restrict access to authorized subjects.",
            "Encryption A method used to transform readable information into protected ciphertext.",
        ]}]
        result = dlms._pdf_parse_glossary(pages)
        found = {x["term"]: x["definition"] for x in result["terms"]}
        self.assertEqual(
            found["Access Control"],
            "A process used to restrict access to authorized subjects."
        )
        self.assertEqual(
            found["Encryption"],
            "A method used to transform readable information into protected ciphertext."
        )


if __name__ == "__main__":
    unittest.main()
