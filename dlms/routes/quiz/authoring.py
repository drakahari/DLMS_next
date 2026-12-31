"""Classic upload, paste, matching-bank, and manual quiz authoring routes."""

import csv
from functools import wraps
import io
from io import BytesIO
import os
import re
import secrets
import string
import time

from flask import (
    Blueprint,
    current_app as app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
)

from .dependencies import QuizAuthoringDependencies
from dlms.parsing.quiz_text import is_text_question_structure, parse_questions as parse_quiz_text


SHORT_QUIZ_CHOICE_LABELS = tuple(string.ascii_uppercase)
SHORT_QUIZ_MAX_CHOICES = len(SHORT_QUIZ_CHOICE_LABELS)


# Paste drafts are carried through one bounded form, never stored or included in URLs.
PASTE_TEXT_MAX_BYTES = 16 * 1024 * 1024
PASTE_RULE_MAX_BYTES = 32 * 1024
PASTE_FLAGS = ("preset_number_prefix", "preset_pdf_spacing", "preset_headers")


def _paste_options(form):
    return {
        "strip_text": form.get("strip_text", ""),
        "replace_rules": form.get("replace_rules", ""),
        **{flag: bool(form.get(flag)) for flag in PASTE_FLAGS},
        "auto_cleanup": form.get("auto_cleanup") == "1",
    }


def _paste_within_limits(title, options, *sources):
    return (len(title.encode("utf-8")) <= 4096
            and all(len(source.encode("utf-8")) <= PASTE_TEXT_MAX_BYTES for source in sources)
            and all(len(options[name].encode("utf-8")) <= PASTE_RULE_MAX_BYTES
                    for name in ("strip_text", "replace_rules")))


def _bind_dependencies(view_func, dependencies):
    @wraps(view_func)
    def bound_view(**view_args):
        return view_func(dependencies, **view_args)

    return bound_view

def upload_page(dependencies):
    get_portal_title = dependencies.get_portal_title

    portal_title = get_portal_title()

    return render_template("quiz/upload.html", portal_title=portal_title)

def paste_page(dependencies):
    get_portal_title = dependencies.get_portal_title
    load_portal_config = dependencies.load_portal_config

    portal_title = get_portal_title()
    cfg = load_portal_config()

    return render_template("quiz/paste.html", portal_title=portal_title, cfg=cfg)

def matching_bank_import(dependencies):
    MATCHING_CSV_UPLOAD_MAX_BYTES = dependencies.matching_csv_upload_max_bytes()
    UploadTooLargeError = dependencies.upload_too_large_error()
    _matching_case_only_term_warnings = dependencies.matching_case_only_term_warnings
    _matching_record_validation_errors = dependencies.matching_record_validation_errors
    _publish_quiz = dependencies.publish_quiz
    _read_bounded_upload = dependencies.read_bounded_upload

    # GET and validation retry share one rendering contract.
    def render_bank_form(submitted, retry=False):
        return render_template("quiz/matching-bank-import.html", submitted=submitted, retry=retry)

    if request.method == "POST":
        def retry():
            return render_bank_form(request.form, retry=True), 400
        quiz_title = request.form.get("quiz_title", "").strip()
        question_text = request.form.get("question_text", "Match each term with its correct definition.").strip()
        direction = request.form.get("direction", "term_to_definition").strip()
        if direction not in {"term_to_definition", "definition_to_term", "random"}:
            direction = "term_to_definition"
        raw_round_size = request.form.get("round_size", "10").strip()
        try:
            round_size = max(2, min(int(raw_round_size), 100))
        except (TypeError, ValueError):
            round_size = 10

        source = {
            "organization": request.form.get("source_organization", "").strip(),
            "dataset": request.form.get("source_dataset", "").strip(),
            "version": request.form.get("source_version", "").strip(),
            "url": request.form.get("source_url", "").strip(),
            "license": request.form.get("source_license", "").strip(),
        }
        upload = request.files.get("csv_file")
        if not quiz_title or not upload or not upload.filename:
            flash("Quiz title and CSV file are required.", "error")
            return retry()
        try:
            text = _read_bounded_upload(upload, MATCHING_CSV_UPLOAD_MAX_BYTES, "Matching CSV").decode("utf-8-sig")
        except UploadTooLargeError as exc:
            flash(str(exc), "error")
            return retry()
        except UnicodeDecodeError:
            flash("CSV must be UTF-8 encoded.", "error")
            return retry()
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            flash("CSV is missing a header row.", "error")
            return retry()
        normalized = {name.strip().lower(): name for name in reader.fieldnames if name}
        term_col = normalized.get("term") or normalized.get("left")
        def_col = normalized.get("definition") or normalized.get("right") or normalized.get("match")
        if not term_col or not def_col:
            flash("CSV must contain term + definition columns (left + right are also accepted).", "error")
            return retry()
        pairs = []
        for row in reader:
            left = (row.get(term_col) or "").strip()
            right = (row.get(def_col) or "").strip()
            if not left or not right:
                continue
            pairs.append({"left": left, "right": right})
        matching_errors = _matching_record_validation_errors(
            pairs,
            context="matching CSV import",
            left_key="left",
            right_key="right",
            record_name="row",
        )
        if matching_errors:
            flash("; ".join(matching_errors), "error")
            return retry()
        for warning in _matching_case_only_term_warnings(
            pairs,
            context="matching CSV import",
            left_key="left",
            record_name="row",
        ):
            flash(warning, "warning")
        round_size = min(round_size, len(pairs))
        quiz_data = [{
            "number": 1,
            "type": "matching",
            "question": question_text or "Match each term with its correct definition.",
            "pairs": pairs,
            "round_size": round_size,
            "direction": direction,
            "source": source,
        }]
        quiz_id, _ = _publish_quiz(
            quiz_title,
            quiz_data,
            filename_prefix="matching_bank",
            exam_minutes=90,
        )
        flash(f"Matching bank imported: {len(pairs)} pairs; {round_size} shown per attempt.", "success")
        return redirect(f"/edit_quiz/{quiz_id}")

    return render_bank_form({})

def create_short_quiz_page(dependencies):
    get_portal_title = dependencies.get_portal_title

    portal_title = get_portal_title()

    # Two-stage manual builder:
    # 1) Ask how many question blocks to start with.
    # 2) Render exactly that many blocks. Users can still add/delete afterward.
    raw_count = request.args.get("count")
    builder_ready = raw_count is not None

    if builder_ready:
        try:
            starting_question_count = int(str(raw_count).strip())
        except (TypeError, ValueError):
            starting_question_count = 10

        # Keep the initial render reasonable while preserving the existing
        # dynamic Add/Delete Question controls once the builder is open.
        starting_question_count = max(1, min(starting_question_count, 100))
    else:
        starting_question_count = 10

    questions = []
    if builder_ready:
        for qnum in range(1, starting_question_count + 1):
            questions.append({
                "number": qnum,
                "choices": ["A", "B", "C", "D"],
                "pairs": list(range(1, 5)),
                "kind": "choice",
            })

    return render_template("quiz/short-builder.html",
        portal_title=portal_title,
        questions=questions,
        builder_ready=builder_ready,
        starting_question_count=starting_question_count, submitted={}
    )


def _short_quiz_retry(dependencies):
    """Render the submitted text controls without saving a quiz or draft."""
    form = request.form
    numbers = sorted({int(key.removeprefix("question_")) for key in form
                      if key.startswith("question_") and key.removeprefix("question_").isdigit()})
    questions = []
    for number in numbers or [1]:
        prefix = f"match_left_{number}_"
        indexes = sorted({int(key.removeprefix(prefix)) for key in form
                          if key.startswith(prefix) and key.removeprefix(prefix).isdigit()})
        labels = [label for label in SHORT_QUIZ_CHOICE_LABELS if f"choice_{number}_{label}" in form]
        questions.append(dict(number=number, choices=labels or list("ABCD"),
                              pairs=indexes or list(range(1, 5)),
                              kind="matching" if form.get(f"question_type_{number}") == "matching" else "choice"))
    return render_template("quiz/short-builder.html", portal_title=dependencies.get_portal_title(),
                           questions=questions, builder_ready=True,
                           starting_question_count=len(questions), submitted=form, retry=True), 400


def save_short_quiz(dependencies):
    _matching_case_only_term_warnings = dependencies.matching_case_only_term_warnings
    _matching_record_validation_errors = dependencies.matching_record_validation_errors
    _publish_quiz = dependencies.publish_quiz
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    finalize_logo_from_request = dependencies.finalize_logo_from_request

    quiz_title = request.form.get("quiz_title", "").strip()
    exam_minutes = normalize_exam_minutes(request.form.get("exam_minutes"))

    if not quiz_title:
        flash("Quiz title is required.", "error")
        return _short_quiz_retry(dependencies)

    quiz_data = []

    # Dynamically detect all submitted questions
    question_numbers = sorted(
        int(key.replace("question_", ""))
        for key in request.form.keys()
        if key.startswith("question_")
        and key.replace("question_", "").isdigit()
    )

    for qnum in question_numbers:
        question_text = request.form.get(f"question_{qnum}", "").strip()
        question_type = request.form.get(f"question_type_{qnum}", "choice").strip().lower()

        if not question_text:
            continue

        if question_type == "matching":
            pairs = []
            pair_prefix = f"match_left_{qnum}_"
            pair_indexes = sorted(
                int(key.replace(pair_prefix, ""))
                for key in request.form.keys()
                if key.startswith(pair_prefix) and key.replace(pair_prefix, "").isdigit()
            )

            for pair_index in pair_indexes:
                left = request.form.get(f"match_left_{qnum}_{pair_index}", "").strip()
                right = request.form.get(f"match_right_{qnum}_{pair_index}", "").strip()
                if not left and not right:
                    continue
                if not left or not right:
                    flash(f"Question {qnum} has an incomplete matching pair.", "error")
                    return _short_quiz_retry(dependencies)
                pairs.append({"left": left, "right": right})

            if len(pairs) < 2:
                flash(f"Question {qnum} needs at least two matching pairs.", "error")
                return _short_quiz_retry(dependencies)

            matching_errors = _matching_record_validation_errors(
                pairs,
                context=f"manual matching question {qnum}",
                left_key="left",
                right_key="right",
                record_name="pair",
            )
            if matching_errors:
                flash("; ".join(matching_errors), "error")
                return _short_quiz_retry(dependencies)
            for warning in _matching_case_only_term_warnings(
                pairs,
                context=f"manual matching question {qnum}",
                left_key="left",
                record_name="pair",
            ):
                flash(warning, "warning")

            raw_round_size = request.form.get(f"matching_round_size_{qnum}", "").strip()
            try:
                round_size = int(raw_round_size) if raw_round_size else None
            except ValueError:
                round_size = None
            if round_size is not None:
                round_size = max(2, min(round_size, len(pairs)))
            direction = request.form.get(f"matching_direction_{qnum}", "term_to_definition").strip()
            if direction not in {"term_to_definition", "definition_to_term", "random"}:
                direction = "term_to_definition"
            quiz_data.append({
                "number": len(quiz_data) + 1,
                "type": "matching",
                "question": question_text,
                "pairs": pairs,
                "round_size": round_size,
                "direction": direction
            })
            continue

        choice_prefix = f"choice_{qnum}_"
        submitted_choices = []
        for key in request.form.keys():
            if not key.startswith(choice_prefix):
                continue
            label = key.replace(choice_prefix, "", 1)
            choice_text = request.form.get(f"choice_{qnum}_{label}", "").strip()
            if choice_text:
                submitted_choices.append((label, choice_text))

        if len(submitted_choices) > SHORT_QUIZ_MAX_CHOICES:
            flash(
                f"Question {qnum} cannot have more than "
                f"{SHORT_QUIZ_MAX_CHOICES} answer choices.",
                "error",
            )
            return redirect("/create_short_quiz")
        if any(label not in SHORT_QUIZ_CHOICE_LABELS for label, _ in submitted_choices):
            flash(
                f"Question {qnum} contains an unsupported answer choice. "
                "Use choices A through Z.",
                "error",
            )
            return redirect("/create_short_quiz")

        choices = []
        correct_letters = []
        submitted_choices.sort(
            key=lambda choice: SHORT_QUIZ_CHOICE_LABELS.index(choice[0])
        )
        for label, choice_text in submitted_choices:
            is_correct = bool(request.form.get(f"correct_{qnum}_{label}"))
            if is_correct:
                correct_letters.append(label)
            choices.append({"label": label, "text": choice_text, "is_correct": is_correct})

        if not choices:
            flash(f"Question {qnum} must have at least one answer choice.", "error")
            return _short_quiz_retry(dependencies)
        if not correct_letters:
            flash(f"Question {qnum} must have at least one correct answer.", "error")
            return _short_quiz_retry(dependencies)

        quiz_data.append({
            "number": len(quiz_data) + 1,
            "type": "choice",
            "question": question_text,
            "choices": choices,
            "correct": correct_letters
        })

    if not quiz_data:
        flash("You must enter at least one question.", "error")
        return _short_quiz_retry(dependencies)

    ts = int(time.time())

    quiz_logo = request.files.get("quiz_logo")

    logo_filename = finalize_logo_from_request(
        app,
        ts,
        logo_file=quiz_logo
    )

    quiz_id, _ = _publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="short_quiz",
        exam_minutes=exam_minutes,
        logo_filename=logo_filename,
        rollback_logo_filename=logo_filename,
    )

    flash("Short quiz created successfully.", "success")
    return redirect(f"/edit_quiz/{quiz_id}")

def preview_paste(dependencies):
    load_portal_config = dependencies.load_portal_config
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    save_preview_logo = dependencies.save_preview_logo
    get_confidence_setting = dependencies.get_confidence_setting
    analyze_confidence = dependencies.analyze_confidence

    #cleanup_temp_logos()   # 🧹 optional cleanup (leave commented)

    submitted_source = request.form.get("quiz_text", "")
    quiz_text = submitted_source.strip()
    quiz_title = request.form.get("quiz_title", "Generated Quiz From Paste")
    exam_minutes = normalize_exam_minutes(request.form.get("exam_minutes"))
    options = _paste_options(request.form)
    if not _paste_within_limits(quiz_title, options, submitted_source):
        return "Pasted quiz text or cleanup settings exceed the supported size.", 413
    strip_rules_raw = options["strip_text"].strip()
    if not quiz_text:
        return "No text provided.", 400

    # =========================
    # HANDLE LOGO PREVIEW (TEMP ONLY)
    # =========================
    preview_logo_name = save_preview_logo(
        app,
        request.files.get("quiz_logo"),
        temp_logo_name=request.form.get("temp_logo_name"),
    )





    # Start with raw text
    clean_text = quiz_text

    # Normalize ALL newline styles (Windows, Linux, literal \n)
    clean_text = (
        clean_text
        .replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )

    # =========================
    # APPLY STRIP RULES (optional regex mode)
    # =========================
    strip_rules = []
    if strip_rules_raw:
        strip_rules = [r.strip() for r in strip_rules_raw.splitlines() if r.strip()]

    cfg = load_portal_config()
    regex_mode = cfg.get("enable_regex_strip", False)
    regex_replace_enabled = cfg.get("enable_regex_replace", False)

    if strip_rules:
        cleaned_lines = []

        for line in clean_text.splitlines():
            test = line
            remove = False

            for rule in strip_rules:

                # --- REGEX MODE ---
                if regex_mode:
                    try:
                        if re.search(rule, test, re.IGNORECASE):
                            remove = True
                            break
                    except re.error:
                        # Ignore bad regex patterns
                        pass

                # --- PLAIN TEXT MODE ---
                else:
                    if rule.lower() in test.lower():
                        remove = True
                        break

            if not remove:
                cleaned_lines.append(line)

        clean_text = "\n".join(cleaned_lines)

    # =========================
    # REGEX REPLACE ENGINE
    # =========================
    regex_replace_enabled = cfg.get("enable_regex_replace", False)

    replace_rules_raw = request.form.get("replace_rules", "").strip()
    applied_rules = []

    # -------------------------
    # MANUAL USER REGEX RULES
    # -------------------------
    if regex_replace_enabled and replace_rules_raw:
        for line in replace_rules_raw.splitlines():
            line = line.strip()
            if "=>" not in line:
                continue

            pattern, replacement = line.split("=>", 1)
            pattern = pattern.strip()
            replacement = replacement.strip()

            if not pattern:
                continue

            try:
                new_text = re.sub(
                    pattern,
                    replacement,
                    clean_text,
                    flags=re.IGNORECASE | re.MULTILINE
                )

                if new_text != clean_text:
                    applied_rules.append(pattern)

                clean_text = new_text

            except re.error:
                applied_rules.append(f"[INVALID REGEX] {pattern}")

    # =========================================================
    # REGEX PRESETS (state preserved for the template)
    # =========================================================
    preset_number_prefix_checked = bool(request.form.get("preset_number_prefix"))
    preset_pdf_spacing_checked = bool(request.form.get("preset_pdf_spacing"))
    preset_headers_checked = bool(request.form.get("preset_headers"))

    # Built-in presets are independent of permission to run arbitrary regex.
    preset_patterns = []
    if preset_number_prefix_checked:
        preset_patterns.append((
            r"^[ \t]*\d+\.[ \t]*", "", "Removed numbered prefixes",
            re.MULTILINE,
        ))
    if preset_headers_checked:
        preset_patterns.append((
            r"^[ \t]*(Page[ \t]+\d+[^\n]*|Copyright[^\n]*|All[ \t]+Rights[ \t]+Reserved[^\n]*)$",
            "", "Removed header/footer text", re.IGNORECASE | re.MULTILINE,
        ))
    if preset_pdf_spacing_checked:
        preset_patterns.extend([
            (r"-[ \t]*\n[ \t]*(?=[a-z])", "", "Fixed PDF hyphen wraps", re.MULTILINE),
            # Case-sensitive lower-case continuation; never join labeled choices,
            # explicit answer lines, or numbered question boundaries.
            (r"(?<=[a-z,;])\n[ \t]*(?=[a-z])(?![a-z][.)][ \t])"
             r"(?!(?i:correct|suggested)[ \t]+(?i:answers?)[ \t]*[:\-])",
             " ", "Joined wrapped lines", re.MULTILINE),
        ])
    for pattern, replacement, label, flags in preset_patterns:
        new_text = re.sub(pattern, replacement, clean_text, flags=flags)
        if new_text != clean_text:
            applied_rules.append(label)
        clean_text = new_text

    # =========================
    # AUTO MULTI-QUESTION SPLIT FIX
    # =========================
    safe_split_pattern = re.compile(
        r"(Correct\s*Answer[s]?:.*?\n)(?=\S)",
        re.IGNORECASE
    )

    # Also support Suggested Answer
    safe_split_pattern_2 = re.compile(
        r"(Suggested\s*Answer[s]?:.*?\n)(?=\S)",
        re.IGNORECASE
    )

    new_text = clean_text

    new_text = safe_split_pattern.sub(r"\1\n", new_text)
    new_text = safe_split_pattern_2.sub(r"\1\n", new_text)

    if new_text != clean_text:
        applied_rules.append("Auto Question Splitter")
        clean_text = new_text

    # =========================
    # FORCE MCQ OPTIONS ON CLEAN LINES
    # =========================
    # 1️⃣ Ensure every choice letter starts a new line
    choice_line_fix = re.compile(
        r"\s+(?=([A-Z]\.\s))"
    )

    new_text = clean_text
    new_text = choice_line_fix.sub(r"\n", new_text)

    # 2️⃣ Remove accidental double newlines caused by above
    new_text = re.sub(r"\n{3,}", "\n\n", new_text)

    if new_text != clean_text:
        applied_rules.append("Normalized MCQ Choices")
        clean_text = new_text




    # =========================
    # AUTO BOM / INVISIBLE CLEAN
    # =========================
    invis_cleanup_enabled = cfg.get("auto_bom_clean", False)
    removed_unicode = []

    if invis_cleanup_enabled:
        invisibles = [
            ("\uFEFF", "BOM"),
            ("\u200B", "Zero-Width Space"),
            ("\u200C", "Zero-Width Non-Joiner"),
            ("\u200D", "Zero-Width Joiner"),
            ("\u2060", "Word Joiner"),
        ]

        before = clean_text

        for char, label in invisibles:
            if char in clean_text:
                removed_unicode.append(label)
                clean_text = clean_text.replace(char, "")

        # Normalize multiple blank lines
        clean_text = re.sub(r"\n{3,}", "\n\n", clean_text)

        # If BOM only at start
        if before != clean_text and "BOM" not in removed_unicode:
            if before.startswith("\uFEFF"):
                removed_unicode.append("BOM")
                clean_text = clean_text.lstrip("\uFEFF")

    # -------- CONFIDENCE ANALYSIS --------
    conf_summary = conf_details = None
    if get_confidence_setting():
        conf_summary, conf_details = analyze_confidence(clean_text)

    # -------- SMART SUGGESTIONS --------
    smart_suggestions = []

    def add_suggestion(title, detail, recommend, preset=None):
        smart_suggestions.append({
            "title": title, "detail": detail, "recommend": recommend,
            "preset": preset,
        })

    text = clean_text
    # Only suggest wrapping for likely prose continuations, not every MCQ newline.
    if re.search(
        r"(?<=[a-z,;])\n[ \t]*(?=[a-z])(?![a-z][.)][ \t])"
        r"(?!(?i:correct|suggested)[ \t]+(?i:answers?)[ \t]*[:\-])", text
    ) or re.search(r"-[ \t]*\n[ \t]*(?=[a-z])", text):
        add_suggestion(
            "Possible PDF Wrap Detected",
            "Some lines may continue the preceding sentence.",
            "Try the wrapping preset only if the source confirms a broken line.",
            "preset_pdf_spacing",
        )
    if re.search(r"^[ \t]*\d+\.[ \t]+", text, re.MULTILINE):
        add_suggestion(
            "Keep Question Numbering",
            "Numbered prefixes help the parser separate questions.",
            "Keep them when they identify question starts.",
        )
    if re.search(r"^[ \t]*(?:Page[ \t]+\d+|Copyright|All[ \t]+Rights[ \t]+Reserved)", text, re.I | re.M):
        add_suggestion(
            "Possible Headers/Footers",
            "Some lines resemble page numbers or copyright notices.",
            "Remove them only if they are not part of a question or answer.",
            "preset_headers",
        )
    if not smart_suggestions:
        add_suggestion(
            "Review the Source",
            "These checks look for formatting patterns only.",
            "No cleanup may be needed. Verify question boundaries, choices and answer keys.",
        )

    replace_rules = replace_rules_raw.splitlines() if replace_rules_raw else []

    # ---------- RENDER PREVIEW ----------
    return render_template("quiz/paste-preview.html",

        quiz_title=quiz_title,
        exam_minutes=exam_minutes,
        original=quiz_text,
        retry_source=submitted_source,
        retry_options=options,
        cleaned=clean_text,
        conf_summary=conf_summary,
        conf_details=conf_details,
        preview_logo_name=preview_logo_name,
        regex_mode=regex_mode,
        show_invisibles=cfg.get("enable_show_invisibles", True),
        strip_rules_raw=strip_rules_raw,
        replace_rules_raw=replace_rules_raw,
        strip_rules=strip_rules,
        replace_rules=replace_rules,
        applied_rules=applied_rules,
        invis_cleanup_enabled=invis_cleanup_enabled,
        removed_unicode=removed_unicode,
        preset_number_prefix_checked=preset_number_prefix_checked,
        preset_pdf_spacing_checked=preset_pdf_spacing_checked,
        preset_headers_checked=preset_headers_checked,
        smart_suggestions=smart_suggestions
        )

def download_cleaned(dependencies):
    cleaned = request.form.get("clean_text", "").strip()

    if not cleaned:
        return "No cleaned text available.", 400

    buf = BytesIO()
    buf.write(cleaned.encode("utf-8"))
    buf.seek(0)

    return send_file(
        buf,
        mimetype="text/plain",
        as_attachment=True,
        download_name="cleaned_quiz_text.txt"
    )

def process_paste(dependencies):
    LOGO_FOLDER = dependencies.logo_folder()
    _publish_quiz = dependencies.publish_quiz
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    finalize_logo_from_request = dependencies.finalize_logo_from_request


    submitted_source = request.form.get("quiz_text", "")
    # Preview posts the cleaned text for grading and the original for editing.
    retry_source = request.form.get("retry_source", submitted_source)
    options = _paste_options(request.form)
    quiz_title = request.form.get("quiz_title", "Generated Quiz From Paste")
    exam_minutes = normalize_exam_minutes(request.form.get("exam_minutes"))

    if not _paste_within_limits(quiz_title, options, submitted_source, retry_source):
        return "Pasted quiz text or cleanup settings exceed the supported size.", 413
    quiz_text = submitted_source.strip()

    # Optional legacy checkbox (Auto Junk Cleanup)
    auto_cleanup = request.form.get("auto_cleanup") == "1"

    clean_text = quiz_text

    # Normalize ALL newline styles (Windows, Linux, Literal \n)
    clean_text = (
        clean_text
        .replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )

    # Optional auto cleanup (only runs if you wire a checkbox)
    if auto_cleanup:
        cleaned_lines = []
        junk_patterns = [
            "topic",
            "chapter",
            "exam version",
            "objective",
            "learning goal",
            "case study",
            "scenario",
            "explanation",
            "rationale",
            "reference",
            "page",
        ]

        for line in clean_text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            low = stripped.lower()
            if not is_text_question_structure(line) and any(p in low for p in junk_patterns):
                continue
            cleaned_lines.append(line)

        clean_text = "\n".join(cleaned_lines)

    # Analyze pasted strings only. Upload diagnostics retain their own behavior;
    # the paste flow must not write a source file or a source-bearing parse log.
    parse_issues = []
    quiz_data = parse_quiz_text(clean_text, issues=parse_issues, allow_file=False)
    if not quiz_data or parse_issues:
        temp_logo = request.form.get("temp_logo_name", "")
        retry = dict(title=quiz_title, exam_minutes=exam_minutes, source=retry_source, options=options,
                     logo=temp_logo if re.fullmatch(r"temp_[0-9]{1,20}\.(?:png|jpg|jpeg|gif|webp)", temp_logo) else "")
        return render_template(
            "quiz/paste.html", portal_title=dependencies.get_portal_title(),
            cfg=dependencies.load_portal_config(), retry=retry,
            parse_issues=parse_issues[:20], issue_count=len(parse_issues),
            accepted_count=len(quiz_data),
        ), 400, {"Cache-Control": "no-store"}

    ts = int(time.time())
    # =========================
    # HANDLE LOGO (FINAL, SINGLE SOURCE OF TRUTH)
    # =========================
    logo_filename = finalize_logo_from_request(
        app,
        ts,
        logo_file=request.files.get("quiz_logo"),
        temp_logo_name=request.form.get("temp_logo_name"),
    )


    # =========================
    # REGISTRY ID (CANONICAL)
    # =========================



    # =========================
    # SAVE QUIZ
    # =========================
    source_file = f"quiz_upload_{ts}_{int(time.time() * 1000)}"

    db_quiz_id, html_name = _publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="quiz",
        exam_minutes=exam_minutes,
        logo_filename=logo_filename,
        source_file=source_file,
        rollback_logo_filename=logo_filename,
    )


    # FINAL SAFETY: only register logo if file actually exists
    if logo_filename:
        final_logo_path = os.path.join(LOGO_FOLDER, logo_filename)
        if not os.path.exists(final_logo_path):
            logo_filename = None

    #add_quiz_to_registry(html_name, quiz_title, logo_filename)

    return redirect("/library")

def process_file(dependencies):
    DATA_FOLDER = dependencies.data_folder()
    QUIZ_TEXT_UPLOAD_MAX_BYTES = dependencies.quiz_text_upload_max_bytes()
    UploadTooLargeError = dependencies.upload_too_large_error()
    _publish_quiz = dependencies.publish_quiz
    _read_bounded_upload = dependencies.read_bounded_upload
    normalize_exam_minutes = dependencies.normalize_exam_minutes
    finalize_logo_from_request = dependencies.finalize_logo_from_request

    #cleanup_temp_logos()  # 🧹 clean abandoned logos
    file = request.files.get("file")
    quiz_title = request.form.get("quiz_title", "Generated Quiz")
    quiz_logo = request.files.get("quiz_logo")
    exam_minutes = normalize_exam_minutes(request.form.get("exam_minutes"))

    logo_filename = None  # ✅ ensure always defined
    source_file = None    # ✅ canonical quiz identifier

    if not file:
        return "No file uploaded", 400

    # ---- determine source_file (required by schema) ----
    if file.filename:
        now = int(time.time())
        source_file = f"quiz_upload_{now}_{int(time.time() * 1000)}"



    else:
        source_file = f"manual_paste_{int(time.time())}"

    # The uploaded source is needed only for this parse. Read it through the
    # workflow ceiling instead of persisting an unbounded temporary file.
    try:
        raw_text = _read_bounded_upload(file, QUIZ_TEXT_UPLOAD_MAX_BYTES, "Quiz text file").decode(
            "utf-8", errors="ignore"
        ).strip()
    except UploadTooLargeError as exc:
        return str(exc), 413

    if not raw_text:
        return "Uploaded file is empty.", 400

    # Normalize ALL newline styles (MATCH PASTE MODE)
    clean_text = (
        raw_text
        .replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )

    # =========================
    # PARSE QUIZ (SAME AS PASTE MODE)
    # =========================
    parse_issues, parse_log = [], []
    # Uploaded bytes are text, never a server file reference. The diagnostics
    # belong only to this request, even when several uploads run concurrently.
    quiz_data = parse_quiz_text(clean_text, issues=parse_issues, allow_file=False,
                                 parse_log=parse_log,
                                 debug_log=lambda *items: parse_log.append(" ".join(map(str, items))))

    # Keep a separate diagnostic file per upload; never overwrite another log.
    ts = int(time.time())
    log_filename = f"parse_log_{ts}_{secrets.token_hex(8)}.txt"
    with open(os.path.join(DATA_FOLDER, log_filename), "x", encoding="utf-8") as f:
        f.write("\n".join(parse_log))

    if not quiz_data or parse_issues:
        return render_template(
            "quiz/parse-failed.html", log_filename=log_filename,
            parse_issues=parse_issues[:20], issue_count=len(parse_issues),
            accepted_count=len(quiz_data), retry_mode="upload",
        ), 400

    # =========================
    # HANDLE LOGO (FINAL, SINGLE SOURCE OF TRUTH)
    # =========================
    logo_filename = finalize_logo_from_request(
        app,
        ts,
        logo_file=quiz_logo,
    )

    # =========================
    # REGISTRY ID (CANONICAL)
    # =========================


    quiz_id, html_name = _publish_quiz(
        quiz_title,
        quiz_data,
        filename_prefix="quiz",
        exam_minutes=exam_minutes,
        logo_filename=logo_filename,
        source_file=source_file,
        rollback_logo_filename=logo_filename,
    )


    return redirect("/library")

def register_authoring_routes(
    blueprint: Blueprint, dependencies: QuizAuthoringDependencies
) -> None:
    """Register classic Quiz authoring and parsing routes."""
    routes = (
        ("/upload", "upload_page", upload_page, ["GET"]),
        ("/paste", "paste_page", paste_page, ["GET"]),
        ("/matching_bank_import", "matching_bank_import", matching_bank_import, ["GET", "POST"]),
        ("/create_short_quiz", "create_short_quiz_page", create_short_quiz_page, ["GET"]),
        ("/create_short_quiz", "save_short_quiz", save_short_quiz, ["POST"]),
        ("/preview_paste", "preview_paste", preview_paste, ["POST"]),
        ("/download_cleaned", "download_cleaned", download_cleaned, ["GET", "POST"]),
        ("/process_paste", "process_paste", process_paste, ["POST"]),
        ("/process", "process_file", process_file, ["POST"]),
    )
    for rule, endpoint, view_func, methods in routes:
        blueprint.add_url_rule(
            rule,
            endpoint=endpoint,
            view_func=_bind_dependencies(view_func, dependencies),
            methods=methods,
        )
