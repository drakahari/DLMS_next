"""Repeated printed labels must not conflate imported question rows."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from dlms.persistence import pdf_banks
from dlms.routes.pdf_import import _select_pdf_bank_questions
from tests.csrf_test_utils import csrf_headers, csrf_token
from tests.fixtures.ocr.generate_pdf_fixtures import digital_pdf, merge


RAIN = "Which instrument measures rainfall?"
AIR = "Which instrument measures air temperature?"


def repeated_question_pdf():
    return BytesIO(merge(digital_pdf([
        "Section A", "Question 1", RAIN, "A. Rain gauge", "B. Compass",
        "C. Thermometer", "Correct Answer: A",
    ]), digital_pdf([
        "Section B", "Question 1", AIR, "A. Compass", "B. Thermometer",
        "C. Rain gauge", "Correct Answer: B",
    ])))


def _post(client, url, form):
    return client.post(url, data={**form, "csrf_token": csrf_token(client, "/pdf-import")})


def _save_bank(client, name):
    uploaded = _post(client, "/pdf-import/analyze", {
        "pdf_file": (repeated_question_pdf(), "repeated-question-one.pdf"),
        "pdf_content_type": "auto", "rights_ok": "1",
    })
    assert uploaded.location.startswith("/pdf-import/review/")
    draft_id = uploaded.location.rsplit("/", 1)[-1]
    draft = dlms._load_pdf_import_draft(draft_id)
    assert [(q["number"], q["question"], q["correct_answers"]) for q in draft["questions"]] == [
        (1, RAIN, ["A"]), (1, AIR, ["B"]),
    ]
    reviewed = client.get(uploaded.location).get_data(as_text=True)
    assert RAIN in reviewed and AIR in reviewed
    saved = _post(client, f"/pdf-import/save/{draft_id}", {"quiz_title": name})
    assert saved.location.startswith("/pdf-import/bank/")
    return saved.location


def _generate(client, bank_url, title, selection_mode):
    return _post(client, bank_url + "/generate", {
        "quiz_title": title, "selection_mode": selection_mode,
        "start_number": "1", "end_number": "1", "question_count": "1",
    }).location


def _quiz(url):
    assert url.startswith("/edit_quiz/")
    quiz_id = int(url.rsplit("/", 1)[-1])
    entry = next(entry for entry in dlms.load_registry() if entry["id"] == quiz_id)
    _, json_name = dlms._quiz_artifact_names(entry)
    data = json.loads((Path(dlms.DATA_FOLDER) / json_name).read_text(encoding="utf-8"))
    return quiz_id, [(row["question"], row["correct"]) for row in data]


def _grade(client, quiz_id, answer, expected):
    attempt = uuid4().hex
    result = client.post("/record_attempt", headers=csrf_headers(client), json={
        "quizId": quiz_id, "attemptId": attempt, "mode": "Exam",
        "score": expected, "total": 1, "percent": 100 * expected,
        "responseDetails": [{"attemptQuestionNumber": 1, "questionType": "choice",
                             "wasCorrect": bool(expected), "selected": [answer]}],
    })
    assert result.status_code == 200, result.get_json()
    with closing(dlms.get_db()) as connection:
        assert connection.execute("SELECT score,total FROM attempts WHERE id=?", (attempt,)).fetchone()[:] == (expected, 1)


def test_repeated_question_one_survives_as_two_distinct_unused_rows(tmp_path, monkeypatch):
    # Aggregate tests may rebind the synthetic profile. Create the bank in
    # the same root the portable backup reads, even when run after them.
    bank_root = Path(dlms.APP_DATA_DIR) / "pdf_question_banks"
    bank_root.mkdir(exist_ok=True)
    monkeypatch.setattr(dlms, "PDF_QUESTION_BANK_FOLDER", str(bank_root))
    client = dlms.app.test_client()
    title = f"Repeated Q1 {uuid4().hex}"
    bank_url = _save_bank(client, title)
    bank_id = bank_url.rsplit("/", 1)[-1]
    saved = dlms._load_pdf_question_bank(bank_id)
    assert [(r["number"], r["original_number"]) for r in saved["questions"]] == [(1, 1), (2, 1)]
    assert 1 in saved["questions"][0]["pages"] and 2 in saved["questions"][1]["pages"]
    first_id, first = _quiz(_generate(client, bank_url, title + " first", "sequential"))
    assert first == [(RAIN, ["A"])]
    after_first = client.get(bank_url).get_data(as_text=True)
    assert "<span>Used</span><strong>1</strong>" in after_first
    assert "Older history records" not in after_first
    catalog = client.get("/pdf-import").get_data(as_text=True)
    assert f'href="{bank_url}">' in catalog
    assert "1 used in quizzes" in catalog.split(f'href="{bank_url}">', 1)[1].split("</a>", 1)[0]

    # Use the real portable backup and independently read its exact bank file
    # in a second disposable directory; the remaining row must still be AIR.
    archive = client.post("/settings/backup/create", headers=csrf_headers(client))
    assert archive.status_code == 200
    with ZipFile(BytesIO(archive.get_data())) as backup:
        name = next(name for name in backup.namelist() if name.endswith(f"/pdf_question_banks/{bank_id}.json")
                    or name == f"pdf_question_banks/{bank_id}.json")
        (tmp_path / f"{bank_id}.json").write_bytes(backup.read(name))
    archive.close()
    portable = pdf_banks._load_pdf_question_bank(tmp_path, bank_id)
    assert portable["used_question_row_numbers"] == [1]
    assert [q["question"] for q in _select_pdf_bank_questions(portable, mode="unused")] == [AIR]

    second_id, second = _quiz(_generate(client, bank_url, title + " remaining", "unused"))
    assert second == [(AIR, ["B"])]
    _grade(client, first_id, "A", 1)
    _grade(client, second_id, "B", 1)
    _grade(client, second_id, "A", 0)
    final = dlms._load_pdf_question_bank(bank_id)
    assert final["used_question_row_numbers"] == [1, 2]
    assert final["used_question_numbers"] == [1]
    assert [item["question_row_numbers"] for item in final["generated_quizzes"]] == [[1], [2]]
    assert "<span>Used</span><strong>2</strong>" in client.get(bank_url).get_data(as_text=True)
    assert next(row for row in dlms._list_pdf_question_banks() if row["id"] == bank_id)["used_count"] == 2
    assert _generate(client, bank_url, title + " exhausted", "unused") == bank_url
    _, ranged = _quiz(_generate(client, bank_url, title + " range 1", "range"))
    assert ranged == [(RAIN, ["A"]), (AIR, ["B"])]


def test_legacy_printed_history_maps_only_unambiguous_rows_and_remains_intact():
    client = dlms.app.test_client()
    title = f"Legacy repeated Q1 {uuid4().hex}"
    url = _save_bank(client, title)
    bank_id = url.rsplit("/", 1)[-1]
    bank = dlms._load_pdf_question_bank(bank_id)
    del bank["used_question_row_numbers"]
    legacy = {"question_numbers": [1, 8], "quiz_id": 9999}
    bank["generated_quizzes"] = [legacy]
    bank["used_question_numbers"] = [1, 8]
    bank["questions"].append({
        **bank["questions"][0], "number": 3, "original_number": 8, "question": "Already used unique eight.",
    })
    dlms._save_pdf_question_bank(bank)
    before = client.get(url).get_data(as_text=True)
    assert "Older history records printed question number(s) 1" in before
    assert "<span>Used</span><strong>1</strong>" in before
    catalog = client.get("/pdf-import").get_data(as_text=True)
    assert "1 confirmed used · Older usage could not be assigned" in catalog.split(f'href="{url}">', 1)[1].split("</a>", 1)[0]
    assert dlms._load_pdf_question_bank(bank_id) == bank  # Viewing never migrates.
    first_id, first = _quiz(_generate(client, url, title + " first known row", "unused"))
    second_id, second = _quiz(_generate(client, url, title + " second known row", "unused"))
    assert first_id != second_id
    assert {first[0][0], second[0][0]} == {RAIN, AIR}
    final = dlms._load_pdf_question_bank(bank_id)
    assert final["used_question_row_numbers"] == [1, 2, 3]
    assert final["ambiguous_legacy_question_numbers"] == [1]
    assert final["generated_quizzes"][0] == legacy
    assert _generate(client, url, title + " exhausted", "unused") == url


def test_numeric_terminal_key_warns_without_guessing_or_making_fake_rows():
    client = dlms.app.test_client()
    uploaded = _post(client, "/pdf-import/analyze", {
        "pdf_file": (BytesIO(digital_pdf([
            "1. Which instrument measures air temperature?",
            "A. Thermometer", "B. Rain gauge",
            "2. Which instrument measures rainfall?",
            "A. Thermometer", "B. Rain gauge",
            "Answer Key", "1. 2", "2. B",
        ])), "numeric-terminal-key.pdf"),
        "pdf_content_type": "question_bank", "rights_ok": "1",
    })
    review = uploaded.location
    assert review.startswith("/pdf-import/review/")
    draft_id = review.rsplit("/", 1)[-1]
    questions = dlms._load_pdf_import_draft(draft_id)["questions"]
    assert [(row["number"], row["correct_answers"]) for row in questions] == [(1, []), (2, ["B"])]
    assert [row["choices"][1]["text"] for row in questions] == ["Rain gauge", "Rain gauge"]
    assert questions[0]["correctness_confirmation_required"] is True
    warning = "The terminal Answer Key uses an unsupported numeric answer label (1. 2)"
    assert warning in client.get(review).get_data(as_text=True)
    save = f"/pdf-import/save/{draft_id}"
    blocked = _post(client, save, {"quiz_title": "Synthetic terminal key"})
    assert blocked.location == review
    assert warning in client.get(review).get_data(as_text=True)
    corrected = _post(client, save, {
        "quiz_title": "Synthetic terminal key",
        "review_payload": json.dumps([
            {**row, "index": i, "correct_answers": [answer], "correctness_confirmed": True}
            for i, (row, answer) in enumerate(zip(questions, ("A", "B")))
        ]),
    })
    assert corrected.location.startswith("/pdf-import/bank/")
    _, saved = _quiz(_generate(client, corrected.location, "Generated terminal key", "all"))
    assert saved == [(AIR, ["A"]), (RAIN, ["B"])]
    quiz_id, _ = _quiz(_generate(client, corrected.location, "Grade corrected key", "range"))
    _grade(client, quiz_id, "A", 1)


def test_terminal_key_like_text_is_not_detached_before_regular_content():
    from dlms.parsing.smart_pdf import _pdf_split_terminal_answer_key

    lines = [
        "1. Which entry names the answer-key legend?",
        "A. Name", "B. Number", "Answer Key", "1. 2",
        "This sentence continues the original source.",
    ]
    stream = [{"text": line, "page": 1} for line in lines]
    assert _pdf_split_terminal_answer_key(stream) == (stream, {}, [])


def test_pdf_malformed_review_does_not_publish_or_replace_original_draft():
    client = dlms.app.test_client()
    uploaded = _post(client, "/pdf-import/analyze", {
        "pdf_file": (repeated_question_pdf(), "synthetic-malformed-review.pdf"),
        "pdf_content_type": "auto", "rights_ok": "1",
    })
    review = uploaded.location
    draft_id = review.rsplit("/", 1)[-1]
    before = dlms._load_pdf_import_draft(draft_id)
    for raw in ("[", "[" * 2000 + "]" * 2000,
                '[{"index":0,"index":1}]', '[{"index":NaN}]'):
        response = _post(client, f"/pdf-import/save/{draft_id}", {
            "quiz_title": "Invalid synthetic review", "review_payload": raw,
        })
        assert response.location == review
        assert dlms._load_pdf_import_draft(draft_id) == before, repr(raw[:80])
        assert "Could not read the submitted question review" in client.get(review).get_data(as_text=True)
