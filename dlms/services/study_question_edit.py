"""Publish a correction without rewriting what this saved Study review saw."""

import hashlib
import json
from pathlib import Path

from . import study_sessions as study
from .generated_practice_lifecycle import quiz_is_transient
from .question_identity import is_generated_question, valid_question_uid
from .legacy_choice_metadata import clear_edited_legacy_metadata


def edit(conn, data, *, publish, **artifact_options):
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.cursor()
    session = study.owned(cur, data)
    manifest = json.loads(session["manifest_json"])
    position = study._learning_integer(data.get("position"), "Position", minimum=0, maximum=len(manifest) - 1)
    item = manifest[position]
    live_fingerprint = study.continuation_descriptor(session)[1]
    questions = study.artifact(cur, session["quiz_id"], live_fingerprint, **artifact_options)
    carrier = data.get("carrierFingerprint")
    # A browser can still hold the earlier acknowledged carrier after its
    # own edit. Keep only that exact carrier, not an arbitrary revision list.
    prior_carrier = (manifest[0].get("study_continuation") or {}).get("carrier_fingerprint")
    if not isinstance(carrier, str) or carrier not in {session["fingerprint"], live_fingerprint, prior_carrier}:
        raise study.StudyConflict("This browser checkpoint no longer belongs to the current review.")
    prior = item.get("study_edit")
    edit_id = data.get("editId")
    if edit_id is not None:
        edit_id = study._learning_identifier(edit_id, "Edit ID")
        # The accepted request and response are stored with the original row,
        # so a lost acknowledgement can never perform the mutation again.
        request_identity = hashlib.sha256(study.encode([
            position, data.get("questionUid"), data.get("expectedRevision"),
            data.get("sequence"), carrier, data.get("correction"),
        ]).encode()).hexdigest()
        for row in manifest:
            saved = row.get("study_edit")
            if saved and saved["id"] == edit_id:
                if row["id"] != item["id"] or saved["request"] != request_identity:
                    raise study.StudyConflict("This edit ID identifies a different correction.")
                return saved["response"]
    if session["completed_at"] or session["purpose"] != "regular" or prior or not item.get("study_editable_source"):
        raise study.StudyConflict("Only an active, original Study question can be edited once per review.")
    if data.get("position") != session["position"]:
        raise study.StudyConflict("The saved Study position changed. Return to the current question.")
    public = study.public_session(cur, session)
    sequence = study._learning_integer(data.get("sequence"), "Saved sequence", minimum=0, maximum=1000000)
    if sequence != public["sequence"] or not public["sequence_complete"]:
        raise study.StudyConflict("Wait for all Study responses to save before editing.")
    if public["answers"].get(str(position), {}).get("was_correct") is None:
        raise study.StudyConflict("Save an answer before editing this question.")

    quiz_id = session["quiz_id"]
    quiz = cur.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
    question = questions[position]
    record = cur.execute("SELECT * FROM questions WHERE id=? AND quiz_id=?", (item["id"], quiz_id)).fetchone()
    if (not record or quiz_is_transient(quiz) or is_generated_question(dict(quiz) | dict(record))
            or not valid_question_uid(record["question_uid"])
            or record["canonical_question_uid"] != record["question_uid"] or record["source_question_uid"]
            or question.get("type","choice") != "choice" or json.loads(record["media_json"] or "{}")
            or question.get("question") != record["question_text"]
            or (question.get("explanation") or "") != (record["explanation"] or "")):
        raise study.StudyConflict("This question cannot be traced safely to its editable text source.")
    choices = [{"label": row["label"], "text": row["text"]} for row in question["choices"]]
    # A legal one-choice quiz can be studied or examined but the current
    # inline editor deliberately supports only 2–26 unchanged choices.
    if not 2 <= len(choices) <= 26:
        raise study.StudyConflict("In-place editing requires 2–26 choices. Use the regular editor for this question.")
    choice_sql = "SELECT id,label,text,is_correct,choice_order FROM choices WHERE question_id=? ORDER BY choice_order,label,id"
    live = cur.execute(choice_sql,
                       (item["id"],)).fetchall()
    correct = correct_labels(question)
    if (choices != [{"label": row["label"], "text": row["text"]} for row in live]
            or correct != [row["label"] for row in live if row["is_correct"]]):
        raise study.StudyConflict("The displayed question does not match its current source.")
    uid = record["question_uid"]
    revision = study.question_revision(cur, item["id"])
    if edit_id is None:
        return {"ok": True, "question": {
            "uid": uid, "revision": revision, "question": question["question"],
            "choices": choices, "correct": correct, "explanation": question.get("explanation") or "",
        }}
    if (data.get("questionUid"), data.get("expectedRevision")) != (uid, revision):
        raise study.StudyConflict("This edit was opened against an older question. Reopen the editor.")

    fixed = validate(data.get("correction"), choices)
    if fixed == {"question": question["question"], "choices": choices, "correct": correct,
                 "explanation": question.get("explanation") or ""}:
        raise ValueError("Change the question, choices, answer key, or explanation before saving.")
    if (len(fixed["correct"]) > 1) != (len(correct) > 1):
        raise ValueError("Keep the current single-answer or multi-answer question type.")
    # Capture the original DB proof before touching the source or receipt.
    from .study_edit_recovery import database_proof
    operation = {"quiz_id": quiz_id, "session_id": session["id"], "position": position,
                 "question_id": item["id"], "uid": uid, "edit_id": edit_id,
                 "request_hash": request_identity,
                 "old_db": database_proof(cur, quiz_id, session["id"])}
    # Label order is unchanged; only text and correctness may change.
    cur.execute("UPDATE questions SET question_text=?, explanation=? WHERE id=? AND quiz_id=?",
                (fixed["question"], fixed["explanation"], item["id"], quiz_id))
    for original, choice in zip(live, fixed["choices"], strict=True):
        cur.execute("UPDATE choices SET text=?, is_correct=? WHERE question_id=? AND id=? AND label=?",
                    (choice["text"], int(choice["label"] in fixed["correct"]), item["id"], original["id"], choice["label"]))
        if cur.rowcount != 1:
            raise study.StudyConflict("The source choice identity changed. No edit was saved.")
    wanted = [dict(row) | {"text": value["text"], "is_correct": int(value["label"] in fixed["correct"])}
              for row, value in zip(live, fixed["choices"], strict=True)]
    metadata = clear_edited_legacy_metadata(cur, item["id"], dict(record) | dict(quiz), live, wanted)
    stored = dict(cur.execute("SELECT * FROM questions WHERE id=?", (item["id"],)).fetchone())
    if stored != (dict(record) | {"question_text": fixed["question"], "explanation": fixed["explanation"]} | metadata):
        raise study.StudyConflict("The saved question does not match the reviewed correction.")
    stored_choices = cur.execute(choice_sql, (item["id"],)).fetchall()
    if [dict(row) for row in stored_choices] != wanted or cur.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone() != quiz:
        raise study.StudyConflict("The correction changed source identity or quiz settings. No edit was saved.")
    from .quiz_readiness import require_ready
    require_ready(cur, quiz_id)
    response = {"ok": True, "saved": True, "position": position}
    def bind(staged_path, entry):
        # The full editor can normalize unrelated legacy representation.
        # Publish only this row against the already verified live artifact;
        # preserving every neighbor exactly lets the old review stay honest.
        from .generated_practice_lifecycle import quiz_artifact_fingerprint
        path = Path(staged_path)
        live_entry = next(row for row in artifact_options["registry"] if row.get("id") == quiz_id)
        if entry != live_entry:
            raise study.StudyConflict("The quiz settings changed while opening the editor. No edit was saved.")
        rebuilt = json.loads(path.read_text(encoding="utf-8"))
        if (len(rebuilt) != len(questions) or rebuilt[position].get("number") != question.get("number")
                or correct_labels(rebuilt[position]) != fixed["correct"]
                or rebuilt[position].get("question") != fixed["question"]
                or rebuilt[position].get("type", "choice") != "choice"):
            raise study.StudyConflict("The generated source question does not match the correction.")
        verified_choices = [{"label": c["label"], "text": c["text"]} for c in rebuilt[position]["choices"]]
        if verified_choices != fixed["choices"] or (rebuilt[position].get("explanation") or "") != fixed["explanation"]:
            raise study.StudyConflict("The generated choices do not match the correction.")
        result = list(questions)
        result[position] = question | {
            "question": fixed["question"], "explanation": fixed["explanation"],
            "choices": [old | update | {"is_correct": update["label"] in fixed["correct"]}
                        for old, update in zip(question["choices"], fixed["choices"], strict=True)],
            "correct": fixed["correct"],
        }
        path.write_text(study.encode(result) + "\n", encoding="utf-8")
        if json.loads(path.read_text(encoding="utf-8")) != result:
            raise RuntimeError("Staged Study correction did not round-trip.")
        manifest[0]["study_continuation"] = {
            "revision": study.assessment_revision(cur, quiz_id),
            "carrier_fingerprint": carrier,
            "fingerprint": quiz_artifact_fingerprint(
                entry, quiz_id, data_folder=path.parent, quiz_artifact_names=artifact_options["artifact_names"]),
        }
        item["study_edit"] = {"id": edit_id, "request": request_identity,
                              "question": question, "response": response}
        cur.execute("UPDATE study_sessions SET manifest_json=? WHERE id=?", (study.encode(manifest), session["id"]))
    publish(conn, quiz_id, bind, operation)
    return response


def correct_labels(question):
    # Older authored quiz artifacts store choice flags rather than a separate key.
    explicit = question.get("correct")
    flagged = [choice["label"] for choice in question["choices"] if choice.get("is_correct")]
    if explicit is not None and flagged and explicit != flagged:
        raise study.StudyConflict("The displayed answer key is internally inconsistent.")
    return explicit if explicit is not None else flagged


def validate(correction, choices):
    """Retain existing choice identities and reject blank, oversized or unknown values."""
    if not isinstance(correction, dict) or set(correction) != {"question", "choices", "correct", "explanation"}:
        raise ValueError("Provide the question, existing choices, answer key, and explanation.")
    def text(value, limit, required):
        if not isinstance(value, str) or len(value) > limit or "\x00" in value or (required and not value.strip()):
            raise ValueError("Enter nonblank question and choice text within the editor limits.")
        return value.strip()
    values = correction["choices"]
    if not isinstance(values, list) or len(values) != len(choices) or not 2 <= len(values) <= 26:
        raise ValueError("Keep the existing set of choices.")
    rows = []
    for old, submitted in zip(choices, values):
        if not isinstance(submitted, dict) or set(submitted) != {"label", "text"} or old["label"] != submitted["label"]:
            raise ValueError("Choice identities must stay in their original order.")
        rows.append({"label": old["label"], "text": text(submitted["text"], 10000, True)})
    labels = [row["label"] for row in rows]
    keys = correction["correct"]
    if (not isinstance(keys, list) or not keys or not all(isinstance(key, str) and key in labels for key in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Select at least one existing correct answer.")
    return {"question": text(correction["question"], 10000, True), "choices": rows,
            "correct": [label for label in labels if label in keys],
            "explanation": text(correction["explanation"], 20000, False)}
