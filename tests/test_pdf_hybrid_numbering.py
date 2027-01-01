"""A hybrid source's numbering and terminal keys survive real page OCR."""
import json
from contextlib import closing
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont
import pytest

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_headers, csrf_token
from tests.fixtures.ocr.generate_pdf_fixtures import digital_pdf, merge


AIR = "Which instrument measures air temperature?"
RAIN = "Which instrument measures rainfall?"
SKY = "Which color is the clear daytime sky?"


def _pdf(scan_first, printed):
    text = merge(digital_pdf([
        f"11. {AIR}", "A. Compass", "B. Thermometer", "C. Rain gauge",
        "Correct Answer: B", f"29. {RAIN}", "A. Rain gauge",
    ]), digital_pdf([
        "B. Compass", "C. Thermometer", "Correct Answer: A",
        "Explanation: A rain gauge collects precipitation for measurement.",
    ]))
    raster = _scan(printed)
    # Conflicting #11 and safe #29 must keep their own answer evidence.
    key = digital_pdf(["Answer Key", "29. A", "11. A"])
    pages = [raster, text] if scan_first else [text, raster]
    return BytesIO(merge(*pages, key))


def _scan(printed):
    image = Image.new("RGB", (1200, 1400), "white")
    lines = ([f"Question {printed}"] if printed else []) + [
        SKY, "A. Blue", "B. Brown", "C. Black", "Correct Answer: A",
    ]
    ImageDraw.Draw(image).multiline_text(
        (75, 85), "\n".join(lines), font=ImageFont.load_default(size=34),
        fill="black", spacing=18,
    )
    raster = BytesIO()
    image.save(raster, "PDF", resolution=144)
    return raster.getvalue()


def _post(client, url, fields=None):
    return client.post(url, data={**(fields or {}), "csrf_token": csrf_token(client, "/pdf-import")})


def _generate(client, bank_url, candidate, title):
    return _post(client, bank_url + "/generate", {
        "quiz_title": title, "selection_mode": "range", "start_number": candidate,
        "end_number": candidate,
    })


def _grade(client, quiz_id, answer, expected):
    attempt_id = uuid4().hex
    response = client.post("/record_attempt", headers=csrf_headers(client), json={
        "quizId": quiz_id, "attemptId": attempt_id, "mode": "Exam",
        "score": expected, "total": 1, "percent": 100 * expected,
        "responseDetails": [{"attemptQuestionNumber": 1, "questionType": "choice",
                             "wasCorrect": bool(expected), "selected": [answer]}],
    })
    assert response.status_code == 200, response.get_json()
    with closing(dlms.get_db()) as connection:
        assert connection.execute("SELECT score,total FROM attempts WHERE id=?", (attempt_id,)).fetchone()[:] == (expected, 1)


@pytest.mark.parametrize("scan_first,printed,confirm_number", [
    (False, 42, True),
    (True, 42, False),
    (True, 29, True),   # A scanned collision cannot steal the selectable #29.
    (False, None, False),
])
def test_hybrid_ranges_keep_printed_labels_and_never_join_unverified_ocr_keys(
    scan_first, printed, confirm_number,
):
    if dlms._ocr_service.detect_tesseract_runtime() is None:
        pytest.skip("This real OCR integration test requires local Tesseract")
    client = dlms.app.test_client()
    upload = _post(client, "/pdf-import/analyze", {
        "pdf_file": (_pdf(scan_first, printed), "synthetic-weather.pdf"),
        "rights_ok": "1", "pdf_content_type": "auto",
    })
    offer = upload.location
    assert offer.startswith("/pdf-import/ocr/")
    draft_id = offer.rsplit("/", 1)[-1]
    draft = dlms._load_pdf_import_draft(draft_id)
    assert draft["terminal_answer_key_pages"] == [4]
    scan_page = 1 if scan_first else 3
    assert draft["pdf_ocr_preflight"]["candidate_pages"] == [scan_page]
    started = _post(client, offer + "/start", {"ocr_pages": str(scan_page)})
    assert started.location.endswith("/process")
    processed = _post(client, offer + "/process/next")
    assert processed.get_json()["processed"] == 1
    draft = dlms._load_pdf_import_draft(draft_id)
    questions = draft["questions"]
    by_prompt = {row["question"]: row for row in questions}
    assert set(by_prompt) == {AIR, RAIN, SKY}
    assert (by_prompt[AIR]["pdf_source_number"], by_prompt[AIR]["correct_answers"]) == (11, [])
    assert (by_prompt[RAIN]["pdf_source_number"], by_prompt[RAIN]["correct_answers"]) == (29, ["A"])
    assert by_prompt[RAIN]["pages"] == ([2, 3] if scan_first else [1, 2])
    assert "collects precipitation" in by_prompt[RAIN]["explanation"]
    assert by_prompt[SKY]["correct_answers"] == []
    assert by_prompt[SKY]["correctness_confirmation_required"]
    scan_index = next(i for i, row in enumerate(questions) if row["question"] == SKY)
    controls = client.get(f"/pdf-import/review/{draft_id}").get_data(as_text=True)
    assert "Printed PDF question #29." in controls
    confirm_field = f"ocr_number_confirmed_{scan_index}"
    assert (confirm_field in controls) is (printed == 42)
    blocked = _post(client, f"/pdf-import/save/{draft_id}", {
        "quiz_title": "Review the scanned answer and the conflict",
        **({confirm_field: "1"} if confirm_number else {}),
    })
    assert blocked.location.startswith("/pdf-import/review/")
    if printed == 42 and confirm_number:
        retry_html = client.get(blocked.location).get_data(as_text=True)
        assert f'name="{confirm_field}" value="1" checked' in retry_html
    payload = [{
        "index": i, "question": row["question"], "choices": row["choices"],
        "correct_answers": ["B"] if row["question"] == AIR else ["A"],
        "correctness_confirmed": True, "answer_mode": "single",
    } for i, row in enumerate(questions)]
    title = f"Weather bank {uuid4().hex}"
    saved = _post(client, f"/pdf-import/save/{draft_id}", {
        "quiz_title": title, "review_payload": json.dumps(payload),
        # Send a bogus numeric field too; source numbers stay on the server.
        **({confirm_field: "1", f"original_number_{scan_index}": "99"} if confirm_number else {}),
    })
    bank_url = saved.location
    assert bank_url.startswith("/pdf-import/bank/")
    bank = dlms._load_pdf_question_bank(bank_url.rsplit("/", 1)[-1])
    source = {row["question"]: row for row in bank["questions"]}
    assert (source[AIR]["original_number"], source[AIR]["correct_answers"]) == (11, ["B"])
    assert (source[RAIN]["original_number"], source[RAIN]["correct_answers"]) == (29, ["A"])
    confirmed_scan = printed == 42 and confirm_number
    assert source[SKY].get("source_number_unverified", False) is not confirmed_scan
    if confirmed_scan:
        assert source[SKY]["original_number"] == 42
        assert _generate(client, bank_url, 42, title + " sky").location.startswith("/edit_quiz/")
    else:
        assert "Unverified" in client.get(bank_url).get_data(as_text=True)
        assert _generate(client, bank_url, source[SKY]["number"], title + " ordinal").location == bank_url
        assert _post(client, bank_url + "/generate", {
            "quiz_title": title + " sequential unknown", "selection_mode": "sequential",
            "start_number": "30", "question_count": "1",
        }).location == bank_url
    generated = _generate(client, bank_url, 29, title + " rain")
    assert generated.location.startswith("/edit_quiz/")
    quiz_id = int(generated.location.rsplit("/", 1)[-1])
    assert RAIN in client.get(generated.location).get_data(as_text=True)
    assert SKY not in client.get(generated.location).get_data(as_text=True)
    entry = next(entry for entry in dlms.load_registry() if entry["id"] == quiz_id)
    _, json_name = dlms._quiz_artifact_names(entry)
    quiz = json.loads((Path(dlms.DATA_FOLDER) / json_name).read_text(encoding="utf-8"))
    assert [(item["question"], item["correct"]) for item in quiz] == [(RAIN, ["A"])]
    _grade(client, quiz_id, "A", 1)
    _grade(client, quiz_id, "B", 0)


def _edited_two_page_bank(text_lines, *, verify_scan, printed=None):
    if dlms._ocr_service.detect_tesseract_runtime() is None:
        pytest.skip("This real OCR integration test requires local Tesseract")
    client = dlms.app.test_client()
    pdf = BytesIO(merge(digital_pdf(text_lines), _scan(printed)))
    started_from = _post(client, "/pdf-import/analyze", {
        "pdf_file": (pdf, "source-identity.pdf"), "rights_ok": "1",
        "pdf_content_type": "question_bank",
    }).location
    assert started_from.startswith("/pdf-import/ocr/")
    draft_id = started_from.rsplit("/", 1)[-1]
    assert _post(client, started_from + "/start", {"ocr_pages": "2"}).location.endswith("/process")
    assert _post(client, started_from + "/process/next").get_json()["processed"] == 1
    draft = dlms._load_pdf_import_draft(draft_id)
    assert len(draft["questions"]) == 2 and draft["questions"][1]["question"] == SKY
    original = draft["questions"][0]
    if verify_scan:
        review = client.get(f"/pdf-import/review/{draft_id}").get_data(as_text=True)
        assert original["pdf_source_number_untrusted"]
        assert 'name="ocr_number_confirmed_1"' in review
        assert "I verified printed PDF question #1" in review
    rows = [{
        "index": i, "question": [RAIN, SKY][i],
        "choices": [{"label": "A", "text": "Rain gauge" if i == 0 else "Blue"},
                    {"label": "B", "text": "Compass" if i == 0 else "Brown"}],
        "correct_answers": ["A"], "correctness_confirmed": True, "answer_mode": "single",
    } for i in range(2)]
    name = f"Source identities {uuid4().hex}"
    saved = _post(client, f"/pdf-import/save/{draft_id}", {
        "quiz_title": name, "review_payload": json.dumps(rows),
        **({"ocr_number_confirmed_1": "1"} if verify_scan else {}),
    })
    assert saved.location.startswith("/pdf-import/bank/")
    return client, saved.location, name


def test_unknown_ocr_row_does_not_collide_with_verified_printed_number_in_usage():
    client, bank_url, title = _edited_two_page_bank([
        f"2. {RAIN}", "A. Rain gauge", "B. Compass", "C. Thermometer",
        "Correct Answer: A",
    ], verify_scan=False)
    bank_id = bank_url.rsplit("/", 1)[-1]
    assert _generate(client, bank_url, 2, title + " range").location.startswith("/edit_quiz/")
    bank = dlms._load_pdf_question_bank(bank_id)
    assert bank["used_question_numbers"] == [2]
    assert not bank.get("used_unverified_row_numbers")
    unused = _post(client, bank_url + "/generate", {
        "quiz_title": title + " unused", "selection_mode": "unused", "question_count": "1",
    })
    assert unused.location.startswith("/edit_quiz/")
    view = client.get(unused.location).get_data(as_text=True)
    assert SKY in view and RAIN not in view
    tracked = dlms._load_pdf_question_bank(bank_id)
    assert tracked["used_question_numbers"] == [2]
    assert tracked["used_unverified_row_numbers"] == [2]
    assert tracked["generated_quizzes"][-1]["question_numbers"] == []
    assert tracked["generated_quizzes"][-1]["unverified_row_numbers"] == [2]
    assert "<span>Used</span><strong>2</strong>" in client.get(bank_url).get_data(as_text=True)
    assert next(bank for bank in dlms._list_pdf_question_banks() if bank["id"] == bank_id)["used_count"] == 2


def test_unnumbered_selectable_recovery_does_not_reserve_real_scanned_label():
    client, bank_url, title = _edited_two_page_bank([
        "Unnumbered field study narrative about precipitation and weather systems.",
        "Review and repair this extracted passage before publishing as a practice question.",
    ], verify_scan=True, printed=1)
    bank = dlms._load_pdf_question_bank(bank_url.rsplit("/", 1)[-1])
    assert bank["questions"][0]["source_number_unverified"]
    assert bank["questions"][1]["original_number"] == 1
    assert not bank["questions"][1].get("source_number_unverified")
    specified = _generate(client, bank_url, 1, title + " verified scan")
    assert specified.location.startswith("/edit_quiz/")
    html = client.get(specified.location).get_data(as_text=True)
    assert SKY in html and RAIN not in html
    all_rows = _post(client, bank_url + "/generate", {
        "quiz_title": title + " all", "selection_mode": "all",
    })
    assert all_rows.location.startswith("/edit_quiz/")
    html = client.get(all_rows.location).get_data(as_text=True)
    assert SKY in html and RAIN in html
