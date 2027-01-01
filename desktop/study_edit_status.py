"""Read-only proof for a future managed Desktop Local edit request.

There is deliberately no route registration or Local capability in this file.
The caller must hold the native action gate and verify the exact profile epoch.
An outstanding source publication journal makes every edit outcome uncertain.
"""
from __future__ import annotations

import hashlib
import json

from dlms.services import study_sessions as study
from dlms.services.study_question_edit import validate, correct_labels
from dlms.services.question_identity import valid_question_uid, is_generated_question
from dlms.services.generated_practice_lifecycle import quiz_is_transient


def study_edit_status(app, conn, payload, *, publication_pending):
    """Classify the exact receipt; never execute a correction or claim a review."""
    edit_id = payload.get("editId")
    def state(value, **details):
        return {"state": value, "request_id": edit_id, **details}

    # The writer stores its normalized identifier. Recovery must use exactly
    # that same identity, including while publication is unresolved.
    try:
        edit_id = study._learning_identifier(edit_id, "Edit ID")
    except study.LearningPayloadError:
        return state("unknown")
    if publication_pending():
        return state("unknown")
    cur = conn.cursor()
    started_read = not conn.in_transaction
    if started_read:
        conn.execute("BEGIN")
    try:
        study._learning_integer(payload.get("quizId"), "Quiz ID", minimum=1)
        row = cur.execute("SELECT * FROM study_sessions WHERE id=?", (payload.get("sessionId"),)).fetchone()
        if (row is None or row["quiz_id"] != payload.get("quizId")
                or row["purpose"] != "regular"
                or row["generation"] != payload.get("generation")
                or study.generation(cur) != row["generation"]
                or payload.get("assessmentRevision") != row["assessment_revision"]):
            return state("stale")
        manifest = json.loads(row["manifest_json"])
        position = study._learning_integer(payload.get("position"), "Position", minimum=0, maximum=len(manifest)-1)
        sequence = study._learning_integer(payload.get("sequence"), "Saved sequence", minimum=0, maximum=1000000)
        item = manifest[position]
        carrier = payload.get("carrierFingerprint")
        prior_carrier = (manifest[0].get("study_continuation") or {}).get("carrier_fingerprint")
        # Missing carrier (None) must not accidentally match the absent prior
        # carrier before the first correction. Match the writer's exact fence.
        if not isinstance(carrier, str) or carrier not in {
                row["fingerprint"], study.continuation_descriptor(row)[1], prior_carrier}:
            return state("stale")
        request_hash = hashlib.sha256(study.encode([
            position, payload.get("questionUid"), payload.get("expectedRevision"),
            sequence, carrier, payload.get("correction"),
        ]).encode()).hexdigest()
        receipt = item.get("study_edit")
        matches = [i for i, question in enumerate(manifest)
                   if question.get("study_edit", {}).get("id") == edit_id]
        if matches and (matches != [position] or receipt["request"] != request_hash):
            return state("stale")
        question = cur.execute("SELECT * FROM questions WHERE id=? AND quiz_id=?", (item["id"], row["quiz_id"])).fetchone()
        quiz = cur.execute("SELECT * FROM quizzes WHERE id=?", (row["quiz_id"],)).fetchone()
        if (question is None or quiz is None or quiz_is_transient(quiz)
                or is_generated_question(dict(quiz) | dict(question))
                or not valid_question_uid(question["question_uid"])
                or question["question_uid"] != payload.get("questionUid")
                or question["source_question_uid"]
                or question["canonical_question_uid"] != question["question_uid"]):
            return state("stale")

        # An exact accepted receipt can be read even after owner takeover, but
        # it cannot certify a continuation whose source publication is no
        # longer verifiable. Keep the native evidence when anything is unclear.
        revision, fingerprint = study.continuation_descriptor(row)
        if revision != study.assessment_revision(cur, row["quiz_id"]):
            return state("unknown" if matches else "stale")
        try:
            questions = study.artifact(cur, row["quiz_id"], fingerprint,
                                       registry=app.load_registry(), data_folder=app.DATA_FOLDER,
                                       artifact_names=app._quiz_artifact_names)
        except study.LearningPayloadError:
            return state("unknown" if matches else "stale")
        if matches:
            response = receipt.get("response")
            if (not isinstance(response, dict) or response.get("ok") is not True
                    or response.get("saved") is not True or response.get("position") != position
                    or not isinstance(receipt.get("question"), dict)):
                return state("unknown")
            # Never return a stale carrier or manufacture a new evidence revision.
            if publication_pending():
                return state("unknown")
            return state("committed", result=response, continuation_revision=revision,
                         continuation_fingerprint=fingerprint,
                         assessment_revision=row["assessment_revision"],
                         owner_current=(row["owner"] == payload.get("owner")),
                         review_completed=bool(row["completed_at"]))

        # An absent receipt authorizes at most an exact retry with its original
        # owner. A changed owner, sequence, card or source remains stale.
        if (row["owner"] != payload.get("owner") or row["completed_at"]
                or row["position"] != position or receipt or not item.get("study_editable_source")
                or study.question_revision(cur, item["id"]) != payload.get("expectedRevision")):
            return state("stale")
        study.owned(cur, payload)
        public = study.public_session(cur, row)
        if (sequence != public["sequence"] or not public["sequence_complete"]
                or public["answers"].get(str(position), {}).get("was_correct") is None):
            return state("stale")
        live = questions[position]
        if (live.get("type", "choice") != "choice" or json.loads(question["media_json"] or "{}")
                or live.get("question") != question["question_text"]
                or (live.get("explanation") or "") != (question["explanation"] or "")):
            return state("stale")
        choices = [{"label": c["label"], "text": c["text"]} for c in live["choices"]]
        if not 2 <= len(choices) <= 26:
            return state("stale")
        stored = cur.execute(
            "SELECT id,label,text,is_correct,choice_order FROM choices WHERE question_id=? ORDER BY choice_order,label,id",
            (item["id"],),
        ).fetchall()
        correct = correct_labels(live)
        # A matching artifact hash alone does not prove its displayed card
        # matches the DB source. Mirror the writer's exact side-effect-free gate.
        if (choices != [{"label": c["label"], "text": c["text"]} for c in stored]
                or correct != [c["label"] for c in stored if c["is_correct"]]):
            return state("stale")
        # The exact active source/owner has been checked. These are ordinary
        # proposal mistakes, not stale or uncertain recovery outcomes.
        try:
            fixed = validate(payload.get("correction"), choices)
        except ValueError as exc:
            return state("invalid", detail=str(exc))
        original = {"question": live["question"], "choices": choices,
                    "correct": correct, "explanation": live.get("explanation") or ""}
        if fixed == original:
            return state("invalid", detail="Change the question, choices, answer key, or explanation before saving.")
        if (len(fixed["correct"]) > 1) != (len(original["correct"]) > 1):
            return state("invalid", detail="Keep the current single-answer or multi-answer question type.")
        return state("unknown" if publication_pending() else "absent")
    except (study.LearningPayloadError, ValueError, TypeError, KeyError, IndexError):
        return state("unknown")
    finally:
        if started_read:
            conn.rollback()  # read-only status owns only its snapshot
