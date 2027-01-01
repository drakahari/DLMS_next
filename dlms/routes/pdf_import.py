"""Smart PDF import, review, source-bank, and generation routes."""

import json
import os
import random
import re
import secrets
from copy import deepcopy
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from dlms.parsing.smart_pdf import pdf_explicit_answer_count, pdf_has_duplicate_choices
from dlms.persistence.pdf_banks import (
    pdf_bank_number_set,
    pdf_bank_question_row_number,
    pdf_question_bank_used_rows,
)
from dlms.services.ocr import OCRCancelledError
from dlms.services.ocr_screenshots import OCRTaskBusyError
from dlms.services import question_review as _question_review_service


Dependency = Callable[..., Any]
PDF_QUESTION_MIN_CHOICES = _question_review_service.QUESTION_REVIEW_MIN_CHOICES
PDF_QUESTION_MAX_CHOICES = _question_review_service.QUESTION_REVIEW_MAX_CHOICES
PDF_CHOICE_LABELS = _question_review_service.QUESTION_REVIEW_LABELS


def _new_pdf_import_draft_id():
    # The OCR staging validators require 12–40 alphanumeric characters.
    # Encoding all 12 random bytes as hex preserves the 96 bits of randomness
    # and always produces 24 valid characters, unlike stripping punctuation
    # from a URL-safe token.
    return secrets.token_hex(12)


@dataclass(frozen=True)
class PDFImportRouteDependencies:
    """Configured application services required by the Smart PDF workflow."""

    pdf_import_max_bytes: Dependency
    upload_multipart_overhead_bytes: Dependency
    save_pdf_import_upload: Dependency
    remove_pdf_import_upload: Dependency
    save_pdf_import_draft: Dependency
    load_pdf_import_draft: Dependency
    delete_pdf_import_draft: Dependency
    list_pdf_question_banks: Dependency
    save_pdf_question_bank: Dependency
    load_pdf_question_bank: Dependency
    delete_pdf_question_bank: Dependency
    list_pdf_terminology_banks: Dependency
    save_pdf_terminology_bank: Dependency
    load_pdf_terminology_bank: Dependency
    delete_pdf_terminology_bank: Dependency
    extract_pdf_pages: Dependency
    suppress_repeated_pdf_margins: Dependency
    parse_pdf_question_bank: Dependency
    parse_pdf_glossary: Dependency
    detect_pdf_document_type: Dependency
    recover_pdf_questions: Dependency
    recover_pdf_glossary: Dependency
    add_pdf_question_review_slots: Dependency
    secure_filename: Dependency
    normalize_exam_minutes: Dependency
    timestamp_now: Dependency
    publish_quiz: Dependency
    create_quiz_from_runtime: Dependency
    ocr_screenshot_max_files: Dependency
    ocr_screenshot_max_file_bytes: Dependency
    ocr_screenshot_max_batch_bytes: Dependency
    detect_ocr_runtime: Dependency
    diagnose_ocr_runtime: Dependency
    prune_ocr_staging: Dependency
    stage_ocr_screenshots: Dependency
    recognize_ocr_source: Dependency
    recognize_ocr_matching_source: Dependency
    infer_ocr_questions: Dependency
    extract_ocr_matching_pairs: Dependency
    stage_ocr_matching_review: Dependency
    ocr_staged_source_path: Dependency
    cleanup_ocr_staging: Dependency
    pdf_ocr_max_selected_pages: Dependency
    analyze_pdf_text_usefulness: Dependency
    find_pdf_targeted_ocr_candidates: Dependency
    stage_pdf_ocr_document: Dependency
    validate_pdf_ocr_selection: Dependency
    render_pdf_ocr_page: Dependency
    render_pdf_ocr_region: Dependency
    recognize_pdf_ocr_page: Dependency
    parse_pdf_raster_choices: Dependency
    merge_pdf_raster_choices: Dependency
    pdf_ocr_page_preview_path: Dependency
    pdf_ocr_region_preview_path: Dependency
    cleanup_pdf_ocr_staging: Dependency
    ocr_cancellations: Any


def _bind_dependencies(view_func, dependencies):
    @wraps(view_func)
    def bound_view(**view_args):
        return view_func(dependencies, **view_args)

    return bound_view


def _pdf_bank_active_questions(bank):
    active = [
        question
        for question in (bank.get("questions") or [])
        if isinstance(question, dict) and question.get("active", True)
    ]
    return sorted(
        active,
        key=lambda question: (
            int(question.get("original_number") or question.get("number") or 0),
            int(question.get("number") or 0),
        ),
    )


def _pdf_question_correct_answers(question):
    """Return canonical answer labels from list-capable or legacy scalar data."""
    return _question_review_service.choice_question_correct_answers(question)


def _normalize_pdf_question_for_review(question):
    """Build the bounded, editable Smart PDF review representation."""
    return _question_review_service.normalize_choice_question_for_review(question)


def _normalize_pdf_draft_for_review(draft):
    normalized = deepcopy(draft)
    questions = normalized.get("questions") or []
    if not isinstance(questions, list):
        raise ValueError("The PDF question review data is malformed.")
    normalized["questions"] = [
        _normalize_pdf_question_for_review(question) for question in questions
    ]
    return normalized


def _pdf_submitted_question_at_index(submitted_items, index):
    return _question_review_service.submitted_question_at_index(
        submitted_items, index
    )


def _pdf_bank_source_number(question):
    """Review/bank position is not a PDF label on an unresolved hybrid row."""
    if question.get("source_number_unverified"):
        return None
    return int(question.get("original_number") or question.get("number") or 0) or None


def _select_pdf_bank_questions(
    bank, mode="random", count=50, start_number=1, end_number=None
):
    active = _pdf_bank_active_questions(bank)
    if not active:
        raise ValueError("This question bank has no active questions.")

    mode = str(mode or "random").strip().lower()
    try:
        count = max(1, int(count))
    except Exception:
        count = 50
    count = min(count, len(active))

    if mode == "all":
        return active

    if mode == "range":
        try:
            start_number = int(start_number)
            end_number = int(end_number)
        except Exception:
            raise ValueError("Question range requires valid start and end numbers.")
        if end_number < start_number:
            raise ValueError("Range end must be greater than or equal to range start.")
        selected = [
            question
            for question in active
            if (source_number := _pdf_bank_source_number(question)) is not None
            and start_number <= source_number <= end_number
        ]
        if not selected:
            raise ValueError("No active questions fall within that range.")
        return selected

    if mode == "sequential":
        try:
            start_number = int(start_number)
        except Exception:
            start_number = 1
        candidates = [
            question
            for question in active
            if (source_number := _pdf_bank_source_number(question)) is not None
            and source_number >= start_number
        ]
        if not candidates:
            raise ValueError(
                "No active questions exist at or after that starting question number."
            )
        return candidates[:count]

    if mode == "unused":
        used_rows, _ambiguous = pdf_question_bank_used_rows(bank)
        candidates = [
            question for question in active
            if pdf_bank_question_row_number(question) not in used_rows
        ]
        if not candidates:
            raise ValueError(
                "All active questions in this bank have already been used."
            )
        return random.sample(candidates, min(count, len(candidates)))

    return random.sample(active, count)


class _DuplicateBankChoices(ValueError):
    """A selected legacy question cannot be graded unambiguously."""


def _pdf_bank_question_to_quiz(question, number, bank):
    choices = []
    correct_answers = _pdf_question_correct_answers(question)
    correct_set = set(correct_answers)
    for raw in question.get("choices") or []:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or "").strip().upper()
        text = str(raw.get("text") or "").strip()
        if label and text:
            choices.append(
                {"label": label, "text": text, "is_correct": label in correct_set}
            )
    # Check older banks before publishing anything or recording the selection as used.
    if pdf_has_duplicate_choices(choices):
        source_number = question.get("original_number") or question.get("number") or number
        raise _DuplicateBankChoices(
            f"Bank question {source_number} has duplicate choices. "
            "Select a different range or reimport the source and repair the choices."
        )
    labels = {choice["label"] for choice in choices}
    if (
        not PDF_QUESTION_MIN_CHOICES <= len(choices) <= PDF_QUESTION_MAX_CHOICES
        or not correct_answers
        or not correct_set.issubset(labels)
    ):
        raise ValueError(
            f"Bank question {question.get('original_number') or question.get('number')} is incomplete."
        )
    return {
        "number": number,
        "type": "choice",
        "question": str(question.get("question") or "").strip(),
        "choices": choices,
        "correct": correct_answers,
        "explanation": str(question.get("explanation") or "").strip(),
        "source": {
            "organization": "User-provided document",
            "dataset": bank.get("source_name")
            or bank.get("title")
            or "PDF question bank",
            "version": "",
            "url": "",
            "license": "User-provided; redistribution not cleared",
        },
    }


def _pdf_term_bank_active_terms(bank):
    active = [
        term
        for term in (bank.get("terms") or [])
        if isinstance(term, dict) and term.get("active", True)
    ]
    return sorted(active, key=lambda term: int(term.get("number") or 0))


def _select_pdf_term_bank_items(
    bank, mode="random", count=25, start_number=1, end_number=None
):
    active = _pdf_term_bank_active_terms(bank)
    if not active:
        raise ValueError("This terminology bank has no active terms.")

    mode = str(mode or "random").strip().lower()
    try:
        count = max(1, int(count))
    except Exception:
        count = 25
    count = min(count, len(active))

    if mode == "all":
        return active

    if mode == "range":
        try:
            start_number = int(start_number)
            end_number = int(end_number)
        except Exception:
            raise ValueError("Term range requires valid start and end numbers.")
        if end_number < start_number:
            raise ValueError("Range end must be greater than or equal to range start.")
        selected = [
            term
            for term in active
            if start_number <= int(term.get("number") or 0) <= end_number
        ]
        if not selected:
            raise ValueError("No active terms fall within that range.")
        return selected

    if mode == "sequential":
        try:
            start_number = int(start_number)
        except Exception:
            start_number = 1
        candidates = [
            term
            for term in active
            if int(term.get("number") or 0) >= start_number
        ]
        if not candidates:
            raise ValueError("No active terms exist at or after that starting number.")
        return candidates[:count]

    if mode == "unused":
        used = {
            int(number)
            for number in (bank.get("used_term_numbers") or [])
            if str(number).isdigit()
        }
        candidates = [
            term
            for term in active
            if int(term.get("number") or 0) not in used
        ]
        if not candidates:
            raise ValueError("All active terms in this bank have already been used.")
        return random.sample(candidates, min(count, len(candidates)))

    return random.sample(active, count)


def _pdf_term_source(bank):
    return {
        "organization": "User-provided document",
        "dataset": bank.get("source_name")
        or bank.get("title")
        or "PDF terminology bank",
        "version": "",
        "url": "",
        "license": "User-provided; redistribution not cleared",
    }


def _pdf_terms_matching_questions(bank, selected, direction="random"):
    pairs = [
        {
            "left": str(term.get("term") or "").strip(),
            "right": str(term.get("definition") or "").strip(),
        }
        for term in selected
        if str(term.get("term") or "").strip()
        and str(term.get("definition") or "").strip()
    ]
    if len(pairs) < 2:
        raise ValueError("Matching practice requires at least two complete terms.")
    # Use the same ambiguity rules as the matching builder and playability.
    from dlms.services.content_packs import _matching_record_validation_errors
    errors = _matching_record_validation_errors(
        pairs, context="Selected terminology", left_key="left", right_key="right", record_name="term"
    )
    if errors:
        raise ValueError(" ".join(errors[:3]) + " Review the bank or select distinct terms before generating.")
    question = {
        "number": 1,
        "type": "matching",
        "question": "Match each term with its correct definition.",
        "pairs": pairs,
        "round_size": len(pairs),
        "direction": direction
        if direction in {"random", "term_to_definition", "definition_to_term"}
        else "random",
        "explanation": "Definitions are taken from the reviewed user-provided terminology bank.",
        "source": _pdf_term_source(bank),
    }
    return [question], [dict(question)]


def _pdf_terms_mc_questions(bank, selected, direction="definition_to_term"):
    pool = _pdf_term_bank_active_terms(bank)
    if len(pool) < 4:
        raise ValueError(
            "Multiple-choice terminology practice requires at least four active terms."
        )

    from dlms.services.content_packs import _matching_comparison_key
    prompt_field, answer_field = (("term", "definition") if direction == "term_to_definition"
                                  else ("definition", "term"))
    key = _matching_comparison_key
    runtime, db_questions = [], []
    seen_prompts = set()
    for number, target in enumerate(selected, 1):
        target_term = str(target.get("term") or "").strip()
        target_def = str(target.get("definition") or "").strip()
        if not target_term or not target_def:
            continue

        prompt_key, answer_key = key(target.get(prompt_field)), key(target.get(answer_field))
        if prompt_key in seen_prompts or any(
            key(term.get(prompt_field)) == prompt_key and key(term.get(answer_field)) != answer_key
            for term in pool
        ):
            raise ValueError("The selected terminology has duplicate or ambiguous prompts. Review the bank or select distinct terms.")
        seen_prompts.add(prompt_key)
        # Distinct answer text, not different bank row IDs, makes a valid
        # distractor. Never display the correct text as an incorrect option.
        distinct = {}
        for term in pool:
            candidate = key(term.get(answer_field))
            if (candidate and candidate != answer_key
                    and int(term.get("number") or 0) != int(target.get("number") or 0)):
                distinct.setdefault(candidate, term)
        if len(distinct) < 3:
            raise ValueError("Multiple-choice terminology practice requires four distinct answer texts. Review the bank or use matching practice.")
        distractors = random.sample(list(distinct.values()), 3)
        option_terms = [target] + distractors
        random.shuffle(option_terms)

        choices = []
        correct = []
        for option in option_terms:
            label = chr(65 + len(choices))
            is_correct = int(option.get("number") or 0) == int(
                target.get("number") or 0
            )
            if direction == "term_to_definition":
                text = str(option.get("definition") or "").strip()
            else:
                text = str(option.get("term") or "").strip()
            choices.append(
                {"label": label, "text": text, "is_correct": is_correct}
            )
            if is_correct:
                correct.append(label)

        if direction == "term_to_definition":
            question_text = (
                f"Which definition best matches the term: {target_term}?"
            )
        else:
            question_text = f"Which term best matches this definition? {target_def}"

        question = {
            "number": number,
            "type": "choice",
            "question": question_text,
            "choices": choices,
            "correct": correct,
            "explanation": f"{target_term}: {target_def}",
            "source": _pdf_term_source(bank),
        }
        runtime.append(question)
        db_questions.append(dict(question))

    if not runtime:
        raise ValueError("No usable multiple-choice questions were generated.")
    return runtime, db_questions


def pdf_import_page(dependencies):
    try:
        dependencies.prune_ocr_staging()
    except Exception as exc:
        print(f"[OCR STAGING CLEANUP ERROR] {type(exc).__name__}: {exc}")
    runtime = dependencies.detect_ocr_runtime()
    diagnostic = None if runtime is not None else dependencies.diagnose_ocr_runtime()
    return render_template(
        "pdf_import/index.html",
        banks=dependencies.list_pdf_question_banks(),
        term_banks=dependencies.list_pdf_terminology_banks(),
        ocr_available=runtime is not None,
        ocr_version=getattr(runtime, "version", "") if runtime is not None else "",
        ocr_unavailable_guidance=(
            getattr(diagnostic, "guidance", "") if diagnostic is not None else ""
        ),
        ocr_max_files=dependencies.ocr_screenshot_max_files(),
        ocr_max_file_mib=dependencies.ocr_screenshot_max_file_bytes() // (1024 * 1024),
        ocr_max_batch_mib=dependencies.ocr_screenshot_max_batch_bytes() // (1024 * 1024),
    )


def pdf_question_bank_delete(dependencies, bank_id):
    try:
        title = dependencies.delete_pdf_question_bank(bank_id)
        flash(
            f"Deleted source question bank '{title}'. Existing generated quizzes were not deleted.",
            "success",
        )
    except FileNotFoundError:
        flash(
            "PDF question bank was already removed or could not be found.", "error"
        )
    except Exception as exc:
        print(f"[PDF QUESTION BANK DELETE ERROR] {type(exc).__name__}: {exc}")
        flash("Could not delete the PDF question bank.", "error")
    return redirect("/pdf-import")


def pdf_terminology_bank_delete(dependencies, bank_id):
    try:
        title = dependencies.delete_pdf_terminology_bank(bank_id)
        flash(
            f"Deleted source terminology bank '{title}'. Existing generated quizzes were not deleted.",
            "success",
        )
    except FileNotFoundError:
        flash(
            "PDF terminology bank was already removed or could not be found.", "error"
        )
    except Exception as exc:
        print(f"[PDF TERMINOLOGY BANK DELETE ERROR] {type(exc).__name__}: {exc}")
        flash("Could not delete the PDF terminology bank.", "error")
    return redirect("/pdf-import")


# Try the text layer first. A forced type affects the review flow, but both parsers provide evidence when type detection is automatic.
def pdf_import_analyze(dependencies):
    pdf_import_max_bytes = dependencies.pdf_import_max_bytes()
    multipart_overhead_bytes = dependencies.upload_multipart_overhead_bytes()
    upload = request.files.get("pdf_file")
    if not upload or not upload.filename:
        flash("Choose a PDF to analyze.", "error")
        return redirect("/pdf-import")
    if not str(upload.filename).lower().endswith(".pdf"):
        flash("PDF & Image Import accepts PDF files for this workflow.", "error")
        return redirect("/pdf-import")
    if not request.form.get("rights_ok"):
        flash(
            "Confirm that you have permission to use the document for your own study.",
            "error",
        )
        return redirect("/pdf-import")
    if (
        request.content_length
        and request.content_length > pdf_import_max_bytes + multipart_overhead_bytes
    ):
        flash("PDF exceeds the 64 MB PDF & Image Import limit.", "error")
        return redirect("/pdf-import")

    draft_id = _new_pdf_import_draft_id()
    source_name = dependencies.secure_filename(upload.filename) or "study.pdf"
    temp_pdf = None
    pdf_ocr_staged = False
    try:
        temp_pdf = dependencies.save_pdf_import_upload(upload, draft_id)
        pages = dependencies.extract_pdf_pages(temp_pdf)
        pages, removed_margins = dependencies.suppress_repeated_pdf_margins(pages)

        requested_type = (
            request.form.get("pdf_content_type") or "auto"
        ).strip().lower()
        question_result = dependencies.parse_pdf_question_bank(pages)
        glossary_result = dependencies.parse_pdf_glossary(pages)

        if requested_type == "question_bank":
            document_type = "question_bank"
            detection = {"forced": True}
        elif requested_type == "glossary":
            document_type = "glossary"
            detection = {"forced": True}
        else:
            document_type, detection = dependencies.detect_pdf_document_type(
                pages,
                question_result=question_result,
                glossary_result=glossary_result,
            )

        if document_type == "question_bank":
            result = question_result
            if not result.get("questions"):
                result = dependencies.recover_pdf_questions(pages)
                detection = {
                    **(detection or {}),
                    "recovery_mode": True,
                    "reason": "no_structured_question_records",
                }
        elif document_type == "glossary":
            result = glossary_result
            if not result.get("terms"):
                result = dependencies.recover_pdf_glossary(pages)
                detection = {
                    **(detection or {}),
                    "recovery_mode": True,
                    "reason": "no_structured_glossary_records",
                }
        else:
            answer_markers = sum(
                1
                for page in pages
                for line in page.get("lines", [])
                if re.search(r"Correct\s+Answer:", line, re.I)
            )
            choice_lines = sum(
                1
                for page in pages
                for line in page.get("lines", [])
                if re.match(r"^[A-Z][.)]\s+", line)
            )
            if answer_markers or choice_lines >= 2:
                document_type = "question_bank"
                result = dependencies.recover_pdf_questions(pages)
                detection = {
                    **(detection or {}),
                    "recovery_mode": True,
                    "reason": "auto_low_confidence_question_like",
                }
            elif glossary_result.get("terms"):
                document_type = "glossary"
                result = glossary_result
            else:
                document_type = "question_bank"
                result = dependencies.recover_pdf_questions(pages)
                detection = {
                    **(detection or {}),
                    "recovery_mode": True,
                    "reason": "auto_unstructured_recovery",
                }

        if document_type == "question_bank":
            protected_answer_pages = _pdf_terminal_ocr_protected_pages(result)
            # Targeted OCR may supplement a question without replacing its
            # text/answer, but the terminal key itself is never a raster target.
            targeted_candidates = _pdf_ocr_non_key_targets(
                result, dependencies.find_pdf_targeted_ocr_candidates(pages, result)
            )
            targeted_numbers = {
                int(candidate["question_number"])
                for candidate in targeted_candidates
            }
            result["questions"] = [
                question
                if int(question.get("number") or 0) in targeted_numbers
                else dependencies.add_pdf_question_review_slots(question)
                for question in (result.get("questions") or [])
            ]
            page_analysis = dependencies.analyze_pdf_text_usefulness(pages)
            if protected_answer_pages:
                for item in page_analysis:
                    if int(item.get("page") or 0) in protected_answer_pages:
                        item["ocr_candidate"] = False
            protected_target_pages = {
                int(candidate["page"])
                for candidate in targeted_candidates
            } | {
                int(candidate["question_start_page"])
                for candidate in targeted_candidates
            }
            candidates = [
                item
                for item in page_analysis
                if item.get("ocr_candidate")
                and int(item.get("page") or 0) not in protected_target_pages
            ]
            if candidates:
                if protected_answer_pages:
                    flash(
                        "Whole-page OCR skips the selectable questions and answer key so "
                        "their answer evidence stays together. Other eligible pages can still be read.",
                        "info",
                    )
                dependencies.stage_pdf_ocr_document(draft_id, temp_pdf)
                pdf_ocr_staged = True
                draft = {
                    "id": draft_id,
                    "created_at": dependencies.timestamp_now(),
                    "source_name": source_name,
                    "source_kind": "user-provided-pdf-ocr-preflight",
                    "redistribution_status": "not-cleared-for-redistribution",
                    "document_type": "question_bank",
                    "detection": detection,
                    "quiz_title": (request.form.get("quiz_title") or "").strip()
                    or os.path.splitext(source_name)[0],
                    "exam_minutes": dependencies.normalize_exam_minutes(
                        request.form.get("exam_minutes")
                    ),
                    "page_count": len(pages),
                    "removed_margin_text": removed_margins,
                    "pdf_pages": pages,
                    "pdf_ocr_preflight": {
                        "analysis": page_analysis,
                        "terminal_key_scan_current": True,
                        "candidate_pages": [item["page"] for item in candidates],
                        "max_selected_pages": dependencies.pdf_ocr_max_selected_pages(),
                        "ocr_available": dependencies.detect_ocr_runtime() is not None,
                        "targeted_candidates": targeted_candidates,
                    },
                    **result,
                }
                dependencies.save_pdf_import_draft(draft)
                return redirect(
                    url_for("pdf_import.pdf_import_ocr_offer", draft_id=draft_id)
                )
            if targeted_candidates and dependencies.detect_ocr_runtime() is not None:
                dependencies.stage_pdf_ocr_document(draft_id, temp_pdf)
                pdf_ocr_staged = True
                sources = _pdf_targeted_ocr_sources(targeted_candidates)
                for question in result.get("questions") or []:
                    question["pdf_source_number"] = int(
                        question.get("number") or 0
                    )
                draft = {
                    "id": draft_id,
                    "created_at": dependencies.timestamp_now(),
                    "source_name": source_name,
                    "source_kind": "user-provided-pdf-ocr",
                    "redistribution_status": "not-cleared-for-redistribution",
                    "document_type": "question_bank",
                    "detection": {
                        **(detection or {}),
                        "targeted_raster_augmentation": True,
                    },
                    "quiz_title": (request.form.get("quiz_title") or "").strip()
                    or os.path.splitext(source_name)[0],
                    "exam_minutes": dependencies.normalize_exam_minutes(
                        request.form.get("exam_minutes")
                    ),
                    "page_count": len(pages),
                    "removed_margin_text": removed_margins,
                    "targeted_ocr": True,
                    "selective_page_ocr": False,
                    "ocr_batch": {
                        "status": "processing",
                        "total": len(sources),
                        "sources": sources,
                    },
                    **result,
                }
                dependencies.save_pdf_import_draft(draft)
                return redirect(
                    url_for("pdf_import.pdf_import_ocr_processing", draft_id=draft_id)
                )
            if targeted_candidates:
                detection = {
                    **(detection or {}),
                    "targeted_raster_augmentation": False,
                    "targeted_raster_reason": "ocr_unavailable",
                }
                result["questions"] = [
                    dependencies.add_pdf_question_review_slots(question)
                    for question in (result.get("questions") or [])
                ]
            if not result.get("questions"):
                raise ValueError(
                    "No selectable text could be recovered from this PDF."
                )
        elif document_type == "glossary" and not result.get("terms"):
            raise ValueError(
                "No selectable text could be recovered from this PDF. OCR is not enabled."
            )

        # Both text parsers already ran against the same selectable text. Keep their
        # bounded drafts together so switching views never needs a second upload.
        # OCR drafts use their separate staging and preview lifecycle above.
        alternate_type = "glossary" if document_type == "question_bank" else "question_bank"
        if alternate_type == "glossary":
            alternate = glossary_result if glossary_result.get("terms") else dependencies.recover_pdf_glossary(pages)
        else:
            alternate = question_result if question_result.get("questions") else dependencies.recover_pdf_questions(pages)
            alternate = {
                **alternate,
                "questions": [
                    dependencies.add_pdf_question_review_slots(question)
                    for question in alternate.get("questions") or []
                ],
            }
        alternate_records = alternate.get("terms") or alternate.get("questions")

        draft = {
            "id": draft_id,
            "created_at": dependencies.timestamp_now(),
            "source_name": source_name,
            "source_kind": "user-provided-pdf",
            "redistribution_status": "not-cleared-for-redistribution",
            "document_type": document_type,
            "detection": detection,
            "quiz_title": (request.form.get("quiz_title") or "").strip()
            or os.path.splitext(source_name)[0],
            "exam_minutes": dependencies.normalize_exam_minutes(
                request.form.get("exam_minutes")
            ),
            "page_count": len(pages),
            "removed_margin_text": removed_margins,
            **result,
        }
        if alternate_records:
            draft["alternate_review"] = {"document_type": alternate_type, **alternate}
        dependencies.save_pdf_import_draft(draft)
    except Exception as exc:
        if pdf_ocr_staged:
            try:
                dependencies.cleanup_pdf_ocr_staging(draft_id)
            except Exception:
                pass
        print(f"[PDF ANALYSIS ERROR] {type(exc).__name__}: {exc}")
        flash(
            "PDF analysis failed. The document may be malformed, encrypted, or outside the supported limits.",
            "error",
        )
        return redirect("/pdf-import")
    finally:
        dependencies.remove_pdf_import_upload(temp_pdf)
    return redirect(f"/pdf-import/review/{draft_id}")


def _load_pdf_ocr_draft(dependencies, draft_id, *allowed_source_kinds):
    draft = dependencies.load_pdf_import_draft(draft_id)
    if draft.get("source_kind") not in set(allowed_source_kinds):
        raise ValueError("Not a selective PDF OCR draft")
    return draft


def _pdf_terminal_ocr_protected_pages(result):
    """Keep the selectable key and all question text it was evaluated against."""
    key_pages = set(result.get("terminal_answer_key_pages") or [])
    if not key_pages:
        return set()
    return key_pages | {
        int(page) for question in (result.get("questions") or [])
        for page in (question.get("pages") or [])
    }


def _pdf_ocr_non_key_targets(result, candidates):
    key_pages = set(result.get("terminal_answer_key_pages") or [])
    if not key_pages:
        return candidates
    return [candidate for candidate in candidates
            if int(candidate["page"]) not in key_pages
            and int(candidate["question_start_page"]) not in key_pages]


def _pdf_ocr_candidate_pages(draft):
    preflight = (
        draft.get("pdf_ocr_preflight")
        if isinstance(draft.get("pdf_ocr_preflight"), dict)
        else {}
    )
    protected = _pdf_terminal_ocr_protected_pages(draft)
    return [int(value) for value in preflight.get("candidate_pages") or []
            if int(value) not in protected]


# Probe the local OCR runner before offering recovery; a text draft can still be reviewed without OCR.
def pdf_import_ocr_offer(dependencies, draft_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr-preflight"
        )
    except Exception as exc:
        print(f"[PDF OCR PREFLIGHT LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The scanned-PDF OCR offer is unavailable or expired.", "error")
        return redirect("/pdf-import")
    runtime = dependencies.detect_ocr_runtime()
    diagnostic = None if runtime is not None else dependencies.diagnose_ocr_runtime()
    return render_template(
        "pdf_import/ocr-pdf-offer.html",
        draft=draft,
        page_analysis=draft.get("pdf_ocr_preflight", {}).get("analysis") or [],
        ocr_available=runtime is not None,
        ocr_version=getattr(runtime, "version", "") if runtime is not None else "",
        ocr_unavailable_guidance=(
            getattr(diagnostic, "guidance", "") if diagnostic is not None else ""
        ),
        max_selected_pages=dependencies.pdf_ocr_max_selected_pages(),
    )


def _pdf_ocr_direct_questions(dependencies, pages, *, add_review_slots=True):
    result = dependencies.parse_pdf_question_bank(pages)
    if not result.get("questions") and pages:
        result = dependencies.recover_pdf_questions(pages)
    if add_review_slots:
        result["questions"] = [
            dependencies.add_pdf_question_review_slots(question)
            for question in (result.get("questions") or [])
        ]
    return result


def _pdf_targeted_ocr_sources(candidates):
    return [
        {
            "id": secrets.token_hex(10),
            "index": index,
            "page": int(candidate["page"]),
            "question_number": int(candidate["question_number"]),
            "question_start_page": int(candidate["question_start_page"]),
            "source_type": "question_region",
            "kind": str(candidate["kind"]),
            "bbox": dict(candidate["bbox"]),
            "region_count": int(candidate.get("region_count") or 1),
            "original_name": (
                f"PDF question {candidate['question_number']} raster region"
            ),
            "status": "pending",
        }
        for index, candidate in enumerate(candidates, 1)
    ]


def pdf_import_ocr_continue_without(dependencies, draft_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr-preflight"
        )
        if not draft.get("questions"):
            raise ValueError("No selectable question text was recovered.")
        draft["source_kind"] = "user-provided-pdf"
        draft["questions"] = [
            dependencies.add_pdf_question_review_slots(question)
            for question in (draft.get("questions") or [])
        ]
        draft.pop("pdf_pages", None)
        draft.pop("pdf_ocr_preflight", None)
        dependencies.save_pdf_import_draft(draft)
        try:
            dependencies.cleanup_pdf_ocr_staging(draft_id)
        except Exception as exc:
            print(f"[PDF OCR DECLINE CLEANUP ERROR] {type(exc).__name__}: {exc}")
        return redirect(url_for("pdf_import.pdf_import_review", draft_id=draft_id))
    except Exception as exc:
        print(f"[PDF OCR DECLINE ERROR] {type(exc).__name__}: {exc}")
        flash(
            "No usable selectable-text questions were available without OCR.",
            "error",
        )
        return redirect(url_for("pdf_import.pdf_import_ocr_offer", draft_id=draft_id))


def pdf_import_ocr_start(dependencies, draft_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr-preflight"
        )
        if dependencies.detect_ocr_runtime() is None:
            raise ValueError("Selective PDF OCR is unavailable in this runtime.")
        pages = draft.get("pdf_pages") if isinstance(draft.get("pdf_pages"), list) else []
        preflight = draft.get("pdf_ocr_preflight") or {}
        if pages and not preflight.get("terminal_key_scan_current"):
            # A preflight created before this rule may still list a key page
            # as selectable. Recheck the retained full text before starting OCR.
            full_result = _pdf_ocr_direct_questions(
                dependencies, pages, add_review_slots=not preflight.get("targeted_candidates")
            )
            if full_result.get("terminal_answer_key_pages"):
                draft.update(full_result)
                protected = _pdf_terminal_ocr_protected_pages(draft)
                preflight["candidate_pages"] = _pdf_ocr_candidate_pages(draft)
                preflight["targeted_candidates"] = _pdf_ocr_non_key_targets(
                    draft, preflight.get("targeted_candidates") or []
                )
                for item in preflight.get("analysis") or []:
                    if int(item.get("page") or 0) in protected:
                        item["ocr_candidate"] = False
                preflight["terminal_key_scan_current"] = True
                dependencies.save_pdf_import_draft(draft)
        selected = dependencies.validate_pdf_ocr_selection(
            request.form.getlist("ocr_pages"), _pdf_ocr_candidate_pages(draft)
        )
        selected_set = set(selected)
        direct_pages = [
            page for page in pages if int(page.get("page") or 0) not in selected_set
        ]
        targeted_candidates = draft.get("pdf_ocr_preflight", {}).get(
            "targeted_candidates"
        ) or []
        if draft.get("terminal_answer_key_pages"):
            # Re-parsing a subset can remove the evidence that made a key unsafe.
            # Carry the original selectable review (including warnings) intact.
            direct_result = draft
        else:
            direct_result = _pdf_ocr_direct_questions(
                dependencies,
                direct_pages,
                add_review_slots=not targeted_candidates,
            )
        direct_numbers = {
            int(question.get("number") or 0)
            for question in (direct_result.get("questions") or [])
        }
        targeted_candidates = [
            candidate
            for candidate in targeted_candidates
            if int(candidate.get("question_number") or 0) in direct_numbers
        ]
        targeted_numbers = {
            int(candidate["question_number"])
            for candidate in targeted_candidates
        }
        direct_result["questions"] = [
            question
            if int(question.get("number") or 0) in targeted_numbers
            else dependencies.add_pdf_question_review_slots(question)
            for question in (direct_result.get("questions") or [])
        ]
        for question in direct_result.get("questions") or []:
            question["pdf_source_number"] = int(question.get("number") or 0)
            if direct_result.get("recovery_mode"):
                # Manual fallback rows may only have a page-local review index.
                question["pdf_source_number_untrusted"] = True
        sources = [
            {
                "id": secrets.token_hex(10),
                "index": index,
                "page": page_number,
                "original_name": f"PDF page {page_number}",
                "source_type": "page",
                "status": "pending",
            }
            for index, page_number in enumerate(selected, 1)
        ]
        targeted_sources = _pdf_targeted_ocr_sources(targeted_candidates)
        for offset, source in enumerate(targeted_sources, len(sources) + 1):
            source["index"] = offset
        sources.extend(targeted_sources)
        draft.update(
            {
                "source_kind": "user-provided-pdf-ocr",
                "targeted_ocr": bool(targeted_sources),
                "selective_page_ocr": bool(selected),
                "questions": direct_result.get("questions") or [],
                "summary": direct_result.get("summary") or {},
                "ocr_batch": {
                    "status": "processing",
                    "total": len(sources),
                    "sources": sources,
                },
            }
        )
        draft["pdf_ocr_preflight"]["selected_pages"] = selected
        draft.pop("pdf_pages", None)
        dependencies.save_pdf_import_draft(draft)
        return redirect(
            url_for("pdf_import.pdf_import_ocr_processing", draft_id=draft_id)
        )
    except Exception as exc:
        print(f"[PDF OCR SELECTION ERROR] {type(exc).__name__}: {exc}")
        flash(str(exc) if isinstance(exc, ValueError) else "PDF OCR could not start.", "error")
        return redirect(url_for("pdf_import.pdf_import_ocr_offer", draft_id=draft_id))


def pdf_import_ocr_processing(dependencies, draft_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr"
        )
    except Exception as exc:
        print(f"[PDF OCR PROCESS LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The scanned-PDF OCR session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    _batch, sources, processed, failed = _ocr_batch_progress(draft)
    return render_template(
        "pdf_import/process-pdf-ocr.html",
        draft=draft,
        sources=sources,
        processed=processed,
        failed=failed,
    )


def _pdf_question_page_order(question):
    pages = []
    for value in question.get("pages") or []:
        try:
            pages.append(int(value))
        except (TypeError, ValueError):
            continue
    return min(pages) if pages else 1_000_000


# Handle one pending page or region per request. A targeted region may update only its uniquely identified source question.
def pdf_import_ocr_process_next(dependencies, draft_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr"
        )
        _batch, sources, _processed, _failed = _ocr_batch_progress(draft)
        source = next((item for item in sources if item.get("status") == "pending"), None)
        if source is None:
            return jsonify(_ocr_process_response(draft))
        with dependencies.ocr_cancellations.active(draft_id) as cancel_requested:
            try:
                if source.get("source_type") == "question_region":
                    rendered = dependencies.render_pdf_ocr_region(
                        draft_id, source, cancel_requested
                    )
                else:
                    rendered = dependencies.render_pdf_ocr_page(
                        draft_id, int(source["page"]), cancel_requested
                    )
                source.update(rendered)
                observations = dependencies.recognize_pdf_ocr_page(
                    draft_id, source, cancel_requested
                )
                if cancel_requested():
                    raise OCRCancelledError("OCR was cancelled.")
                if source.get("source_type") == "question_region":
                    recovered = dependencies.parse_pdf_raster_choices(observations)
                    # A region is supplemental evidence, not permission to edit more than one existing question.
                    matches = [
                        (index, question)
                        for index, question in enumerate(draft.get("questions") or [])
                        if int(
                            question.get("pdf_source_number")
                            or question.get("number")
                            or 0
                        )
                        == int(source.get("question_number") or -1)
                    ]
                    if len(matches) != 1:
                        source.update({
                            "status": "ocr_failed",
                            "error": "The targeted question boundary is no longer unique.",
                        })
                    else:
                        question_index, question = matches[0]
                        draft["questions"][question_index] = (
                            dependencies.merge_pdf_raster_choices(
                                question, recovered, source
                            )
                        )
                        source["status"] = "processed"
                else:
                    result = dependencies.infer_ocr_questions(
                        observations,
                        source_id=source["id"],
                        source_index=int(source["page"]),
                    )
                    questions = result.get("questions") or []
                    if not questions:
                        source.update({
                            "status": "ocr_failed",
                            "error": "No readable quiz content was detected on this page.",
                        })
                    else:
                        for question in questions:
                            question["pages"] = [int(source["page"])]
                            if draft.get("terminal_answer_key_pages"):
                                # OCR may assign different numbers. Never join or
                                # trust its guessed answer against the source key.
                                question.update(correct="", correct_answers=[],
                                                correctness_confirmation_required=True,
                                                correctness_confirmed=False)
                                if question.get("status") == "complete":
                                    question["status"] = "review"
                                question.setdefault("issues", []).append(
                                    "Check this OCR-recovered question against the PDF answer key "
                                    "and confirm the complete correct-answer set."
                                )
                            metadata = question.setdefault("ocr_metadata", {})
                            metadata.update(
                                {
                                    "source_id": source["id"],
                                    "source_index": source["index"],
                                    "source_name": draft.get("source_name"),
                                    "source_type": "pdf_page",
                                    "page_number": int(source["page"]),
                                }
                            )
                            draft.setdefault("questions", []).append(question)
                        source["status"] = "processed"
            except (OCRCancelledError, InterruptedError):
                dependencies.cleanup_pdf_ocr_staging(draft_id)
                dependencies.delete_pdf_import_draft(draft_id)
                dependencies.ocr_cancellations.clear(draft_id)
                return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
            except Exception as exc:
                print(
                    f"[PDF PAGE OCR ERROR] Page {source.get('page')}: "
                    f"{type(exc).__name__}: {exc}"
                )
                source.update(
                    {
                        "status": "ocr_failed",
                        "error": "OCR or layout analysis failed for this PDF page.",
                    }
                )
            draft["questions"] = sorted(
                draft.get("questions") or [], key=_pdf_question_page_order
            )
            for number, question in enumerate(draft.get("questions") or [], 1):
                question["number"] = number
            _refresh_ocr_draft_summary(draft)
            _batch, pending_sources, _processed, _failed = _ocr_batch_progress(draft)
            if not any(item.get("status") == "pending" for item in pending_sources):
                draft["ocr_batch"]["status"] = "complete"
            dependencies.save_pdf_import_draft(draft)
        return jsonify(_ocr_process_response(draft))
    except OCRTaskBusyError:
        return jsonify({"status": "busy"}), 409
    except Exception as exc:
        print(f"[PDF OCR PROCESSING ERROR] {type(exc).__name__}: {exc}")
        return jsonify({"error": "The scanned-PDF OCR session could not be processed."}), 400


def pdf_import_ocr_cancel(dependencies, draft_id):
    try:
        _load_pdf_ocr_draft(
            dependencies,
            draft_id,
            "user-provided-pdf-ocr-preflight",
            "user-provided-pdf-ocr",
        )
    except Exception:
        flash("The scanned-PDF OCR session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    active = dependencies.ocr_cancellations.request_cancel(draft_id)
    if active:
        if request.accept_mimetypes.best == "application/json":
            return jsonify({"status": "cancelling"}), 202
        flash("Stopping scanned-PDF OCR…", "info")
        return redirect("/pdf-import")
    dependencies.cleanup_pdf_ocr_staging(draft_id)
    dependencies.delete_pdf_import_draft(draft_id)
    dependencies.ocr_cancellations.clear(draft_id)
    if request.accept_mimetypes.best == "application/json":
        return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
    flash("Scanned-PDF OCR import cancelled. Temporary source files were removed.", "info")
    return redirect("/pdf-import")


def pdf_import_ocr_page_preview(dependencies, draft_id, page_number):
    try:
        draft = _load_pdf_ocr_draft(dependencies, draft_id, "user-provided-pdf-ocr")
        selected = set(draft.get("pdf_ocr_preflight", {}).get("selected_pages") or [])
        if int(page_number) not in selected:
            raise FileNotFoundError
        path = dependencies.pdf_ocr_page_preview_path(draft_id, page_number)
        response = send_file(path, mimetype="image/png", conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except (FileNotFoundError, ValueError, OSError):
        return "Source preview no longer available", 404


def pdf_import_ocr_region_preview(dependencies, draft_id, source_id):
    try:
        draft = _load_pdf_ocr_draft(
            dependencies, draft_id, "user-provided-pdf-ocr"
        )
        _batch, sources, _processed, _failed = _ocr_batch_progress(draft)
        source = next(
            (
                item
                for item in sources
                if item.get("id") == source_id
                and item.get("source_type") == "question_region"
            ),
            None,
        )
        if source is None:
            raise FileNotFoundError
        path = dependencies.pdf_ocr_region_preview_path(draft_id, source_id)
        response = send_file(path, mimetype="image/png", conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except (FileNotFoundError, ValueError, OSError):
        return "Source preview no longer available", 404


def _ocr_batch_progress(draft):
    batch = draft.get("ocr_batch") if isinstance(draft.get("ocr_batch"), dict) else {}
    sources = batch.get("sources") if isinstance(batch.get("sources"), list) else []
    processed = sum(1 for source in sources if source.get("status") != "pending")
    failed = sum(
        1
        for source in sources
        if source.get("status") in {"validation_failed", "ocr_failed"}
    )
    return batch, sources, processed, failed


def _refresh_ocr_draft_summary(draft):
    questions = draft.get("questions") if isinstance(draft.get("questions"), list) else []
    statuses = [str(question.get("status") or "incomplete") for question in questions]
    draft["summary"] = {
        "detected": len(questions),
        "complete": statuses.count("complete"),
        "review": statuses.count("review"),
        "incomplete": statuses.count("incomplete"),
    }


def pdf_import_screenshots(dependencies):
    uploads = [upload for upload in request.files.getlist("screenshots") if upload.filename]
    if not request.form.get("rights_ok"):
        flash(
            "Confirm that you have permission to use the screenshots for your own study.",
            "error",
        )
        return redirect("/pdf-import")
    if dependencies.detect_ocr_runtime() is None:
        flash(
            "Screenshot OCR is unavailable because no complete validated local OCR "
            "runtime is active. Review the setup guidance on this page.",
            "error",
        )
        return redirect("/pdf-import")

    draft_id = _new_pdf_import_draft_id()
    try:
        sources = dependencies.stage_ocr_screenshots(uploads, draft_id)
        source_names = [source.get("original_name") for source in sources]
        title = (request.form.get("quiz_title") or "").strip()
        draft = {
            "id": draft_id,
            "created_at": dependencies.timestamp_now(),
            "source_name": (
                title
                or (source_names[0] if len(source_names) == 1 else f"Screenshot OCR batch ({len(source_names)} images)")
            ),
            "source_kind": "user-provided-screenshot-ocr",
            "redistribution_status": "not-cleared-for-redistribution",
            "document_type": "question_bank",
            "detection": {"ocr": True, "recovery_mode": True},
            "quiz_title": title or "Screenshot Question Bank",
            "exam_minutes": dependencies.normalize_exam_minutes(
                request.form.get("exam_minutes")
            ),
            "page_count": len(sources),
            "removed_margin_text": [],
            "questions": [],
            "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0},
            "ocr_batch": {
                "status": "processing",
                "total": len(sources),
                "sources": sources,
            },
        }
        dependencies.save_pdf_import_draft(draft)
    except Exception as exc:
        dependencies.cleanup_ocr_staging(draft_id)
        print(f"[OCR SCREENSHOT STAGING ERROR] {type(exc).__name__}: {exc}")
        public_error = (
            str(exc)
            if isinstance(exc, ValueError)
            else "The screenshot batch could not be staged safely."
        )
        flash(public_error or "The screenshot batch could not be staged safely.", "error")
        return redirect("/pdf-import")
    return redirect(url_for("pdf_import.pdf_import_screenshot_processing", draft_id=draft_id))


def pdf_import_screenshot_processing(dependencies, draft_id):
    try:
        draft = dependencies.load_pdf_import_draft(draft_id)
        if draft.get("source_kind") != "user-provided-screenshot-ocr":
            raise ValueError("Not a screenshot OCR draft")
    except Exception as exc:
        print(f"[OCR PROCESSING LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The screenshot OCR review session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    _batch, sources, processed, failed = _ocr_batch_progress(draft)
    return render_template(
        "pdf_import/process-screenshots.html",
        draft=draft,
        sources=sources,
        processed=processed,
        failed=failed,
    )


def _ocr_process_response(draft):
    batch, sources, processed, failed = _ocr_batch_progress(draft)
    pending = [source for source in sources if source.get("status") == "pending"]
    complete = not pending
    review_url = (
        url_for("pdf_import.pdf_import_review", draft_id=draft["id"])
        if complete and draft.get("questions")
        else None
    )
    return {
        "status": "complete" if complete else "processing",
        "processed": processed,
        "total": len(sources),
        "failed": failed,
        "next_number": processed + 1 if pending else None,
        "review_url": review_url,
        "has_results": bool(draft.get("questions")),
        "sources": [
            {
                "index": source.get("index"),
                "name": source.get("original_name"),
                "status": source.get("status"),
                "error": source.get("error"),
                "duplicate_of": source.get("duplicate_of"),
            }
            for source in sources
        ],
        "batch_status": batch.get("status"),
    }


# Keep one progress record per screenshot so a failed image does not discard results from earlier images.
def pdf_import_screenshot_process_next(dependencies, draft_id):
    try:
        draft = dependencies.load_pdf_import_draft(draft_id)
        if draft.get("source_kind") != "user-provided-screenshot-ocr":
            raise ValueError("Not a screenshot OCR draft")
        _batch, sources, _processed, _failed = _ocr_batch_progress(draft)
        source = next(
            (item for item in sources if item.get("status") == "pending"), None
        )
        if source is None:
            return jsonify(_ocr_process_response(draft))

        with dependencies.ocr_cancellations.active(draft_id) as cancel_requested:
            try:
                observations = dependencies.recognize_ocr_source(
                    draft_id, source, cancel_requested
                )
                if cancel_requested():
                    raise OCRCancelledError("OCR was cancelled.")
                result = dependencies.infer_ocr_questions(
                    observations,
                    source_id=source["id"],
                    source_index=int(source["index"]),
                )
                if cancel_requested():
                    raise OCRCancelledError("OCR was cancelled.")
                questions = result.get("questions") or []
                if not questions:
                    source.update(
                        {"status": "ocr_failed", "error": "No readable quiz content was detected."}
                    )
                else:
                    for question in questions:
                        metadata = question.setdefault("ocr_metadata", {})
                        metadata.update(
                            {
                                "source_id": source["id"],
                                "source_index": source["index"],
                                "source_name": source["original_name"],
                                "duplicate_of": source.get("duplicate_of"),
                            }
                        )
                        if source.get("duplicate_of"):
                            question.setdefault("issues", []).append(
                                "This screenshot exactly duplicates an earlier image in this batch."
                            )
                        draft.setdefault("questions", []).append(question)
                    source["status"] = "processed"
            except OCRCancelledError:
                dependencies.cleanup_ocr_staging(draft_id)
                dependencies.delete_pdf_import_draft(draft_id)
                dependencies.ocr_cancellations.clear(draft_id)
                return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
            except Exception as exc:
                print(
                    f"[OCR SCREENSHOT ERROR] Source {source.get('index')}: "
                    f"{type(exc).__name__}: {exc}"
                )
                source.update(
                    {
                        "status": "ocr_failed",
                        "error": "OCR or layout analysis failed for this screenshot.",
                    }
                )

            for number, question in enumerate(draft.get("questions") or [], 1):
                question["number"] = number
            _refresh_ocr_draft_summary(draft)
            _batch, pending_sources, _processed, _failed = _ocr_batch_progress(draft)
            if not any(item.get("status") == "pending" for item in pending_sources):
                draft["ocr_batch"]["status"] = "complete"
            dependencies.save_pdf_import_draft(draft)
        return jsonify(_ocr_process_response(draft))
    except OCRTaskBusyError:
        return jsonify({"status": "busy"}), 409
    except Exception as exc:
        print(f"[OCR PROCESSING ERROR] {type(exc).__name__}: {exc}")
        return jsonify({"error": "The screenshot OCR session could not be processed."}), 400


def pdf_import_screenshot_cancel(dependencies, draft_id):
    try:
        draft = dependencies.load_pdf_import_draft(draft_id)
        if draft.get("source_kind") != "user-provided-screenshot-ocr":
            raise ValueError("Not a screenshot OCR draft")
    except Exception as exc:
        print(f"[OCR CANCELLATION LOAD ERROR] {type(exc).__name__}: {exc}")
        if request.accept_mimetypes.best == "application/json":
            return jsonify({"error": "The screenshot OCR session is unavailable."}), 404
        flash("The screenshot OCR review session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    active = dependencies.ocr_cancellations.request_cancel(draft_id)
    if active:
        if request.accept_mimetypes.best == "application/json":
            return jsonify({"status": "cancelling"}), 202
        flash("Stopping screenshot OCR…", "info")
        return redirect("/pdf-import")
    dependencies.cleanup_ocr_staging(draft_id)
    dependencies.delete_pdf_import_draft(draft_id)
    dependencies.ocr_cancellations.clear(draft_id)
    if request.accept_mimetypes.best == "application/json":
        return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
    flash("Screenshot OCR import cancelled. Temporary source images were removed.", "info")
    return redirect("/pdf-import")


_OCR_MATCHING_SOURCE_KINDS = {
    "user-provided-ocr-matching-images",
    "user-provided-ocr-matching-pdf",
}


def _load_ocr_matching_draft(dependencies, draft_id):
    draft = dependencies.load_pdf_import_draft(draft_id)
    if draft.get("source_kind") not in _OCR_MATCHING_SOURCE_KINDS:
        raise ValueError("Not an OCR matching draft")
    return draft


def _cleanup_ocr_matching_sources(dependencies, draft):
    draft_id = draft["id"]
    if draft.get("source_kind") == "user-provided-ocr-matching-pdf":
        dependencies.cleanup_pdf_ocr_staging(draft_id)
    else:
        dependencies.cleanup_ocr_staging(draft_id)


def pdf_import_ocr_matching(dependencies):
    image_uploads = [
        upload
        for upload in request.files.getlist("matching_images")
        if upload.filename
    ]
    pdf_upload = request.files.get("matching_pdf")
    has_pdf = bool(pdf_upload and pdf_upload.filename)
    if not request.form.get("rights_ok"):
        flash(
            "Confirm that you have permission to use these sources for your own study.",
            "error",
        )
        return redirect("/pdf-import")
    if dependencies.detect_ocr_runtime() is None:
        flash(
            "Terminology OCR is unavailable because no complete validated local OCR "
            "runtime is active.",
            "error",
        )
        return redirect("/pdf-import")
    if not image_uploads and not has_pdf:
        flash("Choose one or more images or one scanned PDF.", "error")
        return redirect("/pdf-import")
    if image_uploads and has_pdf:
        flash("Import images or one scanned PDF at a time, not both together.", "error")
        return redirect("/pdf-import")
    title = (request.form.get("quiz_title") or "").strip()
    matching_question = (request.form.get("matching_question") or "").strip()
    matching_direction = request.form.get("matching_direction") or "term_to_definition"
    if len(title) > 240 or len(matching_question) > 10_000:
        flash("The terminology OCR title or matching prompt is too long.", "error")
        return redirect("/pdf-import")
    if matching_direction not in {
        "term_to_definition", "definition_to_term", "random",
    }:
        flash("Choose a supported matching direction.", "error")
        return redirect("/pdf-import")

    draft_id = _new_pdf_import_draft_id()
    temp_pdf = None
    source_kind = "user-provided-ocr-matching-images"
    staging_created = False
    draft_saved = False
    try:
        if image_uploads:
            sources = dependencies.stage_ocr_screenshots(image_uploads, draft_id)
            staging_created = True
        else:
            source_kind = "user-provided-ocr-matching-pdf"
            temp_pdf = dependencies.save_pdf_import_upload(pdf_upload, draft_id)
            pages = dependencies.extract_pdf_pages(temp_pdf)
            if not pages:
                raise ValueError("The scanned PDF has no pages.")
            maximum = dependencies.pdf_ocr_max_selected_pages()
            if len(pages) > maximum:
                raise ValueError(
                    f"Terminology OCR accepts at most {maximum} PDF pages per import."
                )
            dependencies.stage_pdf_ocr_document(draft_id, temp_pdf)
            staging_created = True
            safe_name = dependencies.secure_filename(pdf_upload.filename) or "scanned.pdf"
            sources = [
                {
                    "id": f"page{page_number:04d}",
                    "index": page_number,
                    "page": page_number,
                    "source_type": "pdf_page",
                    "original_name": f"{safe_name} · page {page_number}",
                    "status": "pending",
                }
                for page_number in range(1, len(pages) + 1)
            ]
        source_names = [source.get("original_name") for source in sources]
        draft = {
            "id": draft_id,
            "created_at": dependencies.timestamp_now(),
            "source_name": (
                source_names[0]
                if len(source_names) == 1
                else f"Terminology OCR batch ({len(source_names)} sources)"
            ),
            "source_kind": source_kind,
            "redistribution_status": "not-cleared-for-redistribution",
            "document_type": "matching",
            "detection": {"ocr": True, "matching_extraction": True},
            "quiz_title": title or "OCR Terminology Matching",
            "matching_question": matching_question or "Match each term to its definition.",
            "matching_direction": matching_direction,
            "page_count": len(sources),
            "matching_results": [],
            "ocr_batch": {
                "status": "processing",
                "total": len(sources),
                "sources": sources,
            },
        }
        dependencies.save_pdf_import_draft(draft)
        draft_saved = True
    except Exception as exc:
        if staging_created:
            try:
                if source_kind == "user-provided-ocr-matching-pdf":
                    dependencies.cleanup_pdf_ocr_staging(draft_id)
                else:
                    dependencies.cleanup_ocr_staging(draft_id)
            except Exception:
                pass
        if draft_saved:
            dependencies.delete_pdf_import_draft(draft_id)
        print(f"[OCR MATCHING STAGING ERROR] {type(exc).__name__}: {exc}")
        public_error = (
            str(exc)
            if isinstance(exc, ValueError)
            else "The terminology OCR sources could not be staged safely."
        )
        flash(public_error, "error")
        return redirect("/pdf-import")
    finally:
        dependencies.remove_pdf_import_upload(temp_pdf)
    return redirect(
        url_for("pdf_import.pdf_import_ocr_matching_processing", draft_id=draft_id)
    )


def pdf_import_ocr_matching_processing(dependencies, draft_id):
    try:
        draft = _load_ocr_matching_draft(dependencies, draft_id)
    except Exception as exc:
        print(f"[OCR MATCHING PROCESSING LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The terminology OCR session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    _batch, sources, processed, failed = _ocr_batch_progress(draft)
    return render_template(
        "pdf_import/process-ocr-matching.html",
        draft=draft,
        sources=sources,
        processed=processed,
        failed=failed,
    )


def _ocr_matching_process_response(dependencies, draft):
    batch, sources, processed, failed = _ocr_batch_progress(draft)
    pending = [source for source in sources if source.get("status") == "pending"]
    if pending:
        return {
            "status": "processing",
            "processed": processed,
            "total": len(sources),
            "failed": failed,
            "has_results": bool(draft.get("matching_results")),
            "sources": _ocr_matching_source_states(sources),
        }
    results = [
        result for result in (draft.get("matching_results") or [])
        if isinstance(result, dict)
        and (result.get("pairs") or result.get("unassigned"))
    ]
    review_url = None
    if results:
        review_id, _review = dependencies.stage_ocr_matching_review(draft)
        review_url = url_for("external_ai.external_ai_review", draft_id=review_id)
    try:
        _cleanup_ocr_matching_sources(dependencies, draft)
    except Exception as exc:
        print(f"[OCR MATCHING CLEANUP ERROR] {type(exc).__name__}: {exc}")
    try:
        dependencies.delete_pdf_import_draft(draft["id"])
    except Exception as exc:
        print(f"[OCR MATCHING DRAFT CLEANUP ERROR] {type(exc).__name__}: {exc}")
    dependencies.ocr_cancellations.clear(draft["id"])
    return {
        "status": "complete",
        "processed": processed,
        "total": len(sources),
        "failed": failed,
        "has_results": bool(results),
        "review_url": review_url,
        "sources": _ocr_matching_source_states(sources),
        "batch_status": batch.get("status"),
    }


def _ocr_matching_source_states(sources):
    return [
        {
            "index": source.get("index"),
            "name": source.get("original_name"),
            "status": source.get("status"),
            "error": source.get("error"),
        }
        for source in sources
    ]


# Keep PDF-page and image recognition separate, then send the resulting observations through the same terminology parser.
def pdf_import_ocr_matching_process_next(dependencies, draft_id):
    try:
        draft = _load_ocr_matching_draft(dependencies, draft_id)
        _batch, sources, _processed, _failed = _ocr_batch_progress(draft)
        source = next(
            (item for item in sources if item.get("status") == "pending"), None
        )
        if source is None:
            return jsonify(_ocr_matching_process_response(dependencies, draft))

        with dependencies.ocr_cancellations.active(draft_id) as cancel_requested:
            try:
                if source.get("source_type") == "pdf_page":
                    rendered = dependencies.render_pdf_ocr_page(
                        draft_id, int(source["page"]), cancel_requested
                    )
                    source.update({
                        "width": int(rendered["width"]),
                        "height": int(rendered["height"]),
                    })
                    observations = dependencies.recognize_pdf_ocr_page(
                        draft_id, source, cancel_requested
                    )
                else:
                    observations = dependencies.recognize_ocr_matching_source(
                        draft_id, source, cancel_requested
                    )
                if cancel_requested():
                    raise OCRCancelledError("OCR was cancelled.")
                result = dependencies.extract_ocr_matching_pairs(
                    observations,
                    source_id=source["id"],
                    source_index=int(source["index"]),
                    source_name=source["original_name"],
                    source_page_number=source.get("page"),
                )
                if cancel_requested():
                    raise OCRCancelledError("OCR was cancelled.")
                if not result.get("line_count"):
                    source.update({
                        "status": "ocr_failed",
                        "error": "No readable terminology text was detected.",
                    })
                else:
                    if source.get("duplicate_of"):
                        result.setdefault("diagnostics", []).append({
                            "severity": "warning",
                            "code": "duplicate_ocr_source",
                            "path": f"source[{source['index']}]",
                            "message": "This image exactly duplicates an earlier batch source.",
                        })
                    draft.setdefault("matching_results", []).append(result)
                    source["status"] = "processed"
            except (OCRCancelledError, InterruptedError):
                _cleanup_ocr_matching_sources(dependencies, draft)
                dependencies.delete_pdf_import_draft(draft_id)
                dependencies.ocr_cancellations.clear(draft_id)
                return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
            except Exception as exc:
                print(
                    f"[OCR MATCHING ERROR] Source {source.get('index')}: "
                    f"{type(exc).__name__}: {exc}"
                )
                source.update({
                    "status": "ocr_failed",
                    "error": "OCR or terminology layout analysis failed for this source.",
                })

            _batch, pending_sources, _processed, _failed = _ocr_batch_progress(draft)
            if not any(item.get("status") == "pending" for item in pending_sources):
                draft["ocr_batch"]["status"] = "complete"
            dependencies.save_pdf_import_draft(draft)
        return jsonify(_ocr_matching_process_response(dependencies, draft))
    except OCRTaskBusyError:
        return jsonify({"status": "busy"}), 409
    except Exception as exc:
        print(f"[OCR MATCHING PROCESSING ERROR] {type(exc).__name__}: {exc}")
        return jsonify({"error": "The terminology OCR session could not be processed."}), 400


def pdf_import_ocr_matching_cancel(dependencies, draft_id):
    try:
        draft = _load_ocr_matching_draft(dependencies, draft_id)
    except Exception:
        flash("The terminology OCR session is unavailable or expired.", "error")
        return redirect("/pdf-import")
    active = dependencies.ocr_cancellations.request_cancel(draft_id)
    if active:
        if request.accept_mimetypes.best == "application/json":
            return jsonify({"status": "cancelling"}), 202
        flash("Stopping terminology OCR…", "info")
        return redirect("/pdf-import")
    _cleanup_ocr_matching_sources(dependencies, draft)
    dependencies.delete_pdf_import_draft(draft_id)
    dependencies.ocr_cancellations.clear(draft_id)
    if request.accept_mimetypes.best == "application/json":
        return jsonify({"status": "cancelled", "redirect_url": "/pdf-import"})
    flash("Terminology OCR import cancelled. Temporary sources were removed.", "info")
    return redirect("/pdf-import")


def pdf_import_screenshot_source(dependencies, draft_id, source_id):
    try:
        draft = dependencies.load_pdf_import_draft(draft_id)
        if draft.get("source_kind") != "user-provided-screenshot-ocr":
            raise FileNotFoundError
        _batch, sources, _processed, _failed = _ocr_batch_progress(draft)
        source = next(
            (item for item in sources if item.get("id") == source_id), None
        )
        if source is None:
            raise FileNotFoundError
        path = dependencies.ocr_staged_source_path(draft_id, source)
        mime_type = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(path.suffix.lower())
        if mime_type is None:
            raise FileNotFoundError
        response = send_file(path, mimetype=mime_type, conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except (FileNotFoundError, ValueError, OSError):
        return "Source preview no longer available", 404


def _render_pdf_glossary_review(draft):
    return render_template("pdf_import/review-glossary.html", draft=draft)


def _pdf_draft_review_view(draft, requested_type):
    """Select a saved text interpretation without rewriting the original draft."""
    if not requested_type or requested_type == draft.get("document_type"):
        return draft
    alternate = draft.get("alternate_review")
    if (
        draft.get("source_kind") != "user-provided-pdf"
        or not isinstance(alternate, dict)
        or requested_type != alternate.get("document_type")
        or requested_type not in {"question_bank", "glossary"}
    ):
        raise ValueError("This review does not have the requested interpretation.")
    original_type = draft["document_type"]
    return {
        key: value for key, value in draft.items()
        if key not in {"questions", "terms", "summary", "recovery_mode", "unassigned_text", "unassigned_pages"}
    } | {
        **alternate,
        "detection": {"forced": True},
        "alternate_review": {"document_type": original_type},
        "review_as": requested_type,
    }


def _pdf_hybrid_number_candidates(draft):
    """Provide only nonconflicting OCR suggestions on a mixed PDF review."""
    questions = draft.get("questions") or []
    if draft.get("source_kind") != "user-provided-pdf-ocr" or not draft.get("selective_page_ocr"):
        return None
    if not (draft.get("terminal_answer_key_pages") or any(
        question.get("pdf_source_number") for question in questions
    )):
        return None
    selectable = {
        question["pdf_source_number"] for question in questions
        if type(question.get("pdf_source_number")) is int and question["pdf_source_number"] > 0
        and not question.get("pdf_source_number_untrusted")
    }
    candidates = {
        index: question["ocr_metadata"].get("printed_question_candidate")
        for index, question in enumerate(questions)
        if (question.get("ocr_metadata") or {}).get("source_type") == "pdf_page"
    }
    counts = Counter(candidates.values())
    return {
        index: number for index, number in candidates.items()
        if type(number) is int and number > 0 and counts[number] == 1 and number not in selectable
    }


def _pdf_question_retry_view(draft):
    """Reopen a staged repair only for the question interpretation."""
    retry = draft.get("question_review_edits")
    if not retry or len(retry["questions"]) != len(draft.get("questions") or []):
        return draft
    return {
        **draft,
        "quiz_title": retry["quiz_title"],
        "exam_minutes": retry["exam_minutes"],
        "questions": [
            {**original, **edit}
            for original, edit in zip(draft["questions"], retry["questions"])
        ],
    }


def _pdf_review_redirect(draft_id):
    """A validation error must reopen the interpretation that was being edited."""
    requested_type = request.args.get("review_as")
    return redirect(url_for(
        "pdf_import.pdf_import_review",
        draft_id=draft_id,
        **({"review_as": requested_type} if requested_type else {}),
    ))


# Route terminology drafts to their own review form; question drafts keep their source-specific review metadata.
def pdf_import_review(dependencies, draft_id):
    try:
        draft = dependencies.load_pdf_import_draft(draft_id)
        draft = _pdf_draft_review_view(draft, request.args.get("review_as"))
    except Exception as exc:
        print(f"[PDF REVIEW LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The PDF review session is unavailable or expired.", "error")
        return redirect("/pdf-import")

    if draft.get("document_type") == "glossary":
        return _render_pdf_glossary_review(draft)
    try:
        review_draft = _normalize_pdf_draft_for_review(_pdf_question_retry_view(draft))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect("/pdf-import")
    if review_draft.get("source_kind") in {
        "user-provided-screenshot-ocr",
        "user-provided-pdf-ocr",
    }:
        for question in review_draft.get("questions") or []:
            metadata = question.get("ocr_metadata")
            if not isinstance(metadata, dict):
                continue
            source_id = metadata.get("source_id")
            metadata["preview_available"] = False
            if not source_id:
                continue
            _batch, sources, _processed, _failed = _ocr_batch_progress(review_draft)
            source = next(
                (item for item in sources if item.get("id") == source_id), None
            )
            if source is None:
                continue
            try:
                if metadata.get("source_type") == "pdf_question_region":
                    dependencies.pdf_ocr_region_preview_path(draft_id, source_id)
                    preview_url = url_for(
                        "pdf_import.pdf_import_ocr_region_preview",
                        draft_id=draft_id,
                        source_id=source_id,
                    )
                elif review_draft.get("source_kind") == "user-provided-pdf-ocr":
                    page_number = int(metadata.get("page_number") or source.get("page"))
                    dependencies.pdf_ocr_page_preview_path(draft_id, page_number)
                    preview_url = url_for(
                        "pdf_import.pdf_import_ocr_page_preview",
                        draft_id=draft_id,
                        page_number=page_number,
                    )
                else:
                    dependencies.ocr_staged_source_path(draft_id, source)
                    preview_url = url_for(
                        "pdf_import.pdf_import_screenshot_source",
                        draft_id=draft_id,
                        source_id=source_id,
                    )
                metadata["preview_available"] = True
                metadata["preview_url"] = preview_url
            except (FileNotFoundError, ValueError, OSError):
                pass
    hybrid_candidates = _pdf_hybrid_number_candidates(review_draft)
    if hybrid_candidates is not None:
        for index, question in enumerate(review_draft.get("questions") or []):
            question["hybrid_source_number"] = True
            question["ocr_number_candidate"] = hybrid_candidates.get(index)
    return render_template("pdf_import/review-question-bank.html", draft=review_draft)


def _pdf_glossary_editor_rows(originals):
    """Match editor rows by position without accepting submitted source metadata."""
    raw_payload = request.form.get("term_review_payload")
    if raw_payload is None:
        # Older direct callers omit editor fields and save the original parsed rows.
        return [{
            **original,
            "term": str(original.get("term") or ""),
            "definition": str(original.get("definition") or ""),
            "excluded": False,
            "selected": False,
            "boundary_confirmed": False,
        } for original in originals], True
    try:
        submitted = _parse_pdf_review_json(raw_payload)
    except (ValueError, RecursionError):
        submitted = None

    by_index = {}
    ambiguous = set()
    complete = isinstance(submitted, list)
    for item in submitted if complete else []:
        index = item.get("index") if isinstance(item, dict) else None
        if type(index) is not int or not 0 <= index < len(originals):
            complete = False
            continue
        if index in by_index or index in ambiguous:
            complete = False
            ambiguous.add(index)
            by_index.pop(index, None)
            continue
        by_index[index] = item

    complete = complete and len(by_index) == len(originals)
    rows = []
    for index, original in enumerate(originals):
        item = by_index.get(index, {})
        term = item.get("term")
        definition = item.get("definition")
        excluded = item.get("exclude", False)
        if not isinstance(term, str) or not isinstance(definition, str) or type(excluded) is not bool:
            complete = False
        rows.append({
            **original,
            "term": term if isinstance(term, str) else str(original.get("term") or ""),
            "definition": definition if isinstance(definition, str) else str(original.get("definition") or ""),
            "excluded": excluded is True,
            "selected": item.get("selected") is True,
            "boundary_confirmed": item.get("boundary_confirmed") is True,
        })
    return rows, complete


# Build the saved term bank from the original source and the complete set of editor values.
def _save_pdf_glossary_draft(dependencies, draft, draft_id):
    entered_title = request.form.get("quiz_title", "")
    entered_timer = request.form.get("exam_minutes", "")
    current_filter = request.form.get("term_review_filter")
    if current_filter not in ("all", "complete", "review", "incomplete"):
        current_filter = "all"
    rows, complete_payload = _pdf_glossary_editor_rows(draft.get("terms") or [])
    bank_title = entered_title.strip()
    title_error = "" if bank_title else "Enter a terminology bank title."
    if not complete_payload:
        form_error = "DLMS could not read every term edit. Review the rows before saving again."
    elif not rows:
        form_error = "No terminology records were available to save."
    else:
        form_error = ""

    bank_terms = []
    for index, row in enumerate(rows):
        term, definition = row["term"].strip(), row["definition"].strip()
        valid = bool(term and definition)
        errors = {}
        if not row["excluded"]:
            if not term:
                errors["term"] = "Enter a term or exclude this row."
            if not definition:
                errors["definition"] = "Enter a definition or exclude this row."
            if row.get("boundary_confirmation_required") and not row["boundary_confirmed"]:
                errors["boundary"] = "Confirm the term and definition split, or exclude this row."
        row["field_errors"] = errors
        bank_terms.append({
            "number": index + 1,
            "term": term,
            "definition": definition,
            "pages": row.get("pages") or [],
            "parser_status": row.get("status") or ("complete" if valid else "incomplete"),
            "parser_issues": row.get("issues") or [],
            "active": not row["excluded"] and valid,
        })

    if title_error or form_error or any(row["field_errors"] for row in rows):
        # Show the posted editor, not a fresh copy of the parser's draft. None
        # of these edits (or source metadata) is written until a valid save.
        # Return a normal page so Desktop can display actionable form errors.
        return _render_pdf_glossary_review({
            **draft,
            "quiz_title": entered_title,
            "exam_minutes": entered_timer,
            "terms": rows,
            "review_filter": current_filter,
            "title_error": title_error,
            "form_error": form_error,
            "save_rejected": True,
        })

    bank_id = (
        "pdfterms_"
        + secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:14]
    )
    bank = {
        "schema_version": 1,
        "id": bank_id,
        "kind": "terminology",
        "title": bank_title,
        "source_name": draft.get("source_name") or "PDF import",
        "source_kind": draft.get("source_kind") or "user-provided-pdf",
        "redistribution_status": "not-cleared-for-redistribution",
        "created_at": dependencies.timestamp_now(),
        "default_exam_minutes": dependencies.normalize_exam_minutes(entered_timer),
        "page_count": draft.get("page_count") or 0,
        "terms": bank_terms,
        "used_term_numbers": [],
        "generated_quizzes": [],
    }
    dependencies.save_pdf_terminology_bank(bank)
    dependencies.delete_pdf_import_draft(draft_id)

    active_count = len(_pdf_term_bank_active_terms(bank))
    excluded_count = len(bank_terms) - active_count
    flash(
        f"Saved terminology bank '{bank_title}' with {active_count} active term(s)"
        + (
            f" and {excluded_count} excluded source record(s)."
            if excluded_count
            else "."
        ),
        "success",
    )
    return redirect(f"/pdf-import/terms/{bank_id}")


def _pdf_question_form_item(index, original):
    """Read an ordinary HTML form using the same labels as the displayed editor."""
    row = _normalize_pdf_question_for_review(original)
    mode = request.form.get(f"answer_mode_{index}", row["answer_mode"])
    answers = request.form.getlist(f"correct_{index}")
    # Older forms omitted the mode and posted only single-answer radios.
    if not answers and f"answer_mode_{index}" not in request.form:
        answers = row["correct_answers"]
    feedback = dict(row["choice_feedback"])
    for choice in row["choices"]:
        label = choice["label"]
        choice["text"] = request.form.get(f"choice_{index}_{label}", choice["text"])
        note = request.form.get(f"feedback_{index}_{label}")
        if note is not None:
            feedback[label] = note

    return {
        "delete": bool(request.form.get(f"delete_{index}")),
        "question": request.form.get(f"question_{index}", row.get("question", "")),
        "choices": row["choices"],
        "correct_answers": answers,
        "answer_mode": mode,
        "correctness_confirmed": (
            not row["correctness_confirmation_required"]
            or request.form.get(f"confirmed_{index}") == "1"
        ),
        "explanation": request.form.get(f"explanation_{index}", row.get("explanation", "")),
        "feedback": feedback,
    }


def _pdf_question_review_edits(original, submitted):
    """Keep editable fields only. Source metadata and confirmation rules stay server-owned."""
    choices = submitted.get("choices")
    if not isinstance(choices, list):
        choices = []
    if len(choices) > PDF_QUESTION_MAX_CHOICES:
        raise ValueError(
            f"Question {original.get('number')} has more than "
            f"{PDF_QUESTION_MAX_CHOICES} answer choices. Delete choices before saving."
        )
    required = bool(original.get("correctness_confirmation_required"))
    # Only an explicit JSON boolean acknowledges a flagged key; strings such as
    # "false" must not satisfy the confirmation gate through Python truthiness.
    confirmed = submitted.get("correctness_confirmed", not required) is True
    # Carry answer keys and feedback through the old labels when the reviewed choices are relabeled.
    # Keep blank slots until validation succeeds so a retry preserves the exact editor order.
    row = _normalize_pdf_question_for_review({
        "question": str(submitted.get("question") or ""),
        "choices": choices,
        "answer_mode": submitted.get("answer_mode"),
        "correct_answers": _pdf_question_correct_answers(submitted),
        "choice_feedback": submitted.get("feedback"),
        "explanation": str(submitted.get("explanation") or ""),
        "correctness_confirmed": confirmed,
        "delete": submitted.get("delete") is True,
    })
    row.pop("correctness_confirmation_required")
    # Normalization drops empty notes. A cleared feedback field must remain editable on retry.
    notes = submitted.get("feedback")
    if isinstance(notes, dict):
        row["feedback_slots"] = [
            PDF_CHOICE_LABELS[i] for i, choice in enumerate(choices)
            if isinstance(choice, dict) and str(choice.get("label", "")).upper() in notes
        ]
    return row


# The reviewed choice rows may be reordered or removed. Reassign labels and carry answer keys and feedback along with the surviving rows.
def _parse_pdf_review_json(raw_payload):
    # PDF banks can exceed the External AI review size limit; preserve their
    # existing request budget while sharing the unambiguous JSON key policy.
    from dlms.services.question_review import _review_unique_object, _review_reject_constant
    payload = json.loads(raw_payload, object_pairs_hook=_review_unique_object,
                         parse_constant=_review_reject_constant)
    # Use the existing review nesting limit without limiting the bank row count.
    stack = [(payload, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > 14:
            raise ValueError("Review data is nested too deeply.")
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
    return payload


def _save_pdf_question_draft(dependencies, draft, draft_id, source_draft):
    title = request.form.get("quiz_title", "")
    bank_title = title.strip()
    exam_minutes = dependencies.normalize_exam_minutes(request.form.get("exam_minutes"))
    raw_payload = (request.form.get("review_payload") or "").strip()
    try:
        submitted_items = _parse_pdf_review_json(raw_payload) if raw_payload else None
        if raw_payload and not isinstance(submitted_items, list):
            raise ValueError
    except (ValueError, RecursionError):
        flash("Could not read the submitted question review. Please check the draft.", "error")
        return _pdf_review_redirect(draft_id)

    originals = draft.get("questions") or []
    hybrid_candidates = _pdf_hybrid_number_candidates(draft)
    # Capture every row before checking the first one. A failed save must not
    # undo repairs elsewhere, or replace an alternate interpretation or OCR source.
    edits = []
    error = None if bank_title else "Question bank title is required."
    for index, original in enumerate(originals):
        if submitted_items is None:
            submitted = _pdf_question_form_item(index, original)
        else:
            submitted = _pdf_submitted_question_at_index(submitted_items, index)
            if submitted is None:
                error = error or f"Question {original.get('number')} needs one review record."
                edits.append({})
                continue
        try:
            edits.append(_pdf_question_review_edits(original, submitted))
            if hybrid_candidates is not None and index in hybrid_candidates:
                # The candidate comes only from staged OCR, never a posted number.
                edits[-1]["ocr_number_confirmed"] = request.form.get(f"ocr_number_confirmed_{index}") == "1"
        except ValueError as exc:
            error = error or str(exc)
            edits.append({})

    def retry(message):
        source_draft["question_review_edits"] = {
            "quiz_title": title,
            "exam_minutes": request.form.get("exam_minutes", draft.get("exam_minutes")),
            "questions": edits,
        }
        dependencies.save_pdf_import_draft(source_draft)
        flash(message, "error")
        return _pdf_review_redirect(draft_id)

    if error:
        return retry(error)

    bank_questions = []
    for index, (original, row) in enumerate(zip(originals, edits)):
        excluded = row["delete"]
        question = row["question"].strip()
        answer_mode = row["answer_mode"]
        explanation = row["explanation"].strip()
        confirmation_required = bool(original.get("correctness_confirmation_required"))
        correctness_confirmed = row["correctness_confirmed"]
        choices = []
        correct_answers = []
        feedback = {}
        for choice in row["choices"]:
            text = choice["text"].strip()
            if not text:
                continue
            label = PDF_CHOICE_LABELS[len(choices)]
            choices.append({"label": label, "text": text})
            if choice["label"] in row["correct_answers"]:
                correct_answers.append(label)
            note = row["choice_feedback"].get(choice["label"], "")
            if note.strip():
                feedback[label] = note

        missing = []
        if not question:
            missing.append("question text")
        if len(choices) < PDF_QUESTION_MIN_CHOICES:
            missing.append(f"answer choices ({len(choices)} detected/submitted)")
        if pdf_has_duplicate_choices(choices):
            missing.append("duplicate choices must be made distinct")
        if len(correct_answers) != len(row["correct_answers"]):
            missing.append("answer text for every selected correct choice")
        if not correct_answers:
            missing.append("at least one correct answer")
        elif answer_mode == "single" and len(correct_answers) != 1:
            missing.append("exactly one correct answer in single-answer mode")
        elif answer_mode == "multiple" and len(correct_answers) < 2:
            missing.append("at least two correct answers in multiple-answer mode")
        # Check the edited prompt and only count filled, surviving answer choices.
        # Select-all wording has no exact count and keeps the ordinary rule above.
        explicit_count = pdf_explicit_answer_count(question)
        if explicit_count is not None and len(correct_answers) != explicit_count:
            missing.append(f"exactly {explicit_count} correct answer(s), as stated in the prompt")
        if confirmation_required and not correctness_confirmed:
            missing.append("explicit confirmation of the complete correct-answer set")
        valid = not missing
        if not excluded and not valid:
            return retry(
                f"Question {original.get('number')} cannot be active in the bank: "
                f"{', '.join(missing)}. Repair it or mark it for deletion/exclusion."
            )

        feedback_parts = []
        for choice in choices:
            note = str((feedback or {}).get(choice["label"]) or "").strip()
            if note:
                feedback_parts.append(f"{choice['label']}: {note}")
        stored_explanation = explanation
        if feedback_parts:
            stored_explanation = (
                f"{stored_explanation}\n\nOther option notes: "
                + " | ".join(feedback_parts)
            ).strip()

        source_number = int(original.get("number") or index + 1)
        source_number_unverified = False
        if draft.get("source_kind") == "user-provided-pdf-ocr":
            printed = original.get("pdf_source_number")
            if type(printed) is int and printed > 0 and not original.get("pdf_source_number_untrusted"):
                source_number = printed
            elif hybrid_candidates is not None:
                confirmed_number = hybrid_candidates.get(index) if row.get("ocr_number_confirmed") else None
                if confirmed_number is not None:
                    source_number = confirmed_number
                else:
                    source_number_unverified = True
        bank_questions.append(
            {
                "number": index + 1,
                "original_number": source_number,
                **({"source_number_unverified": True} if source_number_unverified else {}),
                "question": question,
                "choices": choices,
                "correct_answers": correct_answers,
                "answer_mode": answer_mode,
                "correctness_confirmed": correctness_confirmed,
                "explanation": stored_explanation,
                "choice_feedback": feedback or {},
                "pages": original.get("pages") or [],
                "parser_status": original.get("status")
                or ("complete" if valid else "incomplete"),
                "parser_issues": original.get("issues") or [],
                "active": not excluded and valid,
            }
        )

    if not bank_questions:
        flash("No parsed questions were available to save.", "error")
        return _pdf_review_redirect(draft_id)

    bank_id = (
        "pdfbank_"
        + secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:14]
    )
    bank = {
        "schema_version": 2,
        "id": bank_id,
        "title": bank_title,
        "source_name": draft.get("source_name") or "PDF import",
        "source_kind": draft.get("source_kind") or "user-provided-pdf",
        "redistribution_status": "not-cleared-for-redistribution",
        "created_at": dependencies.timestamp_now(),
        "default_exam_minutes": exam_minutes,
        "page_count": draft.get("page_count") or 0,
        "questions": bank_questions,
        "used_question_numbers": [],
        "used_question_row_numbers": [],
        "generated_quizzes": [],
    }
    dependencies.save_pdf_question_bank(bank)
    if draft.get("source_kind") == "user-provided-screenshot-ocr":
        try:
            dependencies.cleanup_ocr_staging(draft_id)
        except Exception as exc:
            print(f"[OCR STAGING CLEANUP ERROR] {type(exc).__name__}: {exc}")
    elif draft.get("source_kind") == "user-provided-pdf-ocr":
        try:
            dependencies.cleanup_pdf_ocr_staging(draft_id)
        except Exception as exc:
            print(f"[PDF OCR STAGING CLEANUP ERROR] {type(exc).__name__}: {exc}")
    dependencies.delete_pdf_import_draft(draft_id)

    active_count = len(_pdf_bank_active_questions(bank))
    excluded_count = len(bank_questions) - active_count
    flash(
        f"Saved question bank '{bank_title}' with {active_count} active question(s)"
        + (
            f" and {excluded_count} excluded source question(s)."
            if excluded_count
            else "."
        ),
        "success",
    )
    return redirect(f"/pdf-import/bank/{bank_id}")


def pdf_import_save(dependencies, draft_id):
    try:
        source_draft = dependencies.load_pdf_import_draft(draft_id)
        draft = _pdf_draft_review_view(source_draft, request.args.get("review_as"))
    except Exception as exc:
        print(f"[PDF REVIEW SAVE ERROR] {type(exc).__name__}: {exc}")
        flash("The PDF review session is unavailable or expired.", "error")
        return redirect("/pdf-import")

    if draft.get("document_type") == "glossary":
        return _save_pdf_glossary_draft(dependencies, draft, draft_id)
    return _save_pdf_question_draft(
        dependencies, _pdf_question_retry_view(draft), draft_id, source_draft
    )


def pdf_question_banks_page(_dependencies):
    return redirect("/pdf-import")


def pdf_question_bank_page(dependencies, bank_id):
    try:
        bank = dependencies.load_pdf_question_bank(bank_id)
    except Exception as exc:
        print(f"[PDF QUESTION BANK LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The selected PDF question bank could not be loaded.", "error")
        return redirect("/pdf-import")

    questions = bank.get("questions") or []
    active = _pdf_bank_active_questions(bank)
    excluded = [
        question
        for question in questions
        if isinstance(question, dict) and not question.get("active", True)
    ]
    used_rows, ambiguous_legacy_numbers = pdf_question_bank_used_rows(bank)
    max_number = max(
        [
            source_number
            for question in questions
            if isinstance(question, dict)
            and (source_number := _pdf_bank_source_number(question)) is not None
        ]
        or [1]
    )
    default_count = min(50, len(active)) if active else 1
    return render_template(
        "pdf_import/question-bank.html",
        bank=bank,
        questions=questions,
        active=active,
        excluded=excluded,
        used_rows=used_rows,
        default_count=default_count,
        ambiguous_legacy_numbers=sorted(ambiguous_legacy_numbers),
        max_number=max_number,
    )


def pdf_question_bank_generate(dependencies, bank_id):
    try:
        bank = dependencies.load_pdf_question_bank(bank_id)
        quiz_title = (request.form.get("quiz_title") or "").strip()
        if not quiz_title:
            raise ValueError("Quiz title is required.")
        exam_minutes = dependencies.normalize_exam_minutes(
            request.form.get("exam_minutes")
        )
        mode = (request.form.get("selection_mode") or "random").strip().lower()
        selected = _select_pdf_bank_questions(
            bank,
            mode=mode,
            count=request.form.get("question_count") or 50,
            start_number=request.form.get("start_number") or 1,
            end_number=request.form.get("end_number"),
        )
        quiz_data = [
            _pdf_bank_question_to_quiz(question, number, bank)
            for number, question in enumerate(selected, 1)
        ]
        quiz_id, _ = dependencies.publish_quiz(
            quiz_title,
            quiz_data,
            filename_prefix="pdf_bank",
            exam_minutes=exam_minutes,
        )

        try:
            selected_numbers = [
                source_number for question in selected
                if (source_number := _pdf_bank_source_number(question)) is not None
            ]
            unverified_rows = [
                int(question["number"]) for question in selected
                if question.get("source_number_unverified")
            ]
            row_numbers = [
                row_number for question in selected
                if (row_number := pdf_bank_question_row_number(question)) is not None
            ]
            used_rows, ambiguous_legacy_numbers = pdf_question_bank_used_rows(bank)
            bank["used_question_row_numbers"] = sorted(used_rows | set(row_numbers))
            if ambiguous_legacy_numbers:
                bank["ambiguous_legacy_question_numbers"] = sorted(ambiguous_legacy_numbers)

            # Keep historical source-number fields for provenance only.
            used = pdf_bank_number_set(bank.get("used_question_numbers"))
            used_unverified = pdf_bank_number_set(bank.get("used_unverified_row_numbers"))
            used.update(selected_numbers)
            bank["used_question_numbers"] = sorted(used)
            if unverified_rows:
                used_unverified.update(unverified_rows)
                bank["used_unverified_row_numbers"] = sorted(used_unverified)
            bank.setdefault("generated_quizzes", []).append(
                {
                    "quiz_id": quiz_id,
                    "title": quiz_title,
                    "created_at": dependencies.timestamp_now(),
                    "selection_mode": mode,
                    "question_count": len(selected),
                    "question_numbers": selected_numbers,
                    "question_row_numbers": row_numbers,
                    **({"unverified_row_numbers": unverified_rows} if unverified_rows else {}),
                }
            )
            dependencies.save_pdf_question_bank(bank)
        except Exception as exc:
            print(
                f"[PDF QUIZ ACCOUNTING ERROR] Published quiz {quiz_id}: {type(exc).__name__}: {exc}"
            )
            flash(
                "Quiz created, but source-bank usage tracking could not be updated.",
                "warning",
            )

        flash(
            f"Created '{quiz_title}' with {len(selected)} question(s) from '{bank.get('title')}'. "
            f"The source bank remains intact.",
            "success",
        )
        return redirect(f"/edit_quiz/{quiz_id}")
    except _DuplicateBankChoices as exc:
        flash(str(exc), "error")
        return redirect(f"/pdf-import/bank/{bank_id}")
    except Exception as exc:
        print(f"[PDF QUIZ GENERATION ERROR] {type(exc).__name__}: {exc}")
        flash(
            "Could not generate a quiz from the selected PDF question bank.",
            "error",
        )
        return redirect(f"/pdf-import/bank/{bank_id}")


def pdf_terminology_banks_page(_dependencies):
    return redirect("/pdf-import")


def pdf_terminology_bank_page(dependencies, bank_id):
    try:
        bank = dependencies.load_pdf_terminology_bank(bank_id)
    except Exception as exc:
        print(f"[PDF TERMINOLOGY BANK LOAD ERROR] {type(exc).__name__}: {exc}")
        flash("The selected PDF terminology bank could not be loaded.", "error")
        return redirect("/pdf-import")

    terms = bank.get("terms") or []
    active = _pdf_term_bank_active_terms(bank)
    excluded = [
        term
        for term in terms
        if isinstance(term, dict) and not term.get("active", True)
    ]
    used = {
        int(number)
        for number in (bank.get("used_term_numbers") or [])
        if str(number).isdigit()
    }
    max_number = max(
        [int(term.get("number") or 0) for term in terms if isinstance(term, dict)]
        or [1]
    )
    default_count = min(25, len(active)) if active else 1
    return render_template(
        "pdf_import/terminology-bank.html",
        bank=bank,
        terms=terms,
        active=active,
        excluded=excluded,
        used=used,
        max_number=max_number,
        default_count=default_count,
    )


def pdf_terminology_bank_generate(dependencies, bank_id):
    try:
        bank = dependencies.load_pdf_terminology_bank(bank_id)
        quiz_title = (request.form.get("quiz_title") or "").strip()
        if not quiz_title:
            raise ValueError("Quiz title is required.")
        exam_minutes = dependencies.normalize_exam_minutes(
            request.form.get("exam_minutes")
        )
        mode = (request.form.get("selection_mode") or "random").strip().lower()
        practice_type = (
            request.form.get("practice_type") or "matching"
        ).strip().lower()
        direction = (request.form.get("direction") or "random").strip().lower()

        selected = _select_pdf_term_bank_items(
            bank,
            mode=mode,
            count=request.form.get("term_count") or 25,
            start_number=request.form.get("start_number") or 1,
            end_number=request.form.get("end_number"),
        )
        if practice_type == "multiple_choice":
            mc_direction = (
                direction
                if direction in {"term_to_definition", "definition_to_term"}
                else "definition_to_term"
            )
            runtime, db_questions = _pdf_terms_mc_questions(
                bank, selected, mc_direction
            )
        else:
            runtime, db_questions = _pdf_terms_matching_questions(
                bank, selected, direction
            )

        quiz_id, _ = dependencies.create_quiz_from_runtime(
            quiz_title,
            runtime,
            db_questions,
            filename_prefix="pdf_terms",
            exam_minutes=exam_minutes,
        )

        try:
            selected_numbers = [int(term.get("number") or 0) for term in selected]
            used = {
                int(number)
                for number in (bank.get("used_term_numbers") or [])
                if str(number).isdigit()
            }
            used.update(number for number in selected_numbers if number)
            bank["used_term_numbers"] = sorted(used)
            bank.setdefault("generated_quizzes", []).append(
                {
                    "quiz_id": quiz_id,
                    "title": quiz_title,
                    "created_at": dependencies.timestamp_now(),
                    "practice_type": practice_type,
                    "selection_mode": mode,
                    "direction": direction,
                    "term_count": len(selected),
                    "term_numbers": selected_numbers,
                }
            )
            dependencies.save_pdf_terminology_bank(bank)
        except Exception as exc:
            print(
                f"[PDF TERMINOLOGY ACCOUNTING ERROR] Published quiz {quiz_id}: {type(exc).__name__}: {exc}"
            )
            flash(
                "Practice quiz created, but source-bank usage tracking could not be updated.",
                "warning",
            )

        flash(
            f"Created '{quiz_title}' from {len(selected)} terminology item(s). The source bank remains intact.",
            "success",
        )
        return redirect(f"/edit_quiz/{quiz_id}")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(f"/pdf-import/terms/{bank_id}")
    except Exception as exc:
        print(f"[PDF TERMINOLOGY GENERATION ERROR] {type(exc).__name__}: {exc}")
        flash(
            "Could not generate practice from the selected terminology bank.", "error"
        )
        return redirect(f"/pdf-import/terms/{bank_id}")


# Register the existing URLs against a fixed set of route dependencies so callers do not need imports from the application module.
def create_pdf_import_blueprint(
    dependencies: PDFImportRouteDependencies,
) -> Blueprint:
    """Create the complete Smart PDF workflow Blueprint."""
    blueprint = Blueprint("pdf_import", __name__)
    routes = (
        ("/pdf-import", "pdf_import_page", pdf_import_page, ["GET"]),
        (
            "/pdf-import/bank/<bank_id>/delete",
            "pdf_question_bank_delete",
            pdf_question_bank_delete,
            ["POST"],
        ),
        (
            "/pdf-import/terms/<bank_id>/delete",
            "pdf_terminology_bank_delete",
            pdf_terminology_bank_delete,
            ["POST"],
        ),
        (
            "/pdf-import/analyze",
            "pdf_import_analyze",
            pdf_import_analyze,
            ["POST"],
        ),
        (
            "/pdf-import/ocr/<draft_id>",
            "pdf_import_ocr_offer",
            pdf_import_ocr_offer,
            ["GET"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/start",
            "pdf_import_ocr_start",
            pdf_import_ocr_start,
            ["POST"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/continue",
            "pdf_import_ocr_continue_without",
            pdf_import_ocr_continue_without,
            ["POST"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/process",
            "pdf_import_ocr_processing",
            pdf_import_ocr_processing,
            ["GET"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/process/next",
            "pdf_import_ocr_process_next",
            pdf_import_ocr_process_next,
            ["POST"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/cancel",
            "pdf_import_ocr_cancel",
            pdf_import_ocr_cancel,
            ["POST"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/page/<int:page_number>",
            "pdf_import_ocr_page_preview",
            pdf_import_ocr_page_preview,
            ["GET"],
        ),
        (
            "/pdf-import/ocr/<draft_id>/region/<source_id>",
            "pdf_import_ocr_region_preview",
            pdf_import_ocr_region_preview,
            ["GET"],
        ),
        (
            "/pdf-import/screenshots",
            "pdf_import_screenshots",
            pdf_import_screenshots,
            ["POST"],
        ),
        (
            "/pdf-import/screenshots/process/<draft_id>",
            "pdf_import_screenshot_processing",
            pdf_import_screenshot_processing,
            ["GET"],
        ),
        (
            "/pdf-import/screenshots/process/<draft_id>/next",
            "pdf_import_screenshot_process_next",
            pdf_import_screenshot_process_next,
            ["POST"],
        ),
        (
            "/pdf-import/screenshots/cancel/<draft_id>",
            "pdf_import_screenshot_cancel",
            pdf_import_screenshot_cancel,
            ["POST"],
        ),
        (
            "/pdf-import/screenshots/source/<draft_id>/<source_id>",
            "pdf_import_screenshot_source",
            pdf_import_screenshot_source,
            ["GET"],
        ),
        (
            "/pdf-import/ocr-matching",
            "pdf_import_ocr_matching",
            pdf_import_ocr_matching,
            ["POST"],
        ),
        (
            "/pdf-import/ocr-matching/process/<draft_id>",
            "pdf_import_ocr_matching_processing",
            pdf_import_ocr_matching_processing,
            ["GET"],
        ),
        (
            "/pdf-import/ocr-matching/process/<draft_id>/next",
            "pdf_import_ocr_matching_process_next",
            pdf_import_ocr_matching_process_next,
            ["POST"],
        ),
        (
            "/pdf-import/ocr-matching/cancel/<draft_id>",
            "pdf_import_ocr_matching_cancel",
            pdf_import_ocr_matching_cancel,
            ["POST"],
        ),
        (
            "/pdf-import/review/<draft_id>",
            "pdf_import_review",
            pdf_import_review,
            ["GET"],
        ),
        (
            "/pdf-import/save/<draft_id>",
            "pdf_import_save",
            pdf_import_save,
            ["POST"],
        ),
        (
            "/pdf-import/banks",
            "pdf_question_banks_page",
            pdf_question_banks_page,
            ["GET"],
        ),
        (
            "/pdf-import/bank/<bank_id>",
            "pdf_question_bank_page",
            pdf_question_bank_page,
            ["GET"],
        ),
        (
            "/pdf-import/bank/<bank_id>/generate",
            "pdf_question_bank_generate",
            pdf_question_bank_generate,
            ["POST"],
        ),
        (
            "/pdf-import/terms",
            "pdf_terminology_banks_page",
            pdf_terminology_banks_page,
            ["GET"],
        ),
        (
            "/pdf-import/terms/<bank_id>",
            "pdf_terminology_bank_page",
            pdf_terminology_bank_page,
            ["GET"],
        ),
        (
            "/pdf-import/terms/<bank_id>/generate",
            "pdf_terminology_bank_generate",
            pdf_terminology_bank_generate,
            ["POST"],
        ),
    )
    for rule, endpoint, view_func, methods in routes:
        blueprint.add_url_rule(
            rule,
            endpoint=endpoint,
            view_func=_bind_dependencies(view_func, dependencies),
            methods=methods,
        )
    return blueprint
