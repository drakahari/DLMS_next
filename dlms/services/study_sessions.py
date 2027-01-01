"""Ordered factual Study sessions and their resettable learning projection."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .attempts import LearningPayloadError, _learning_identifier, _learning_integer, _validate_question_response
from .generated_practice_lifecycle import _verify_artifact, quiz_artifact_fingerprint, quiz_is_transient
from .question_identity import is_generated_question, is_generated_quiz, valid_question_uid


class StudyConflict(LearningPayloadError):
    """A page, queue, or tab no longer owns the current assessment."""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def assessment_revision(cur, quiz_id):
    """Exclude presentation/context fields; never infer identity from text."""
    questions = cur.execute("SELECT * FROM questions WHERE quiz_id = ? ORDER BY question_number, id", (quiz_id,)).fetchall()
    identity_metadata = {"question_uid", "canonical_question_uid", "source_question_uid", "is_generated_copy"}
    content = [{**{key: row[key] for key in row.keys() if key not in identity_metadata}, "choices": [], "pairs": []} for row in questions]
    by_id = {row["id"]: row for row in content}
    for row in cur.execute("SELECT c.question_id, c.label, c.text, c.is_correct FROM choices c JOIN questions q ON q.id=c.question_id WHERE q.quiz_id=? ORDER BY c.question_id, c.choice_order, c.label, c.id", (quiz_id,)):
        by_id[row[0]]["choices"].append(tuple(row)[1:])
    for row in cur.execute("SELECT p.question_id, p.pair_order, p.left_text, p.right_text FROM matching_pairs p JOIN questions q ON q.id=p.question_id WHERE q.quiz_id=? ORDER BY p.question_id, p.pair_order, p.id", (quiz_id,)):
        by_id[row[0]]["pairs"].append(tuple(row)[1:])
    return hashlib.sha256(encode(content).encode()).hexdigest()


def generation(cur):
    return cur.execute("SELECT generation FROM study_state WHERE id = 1").fetchone()[0]


def question_revision(cur, question_id, *, ignore_copy_provenance=False):
    row = cur.execute("SELECT question_text, question_type, matching_round_size, matching_direction, explanation, media_json, correct_letters, correct_text FROM questions WHERE id = ?", (question_id,)).fetchone()
    if row is None:
        return None
    # Keep the stored revision byte-for-byte compatible. Only when comparing
    # a generated copy to its source can the mix's origin and number differ.
    if ignore_copy_provenance:
        try:
            media = json.loads(row["media_json"] or "{}")
            if not isinstance(media, dict):
                return None
            media.pop("composition_sources", None)
            media.pop("source_number", None)
            row = tuple(encode(media) if key == "media_json" else row[key] for key in row.keys())
        except (TypeError, ValueError):
            return None
    content = {"question": tuple(row), "choices": [tuple(r) for r in cur.execute("SELECT label, text, is_correct FROM choices WHERE question_id = ? ORDER BY choice_order, label, id", (question_id,))],
               "pairs": [tuple(r) for r in cur.execute("SELECT pair_order, left_text, right_text FROM matching_pairs WHERE question_id = ? ORDER BY pair_order, id", (question_id,))]}
    return hashlib.sha256(encode(content).encode()).hexdigest()


def verified_copy_revision(cur, question_id, source_id, *, cache=None, allow_media=False):
    """Return the normalized revision only for a unique explicit original/copy pair.

    Provenance fields are not grading or displayed media. All other question
    content, answer choices, matching pairs and media metadata remain exact.
    """
    key = (question_id, source_id, allow_media)
    if cache is not None and key in cache:
        return cache[key]
    result = None
    if type(question_id) is int and type(source_id) is int and question_id != source_id:
        def row(qid):
            return cur.execute("""SELECT q.*,z.generation_kind,z.source_file,z.title AS quiz_title
                FROM questions q JOIN quizzes z ON z.id=q.quiz_id WHERE q.id=?""", (qid,)).fetchone()
        copied, source = row(question_id), row(source_id)
        if (copied and source and copied["is_generated_copy"] and not is_generated_question(source)
                and valid_question_uid(source["question_uid"])
                and copied["source_question_uid"] == copied["canonical_question_uid"] == source["question_uid"] == source["canonical_question_uid"]
                and valid_question_uid(copied["question_uid"])
                and copied["question_uid"] != source["question_uid"]
                and not source["source_question_uid"]
                and cur.execute("SELECT count(*) FROM questions WHERE question_uid=?", (source["question_uid"],)).fetchone()[0] == 1
                and cur.execute("SELECT count(*) FROM questions WHERE question_uid=?", (copied["question_uid"],)).fetchone()[0] == 1):
            def text_only(item):
                try:
                    media = json.loads(item["media_json"] or "{}")
                    return (isinstance(media, dict) and not set(media) - {"source_number", "composition_sources"}
                            and not str(item["question_text"]).endswith("[Image hotspot]"))
                except (ValueError, TypeError):
                    return False
            if allow_media or (text_only(copied) and text_only(source)):
                copy_revision = question_revision(cur, question_id, ignore_copy_provenance=True)
                source_revision = question_revision(cur, source_id, ignore_copy_provenance=True)
                if copy_revision is not None and copy_revision == source_revision:
                    result = copy_revision
    if cache is not None:
        cache[key] = result
    return result


def verified_recorded_source_revision(cur, question_id, source_id, recorded, *, cache=None):
    # Existing fallback receipts recorded the copy's raw revision. Accept
    # those only when the current copy still has that exact revision and the
    # normalized copy/source proof independently agrees. Never infer by text.
    normalized = verified_copy_revision(cur, question_id, source_id, cache=cache)
    if normalized is not None:
        return recorded in (normalized, question_revision(cur, question_id))
    # Media-backed facts lack an asset-byte snapshot. Preserve the prior strict
    # raw source/copy fallback, never broaden it just because paths match.
    return (verified_copy_revision(cur, question_id, source_id, cache=cache, allow_media=True) is not None
            and recorded is not None
            and recorded == question_revision(cur, question_id) == question_revision(cur, source_id))


def _study_question_evidence(cur, question_id, *, runtime=None):
    """Snapshot supported grading content without changing the resume contract."""
    row = cur.execute("""SELECT q.quiz_id,q.question_uid,q.canonical_question_uid,q.source_question_uid,
        q.is_generated_copy,q.question_text,q.question_type,q.matching_round_size,q.matching_direction,
        q.media_json,q.correct_letters,q.correct_text,z.generation_kind,z.source_file,z.title AS quiz_title
        FROM questions q JOIN quizzes z ON z.id=q.quiz_id WHERE q.id=?""", (question_id,)).fetchone()
    if row is None or not valid_question_uid(row["question_uid"]):
        return None
    generated = is_generated_question(row)
    if not generated and (row["canonical_question_uid"] != row["question_uid"] or row["source_question_uid"]):
        return None
    try:
        media = json.loads(row["media_json"] or "{}")
    except (TypeError, ValueError):
        return None
    qtype = row["question_type"] or "choice"
    # Media-backed and unsupported records have no per-question asset proof.
    # Keep the previous strict proof path instead of guessing their content.
    if (not isinstance(media, dict) or set(media) - {"source_number", "composition_sources"}
            or qtype not in {"choice", "matching"}
            or str(row["question_text"] or "").endswith("[Image hotspot]")):
        return None
    content = {"version": 1, "type": qtype, "prompt": row["question_text"],
               "correct_letters": row["correct_letters"], "correct_text": row["correct_text"]}
    if qtype == "matching":
        content.update(round_size=row["matching_round_size"], direction=row["matching_direction"],
                       pairs=[tuple(pair) for pair in cur.execute("""SELECT left_text,right_text
                           FROM matching_pairs WHERE question_id=? ORDER BY pair_order,id""", (question_id,))])
    else:
        content["choices"] = [tuple(choice) for choice in cur.execute("""SELECT label,text,is_correct
            FROM choices WHERE question_id=? ORDER BY choice_order,label,id""", (question_id,))]
    if runtime is not None:
        # Only stamp an answer if the artifact the learner sees agrees with
        # the database fields that will later be used to verify its evidence.
        if runtime.get("type", "choice") != qtype or runtime.get("question") != content["prompt"]:
            return None
        try:
            if qtype == "matching":
                if ([(pair["left"], pair["right"]) for pair in runtime["pairs"]] != content["pairs"]
                        or runtime.get("round_size") != content["round_size"]
                        or (runtime.get("direction") or "term_to_definition")
                            != (content["direction"] or "term_to_definition")):
                    return None
            else:
                labels = [label for label, _text, correct in content["choices"] if correct]
                if ([(choice["label"], choice["text"]) for choice in runtime["choices"]]
                        != [(label, text) for label, text, _correct in content["choices"]]
                        or runtime.get("correct") != labels):
                    return None
        except (KeyError, TypeError):
            return None
    return {"quiz_id": row["quiz_id"], "uid": row["question_uid"],
            "canonical_uid": row["canonical_question_uid"], "source_uid": row["source_question_uid"],
            "generated": generated,
            "grading": hashlib.sha256(encode(content).encode()).hexdigest()}


def _paired_study_source(question, source):
    return bool(question and source and question["generated"] and not source["generated"]
                and question["source_uid"] == question["canonical_uid"] == source["uid"] == source["canonical_uid"]
                and question["grading"] == source["grading"])


def study_question_evidence_matches(cur, item, *, question_id, quiz_id, cache):
    """True/False for a stored snapshot; None means use the prior exact check."""
    if not isinstance(item, dict) or "question_evidence_v1" not in item:
        return None

    def current(qid):
        if qid not in cache:
            cache[qid] = _study_question_evidence(cur, qid)
        return cache[qid]

    saved = item["question_evidence_v1"]
    live = current(question_id)
    if item.get("id") != question_id or live is None or saved != live or live["quiz_id"] != quiz_id:
        return False
    if live["generated"]:
        source_id = item.get("source_id")
        if type(source_id) is not int or source_id <= 0:
            return False
        source = current(source_id)
        return item.get("source_evidence_v1") == source and _paired_study_source(live, source)
    return not item.get("source_id")


def hotspot_result(selected, target):
    x, y = selected["x"], selected["y"]
    if target.get("type") == "circle":
        return (x - target["x"]) ** 2 + (y - target["y"]) ** 2 <= target["radius"] ** 2
    points = target.get("points", [])
    inside = False
    for index, (xi, yi) in enumerate(points):
        xj, yj = points[index - 1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
    return inside


def artifact(cur, quiz_id, fingerprint, *, registry, data_folder, artifact_names):
    entry = next((entry for entry in registry if entry.get("id") == quiz_id), None)
    if not entry:
        raise StudyConflict("This quiz is unavailable. Return to Quiz Library.")
    try:
        _verify_artifact(entry, quiz_id, fingerprint, data_folder=data_folder, quiz_artifact_names=artifact_names)
        _, name = artifact_names(entry)
        return json.loads((Path(data_folder) / name).read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise StudyConflict("This quiz page changed or is unavailable. Reload and start a new review; saved history is retained.") from exc


def manifest(cur, quiz_id, questions, variants):
    rows = cur.execute("""SELECT id, source_question_uid, is_generated_copy, question_uid,
        canonical_question_uid, media_json FROM questions WHERE quiz_id = ? ORDER BY question_number,id""", (quiz_id,)).fetchall()
    source = cur.execute("SELECT generation_kind,source_file,title FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
    editable_quiz = bool(source and not is_generated_quiz(**dict(source)))
    if len(rows) != len(questions) or not rows:
        raise StudyConflict("The quiz question set changed. Reload before studying.")
    if not isinstance(variants, dict):
        raise LearningPayloadError("Matching variants must be an object")
    result = []
    for index, row in enumerate(rows):
        item = {"id": row["id"], "variant": None, "source_id": None, "source_revision": None}
        if row["is_generated_copy"]:
            source = cur.execute("SELECT id FROM questions WHERE question_uid = ? AND is_generated_copy = 0", (row["source_question_uid"],)).fetchone()
            if source:
                item["source_id"] = source["id"]
                # Preserve the exact legacy receipt shape. Fallback verification
                # can additionally prove provenance-only differences without
                # rewriting historical response payloads.
                item["source_revision"] = question_revision(cur, row["id"])
        question = questions[index]
        if (editable_quiz and question.get("type", "choice") == "choice"
                and 2 <= len(question.get("choices") or []) <= 26
                and not row["is_generated_copy"] and not row["source_question_uid"]
                and valid_question_uid(row["question_uid"]) and row["question_uid"] == row["canonical_question_uid"]
                and not question.get("image_url") and not question.get("target")):
            try:
                if json.loads(row["media_json"] or "{}") == {}:
                    item["study_editable_source"] = True
            except (TypeError, ValueError):
                pass
        if question.get("type", "choice") in {"choice", "matching"} and not (
            question.get("image_url") or question.get("target")
        ):
            evidence = _study_question_evidence(cur, row["id"], runtime=question)
            if evidence is not None:
                item["question_evidence_v1"] = evidence
                if item["source_id"]:
                    source_evidence = _study_question_evidence(cur, item["source_id"])
                    if _paired_study_source(evidence, source_evidence):
                        item["source_evidence_v1"] = source_evidence
        if question.get("type") == "matching":
            variant = variants.get(str(index))
            if not isinstance(variant, dict):
                raise LearningPayloadError("A matching variant is required")
            indexes = variant.get("sourcePairIndexes")
            count = len(question.get("pairs", []))
            configured = question.get("round_size")
            expected = min(configured, count) if type(configured) is int and configured >= 2 else count
            if (not isinstance(indexes, list) or len(indexes) != expected
                    or any(type(i) is not int or not 0 <= i < count for i in indexes)
                    or len(set(indexes)) != len(indexes)
                    or variant.get("direction") not in {"term_to_definition", "definition_to_term"}):
                raise LearningPayloadError("Invalid matching variant")
            order = variant.get("optionOrder")
            if order is not None and (not isinstance(order, list) or sorted(order) != list(range(len(indexes)))):
                raise LearningPayloadError("Invalid matching option order")
            item["variant"] = variant
        result.append(item)
    return result


def inline_question_edit_allowed():
    """The protected Desktop Local backend keeps its native action journal."""
    return not os.environ.get("DLMS_DESKTOP_PROFILE")


# Only the protected native backend sets this process capability. Ordinary
# Local route calls cannot opt into managed editing with request fields.
_desktop_local_edit_enabled = False


def enable_desktop_local_edit_recovery():
    global _desktop_local_edit_enabled
    if not os.environ.get("DLMS_DESKTOP_PROFILE"):
        raise RuntimeError("Local Study editing requires a protected Desktop profile")
    _desktop_local_edit_enabled = True


def study_edit_continuation_allowed():
    return inline_question_edit_allowed() or _desktop_local_edit_enabled


def continuation_descriptor(row):
    """Separate live edit fencing from the original, immutable evidence identity."""
    manifest = json.loads(row["manifest_json"])
    continuation = manifest[0].get("study_continuation") if manifest else None
    if continuation:
        return continuation["revision"], continuation["fingerprint"]
    return row["assessment_revision"], row["fingerprint"]


def public_session(cur, row):
    if row is None:
        return None
    result = dict(row)
    result.pop("owner", None)
    # Evidence snapshots are for server-side projections, not the browser's
    # resume contract. Keep the public manifest shape unchanged.
    private_manifest = json.loads(result.pop("manifest_json"))
    snapshots = {
        str(index): item["study_edit"]["question"] for index, item in enumerate(private_manifest) if "study_edit" in item
    }
    if snapshots:
        result["edited_question_snapshots"] = snapshots
        result["edited_study_carrier_fingerprint"] = private_manifest[0]["study_continuation"]["carrier_fingerprint"]
    editable_positions = [i for i,item in enumerate(private_manifest) if item.get("study_editable_source") and "study_edit" not in item]
    if editable_positions and study_edit_continuation_allowed():
        # Older saved manifests may still flag a one-choice card as editable.
        # Filter the exposed control, not the immutable saved evidence/history.
        supported_ids = {r[0] for r in cur.execute("""SELECT c.question_id FROM choices c
            JOIN questions q ON q.id=c.question_id WHERE q.quiz_id=?
            GROUP BY c.question_id HAVING COUNT(*) BETWEEN 2 AND 26""", (row["quiz_id"],))}
        editable_positions = [i for i in editable_positions if private_manifest[i]["id"] in supported_ids]
        if editable_positions:
            result["editable_question_positions"] = editable_positions
    result["manifest"] = [
        {key: value for key, value in item.items()
         if key not in {"question_evidence_v1", "source_evidence_v1", "study_edit", "study_continuation", "study_editable_source"}}
        for item in private_manifest
    ]
    responses = cur.execute("SELECT * FROM study_responses WHERE session_id = ? ORDER BY sequence", (row["id"],)).fetchall()
    result["sequence"] = max((r["sequence"] for r in responses), default=0)
    result["sequence_complete"] = all(type(r["sequence"]) is int and r["sequence"] == n
                                      for n, r in enumerate(responses, 1))
    result["answers"] = {}
    result["observations"] = {}
    for response in responses:
        payload = json.loads(response["payload_json"])
        key = str(response["ordinal"] - 1)
        observation = result["observations"].setdefault(key, {"first": None, "latest": None, "actions": []})
        if response["kind"] == "response":
            grade = response["was_correct"]
            if grade is not None and (type(grade) is not int or grade not in (0, 1)):
                raise StudyConflict("Saved Study grade is invalid. Keep the profile and backup for inspection.")
            result["answers"][key] = {"selected": payload["selected"], "type": payload["questionType"], "was_correct": response["was_correct"]}
            if response["was_correct"] is not None:
                if observation["first"] is None:
                    observation["first"] = {"correct": bool(response["was_correct"]), "prior_feedback_or_action": bool(observation["actions"])}
                observation["latest"] = bool(response["was_correct"])
            if payload.get("selected"):
                observation["actions"].append("answer_feedback")
        else:
            observation["actions"].append(response["kind"])
    if not result["sequence_complete"]:
        for observation in result["observations"].values():
            observation["first"] = None
    result["reviewed"] = sum(answer["was_correct"] is not None for answer in result["answers"].values())
    result["total"] = len(result["manifest"])
    return result


def has_detached_response(cur, session_id):
    """A deleted question cannot resume even if its old numeric ID is reused."""
    return cur.execute("""SELECT 1 FROM study_responses WHERE session_id=?
        AND live_question_id IS NOT question_id LIMIT 1""", (session_id,)).fetchone() is not None


def recovery_choice(cur, quiz_id, *, registry, data_folder, quiz_folder, artifact_names, requested=None, readiness):
    """Read one eligible unfinished review, without claiming it or changing history."""
    if requested is not None:
        if not isinstance(requested, str) or not requested or len(requested) > 128:
            return None, "missing", None
        relevant = cur.execute(
            "SELECT * FROM study_sessions WHERE quiz_id=? AND id=? AND last_activity_at IS NOT NULL",
            (quiz_id, requested),
        ).fetchone()
        if relevant is None:
            return None, "missing", None
        if relevant["completed_at"]:
            return None, "completed", None
    else:
        relevant = cur.execute(
            """SELECT * FROM study_sessions WHERE quiz_id=? AND completed_at IS NULL
               AND last_activity_at IS NOT NULL ORDER BY last_activity_at DESC,rowid DESC LIMIT 1""",
            (quiz_id,),
        ).fetchone()
        if relevant is None:
            return None, None, None

    entry = next((item for item in registry if item.get("id") == quiz_id), None)
    if not entry or not readiness["ready"]:
        return None, "unavailable", None
    try:
        html, filename = artifact_names(entry)
        for root, name in ((data_folder, filename), (quiz_folder, html)):
            root = Path(root).resolve()
            path = (root / name).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                return None, "unavailable", None
        fingerprint = quiz_artifact_fingerprint(
            entry, quiz_id, data_folder=data_folder, quiz_artifact_names=artifact_names
        )
    except (ValueError, OSError):
        return None, "unavailable", None
    revision = assessment_revision(cur, quiz_id)

    if requested is None:
        # Look past newer finished/stale reviews and entries with missing saves.
        # Any eligible older review can also be addressed directly from History.
        eligible = cur.execute("""
            SELECT s.* FROM study_sessions s
            WHERE s.quiz_id=? AND s.completed_at IS NULL AND s.last_activity_at IS NOT NULL
              AND (
                 (json_extract(s.manifest_json,'$[0].study_continuation.revision') IS NULL
                      AND s.assessment_revision=? AND s.fingerprint=?)
                 OR (? AND json_extract(s.manifest_json,'$[0].study_continuation.revision')=?
                      AND json_extract(s.manifest_json,'$[0].study_continuation.fingerprint')=?)
              )
              AND NOT EXISTS (SELECT 1 FROM study_responses WHERE session_id=s.id
                  AND live_question_id IS NOT question_id)
              AND (SELECT count(*) FROM study_responses WHERE session_id=s.id) =
                  (SELECT coalesce(max(sequence),0) FROM study_responses WHERE session_id=s.id)
              AND (SELECT count(DISTINCT sequence) FROM study_responses WHERE session_id=s.id) =
                  (SELECT count(*) FROM study_responses WHERE session_id=s.id)
              AND NOT EXISTS (SELECT 1 FROM study_responses WHERE session_id=s.id
                  AND (typeof(sequence) != 'integer' OR sequence < 1))
            ORDER BY s.last_activity_at DESC,s.rowid DESC LIMIT 1
        """, (quiz_id, revision, fingerprint, study_edit_continuation_allowed(), revision, fingerprint)).fetchone()
        if eligible is not None:
            return eligible, None, html

    descriptor = (continuation_descriptor(relevant) if study_edit_continuation_allowed()
                  else (relevant["assessment_revision"], relevant["fingerprint"]))
    if descriptor != (revision, fingerprint) or has_detached_response(cur, relevant["id"]):
        return None, "older_revision", html
    count, maximum, distinct, minimum = cur.execute(
        "SELECT count(*),coalesce(max(sequence),0),count(DISTINCT sequence),coalesce(min(sequence),1) FROM study_responses WHERE session_id=?",
        (relevant["id"],),
    ).fetchone()
    if (count != maximum or distinct != count or minimum != 1
            or cur.execute("SELECT 1 FROM study_responses WHERE session_id=? AND typeof(sequence)!='integer' LIMIT 1", (relevant["id"],)).fetchone()):
        return None, "missing_saves", html
    return relevant, None, html


def claim(conn, data, *, registry, data_folder, artifact_names):
    if not isinstance(data, dict):
        raise LearningPayloadError("A session request is required")
    quiz_id = _learning_integer(data.get("quizId"), "quizId", minimum=1)
    session_id = _learning_identifier(data.get("sessionId"), "sessionId")
    owner = _learning_identifier(data.get("owner"), "owner")
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.cursor()
    if data.get("generation") != generation(cur):
        raise StudyConflict("Data was reset or restored. Reload before resuming; old queued saves are invalid.")
    from .quiz_readiness import require_ready
    require_ready(cur, quiz_id, encoding=data.get("answerEncoding"), check_encoding=True)
    questions = artifact(cur, quiz_id, data.get("fingerprint"), registry=registry, data_folder=data_folder, artifact_names=artifact_names)
    revision = assessment_revision(cur, quiz_id)
    row = cur.execute("SELECT * FROM study_sessions WHERE id = ?", (session_id,)).fetchone()
    if row:
        descriptor = (continuation_descriptor(row) if study_edit_continuation_allowed()
                      else (row["assessment_revision"], row["fingerprint"]))
        if (row["quiz_id"] != quiz_id or descriptor != (revision, data.get("fingerprint"))
                or has_detached_response(cur, row["id"])):
            raise StudyConflict("This session uses an older assessment. Start a new review; its history is retained.")
        if data.get("serverRecovery") is True:
            if data.get("takeover") is not True or row["completed_at"] or not row["last_activity_at"]:
                raise StudyConflict("This saved review is no longer unfinished. Saved history is retained.")
            count, maximum, distinct, minimum = cur.execute(
                "SELECT count(*),coalesce(max(sequence),0),count(DISTINCT sequence),coalesce(min(sequence),1) FROM study_responses WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if (count != maximum or distinct != count or minimum != 1
                    or cur.execute("SELECT 1 FROM study_responses WHERE session_id=? AND typeof(sequence)!='integer' LIMIT 1", (session_id,)).fetchone()):
                raise StudyConflict("Earlier saves are missing. Retry them in the original quiz tab if available.")
        if row["owner"] != owner and data.get("takeover") is not True:
            raise StudyConflict("Another tab owns this session. Select Resume and take over to continue here.")
        conn.execute("UPDATE study_sessions SET owner = ?, generation = ? WHERE id = ?", (owner, generation(cur), session_id))
    else:
        if data.get("takeover") is True:
            raise StudyConflict("This saved session no longer exists. Start a new review.")
        quiz_row = cur.execute("SELECT * FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
        if not quiz_row:
            raise StudyConflict("Quiz unavailable")
        selected_manifest = manifest(cur, quiz_id, questions, data.get("variants", {}))
        conn.execute("""INSERT INTO study_sessions(id, quiz_id, purpose, fingerprint, assessment_revision, manifest_json, owner, generation, started_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (session_id, quiz_id, "focused" if quiz_is_transient(quiz_row) else "regular", data["fingerprint"], revision, encode(selected_manifest), owner, generation(cur), utc_now()))
    result = public_session(cur, cur.execute("SELECT * FROM study_sessions WHERE id = ?", (session_id,)).fetchone())
    conn.commit()
    return result


def owned(cur, data):
    row = cur.execute("SELECT * FROM study_sessions WHERE id = ?", (data.get("sessionId"),)).fetchone()
    if not row or row["quiz_id"] != data.get("quizId"):
        raise StudyConflict("Study session unavailable. Reload and start a new review.")
    if data.get("generation") != generation(cur) or row["generation"] != data.get("generation"):
        raise StudyConflict("Data was reset or restored. Reload; this queued save is no longer valid.")
    if row["owner"] != data.get("owner"):
        raise StudyConflict("This session was taken over by another tab. Reload and explicitly resume to take it back.")
    current_revision = (continuation_descriptor(row)[0] if study_edit_continuation_allowed()
                        else row["assessment_revision"])
    if (row["assessment_revision"] != data.get("assessmentRevision")
            or current_revision != assessment_revision(cur, row["quiz_id"])
            or has_detached_response(cur, row["id"])):
        raise StudyConflict("The questions changed. Reload and start a new review; saved history is retained.")
    from .quiz_readiness import require_ready
    require_ready(cur, row["quiz_id"], encoding=data.get("answerEncoding"), check_encoding=True)
    return row


def save_response(conn, data, *, registry, data_folder, artifact_names, record_learning_event):
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.cursor()
    session = owned(cur, data)
    # Check artifact as well as DB assessment, including media/hotspot geometry.
    questions = artifact(cur, session["quiz_id"], continuation_descriptor(session)[1], registry=registry, data_folder=data_folder, artifact_names=artifact_names)
    event_id = _learning_identifier(data.get("eventId"), "eventId")
    sequence = _learning_integer(data.get("sequence"), "sequence", minimum=1, maximum=1000000)
    ordinal = _learning_integer(data.get("questionOrdinal"), "questionOrdinal", minimum=1, maximum=len(questions))
    kind = data.get("kind", "response")
    if kind not in {"response", "ai_open", "prompt_copy"}:
        raise LearningPayloadError("Unknown observable action")
    if kind != "response" and (data.get("selected") is not None or data.get("wasCorrect") is not None or data.get("questionType") != "choice"):
        raise LearningPayloadError("Tool actions must not assert an answer or correctness")
    # Owner/generation are transport credentials; retry identity is the immutable event.
    payload = {key: data.get(key) for key in ("quizId", "sessionId", "eventId", "sequence", "questionOrdinal", "questionType", "wasCorrect", "selected", "assessmentRevision")}
    payload["kind"] = kind
    encoded = encode(payload)
    existing = cur.execute("SELECT payload_json FROM study_responses WHERE event_id = ?", (event_id,)).fetchone()
    if existing:
        if existing[0] != encoded:
            raise LearningPayloadError("eventId identifies a different response")
        conn.commit()
        return {"ok": True, "event_id": event_id, "already_recorded": True}, 200
    if session["completed_at"]:
        raise StudyConflict("This review is finished. Start a new review to answer again.")
    if cur.execute("SELECT 1 FROM study_responses WHERE session_id = ? AND sequence = ?", (session["id"], sequence)).fetchone():
        raise StudyConflict("This response sequence is already used. Reload to resume saved progress.")
    item = json.loads(session["manifest_json"])[ordinal - 1]
    if "study_edit" in item:
        raise StudyConflict("This historical answer is retained as saved. The corrected question is only for new reviews.")
    question = cur.execute("SELECT * FROM questions WHERE id = ? AND quiz_id=?", (item["id"], session["quiz_id"])).fetchone()
    if question is None:
        raise StudyConflict("This question is no longer available. Saved history is retained.")
    correct = None
    if kind == "response":
        runtime_type = questions[ordinal - 1].get("type", "choice")
        if data.get("questionType") != runtime_type:
            raise LearningPayloadError("Question type does not match this assessment")
        if data.get("questionType") == "matching":
            variant = item["variant"]
            selected = data.get("selected")
            count = len(variant["sourcePairIndexes"]) if variant else 0
            if not isinstance(selected, dict) or any(not str(k).isdigit() or not 0 <= int(k) < count or type(v) is not int or not 0 <= v < count for k, v in selected.items()) or len(set(selected.values())) != len(selected):
                raise LearningPayloadError("Invalid matching response")
            correct = all(int(k) == v for k, v in selected.items()) if len(selected) == count else None
            if data.get("wasCorrect") is not correct:
                raise LearningPayloadError("Matching correctness disagrees with selections")
        else:
            detail = _validate_question_response(cur, question, data, study=True, field="Study response", attempt_question_number=ordinal)
            correct = detail["wasCorrect"]
            if runtime_type == "hotspot":
                correct = hotspot_result(detail["selected"], questions[ordinal - 1]["target"])
                if data.get("wasCorrect") is not correct:
                    raise LearningPayloadError("Hotspot correctness disagrees with the submitted position")
    saved_at = utc_now()
    cur.execute("""INSERT INTO study_responses(event_id, session_id, sequence, question_id, ordinal, kind, was_correct, payload_json, saved_at, live_question_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (event_id, session["id"], sequence, item["id"], ordinal, kind, correct, encoded, saved_at, item["id"]))
    if kind == "response":
        record_learning_event(cur, event_type="study_answer", quiz_id=session["quiz_id"], question_id=item["id"], attempt_id=event_id, session_id=session["id"], mode="Study", was_correct=correct, response={
            "contract": 2, "sequence": sequence, "assessment_revision": session["assessment_revision"],
            "question_number": ordinal, "question_type": data["questionType"], "selected": data["selected"],
            "source_id": item.get("source_id"), "source_revision": item.get("source_revision"),
        })
    # Assistance is ordered factual evidence, and part of the same resettable stream.
    else:
        record_learning_event(cur, event_type="study_action", quiz_id=session["quiz_id"], question_id=item["id"], attempt_id=event_id, session_id=session["id"], mode="Study", response={"contract": 2, "sequence": sequence, "kind": kind})
    if kind == "response":
        # Navigation is saved separately. A delayed answer must not undo an
        # acknowledged Next/Previous request.
        cur.execute("UPDATE study_sessions SET last_activity_at = ? WHERE id = ?", (saved_at, session["id"]))
    conn.commit()
    return {"ok": True, "event_id": event_id, "already_recorded": False}, 200


def finish(conn, data, **artifact_options):
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.cursor()
    row = owned(cur, data)
    artifact(cur, row["quiz_id"], continuation_descriptor(row)[1], **artifact_options)
    session = public_session(cur, row)
    # Count durable graded incorrect responses in the same transaction that
    # validates and completes this exact Review. A later correct answer does
    # not erase a miss; partial and assistance records are not incorrect answers.
    count, recorded_incorrect = cur.execute("""SELECT COUNT(*),
        COUNT(CASE WHEN kind = 'response' AND was_correct = 0 THEN 1 END)
        FROM study_responses WHERE session_id = ?""", (row["id"],)).fetchone()
    if (data.get("sequence") != session["sequence"] or count != session["sequence"]
            or not session["sequence_complete"]):
        raise StudyConflict("The saved response sequence is incomplete or differs from this tab. Retry pending saves in the original tab, then select Finish Review. If no saves remain to retry, start a new review; saved history is retained.")
    if session["reviewed"] != session["total"]:
        raise LearningPayloadError("Every question needs a complete saved answer before Finish Review.")
    if not row["completed_at"]:
        cur.execute("UPDATE study_sessions SET completed_at = ? WHERE id = ?", (utc_now(), row["id"]))
    result = public_session(cur, cur.execute("SELECT * FROM study_sessions WHERE id = ?", (row["id"],)).fetchone())
    conn.commit()
    return {"ok": True, "session": result, "recorded_incorrect_responses": recorded_incorrect}


def regular_continuity(cur, registry, *, data_folder, quiz_folder, artifact_names):
    """One current regular reference, independent of targeted generated practice."""
    row = cur.execute("""SELECT s.*, q.title FROM study_sessions s JOIN quizzes q ON q.id = s.quiz_id
                         WHERE purpose = 'regular' AND last_activity_at IS NOT NULL
                         ORDER BY last_activity_at DESC, s.rowid DESC LIMIT 1""").fetchone()
    if not row:
        return None
    session = public_session(cur, row)
    entry = next((e for e in registry if e.get("id") == row["quiz_id"]), None)
    url = None
    available = False
    if entry:
        try:
            html, filename = artifact_names(entry)
            available = all((Path(root) / name).resolve().is_relative_to(Path(root).resolve()) and (Path(root) / name).is_file() for root, name in ((data_folder, filename), (quiz_folder, html)))
            if available:
                url = "/quizzes/" + quote(html, safe="")
        except (OSError, ValueError):
            pass
    # An active corrected review may resume its historical cards. Finished
    # history remains older than the newly corrected source.
    revision, fingerprint = ((row["assessment_revision"], row["fingerprint"])
                             if row["completed_at"] or not study_edit_continuation_allowed() else continuation_descriptor(row))
    unchanged = revision == assessment_revision(cur, row["quiz_id"]) and not has_detached_response(cur, row["id"])
    if available and unchanged:
        try:
            artifact(cur, row["quiz_id"], fingerprint, registry=registry, data_folder=data_folder, artifact_names=artifact_names)
        except StudyConflict:
            unchanged = False
    # Factual display must not let a legacy completion marker conceal gaps.
    reviewed = sum(answer["was_correct"] is not None for answer in session["answers"].values())
    return {"session_id": row["id"], "fingerprint": row["fingerprint"],
            "sequence_complete": session["sequence_complete"],
            "coverage_incomplete": bool(row["completed_at"] and reviewed < session["total"]),
            "quiz_id": row["quiz_id"], "title": (entry or {}).get("title") or row["title"],
            "reviewed": reviewed, "total": session["total"], "completed_at": row["completed_at"],
            "saved_at": row["last_activity_at"], "url": url, "unchanged": unchanged}


def server_saved_continuations(cur, registry, regular, *, hidden_folders, data_folder, quiz_folder, artifact_names):
    """A small recent resume list, not a history search or a claim of ownership."""
    from .quiz_mutations import quiz_folder_identity_key
    from .quiz_readiness import quiz_readiness

    hidden = {quiz_folder_identity_key(folder) for folder in hidden_folders}
    visible = {entry["id"]: entry for entry in registry
               if entry.get("id") and not entry.get("hidden")
               and quiz_folder_identity_key(entry.get("folder")) not in hidden}
    if not visible:
        return []
    # Use the existing quiz/activity index. Inspect only the last eight
    # sessions per visible quiz for discovery; full older history is separate.
    candidates = cur.execute("""SELECT id, (
        SELECT max(last_activity_at) FROM (
            SELECT last_activity_at, completed_at FROM study_sessions
            WHERE quiz_id=q.id AND last_activity_at IS NOT NULL
            ORDER BY last_activity_at DESC LIMIT 8
        ) WHERE completed_at IS NULL
        ) AS activity FROM quizzes q
        WHERE id IN (SELECT value FROM json_each(?))
        AND activity IS NOT NULL
        ORDER BY activity DESC, id DESC LIMIT 12""", (json.dumps(list(visible)),)).fetchall()
    result = []
    for candidate in candidates:
        quiz_id = candidate["id"]
        recent = cur.execute("""SELECT id, completed_at FROM study_sessions
            WHERE quiz_id=? AND last_activity_at IS NOT NULL
            ORDER BY last_activity_at DESC, rowid DESC LIMIT 8""", (quiz_id,)).fetchall()
        readiness = quiz_readiness(cur, quiz_id)
        for item in recent:
            if item["completed_at"]:
                continue
            try:
                row, blocked, html = recovery_choice(
                    cur, quiz_id, requested=item["id"], registry=registry, data_folder=data_folder,
                    quiz_folder=quiz_folder, artifact_names=artifact_names, readiness=readiness,
                )
                if not row or blocked or not html:
                    continue
                if regular and row["id"] == regular["session_id"] and regular["unchanged"] and regular["sequence_complete"]:
                    break
                session = public_session(cur, row)
            except (StudyConflict, ValueError, KeyError, TypeError):
                # An unreadable candidate must not present itself as resumable.
                # The factual record remains available for inspection in History.
                continue
            if not session["sequence_complete"]:
                continue
            result.append({
                "session_id": row["id"], "quiz_id": quiz_id, "fingerprint": row["fingerprint"],
                "title": visible[quiz_id].get("title") or "Untitled Quiz",
                "reviewed": session["reviewed"], "total": session["total"],
                "saved_at": row["last_activity_at"], "completed_at": None, "unchanged": True,
                "url": "/quizzes/" + quote(html, safe="") + "?resumeStudy=" + quote(row["id"], safe=""),
            })
            break
        if len(result) == 3:
            break
    return result
