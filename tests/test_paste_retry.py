"""Rejected pasted imports keep only bounded, in-response editable draft state."""

from contextlib import closing
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path

import pytest

from tests.test_backup_consistency import dlms, profile


class PasteForm(HTMLParser):
    def __init__(self, html, path):
        super().__init__()
        self.path = path
        self.fields = {}
        self.active = False
        self.area = None
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "form":
            self.active = attrs.get("action") == self.path
        if self.active and attrs.get("name"):
            if tag == "textarea":
                self.area = attrs["name"]
                self.fields[self.area] = ""
            if tag == "input" and (attrs.get("type") != "checkbox" or "checked" in attrs):
                self.fields[attrs["name"]] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.active = False
        if tag == "textarea" and self.area is not None:
            # HTML's textarea parser ignores the first literal newline.
            self.fields[self.area] = self.fields[self.area].removeprefix("\n")
            self.area = None

    def handle_data(self, data):
        if self.area is not None:
            self.fields[self.area] += data


TEXT = """
Remove this line
1. Which tool measures rain?
A. Rain gauge
B. Compass
Correct Answer: A
2. Select the two colors.
A. Blue
B. Green
C. Desk
Correct Answers: A, B
Suggested Answer: C
"""


def inventory():
    with closing(dlms.get_db()) as conn:
        return tuple(tuple(row) for row in conn.execute("SELECT id,title FROM quizzes ORDER BY id"))


def no_paste_artifacts():
    assert not (Path(dlms.UPLOAD_FOLDER) / "pasted.txt").exists()
    assert not list(Path(dlms.DATA_FOLDER).glob("parse_log_*.txt"))


@pytest.mark.parametrize("use_preview", [True, False])
def test_rejected_paste_can_be_corrected_without_saving_any_draft(profile, use_preview, monkeypatch):
    config = dlms.load_portal_config()
    monkeypatch.setattr(dlms, "load_portal_config", lambda: {**config, "enable_regex_replace": True})
    client = profile.client
    before = inventory()
    args = {"quiz_title": 'Synthetic <Café> & "retry"', "exam_minutes": "37", "quiz_text": TEXT,
            "strip_text": "Remove this line", "replace_rules": "Desk => Table", "preset_pdf_spacing": "1"}

    def post(path, data):
        return client.post(path, data=data, headers=profile.headers)

    def preview(data):
        response = post("/preview_paste", data)
        assert response.status_code == 200
        return PasteForm(response.text, "/process_paste").fields

    sent = preview(args) if use_preview else args
    failure = post("/process_paste", sent)
    assert failure.status_code == 400 and failure.headers.get("Cache-Control") == "no-store"
    assert "No quiz was saved." in failure.text and "Conflicting answer keys" in failure.text
    assert 'tabindex="-1" autofocus' in failure.text and 'aria-describedby="pasteRetryDetails"' in failure.text
    assert not failure.location and "Download Parse Log" not in failure.text
    assert inventory() == before
    no_paste_artifacts()
    form = PasteForm(failure.text, "/preview_paste").fields
    for name, value in args.items():
        assert form[name] == value, name

    second = post("/process_paste", preview(form))
    assert second.status_code == 400 and inventory() == before
    form = PasteForm(second.text, "/preview_paste").fields
    form["quiz_text"] = form["quiz_text"].replace("Suggested Answer: C", "Suggested Answer: A, B")
    saved = post("/process_paste", preview(form))
    assert saved.status_code == 302 and saved.location == "/library"
    after = inventory()
    assert len(after) == len(before)+1 and after[-1][1] == args["quiz_title"]
    entry = next(x for x in dlms.load_registry() if x["id"] == after[-1][0])
    assert entry["exam_minutes"] == 37
    questions = json.loads((Path(dlms.DATA_FOLDER) / Path(entry["html"]).with_suffix(".json").name).read_text())
    assert [q["correct"] for q in questions] == [["A"], ["A", "B"]]
    no_paste_artifacts()


@pytest.mark.parametrize("mode", ["paste", "preview-paste", "upload"])
@pytest.mark.parametrize("ambiguous", ["Bad", "bad"])
def test_ambiguous_compact_answer_key_is_never_published(profile, mode, ambiguous):
    client = profile.client
    before = inventory()
    registry_before = dlms.load_registry()
    # One valid question before the ambiguous one proves the entire import
    # is refused rather than silently storing a partial quiz.
    source = ("1. Pick one.\nA. First\nB. Second\nCorrect Answer: b\n"
              "2. Synthetic question?\nA. First\nB. Second\nC. Third\nD. Fourth\n"
              f"Correct Answer: {ambiguous}")
    title = "Synthetic answer-key retry"

    def submit(text):
        data = {"quiz_title": title, "quiz_text": text, "exam_minutes": "37"}
        if mode == "preview-paste":
            preview = client.post("/preview_paste", data=data, headers=profile.headers)
            assert preview.status_code == 200
            data = PasteForm(preview.text, "/process_paste").fields
        if mode == "upload":
            return client.post("/process", data={"quiz_title": title,
                "file": (BytesIO(text.encode()), "synthetic.txt")}, headers=profile.headers)
        return client.post("/process_paste", data=data, headers=profile.headers)

    rejected = submit(source)
    assert rejected.status_code == 400
    assert "Ambiguous compact answer key" in rejected.text
    assert "A, C" in rejected.text
    assert inventory() == before
    assert dlms.load_registry() == registry_before
    if mode != "upload":
        assert rejected.headers.get("Cache-Control") == "no-store"
        assert "No quiz was saved." in rejected.text
        no_paste_artifacts()

    # Explicit uppercase compact and comma-delimited keys are accepted on
    # the same route, with the user's corrected key preserved exactly.
    for corrected, expected in (("AC", ["A", "C"]), ("b, a, d", ["B", "A", "D"])):
        accepted = submit(source.replace(f"Correct Answer: {ambiguous}", "Correct Answer: " + corrected))
        assert accepted.status_code == 302 and accepted.location == "/library"
        newest = inventory()[-1][0]
        entry = next(x for x in dlms.load_registry() if x["id"] == newest)
        questions = json.loads((Path(dlms.DATA_FOLDER) / Path(entry["html"]).with_suffix(".json").name).read_text())
        assert [q["correct"] for q in questions] == [["B"], expected]
        with closing(dlms.get_db()) as conn:
            saved = [row[0] for row in conn.execute(
                "SELECT c.label FROM choices c JOIN questions q ON q.id=c.question_id "
                "WHERE q.quiz_id=? AND q.question_number=2 AND c.is_correct=1",
                (newest,))]
        assert set(saved) == set(expected)


def test_oversize_recovery_does_not_echo_input_and_upload_keeps_diagnostics(profile, monkeypatch):
    from dlms.routes.quiz import authoring

    monkeypatch.setattr(authoring, "PASTE_TEXT_MAX_BYTES", 32)
    client = profile.client
    before = inventory()
    oversized = client.post("/process_paste", data={"quiz_text": "too-long! " * 10}, headers=profile.headers)
    assert oversized.status_code == 413 and "too-long!" not in oversized.text
    assert inventory() == before
    no_paste_artifacts()
    uploaded = client.post("/process", data={"file": (BytesIO(TEXT.encode()), "synthetic.txt")}, headers=profile.headers)
    assert uploaded.status_code == 400 and "Download Parse Log" in uploaded.text
    assert inventory() == before


def test_paste_finalization_respects_preview_boundary_and_accepts_valid_upload(profile, monkeypatch, tmp_path):
    from PIL import Image

    logos = tmp_path / "logos"
    previews = logos / "_temp"
    previews.mkdir(parents=True)
    monkeypatch.setattr(dlms, "LOGO_FOLDER", str(logos))
    monkeypatch.setattr(dlms, "LOGO_TEMP_FOLDER", str(previews))
    unrelated = tmp_path / "unrelated.png"
    sibling = logos / "temp_222.png"
    candidate = previews / "temp_123.png"
    for image in (unrelated, sibling, candidate):
        Image.new("RGB", (2, 2)).save(image)
    expected = {image: image.read_bytes() for image in (unrelated, sibling, candidate)}
    (previews / "temp_333.png").mkdir()
    bad_names = [str(unrelated), "../temp_222.png", "temp_333.png", "temp_999.png",
                 "temp_123.PNG", "temp_123.png/."]
    link = previews / "temp_444.png"
    link_created = False
    try:
        link.symlink_to(unrelated)
    except (OSError, NotImplementedError):
        pass  # Some Windows test hosts lack symlink privileges.
    else:
        link_created = True
        bad_names.append(link.name)

    args = {"quiz_title": "Synthetic logo test", "exam_minutes": "15",
            "quiz_text": "1. Pick one\nA. One\nB. Two\nCorrect Answer: A"}

    def post(extra):
        response = profile.client.post("/process_paste", data={**args, **extra}, headers=profile.headers)
        assert response.status_code == 302 and response.location == "/library"

    for name in bad_names:
        post({"temp_logo_name": name})
        assert all(image.read_bytes() == original for image, original in expected.items())
        assert not list(logos.glob("logo_*"))
    if link_created:
        assert link.is_symlink()

    post({"temp_logo_name": candidate.name})
    assert not candidate.exists() and len(list(logos.glob("logo_*"))) == 1
    assert unrelated.read_bytes() == expected[unrelated]
    assert sibling.read_bytes() == expected[sibling]
    direct = BytesIO()
    Image.new("RGB", (2, 2)).save(direct, format="PNG")
    direct.seek(0)
    post({"quiz_logo": (direct, "direct.png")})
    assert len(list(logos.glob("logo_*"))) == 2
