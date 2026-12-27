"""Review linked renewal impacts without changing allocations."""
from contextlib import closing
from html import unescape
from io import BytesIO
import re
from uuid import uuid4

from pypdf import PdfWriter
from tests._isolation import ensure_test_data_isolation

ensure_test_data_isolation()
import app as dlms
from dlms.services import certifications as service
from tests.csrf_test_utils import csrf_headers


def _payload(action, data, **context):
    with closing(dlms.get_db()) as conn:
        return dict(action=action, data=data, request_id=uuid4().hex,
                    **service.state(conn.cursor()), **context)


def _apply(action, data, **context):
    with closing(dlms.get_db()) as conn:
        return service.apply(conn, _payload(action, data, **context))["id"]


def _record(table, record_id):
    with closing(dlms.get_db()) as conn:
        return service.get(conn.cursor(), table, record_id)


def _detail(credential):
    with closing(dlms.get_db()) as conn:
        return service.detail(conn.cursor(), credential)["cycles"][0]


def _snapshot():
    with closing(dlms.get_db()) as conn:
        return {table: [tuple(row) for row in conn.execute("SELECT * FROM " + table)]
                for table in (*service.TABLES, "certification_attachments", "certification_actions", "certification_state")}


def _credential(name, unit, end):
    credential = _apply("certification", dict(
        name=name, issuer=f"{name} institute", earned="2025-01-01",
        start="2026-01-01", expiration=end, required=60, unit=unit,
        tracking={"requirement_known": True, "reporting_start": "2026-01-01",
                  "reporting_end": end, "year_basis": "calendar"},
    ))
    return credential, _detail(credential)["id"]


def _new_linked():
    course = _apply("training", dict(
        name="Synthetic cloud workshop", provider="Synthetic provider",
        completed="2026-12-30", duration_minutes=1200, notes="Private course notes",
    ))
    alpha, alpha_period = _credential("Synthetic Alpha", "CPE", "2026-12-31")
    beta, beta_period = _credential("Synthetic Beta", "CPD", "2027-12-31")
    alpha_alloc = _apply("allocation", dict(
        duration_minutes=1200, accepted=20, submitted=20, proposed=18,
    ), cycle_id=alpha_period, training_id=course)
    beta_alloc = _apply("allocation", dict(
        duration_minutes=60, accepted=2, submitted=3, proposed=3,
        reporting_date="2026-12-20", rationale="Documented by the user",
    ), cycle_id=beta_period, training_id=course)
    return course, alpha, beta, alpha_alloc, beta_alloc


def _form(html):
    fields = {key: unescape(value) for key, value in
              re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', html)}
    action = unescape(re.search(r'action="(/certifications/save[^"]*)"', html)[1])
    return action, fields


def _post(client, action, hidden, **changes):
    return client.post(action, data={
        **hidden, "field_name": "Synthetic cloud workshop",
        "field_provider": "Synthetic provider", "field_completed": "2027-01-02",
        "duration_hours": "1", "duration_minutes": "0", "field_notes": "Edited private notes",
        **changes,
    }, headers=csrf_headers(client))


def test_preview_cancel_then_confirm_material_edit_leaves_linked_credits_unchanged():
    course, alpha, beta, alpha_alloc, beta_alloc = _new_linked()
    client = dlms.app.test_client()
    filters = "?q=Synthetic+provider&year=2026&sort=title"
    edit_url = f"/certifications/training/{course}/edit" + filters
    action, hidden = _form(client.get(edit_url).text)
    before = _snapshot()
    preview = _post(client, action, hidden)
    assert preview.status_code == 200
    assert 'id="trainingEditImpact"' in preview.text
    assert "2026-12-30" in preview.text and "2027-01-02" in preview.text
    assert "20 h 0 min" in preview.text and "1 h 0 min" in preview.text
    assert "Synthetic Alpha" in preview.text and "Synthetic Beta" in preview.text
    assert "2026-01-01 to 2026-12-31" in preview.text
    assert "2026-01-01 to 2027-12-31" in preview.text
    assert "Saved reporting-date exception stays 2026-12-20" in preview.text
    assert "18 estimated · 20 submitted · 20 accepted CPE" in preview.text
    assert "3 estimated · 3 submitted · 2 accepted CPD" in preview.text
    assert preview.text.count("Saved associated time exceeds") == 1
    assert preview.text.count("No mismatch detected with the recorded dates and associated time.") == 1
    assert "will be left out of its date-bounded totals" in preview.text
    assert "Edited private notes" in preview.text
    assert _snapshot() == before
    cancel = unescape(re.search(r'href="([^"]+)">Cancel</a>', preview.text)[1])
    assert cancel == "/certifications/training" + filters
    assert client.get(cancel).status_code == 200
    assert _snapshot() == before

    action, reviewed = _form(preview.text)
    forged = _post(client, action, reviewed, training_impact_token="0" * 64, confirm_training_impact="yes")
    assert forged.status_code == 200 and 'id="trainingEditImpact"' in forged.text
    revised = _post(client, action, reviewed, duration_hours="2", confirm_training_impact="yes")
    assert revised.status_code == 200 and 'id="trainingEditImpact"' in revised.text
    assert _snapshot() == before
    saved = _post(client, action, reviewed, confirm_training_impact="yes")
    assert saved.status_code == 303
    assert saved.location == "/certifications/training?saved=1&q=Synthetic+provider&year=2026&sort=title"
    assert _snapshot()["certification_allocations"] == before["certification_allocations"]
    data = _record("certification_training", course)["data"]
    assert (data["completed"], data["duration_minutes"], data["notes"]) == ("2027-01-02", 60, "Edited private notes")
    assert _detail(alpha)["totals"]["accepted"] == 20
    assert _detail(alpha)["progress"]["accepted"] == 0
    assert _detail(beta)["progress"]["accepted"] == 2
    assert _record("certification_allocations", alpha_alloc)["data"]["proposed"] == 18
    assert _record("certification_allocations", beta_alloc)["data"]["reporting_date"] == "2026-12-20"
    for url in ("/certifications/" + alpha, "/certifications/training"):
        page = client.get(url).text
        assert "Review this allocation." in page
        assert "Saved associated time exceeds the course’s actual learning time." in page
    assert "Review this allocation." not in client.get("/certifications/" + beta).text


def test_unlinked_or_unchanged_learning_time_and_date_save_without_preview():
    client = dlms.app.test_client()
    linked, *_ = _new_linked()
    action, fields = _form(client.get(f"/certifications/training/{linked}/edit").text)
    result = _post(client, action, fields, field_completed="2026-12-30", duration_hours="20",
                   field_name="Renamed workshop")
    assert result.status_code == 303
    assert _record("certification_training", linked)["data"]["name"] == "Renamed workshop"
    unlinked = _apply("training", dict(name="Unlinked", completed="2026-01-01", hours=2))
    action, fields = _form(client.get(f"/certifications/training/{unlinked}/edit").text)
    assert _post(client, action, fields).status_code == 303


def test_preview_uses_record_revision_and_does_not_silently_lose_new_attachment():
    course, *_ = _new_linked()
    client = dlms.app.test_client()
    action, fields = _form(client.get(f"/certifications/training/{course}/edit").text)
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    output = BytesIO()
    writer.write(output)
    evidence = output.getvalue()

    preview = _post(client, action, fields, certificate=(BytesIO(evidence), "synthetic-certificate.pdf"))
    assert 'Reselect the same replacement certificate' in preview.text
    action, confirm = _form(preview.text)
    before = _snapshot()
    assert _post(client, action, confirm, confirm_training_impact="yes").status_code == 200
    assert _snapshot() == before
    _apply("training", dict(name="Synthetic parallel edit", completed="2026-01-01", hours=1))
    after_parallel = _snapshot()
    stale = _post(client, action, confirm, confirm_training_impact="yes",
                  certificate=(BytesIO(evidence), "synthetic-certificate.pdf"))
    assert stale.status_code == 409
    assert "changed in another tab" in stale.text
    assert _snapshot() == after_parallel

    fresh_action, fresh_fields = _form(client.get(f"/certifications/training/{course}/edit").text)
    fresh = _post(client, fresh_action, fresh_fields, certificate=(BytesIO(evidence), "synthetic-certificate.pdf"))
    fresh_action, fresh_fields = _form(fresh.text)
    saved = _post(client, fresh_action, fresh_fields, confirm_training_impact="yes",
                  certificate=(BytesIO(evidence), "synthetic-certificate.pdf"))
    assert saved.status_code == 303
    ref = _record("certification_training", course)["data"]["certificate"]
    assert client.get("/certifications/attachments/" + ref).data == evidence


def test_linked_in_window_change_previews_reporting_year_without_inventing_conflicts():
    client = dlms.app.test_client()
    course = _apply("training", dict(name="Calendar course", completed="2026-12-30", hours=20))
    first, first_period = _credential("Synthetic calendar one", "CPE", "2027-12-31")
    second, second_period = _credential("Synthetic calendar two", "CPD", "2027-12-31")
    for period in (first_period, second_period):
        _apply("allocation", dict(hours=14, accepted=3, submitted=3, proposed=3),
               training_id=course, cycle_id=period)
    action, fields = _form(client.get(f"/certifications/training/{course}/edit").text)
    before = _snapshot()
    preview = _post(client, action, fields, duration_hours="15")
    assert preview.status_code == 200
    assert preview.text.count("No mismatch detected with the recorded dates and associated time.") == 2
    assert preview.text.count("2026-01-01 through 2026-12-31 → 2027-01-01 through 2027-12-31") == 2
    assert _snapshot() == before
    action, fields = _form(preview.text)
    assert _post(client, action, fields, duration_hours="15", confirm_training_impact="yes").status_code == 303
    assert _snapshot()["certification_allocations"] == before["certification_allocations"]
    for credential in (first, second):
        assert _detail(credential)["progress"]["accepted"] == 3
        assert "Review this allocation." not in client.get("/certifications/" + credential).text
