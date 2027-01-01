"""Persistence helpers for Smart PDF drafts and source banks."""

from datetime import datetime
import json
import os
import re

from dlms.persistence import json_files


def _safe_child(root, relative_path):
    root = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(root, relative_path))
    if candidate != root and not candidate.startswith(root + os.sep):
        raise ValueError("Content pack path escapes its pack directory")
    return candidate


def _timestamp_now():
    return datetime.now().isoformat(timespec="seconds")


def _default_atomic_write_json(path, payload, **kwargs):
    return json_files._atomic_write_json(path, payload, **kwargs)


# Constrain bank IDs before turning them into filenames under the configured storage directory.
def _pdf_bank_safe_id(value):
    value = re.sub(r"[^A-Za-z0-9_-]+", "", str(value or ""))
    return value[:80]


def _pdf_bank_path(
    folder,
    bank_id,
    *,
    safe_id=None,
    safe_child=None,
):
    safe_id = safe_id or _pdf_bank_safe_id
    safe_child = safe_child or _safe_child
    bank_id = safe_id(bank_id)
    if not bank_id:
        raise ValueError("Invalid PDF question-bank id")
    return safe_child(folder, f"{bank_id}.json")


def _save_pdf_question_bank(
    folder,
    bank,
    *,
    safe_id=None,
    path_for_id=None,
    timestamp_now=None,
    atomic_write_json=None,
    os_module=None,
):
    safe_id = safe_id or _pdf_bank_safe_id
    if path_for_id is None:
        path_for_id = lambda bank_id: _pdf_bank_path(folder, bank_id)
    timestamp_now = timestamp_now or _timestamp_now
    atomic_write_json = atomic_write_json or _default_atomic_write_json
    os_module = os_module or os

    bank_id = safe_id(bank.get("id"))
    if not bank_id:
        raise ValueError("Question bank is missing an id")
    os_module.makedirs(folder, exist_ok=True)
    bank["updated_at"] = timestamp_now()
    atomic_write_json(
        path_for_id(bank_id), bank, ensure_ascii=False, expected_type=dict
    )


def _load_pdf_question_bank(
    folder,
    bank_id,
    *,
    path_for_id=None,
    os_module=None,
    json_module=None,
    open_file=None,
):
    if path_for_id is None:
        path_for_id = lambda value: _pdf_bank_path(folder, value)
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open

    path = path_for_id(bank_id)
    if not os_module.path.isfile(path):
        raise FileNotFoundError("PDF question bank not found")
    with open_file(path, "r", encoding="utf-8") as f:
        bank = json_module.load(f) or {}
    if not isinstance(bank.get("questions"), list):
        raise ValueError("PDF question bank is malformed")
    return bank


def pdf_bank_number_set(values):
    return {int(value) for value in (values or []) if str(value).isdigit() and int(value) > 0}


def pdf_bank_question_row_number(question):
    """Use the bank's saved row number, never the document's printed label."""
    value = question.get("number")
    return int(value) if str(value).isdigit() and int(value) > 0 else None


def pdf_question_bank_used_rows(bank):
    """Return exact used rows and any legacy source labels we cannot assign."""
    rows = [row for row in bank.get("questions") or [] if isinstance(row, dict)]
    valid_ids = {pdf_bank_question_row_number(row) for row in rows} - {None}
    if "used_question_row_numbers" in bank:
        return (
            pdf_bank_number_set(bank["used_question_row_numbers"]) & valid_ids,
            pdf_bank_number_set(bank.get("ambiguous_legacy_question_numbers")),
        )

    # Old hybrid banks already tracked unresolved usage by row. Old printed
    # number history is exact only when that label names one stored row.
    unverified_ids = {
        pdf_bank_question_row_number(row) for row in rows if row.get("source_number_unverified")
    }
    used = pdf_bank_number_set(bank.get("used_unverified_row_numbers")) & unverified_ids
    prior_numbers = pdf_bank_number_set(bank.get("used_question_numbers"))
    matches = {}
    for row in rows:
        if row.get("source_number_unverified"):
            continue
        label = row.get("original_number") or row.get("number")
        if str(label).isdigit() and int(label) in prior_numbers:
            matches.setdefault(int(label), []).append(pdf_bank_question_row_number(row))
    ambiguous = set()
    for label in prior_numbers:
        matching_rows = matches.get(label, [])
        if len(matching_rows) == 1 and matching_rows[0] is not None:
            used.add(matching_rows[0])
        else:
            ambiguous.add(label)
    return used, ambiguous


def _list_pdf_question_banks(
    folder,
    *,
    os_module=None,
    json_module=None,
    open_file=None,
    print_message=None,
):
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open
    print_message = print_message or print

    os_module.makedirs(folder, exist_ok=True)
    banks = []
    for name in sorted(os_module.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open_file(os_module.path.join(folder, name), "r", encoding="utf-8") as f:
                bank = json_module.load(f) or {}
            questions = bank.get("questions") or []
            active = [q for q in questions if isinstance(q, dict) and q.get("active", True)]
            used_rows, ambiguous = pdf_question_bank_used_rows(bank)
            banks.append({
                "id": bank.get("id") or os_module.path.splitext(name)[0],
                "title": bank.get("title") or "PDF Question Bank",
                "source_name": bank.get("source_name") or "",
                "question_count": len(questions),
                "active_count": len(active),
                "used_count": len(used_rows),
                **({"ambiguous_legacy_usage": True} if ambiguous else {}),
                "generated_count": len(bank.get("generated_quizzes") or []),
                "created_at": bank.get("created_at") or "",
                "updated_at": bank.get("updated_at") or "",
            })
        except Exception as exc:
            print_message(f"[PDF BANKS] Skipping invalid bank {name!r}: {exc}")
    return banks


# Read recorded quiz IDs only from banks explicitly marked as OCR-sourced.
def _ocr_generated_quiz_ids(
    folder,
    *,
    os_module=None,
    json_module=None,
    open_file=None,
    print_message=None,
):
    """Return quiz ids backed by question banks with explicit OCR provenance."""
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open
    print_message = print_message or print
    ocr_source_kinds = {
        "user-provided-screenshot-ocr",
        "user-provided-pdf-ocr",
    }
    quiz_ids = set()
    if not os_module.path.isdir(folder):
        return quiz_ids
    for name in sorted(os_module.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open_file(
                os_module.path.join(folder, name), "r", encoding="utf-8"
            ) as handle:
                bank = json_module.load(handle) or {}
            if str(bank.get("source_kind") or "").strip() not in ocr_source_kinds:
                continue
            for generated in bank.get("generated_quizzes") or []:
                value = generated.get("quiz_id") if isinstance(generated, dict) else None
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    quiz_ids.add(value)
        except Exception as exc:
            print_message(
                f"[PDF BANKS] Skipping OCR provenance from invalid bank {name!r}: {exc}"
            )
    return quiz_ids


def _delete_pdf_question_bank(
    folder,
    bank_id,
    *,
    load_bank=None,
    path_for_id=None,
    os_module=None,
):
    if load_bank is None:
        load_bank = lambda value: _load_pdf_question_bank(folder, value)
    if path_for_id is None:
        path_for_id = lambda value: _pdf_bank_path(folder, value)
    os_module = os_module or os

    bank = load_bank(bank_id)
    path = path_for_id(bank_id)
    title = str(bank.get("title") or "PDF Question Bank").strip()
    os_module.remove(path)
    return title


def _pdf_term_bank_safe_id(value):
    value = re.sub(r"[^A-Za-z0-9_-]+", "", str(value or ""))
    return value[:80]


def _pdf_term_bank_path(
    folder,
    bank_id,
    *,
    safe_id=None,
    safe_child=None,
):
    safe_id = safe_id or _pdf_term_bank_safe_id
    safe_child = safe_child or _safe_child
    bank_id = safe_id(bank_id)
    if not bank_id:
        raise ValueError("Invalid PDF terminology-bank id")
    return safe_child(folder, f"{bank_id}.json")


def _save_pdf_terminology_bank(
    folder,
    bank,
    *,
    safe_id=None,
    path_for_id=None,
    timestamp_now=None,
    atomic_write_json=None,
    os_module=None,
):
    safe_id = safe_id or _pdf_term_bank_safe_id
    if path_for_id is None:
        path_for_id = lambda bank_id: _pdf_term_bank_path(folder, bank_id)
    timestamp_now = timestamp_now or _timestamp_now
    atomic_write_json = atomic_write_json or _default_atomic_write_json
    os_module = os_module or os

    bank_id = safe_id(bank.get("id"))
    if not bank_id:
        raise ValueError("Terminology bank is missing an id")
    os_module.makedirs(folder, exist_ok=True)
    bank["updated_at"] = timestamp_now()
    atomic_write_json(
        path_for_id(bank_id), bank, ensure_ascii=False, expected_type=dict
    )


def _load_pdf_terminology_bank(
    folder,
    bank_id,
    *,
    path_for_id=None,
    os_module=None,
    json_module=None,
    open_file=None,
):
    if path_for_id is None:
        path_for_id = lambda value: _pdf_term_bank_path(folder, value)
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open

    path = path_for_id(bank_id)
    if not os_module.path.isfile(path):
        raise FileNotFoundError("PDF terminology bank not found")
    with open_file(path, "r", encoding="utf-8") as f:
        bank = json_module.load(f) or {}
    if not isinstance(bank.get("terms"), list):
        raise ValueError("PDF terminology bank is malformed")
    return bank


def _list_pdf_terminology_banks(
    folder,
    *,
    os_module=None,
    json_module=None,
    open_file=None,
    print_message=None,
):
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open
    print_message = print_message or print

    os_module.makedirs(folder, exist_ok=True)
    banks = []
    for name in sorted(os_module.listdir(folder)):
        if not name.endswith(".json"):
            continue
        try:
            with open_file(os_module.path.join(folder, name), "r", encoding="utf-8") as f:
                bank = json_module.load(f) or {}
            terms = bank.get("terms") or []
            active = [t for t in terms if isinstance(t, dict) and t.get("active", True)]
            banks.append({
                "id": bank.get("id") or os_module.path.splitext(name)[0],
                "kind": "terminology",
                "title": bank.get("title") or "PDF Terminology Bank",
                "source_name": bank.get("source_name") or "",
                "term_count": len(terms),
                "active_count": len(active),
                "used_count": len(set(bank.get("used_term_numbers") or [])),
                "generated_count": len(bank.get("generated_quizzes") or []),
                "created_at": bank.get("created_at") or "",
                "updated_at": bank.get("updated_at") or "",
            })
        except Exception as exc:
            print_message(f"[PDF TERMS] Skipping invalid bank {name!r}: {exc}")
    return banks


def _delete_pdf_terminology_bank(
    folder,
    bank_id,
    *,
    load_bank=None,
    path_for_id=None,
    os_module=None,
):
    if load_bank is None:
        load_bank = lambda value: _load_pdf_terminology_bank(folder, value)
    if path_for_id is None:
        path_for_id = lambda value: _pdf_term_bank_path(folder, value)
    os_module = os_module or os

    bank = load_bank(bank_id)
    path = path_for_id(bank_id)
    title = str(bank.get("title") or "PDF Terminology Bank").strip()
    os_module.remove(path)
    return title


def _pdf_import_safe_id(value):
    value = re.sub(r"[^A-Za-z0-9_-]+", "", str(value or ""))
    return value[:80]


def _pdf_import_draft_path(
    folder,
    draft_id,
    *,
    safe_id=None,
    safe_child=None,
):
    safe_id = safe_id or _pdf_import_safe_id
    safe_child = safe_child or _safe_child
    draft_id = safe_id(draft_id)
    if not draft_id:
        raise ValueError("Invalid PDF import draft id")
    return safe_child(folder, f"{draft_id}.json")


def _save_pdf_import_draft(
    folder,
    draft,
    *,
    safe_id=None,
    path_for_id=None,
    os_module=None,
    atomic_write_json=None,
):
    safe_id = safe_id or _pdf_import_safe_id
    if path_for_id is None:
        path_for_id = lambda draft_id: _pdf_import_draft_path(folder, draft_id)
    os_module = os_module or os
    atomic_write_json = atomic_write_json or _default_atomic_write_json

    draft_id = safe_id(draft.get("id"))
    if not draft_id:
        raise ValueError("PDF import draft is missing an id")
    os_module.makedirs(folder, exist_ok=True)
    atomic_write_json(
        path_for_id(draft_id), draft, ensure_ascii=False, expected_type=dict
    )


def _load_pdf_import_draft(
    folder,
    draft_id,
    *,
    path_for_id=None,
    os_module=None,
    json_module=None,
    open_file=None,
):
    if path_for_id is None:
        path_for_id = lambda value: _pdf_import_draft_path(folder, value)
    os_module = os_module or os
    json_module = json_module or json
    open_file = open_file or open

    path = path_for_id(draft_id)
    if not os_module.path.isfile(path):
        raise FileNotFoundError("PDF import draft not found")
    with open_file(path, "r", encoding="utf-8") as f:
        return json_module.load(f) or {}
