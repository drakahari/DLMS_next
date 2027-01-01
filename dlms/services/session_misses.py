"""Practice only missed questions from an exact, completed Study session."""
import json
from pathlib import Path

from . import learning, study_mistakes as mistakes, study_sessions as study
from .exam_plans import valid_link
from .question_identity import valid_question_uid
from .quiz_readiness import question_issues

PREFIX = "session-"


def completed_facts(cur, data):
    """A completion is factual, not a browser's current answer selection."""
    if not isinstance(data, dict) or set(data) != {
        "quizId", "sessionId", "owner", "generation", "assessmentRevision",
    }:
        raise ValueError("Reload the completed Study review.")
    if type(data["quizId"]) is not int or not isinstance(data["sessionId"], str):
        raise ValueError("Choose a completed Study review.")
    session = cur.execute("SELECT * FROM study_sessions WHERE id=?", (data["sessionId"],)).fetchone()
    if (not session or session["quiz_id"] != data["quizId"] or not session["completed_at"]
            or session["owner"] != data["owner"] or session["assessment_revision"] != data["assessmentRevision"]
            or session["generation"] != data["generation"] or study.generation(cur) != data["generation"]):
        raise mistakes.Conflict("This completed Study review is unavailable or stale. No practice was created.")
    manifest = json.loads(session["manifest_json"])
    responses = cur.execute("SELECT * FROM study_responses WHERE session_id=? ORDER BY sequence", (session["id"],)).fetchall()
    if not manifest or any(r["sequence"] != i for i, r in enumerate(responses, 1)):
        raise mistakes.Conflict("The completed review lacks a complete saved response sequence.")
    latest, wrong = {}, {}
    for record in responses:
        ordinal = record["ordinal"]
        if type(ordinal) is not int or not 1 <= ordinal <= len(manifest):
            raise mistakes.Conflict("A saved response cannot be verified.")
        item = manifest[ordinal - 1]
        if record["question_id"] != item["id"]:
            raise mistakes.Conflict("A saved response has conflicting question identity.")
        if record["kind"] != "response":
            continue
        latest[ordinal] = record["was_correct"]
        # Incomplete answers have NULL correctness. Feedback and AI/tool actions
        # do not count as answers. A later correct response does not erase a miss.
        if record["was_correct"] == 0:
            saved = json.loads(record["payload_json"])
            if saved.get("selected"):
                wrong.setdefault(ordinal, []).append((saved, record['live_question_id']))
    if set(latest) != set(range(1, len(manifest) + 1)) or any(v not in (0, 1) for v in latest.values()):
        raise mistakes.Conflict("The completed review lacks a graded response for every question.")
    groups = {}
    for ordinal, saved in wrong.items():
        item = manifest[ordinal - 1]
        key = item.get("source_id") or item["id"]
        groups.setdefault(key, []).append((item, saved))
    return session, groups


def _artifact_source(cur, qid, opts, cache):
    row = cur.execute("SELECT quiz_id FROM questions WHERE id=?", (qid,)).fetchone()
    if row is None:
        return None
    quiz_id = row["quiz_id"]
    if quiz_id not in cache:
        entry = next((e for e in opts["registry"] if e.get("id") == quiz_id), {})
        if not valid_link(entry, data_folder=opts["data_folder"], quiz_folder=opts["quiz_folder"],
                          artifact_names=opts["artifact_names"]):
            cache[quiz_id] = {}
        else:
            _, filename = opts["artifact_names"](entry)
            questions = json.loads((Path(opts["data_folder"]) / filename).read_text(encoding="utf-8"))
            ids = [r[0] for r in cur.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number,id", (quiz_id,))]
            cache[quiz_id] = dict(zip(ids, questions, strict=True))
    return cache[quiz_id].get(qid)


def _edited_continuation(cur, session, opts):
    # The inline editor atomically records the latest exact DB revision and
    # artifact fingerprint after each accepted edit. No other edit is admitted
    # into that session. A later external change must not be treated as one of
    # the learner's accepted corrections.
    manifest = json.loads(session["manifest_json"])
    if session["purpose"] != "regular" or not manifest or not manifest[0].get("study_continuation"):
        return None
    revision, fingerprint = study.continuation_descriptor(session)
    if revision != study.assessment_revision(cur, session["quiz_id"]):
        return None
    try:
        questions = study.artifact(cur, session["quiz_id"], fingerprint,
            registry=opts["registry"], data_folder=opts["data_folder"], artifact_names=opts["artifact_names"])
    except study.StudyConflict:
        return None
    return (manifest, questions) if len(questions) == len(manifest) else None


def _corrected_source(cur, session, item, saved, continuation):
    """Verify an original miss against the OLD key, and the NEW source independently."""
    if not continuation or not item.get("study_editable_source") or item.get("source_id"):
        return None
    manifest, questions = continuation
    receipt = item["study_edit"]
    proof = item.get("question_evidence_v1")
    position = receipt["response"]["position"]
    request = receipt.get("request")
    if (type(position) is not int or not 0 <= position < len(manifest) or manifest[position] != item
            or receipt["response"] != {"ok": True, "saved": True, "position": position}
            or not isinstance(receipt.get("id"), str) or not receipt["id"]
            or not isinstance(request, str) or len(request) != 64 or any(ch not in "0123456789abcdef" for ch in request)
            or not isinstance(proof, dict) or proof.get("generated") is not False
            or proof.get("quiz_id") != session["quiz_id"] or not valid_question_uid(proof.get("uid"))
            or proof.get("canonical_uid") != proof["uid"] or proof.get("source_uid")
            or not isinstance(proof.get("grading"), str) or len(proof["grading"]) != 64
            or any(ch not in "0123456789abcdef" for ch in proof["grading"])):
        return None
    old = receipt["question"]
    runtime = questions[position]
    if (old.get("type", "choice") != "choice" or runtime.get("type", "choice") != "choice"
            or any(question.get("image_url") or question.get("target") for question in (old, runtime))):
        return None
    from .study_question_edit import correct_labels
    old_key = correct_labels(old)
    labels = [choice["label"] for choice in old["choices"]]
    if (not 2 <= len(labels) <= 26 or len(set(labels)) != len(labels) or not old_key
            or len(set(old_key)) != len(old_key) or not set(old_key) <= set(labels)
            or labels != [choice["label"] for choice in runtime["choices"]]):
        return None
    # A wrong complete answer is factual evidence about the original card,
    # not an attempt at its corrected version. In particular a multi-answer
    # correction can change the number of correct choices.
    if not any(entry.get("questionType") == "choice" and entry.get("wasCorrect") is False
            and entry.get("sessionId") == session["id"] and entry.get("quizId") == session["quiz_id"]
            and entry.get("assessmentRevision") == session["assessment_revision"]
            and entry.get("questionOrdinal") == position + 1 and isinstance(entry.get("selected"), list)
            and len(entry["selected"]) == len(old_key) and len(set(entry["selected"])) == len(old_key)
            and set(entry["selected"]) <= set(labels) and set(entry["selected"]) != set(old_key) for entry in saved):
        return None
    qid = item["id"]
    row = cur.execute("SELECT id,media_json FROM questions WHERE quiz_id=? ORDER BY question_number,id LIMIT 1 OFFSET ?",
                      (session["quiz_id"], position)).fetchone()
    if not row or row["id"] != qid or json.loads(row["media_json"] or "{}") != {}:
        return None
    current = study._study_question_evidence(cur, qid, runtime=runtime)
    if not current or {k:v for k,v in current.items() if k != "grading"} != {k:v for k,v in proof.items() if k != "grading"}:
        return None
    return current


def selection(cur, session, groups, opts):
    """Prove each missed source against its saved grading snapshot; never guess."""
    eligible, evidence_cache, artifacts = {}, {}, {}
    continuation = None
    continuation_checked = False
    for qid, observations in groups.items():
        try:
            for item, saved_records in observations:
                saved = [payload for payload, live_id in saved_records if live_id == item["id"]]
                if not saved:
                    continue
                corrected = "study_edit" in item
                if corrected:
                    if not continuation_checked:
                        continuation_checked = True
                        continuation = _edited_continuation(cur, session, opts)
                    if qid != item["id"]:
                        continue
                    source = _corrected_source(cur, session, item, saved, continuation)
                else:
                    proof = item.get("question_evidence_v1")
                    if not isinstance(proof, dict) or not valid_question_uid(proof.get("uid")):
                        continue
                    if study.study_question_evidence_matches(
                        cur, item, question_id=item["id"], quiz_id=session["quiz_id"], cache=evidence_cache
                    ) is not True:
                        continue
                    source = item.get("source_evidence_v1") if item.get("source_id") else proof
                if (not source or source["generated"] or not valid_question_uid(source["uid"])
                        or cur.execute("SELECT count(*) FROM questions WHERE question_uid=?", (source["uid"],)).fetchone()[0] != 1):
                    continue
                payload = learning._question_payload_from_db(cur, qid)
                if not payload or payload["type"] not in {"choice", "matching"} or question_issues(payload):
                    continue
                # Reconfirm saved answers were complete and the source artifact
                # agrees with the live question. Do not repair malformed content.
                if corrected:
                    # Completeness was already proved against the original
                    # saved key in _corrected_source, not the newly fixed key.
                    complete = payload["type"] == "choice"
                elif payload["type"] == "choice":
                    labels = set(c["label"] for c in payload["choices"])
                    count = len(payload["correct"])
                    complete = any(s.get("questionType") == "choice" and isinstance(s["selected"], list)
                                    and len(s["selected"]) == count and len(set(s["selected"])) == count
                                    and set(s["selected"]) <= labels for s in saved)
                else:
                    count = len((item.get("variant") or {}).get("sourcePairIndexes", []))
                    complete = count >= 2 and any(s.get("questionType") == "matching"
                        and isinstance(s["selected"], dict)
                        and set(s["selected"]) == {str(i) for i in range(count)}
                        and all(type(v) is int for v in s["selected"].values())
                        and set(s["selected"].values()) == set(range(count)) for s in saved)
                runtime = _artifact_source(cur, qid, opts, artifacts)
                if not complete or not runtime or study._study_question_evidence(cur, qid, runtime=runtime) != source:
                    continue
                revision = mistakes.digest({"question_revision": study.question_revision(cur, qid),
                                             "grading_content": mistakes.grading_content(payload, opts)})
                eligible[str(qid)] = (revision, source["quiz_id"], payload, corrected)
                break
        except (ValueError, KeyError, TypeError, OSError, IndexError):
            continue
    return eligible


def _receipt_selection(action, session, groups, generation, request_id):
    """Reject even schema-valid composer actions that predate this reserved ID."""
    from dlms.persistence.study_mistake_schema import validate_request
    try:
        data = json.loads(action["input_json"])
        selected = json.loads(action["selection_json"])
        validate_request(data)
        if (action["input_hash"] != mistakes.digest(data)
                or action["request_id"] != request_id or data["request_id"] != request_id
                or action["generation"] != generation or data["generation"] != generation
                or action["pass_id"] is not None or data["pass_id"] is not None
                or data["mode"] != "random" or data["title"] != "Study missed questions"
                or data["scope"]["folders"]
                or not isinstance(selected, dict) or not selected or len(selected) != data["count"]
                or not set(selected) <= {str(qid) for qid in groups}
                or any(not isinstance(revision, str) or len(revision) != 64
                       or any(ch not in "0123456789abcdef" for ch in revision)
                       for revision in selected.values())
                or data["fingerprint"] != mistakes.digest([
                    session["id"], session["completed_at"], selected, len(groups)])):
            raise ValueError("Receipt inputs differ from this completed review.")
    except (KeyError, ValueError, TypeError):
        raise mistakes.Conflict("A saved publication identity does not match this completed Study review. No replacement quiz was created.") from None
    return selected


def _destination_matches(cur, quiz_id, selected, opts):
    """A saved generated quiz is editable elsewhere; do not auto-open a changed copy."""
    sources, seen, artifacts = {}, set(), {}
    for qid in selected:
        source = study._study_question_evidence(cur, int(qid))
        if not source or source["uid"] in sources:
            return False
        sources[source["uid"]] = source
    try:
        for row in cur.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number,id", (quiz_id,)).fetchall():
            runtime = _artifact_source(cur, row["id"], opts, artifacts)
            copy = study._study_question_evidence(cur, row["id"], runtime=runtime) if runtime else None
            uid = copy["source_uid"] if copy else None
            if uid in seen or not study._paired_study_source(copy, sources.get(uid)):
                return False
            seen.add(uid)
    except (ValueError, TypeError, KeyError, OSError, IndexError):
        return False
    return seen == set(sources)


def prepare(conn, credentials, opts):
    """Reuse the existing no-pass publication journal; immutable inputs, no pass writes."""
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.cursor()
    session, groups = completed_facts(cur, credentials)
    generation = mistakes.state(cur)
    request_id = PREFIX + mistakes.digest([session["id"], session["generation"], generation])
    old = cur.execute("SELECT * FROM study_mistake_actions WHERE request_id=?", (request_id,)).fetchone()
    if old:
        stored = _receipt_selection(old, session, groups, generation, request_id)
        if old["state"] != "retryable":
            corrected = 0
            if old["state"] == "published":
                destination = cur.execute("SELECT generation_kind FROM quizzes WHERE id=?", (old["quiz_id"],)).fetchone()
                if not destination:
                    raise mistakes.Conflict("The practice quiz previously created from this Study session is no longer in the library (it may have been deleted). No replacement quiz was created.")
                if destination["generation_kind"] != "smart_review":
                    raise mistakes.Conflict("The saved publication is not the expected focused Study practice. No replacement quiz was created.")
                # The receipt is immutable. Recheck grading and source proof,
                # not full revision hashes: explanation-only changes need not
                # invalidate an already generated practice. Never substitute.
                current = selection(cur, session, groups, opts)
                if not set(stored) <= set(current):
                    raise mistakes.Conflict("Practice was already created, but grading content changed or a source is no longer verifiable. The saved practice is retained; no replacement was created.")
                corrected = sum(current[qid][3] for qid in stored)
                if not _destination_matches(cur, old["quiz_id"], stored, opts):
                    raise mistakes.Conflict("Practice was already created, but its saved questions or source lineage changed. The saved practice is retained; no replacement was created.")
            conn.commit()
            return dict(old), [], len(groups), len(stored), request_id, corrected
    eligible = selection(cur, session, groups, opts)
    if len(eligible) > mistakes.MAX_BATCH:
        raise ValueError(f"{len(eligible)} verified missed questions exceed the supported single-practice limit of {mistakes.MAX_BATCH}. No questions were truncated or quiz created.")
    selected = {qid: record[0] for qid, record in eligible.items()}
    if old or selected:
        # The established backup schema accepts this exact no-pass shape.
        # The reserved request-ID prefix isolates it from the broader composer.
        data = dict(request_id=request_id, generation=generation,
                    scope=mistakes.scope([], [record[1] for record in eligible.values()]),
                    fingerprint=mistakes.digest([session["id"], session["completed_at"], selected, len(groups)]),
                    mode="random", count=len(selected), title="Study missed questions", pass_id=None)
        if old:
            if old["input_hash"] != mistakes.digest(data) or json.loads(old["selection_json"]) != selected:
                raise mistakes.Conflict("The original missed-question selection changed; it will not be substituted.")
            cur.execute("UPDATE study_mistake_actions SET state='reserved' WHERE request_id=?", (request_id,))
        else:
            from dlms.persistence.study_mistake_schema import validate_request
            validate_request(data)
            cur.execute("INSERT INTO study_mistake_actions VALUES(?,?,?,?,?,?,?,NULL,NULL)",
                        (request_id, generation, mistakes.digest(data), study.encode(data),
                         study.encode(selected), None, "reserved"))
    conn.commit()
    payload = [record[2] for record in eligible.values()]
    for number, question in enumerate(payload, 1):
        question["number"] = number
    return None, payload, len(groups), len(selected), request_id, sum(record[3] for record in eligible.values())


def publication_callback(credentials, request_id, options):
    def record(conn, quiz_id, html):
        cur = conn.cursor()
        session, groups = completed_facts(cur, credentials)
        action = cur.execute("SELECT * FROM study_mistake_actions WHERE request_id=?", (request_id,)).fetchone()
        if not action or action["state"] != "reserved" or action["generation"] != mistakes.state(cur):
            raise mistakes.Conflict("The missed-question publication reservation changed.")
        current = {qid: value[0] for qid, value in selection(cur, session, groups, options()).items()}
        if current != json.loads(action["selection_json"]):
            raise mistakes.Conflict("Saved miss or source content changed; no replacement quiz was created.")
        cur.execute("UPDATE study_mistake_actions SET state='committed',quiz_id=?,html=? WHERE request_id=?",
                    (quiz_id, html, request_id))
    return record
