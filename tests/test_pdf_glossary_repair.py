"""Terminology review rejects incomplete input without reverting editor state."""

from copy import deepcopy
import json
from unittest import mock

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_token


def _source_draft():
    # Alternate glossary shares an immutable Question Bank draft, not another ID.
    return {
        "id": "review_glossary_retry",
        "document_type": "question_bank",
        "source_kind": "user-provided-pdf",
        "source_name": "Synthetic glossary.pdf",
        "page_count": 3,
        "quiz_title": "Parsed title",
        "exam_minutes": 30,
        "detection": {},
        "questions": [{"question": "Original question-bank evidence"}],
        "alternate_review": {
            "document_type": "glossary",
            "summary": {"detected": 3, "complete": 2, "review": 1, "incomplete": 0},
            "terms": [
                {"number": 4, "term": "Original A", "definition": "First meaning",
                 "pages": [2], "status": "review", "issues": ["Original parser warning"]},
                {"number": 8, "term": "Original B", "definition": "Second meaning",
                 "pages": [3], "status": "complete", "issues": []},
                {"number": 10, "term": "Original C", "definition": "Third meaning",
                 "pages": [3], "status": "complete", "issues": []},
            ],
        },
    }


def _edited_rows():
    return [
        {"index": 0, "term": "  First edited term  ", "definition": "\nEdited <definition> & note\n ",
         "selected": True, "exclude": False, "pages": [99], "number": 300},
        {"index": 1, "term": "Second edited term", "definition": "", "exclude": False},
        {"index": 2, "term": "Third edited term", "definition": "Later repaired definition",
         "selected": True, "exclude": True},
    ]


def _post(client, payload, *, title="  Edited glossary  "):
    return client.post("/pdf-import/save/review_glossary_retry?review_as=glossary", data={
        "quiz_title": title, "exam_minutes": "67", "term_review_filter": "review",
        "term_review_payload": payload, "csrf_token": csrf_token(client),
    })


def test_glossary_rejection_keeps_editor_and_alternate_view_then_existing_save_succeeds():
    client = dlms.app.test_client()
    canonical = _source_draft()
    original = deepcopy(canonical)
    rows = _edited_rows()
    with mock.patch.object(dlms, "_load_pdf_import_draft", return_value=canonical), \
         mock.patch.object(dlms, "_save_pdf_terminology_bank") as save_bank, \
         mock.patch.object(dlms, "_save_pdf_import_draft") as save_draft, \
         mock.patch.object(dlms, "_delete_pdf_import_draft_file") as delete_draft:
        rejected = _post(client, json.dumps(list(reversed(rows))))
        assert rejected.status_code == 200
        body = rejected.get_data(as_text=True)
        assert 'value="  Edited glossary  "' in body
        assert 'name="exam_minutes" min="1" max="1440" value="67"' in body
        assert 'action="/pdf-import/save/review_glossary_retry?review_as=glossary"' in body
        assert 'data-filter="review" class="active" aria-pressed="true"' in body
        assert 'data-term-number="8" data-term-error' in body
        assert 'data-term-role="definition" rows="4" aria-invalid="true" aria-describedby="pdfTermError-1-definition"' in body
        assert "Enter a definition or exclude this row." in body
        assert 'value="  First edited term  "' in body
        assert '\n\nEdited &lt;definition&gt; &amp; note\n </textarea>' in body
        assert "Later repaired definition" in body
        assert body.count('data-term-role="select" checked') == 2
        assert body.count('data-term-role="exclude" checked') == 1
        assert "Original parser warning" in body
        assert canonical == original
        save_bank.assert_not_called()
        save_draft.assert_not_called()
        delete_draft.assert_not_called()

        rows[1]["definition"] = "Definition repaired on retry."
        saved = _post(client, json.dumps(rows))
        assert saved.status_code == 302
        assert saved.location.startswith("/pdf-import/terms/")
        bank = save_bank.call_args.args[0]
        assert bank["title"] == "Edited glossary"
        assert bank["default_exam_minutes"] == 67
        assert [term["term"] for term in bank["terms"]] == [
            "First edited term", "Second edited term", "Third edited term",
        ]
        assert [term["active"] for term in bank["terms"]] == [True, True, False]
        assert bank["terms"][0]["pages"] == [2]
        assert bank["terms"][0]["number"] == 1
        assert bank["terms"][0]["parser_issues"] == ["Original parser warning"]
        assert bank["terms"][1]["definition"] == "Definition repaired on retry."
        assert canonical == original
        save_bank.assert_called_once()
        save_draft.assert_not_called()
        delete_draft.assert_called_once_with("review_glossary_retry")


def test_glossary_blank_title_keeps_all_rows_and_malformed_payload_cannot_save():
    client = dlms.app.test_client()
    canonical = _source_draft()
    rows = _edited_rows()
    rows[1]["definition"] = "Second edited definition"
    with mock.patch.object(dlms, "_load_pdf_import_draft", return_value=canonical), \
         mock.patch.object(dlms, "_save_pdf_terminology_bank") as save_bank, \
         mock.patch.object(dlms, "_delete_pdf_import_draft_file") as delete_draft:
        response = _post(client, json.dumps(rows), title="   ")
        body = response.get_data(as_text=True)
        assert 'value="   " required aria-invalid="true" aria-describedby="pdfTermTitleError"' in body
        assert "Second edited definition" in body
        assert "Later repaired definition" in body
        for payload in ("", "not JSON", "{}", json.dumps(rows[:2]),
                        json.dumps(rows + [rows[0]]),
                        json.dumps([*rows[:2], {**rows[2], "index": 999}])):
            response = _post(client, payload)
            body = response.get_data(as_text=True)
            assert response.status_code == 200
            assert "could not read every term edit" in body
            assert 'value="  Edited glossary  "' in body
        save_bank.assert_not_called()
        delete_draft.assert_not_called()
