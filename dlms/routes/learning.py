"""Learning-event, adaptive-review, and learner-intelligence routes."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
import hashlib
from io import BytesIO
from typing import Any

from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, send_from_directory

from dlms.services.attempts import ExamSourceChanged, ExamWorkspaceChanged
from dlms.services.study_sessions import StudyConflict
from dlms.services.question_identity import is_hotspot_surrogate

from dlms.services.daily_review import (
    DEFAULT_DUE_QUESTION_BATCH_SIZE,
    MAX_DUE_QUESTION_BATCH_SIZE,
)


Dependency = Callable[..., Any]


@dataclass(frozen=True)
class LearningRouteDependencies:
    """Configured application services required by learner-state routes."""

    static_folder: Dependency
    static_root: Dependency
    get_db: Dependency
    learning_scope_summary: Dependency
    set_learning_scope: Dependency
    learning_payload_error: Dependency
    persist_attempt: Dependency
    persist_study_learning_event: Dependency
    generated_practice_status: Dependency
    complete_generated_practice: Dependency
    learning_foundation_summary: Dependency
    smart_review_candidates: Dependency
    smart_review_select_candidates: Dependency
    review_candidates_for_topics: Dependency
    review_select_candidates: Dependency
    adaptive_study_candidates: Dependency
    adaptive_study_select_candidates: Dependency
    daily_review_plan: Dependency
    question_payload_from_db: Dependency
    publish_quiz: Dependency
    review_schedule_payload: Dependency
    question_diagnostics_payload: Dependency
    learning_profile_payload: Dependency
    learning_intelligence_payload: Dependency
    ai_study_package_snapshot: Dependency


def _bind_dependencies(view_func, dependencies):
    @wraps(view_func)
    def bound_view(**view_args):
        return view_func(dependencies, **view_args)

    return bound_view


# The service validates and records the attempt; this route converts invalid input into a client error and rolls back failed requests.
def record_attempt(dependencies):
    data = request.get_json(silent=True)

    conn = dependencies.get_db()
    cur = conn.cursor()

    try:
        acknowledgement = dependencies.persist_attempt(conn, cur, data)
        return jsonify(acknowledgement), 200
    except ExamWorkspaceChanged as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "exam_workspace_changed"}), 409
    except ExamSourceChanged as exc:
        conn.rollback()
        return jsonify({"error": str(exc), "code": "exam_source_changed"}), 409
    except dependencies.learning_payload_error() as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        conn.rollback()
        print(f"DB ERROR in /record_attempt: {exc}")
        return jsonify({"error": "The quiz attempt could not be recorded."}), 500
    finally:
        conn.close()


# Keep a study-state conflict distinct from invalid input so callers receive a conflict response rather than a generic error.
def record_study_learning_event(dependencies):
    data = request.get_json(silent=True)

    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        acknowledgement, status = dependencies.persist_study_learning_event(
            conn, cur, data
        )
        return jsonify(acknowledgement), status
    except StudyConflict as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 409
    except dependencies.learning_payload_error() as exc:
        conn.rollback()
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        conn.rollback()
        print(f"[LEARNING EVENT ERROR] {type(exc).__name__}: {exc}")
        return jsonify({"error": "The learning event could not be recorded."}), 500
    finally:
        conn.close()


def generated_practice_status_api(dependencies, quiz_id):
    conn = dependencies.get_db()
    try:
        return jsonify(dependencies.generated_practice_status(conn.cursor(), quiz_id))
    finally:
        conn.close()


def complete_generated_practice_api(dependencies):
    conn = dependencies.get_db()
    try:
        result = dependencies.complete_generated_practice(
            conn.cursor(), request.get_json(silent=True)
        )
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        print(f"[GENERATED PRACTICE COMPLETION ERROR] {type(exc).__name__}: {exc}")
        return jsonify({"error": "Review completion could not be saved. Retry without leaving this quiz."}), 500
    finally:
        conn.close()


def learning_foundation_summary(dependencies):
    """Diagnostics for DLMS-006/007; dashboards build on this data."""
    conn = dependencies.get_db()
    cur = conn.cursor()
    out = dependencies.learning_foundation_summary(cur)
    conn.close()
    return jsonify(out)


def daily_review_plan_api(dependencies):
    """Return the derived DLMS-126 action plan for the Dashboard."""
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        return jsonify(dependencies.daily_review_plan(cur))
    finally:
        conn.close()


def smart_review_preview_api(dependencies):
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        candidates, weak = dependencies.smart_review_candidates(cur)
        return jsonify(
            {
                "weak_topics": [
                    {
                        "name": topic["name"],
                        "mastery": topic["mastery"],
                        "accuracy": topic["accuracy"],
                        "evidence": topic["evidence"],
                    }
                    for topic in weak
                ],
                "candidate_questions": len(candidates),
                "questions": [
                    {
                        "question_id": candidate["question_id"],
                        "question": candidate["question_text"],
                        "topics": candidate["topic_names"],
                    }
                    for candidate in candidates[:50]
                ],
            }
        )
    finally:
        conn.close()


def _review_action_wants_json():
    # Interactive review forms preserve the active page on success and failure.
    # Ordinary form submissions retain the existing redirect contract.
    return request.accept_mimetypes["application/json"] > request.accept_mimetypes["text/html"]


def _review_action_unavailable(message, category="info"):
    if _review_action_wants_json():
        return jsonify(error=message), 422
    flash(message, category)
    return redirect("/learning-intelligence")


def _review_action_destination(html_name, quiz_title):
    destination = f"/quizzes/{html_name}"
    if _review_action_wants_json():
        return jsonify(url=destination, title=quiz_title)
    return redirect(destination)


# Generate questions from tagged source content only when the weak topics have enough evidence to qualify.
def smart_review_generate(dependencies):
    try:
        requested = int(request.form.get("question_count", "20"))
    except (TypeError, ValueError):
        requested = 20
    requested = max(3, min(requested, 50))

    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        candidates, weak = dependencies.smart_review_candidates(cur)
        if not weak:
            return _review_action_unavailable(
                "No weak areas currently meet the evidence threshold. "
                "Practice tagged questions to build more evidence."
            )
        if not candidates:
            return _review_action_unavailable(
                "Weak areas were detected, but no tagged source questions "
                "are available for review.",
                "error",
            )
        selected = dependencies.smart_review_select_candidates(
            candidates, weak, requested
        )
        quiz_data = []
        for number, candidate in enumerate(selected, start=1):
            item = dependencies.question_payload_from_db(
                cur, candidate["question_id"]
            )
            # A source could change between candidate selection and this read.
            # Never publish its geometry-free hotspot history surrogate.
            if not item or is_hotspot_surrogate(item):
                continue
            item["number"] = len(quiz_data) + 1
            quiz_data.append(item)
    finally:
        conn.close()

    if not quiz_data:
        return _review_action_unavailable("No usable source questions were available for Smart Review.", "error")

    topic_names = [topic["name"] for topic in weak[:3]]
    suffix = ", ".join(topic_names)
    if len(weak) > 3:
        suffix += f" +{len(weak) - 3} more"
    quiz_title = f"Smart Review — {suffix}"
    _quiz_id, html_name = dependencies.publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="smart_review",
        generation_kind="smart_review",
        exam_minutes=90,
        snapshot_existing_assets=True,
    )
    return _review_action_destination(html_name, quiz_title)


def adaptive_study_generate(dependencies):
    """Build a deterministic mixed study session from existing learner evidence."""
    try:
        requested = int(request.form.get("question_count", "20"))
    except (TypeError, ValueError):
        requested = 20
    requested = max(1, min(requested, 50))

    quiz_data = []
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        candidates = dependencies.adaptive_study_candidates(cur)
        if not candidates:
            flash(
                "Add at least one quiz question before starting an adaptive study session.",
                "info",
            )
            return redirect("/learning-intelligence")
        selected = dependencies.adaptive_study_select_candidates(
            candidates, requested
        )
        for number, candidate in enumerate(selected, start=1):
            item = dependencies.question_payload_from_db(
                cur, candidate["question_id"]
            )
            # A source could change between candidate selection and this read.
            # Never publish its geometry-free hotspot history surrogate.
            if not item or is_hotspot_surrogate(item):
                continue
            item["number"] = len(quiz_data) + 1
            quiz_data.append(item)
    finally:
        conn.close()

    if not quiz_data:
        flash(
            "No usable source questions were available for adaptive study.",
            "error",
        )
        return redirect("/learning-intelligence")

    _quiz_id, html_name = dependencies.publish_quiz(
        "Adaptive Study — What I Need Most",
        quiz_data,
        filename_prefix="adaptive_study",
        generation_kind="adaptive_study",
        exam_minutes=90,
        snapshot_existing_assets=True,
    )
    return redirect(f"/quizzes/{html_name}")


def concept_review_generate(dependencies):
    """Build focused practice from one canonical concept and its source quizzes."""
    try:
        concept_id = int(request.form.get("concept_id", ""))
    except (TypeError, ValueError):
        concept_id = 0
    try:
        requested = int(request.form.get("question_count", "20"))
    except (TypeError, ValueError):
        requested = 20
    requested = max(1, min(requested, 50))

    if concept_id < 1:
        return _review_action_unavailable("Choose a valid concept for focused review.", "error")

    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        payload = dependencies.learning_intelligence_payload(cur)
        topic = next(
            (
                candidate
                for candidate in payload.get("topics") or []
                if candidate.get("concept_id") == concept_id
            ),
            None,
        )
        if topic is None:
            return _review_action_unavailable("That concept is no longer available.", "error")

        coverage_first = request.form.get("practice_mode") == "coverage"
        candidates = dependencies.review_candidates_for_topics(
            cur, [dict(topic, coverage_first=True)] if coverage_first else [topic]
        )
        if not candidates:
            if coverage_first:
                return _review_action_unavailable("No tagged source questions without a recorded answer are available for that concept.")
            return _review_action_unavailable("No tagged source questions are available for that concept.")

        selected = dependencies.review_select_candidates(
            candidates, [topic], requested
        )
        quiz_data = []
        for number, candidate in enumerate(selected, start=1):
            item = dependencies.question_payload_from_db(
                cur, candidate["question_id"]
            )
            # A source could change between candidate selection and this read.
            # Never publish its geometry-free hotspot history surrogate.
            if not item or is_hotspot_surrogate(item):
                continue
            item["number"] = len(quiz_data) + 1
            quiz_data.append(item)
        topic_name = topic["name"]
    finally:
        conn.close()

    if not quiz_data:
        return _review_action_unavailable("No usable source questions were available for Concept Review.", "error")

    quiz_title = f"Concept Review — {topic_name}"
    _quiz_id, html_name = dependencies.publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="concept_review",
        generation_kind="concept_review",
        exam_minutes=90,
        snapshot_existing_assets=True,
    )
    return _review_action_destination(html_name, quiz_title)


def review_schedule_page(dependencies):
    return send_from_directory(dependencies.static_folder(), "review-schedule.html")


def review_schedule_api(dependencies):
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        return jsonify(dependencies.review_schedule_payload(cur))
    finally:
        conn.close()


def _topics_for_review_scope(topics, scope):
    if scope == "upcoming":
        return [
            topic
            for topic in topics
            if topic.get("review_state") in ("overdue", "due", "due_soon")
        ]
    if scope == "all":
        return topics
    return [
        topic
        for topic in topics
        if topic.get("review_state") in ("overdue", "due")
    ]


# Apply the selected schedule scope before looking up candidates; this endpoint previews options without generating a new quiz.
def spaced_review_preview_api(dependencies):
    scope = str(request.args.get("scope") or "due").strip().lower()
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        schedule = dependencies.review_schedule_payload(cur)
        topics = schedule.get("topics") or []
        chosen = _topics_for_review_scope(topics, scope)
        candidates = dependencies.review_candidates_for_topics(cur, chosen)
        return jsonify(
            {
                "scope": scope,
                "topics": [
                    {
                        "name": topic["name"],
                        "review_state": topic["review_state"],
                        "next_review": topic["next_review"],
                        "retained_mastery": topic["retained_mastery"],
                    }
                    for topic in chosen
                ],
                "candidate_questions": len(candidates),
                "questions": [
                    {
                        "question_id": candidate["question_id"],
                        "question": candidate["question_text"],
                        "topics": candidate["topic_names"],
                    }
                    for candidate in candidates[:50]
                ],
            }
        )
    finally:
        conn.close()


def spaced_review_generate(dependencies):
    try:
        requested = int(request.form.get("question_count", "20"))
    except (TypeError, ValueError):
        requested = 20
    requested = max(1, min(requested, 50))
    scope = str(request.form.get("scope") or "due").strip().lower()

    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        schedule = dependencies.review_schedule_payload(cur)
        topics = schedule.get("topics") or []
        chosen = _topics_for_review_scope(topics, scope)
        if not chosen:
            flash("No topics match the selected spaced-review window yet.", "info")
            return redirect("/review-schedule")
        candidates = dependencies.review_candidates_for_topics(cur, chosen)
        if not candidates:
            flash(
                "Review topics are scheduled, but no tagged source questions "
                "are available.",
                "error",
            )
            return redirect("/review-schedule")
        selected = dependencies.review_select_candidates(
            candidates, chosen, requested
        )
        quiz_data = []
        for number, candidate in enumerate(selected, start=1):
            item = dependencies.question_payload_from_db(
                cur, candidate["question_id"]
            )
            # A source could change between candidate selection and this read.
            # Never publish its geometry-free hotspot history surrogate.
            if not item or is_hotspot_surrogate(item):
                continue
            item["number"] = len(quiz_data) + 1
            quiz_data.append(item)
    finally:
        conn.close()

    if not quiz_data:
        flash("No usable source questions were available for Spaced Review.", "error")
        return redirect("/review-schedule")

    topic_names = [topic["name"] for topic in chosen[:3]]
    suffix = ", ".join(topic_names)
    if len(chosen) > 3:
        suffix += f" +{len(chosen) - 3} more"
    quiz_title = f"Spaced Review — {suffix}"
    _quiz_id, html_name = dependencies.publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="spaced_review",
        generation_kind="spaced_review",
        exam_minutes=90,
        snapshot_existing_assets=True,
    )
    return redirect(f"/quizzes/{html_name}")


def native_spaced_review_generate(dependencies):
    """Publish a normal quiz from canonical questions due under DLMS-129."""
    try:
        requested = int(
            request.form.get(
                "question_count", str(DEFAULT_DUE_QUESTION_BATCH_SIZE)
            )
        )
    except (TypeError, ValueError):
        requested = DEFAULT_DUE_QUESTION_BATCH_SIZE
    requested = max(1, min(requested, MAX_DUE_QUESTION_BATCH_SIZE))

    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        schedule = dependencies.review_schedule_payload(cur)
        due = [
            item
            for item in schedule.get("questions") or []
            if item.get("schedule_state") in {"due", "overdue"}
        ]
        selected = due[:requested]
        quiz_data = []
        for number, candidate in enumerate(selected, start=1):
            item = dependencies.question_payload_from_db(
                cur, candidate["question_id"]
            )
            # A source could change between candidate selection and this read.
            # Never publish its geometry-free hotspot history surrogate.
            if not item or is_hotspot_surrogate(item):
                continue
            item["number"] = len(quiz_data) + 1
            quiz_data.append(item)
    finally:
        conn.close()

    if not quiz_data:
        flash("No source questions are due for native spaced review yet.", "info")
        return redirect("/review-schedule")

    _quiz_id, html_name = dependencies.publish_quiz(
        "Spaced Review — Due Questions",
        quiz_data,
        filename_prefix="spaced_review_native",
        generation_kind="native_spaced_review",
        exam_minutes=90,
        snapshot_existing_assets=True,
    )
    return redirect(f"/quizzes/{html_name}")


def learning_diagnostics_page(dependencies):
    return send_from_directory(
        dependencies.static_root(), "learning-diagnostics.html"
    )


def learning_diagnostics_api(dependencies):
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        return jsonify(dependencies.question_diagnostics_payload(cur))
    finally:
        conn.close()


def learning_profile_page(dependencies):
    return send_from_directory(dependencies.static_folder(), "learning-profile.html")


def learning_profile_api(dependencies):
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        return jsonify(dependencies.learning_profile_payload(cur))
    finally:
        conn.close()


def learning_intelligence_page(dependencies):
    return send_from_directory(
        dependencies.static_folder(), "learning-intelligence.html"
    )


def ai_study_package(dependencies):
    """Explicit local preview, then a fresh read-only download of that snapshot."""
    from dlms.services import ai_study_package as package

    keys = request.form.getlist("folder") if request.method == "POST" else []
    exam_date = request.form.get("exam_date", "")
    minutes = request.form.get("minutes", "")
    report, fingerprint, download_size, error, status = None, None, None, None, 200
    folders, prompt = [], None
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action not in {"preview", "download"}:
                raise ValueError("Choose Preview package or Download package.")
            context = package.options(exam_date, minutes)
            folders, snapshot, prompt, seal = dependencies.ai_study_package_snapshot(keys)
            if snapshot is None:
                raise ValueError("Select one or more current subject folders from the list. No package was created.")
            report = snapshot
            data = package.document(report, prompt, context)
            # Bind the exact selection and membership to the evidence bytes.
            # A changed equal-count, no-miss membership still requires preview.
            fingerprint = hashlib.sha256(seal + data).hexdigest()
            download_size = len(data)
            if action == "download":
                if request.form.get("fingerprint") != fingerprint:
                    error, status = "The evidence, selected folders or prompt changed. Review the refreshed preview and download again.", 409
                else:
                    response = send_file(BytesIO(data), mimetype="text/markdown", as_attachment=True,
                                         download_name=package.download_filename(report), max_age=0)
                    response.headers["Cache-Control"] = "no-store"
                    return response
        except ValueError as exc:
            error, status = str(exc), 400
    if not folders:
        folders, _, _, _ = dependencies.ai_study_package_snapshot([])
    response = render_template("learning/ai-study-package.html", folders=folders, selected=sorted(set(keys)),
                               report=report, fingerprint=fingerprint, download_size=download_size,
                               exam_date=exam_date, minutes=minutes, error=error)
    from flask import make_response
    response = make_response(response, status)
    response.headers["Cache-Control"] = "no-store"
    return response


def learning_intelligence_topics_api(dependencies):
    conn = dependencies.get_db()
    cur = conn.cursor()
    try:
        return jsonify(dependencies.learning_intelligence_payload(cur))
    finally:
        conn.close()


def learning_scope_summary_api(dependencies):
    return jsonify(dependencies.learning_scope_summary())


def manage_learning_scope(dependencies):
    if request.method == "POST":
        state = request.form.get("included")
        try:
            name = dependencies.set_learning_scope(request.form.get("folder"), state)
        except ValueError:
            flash("Learning Scope could not be changed. Refresh and try again.", "error")
            return redirect("/learning-scope")
        flash(
            f"{name} is {'included in' if state == '1' else 'excluded from'} Learning Scope.",
            "success",
        )
        return redirect("/learning-scope")
    return render_template("learning/scope.html", scope=dependencies.learning_scope_summary())


def create_learning_blueprint(dependencies):
    blueprint = Blueprint("learning", __name__)
    rules = (
        ("/api/learning-scope", "learning_scope_summary_api", learning_scope_summary_api, ["GET"]),
        ("/learning-scope", "manage_learning_scope", manage_learning_scope, ["GET", "POST"]),
        ("/record_attempt", "record_attempt", record_attempt, ["POST"]),
        ("/api/generated-practice/status/<int:quiz_id>", "generated_practice_status_api", generated_practice_status_api, ["GET"]),
        ("/api/generated-practice/complete", "complete_generated_practice_api", complete_generated_practice_api, ["POST"]),
        (
            "/api/learning-events/study-response",
            "record_study_learning_event",
            record_study_learning_event,
            ["POST"],
        ),
        (
            "/api/learning-foundation/summary",
            "learning_foundation_summary",
            learning_foundation_summary,
            ["GET"],
        ),
        (
            "/api/daily-review-plan",
            "daily_review_plan_api",
            daily_review_plan_api,
            ["GET"],
        ),
        (
            "/api/smart-review/preview",
            "smart_review_preview_api",
            smart_review_preview_api,
            ["GET"],
        ),
        (
            "/smart-review/generate",
            "smart_review_generate",
            smart_review_generate,
            ["POST"],
        ),
        (
            "/adaptive-study/generate",
            "adaptive_study_generate",
            adaptive_study_generate,
            ["POST"],
        ),
        (
            "/concept-review/generate",
            "concept_review_generate",
            concept_review_generate,
            ["POST"],
        ),
        (
            "/review-schedule",
            "review_schedule_page",
            review_schedule_page,
            ["GET"],
        ),
        (
            "/api/review-schedule",
            "review_schedule_api",
            review_schedule_api,
            ["GET"],
        ),
        (
            "/api/spaced-review/preview",
            "spaced_review_preview_api",
            spaced_review_preview_api,
            ["GET"],
        ),
        (
            "/spaced-review/generate",
            "spaced_review_generate",
            spaced_review_generate,
            ["POST"],
        ),
        (
            "/native-spaced-review/generate",
            "native_spaced_review_generate",
            native_spaced_review_generate,
            ["POST"],
        ),
        (
            "/learning-diagnostics",
            "learning_diagnostics_page",
            learning_diagnostics_page,
            ["GET"],
        ),
        (
            "/api/learning-diagnostics",
            "learning_diagnostics_api",
            learning_diagnostics_api,
            ["GET"],
        ),
        (
            "/learning-profile",
            "learning_profile_page",
            learning_profile_page,
            ["GET"],
        ),
        (
            "/api/learning-profile",
            "learning_profile_api",
            learning_profile_api,
            ["GET"],
        ),
        (
            "/learning-intelligence",
            "learning_intelligence_page",
            learning_intelligence_page,
            ["GET"],
        ),
        ("/ai-study-package", "ai_study_package", ai_study_package, ["GET", "POST"]),
        (
            "/api/learning-intelligence/topics",
            "learning_intelligence_topics_api",
            learning_intelligence_topics_api,
            ["GET"],
        ),
    )
    for rule, endpoint, view_func, methods in rules:
        blueprint.add_url_rule(
            rule,
            endpoint=endpoint,
            view_func=_bind_dependencies(view_func, dependencies),
            methods=methods,
        )
    return blueprint
