"""Legacy plain-text quiz parsing and confidence analysis."""

import os
import re


# Keep legacy numbered formats, but also isolate common unsupported headings
# so those rows cannot disappear into the preceding question's prose.
_TEXT_BLOCK_START = re.compile(
    r"(?=^[ \t]*(?:Question[ \t]*#?[ \t]*\d+|Q[ \t]*#?[ \t]*\d+(?=[\s.):\-]|$)|\d+(?:[ \t]*[.) ]|[:\-][ \t]+)))",
    re.IGNORECASE | re.MULTILINE,
)
_TEXT_QUESTION_NUMBER = re.compile(r"^(?:Question[ \t]*#?[ \t]*(\d+)|(\d+)[ \t]*[.) ])", re.IGNORECASE)
_TEXT_ANSWER = re.compile(r"^(?:correct|suggested)[ \t]+answers?\b", re.IGNORECASE)
_TEXT_OTHER_KEY = re.compile(r"^(?:answer[ \t]+key\b|answers?[ \t]*[:\-])", re.IGNORECASE)
_TEXT_KEY_PAYLOAD = re.compile(r"[ \t]*[:\-][ \t]*([A-Za-z]+|[A-Za-z](?:[ \t]*,[ \t]*[A-Za-z])+)[ \t]*\.?")
_TEXT_CHOICE = re.compile(r"^([A-Za-z])[.)][ \t]+(.+)")
_TEXT_UNSUPPORTED_CHOICE = re.compile(r"^(?:\([A-Za-z]\)[ \t]*|[A-Za-z]:[ \t]*|[A-Za-z][.)]$)")


def is_text_question_structure(line):
    """Do not let optional cleanup erase source question/choice/key evidence."""
    line = line.strip()
    return any(pattern.match(line) for pattern in (
        _TEXT_BLOCK_START, _TEXT_CHOICE, _TEXT_UNSUPPORTED_CHOICE, _TEXT_ANSWER, _TEXT_OTHER_KEY,
    ))


def parse_questions(source, *, parse_log=None, debug_log=None, issues=None, allow_file=True):
    if parse_log is None:
        parse_log = []
    if debug_log is None:
        debug_log = lambda *msg: None

    parse_log.clear()
    debug_log("=== NEW PARSE SESSION STARTED ===")

    # Allow BOTH: file paths OR already-loaded quiz text
    if allow_file and isinstance(source, str) and os.path.isfile(source):
        debug_log("Input detected as FILE path → reading file")
        with open(source, "r", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
    else:
        debug_log("Input detected as RAW TEXT → using directly")
        raw = source

    # Normalize newlines
    text = raw.replace("\r\n", "\n").replace("\r", "\n")

    # Remove UTF-8 BOM if present
    text = text.lstrip("\ufeff")
    debug_log("BOM stripped (if present)")

    # Split into question blocks
    blocks = [block.strip() for block in _TEXT_BLOCK_START.split(text) if block.strip()]

    debug_log("Total detected blocks:", len(blocks))

    questions = []
    fallback_number = 1

    for block_index, block in enumerate(blocks, start=1):
        lines = [l.strip() for l in block.split("\n") if l.strip()]
        qnum_match = _TEXT_QUESTION_NUMBER.match(lines[0])

        source_number = None
        if qnum_match:
            source_number = int(qnum_match.group(1) or qnum_match.group(2))

        # A title or ordinary leading metadata isn't a question to import.
        # A leading unnumbered block with question structure is still checked.
        if (block_index == 1 and len(blocks) > 1 and source_number is None
                and not any(is_text_question_structure(line) or line.endswith("?") for line in lines)):
            debug_log("Skipped: non-question preamble")
            continue

        q_number = source_number if source_number is not None else fallback_number
        block_issues = []

        debug_log(f"\n--- Parsing Question Candidate #{q_number} ---")
        debug_log(lines[0])

        q_lines = []
        raw_choices = []
        correct_letters = []
        choices_started = False
        answer_seen = False
        if source_number is None and _TEXT_BLOCK_START.match(lines[0]):
            block_issues.append("Unsupported question heading. Use a number followed by a period or parenthesis, such as 2.")

        for line in lines:
            # -------- Detect Choices --------
            mchoice = _TEXT_CHOICE.fullmatch(line)
            if mchoice:
                label = mchoice.group(1).upper()
                text_choice = mchoice.group(2).strip()
                debug_log(f"Choice detected: {label} → {text_choice}")
                choices_started = True

                raw_choices.append({
                    "label": label,
                    "text": text_choice
                })
                continue
            if _TEXT_UNSUPPORTED_CHOICE.match(line):
                block_issues.append("Unsupported or empty choice. Use a letter followed by a period or parenthesis, such as A. Option text.")
                continue

            # -------- Detect Correct Answer --------
            marker = _TEXT_ANSWER.match(line)
            if marker or _TEXT_OTHER_KEY.match(line):
                debug_log("Found answer line:", line)
                answer_seen = True
                key = _TEXT_KEY_PAYLOAD.fullmatch(line[marker.end():]) if marker else None
                if not key:
                    block_issues.append("Unrecognized answer declaration. Use Correct Answer: A or Correct Answers: A, B.")
                    continue
                key_text = key.group(1)
                # A single letter is case-insensitive, and separators make
                # multiple labels explicit. Preserve uppercase compact keys
                # (AC), but do not turn a mixed/lowercase word (Bad) into
                # several correct choices just because those labels exist.
                if len(key_text) > 1 and "," not in key_text and not key_text.isupper():
                    block_issues.append("Ambiguous compact answer key. Use uppercase letters such as AC "
                                        "or comma-separated letters such as A, C for multiple answers.")
                    continue
                letters = list(dict.fromkeys(re.findall(r"[A-Z]", key_text.upper())))
                if correct_letters and set(correct_letters) != set(letters):
                    block_issues.append("Conflicting answer keys. Leave one correct key or make all declarations agree.")
                elif not correct_letters:
                    correct_letters = letters
                debug_log("Parsed correct letters:", letters)
                continue

            # -------- Question Text --------
            if not choices_started and not answer_seen:
                q_lines.append(line)

        # ================================
        # VALIDATION
        # ================================
        if not correct_letters:
            debug_log("!! Skipped: NO correct answer found")
            debug_log(block[:200])
            if not answer_seen:
                block_issues.append("No correct answer found. Add a Correct Answer line after the choices.")

        if len(raw_choices) < 2:
            debug_log("!! Skipped: Not enough choices:", raw_choices)
            block_issues.append("Fewer than two choices were recognized. Use lettered choices such as A. and B.")
        choice_labels = {choice["label"] for choice in raw_choices}
        if len(choice_labels) != len(raw_choices):
            block_issues.append("Repeated choice letters. Give each choice a unique letter, and number each question separately.")
        if set(correct_letters) - choice_labels:
            block_issues.append("The answer key names a letter that has no choice. Correct the key or add the missing choice.")

        # Build question text
        question_text = " ".join(q_lines)
        question_text = re.sub(
            r'^(?:Question\s*#?\s*\d+[\).\s-]*|\d+[\).\s-]*)\s*',
            '',
            question_text,
            flags=re.IGNORECASE
        ).strip()
        if not question_text:
            block_issues.append("No question text was recognized.")

        # The legacy list contract is retained. Save routes pass a separate
        # issue collector and refuse to publish any partial result.
        if block_issues:
            unique_issues = list(dict.fromkeys(block_issues))
            if issues is not None:
                issues.append({"block": block_index, "number": source_number, "reasons": unique_issues})
            debug_log("!! Question rejected:", "; ".join(unique_issues))
            continue

        # ================================
        # FINALIZE CHOICES (ADD is_correct)
        # ================================
        choices = []
        for c in raw_choices:
            choices.append({
                "label": c["label"],
                "text": c["text"],
                "is_correct": c["label"] in correct_letters
            })

        debug_log("Final Question Built:", question_text[:150])

        questions.append({
            "number": q_number,
            "question": question_text,
            "choices": choices,
            "correct": correct_letters
        })

        debug_log("✓ Question Accepted\n")
        fallback_number += 1

    debug_log("\n==== PARSE COMPLETE ====")
    debug_log("Total questions parsed:", len(questions))

    return questions


def analyze_confidence(clean_text):
    """
    Heuristic pre-check of the raw text BEFORE parsing.
    Used only for preview so the user can see if their input
    looks parse-friendly.
    """
    blocks = re.split(
        r"(?=^\s*(?:Question\s*#?\s*\d+|\d+\s*[.) ]))",
        clean_text,
        flags=re.IGNORECASE | re.MULTILINE
    )

    details = []
    high = med = low = 0
    idx = 0

    for raw in blocks:
        block = raw.strip()
        if not block:
            continue

        idx += 1
        lines = [l.strip() for l in block.split("\n") if l.strip()]
        txt = " ".join(lines)

        # Basic signals
        # Detect ANY lettered choices A–Z
        has_choice = any(re.match(r"^[A-Za-z][\.\)]\s+", l) for l in lines)

        has_answer_line = any(
            ("correct answer" in l.lower()) or ("suggested answer" in l.lower())
            for l in lines
        )
        num_choices = sum(
            1 for l in lines if re.match(r"^[A-Za-z][\.\)]\s+", l)

        )

        score = 0
        reason = []

        if has_choice:
            score += 1
            reason.append("Found A–Z answer choices")
        else:
            reason.append("No A–Z answer choices found")

        if has_answer_line:
            score += 1
            reason.append("Found 'Correct/Suggested Answer' line")
        else:
            reason.append("No explicit correct-answer line found")

        if num_choices >= 2:

            score += 1
            reason.append(f"{num_choices} choices detected")
        else:
            reason.append(f"{num_choices} choices detected (unusual count)")

        if score == 3:
            conf = "high"
            high += 1
        elif score == 2:
            conf = "medium"
            med += 1
        else:
            conf = "low"
            low += 1

        title = lines[0][:80] if lines else "[empty]"

        details.append({
            "index": idx,
            "title": title,
            "confidence": conf,
            "reason": "; ".join(reason),
        })

    summary = {
        "high": high,
        "medium": med,
        "low": low,
        "total": len(details),
    }
    return summary, details
