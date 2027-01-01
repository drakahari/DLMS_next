"""Learning intelligence, diagnostics, and adaptive review domain services."""

from collections import Counter
import json
import math
import re
from datetime import datetime, timedelta, timezone

from .daily_review import (
    DEFAULT_DUE_QUESTION_BATCH_SIZE,
    build_daily_review_plan,
)
from .question_identity import (
    canonical_learning_identity,
    duplicate_content_identity,
    is_generated_question,
    is_hotspot_surrogate,
    is_generated_quiz,
    legacy_question_identity,
    valid_question_uid,
)


def _parse_learning_datetime(value):
    # This column's SQLite timestamp format is known UTC. Date-only and other
    # naive legacy strings cannot establish a scheduling instant.
    from .dashboard_activity import activity_timestamp
    normalized = activity_timestamp(value, sqlite_utc=True)
    return datetime.fromisoformat(normalized) if normalized else None


def _is_generated_review_source(source_file, title=""):
    return is_generated_quiz(
        source_file=source_file,
        title=title,
    )


def _current_exam_revisions(cur, question_ids):
    """Return the quiz and exact revision each Exam answer must match."""
    from .study_sessions import question_revision

    if not question_ids:
        return {}
    # Source edits keep the row ID. A copy also keeps the original lineage
    # after an edit, so that link alone cannot establish what was answered.
    rows = cur.execute("""
        SELECT q.id, q.quiz_id, q.source_question_uid, q.canonical_question_uid,
               q.is_generated_copy, z.generation_kind, z.title AS quiz_title, z.source_file,
               src.id AS source_id, src.canonical_question_uid AS source_canonical_uid
        FROM questions q JOIN quizzes z ON z.id=q.quiz_id
        LEFT JOIN questions src ON src.question_uid=q.source_question_uid
                               AND src.is_generated_copy=0
    """).fetchall()

    # Cache source comparisons only for this read. Later edits must take
    # effect immediately, including edits made after a mix was generated.
    source_content, current = {}, {}
    for row in rows:
        qid = row["id"]
        if qid not in question_ids:
            continue
        if is_generated_question(row):
            # Never attach an orphan to a similarly worded source. The copy
            # itself must still match the exact recorded revision below.
            source_id = row["source_id"]
            uid = row["source_question_uid"]
            if (not source_id or not valid_question_uid(uid)
                    or uid != row["canonical_question_uid"] or uid != row["source_canonical_uid"]):
                continue
            if source_id not in source_content:
                source_content[source_id] = question_revision(cur, source_id, ignore_copy_provenance=True)
            if not source_content[source_id] or source_content[source_id] != question_revision(
                    cur, qid, ignore_copy_provenance=True):
                continue
        current[qid] = (row["quiz_id"], question_revision(cur, qid))
    return current


def _review_question_keys(cur, rows, *, separate_legacy_sources=False):
    """Keep valid answers on their own source if old text groups disagree."""
    from .study_sessions import question_revision

    keys = {}
    originals = {}
    for row in rows:
        key = canonical_learning_identity(row)
        keys[row["id"]] = key
        if key[0] == "legacy" and not is_generated_question(row):
            # Exam Plans count each physical curriculum slot and cannot let
            # an identical legacy prompt inherit unproven due/missed evidence.
            if separate_legacy_sources:
                keys[row["id"]] = ("legacy-source", row["id"])
            else:
                originals.setdefault(key, []).append(row["id"])

    # Two old quizzes may use the same prompt with different choices. Split
    # those sources before assigning due dates or priority. An unlinked copy
    # cannot tell us which of the conflicting originals it came from.
    for ids in originals.values():
        if len(ids) > 1 and len({question_revision(cur, qid) for qid in ids}) > 1:
            for qid in ids:
                keys[qid] = ("legacy-source", qid)
    return keys


def _deduplicated_learning_answer_events(cur, *, excluded_exam_answers=None):
    """Legacy final outcomes; new Study first difficulty with explicit assistance.

    Only learning_events feed estimates. Factual Study history is never replayed
    after a reset. A verified Study snapshot follows the answered question;
    older evidence still needs its original exact assessment revision.
    """
    from .study_sessions import assessment_revision, question_revision, study_question_evidence_matches
    rows = cur.execute("""
        SELECT id, event_type, quiz_id, question_id, attempt_id, session_id,
               mode, was_correct, response_json, occurred_at
        FROM learning_events
        WHERE event_type IN ('study_answer', 'study_action', 'exam_answer')
          AND question_id IS NOT NULL ORDER BY occurred_at, id
    """).fetchall()
    deduplicated, ordered, revisions, source_revisions = {}, {}, {}, {}
    exams = {}
    for record in rows:
        row = dict(record)
        try:
            payload = json.loads(row["response_json"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        scope = (row["attempt_id"] if row["event_type"] == "exam_answer" else row["session_id"]) or f"event-{row['id']}"
        key = ("exam_answer" if row["event_type"] == "exam_answer" else "study_answer", scope, row["question_id"])
        # Use the final graded response per attempt before checking its revision.
        # An invalid retry must not resurrect an earlier answer for this key.
        if row["event_type"] == "exam_answer":
            if row["was_correct"] is not None:
                exams[key] = (row, payload.get("question_revision"))
        elif payload.get("contract") == 2:
            ordered.setdefault(key, []).append((payload.get("sequence", 0), row, payload))
        elif row["was_correct"] is not None and row["event_type"] != "study_action":
            deduplicated[key] = row
    # Older players saved miss text at submission, possibly after a different
    # tab edited the question. Keep that history, but do not infer a version
    # from it for topics, recommendations, scheduling or Diagnostics.
    current = _current_exam_revisions(cur, {row["question_id"] for row, rev in exams.values() if rev})
    for key, (row, revision) in exams.items():
        qid = row["question_id"]
        if revision and current.get(qid) == (row["quiz_id"], revision):
            deduplicated[key] = row
        elif excluded_exam_answers is not None:
            excluded_exam_answers[qid] += 1

    factual = cur.execute("""SELECT r.event_id,r.session_id,r.question_id,r.live_question_id,r.ordinal,r.sequence,r.kind,
                                  r.was_correct,r.payload_json,s.quiz_id
                            FROM study_responses r JOIN study_sessions s ON s.id=r.session_id
                            WHERE r.session_id IN (SELECT DISTINCT session_id FROM learning_events WHERE event_type IN ('study_answer', 'study_action'))
                            ORDER BY r.session_id, r.sequence""").fetchall() if ordered else []
    contiguous, feedback_before, facts_by_event, manifests, evidence_cache = {}, {}, {}, {}, {}
    for fact in factual:
        session_id = fact["session_id"]
        previous = contiguous.get(session_id, 0)
        if fact["sequence"] == previous + 1:
            contiguous[session_id] = fact["sequence"]
        payload = json.loads(fact["payload_json"])
        if fact["kind"] == "response":
            facts_by_event[fact["event_id"]] = (fact, payload)
        if fact["kind"] != "response" or payload.get("selected"):
            feedback_before.setdefault((session_id, fact["question_id"]), fact["sequence"])
    for key, entries in ordered.items():
        entries.sort(key=lambda item: item[0])
        graded = [entry for entry in entries if entry[1]["was_correct"] is not None and entry[0] <= contiguous.get(entry[1]["session_id"], 0)]
        if not graded:
            continue
        sequence, row, payload = graded[0]
        quiz_id = row["quiz_id"]
        match = None
        recorded = facts_by_event.get(row["attempt_id"])
        if recorded is not None:
            fact, factual_payload = recorded
            # A tombstoned fact retains sequence and feedback but never
            # contributes evidence to a new question using the old row ID.
            if fact["live_question_id"] != row["question_id"]:
                continue
            # Only reuse the snapshot for the same factual response. A
            # divergent projection after restore cannot inherit that proof.
            if (fact["quiz_id"], fact["question_id"], fact["session_id"], fact["sequence"],
                fact["ordinal"], fact["was_correct"], factual_payload.get("questionType"),
                factual_payload.get("selected")) != (
                quiz_id, row["question_id"], row["session_id"], sequence,
                payload.get("question_number"), row["was_correct"], payload.get("question_type"),
                payload.get("selected")
            ):
                continue
            try:
                if fact["session_id"] not in manifests:
                    stored = cur.execute("SELECT manifest_json FROM study_sessions WHERE id=?",
                                         (fact["session_id"],)).fetchone()
                    manifests[fact["session_id"]] = json.loads(stored[0])
                item = manifests[fact["session_id"]][fact["ordinal"] - 1]
                match = study_question_evidence_matches(
                    cur, item, question_id=row["question_id"], quiz_id=quiz_id, cache=evidence_cache
                )
            except (TypeError, ValueError, KeyError, IndexError):
                match = False
        if match is False:
            continue
        if match is None:
            if quiz_id not in revisions:
                revisions[quiz_id] = assessment_revision(cur, quiz_id)
            if payload.get("assessment_revision") != revisions[quiz_id]:
                continue
            source_id = payload.get("source_id")
            if source_id:
                from .study_sessions import verified_recorded_source_revision
                if not verified_recorded_source_revision(
                    cur, row["question_id"], source_id, payload.get("source_revision"), cache=source_revisions
                ):
                    continue
        # Prior observable feedback/actions can survive an LI reset as facts,
        # but cannot restore the old answer's difficulty or count as new evidence.
        prior = feedback_before.get((row["session_id"], row["question_id"]), sequence) < sequence
        independent = bool(row["was_correct"]) and not prior
        row.update(independent_success=independent, study_contract=2,
                   first_correct=bool(row["was_correct"]), assisted=bool(prior),
                   latest_correct=bool(graded[-1][1]["was_correct"]))
        deduplicated[key] = row
    return sorted(deduplicated.values(), key=lambda row: (str(row["occurred_at"] or ""), int(row["id"])))


def _canonical_question_identity(question_type, question_text, question_id=None):
    """Backward-compatible name for the centralized legacy content fallback."""
    return legacy_question_identity(
        question_type, question_text, question_id=question_id
    )


def _normalize_concept_names(value):
    """Return stable, de-duplicated concept names from CSV/list input."""
    if isinstance(value, str):
        raw = re.split(r"[,;\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = []
    out = []
    seen = set()
    for item in raw:
        name = re.sub(r"\s+", " ", str(item or "")).strip()[:120]
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out[:24]


def _question_concepts(cur, question_id):
    rows = cur.execute("""
        SELECT c.name
        FROM concepts c
        JOIN question_concepts qc ON qc.concept_id = c.id
        WHERE qc.question_id = ?
        ORDER BY c.name COLLATE NOCASE
    """, (question_id,)).fetchall()
    return [r[0] for r in rows]


def _concept_performance_trend(
    events, *, minimum_window=3, maximum_window=5, threshold_points=15.0
):
    """Compare adjacent recent evidence windows without over-reading small samples."""
    if len(events) < minimum_window * 2:
        return {
            "trend": "insufficient",
            "trend_label": "More data needed",
            "trend_delta": None,
            "trend_window_size": 0,
            "previous_accuracy": None,
        }

    window_size = min(maximum_window, len(events) // 2)
    previous = events[-(window_size * 2):-window_size]
    current = events[-window_size:]

    def accuracy(rows):
        correct = sum(1 for row in rows if int(row["was_correct"] or 0) == 1)
        return round((correct / len(rows)) * 100, 1)

    previous_accuracy = accuracy(previous)
    current_accuracy = accuracy(current)
    delta = round(current_accuracy - previous_accuracy, 1)
    if delta >= threshold_points:
        trend = "improving"
        label = "Improving"
    elif delta <= -threshold_points:
        trend = "declining"
        label = "Declining"
    else:
        trend = "stable"
        label = "Roughly stable"
    return {
        "trend": trend,
        "trend_label": label,
        "trend_delta": delta,
        "trend_window_size": window_size,
        "previous_accuracy": previous_accuracy,
    }


def _topic_coverage_identity(row):
    """Use durable lineage, never a same-text legacy guess, for coverage."""
    identity = canonical_learning_identity(row)
    return identity if identity[0] == "lineage" else ("physical", row["id"])


def _learning_intelligence_topics(cur, now=None, *, scope=None, answer_events=None):
    """Build explainable concept-level learning metrics for DLMS-008/009/010.

    Current ordered Study sessions retain their first graded response per
    question (legacy Study records use the latest). Exam responses are
    de-duplicated to one verified current response per question/attempt.
    Repeated Study clicks therefore do not overpower Exam evidence.
    """
    now = now or datetime.now(timezone.utc)
    concept_rows = cur.execute(
        "SELECT id, name FROM concepts ORDER BY name COLLATE NOCASE"
    ).fetchall()

    question_rows = cur.execute("""
        SELECT q.id, q.quiz_id, q.question_text,
               COALESCE(q.question_type, 'choice') AS question_type,
               q.question_uid, q.canonical_question_uid,
               COALESCE(q.is_generated_copy, 0) AS is_generated_copy,
               z.generation_kind, COALESCE(z.source_file, '') AS source_file,
               COALESCE(z.title, '') AS quiz_title
        FROM questions q
        JOIN quizzes z ON z.id = q.quiz_id
        ORDER BY q.id
    """).fetchall()

    links = cur.execute("""
        SELECT qc.concept_id, qc.question_id
        FROM question_concepts qc
    """).fetchall()
    concepts_by_question = {}
    for row in links:
        concepts_by_question.setdefault(row["question_id"], []).append(row["concept_id"])

    question_by_id = {row["id"]: row for row in question_rows}
    question_to_identity = {
        row["id"]: canonical_learning_identity(row) for row in question_rows
    }
    coverage_identity = {row["id"]: _topic_coverage_identity(row) for row in question_rows}
    source_concepts_by_identity = {}
    source_identities_by_concept = {}
    source_question_ids_by_concept = {}
    source_quiz_ids_by_concept = {}
    for row in question_rows:
        if is_generated_question(row):
            continue
        if scope is not None and not scope.allows_source(row):
            continue
        identity = question_to_identity[row["id"]]
        for concept_id in concepts_by_question.get(row["id"], []):
            source_concepts_by_identity.setdefault(identity, set()).add(concept_id)
            source_identities_by_concept.setdefault(concept_id, set()).add(coverage_identity[row["id"]])
            source_question_ids_by_concept.setdefault(concept_id, set()).add(row["id"])
            source_quiz_ids_by_concept.setdefault(concept_id, set()).add(row["quiz_id"])

    evidence_by_concept = {}
    for row in answer_events if answer_events is not None else _deduplicated_learning_answer_events(cur):
        question = question_by_id.get(row["question_id"])
        if question is None:
            continue
        if scope is not None and not scope.allows_question(question):
            continue
        identity = question_to_identity[row["question_id"]]
        if identity[0] == "lineage":
            concept_ids = source_concepts_by_identity.get(identity, set())
            # A mix may retain a tag removed from the original or inherit
            # other sources' tags. Only the current source defines Exam topics.
            if not concept_ids and row["event_type"] != "exam_answer":
                concept_ids = concepts_by_question.get(row["question_id"], [])
        else:
            # Preserve the legacy behavior: historical rows are attributed only
            # through the concept metadata on the physical question answered.
            concept_ids = concepts_by_question.get(row["question_id"], [])
        for concept_id in concept_ids:
            evidence_by_concept.setdefault(concept_id, []).append(row)

    topics = []
    for concept in concept_rows:
        if scope is not None and not source_question_ids_by_concept.get(concept["id"]):
            continue
        events = evidence_by_concept.get(concept["id"], [])
        events.sort(key=lambda r: (str(r["occurred_at"] or ""), int(r["id"])))
        evidence = len(events)
        correct = sum(1 for r in events if int(r["was_correct"] or 0) == 1)
        incorrect = evidence - correct
        accuracy = round((correct / evidence) * 100, 1) if evidence else None

        recent = events[-5:]
        recent_correct = sum(1 for r in recent if int(r["was_correct"] or 0) == 1)
        recent_accuracy = round((recent_correct / len(recent)) * 100, 1) if recent else None
        trend = _concept_performance_trend(events)

        exam_attempts = {
            str(row["attempt_id"] or f"exam-event-{row['id']}")
            for row in events
            if row["event_type"] == "exam_answer"
        }
        study_sessions = {
            str(row["session_id"] or f"study-event-{row['id']}")
            for row in events
            if row["event_type"] == "study_answer"
        }

        last_dt = _parse_learning_datetime(events[-1]["occurred_at"]) if events else None
        days_since = max(0, int((now - last_dt).total_seconds() // 86400)) if last_dt else None
        if days_since is None:
            recency_score = 0.0
        elif days_since <= 7:
            recency_score = 100.0
        elif days_since <= 30:
            recency_score = 90.0
        elif days_since <= 90:
            recency_score = 75.0
        elif days_since <= 180:
            recency_score = 60.0
        else:
            recency_score = 45.0

        mastery_accuracy = (sum(bool(event.get("independent_success", event["was_correct"])) for event in events) / evidence * 100) if evidence else 0
        mastery_recent_accuracy = (sum(bool(event.get("independent_success", event["was_correct"])) for event in recent) / len(recent) * 100) if recent else 0
        evidence_score = min(100.0, evidence * 12.5)
        if evidence:
            raw_mastery = (
                mastery_accuracy * 0.55
                + mastery_recent_accuracy * 0.20
                + evidence_score * 0.15
                + recency_score * 0.10
            )
            if evidence < 3:
                mastery = min(raw_mastery, 59.0)
            elif evidence < 5:
                mastery = min(raw_mastery, 74.0)
            else:
                mastery = raw_mastery
            mastery = round(max(0.0, min(100.0, mastery)), 1)
        else:
            mastery = None

        if evidence < 3:
            status = "insufficient"
            status_label = "Not enough data"
        elif mastery is not None and (mastery < 60 or (accuracy is not None and accuracy < 60)):
            status = "weak"
            status_label = "Weak area"
        elif mastery is not None and mastery < 75:
            status = "developing"
            status_label = "Developing"
        elif mastery is not None and mastery < 90:
            status = "proficient"
            status_label = "Proficient"
        else:
            status = "strong"
            status_label = "Strong"

        # Count distinct current source identities, not responses or generated
        # copies. Evidence with no matching source cannot prove breadth.
        available = source_identities_by_concept.get(concept["id"], set())
        answered = {question_to_identity[row["question_id"]] for row in events}
        covered = len(available & {coverage_identity[row["question_id"]] for row in events})
        limited_coverage = bool(evidence and available and covered < len(available)
                                and covered * 2 <= len(available))
        if limited_coverage and status in {"strong", "proficient"}:
            status_label = f"{status_label} on practiced questions"

        topics.append({
            "concept_id": concept["id"],
            "name": concept["name"],
            "question_count": len(source_question_ids_by_concept.get(concept["id"], set())),
            "quiz_count": len(source_quiz_ids_by_concept.get(concept["id"], set())),
            "coverage_question_count": len(available),
            "coverage_answered_count": covered,
            "limited_coverage": limited_coverage,
            "broaden_coverage": limited_coverage and status in {"strong", "proficient"},
            "evidence": evidence,
            "attempt_count": len(exam_attempts),
            "study_session_count": len(study_sessions),
            "practice_run_count": len(exam_attempts) + len(study_sessions),
            "answered_question_count": len(answered),
            "correct": correct,
            "incorrect": incorrect,
            "accuracy": accuracy,
            "recent_evidence": len(recent),
            "recent_accuracy": recent_accuracy,
            **trend,
            "mastery": mastery,
            "status": status,
            "status_label": status_label,
            "is_weak": status == "weak",
            "last_activity": events[-1]["occurred_at"] if events else None,
            "days_since_activity": days_since,
        })

    rank = {"weak": 0, "developing": 1, "proficient": 2, "strong": 3, "insufficient": 4}
    topics.sort(key=lambda item: (rank.get(item["status"], 9), item["mastery"] if item["mastery"] is not None else 999, item["name"].casefold()))
    return topics


def _retention_schedule_for_topic(topic, now=None):
    """Return a transparent review schedule and retention-adjusted mastery."""
    now = now or datetime.now(timezone.utc)
    evidence = int(topic.get("evidence") or 0)
    mastery = topic.get("mastery")
    last_raw = topic.get("last_activity")

    last_dt = _parse_learning_datetime(last_raw)
    if evidence <= 0 or mastery is None or last_dt is None:
        return {
            "review_state": "unscheduled",
            "review_state_label": "Not scheduled",
            "review_interval_days": None,
            "next_review": None,
            "days_until_review": None,
            "days_overdue": 0,
            "is_due": False,
            "is_due_soon": False,
            "retained_mastery": mastery,
            "decay_points": 0.0,
            "decay_rate_per_day": 0.0,
        }

    # A small sample is a reason to build evidence, not to mark the topic overdue.
    if evidence < 3:
        interval_days = 1
        review_state = "build_evidence"
        review_label = "Build evidence"
        next_review_dt = last_dt
        days_until = 0
        days_overdue = 0
        is_due = False
        is_due_soon = False
        decay_days = 0.0
    else:
        if mastery < 60:
            interval_days = 1
        elif mastery < 75:
            interval_days = 3
        elif mastery < 90:
            interval_days = 7
        else:
            interval_days = 14
        next_review_dt = last_dt + timedelta(days=interval_days)
        delta_seconds = (next_review_dt - now).total_seconds()
        if delta_seconds <= 0:
            overdue_seconds = -delta_seconds
            days_overdue = int(math.ceil(overdue_seconds / 86400.0)) if overdue_seconds > 0 else 0
            review_state = "overdue" if days_overdue > 0 else "due"
            review_label = "Overdue" if days_overdue > 0 else "Due now"
            days_until = 0
            is_due = True
            is_due_soon = False
            decay_days = overdue_seconds / 86400.0
        else:
            days_until = int(math.ceil(delta_seconds / 86400.0))
            days_overdue = 0
            is_due = False
            is_due_soon = days_until <= 2
            review_state = "due_soon" if is_due_soon else "fresh"
            review_label = "Due soon" if is_due_soon else "Fresh"
            decay_days = 0.0

    decay_rate = round(min(2.0, max(0.5, 0.5 + max(0.0, 80.0 - float(mastery)) * 0.03)), 2)
    decay_points = round(min(35.0, decay_days * decay_rate), 1)
    retained = round(max(0.0, float(mastery) - decay_points), 1)

    return {
        "review_state": review_state,
        "review_state_label": review_label,
        "review_interval_days": interval_days,
        "next_review": next_review_dt.isoformat() if next_review_dt else None,
        "days_until_review": days_until,
        "days_overdue": days_overdue,
        "is_due": is_due,
        "is_due_soon": is_due_soon,
        "retained_mastery": retained,
        "decay_points": decay_points,
        "decay_rate_per_day": decay_rate,
    }


def _learning_topics_with_retention(
    cur,
    now=None,
    *,
    learning_intelligence_topics=_learning_intelligence_topics,
    retention_schedule_for_topic=_retention_schedule_for_topic,
    answer_events=None,
):
    if answer_events is None:
        topics = learning_intelligence_topics(cur, now=now)
    else:
        topics = learning_intelligence_topics(cur, now=now, answer_events=answer_events)
    for topic in topics:
        topic.update(retention_schedule_for_topic(topic, now=now))
    return topics


def _native_question_schedule_entry(events, *, now):
    """Derive one deterministic schedule from canonical correctness history.

    Correct-answer streaks progress through 1, 3, 7, 14, and 30 day
    intervals. An incorrect answer resets the next interval to one day. The
    values are deliberately small and explainable; this is not an FSRS model.
    """
    has_native_study = any(isinstance(event, dict) and event.get("study_contract") == 2 for event in events)
    unknown_study_time = any(isinstance(event, dict) and event.get("study_contract") == 2
                             and _parse_learning_datetime(event["occurred_at"]) is None for event in events)
    if not events or unknown_study_time:
        return {
            "schedule_state": "unscheduled",
            "schedule_state_label": "Not yet scheduled",
            "review_interval_days": None,
            "next_review": None,
            "days_until_review": None,
            "days_overdue": 0,
            "is_due": False,
            "is_upcoming": False,
            "correct_streak": 0,
            "last_result": None,
            "schedule_reason": ("Study evidence has an unknown or invalid time; its elapsed review interval cannot be determined."
                                if unknown_study_time else "No recorded answers yet."),
        }

    if has_native_study:
        # SQLite UTC and aware ISO timestamps can sort differently as text.
        # Compare instants for the elapsed-time rule; keep undated legacy
        # evidence last so the existing unknown-date fallback remains honest.
        events = sorted(events, key=lambda event: (_parse_learning_datetime(event["occurred_at"]) or datetime.max.replace(tzinfo=timezone.utc), int(event["id"])))
    events = [dict(event, was_correct=int(event.get("independent_success", event["was_correct"]))) if isinstance(event, dict) and event.get("study_contract") == 2 else event for event in events]
    # New independent Study successes qualify only after the previous interval.
    # Verified Exam and legacy Study evidence keep their established intervals.
    qualified = []
    streak = 0
    anchor = None
    interval = 1
    for event in events:
        stamp = _parse_learning_datetime(event["occurred_at"])
        if (isinstance(event, dict) and event.get("study_contract") == 2 and event["was_correct"]
                and anchor is not None and stamp is not None
                and stamp < anchor + timedelta(days=interval)):
            continue
        qualified.append(event)
        streak = streak + 1 if event["was_correct"] else 0
        interval = (1, 3, 7, 14, 30)[min(max(streak, 1), 5) - 1]
        anchor = stamp
    events = qualified
    last_event = events[-1]
    last_correct = bool(last_event["was_correct"])
    correct_streak = 0
    if last_correct:
        for event in reversed(events):
            if not bool(event["was_correct"]):
                break
            correct_streak += 1
    intervals = (1, 3, 7, 14, 30)
    interval_days = intervals[min(max(correct_streak, 1), len(intervals)) - 1]
    if not last_correct:
        interval_days = 1
    last_dt = _parse_learning_datetime(last_event["occurred_at"])
    if last_dt is None:
        return {
            "schedule_state": "unscheduled",
            "schedule_state_label": "Not yet scheduled",
            "review_interval_days": None,
            "next_review": None,
            "days_until_review": None,
            "days_overdue": 0,
            "is_due": False,
            "is_upcoming": False,
            "correct_streak": correct_streak,
            "last_result": "correct" if last_correct else "incorrect",
            "schedule_reason": "The most recent learning event has no usable date.",
        }

    next_review_dt = last_dt + timedelta(days=interval_days)
    delta_seconds = (next_review_dt - now).total_seconds()
    if delta_seconds <= 0:
        overdue_seconds = -delta_seconds
        days_overdue = (
            int(math.ceil(overdue_seconds / 86400.0))
            if overdue_seconds > 0
            else 0
        )
        state = "overdue" if days_overdue else "due"
        state_label = "Overdue" if days_overdue else "Due now"
        days_until = 0
        is_due = True
        is_upcoming = False
    else:
        days_overdue = 0
        days_until = int(math.ceil(delta_seconds / 86400.0))
        state = "upcoming"
        state_label = "Upcoming"
        is_due = False
        is_upcoming = True

    if last_correct:
        reason = (
            f"{correct_streak} consecutive correct response"
            f"{'s' if correct_streak != 1 else ''}; "
            f"review after {interval_days} day{'s' if interval_days != 1 else ''}."
        )
    else:
        reason = ("The first graded Study response needed correction or followed feedback/tool actions; review again after 1 day."
                  if isinstance(last_event, dict) and last_event.get("study_contract") == 2
                  else "The latest response was incorrect; review again after 1 day.")
    return {
        "schedule_state": state,
        "schedule_state_label": state_label,
        "review_interval_days": interval_days,
        "next_review": next_review_dt.isoformat(),
        "days_until_review": days_until,
        "days_overdue": days_overdue,
        "is_due": is_due,
        "is_upcoming": is_upcoming,
        "correct_streak": correct_streak,
        "last_result": "correct" if last_correct else "incorrect",
        "schedule_reason": reason,
    }


def _native_spaced_repetition_schedule(cur, now=None, *, scope=None, answer_events=None, separate_legacy_sources=False):
    """Schedule canonical source questions from existing learning events."""
    now = now or datetime.now(timezone.utc)
    question_rows = cur.execute("""
        SELECT q.id, q.quiz_id, q.question_number, q.question_text,
               COALESCE(q.question_type, 'choice') AS question_type,
               q.question_uid, q.canonical_question_uid,
               COALESCE(q.is_generated_copy, 0) AS is_generated_copy,
               z.generation_kind,
               COALESCE(z.source_file, '') AS source_file,
               COALESCE(z.title, '') AS quiz_title
        FROM questions q
        JOIN quizzes z ON z.id = q.quiz_id
        ORDER BY q.quiz_id, q.question_number, q.id
    """).fetchall()
    question_by_id = {row["id"]: row for row in question_rows}
    concept_links = cur.execute("""
        SELECT qc.question_id, c.name
        FROM question_concepts qc
        JOIN concepts c ON c.id = qc.concept_id
        ORDER BY qc.question_id, c.name COLLATE NOCASE, c.id
    """).fetchall()
    concepts_by_question = {}
    for link in concept_links:
        concepts_by_question.setdefault(link["question_id"], []).append(
            link["name"]
        )

    groups = {}
    unsupported_hotspots = 0
    question_to_key = _review_question_keys(cur, question_rows, separate_legacy_sources=separate_legacy_sources)
    for row in question_rows:
        key = question_to_key[row["id"]]
        group = groups.setdefault(
            key, {"source_rows": [], "concepts": {}, "events": []}
        )
        if is_generated_question(row):
            continue
        if scope is not None and not scope.allows_source(row):
            continue
        # A geometry-free history surrogate cannot be used by Due Questions.
        if is_hotspot_surrogate(row):
            unsupported_hotspots += 1
            continue
        group["source_rows"].append(row)
        for concept in concepts_by_question.get(row["id"], []):
            group["concepts"].setdefault(concept.casefold(), concept)

    for event in answer_events if answer_events is not None else _deduplicated_learning_answer_events(cur):
        if scope is not None:
            question = question_by_id.get(event["question_id"])
            if question is None or not scope.allows_question(question):
                continue
        key = question_to_key.get(event["question_id"])
        if key in groups:
            groups[key]["events"].append(event)

    questions = []
    for group in groups.values():
        if not group["source_rows"]:
            continue
        source = group["source_rows"][0]
        events = sorted(
            group["events"],
            key=lambda event: (
                str(event["occurred_at"] or ""), int(event["id"])
            ),
        )
        correct = sum(bool(event["was_correct"]) for event in events)
        schedule = _native_question_schedule_entry(events, now=now)
        questions.append({
            "question_id": source["id"],
            "source_question_ids": [row["id"] for row in group["source_rows"]],
            "quiz_id": source["quiz_id"],
            "quiz_title": source["quiz_title"],
            "question_number": source["question_number"],
            "question_text": source["question_text"],
            "question_type": source["question_type"],
            "concepts": sorted(group["concepts"].values(), key=str.casefold),
            "responses": len(events),
            "correct": correct,
            "incorrect": len(events) - correct,
            "accuracy": round(correct * 100.0 / len(events), 1) if events else None,
            "last_activity": events[-1]["occurred_at"] if events else None,
            **schedule,
        })

    state_order = {"overdue": 0, "due": 1, "upcoming": 2, "unscheduled": 3}
    questions.sort(key=lambda item: (
        state_order.get(item["schedule_state"], 9),
        item["next_review"] or "9999",
        item["quiz_id"],
        item["question_number"] if item["question_number"] is not None else 10**9,
        item["question_id"],
    ))
    due = [item for item in questions if item["is_due"]]
    overdue = [
        item for item in questions if item["schedule_state"] == "overdue"
    ]
    upcoming = [
        item for item in questions if item["schedule_state"] == "upcoming"
    ]
    due_next_7_days = [
        item for item in upcoming
        if item["days_until_review"] is not None
        and item["days_until_review"] <= 7
    ]
    unscheduled = [
        item for item in questions if item["schedule_state"] == "unscheduled"
    ]
    return {
        "questions": questions,
        "summary": {
            "eligible_questions": len(questions),
            "unsupported_hotspots": unsupported_hotspots,
            "due_now": len(due),
            "overdue": len(overdue),
            "upcoming": len(upcoming),
            "due_next_7_days": len(due_next_7_days),
            "unscheduled": len(unscheduled),
        },
        "model": {
            "intervals": "Consecutive correct responses use 1, 3, 7, 14, then 30 day intervals.",
            "incorrect": "An incorrect response resets the next interval to 1 day.",
            "identity": "Generated practice copies contribute results to their original question but are never scheduled separately.",
            "new_material": "Unseen eligible questions enter the schedule after their first recorded answer. Review image hotspots in their original quizzes; generated reviews cannot reconstruct their target geometry.",
        },
    }


def _review_schedule_payload(
    cur,
    now=None,
    *,
    learning_topics_with_retention=_learning_topics_with_retention,
    native_question_schedule=None,
    answer_events=None,
):
    if native_question_schedule is None:
        native_question_schedule = _native_spaced_repetition_schedule
    if answer_events is None:
        topics = learning_topics_with_retention(cur, now=now)
        question_schedule = native_question_schedule(cur, now=now)
    else:
        topics = learning_topics_with_retention(cur, now=now, answer_events=answer_events)
        question_schedule = native_question_schedule(cur, now=now, answer_events=answer_events)
    scheduled = [t for t in topics if t.get("evidence", 0) >= 3 and t.get("review_state") != "unscheduled"]
    due = [t for t in scheduled if t.get("review_state") in ("due", "overdue")]
    overdue = [t for t in scheduled if t.get("review_state") == "overdue"]
    due_soon = [t for t in scheduled if t.get("review_state") == "due_soon"]
    fresh = [t for t in scheduled if t.get("review_state") == "fresh"]
    retained = [t.get("retained_mastery") for t in scheduled if t.get("retained_mastery") is not None]
    avg_retained = round(sum(retained) / len(retained), 1) if retained else None
    order = {"overdue": 0, "due": 1, "due_soon": 2, "fresh": 3}
    scheduled.sort(key=lambda t: (
        order.get(t.get("review_state"), 9),
        t.get("next_review") or "9999",
        t.get("retained_mastery") if t.get("retained_mastery") is not None else 999,
        str(t.get("name") or "").casefold(),
    ))
    return {
        "topics": scheduled,
        "questions": question_schedule["questions"],
        "summary": {
            "scheduled_topics": len(scheduled),
            "due_now": len(due),
            "overdue": len(overdue),
            "due_soon": len(due_soon),
            "fresh": len(fresh),
            "average_retained_mastery": avg_retained,
        },
        "question_summary": question_schedule["summary"],
        "model": {
            "intervals": "Mastery below 60 = 1 day; 60-74 = 3 days; 75-89 = 7 days; 90+ = 14 days. Timing reflects practiced questions. You do not need to wait to try questions without recorded answers.",
            "decay": "Retention decay starts only after the scheduled review date. Lower-mastery topics decay faster; the displayed penalty is capped at 35 points.",
            "separation": "Base mastery already includes the existing 10% recency component. Retained mastery adds a separate post-due decay estimate for review timing without changing stored answers or accuracy.",
        },
        "question_model": question_schedule["model"],
    }


def _learning_intelligence_payload(
    cur, now=None, *, learning_topics_with_retention=_learning_topics_with_retention,
    answer_events=None,
):
    if answer_events is None:
        topics = learning_topics_with_retention(cur, now=now)
    else:
        topics = learning_topics_with_retention(cur, now=now, answer_events=answer_events)
    evidenced = [t for t in topics if t["evidence"] > 0]
    measurable = [t for t in topics if t["evidence"] >= 3]
    weak = [t for t in topics if t["status"] == "weak"]
    avg_accuracy = round(sum(t["accuracy"] for t in evidenced if t["accuracy"] is not None) / len(evidenced), 1) if evidenced else None
    avg_mastery = round(sum(t["mastery"] for t in measurable if t["mastery"] is not None) / len(measurable), 1) if measurable else None
    return {
        "topics": topics,
        "summary": {
            "concepts": len(topics),
            "concepts_with_evidence": len(evidenced),
            "measurable_concepts": len(measurable),
            "weak_areas": len(weak),
            "average_accuracy": avg_accuracy,
            "average_mastery": avg_mastery,
        },
        "model": {
            "mastery_formula": "55% overall accuracy + 20% recent accuracy (last 5) + 15% evidence + 10% recency",
            "evidence_credit": "Full evidence credit at 8 deduplicated responses",
            "recency_credit": "Recency credit is 100 within 7 days, 90 within 30 days, 75 within 90 days, 60 within 180 days, and 45 after 180 days; no activity receives 0",
            "minimum_evidence": "Fewer than 3 responses = Not enough data and mastery cannot exceed 59; 3-4 responses cannot exceed 74 mastery",
            "weak_area_rule": "At least 3 responses and mastery below 60 or accuracy below 60",
            "deduplication": "First graded response in current ordered Study sessions (latest for legacy Study), and one verified current Exam response per question/attempt",
            "trend": "At least 6 responses are required. DLMS compares two adjacent equal windows of 3-5 responses; a change under 15 percentage points is roughly stable.",
            "coverage": "Coverage counts distinct current tagged source questions with recorded answers, not repeat responses or generated copies. Half or fewer answered means limited coverage when source questions remain. Performance scores do not measure breadth or predict readiness.",
            "generated_practice": "Answers in generated practice follow explicit question lineage back to the source question when available. Exam copies must still match the source. Generated practice adds no source-question or quiz coverage.",
            "retention_separation": "Base mastery includes the existing recency component; retained mastery adds explicit post-due decay for review timing.",
        },
    }


def _learning_profile_payload(
    cur,
    *,
    learning_intelligence_payload=_learning_intelligence_payload,
    review_schedule_payload=_review_schedule_payload,
    scope=None,
):
    """Summarize learner-level progress from the explainable topic model."""
    payload = learning_intelligence_payload(cur)
    topics = payload.get("topics") or []
    review_schedule = review_schedule_payload(cur)
    evidenced = [t for t in topics if t.get("evidence", 0) > 0]
    measurable = [t for t in topics if t.get("evidence", 0) >= 3]
    weak = [t for t in topics if t.get("status") == "weak"]
    strong = [t for t in topics if t.get("status") == "strong"]
    proficient = [t for t in topics if t.get("status") == "proficient"]
    developing = [t for t in topics if t.get("status") == "developing"]
    insufficient = [t for t in topics if t.get("status") == "insufficient"]
    coverage_gaps = [t for t in topics if t.get("limited_coverage")]

    if scope is None:
        event_counts = cur.execute("""
            SELECT event_type, COUNT(*) AS count
            FROM learning_events
            GROUP BY event_type
        """).fetchall()
        event_counts = {r["event_type"]: r["count"] for r in event_counts}
        activity = cur.execute("""
            SELECT COUNT(DISTINCT CASE WHEN event_type='attempt_completed' THEN attempt_id END) AS completed_attempts,
                   COUNT(DISTINCT quiz_id) AS quizzes_studied,
                   MAX(occurred_at) AS last_activity
            FROM learning_events
        """).fetchone()
    else:
        rows = cur.execute("""
            SELECT event_type, question_id, quiz_id, attempt_id, occurred_at
            FROM learning_events
            WHERE question_id IS NOT NULL OR event_type = 'attempt_completed'
        """).fetchall()
        scoped = [event for event in rows
                  if event["question_id"] in scope.eligible_question_ids]
        scoped_exam_attempts = {
            event["attempt_id"] for event in scoped
            if event["event_type"] == "exam_answer" and event["attempt_id"]
        }
        completed = [event for event in rows
                     if event["event_type"] == "attempt_completed"
                     and event["attempt_id"] in scoped_exam_attempts]
        event_counts = {
            kind: sum(event["event_type"] == kind for event in scoped)
            for kind in ("study_answer", "exam_answer")
        }
        activity = {
            "completed_attempts": len({event["attempt_id"] for event in completed}),
            "quizzes_studied": len({event["quiz_id"] for event in scoped if event["quiz_id"] is not None}),
            # SQLite MAX ignores NULL; scoped aggregation must do the same.
            "last_activity": max((event["occurred_at"] for event in scoped + completed
                                  if event["occurred_at"] is not None), default=None),
        }

    due_topics = [t for t in review_schedule.get("topics", []) if t.get("review_state") in ("due", "overdue")]

    if weak:
        recommendation = {
            "kind": "review_weak",
            "title": "Review weak areas",
            "detail": f"Start with {weak[0]['name']} and {len(weak)-1} other weak topic{'s' if len(weak)-1 != 1 else ''}." if len(weak) > 1 else f"Start with {weak[0]['name']}.",
        }
    elif due_topics:
        recommendation = {
            "kind": "review_due",
            "title": "Review topics due for reinforcement",
            "detail": f"{due_topics[0]['name']} is due now" + (f" along with {len(due_topics)-1} other topic{'s' if len(due_topics)-1 != 1 else ''}." if len(due_topics) > 1 else "."),
        }
    elif coverage_gaps:
        topic = coverage_gaps[0]
        recommendation = {
            "kind": "broaden_coverage",
            "title": "Practice more of the topic",
            "detail": (
                f"{topic['name']}: {topic['coverage_answered_count']} of "
                f"{topic['coverage_question_count']} source questions have recorded answers. "
                "Use Try unanswered questions in Topic Details to broaden your practice."
            ),
        }
    elif insufficient:
        recommendation = {
            "kind": "build_evidence",
            "title": "Build more evidence",
            "detail": f"Practice {insufficient[0]['name']} until DLMS has at least three deduplicated responses.",
        }
    elif developing:
        recommendation = {
            "kind": "developing",
            "title": "Strengthen developing topics",
            "detail": f"Continue practice on {developing[0]['name']} to move toward proficiency.",
        }
    elif evidenced:
        recommendation = {
            "kind": "maintain",
            "title": "Maintain your progress",
            "detail": "No weak areas currently meet the evidence threshold. Continue mixed review to keep skills fresh.",
        }
    else:
        recommendation = {
            "kind": "start",
            "title": "Start building your learning profile",
            "detail": "Tag quiz questions with concepts and answer them in Study or Exam Mode.",
        }

    strongest = sorted(
        [t for t in measurable if t.get("mastery") is not None and not t.get("limited_coverage")],
        key=lambda t: (-t["mastery"], -t.get("evidence", 0), t["name"].casefold()),
    )[:5]
    weakest = sorted(
        weak,
        key=lambda t: (t.get("mastery") if t.get("mastery") is not None else 999, t.get("accuracy") if t.get("accuracy") is not None else 999, t["name"].casefold()),
    )[:5]

    return {
        "summary": payload.get("summary") or {},
        "status_counts": {
            "weak": len(weak),
            "developing": len(developing),
            "proficient": len(proficient),
            "strong": len(strong),
            "insufficient": len(insufficient),
        },
        "activity": {
            "study_answers": event_counts.get("study_answer", 0),
            "exam_answers": event_counts.get("exam_answer", 0),
            "completed_attempts": (activity["completed_attempts"] if activity else 0) or 0,
            "quizzes_studied": (activity["quizzes_studied"] if activity else 0) or 0,
            "last_activity": activity["last_activity"] if activity else None,
        },
        "strongest_topics": strongest,
        "weakest_topics": weakest,
        "recommendation": recommendation,
        "retention": review_schedule.get("summary") or {},
        "due_topics": due_topics[:5],
        "review_model": review_schedule.get("model") or {},
        "model": payload.get("model") or {},
    }


def _question_payload_from_db(
    cur, question_id, *, question_concepts=_question_concepts
):
    q = cur.execute("""
        SELECT id, question_number, question_text,
               COALESCE(question_type, 'choice') AS question_type,
               matching_round_size,
               COALESCE(matching_direction, 'term_to_definition') AS matching_direction,
               COALESCE(explanation, '') AS explanation,
               COALESCE(media_json, '{}') AS media_json,
               source_organization, source_dataset, source_version, source_url, source_license,
               question_uid, canonical_question_uid, source_question_uid,
               COALESCE(is_generated_copy, 0) AS is_generated_copy
        FROM questions WHERE id = ?
    """, (question_id,)).fetchone()
    if not q:
        return None
    item = {
        "number": q["question_number"],
        "type": q["question_type"],
        "question": q["question_text"],
        "explanation": q["explanation"] or "",
        "concepts": question_concepts(cur, q["id"]),
        "_lineage": {
            "source_question_id": q["id"],
            "question_uid": q["question_uid"],
            "canonical_question_uid": q["canonical_question_uid"],
            "source_question_uid": q["source_question_uid"],
            "is_generated_copy": bool(q["is_generated_copy"]),
        },
    }
    try:
        media = json.loads(q["media_json"] or "{}")
    except Exception:
        media = {}
    if isinstance(media, dict):
        item.update(media)
    source = {
        "organization": q["source_organization"],
        "dataset": q["source_dataset"],
        "version": q["source_version"],
        "url": q["source_url"],
        "license": q["source_license"],
    }
    if any(source.values()):
        item["source"] = source

    if q["question_type"] == "matching":
        pairs = cur.execute("""
            SELECT left_text, right_text, category, explanation, verification_json
            FROM matching_pairs WHERE question_id = ? ORDER BY pair_order, id
        """, (q["id"],)).fetchall()
        item["pairs"] = [{
            "left": r["left_text"], "right": r["right_text"],
            "category": r["category"] or "", "explanation": r["explanation"] or "",
            "verification": json.loads(r["verification_json"]) if r["verification_json"] else {},
        } for r in pairs]
        item["round_size"] = q["matching_round_size"]
        item["direction"] = q["matching_direction"]
    else:
        choices = cur.execute("""
            SELECT label, text, is_correct FROM choices
            WHERE question_id = ? ORDER BY choice_order, label, id
        """, (q["id"],)).fetchall()
        item["choices"] = [{"label": r["label"], "text": r["text"], "is_correct": bool(r["is_correct"])} for r in choices]
        item["correct"] = [r["label"] for r in choices if r["is_correct"]]
    return item


def _review_candidates_for_topics(cur, topics, *, scope=None):
    """Return unique source questions associated with the supplied concepts."""
    if not topics:
        return []
    coverage_first = len(topics) == 1 and topics[0].get("coverage_first")
    answered_ids = set()
    if coverage_first:
        answered_ids = {
            event["question_id"]
            for event in _deduplicated_learning_answer_events(cur)
            if scope is None or event["question_id"] in scope.eligible_question_ids
        }
        # Read canonical identities for generated answers as well as sources.
        answered_identities = {
            _topic_coverage_identity(row)
            for row in cur.execute("SELECT id, canonical_question_uid FROM questions")
            if row["id"] in answered_ids
        }
    topic_by_id = {t["concept_id"]: t for t in topics}
    rows = cur.execute("""
        SELECT q.id, qc.question_id, qc.concept_id, q.quiz_id, q.question_number,
               q.question_text, COALESCE(q.question_type, 'choice') AS question_type,
               q.question_uid, q.canonical_question_uid,
               COALESCE(q.is_generated_copy, 0) AS is_generated_copy,
               z.generation_kind, COALESCE(z.source_file, '') AS source_file,
               COALESCE(z.title, '') AS quiz_title
        FROM question_concepts qc
        JOIN questions q ON q.id = qc.question_id
        JOIN quizzes z ON z.id = q.quiz_id
        WHERE qc.concept_id IN (%s)
    """ % ",".join("?" for _ in topic_by_id), tuple(topic_by_id)).fetchall()
    grouped = {}
    for row in rows:
        if is_generated_question(row) or is_hotspot_surrogate(row):
            continue
        if scope is not None and not scope.allows_source(row):
            continue
        if coverage_first and _topic_coverage_identity(row) in answered_identities:
            continue
        g = grouped.setdefault(row["question_id"], {
            "question_id": row["question_id"], "quiz_id": row["quiz_id"],
            "question_number": row["question_number"], "question_text": row["question_text"],
            "topics": [],
        })
        topic = topic_by_id.get(row["concept_id"])
        if topic:
            g["topics"].append(topic)
    candidates = list(grouped.values())
    for candidate in candidates:
        candidate["priority_mastery"] = min((t.get("retained_mastery") if t.get("retained_mastery") is not None else t.get("mastery") if t.get("mastery") is not None else 100) for t in candidate["topics"])
        candidate["topic_names"] = sorted({t["name"] for t in candidate["topics"]}, key=str.casefold)

    unique_by_fingerprint = {}
    for candidate in candidates:
        source_row = next(
            row for row in rows if row["question_id"] == candidate["question_id"]
        )
        # Candidate diversity is a content-deduplication concern, separate
        # from learning lineage. Preserve the existing behavior of offering an
        # exact-equivalent prompt once in a generated review.
        fingerprint = _topic_coverage_identity(source_row) if coverage_first else duplicate_content_identity(
            source_row["question_type"],
            source_row["question_text"],
            question_id=source_row["question_id"],
        )
        existing = unique_by_fingerprint.get(fingerprint)
        if existing is None:
            candidate["fingerprint"] = fingerprint
            unique_by_fingerprint[fingerprint] = candidate
            continue
        topic_map = {t.get("concept_id"): t for t in existing.get("topics") or []}
        for topic in candidate.get("topics") or []:
            topic_map.setdefault(topic.get("concept_id"), topic)
        existing["topics"] = list(topic_map.values())
        existing["priority_mastery"] = min((t.get("retained_mastery") if t.get("retained_mastery") is not None else t.get("mastery") if t.get("mastery") is not None else 100) for t in existing["topics"])
        existing["topic_names"] = sorted({t["name"] for t in existing["topics"]}, key=str.casefold)
    candidates = list(unique_by_fingerprint.values())
    candidates.sort(key=lambda c: (c["priority_mastery"], -len(c["topics"]), c["quiz_id"], c["question_number"]))
    return candidates


def _smart_review_candidates(
    cur,
    *,
    learning_intelligence_topics=_learning_intelligence_topics,
    review_candidates_for_topics=_review_candidates_for_topics,
):
    """Return unique questions ranked by the weak concepts they reinforce."""
    topics = learning_intelligence_topics(cur)
    weak = [t for t in topics if t.get("status") == "weak"]
    return review_candidates_for_topics(cur, weak), weak


def _smart_review_select_candidates(candidates, weak, requested):
    """Select diverse Smart Review questions across weak concepts."""
    requested = max(1, int(requested or 1))
    weak_order = sorted(
        weak,
        key=lambda t: (
            t.get("mastery") if t.get("mastery") is not None else 999,
            t.get("accuracy") if t.get("accuracy") is not None else 999,
            str(t.get("name") or "").casefold(),
        ),
    )
    by_concept = {t["concept_id"]: [] for t in weak_order}
    for candidate in candidates:
        for topic in candidate.get("topics") or []:
            concept_id = topic.get("concept_id")
            if concept_id in by_concept:
                by_concept[concept_id].append(candidate)

    selected = []
    selected_ids = set()
    offsets = {concept_id: 0 for concept_id in by_concept}
    made_progress = True
    while len(selected) < requested and made_progress:
        made_progress = False
        for topic in weak_order:
            concept_id = topic["concept_id"]
            pool = by_concept.get(concept_id) or []
            idx = offsets[concept_id]
            while idx < len(pool) and pool[idx]["question_id"] in selected_ids:
                idx += 1
            offsets[concept_id] = idx + 1
            if idx >= len(pool):
                continue
            candidate = pool[idx]
            selected.append(candidate)
            selected_ids.add(candidate["question_id"])
            made_progress = True
            if len(selected) >= requested:
                break

    if len(selected) < requested:
        for candidate in candidates:
            if candidate["question_id"] in selected_ids:
                continue
            selected.append(candidate)
            selected_ids.add(candidate["question_id"])
            if len(selected) >= requested:
                break
    return selected


def _review_select_candidates(
    candidates,
    topics,
    requested,
    *,
    smart_review_select_candidates=_smart_review_select_candidates,
):
    return smart_review_select_candidates(candidates, topics, requested)


def _adaptive_study_candidates(
    cur,
    now=None,
    *,
    learning_topics_with_retention=_learning_topics_with_retention,
    scope=None,
    answer_events=None,
    separate_legacy_sources=False,
):
    """Rank canonical source questions for a deterministic adaptive session.

    Priority points intentionally use only existing, explainable evidence:
    weak concepts (+40), developing concepts (+15), review timing (+8 to +25),
    recent/previous misses (+10 to +35), low recent accuracy (+15), and unseen
    or stale material (+5 to +20). More than two prior responses gradually
    reduce priority, capped at 15 points, so frequently repeated questions do
    not crowd out other useful material.
    """
    now = now or datetime.now(timezone.utc)
    if answer_events is None:
        topics = learning_topics_with_retention(cur, now=now)
    else:
        topics = learning_topics_with_retention(cur, now=now, answer_events=answer_events)
    topics_by_id = {topic["concept_id"]: topic for topic in topics}

    question_rows = cur.execute("""
        SELECT q.id, q.quiz_id, q.question_number, q.question_text,
               COALESCE(q.question_type, 'choice') AS question_type,
               q.question_uid, q.canonical_question_uid,
               COALESCE(q.is_generated_copy, 0) AS is_generated_copy,
               z.generation_kind,
               COALESCE(z.source_file, '') AS source_file,
               COALESCE(z.title, '') AS quiz_title
        FROM questions q
        JOIN quizzes z ON z.id = q.quiz_id
        ORDER BY q.quiz_id, q.question_number, q.id
    """).fetchall()
    question_by_id = {row["id"]: row for row in question_rows}
    concept_links = cur.execute("""
        SELECT question_id, concept_id
        FROM question_concepts
        ORDER BY question_id, concept_id
    """).fetchall()
    concepts_by_question = {}
    for link in concept_links:
        concepts_by_question.setdefault(link["question_id"], []).append(
            link["concept_id"]
        )

    groups = {}
    question_to_key = _review_question_keys(cur, question_rows, separate_legacy_sources=separate_legacy_sources)
    for row in question_rows:
        key = question_to_key[row["id"]]
        group = groups.setdefault(
            key,
            {
                "source_rows": [],
                "concept_ids": set(),
                "events": [],
            },
        )
        if is_generated_question(row) or is_hotspot_surrogate(row):
            continue
        if scope is not None and not scope.allows_source(row):
            continue
        group["source_rows"].append(row)
        group["concept_ids"].update(concepts_by_question.get(row["id"], []))

    for event in answer_events if answer_events is not None else _deduplicated_learning_answer_events(cur):
        if scope is not None:
            question = question_by_id.get(event["question_id"])
            if question is None or not scope.allows_question(question):
                continue
        key = question_to_key.get(event["question_id"])
        if key in groups:
            groups[key]["events"].append(event)

    candidates = []
    for group in groups.values():
        if not group["source_rows"]:
            continue
        source = group["source_rows"][0]
        events = sorted(
            group["events"],
            key=lambda row: (str(row["occurred_at"] or ""), int(row["id"])),
        )
        linked_topics = [
            topics_by_id[concept_id]
            for concept_id in sorted(group["concept_ids"])
            if concept_id in topics_by_id
        ]
        evidence = len(events)
        recent = events[-5:]
        recent_accuracy = None
        if recent:
            recent_accuracy = round(
                sum(int(row["was_correct"] or 0) for row in recent)
                * 100.0
                / len(recent),
                1,
            )

        last_activity = events[-1]["occurred_at"] if events else None
        last_activity_dt = _parse_learning_datetime(last_activity)
        days_since_activity = None
        if last_activity_dt is not None:
            days_since_activity = max(
                0, int((now - last_activity_dt).total_seconds() // 86400)
            )

        incorrect_events = [
            event for event in events if int(event["was_correct"] or 0) == 0
        ]
        last_miss = incorrect_events[-1] if incorrect_events else None
        last_miss_dt = (
            _parse_learning_datetime(last_miss["occurred_at"])
            if last_miss is not None
            else None
        )
        days_since_miss = None
        if last_miss_dt is not None:
            days_since_miss = max(
                0, int((now - last_miss_dt).total_seconds() // 86400)
            )

        score = 0
        components = {}
        reasons = []
        weak_topics = [topic for topic in linked_topics if topic["status"] == "weak"]
        developing_topics = [
            topic for topic in linked_topics if topic["status"] == "developing"
        ]
        if weak_topics:
            components["weak_concept"] = 40
            reasons.append(
                "Weak concept: "
                + ", ".join(topic["name"] for topic in weak_topics[:2])
            )
        elif developing_topics:
            components["developing_concept"] = 15
            reasons.append(
                "Developing concept: "
                + ", ".join(topic["name"] for topic in developing_topics[:2])
            )

        review_states = {topic.get("review_state") for topic in linked_topics}
        if "overdue" in review_states:
            components["review_recency"] = 25
            reasons.append("Concept review is overdue")
        elif "due" in review_states:
            components["review_recency"] = 18
            reasons.append("Concept review is due")
        elif "due_soon" in review_states:
            components["review_recency"] = 8
            reasons.append("Concept review is due soon")

        if any(event.get("assisted") and event.get("first_correct") for event in events):
            components["assisted_review"] = 20
            reasons.append("A correct Study answer followed feedback or a tool action; independent success is not established")
        if last_miss is not None:
            if days_since_miss is not None and days_since_miss <= 14:
                components["recent_miss"] = 35
                reasons.append("Missed within the last 14 days")
            elif days_since_miss is not None and days_since_miss <= 30:
                components["recent_miss"] = 20
                reasons.append("Missed within the last 30 days")
            else:
                components["previous_miss"] = 10
                reasons.append("Previously missed")

        if len(recent) >= 3 and recent_accuracy is not None and recent_accuracy < 60:
            components["low_recent_accuracy"] = 15
            reasons.append("Recent accuracy is below 60%")

        if evidence == 0:
            components["study_recency"] = 20
            reasons.append("Not studied yet")
        elif days_since_activity is not None and days_since_activity >= 30:
            components["study_recency"] = 20
            reasons.append(f"Not reviewed for {days_since_activity} days")
        elif days_since_activity is not None and days_since_activity >= 14:
            components["study_recency"] = 12
            reasons.append(f"Not reviewed for {days_since_activity} days")
        elif days_since_activity is not None and days_since_activity >= 7:
            components["study_recency"] = 5
            reasons.append(f"Not reviewed for {days_since_activity} days")

        repeat_penalty = min(15, max(0, evidence - 2) * 3)
        if repeat_penalty:
            components["repeat_penalty"] = -repeat_penalty
        score = sum(components.values())
        if not reasons:
            reasons.append("Mixed review for continued practice")

        candidates.append(
            {
                "question_id": source["id"],
                "quiz_id": source["quiz_id"],
                "question_number": source["question_number"],
                "question_text": source["question_text"],
                "question_type": source["question_type"],
                "source_question_ids": [row["id"] for row in group["source_rows"]],
                "topics": linked_topics,
                "topic_names": sorted(
                    {topic["name"] for topic in linked_topics}, key=str.casefold
                ),
                "concept_ids": sorted(group["concept_ids"]),
                "priority_score": score,
                "score_components": components,
                "selection_reasons": reasons,
                "evidence": evidence,
                "recent_accuracy": recent_accuracy,
                "last_activity": last_activity,
                "days_since_activity": days_since_activity,
                "days_since_miss": days_since_miss,
            }
        )

    candidates.sort(
        key=lambda candidate: (
            -candidate["priority_score"],
            candidate["evidence"],
            -(
                candidate["days_since_activity"]
                if candidate["days_since_activity"] is not None
                else 10**9
            ),
            candidate["quiz_id"],
            candidate["question_number"],
            candidate["question_id"],
        )
    )
    return candidates


def _adaptive_study_select_candidates(candidates, requested, *, previous=()):
    """Select deterministically while spreading concepts and source quizzes."""
    requested = max(1, int(requested or 1))
    remaining = list(enumerate(candidates))
    selected = []
    concept_uses = {}
    quiz_uses = {}
    for candidate in previous:
        for concept_id in candidate.get("concept_ids") or []:
            concept_uses[concept_id] = concept_uses.get(concept_id, 0) + 1
        quiz_id = candidate.get("quiz_id")
        quiz_uses[quiz_id] = quiz_uses.get(quiz_id, 0) + 1
    while remaining and len(selected) < requested:
        ranked = []
        for original_index, candidate in remaining:
            concept_ids = candidate.get("concept_ids") or []
            diversity_penalty = 8 * max(
                (concept_uses.get(concept_id, 0) for concept_id in concept_ids),
                default=0,
            )
            quiz_id = candidate.get("quiz_id")
            if quiz_id is not None:
                diversity_penalty += 4 * quiz_uses.get(quiz_id, 0)
            ranked.append(
                (
                    -(candidate.get("priority_score", 0) - diversity_penalty),
                    original_index,
                    candidate,
                )
            )
        _adjusted, original_index, chosen = min(ranked, key=lambda item: item[:2])
        selected.append(chosen)
        for concept_id in chosen.get("concept_ids") or []:
            concept_uses[concept_id] = concept_uses.get(concept_id, 0) + 1
        quiz_id = chosen.get("quiz_id")
        if quiz_id is not None:
            quiz_uses[quiz_id] = quiz_uses.get(quiz_id, 0) + 1
        remaining = [item for item in remaining if item[0] != original_index]
    return selected


def _daily_review_plan(
    cur,
    *,
    registry,
    installed_content_packs,
    now=None,
    review_schedule_payload=_review_schedule_payload,
    learning_intelligence_payload=_learning_intelligence_payload,
    adaptive_study_candidates=_adaptive_study_candidates,
    due_batch_size=DEFAULT_DUE_QUESTION_BATCH_SIZE,
    scope=None,
    answer_events=None,
):
    """Compatibility boundary for callers of the original learning service."""
    # The caller can explicitly supply reconciled evidence for this read.
    # Without that opt-in, keep injected test/custom providers on their old
    # call contract. Canonical providers can share the same immutable facts.
    if answer_events is None and (
            review_schedule_payload is _review_schedule_payload
            and learning_intelligence_payload is _learning_intelligence_payload
            and adaptive_study_candidates is _adaptive_study_candidates):
        answer_events = _deduplicated_learning_answer_events(cur)
    if answer_events is not None:
        events = answer_events
        review_schedule_payload = lambda cursor, now=None, provider=review_schedule_payload: provider(
            cursor, now=now, answer_events=events)
        learning_intelligence_payload = lambda cursor, now=None, provider=learning_intelligence_payload: provider(
            cursor, now=now, answer_events=events)
        adaptive_study_candidates = lambda cursor, now=None, provider=adaptive_study_candidates: provider(
            cursor, now=now, answer_events=events)
        learning_answer_events = lambda cursor: events
    else:
        learning_answer_events = _deduplicated_learning_answer_events
    return build_daily_review_plan(
        cur,
        registry=registry,
        installed_content_packs=installed_content_packs,
        now=now,
        review_schedule_payload=review_schedule_payload,
        learning_intelligence_payload=learning_intelligence_payload,
        adaptive_study_candidates=adaptive_study_candidates,
        learning_answer_events=learning_answer_events,
        parse_datetime=_parse_learning_datetime,
        due_batch_size=due_batch_size,
        scope=scope,
    )


def _response_selected_labels(value):
    """Normalize recorded choice selections into stable A-Z labels."""
    if isinstance(value, str):
        raw = re.split(r"[,;\s]+", value.strip())
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        return []
    out = []
    seen = set()
    for item in raw:
        label = str(item or "").strip().upper()
        if re.fullmatch(r"[A-Z]", label) and label not in seen:
            seen.add(label)
            out.append(label)
    return out


def _question_diagnostics_payload(
    cur,
    *,
    question_concepts=_question_concepts,
    response_selected_labels=_response_selected_labels,
    scope=None,
):
    """DLMS-015/016: explainable confusion and question-quality signals."""
    qrows = cur.execute("""
        SELECT q.id, q.quiz_id, q.question_number, q.question_text,
               COALESCE(q.question_type,'choice') AS question_type,
               q.question_uid, q.canonical_question_uid,
               COALESCE(q.is_generated_copy, 0) AS is_generated_copy,
               z.generation_kind, z.title AS quiz_title,
               COALESCE(z.source_file,'') AS source_file
        FROM questions q JOIN quizzes z ON z.id=q.quiz_id
        ORDER BY q.id
    """).fetchall()

    groups = {}
    question_to_key = {}
    review_keys = _review_question_keys(cur, qrows)
    for q in qrows:
        if scope is not None and not scope.allows_question(q):
            continue
        qtype = (q['question_type'] or 'choice').lower()
        # An edited source and an older generated copy can share lineage but
        # have different wording or keys. Never merge their option dictionaries.
        choices = tuple(tuple(row) for row in cur.execute(
            "SELECT label,text,is_correct FROM choices WHERE question_id=? ORDER BY choice_order,label,id",
            (q['id'],)
        )) if qtype == 'choice' else ()
        key = (review_keys[q['id']], qtype, q['question_text'], choices)
        question_to_key[q['id']] = key
        g = groups.setdefault(key, {
            'question_type': qtype, 'question_text': q['question_text'] or '',
            'question_ids': [], 'source_question_ids': [], 'quiz_titles': set(),
            'concepts': set(), 'choice_map': {}, 'correct_labels': set(),
        })
        g['question_ids'].append(q['id'])
        g['quiz_titles'].add(q['quiz_title'] or '')
        if not is_generated_question(q):
            g['source_question_ids'].append(q['id'])
        for concept in question_concepts(cur, q['id']):
            g['concepts'].add(concept)
        for label, text, is_correct in choices:
            label = str(label or '').upper()
            if label:
                g['choice_map'][label] = text or ''
            if is_correct:
                g['correct_labels'].add(label)

    # Explain only exclusions in the learner's selected scope, including
    # groups with no current answers. Count each deduplicated response once.
    evidence_by_group = {}
    excluded = Counter()
    for event in _deduplicated_learning_answer_events(cur, excluded_exam_answers=excluded):
        key = question_to_key.get(event['question_id'])
        if key in groups:
            evidence_by_group.setdefault(key, []).append(event)
    excluded_exam_answers = sum(excluded[qid] for qid in question_to_key)

    question_rows = []
    confusion = {}
    for key, group in groups.items():
        events = evidence_by_group.get(key, [])
        evidence = len(events)
        correct = sum(1 for event in events if int(event['was_correct'] or 0) == 1)
        incorrect = evidence - correct
        accuracy = round(correct / evidence * 100, 1) if evidence else None
        option_counts = {label: 0 for label in group['choice_map']}
        incorrect_option_counts = {label: 0 for label in group['choice_map']}
        for event in events:
            try:
                payload = json.loads(event['response_json'] or '{}')
            except Exception:
                payload = {}
            selected = response_selected_labels(payload.get('selected'))
            for label in selected:
                if label in option_counts:
                    option_counts[label] += 1
            if not int(event['was_correct'] or 0) and group['question_type'] == 'choice':
                wrong = [item for item in selected if item not in group['correct_labels']]
                missing = [item for item in group['correct_labels'] if item not in selected]
                for wrong_label in wrong:
                    incorrect_option_counts[wrong_label] = incorrect_option_counts.get(wrong_label, 0) + 1
                    targets = missing or sorted(group['correct_labels'])
                    for correct_label in targets:
                        confusion_key = (group['choice_map'].get(wrong_label, wrong_label), group['choice_map'].get(correct_label, correct_label))
                        row = confusion.setdefault(confusion_key, {'selected_text': confusion_key[0], 'correct_text': confusion_key[1], 'count': 0, 'question_keys': set(), 'concepts': set()})
                        row['count'] += 1
                        row['question_keys'].add(key)
                        row['concepts'].update(group['concepts'])

        signals = []
        if evidence < 5:
            status = 'insufficient'
            status_label = 'Not enough data'
        else:
            if accuracy is not None and accuracy < 40:
                signals.append('Very difficult / review wording or coverage')
            elif accuracy is not None and accuracy < 60:
                signals.append('High miss rate')
            if evidence >= 10 and accuracy is not None and accuracy >= 95:
                signals.append('Very easy')
            if group['question_type'] == 'choice' and evidence >= 8:
                for label, count in incorrect_option_counts.items():
                    if count >= 3 and (count / evidence) >= 0.30:
                        signals.append(f"Strong distractor: {label}")
                for label, count in option_counts.items():
                    if label not in group['correct_labels'] and count == 0:
                        signals.append(f"Unused distractor: {label}")
            status = 'review' if signals else 'healthy'
            status_label = 'Review suggested' if signals else 'Healthy'
        question_rows.append({
            'question_text': group['question_text'], 'question_type': group['question_type'],
            'source_question_count': len(group['source_question_ids']), 'evidence': evidence,
            'correct': correct, 'incorrect': incorrect, 'accuracy': accuracy,
            'status': status, 'status_label': status_label, 'signals': signals,
            'concepts': sorted(group['concepts'], key=str.casefold),
            'quiz_titles': sorted(item for item in group['quiz_titles'] if item),
            'option_selection_counts': option_counts,
        })

    question_rows.sort(key=lambda row: ({'review': 0, 'healthy': 1, 'insufficient': 2}.get(row['status'], 9), row['accuracy'] if row['accuracy'] is not None else 999, row['question_text'].casefold()))
    confusions = []
    for row in confusion.values():
        if row['count'] < 2:
            continue
        confusions.append({'selected_text': row['selected_text'], 'correct_text': row['correct_text'], 'count': row['count'], 'question_count': len(row['question_keys']), 'concepts': sorted(row['concepts'], key=str.casefold)})
    confusions.sort(key=lambda row: (-row['count'], -row['question_count'], row['selected_text'].casefold(), row['correct_text'].casefold()))

    measurable = [question for question in question_rows if question['evidence'] >= 5]
    return {
        'summary': {
            'questions_with_evidence': sum(1 for question in question_rows if question['evidence'] > 0),
            'questions_measurable': len(measurable),
            'review_suggested': sum(1 for question in question_rows if question['status'] == 'review'),
            'confusion_pairs': len(confusions),
            'excluded_exam_answers': excluded_exam_answers,
        },
        'confusions': confusions[:50], 'questions': question_rows,
        'model': {
            'confusion_rule': 'Repeated incorrect selected-answer → correct-answer pair, minimum 2 occurrences.',
            'quality_rule': 'Signals are review prompts, not proof a question is bad. Minimum 5 responses for general quality classification; distractor signals require at least 8.',
            'clone_handling': 'Generated review copies can share evidence with their source when the question wording, choice texts and answer key match.'
        }
    }
