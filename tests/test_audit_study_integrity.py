"""Regression coverage for explicit source edits and immutable Exam receipts."""
import string
from contextlib import closing

from tests import test_dlms039_042_regressions as edit_baseline
from tests.test_dlms039_042_regressions import csrf_token
from tests import test_study_question_edit as study_baseline
from tests.test_study_sessions import dlms
from tests.test_exam_workspace import generation, snapshot
from dlms.services.anki import _current_missed_choice
from dlms.services.quiz_readiness import quiz_readiness


def test_standalone_add_choices_caps_labels():
    case = edit_baseline.Dlms039To042RegressionTests()
    case.setUp()
    question = {"number": 1, "question": "Synthetic choice boundary",
                "choices": [{"label": label, "text": f"Choice {label}", "is_correct": label == "A"}
                            for label in string.ascii_uppercase[:25]]}
    quiz = case._quiz("choice-boundary", question)
    qid = case._question_id(quiz)
    client = dlms.app.test_client()
    for _ in range(2):
        response = client.post(f"/add_choices/{quiz}/{qid}", data={"choice_count": "5"},
                               headers={"X-CSRFToken": csrf_token(client)})
        assert response.status_code == 302
    with closing(dlms.get_db()) as db:
        assert {row[0] for row in db.execute("SELECT label FROM choices WHERE question_id=?", (qid,))} == set(string.ascii_uppercase)
        assert quiz_readiness(db.cursor(), quiz)["ready"]


def test_legacy_study_edit_and_current_anki_miss():
    case = study_baseline.StudyQuestionEditTests()
    publish = case.publish

    def publish_legacy(*args, **kwargs):
        quiz, html = publish(*args, **kwargs)
        with closing(dlms.get_db()) as db, db:
            db.execute("UPDATE questions SET correct_letters='A' WHERE quiz_id=?", (quiz,))
        return quiz, html

    case.publish = publish_legacy
    case.setUp()
    try:
        assert case.save(case.payload(1)).status_code == 200
        before = case.facts()
        q = case.edit().json["question"]
        response = case.edit(editId="legacy-key", questionUid=q["uid"], expectedRevision=q["revision"],
                             correction=dict(question=q["question"], choices=q["choices"],
                                             correct=["C"], explanation=q["explanation"]))
        assert response.status_code == 200, response.json
        assert case.facts()["answers"] == before["answers"]
        assert case.facts()["observations"] == before["observations"]
        payload = dict(quizId=case.quiz_id, fingerprint=case.fingerprint(case.quiz_id),
                       workspaceGeneration=generation(case), attemptId="legacy-miss",
                       mode="Exam", score=0, total=1, percent=0,
                       startedAt="2026-12-30T12:00:00+00:00", completedAt="2026-12-30T12:01:00+00:00",
                       responseDetails=[dict(attemptQuestionNumber=1, questionType="choice", wasCorrect=False, selected=["A"])],
                       missedDetails=[dict(attemptQuestionNumber=1, questionType="choice", selectedLetters=["A"], correctLetters=["C"])])
        response = case.client.post("/record_attempt", json=payload, headers=case.headers)
        assert response.status_code == 200, response.json
        history = snapshot()
        cards = dlms.build_anki_rows_for_missed(case.quiz_id)
        assert len(cards) == 1 and cards.skipped_misses == 0
        assert snapshot() == history
    finally:
        case.doCleanups()


def test_regular_edit_clears_only_consistent_legacy_key():
    case = study_baseline.StudyQuestionEditTests()
    case.setUp()
    try:
        with closing(dlms.get_db()) as db, db:
            qid = db.execute("SELECT id FROM questions WHERE quiz_id=?", (case.quiz_id,)).fetchone()[0]
            db.execute("UPDATE questions SET correct_letters='A' WHERE id=?", (qid,))
            choices = {row[0]: row[1] for row in db.execute("SELECT id,text FROM choices WHERE question_id=?", (qid,))}
            new_id = db.execute("SELECT id FROM choices WHERE question_id=? AND label='C'", (qid,)).fetchone()[0]
            assert _current_missed_choice(db.cursor(), case.quiz_id, qid) is not None
        form = {f"question_{qid}": "Synthetic corrected source", f"correct_{new_id}": "on"}
        form.update({f"choice_{cid}": text for cid, text in choices.items()})
        response = case.client.post(f"/edit_quiz/{case.quiz_id}", data=form, headers=case.headers)
        assert response.status_code == 302
        with closing(dlms.get_db()) as db:
            assert db.execute("SELECT correct_letters FROM questions WHERE id=?", (qid,)).fetchone()[0] is None
            assert _current_missed_choice(db.cursor(), case.quiz_id, qid) is not None
    finally:
        case.doCleanups()


def test_exact_saved_exam_retry_survives_reorder():
    case = study_baseline.StudyQuestionEditTests()
    case.setUp()
    try:
        case.quiz_id, _ = case.publish(questions=[case.choice(), case.choice() | {"number": 2, "question": "Another choice"}], kind=None)
        payload = dict(quizId=case.quiz_id, fingerprint=case.fingerprint(case.quiz_id),
                       workspaceGeneration=generation(case), attemptId="reordered-exam", mode="Exam",
                       score=2,total=2,percent=100,
                       responseDetails=[dict(attemptQuestionNumber=i, questionType="choice", wasCorrect=True, selected=["A"]) for i in (1,2)])
        def post(data):
            return case.client.post("/record_attempt", json=data, headers=case.headers)
        assert post(payload).status_code == 200
        before = snapshot()
        with closing(dlms.get_db()) as db, db:
            db.execute("UPDATE questions SET question_number=3-question_number WHERE quiz_id=?", (case.quiz_id,))
        assert dlms.rebuild_quiz_json_from_db(case.quiz_id)
        retry = post(payload)
        assert retry.status_code == 200 and retry.json["already_recorded"]
        assert snapshot() == before
        assert post(payload | {"score": 1}).status_code == 400
        assert snapshot() == before
        # A matching receipt with missing evidence must still fail after reorder.
        with closing(dlms.get_db()) as db, db:
            db.execute("""DELETE FROM learning_events WHERE id=(SELECT MIN(id)
                FROM learning_events WHERE attempt_id=? AND event_type='exam_answer')""",
                (payload["attemptId"],))
        incomplete = snapshot()
        assert post(payload).status_code == 400
        assert snapshot() == incomplete
    finally:
        case.doCleanups()


def test_legacy_key_update_does_not_guess_or_change_unedited_metadata():
    from dlms.services.legacy_choice_metadata import edited_legacy_metadata
    row = dict(question_type="choice", question_text="Proof", media_json="{}", source_question_uid=None,
               generation_kind="source", correct_letters="A", correct_text="One")
    old = [dict(label="A", text="One", is_correct=1), dict(label="B", text="Two", is_correct=0)]
    revised = [dict(label="A", text="One", is_correct=0), dict(label="B", text="Two", is_correct=1)]
    assert edited_legacy_metadata(row, old, old) == {}
    assert edited_legacy_metadata(row | {"correct_letters": "B"}, old, revised) == {}
    assert edited_legacy_metadata(row | {"is_generated_copy": 1}, old, revised) == {}
    assert edited_legacy_metadata(row | {"media_json": '{"image_url":"test"}'}, old, revised) == {}
    assert edited_legacy_metadata(row, old, revised) == {"correct_letters": None, "correct_text": None}
