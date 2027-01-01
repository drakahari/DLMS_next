"""Quiz asset serving, editor, mutation, deletion, and rebuild routes."""

from functools import wraps
from html.parser import HTMLParser
import os
import sqlite3
import time
from urllib.parse import urljoin, urlsplit

from flask import (
    Blueprint,
    current_app as app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from .dependencies import QuizEditorDependencies
from dlms.services.hotspot_artifacts import HotspotArtifactUnavailable


def _mutation_failure(exc, fallback):
    if isinstance(exc, HotspotArtifactUnavailable):
        return ("This image-hotspot quiz's spatial questions cannot be changed in the regular Quiz Editor. "
                "Only verified metadata changes can be saved here. The original quiz was preserved.")
    return fallback


def _bind_dependencies(view_func, dependencies):
    @wraps(view_func)
    def bound_view(**view_args):
        return view_func(dependencies, **view_args)

    return bound_view

def serve_data(dependencies, filename):
    DATA_FOLDER = dependencies.data_folder()
    BROWSER_SERVED_DATA_EXTENSIONS = dependencies.browser_served_data_extensions()

    extension = os.path.splitext(str(filename or ""))[1].lower()
    if extension not in BROWSER_SERVED_DATA_EXTENSIONS:
        return "Unsupported data file", 415
    return send_from_directory(DATA_FOLDER, filename)

class _QuizRuntimeMarkup(HTMLParser):
    """Inspect actual markup without treating comments as script references."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.shared = False
        self.body_end = 0

    def handle_starttag(self, tag, attrs):
        if tag == "body" and not self.body_end:
            line, column = self.getpos()
            self.body_end = sum(len(line) for line in self.source.splitlines(keepends=True)[:line - 1]) + column + len(self.get_starttag_text())
        if tag == "script":
            src = dict(attrs).get("src")
            if src:
                url = urlsplit(urljoin(request.url, src))
                self.shared |= url.netloc == request.host and url.path == "/static/script.js"


def serve_quiz(dependencies, filename):
    QUIZ_FOLDER = dependencies.quiz_folder()

    if os.path.splitext(str(filename or ""))[1].lower() != ".html":
        return "Unsupported quiz file", 415
    registry = dependencies.load_registry()
    entry = next((q for q in registry if q.get('html') == filename), None)
    readiness = None
    snapshot = None
    if entry and str(entry.get('id') or '').isdigit():
        from dlms.services.quiz_readiness import generated_choice_key_notice, quiz_readiness
        connection = dependencies.get_db()
        try:
            cur = connection.cursor()
            readiness = quiz_readiness(cur, int(entry['id']))
            if readiness['ready']:
                snapshot = generated_choice_key_notice(cur, int(entry['id']))
        finally:
            connection.close()
        if not readiness['ready']:
            return render_template('quiz/needs-review.html', entry=entry, readiness=readiness), 409
    response = send_from_directory(QUIZ_FOLDER, filename, conditional=False)
    response.direct_passthrough = False
    # Preserve legacy encodings byte-for-byte; inspection needs only HTML tags.
    source = response.get_data().decode("utf-8", errors="surrogateescape")
    markup = _QuizRuntimeMarkup(source)
    markup.feed(source)
    if readiness and readiness['actual_labels_required'] and not markup.shared:
        return render_template('quiz/needs-review.html', entry=entry, readiness={'issues': [{'reason': 'This self-contained page uses an older answer mapping. Regenerate its HTML explicitly in the editor before graded use. Retained recovery and saved history have not been changed.'}]}), 409
    if markup.shared and not snapshot:
        response.cache_control.no_store = True
        return response
    # Presentation only: never rewrite or automatically regenerate user artifacts.
    notice = "" if markup.shared else render_template("quiz/_legacy-study-notice.html")
    if snapshot:
        source_links = []
        for item in registry:
            html_name = item.get("html")
            if (str(item.get("id", "")).isdigit() and int(item["id"]) in snapshot["changed_sources"]
                    and isinstance(html_name, str) and os.path.basename(html_name) == html_name
                    and html_name.lower().endswith(".html")
                    and os.path.isfile(os.path.join(QUIZ_FOLDER, html_name))):
                source_links.append((html_name, item.get("title") or "Current source quiz"))
        notice += render_template("quiz/_generated-answer-notice.html", snapshot=snapshot, source_links=source_links)
    response.set_data((source[:markup.body_end] + notice + source[markup.body_end:]).encode("utf-8", errors="surrogateescape"))
    response.headers.pop("ETag", None)
    response.headers.pop("Last-Modified", None)
    response.cache_control.no_store = True
    return response

def edit_quiz(dependencies, quiz_id, submitted=None):
    APP_VERSION = dependencies.app_version()
    get_db = dependencies.get_db
    load_registry = dependencies.load_registry
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    _question_concepts = dependencies.question_concepts

    conn = get_db()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    quiz = cur.execute(
        "SELECT id, title, source_file FROM quizzes WHERE id = ?",
        (quiz_id,)
    ).fetchone()

    if not quiz:
        conn.close()
        return "Quiz not found", 404

    questions = cur.execute(
        """
        SELECT id, question_number, question_text, COALESCE(question_type, 'choice') AS question_type, matching_round_size, COALESCE(matching_direction, 'term_to_definition') AS matching_direction, source_organization, source_dataset, source_version, source_url, source_license, explanation, media_json
        FROM questions
        WHERE quiz_id = ?
        ORDER BY question_number, id
        """,
        (quiz_id,)
    ).fetchall()

    question_list = []

    for q in questions:
        choices = cur.execute(
            """
            SELECT id, label, text, is_correct
            FROM choices
            WHERE question_id = ?
            ORDER BY choice_order, label, id
            """,
            (q["id"],)
        ).fetchall()

        pairs = cur.execute(
            """
            SELECT id, pair_order, left_text, right_text, category, explanation, verification_json
            FROM matching_pairs
            WHERE question_id = ?
            ORDER BY pair_order, id
            """,
            (q["id"],)
        ).fetchall() if q["question_type"] == "matching" else []

        question_list.append({
            "id": q["id"],
            "number": q["question_number"],
            "text": q["question_text"],
            "type": q["question_type"],
            "choices": choices,
            "pairs": pairs,
            "round_size": q["matching_round_size"],
            "direction": q["matching_direction"],
            "explanation": q["explanation"] or "",
            "concepts": _question_concepts(cur, q["id"]),
            "source": {
                "organization": q["source_organization"], "dataset": q["source_dataset"],
                "version": q["source_version"], "url": q["source_url"], "license": q["source_license"]
            }
        })

    from dlms.services.quiz_readiness import quiz_readiness
    readiness = quiz_readiness(cur, quiz_id)
    conn.close()

    registry = load_registry()
    quiz_entry = next((q for q in registry if str(q.get("id")) == str(quiz_id)), {})
    exam_minutes = normalize_exam_minutes(quiz_entry.get("exam_minutes", 90))

    # Start only a saved, playable quiz; the editor must never launch unsaved form changes.
    quiz_file = quiz_entry.get("html")
    play_url = None
    if (
        readiness["ready"] and isinstance(quiz_file, str)
        and os.path.basename(quiz_file) == quiz_file and quiz_file.lower().endswith(".html")
        and os.path.isfile(os.path.join(dependencies.quiz_folder(), quiz_file))
    ):
        play_url = url_for("quiz.serve_quiz", filename=quiz_file)
    return render_template("quiz/edit.html", quiz=quiz, questions=question_list,
                           exam_minutes=exam_minutes, app_version=APP_VERSION,
                           readiness=readiness, play_url=play_url if submitted is None else None,
                           submitted=submitted)

def rebuild_all_quiz_html(dependencies):
    confirmation = request.get_json(silent=True) or {}
    if not isinstance(confirmation, dict) or confirmation.get("confirmation") != "rebuild-all-quiz-pages":
        return jsonify({
            "status": "error",
            "error": "Confirmation is required before rebuilding quiz pages.",
        }), 400

    try:
        result = dependencies.rebuild_registered_quiz_artifacts()
    except Exception:
        app.logger.exception("Quiz page rebuild could not complete")
        return jsonify({"status": "error", "error": "DLMS could not finish reading or rebuilding the library. Check data-folder access, restart DLMS, and retry. Some pages may already have been rebuilt; saved questions and learning history are not changed by this operation."}), 500
    result["status"] = "complete" if not result["failed"] else "partial"
    return jsonify(result)

def save_edited_quiz(dependencies, quiz_id):
    get_db = dependencies.get_db
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    _set_question_concepts = dependencies.set_question_concepts
    _quiz_owns_question = dependencies.quiz_owns_question
    _quiz_edit_validation = dependencies.quiz_edit_validation
    _publish_quiz_edit_request = dependencies.publish_quiz_edit_request

    conn = get_db()
    cur = conn.cursor()

    quiz_row = cur.execute(
        "SELECT generation_kind FROM quizzes WHERE id = ?", (quiz_id,)
    ).fetchone()
    generation_kind = quiz_row[0] if quiz_row else None

    action = request.form.get("action", "")

    action_question_id = None
    if action.startswith("add_match_pair_") or action.startswith("add_choices_"):
        try:
            action_question_id = int(action.rsplit("_", 1)[1])
        except ValueError:
            conn.close()
            flash("Invalid question selected for editing.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        if not _quiz_owns_question(cur, quiz_id, action_question_id):
            conn.close()
            flash("The selected question does not belong to this quiz.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")

    ts = int(time.time())
    quiz_logo = request.files.get("quiz_logo")

    from dlms.services.legacy_choice_metadata import clear_edited_legacy_metadata
    # Capture only legacy rows carrying redundant keys, before the form updates them.
    legacy = []
    for row in cur.execute("""SELECT q.*,z.generation_kind,z.source_file,z.title AS quiz_title
                              FROM questions q JOIN quizzes z ON z.id=q.quiz_id
                              WHERE q.quiz_id=? AND (q.correct_letters IS NOT NULL OR q.correct_text IS NOT NULL)""",
                           (quiz_id,)).fetchall():
        before = cur.execute("SELECT label,text,is_correct FROM choices WHERE question_id=?", (row["id"],)).fetchall()
        legacy.append((dict(row), before))

    # =========================
    # SAVE CURRENT FORM VALUES FIRST
    # =========================
    new_title = request.form.get("quiz_title", "").strip()
    exam_minutes = normalize_exam_minutes(request.form.get("exam_minutes"))

    if new_title:
        cur.execute(
            "UPDATE quizzes SET title = ? WHERE id = ?",
            (new_title, quiz_id)
        )

    questions = cur.execute(
        "SELECT id, COALESCE(question_type, 'choice') FROM questions WHERE quiz_id = ?",
        (quiz_id,)
    ).fetchall()

    for q in questions:
        question_id = q[0]
        question_type = q[1]
        new_question_text = request.form.get(f"question_{question_id}", "").strip()
        new_explanation = request.form.get(f"explanation_{question_id}", "").strip()
        new_concepts = request.form.get(f"concepts_{question_id}", "")
        _set_question_concepts(cur, question_id, new_concepts)
        if question_type == "matching":
            raw_round_size = request.form.get(f"matching_round_size_{question_id}", "").strip()
            try:
                round_size = int(raw_round_size) if raw_round_size else None
            except ValueError:
                round_size = None
            if round_size is not None:
                round_size = max(2, min(round_size, 100))
            direction = request.form.get(f"matching_direction_{question_id}", "term_to_definition").strip()
            if direction not in {"term_to_definition", "definition_to_term", "random"}:
                direction = "term_to_definition"
            cur.execute(
                "UPDATE questions SET question_text = ?, matching_round_size = ?, matching_direction = ?, explanation = ? WHERE id = ?",
                (new_question_text, round_size, direction, new_explanation, question_id)
            )
        else:
            cur.execute(
                "UPDATE questions SET question_text = ?, explanation = ? WHERE id = ?",
                (new_question_text, new_explanation, question_id)
            )

    choices = cur.execute(
        """
        SELECT c.id, c.label
        FROM choices c
        JOIN questions q ON q.id = c.question_id
        WHERE q.quiz_id = ?
        """,
        (quiz_id,)
    ).fetchall()

    for c in choices:
        choice_id = c[0]
        new_label = request.form.get(f"label_{choice_id}", c[1])
        new_choice_text = request.form.get(f"choice_{choice_id}", "").strip()
        is_correct = 1 if request.form.get(f"correct_{choice_id}") else 0

        cur.execute(
            """
            UPDATE choices
            SET text = ?, is_correct = ?, label = ?
            WHERE id = ?
            """,
            (new_choice_text, is_correct, new_label, choice_id)
        )

    # Update only keys actually changed by this form, within its transaction.
    for row, before in legacy:
        after = cur.execute("SELECT label,text,is_correct FROM choices WHERE question_id=?", (row["id"],)).fetchall()
        clear_edited_legacy_metadata(cur, row["id"], row, before, after)

    matching_pairs = cur.execute(
        """
        SELECT mp.id
        FROM matching_pairs mp
        JOIN questions q ON q.id = mp.question_id
        WHERE q.quiz_id = ?
        """,
        (quiz_id,)
    ).fetchall()

    for pair in matching_pairs:
        pair_id = pair[0]
        left_text = request.form.get(f"match_left_{pair_id}", "").strip()
        right_text = request.form.get(f"match_right_{pair_id}", "").strip()
        cur.execute(
            "UPDATE matching_pairs SET left_text = ?, right_text = ? WHERE id = ?",
            (left_text, right_text, pair_id)
        )

    # =========================
    # ADD NEW QUESTION
    # =========================
    if action == "add_question":
        row = cur.execute(
            "SELECT MAX(question_number) FROM questions WHERE quiz_id = ?",
            (quiz_id,)
        ).fetchone()

        next_qnum = (row[0] or 0) + 1

        lineage = dependencies.question_lineage_for_insert(
            cur, {}, generation_kind=generation_kind
        )

        cur.execute(
            """
            INSERT INTO questions (
                quiz_id, question_number, question_text,
                question_uid, canonical_question_uid, source_question_uid,
                is_generated_copy
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quiz_id, next_qnum, "New question",
                lineage["question_uid"], lineage["canonical_question_uid"],
                lineage["source_question_uid"], lineage["is_generated_copy"],
            )
        )

        question_id = cur.lastrowid

        for label in ["A", "B", "C", "D"]:
            cur.execute(
                """
                INSERT INTO choices (question_id, label, text, is_correct, choice_order)
                VALUES (?, ?, ?, ?, ?)
                """,
                (question_id, label, f"Option {label}", 0, cur.execute("SELECT COALESCE(MAX(choice_order), -1)+1 FROM choices WHERE question_id=?", (question_id,)).fetchone()[0])
            )

        try:
            _publish_quiz_edit_request(
                conn, quiz_id, title=new_title, exam_minutes=exam_minutes,
                logo_file=quiz_logo, timestamp=ts,
            )
        except Exception as exc:
            print(f"[EDIT ERROR] Could not add question atomically: {exc}")
            flash(_mutation_failure(exc, "Quiz changes could not be saved. The original quiz was preserved."), "error")
        finally:
            conn.close()

        return redirect(f"/edit_quiz/{quiz_id}")

    # =========================
    # ADD PAIR TO MATCHING QUESTION
    # =========================
    if action.startswith("add_match_pair_"):
        question_id = action_question_id

        row = cur.execute("SELECT MAX(pair_order) FROM matching_pairs WHERE question_id = ?", (question_id,)).fetchone()
        next_order = (row[0] or 0) + 1
        cur.execute(
            "INSERT INTO matching_pairs(question_id, pair_order, left_text, right_text) VALUES (?, ?, ?, ?)",
            (question_id, next_order, "New term", "New match")
        )
        try:
            _publish_quiz_edit_request(
                conn, quiz_id, title=new_title, exam_minutes=exam_minutes,
                logo_file=quiz_logo, timestamp=ts,
            )
        except Exception as exc:
            print(f"[EDIT ERROR] Could not add matching pair atomically: {exc}")
            flash(_mutation_failure(exc, "Quiz changes could not be saved. The original quiz was preserved."), "error")
        finally:
            conn.close()
        return redirect(f"/edit_quiz/{quiz_id}")

    # =========================
    # ADD CHOICES TO EXISTING QUESTION
    # =========================
    if action.startswith("add_choices_"):
        question_id = action_question_id

        try:
            count = int(request.form.get(f"choice_count_{question_id}", 1))
        except ValueError:
            count = 1

        if count < 1:
            count = 1
        if count > 10:
            count = 10

        if _add_available_choices(cur, question_id, count) < count:
            flash("Only 26 single-letter answer choices are supported.", "warning")

        try:
            _publish_quiz_edit_request(
                conn, quiz_id, title=new_title, exam_minutes=exam_minutes,
                logo_file=quiz_logo, timestamp=ts,
            )
        except Exception as exc:
            print(f"[EDIT ERROR] Could not add choices atomically: {exc}")
            flash(_mutation_failure(exc, "Quiz changes could not be saved. The original quiz was preserved."), "error")
        finally:
            conn.close()

        return redirect(f"/edit_quiz/{quiz_id}")

    # =========================
    # VALIDATION: each question must have at least one correct answer
    # =========================
    validation_errors, validation_warnings = _quiz_edit_validation(cur, quiz_id)
    if validation_errors:
        conn.rollback()
        conn.close()
        flash("; ".join(validation_errors), "error")
        # Keep the unsaved text in this response; the rolled-back quiz stays unchanged.
        return edit_quiz(dependencies, quiz_id, submitted=request.form), 400
    for warning in validation_warnings:
        flash(warning, "warning")

    try:
        _publish_quiz_edit_request(
            conn, quiz_id, title=new_title, exam_minutes=exam_minutes,
            logo_file=quiz_logo, timestamp=ts,
        )
    except Exception as exc:
        print(f"[EDIT ERROR] Could not save quiz atomically: {exc}")
        flash(_mutation_failure(exc, "Quiz changes could not be saved. The original quiz was preserved."), "error")
    finally:
        conn.close()

    return redirect(url_for("quiz.edit_quiz", quiz_id=quiz_id))

def delete_question_from_quiz(dependencies, quiz_id, question_id):
    conn = dependencies.get_db()
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        # A source deletion and its live-reference detachment share one
        # transaction. Saved historical response/grade/ordinal facts stay.
        if not cur.execute("SELECT 1 FROM questions WHERE id=? AND quiz_id=?", (question_id, quiz_id)).fetchone():
            flash("The selected question does not belong to this quiz.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        if cur.execute("SELECT count(*) FROM questions WHERE quiz_id=?", (quiz_id,)).fetchone()[0] <= 1:
            flash("A playable quiz needs at least one question. Delete the entire quiz if it is no longer needed.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        cur.execute("DELETE FROM questions WHERE id=? AND quiz_id=?", (question_id, quiz_id))
        questions = cur.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY question_number,id", (quiz_id,)).fetchall()
        for idx, question in enumerate(questions, start=1):
            cur.execute("UPDATE questions SET question_number=? WHERE id=?", (idx, question["id"]))
        dependencies.finish_quiz_mutation(conn, quiz_id)
    except Exception as exc:
        conn.rollback()
        print(f"[EDIT ERROR] Could not delete question atomically: {exc}")
        flash(_mutation_failure(exc, "The question could not be deleted. The original quiz was preserved."), "error")
    finally:
        conn.close()
    return redirect(f"/edit_quiz/{quiz_id}")


def _add_available_choices(cur, question_id, count):
    # Both editor entry points share the same finite A–Z allocation.
    existing = cur.execute("SELECT label FROM choices WHERE question_id=?", (question_id,)).fetchall()
    used = {row[0] for row in existing}
    available = [chr(code) for code in range(ord("A"), ord("Z") + 1) if chr(code) not in used]
    added = available[:min(count, max(0, 26 - len(existing)))]
    order = cur.execute("SELECT COALESCE(MAX(choice_order), -1)+1 FROM choices WHERE question_id=?", (question_id,)).fetchone()[0]
    cur.executemany(
        "INSERT INTO choices (question_id,label,text,is_correct,choice_order) VALUES (?,?,?,?,?)",
        [(question_id,label,f"Option {label}",0,order+i) for i,label in enumerate(added)],
    )
    return len(added)

def add_choices_to_question(dependencies, quiz_id, question_id):
    get_db = dependencies.get_db
    _finish_quiz_mutation = dependencies.finish_quiz_mutation
    _quiz_owns_question = dependencies.quiz_owns_question

    conn = get_db()
    cur = conn.cursor()

    if not _quiz_owns_question(cur, quiz_id, question_id):
        conn.close()
        flash("The selected question does not belong to this quiz.", "error")
        return redirect(f"/edit_quiz/{quiz_id}")

    try:
        count = int(request.form.get("choice_count", 1))
    except ValueError:
        count = 1

    # Safety limits
    if count < 1:
        count = 1
    if count > 10:
        count = 10

    if _add_available_choices(cur, question_id, count) < count:
        flash("Only 26 single-letter answer choices are supported.", "warning")

    try:
        _finish_quiz_mutation(conn, quiz_id)
    except Exception as exc:
        print(f"[EDIT ERROR] Could not add choices atomically: {exc}")
        flash("The choices could not be added. The original quiz was preserved.", "error")
    finally:
        conn.close()

    return redirect(f"/edit_quiz/{quiz_id}")

def delete_choice_from_question(dependencies, quiz_id, choice_id):
    conn = dependencies.get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        if not dependencies.quiz_owns_choice(cur, quiz_id, choice_id):
            flash("The selected answer choice does not belong to this quiz.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        row = cur.execute("SELECT question_id,is_correct FROM choices WHERE id=?", (choice_id,)).fetchone()
        question_id = row["question_id"]
        if cur.execute("SELECT count(*) FROM choices WHERE question_id=?", (question_id,)).fetchone()[0] <= 1:
            flash("A question must have at least one answer choice.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        # First save a different correct option if the current sole correct
        # option must be removed. The check and deletion share the write lock.
        if row["is_correct"] and cur.execute(
            "SELECT count(*) FROM choices WHERE question_id=? AND is_correct=1", (question_id,)).fetchone()[0] <= 1:
            flash("Select and save another correct answer before deleting this choice.", "error")
            return redirect(f"/edit_quiz/{quiz_id}")
        # A correct choice deletion changes the key just like a full editor
        # save. Retain contradictory old metadata, but clear redundancy that
        # agreed with the original key inside this same publication transaction.
        from dlms.services.legacy_choice_metadata import clear_edited_legacy_metadata
        legacy = cur.execute("""SELECT q.*,z.generation_kind,z.source_file,z.title AS quiz_title
                                FROM questions q JOIN quizzes z ON z.id=q.quiz_id
                                WHERE q.id=? AND q.quiz_id=?
                                  AND (q.correct_letters IS NOT NULL OR q.correct_text IS NOT NULL)""",
                             (question_id, quiz_id)).fetchone()
        if legacy is not None and row["is_correct"]:
            before = cur.execute("SELECT label,text,is_correct FROM choices WHERE question_id=?",
                                 (question_id,)).fetchall()
        cur.execute("DELETE FROM choices WHERE id=?", (choice_id,))
        if legacy is not None and row["is_correct"]:
            after = cur.execute("SELECT label,text,is_correct FROM choices WHERE question_id=?",
                                (question_id,)).fetchall()
            clear_edited_legacy_metadata(cur, question_id, dict(legacy), before, after)
        dependencies.finish_quiz_mutation(conn, quiz_id)
    except Exception as exc:
        conn.rollback()
        print(f"[EDIT ERROR] Could not delete choice atomically: {exc}")
        flash(_mutation_failure(exc, "The choice could not be deleted. The original quiz was preserved."), "error")
    finally:
        conn.close()
    return redirect(f"/edit_quiz/{quiz_id}")


def delete_match_pair_from_question(dependencies, quiz_id, pair_id):
    get_db = dependencies.get_db
    _finish_quiz_mutation = dependencies.finish_quiz_mutation
    _quiz_owns_matching_pair = dependencies.quiz_owns_matching_pair

    conn = get_db()
    cur = conn.cursor()
    if not _quiz_owns_matching_pair(cur, quiz_id, pair_id):
        conn.close()
        flash("The selected matching pair does not belong to this quiz.", "error")
        return redirect(f"/edit_quiz/{quiz_id}")
    row = cur.execute("SELECT question_id FROM matching_pairs WHERE id = ?", (pair_id,)).fetchone()
    if not row:
        conn.close()
        return redirect(f"/edit_quiz/{quiz_id}")
    question_id = row[0]
    pair_count = cur.execute("SELECT COUNT(*) FROM matching_pairs WHERE question_id = ?", (question_id,)).fetchone()[0]
    if pair_count <= 2:
        conn.close()
        flash("A matching question must retain at least two pairs.", "error")
        return redirect(f"/edit_quiz/{quiz_id}")
    cur.execute("DELETE FROM matching_pairs WHERE id = ?", (pair_id,))
    remaining = cur.execute("SELECT id FROM matching_pairs WHERE question_id = ? ORDER BY pair_order, id", (question_id,)).fetchall()
    for idx, item in enumerate(remaining, start=1):
        cur.execute("UPDATE matching_pairs SET pair_order = ? WHERE id = ?", (idx, item[0]))
    try:
        _finish_quiz_mutation(conn, quiz_id)
    except Exception as exc:
        print(f"[EDIT ERROR] Could not delete matching pair atomically: {exc}")
        flash(_mutation_failure(exc, "The matching pair could not be deleted. The original quiz was preserved."), "error")
    finally:
        conn.close()
    return redirect(f"/edit_quiz/{quiz_id}")

def delete_quiz(dependencies, quiz_id):
    _delete_quiz_transaction = dependencies.delete_quiz_transaction
    _cleanup_deleted_quiz_artifacts = dependencies.cleanup_deleted_quiz_artifacts

    print("[DELETE] Requested quiz_id:", quiz_id)
    try:
        deleted_entry, kept = _delete_quiz_transaction(quiz_id)
    except Exception as exc:
        print(f"[DELETE ERROR] Quiz deletion was rolled back: {exc}")
        flash("The quiz could not be deleted. The existing quiz was preserved.", "error")
        return redirect("/library")

    _cleanup_deleted_quiz_artifacts(deleted_entry, kept)

    print("[DELETE] Completed quiz_id:", quiz_id)
    return redirect("/library")

def register_editor_routes(
    blueprint: Blueprint, dependencies: QuizEditorDependencies
) -> None:
    """Register Quiz editor, asset, mutation, deletion, and rebuild routes."""
    routes = (
        ("/data/<path:filename>", "serve_data", serve_data, ["GET"]),
        ("/quizzes/<path:filename>", "serve_quiz", serve_quiz, ["GET"]),
        ("/edit_quiz/<int:quiz_id>", "edit_quiz", edit_quiz, ["GET"]),
        ("/admin/rebuild_all_quiz_html", "rebuild_all_quiz_html", rebuild_all_quiz_html, ["POST"]),
        ("/edit_quiz/<int:quiz_id>", "save_edited_quiz", save_edited_quiz, ["POST"]),
        ("/delete_question/<int:quiz_id>/<int:question_id>", "delete_question_from_quiz", delete_question_from_quiz, ["POST"]),
        ("/add_choices/<int:quiz_id>/<int:question_id>", "add_choices_to_question", add_choices_to_question, ["POST"]),
        ("/delete_choice/<int:quiz_id>/<int:choice_id>", "delete_choice_from_question", delete_choice_from_question, ["POST"]),
        ("/delete_match_pair/<int:quiz_id>/<int:pair_id>", "delete_match_pair_from_question", delete_match_pair_from_question, ["POST"]),
        ("/delete_quiz/<int:quiz_id>", "delete_quiz", delete_quiz, ["POST"]),
    )
    for rule, endpoint, view_func, methods in routes:
        blueprint.add_url_rule(
            rule,
            endpoint=endpoint,
            view_func=_bind_dependencies(view_func, dependencies),
            methods=methods,
        )
