"""Exercise selectable, uniformly styled glossary PDFs through saved banks."""
import json
from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from tests.csrf_test_utils import csrf_token


EXACT = [
    ("Weather Data Store", "A system that retains observation records."),
    ("River Gauge Calibration", "The process aligns a gauge with its reference."),
    ("Rain Gauge", "A tool that measures how much precipitation fell."),
    ("Calibration Offset", "Correction applied for drift: subtract the reference difference."),
]


def selectable_glossary(lines):
    """Each real selectable row uses the same 12pt Helvetica font."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    name = NameObject
    page[name("/Resources")] = DictionaryObject({
        name("/Font"): DictionaryObject({name("/F1"): DictionaryObject({
            name("/Type"): name("/Font"),
            name("/Subtype"): name("/Type1"),
            name("/BaseFont"): name("/Helvetica"),
        })}),
    })
    content = DecodedStreamObject()
    lines = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    rows = "\n".join(f"({line}) Tj T*" for line in lines)
    content.set_data(f"BT /F1 12 Tf 20 TL 52 736 Td\n{rows}\nET".encode("ascii"))
    page[name("/Contents")] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    output.seek(0)
    return output


def upload(client, lines):
    response = client.post("/pdf-import/analyze", data={
        "pdf_file": (selectable_glossary(lines), "weather-glossary.pdf"),
        "pdf_content_type": "auto",
        "rights_ok": "1",
        "csrf_token": csrf_token(client, "/pdf-import"),
    }, content_type="multipart/form-data")
    assert response.status_code == 302
    assert response.location.startswith("/pdf-import/review/")
    draft_id = response.location.rsplit("/", 1)[-1]
    draft = dlms._load_pdf_import_draft(draft_id)
    assert draft["document_type"] == "glossary"
    return draft_id, draft


def save(client, draft_id, terms):
    edited = [{"index": i, "term": row["term"], "definition": row["definition"]}
              for i, row in enumerate(terms)]
    response = client.post(f"/pdf-import/save/{draft_id}", data={
        "quiz_title": "Weather glossary", "exam_minutes": "45",
        "term_review_payload": json.dumps(edited), "csrf_token": csrf_token(client),
    })
    assert response.status_code == 302
    assert response.location.startswith("/pdf-import/terms/")
    return dlms._load_pdf_terminology_bank(response.location.rsplit("/", 1)[-1])


@pytest.mark.parametrize("heading", [[], ["Glossary"]])
def test_uniform_selectable_colon_glossary_saves_exact_source_boundaries(heading):
    first = [f"{term}: {definition}" for term, definition in EXACT[:3]]
    lines = [*heading, *first, "For example: a temporary label for a synthetic test.",
             "Calibration Offset: Correction applied for drift:",
             "subtract the reference difference."]
    client = dlms.app.test_client()
    draft_id, draft = upload(client, lines)
    # Save what the application proposed without manually fixing the boundaries.
    bank = save(client, draft_id, draft["terms"])
    expected = [*EXACT]
    expected[2] = (EXACT[2][0], EXACT[2][1] + " For example: a temporary label for a synthetic test.")
    assert [(row["term"], row["definition"]) for row in bank["terms"]] == expected
    assert [row["parser_status"] for row in bank["terms"]] == ["complete"] * 4
    assert all(row["active"] and row["pages"] == [1] for row in bank["terms"])


def test_unmarked_inline_boundary_is_actually_flagged_in_review():
    client = dlms.app.test_client()
    lines = [f"{term}: {definition}" for term, definition in EXACT[:3]]
    lines += ["Signal Processing A technique for refining measured input data."]
    draft_id, draft = upload(client, lines)
    assert [row["status"] for row in draft["terms"]] == ["complete", "complete", "complete", "review"]
    assert [(row["term"], row["definition"]) for row in draft["terms"][:3]] == EXACT[:3]
    html = client.get(f"/pdf-import/review/{draft_id}").get_data(as_text=True)
    assert "Check where the term ends and the definition begins" in html
    assert "I checked the term and definition split" in html

    term_rows = [{"index": i, "term": row["term"], "definition": row["definition"]}
                 for i, row in enumerate(draft["terms"])]
    edited = {
        "quiz_title": "  Edited glossary  ", "exam_minutes": "63",
        "csrf_token": csrf_token(client), "term_review_payload": json.dumps(term_rows),
    }
    # Legacy title-only callers may save clean drafts, but cannot activate a guess.
    legacy = client.post(f"/pdf-import/save/{draft_id}", data={
        key: value for key, value in edited.items() if key != "term_review_payload"
    })
    assert legacy.status_code == 200
    assert 'aria-describedby="pdfTermError-3-boundary"' in legacy.get_data(as_text=True)

    term_rows[0]["term"] = "Weather Observation Store"
    term_rows[3]["term"] = "Digital Signal Processing"
    edited["term_review_payload"] = json.dumps(term_rows)
    rejected = client.post(f"/pdf-import/save/{draft_id}", data=edited)
    assert rejected.status_code == 200
    page = rejected.get_data(as_text=True)
    assert 'value="  Edited glossary  "' in page
    assert 'value="Weather Observation Store"' in page
    assert 'value="Digital Signal Processing"' in page
    assert 'Confirm the term and definition split, or exclude this row.' in page
    assert dlms._load_pdf_import_draft(draft_id) == draft

    term_rows[3]["boundary_confirmed"] = True
    edited["term_review_payload"] = json.dumps(term_rows)
    result = client.post(f"/pdf-import/save/{draft_id}", data=edited)
    assert result.status_code == 302
    assert result.location.startswith("/pdf-import/terms/")
    bank = dlms._load_pdf_terminology_bank(result.location.rsplit("/", 1)[-1])
    assert bank["default_exam_minutes"] == 63
    assert bank["terms"][0]["term"] == "Weather Observation Store"
    assert bank["terms"][3]["term"] == "Digital Signal Processing"
    assert bank["terms"][3]["active"] is True


def test_excluding_uncertain_record_does_not_require_confirming_it():
    client = dlms.app.test_client()
    lines = [f"{term}: {definition}" for term, definition in EXACT[:3]]
    draft_id, draft = upload(client, [*lines, "Signal Processing A technique for refining measured input data."])
    terms = [{"index": i, "term": row["term"], "definition": row["definition"], "exclude": i == 3}
             for i, row in enumerate(draft["terms"])]
    response = client.post(f"/pdf-import/save/{draft_id}", data={
        "quiz_title": "Weather glossary", "csrf_token": csrf_token(client),
        "term_review_payload": json.dumps(terms),
    })
    assert response.status_code == 302
    bank = dlms._load_pdf_terminology_bank(response.location.rsplit("/", 1)[-1])
    assert [term["active"] for term in bank["terms"]] == [True, True, True, False]


def test_labels_do_not_cut_normal_definition_prose_or_styles():
    styled_rows = [(term, definition) for term, definition in EXACT[:3]]
    styled_rows += [("Review Cycle", "A schedule for checking recorded data.")]
    styles = [{"text": f"{term} {definition}", "fragments": [
        {"text": term, "bold": True}, {"text": definition, "bold": False},
    ]} for term, definition in styled_rows]
    styles.insert(2, {"text": "Clock Drift: A value expressed as 02:30.",
                      "fragments": [{"text": "Clock Drift: A value expressed as 02:30.", "bold": False}]})
    styles.insert(3, {"text": "For example: compare measurements before and after calibration.",
                      "fragments": [{"text": "For example: compare measurements before and after calibration.",
                                     "bold": False}]})
    styles.append({"text": "Further Reading: Consult the manufacturer documentation.",
                   "fragments": [{"text": "Further Reading: Consult the manufacturer documentation.",
                                  "bold": False}]})
    styles.append({"text": "Event Logging A process used to record events for an audit.",
                   "fragments": [{"text": "Event Logging A process used to record events for an audit.",
                                  "bold": False}]})
    result = dlms._pdf_parse_glossary([{"page": 3, "lines": [], "styled_lines": styles}])
    assert result["parser_mode"] == "style-aware"
    assert [(row["term"], row["definition"]) for row in result["terms"]] == [
        *styled_rows[:2],
        ("Clock Drift", "A value expressed as 02:30. For example: compare measurements before and after calibration."),
        styled_rows[2],
        ("Review Cycle", "A schedule for checking recorded data. Further Reading: Consult the manufacturer documentation."),
        ("Event Logging", "A process used to record events for an audit."),
    ]
    assert [row["status"] for row in result["terms"]] == [
        "complete", "complete", "review", "complete", "review", "review",
    ]
    assert result["terms"][2]["boundary_confirmation_required"] is True


def test_compound_editorial_labels_do_not_become_plain_glossary_entries():
    result = dlms._pdf_parse_glossary([{"page": 1, "lines": [
        "Calibration Offset: Correction applied for drift.",
        "Important Note: This does not replace official issuer policies.",
        "Rain Gauge: A sensor.",
    ]}])
    assert [(row["term"], row["definition"]) for row in result["terms"]] == [
        ("Calibration Offset", "Correction applied for drift. Important Note: This does not replace official issuer policies."),
        ("Rain Gauge", "A sensor."),
    ]
    assert [row["status"] for row in result["terms"]] == ["review", "complete"]
    assert result["terms"][0]["boundary_confirmation_required"] is True
    assert "Remove it from the definition if unrelated" in result["terms"][0]["issues"][0]


def test_competing_title_colon_is_review_but_colon_in_prose_is_not():
    result = dlms._pdf_parse_glossary([{"page": 1, "lines": [
        "SOC 2: Type II: A report that evaluates controls over time.",
        "Access Control: A process that uses two things: identity and authorization.",
        "Signal Chain: A Short Process: use an input and an output.",
    ]}])
    assert [row["status"] for row in result["terms"]] == ["review", "complete", "complete"]
    assert result["terms"][0]["term"] == "SOC 2"
    assert result["terms"][0]["definition"] == "Type II: A report that evaluates controls over time."
    assert result["terms"][0]["boundary_confirmation_required"] is True


def test_attached_advisory_in_selectable_pdf_cannot_silently_save():
    client = dlms.app.test_client()
    lines = [f"{term}: {definition}" for term, definition in EXACT]
    lines.insert(1, "Important Note: This does not replace official issuer policies.")
    draft_id, draft = upload(client, lines)
    rows = [{"index": i, "term": row["term"], "definition": row["definition"]}
            for i, row in enumerate(draft["terms"])]
    post = {"quiz_title": "Weather glossary", "csrf_token": csrf_token(client)}
    rejected = client.post(f"/pdf-import/save/{draft_id}", data={
        **post, "term_review_payload": json.dumps(rows),
    })
    assert rejected.status_code == 200
    page = rejected.get_data(as_text=True)
    assert "This does not replace official issuer policies." in page
    assert "Remove it from the definition if unrelated" in page
    assert 'aria-describedby="pdfTermError-0-boundary"' in page
    rows[0].update(definition=EXACT[0][1], boundary_confirmed=True)
    saved = client.post(f"/pdf-import/save/{draft_id}", data={
        **post, "term_review_payload": json.dumps(rows),
    })
    assert saved.status_code == 302
    bank = dlms._load_pdf_terminology_bank(saved.location.rsplit("/", 1)[-1])
    assert [(row["term"], row["definition"]) for row in bank["terms"]] == EXACT
