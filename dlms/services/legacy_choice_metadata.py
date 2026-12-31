"""Keep redundant historical choice metadata consistent during source edits."""

import json
import re

from .question_identity import is_generated_question


def edited_legacy_metadata(row, before, after):
    """Clear redundant metadata only if it agreed with the pre-edit key."""
    if (row["question_type"] not in (None, "choice") or is_generated_question(row)
            or row["source_question_uid"] or str(row["question_text"] or "").endswith("[Image hotspot]")):
        return {}
    try:
        media = json.loads(row["media_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(media, dict) or set(media) - {"source_number", "composition_sources"}:
        return {}
    letters, text = row["correct_letters"], row["correct_text"]
    if not letters and not text:
        return {}
    for choices in (before, after):
        if (not 1 <= len(choices) <= 26
                or any(not isinstance(c["label"], str) or not re.fullmatch("[A-Z]", c["label"])
                       or not isinstance(c["text"], str) or not c["text"].strip()
                       or c["is_correct"] not in (0, 1) for c in choices)
                or len({c["label"] for c in choices}) != len(choices)):
            return {}
    old = sorted((c["label"], c["text"]) for c in before if c["is_correct"])
    new = sorted((c["label"], c["text"]) for c in after if c["is_correct"])
    if not old or not new or old == new:
        return {}
    # A contradictory pre-existing key is not proof of which legacy value
    # was authoritative. Preserve it for conservative repair/review instead.
    if letters and (not isinstance(letters, str)
                    or sorted(part.strip() for part in letters.split(",")) != [label for label, _ in old]):
        return {}
    if text and text not in [value for _, value in old]:
        return {}
    # The verified edit makes the per-choice flags authoritative; NULL is the
    # representation used by newly authored choices. Never rewrite old evidence.
    return {"correct_letters": None, "correct_text": None}


def clear_edited_legacy_metadata(cur, question_id, row, before, after):
    update = edited_legacy_metadata(row, before, after)
    if update:
        cur.execute("UPDATE questions SET correct_letters=NULL,correct_text=NULL WHERE id=?", (question_id,))
    return update
