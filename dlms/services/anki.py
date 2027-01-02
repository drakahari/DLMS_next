"""Anki row construction, naming, and export helpers."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import html
import json
import os
import random
import re
import tempfile
import unicodedata


_SAVED_COPY_NOTICE = ("Saved quiz copy: answers shown are as saved, not verified as current source answers.")


def _has_unverified_quiz_copy(cur, quiz_id):
    from .quiz_readiness import generated_choice_key_notice

    return bool(generated_choice_key_notice(cur, quiz_id))


def export_quiz_to_apkg(
    deck_name,
    deck_rows,
    *,
    genanki_module,
    random_module=random,
    tempfile_module=tempfile,
    os_module=os,
    html_module=html,
):
    """
    Build an Anki package and return the temporary package path.

    ``genanki_module`` is supplied by the application so its existing import
    and compatibility boundary remains authoritative.
    """
    model = genanki_module.Model(
        1607392319,
        "AutoQuiz Model",
        fields=[
            {"name": "Front"},
            {"name": "Back"},
        ],
        templates=[
            {
                "name": "Card 1",
                "qfmt": "{{Front}}",
                "afmt": "<hr id='answer'>{{Back}}",
            },
        ],
    )

    deck = genanki_module.Deck(
        random_module.randrange(1 << 30, 1 << 31),
        deck_name,
    )

    for row in deck_rows:
        front = html_module.escape(row.get("front") or "")
        back = html_module.escape(row.get("back") or "")

        front = front.replace("\n", "<br>")
        back = back.replace("\n", "<br>")

        note = genanki_module.Note(
            model=model,
            fields=[front, back],
        )

        deck.add_note(note)

    fd, path = tempfile_module.mkstemp(suffix=".apkg")
    os_module.close(fd)

    try:
        genanki_module.Package(deck).write_to_file(path)
    except Exception:
        try:
            os_module.remove(path)
        except FileNotFoundError:
            pass
        raise

    return path


def _remove_temp_anki_package(path, *, os_module=os, print_message=print):
    """Best-effort cleanup for a generated temporary Anki package."""
    try:
        os_module.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print_message(f"[ANKI] Unable to remove temporary export {path}: {exc}")


def matching_anki_text(cur, question):
    """Render saved pairs as a static recall card, never reconstruct a graded round."""
    pairs = cur.execute(
        "SELECT left_text, right_text FROM matching_pairs WHERE question_id = ? "
        "ORDER BY pair_order, id", (question["id"],)
    ).fetchall()
    reverse = question["matching_direction"] == "definition_to_term"
    prompt_key, answer_key = ("right_text", "left_text") if reverse else ("left_text", "right_text")
    front = (question["question_text"] or "").strip()
    if not pairs or any(not (p["left_text"] or "").strip() or not (p["right_text"] or "").strip() for p in pairs):
        return front + "\n\nMatching review (static)", "Matching answers unavailable: saved pairs are incomplete."
    # Random-direction quizzes use the saved left-to-right direction for this static card.
    front += "\n\nMatching review (static): recall the partner for each item.\n"
    front += "\n".join(f"{i}. {p[prompt_key]}" for i, p in enumerate(pairs, 1))
    back = "Matching pairs (as saved)\n" + "\n".join(
        f"{i}. {p[prompt_key]} → {p[answer_key]}" for i, p in enumerate(pairs, 1)
    )
    return front, back


def build_anki_rows_for_quiz(quiz_id, *, get_db):
    """Build standard front/back rows for every question in one DLMS quiz."""
    try:
        quiz_id = int(quiz_id)
    except (TypeError, ValueError):
        return None, []

    conn = get_db()
    cur = conn.cursor()
    cur.execute("BEGIN")  # Match the notice and card answers to one read snapshot.

    quiz = cur.execute(
        """
        SELECT id, title
        FROM quizzes
        WHERE id = ?
        """,
        (quiz_id,)
    ).fetchone()

    if not quiz:
        conn.close()
        return None, []

    questions = cur.execute(
        """
        SELECT id, question_number, question_text, question_type, matching_direction
        FROM questions
        WHERE quiz_id = ?
        ORDER BY question_number, id
        """,
        (quiz_id,)
    ).fetchall()

    saved_copy = _has_unverified_quiz_copy(cur, quiz_id)
    deck_rows = []

    for question in questions:
        if question["question_type"] == "matching":
            front, back = matching_anki_text(cur, question)
            front_parts = [front]
        else:
            choices = cur.execute(
                """
                SELECT label, text, is_correct
                FROM choices
                WHERE question_id = ?
                ORDER BY choice_order, label, id
                """,
                (question["id"],)
            ).fetchall()

            front_parts = [(question["question_text"] or "").strip()]

            if choices:
                front_parts.append("")
                for choice in choices:
                    front_parts.append(
                        f"{choice['label']}. {(choice['text'] or '').strip()}"
                    )

            correct_parts = [
                f"{choice['label']}. {(choice['text'] or '').strip()}"
                for choice in choices
                if choice["is_correct"]
            ]

            back = "Correct Answer (as saved)" if saved_copy else "Correct Answer"
            if correct_parts:
                back += "\n" + "\n".join(correct_parts)

        if saved_copy:
            front_parts.insert(0, _SAVED_COPY_NOTICE + "\n")
            back += "\n\n" + _SAVED_COPY_NOTICE
        deck_rows.append({
            "front": "\n".join(front_parts).strip(),
            "back": back.strip(),
            "question_number": question["question_number"],
            "question_id": question["id"],
            "quiz_id": quiz_id,
            **({"saved_copy": True} if saved_copy else {}),
        })

    conn.close()
    return quiz["title"] or "DLMS Quiz", deck_rows


class MissedPracticeCards(list):
    """Ordinary export rows plus the number of historical misses left out."""

    skipped_misses = 0


def _current_missed_choice(cur, quiz_id, question_id):
    from .question_identity import is_generated_question, valid_question_uid
    from .study_sessions import question_revision

    row = cur.execute("""SELECT q.*, z.title AS quiz_title, z.source_file, z.generation_kind
                         FROM questions q JOIN quizzes z ON z.id=q.quiz_id
                         WHERE q.id=? AND q.quiz_id=?""", (question_id, quiz_id)).fetchone()
    if (row is None or row["question_type"] != "choice" or is_generated_question(row)
            or not valid_question_uid(row["question_uid"])
            or row["question_uid"] != row["canonical_question_uid"] or row["source_question_uid"]
            or not str(row["question_text"] or "").strip()):
        return None
    # Legacy or media-backed questions without a complete text grading key
    # still belong to history, not to the current text-only practice deck.
    try:
        media = json.loads(row["media_json"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(media, dict) or set(media) - {"source_number", "composition_sources"}:
        return None
    if cur.execute("SELECT COUNT(*) FROM questions WHERE question_uid=?",
                   (row["question_uid"],)).fetchone()[0] != 1:
        return None
    choices = cur.execute("""SELECT label, text, is_correct FROM choices WHERE question_id=?
                             ORDER BY choice_order,label,id""", (question_id,)).fetchall()
    if (len(choices) < 2 or len({c[0] for c in choices}) != len(choices)
            or any(not re.fullmatch(r"[A-Z]", str(c[0])) or not str(c[1] or "").strip()
                   or c[2] not in (0, 1) for c in choices)):
        return None
    key = [c[0] for c in choices if c[2]]
    saved_key = str(row["correct_letters"] or "").split(",")
    if not key or (row["correct_letters"] and sorted(key) != sorted(x.strip() for x in saved_key)):
        return None
    return row, choices, question_revision(cur, question_id)


def _recorded_exam_instant(value):
    """Use the server's event time, never an Exam timestamp sent by the browser."""
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is not None:
            return instant.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def build_anki_rows_for_missed(quiz_id=None, min_misses=1, status_filter="all", *, get_db):
    """Build current practice only from recorded misses with unique source proof."""
    try:
        min_misses = max(1, min(int(min_misses or 1), 100))
    except (TypeError, ValueError):
        min_misses = 1
    try:
        selected_quiz = None if quiz_id in (None, "", "all") else int(quiz_id)
    except (TypeError, ValueError):
        selected_quiz = None
    status_filter = str(status_filter or "all").strip().lower()
    # Query within one read transaction so an edit cannot split the proof
    # and card construction across different revisions.
    with closing(get_db()) as conn:
        cur = conn.cursor()
        cur.execute("BEGIN")
        scope = "" if selected_quiz is None else " AND a.quiz_id=?"
        params = () if selected_quiz is None else (selected_quiz,)
        misses = cur.execute("""
            SELECT m.id, m.owner_attempt_id AS attempt_id, m.question_id, m.live_question_id, m.attempt_question_number, a.quiz_id,
                   a.completed_at, COALESCE(m.question_type, 'choice') AS question_type
            FROM missed_questions m JOIN attempts a ON a.id=m.owner_attempt_id
            WHERE a.completed_at IS NOT NULL
            """ + scope + " ORDER BY a.completed_at DESC,a.id DESC,m.id DESC", params).fetchall()
        events = defaultdict(list)
        # Current receipts identify the attempt by its public ID on older
        # schemas. Accept only a unique exact parent match, and key by actual
        # saved owner, never by a second unrelated attempt's public alias.
        old_public_id = "attempt_id" in {r[1] for r in cur.execute("PRAGMA table_info(attempts)")}
        match = ("(CAST(a.id AS TEXT)=CAST(e.attempt_id AS TEXT) OR CAST(a.attempt_id AS TEXT)=CAST(e.attempt_id AS TEXT))"
                 if old_public_id else "a.id=e.attempt_id")
        unique = ("""(SELECT count(*) FROM attempts owner WHERE
                  CAST(owner.id AS TEXT)=CAST(e.attempt_id AS TEXT) OR
                  CAST(owner.attempt_id AS TEXT)=CAST(e.attempt_id AS TEXT)) = 1 AND"""
                  if old_public_id else "")
        for event in cur.execute(f"""
            SELECT a.id AS attempt_id,e.quiz_id,e.question_id,e.was_correct,e.response_json,e.occurred_at
            FROM learning_events e JOIN attempts a ON
                {match} AND a.quiz_id=e.quiz_id
            WHERE {unique} e.event_type='exam_answer' AND a.completed_at IS NOT NULL
                AND a.mode='Exam' AND e.mode='Exam'
            """ + scope, params):
            try:
                proof = json.loads(event["response_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(proof, dict) or type(proof.get("question_number")) is not int:
                continue
            events[(str(event["attempt_id"]), event["quiz_id"], proof["question_number"])].append((event, proof))

        # A duplicate event or miss for an attempt slot isn't a unique answer.
        miss_slots = defaultdict(int)
        for miss in misses:
            miss_slots[(str(miss["attempt_id"]), miss["quiz_id"], miss["attempt_question_number"])] += 1
        current = {}
        groups = {}
        cards = MissedPracticeCards()
        for miss in misses:
            slot = (str(miss["attempt_id"]), miss["quiz_id"], miss["attempt_question_number"])
            matches = events.get(slot, [])
            if len(matches) != 1 or miss_slots[slot] != 1 or miss["question_type"] != "choice":
                cards.skipped_misses += 1
                continue
            event, proof = matches[0]
            qid = event["question_id"]
            identity = (miss["quiz_id"], qid)
            if (event["was_correct"] != 0 or proof.get("question_type") != "choice"
                    or not re.fullmatch(r"[a-f0-9]{64}", str(proof.get("question_revision", "")))
                    or (miss["question_id"] is not None and miss["live_question_id"] != qid)):
                cards.skipped_misses += 1
                continue
            if identity not in current:
                current[identity] = _current_missed_choice(cur, *identity)
            candidate = current[identity]
            if candidate is None:
                cards.skipped_misses += 1
                continue
            row, choices, revision = candidate
            uid = proof.get("question_uid")
            # Older server receipts can prove only an unchanged revision.
            # A revised question requires the stable identity captured at grading.
            if ((uid is not None and uid != row["question_uid"])
                    or (uid is None and proof["question_revision"] != revision)):
                cards.skipped_misses += 1
                continue

            group = groups.setdefault(identity, [0, None, True, False])
            group[0] += 1
            instant = _recorded_exam_instant(event["occurred_at"])
            if uid is None or instant is None:
                group[2] = False
            if uid is None:
                group[3] = True
            if instant is not None and (group[1] is None or instant > group[1]):
                group[1] = instant

        correct_after = {}
        for slot, proofs in events.items():
            if len(proofs) != 1:
                continue
            event, proof = proofs[0]
            identity = (event["quiz_id"], event["question_id"])
            if identity not in groups or event["was_correct"] != 1:
                continue
            row, choices, revision = current[identity]
            if (proof.get("question_type") != "choice" or proof.get("question_revision") != revision
                    or proof.get("question_uid") != row["question_uid"]):
                continue
            # Equal timestamps cannot prove which answer came later.
            instant = _recorded_exam_instant(event["occurred_at"])
            if instant is not None and (identity not in correct_after or instant > correct_after[identity]):
                correct_after[identity] = instant
        for identity, (count, latest_miss, durable_identity, older_match) in groups.items():
            recovered = (durable_identity and identity in correct_after
                         and latest_miss is not None and correct_after[identity] > latest_miss)
            if (count < min_misses or (status_filter == "currently_weak" and recovered)
                    or (status_filter == "recovered" and not recovered)
                    or (status_filter == "repeated" and count < 2)
                    or (status_filter == "once" and count != 1)):
                continue
            row, choices, revision = current[identity]
            front = "\n".join([row["question_text"], "", *[f"{c[0]} — {c[1]}" for c in choices]])
            back = "\n".join(["Correct Answer (current)", *[f"{c[0]} — {c[1]}" for c in choices if c[2]],
                              "", f"Missed in DLMS: {count} " + ("time" if count == 1 else "times"),
                              "DLMS status: " + ("Recovered Later" if recovered else "Recovery not verified")])
            if older_match:
                back += "\nOlder record: exact saved question and answer match; original identity not independently verified."
            cards.append(dict(front=front, back=back, quiz_title=row["quiz_title"] or "DLMS Quiz",
                              quiz_id=identity[0], question_number=row["question_number"], question_id=identity[1],
                              miss_count=count, recovery_status="recovered" if recovered else "currently_weak"))
        cards.sort(key=lambda card: (card["recovery_status"] == "recovered", -card["miss_count"],
                                    card["quiz_title"].casefold(), card["question_number"]))
    return cards


# Reuse the card builder for summary counts so the badge and actual export follow the same filters.
def get_anki_missed_summary(quiz_id=None, *, build_rows_for_missed):
    """Return non-destructive performance counts for the Anki Tools UI."""
    all_cards = build_rows_for_missed(quiz_id, 1, "all")

    return {
        "total": len(all_cards),
        "skipped_misses": getattr(all_cards, "skipped_misses", 0),
        "currently_weak": sum(
            1 for card in all_cards
            if card.get("recovery_status") == "currently_weak"
        ),
        "recovered": sum(
            1 for card in all_cards
            if card.get("recovery_status") == "recovered"
        ),
        "repeated": sum(
            1 for card in all_cards
            if int(card.get("miss_count") or 0) >= 2
        ),
        "once": sum(
            1 for card in all_cards
            if int(card.get("miss_count") or 0) == 1
        ),
    }


def parse_law_flashcards_text(raw_text):
    """Convert a Law Study Rule Flashcards section into front/back pairs."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    flashcard_heading_pattern = re.compile(
        r"(?im)^\s*(?:[-*+]\s*)?(?:\*\*|__)?"
        r"flashcard\s*#?\s*\d+"
        r"(?:\*\*|__)?\s*:?\s*$"
    )
    text = flashcard_heading_pattern.sub("", text)

    label_pattern = re.compile(
        r"(?im)^\s*(?:[-*+]\s*)?(?:\*\*|__)?"
        r"(front|back|question|answer|q|a)"
        r"(?:\*\*|__)?\s*:\s*(.*)$"
    )

    matches = list(label_pattern.finditer(text))
    if not matches:
        return []

    pieces = []

    for idx, match in enumerate(matches):
        label = match.group(1).lower()
        inline_value = (match.group(2) or "").strip()
        block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        continuation = text[match.end():block_end].strip()

        value_parts = []
        if inline_value:
            value_parts.append(inline_value)
        if continuation:
            value_parts.append(continuation)

        value = "\n".join(value_parts).strip()
        normalized = "front" if label in ("front", "question", "q") else "back"
        pieces.append((normalized, value))

    cards = []
    pending_front = None

    for label, value in pieces:
        if label == "front":
            pending_front = value
        elif label == "back" and pending_front:
            if pending_front.strip() and value.strip():
                cards.append({
                    "front": pending_front.strip(),
                    "back": value.strip()
                })
            pending_front = None

    return cards


def get_anki_quiz_choices(*, get_db):
    conn = get_db()
    rows = conn.execute(
        """
        SELECT
            qu.id,
            qu.title,
            COUNT(q.id) AS question_count
        FROM quizzes qu
        LEFT JOIN questions q ON q.quiz_id = qu.id
        GROUP BY qu.id, qu.title
        ORDER BY LOWER(qu.title), qu.id
        """
    ).fetchall()
    try:
        return [
            {
                "id": row["id"],
                "title": row["title"] or f"Quiz {row['id']}",
                "question_count": row["question_count"] or 0,
                **({"saved_copy": True} if _has_unverified_quiz_copy(conn.cursor(), row["id"]) else {}),
            }
            for row in rows
        ]
    finally:
        conn.close()



def get_anki_law_case_choices(*, load_law_registry, load_law_flashcards_for_case):
    registry = load_law_registry()
    cases = registry.get("cases", []) or []
    results = []

    for case in cases:
        case_id = str(case.get("id") or "").strip()
        if not case_id:
            continue

        meta, cards = load_law_flashcards_for_case(case_id)

        results.append({
            "id": case_id,
            "title": (meta or {}).get("title") or case.get("title") or "Untitled Case",
            "course": (meta or {}).get("course") or case.get("course") or "Uncategorized",
            "card_count": len(cards),
        })

    results.sort(
        key=lambda item: (
            str(item["course"]).casefold(),
            str(item["title"]).casefold()
        )
    )

    return results


def get_anki_law_courses(law_cases=None, *, get_law_case_choices):
    law_cases = law_cases if law_cases is not None else get_law_case_choices()
    course_map = {}

    for case in law_cases:
        course = str(case.get("course") or "Uncategorized").strip() or "Uncategorized"
        info = course_map.setdefault(
            course,
            {"course": course, "case_count": 0, "card_count": 0},
        )
        info["case_count"] += 1
        info["card_count"] += int(case.get("card_count") or 0)

    return sorted(
        course_map.values(),
        key=lambda item: item["course"].casefold()
    )


def load_law_flashcards_for_selection(
    case_ids=None,
    course=None,
    *,
    get_law_case_choices,
    load_law_flashcards_for_case,
):
    """Combine Rule Flashcards from selected cases or an entire course."""
    law_cases = get_law_case_choices()

    selected_ids = {
        str(case_id).strip()
        for case_id in (case_ids or [])
        if str(case_id).strip()
    }

    selected_course = str(course or "").strip()

    if selected_course:
        selected_cases = [
            case for case in law_cases
            if str(case.get("course") or "").strip().casefold() == selected_course.casefold()
        ]
    else:
        selected_cases = [
            case for case in law_cases
            if str(case.get("id") or "").strip() in selected_ids
        ]

    deck_rows = []
    loaded_cases = []

    for case in selected_cases:
        meta, cards = load_law_flashcards_for_case(case["id"])
        if not meta:
            continue

        loaded_cases.append(meta)

        for card in cards:
            row = dict(card)
            row["front"] = f"{meta['title']}\n\n{row.get('front', '')}".strip()
            deck_rows.append(row)

    selection_meta = {
        "course": selected_course or None,
        "case_count": len(loaded_cases),
        "case_titles": [case["title"] for case in loaded_cases],
    }

    return selection_meta, deck_rows


def get_anki_custom_sources(
    *,
    get_quiz_choices,
    build_rows_for_quiz,
    build_rows_for_missed,
    get_law_case_choices,
    load_law_flashcards_for_case,
):
    """Return selectable DLMS content for the Custom Anki Deck workspace."""
    quiz_groups = []
    for quiz in get_quiz_choices():
        quiz_title, cards = build_rows_for_quiz(quiz["id"])
        quiz_groups.append({
            "id": quiz["id"],
            "title": quiz_title or quiz["title"],
            "cards": cards,
        })

    missed_cards = build_rows_for_missed(None, 1, "all")

    law_groups = []
    for case in get_law_case_choices():
        meta, cards = load_law_flashcards_for_case(case["id"])
        law_groups.append({
            "id": case["id"],
            "title": (meta or {}).get("title") or case["title"],
            "course": (meta or {}).get("course") or case["course"],
            "cards": cards,
        })

    return {
        "quiz_groups": quiz_groups,
        "missed_cards": missed_cards,
        "skipped_misses": getattr(missed_cards, "skipped_misses", 0),
        "law_groups": law_groups,
    }


def build_custom_anki_rows(
    quiz_tokens=None,
    missed_tokens=None,
    law_tokens=None,
    *,
    get_quiz_choices,
    build_rows_for_quiz,
    build_rows_for_missed,
    get_law_case_choices,
    load_law_flashcards_for_case,
):
    """Assemble selected DLMS content into one deduplicated card list."""
    quiz_tokens = set(quiz_tokens or [])
    missed_tokens = set(missed_tokens or [])
    law_tokens = set(law_tokens or [])

    rows = []

    for quiz in get_quiz_choices():
        quiz_title, cards = build_rows_for_quiz(quiz["id"])
        for card in cards:
            token = f"quiz:{quiz['id']}:{card.get('question_id')}"
            if token not in quiz_tokens:
                continue

            row = dict(card)
            row["front"] = (
                f"{quiz_title}\n\n{row.get('front', '')}"
            ).strip()
            rows.append(row)

    for card in build_rows_for_missed(None, 1, "all"):
        stable_id = card.get("question_id")
        if stable_id is None:
            stable_id = card.get("question_number")

        token = f"missed:{card.get('quiz_id')}:{stable_id}"
        if token not in missed_tokens:
            continue

        row = dict(card)
        row["front"] = (
            f"{card.get('quiz_title', 'DLMS Quiz')}\n\n"
            f"{row.get('front', '')}"
        ).strip()
        rows.append(row)

    for case in get_law_case_choices():
        meta, cards = load_law_flashcards_for_case(case["id"])
        if not meta:
            continue

        for index, card in enumerate(cards, start=1):
            token = f"law:{case['id']}:{index}"
            if token not in law_tokens:
                continue

            row = dict(card)
            row["front"] = (
                f"{meta['course']} · {meta['title']}\n\n"
                f"{row.get('front', '')}"
            ).strip()
            rows.append(row)

    unique_rows = []
    seen = set()

    for row in rows:
        key = (
            str(row.get("front") or "").strip().casefold(),
            str(row.get("back") or "").strip().casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        unique_rows.append(row)

    return unique_rows


def make_safe_anki_download_name(
    name,
    fallback="dlms_anki_deck",
    *,
    secure_filename,
    os_module=os,
):
    cleaned = secure_filename(str(name or "").strip())
    cleaned = os_module.path.splitext(cleaned)[0]
    if not cleaned:
        cleaned = secure_filename(str(fallback or "").strip())
        cleaned = os_module.path.splitext(cleaned)[0]
    if not cleaned:
        cleaned = "dlms_anki_deck"
    return f"{cleaned}.apkg"


def make_safe_anki_deck_name(name, fallback="DLMS Anki Deck"):
    normalized = unicodedata.normalize("NFKC", str(name or ""))
    cleaned = "".join(
        " " if unicodedata.category(character).startswith("C") else character
        for character in normalized
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.replace("::", " - ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-")
    return (cleaned[:120].rstrip() or fallback)


# Build rows from the stored answer data before converting them into Anki’s text representation.
def _tsv_html(value):
    """Keep literal text safe for HTML-enabled Anki imports and physical TSV rows."""
    return html.escape(str(value or "").replace("\t", " ").replace("\r\n", "\n").replace("\r", "\n")).replace("\n", "<br>")


def export_anki_tsv_for_quiz(quiz_id, *, get_db):
    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute("BEGIN")  # Match the notice and card answers to one read snapshot.
        quiz = cur.execute("SELECT title FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
        lines = ["Front\tBack\tTags"]
        if not quiz:
            return lines[0]
        saved_copy = _has_unverified_quiz_copy(cur, quiz_id)
        # A quiz title is one tag, not a second row/field or active HTML.
        tag = html.escape(re.sub(r"\s", "_", quiz["title"] or "autoquiz"))
        questions = cur.execute(
            "SELECT id, question_text, question_type, matching_direction FROM questions "
            "WHERE quiz_id = ? ORDER BY question_number, id", (quiz_id,)
        ).fetchall()
        for question in questions:
            if question["question_type"] == "matching":
                front, back = matching_anki_text(cur, question)
                front, back = _tsv_html(front), _tsv_html(back)
            else:
                choices = cur.execute(
                    "SELECT label, text, is_correct FROM choices WHERE question_id = ? "
                    "ORDER BY choice_order, label, id", (question["id"],)
                ).fetchall()
                if not choices:
                    continue  # Retain the existing choice-less/non-matching TSV exclusion.
                correct = [c for c in choices if c["is_correct"] == 1]
                def render_choice(choice):
                    return f"{_tsv_html(choice['label'])}. {_tsv_html(choice['text'])}"
                front = f"<b>{_tsv_html(question['question_text'])}</b><br><br>" + "<br>".join(map(render_choice, choices))
                label = "Correct answer (as saved):" if saved_copy else "Correct answer:"
                back = f"<b>{label}</b> " + ", ".join(_tsv_html(c["label"]) for c in correct)
                back += "<br><br>" + "<br>".join(map(render_choice, correct))
            if saved_copy:
                front = _SAVED_COPY_NOTICE + "<br><br>" + front
                back += "<br><br>" + _SAVED_COPY_NOTICE
            lines.append(f"{front}\t{back}\t{tag}")
        return "\n".join(lines)
    finally:
        conn.close()
