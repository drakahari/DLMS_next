"""Smart PDF text extraction and parsing engine."""

import re
import unicodedata
from collections import Counter

from dlms.parsing.question_wording import question_wording_selects_multiple


PDF_IMPORT_MAX_PAGES = 2000
PDF_IMPORT_MAX_EXTRACTED_TEXT_BYTES = 16 * 1024 * 1024
PDF_IMPORT_MAX_PAGE_TEXT_BYTES = 2 * 1024 * 1024
PDF_CORRECT_ANSWER_LINE_MAX_CHARS = 4096
PDF_NO_ANSWER_BANK_MIN_STRUCTURED_RATIO = 0.80
PDF_IMPORT_MAX_RASTER_REGIONS = 10_000
PDF_IMPORT_MAX_RASTER_REGIONS_PER_PAGE = 256

_PDF_CHECK_GLYPH = r"[✅✓✔☑]\ufe0f?"
_PDF_ANSWER_LABEL_LIST = (
    r"[A-Z](?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)[A-Z])*"
)

# Treat A. and A) as explicit option labels only when followed by choice text.
_PDF_CHOICE_LINE = re.compile(r"^([A-Z])[.)]\s+(.+)$", re.ASCII)
_PDF_SHORT_ANSWER_HEADING = re.compile(r"^Answers?\s*:\s*(\S.*)$", re.I | re.ASCII)
_PDF_MALFORMED_SHORT_KEY = re.compile(
    r"^(?:\([A-Z]\)|[A-Z](?:\s*[,./);&]\s*[A-Z]?)+)$", re.I | re.ASCII,
)
_PDF_LABELLED_ANSWER_TEXT = re.compile(r"^(?:\([A-Z]\)|[A-Z][.)])\s+(.+)$", re.I | re.ASCII)
_PDF_COUNT_WORDS = {word: i for i, word in enumerate(
    "one two three four five six seven eight nine ten".split(), 1
)}
_PDF_EXPLICIT_COUNT = re.compile(
    r"(?:^|[?.!:(])\s*(?:choose|select)\s+(?:exactly\s+)?(?P<count>"
    + "|".join(_PDF_COUNT_WORDS) + r"|[0-9]{1,2})\b",
    re.I | re.ASCII,
)
_PDF_COUNT_IS_RANGE_OR_AMOUNT = re.compile(
    r"^\s*(?:[–—/%°$-]|[.,:][0-9]|(?:v|w|a|ma|mv|kw|kg|g|mg|ml|l|ms|hz|khz|mhz|"
    r"volts?|watts?|amperes?|percent|degrees?|kilograms?|grams?|liters?|meters?|seconds?)\b|"
    r"(?:[a-z]+\b\s*){0,4}(?:,\s*)?(?:(?:or|to|through)\s+"
    r"(?:more|less|fewer|[0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)\b|"
    r"as\s+(?:a\s+)?(?:minimum|maximum)\b|at\s+(?:least|most)\b))",
    re.I | re.ASCII,
)
_PDF_CHOICE_COUNT_TAIL = re.compile(
    r"^\s*(?:[.):!?,]|$|(?:"
    r"answers?|responses?|choices?|options?|items?|statements?|values?|tools?|controls?|"
    r"from|of|that|(?:correct|best|available|applicable|appropriate|matching|valid|neutral)"
    r"\s+[a-z]+s?)\b)", re.I | re.ASCII,
)


def pdf_explicit_answer_count(question):
    """Read a clear PDF choice-count instruction, not generic select-all wording."""
    question = str(question or "")
    counts = set()
    for match in _PDF_EXPLICIT_COUNT.finditer(question):
        token = match["count"].lower()
        tail = question[match.end():]
        # "Select 5 V" and "Choose two answers or more" are not quotas.
        if _PDF_COUNT_IS_RANGE_OR_AMOUNT.match(tail):
            continue
        if not _PDF_CHOICE_COUNT_TAIL.match(tail):
            continue
        counts.add(int(token) if token.isdigit() else _PDF_COUNT_WORDS[token])
    if len(counts) == 1:
        count = counts.pop()
        if 1 <= count <= 26:
            return count
    return None
_PDF_SHORT_ANSWER_LINE = re.compile(
    rf"^Answers?\s*:\s*{_PDF_ANSWER_LABEL_LIST}(?:\s*[—–-]\s*.+)?\s*$",
    re.I | re.ASCII,
)


def pdf_choice_text_key(text):
    """Ignore layout whitespace without losing signs, decimals, case or units."""
    return unicodedata.normalize("NFC", " ".join(text.split()))


def pdf_has_duplicate_choices(choices):
    """Compare filled options only. Empty review slots are not answers."""
    keys = [
        pdf_choice_text_key(choice["text"])
        for choice in choices if choice["text"].strip()
    ]
    return len(set(keys)) != len(keys)


class PDFResourceLimitError(ValueError):
    pass


def _format_bytes(value):
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def _pdf_clean_line(line):
    line = str(line or "").replace("\u00ad", "").replace("\u200b", "")
    line = line.replace("\ufeff", "").replace("\u00a0", " ")
    line = re.sub(r"[ \t]+", " ", line).strip()
    return line


def _pdf_is_fill_in_marker(line):
    """Recognize a standalone source declaration for a fill-in question."""
    return bool(
        re.fullmatch(
            r"Fill(?:\s+in)?\s+(?:the\s+)?blank\s*[:.]?",
            _pdf_clean_line(line),
            re.I | re.ASCII,
        )
    )


def _pdf_match_correct_answer_line(line):
    """Parse one explicit, bounded PDF correct-answer heading.

    Returning a record with ``valid`` false still establishes a structural
    boundary. This keeps malformed answer metadata out of the final choice
    without promoting it to correctness evidence.
    """
    line = _pdf_clean_line(line)
    heading = re.match(
        rf"^(?:{_PDF_CHECK_GLYPH}\s*)?Correct\s+Answers?\s*:\s*",
        line,
        re.I | re.ASCII,
    )
    if not heading:
        return None

    payload = re.sub(
        rf"\s*{_PDF_CHECK_GLYPH}\s*$", "", line[heading.end():], flags=re.I
    ).strip()
    malformed_issue = (
        "Correct-answer heading has a malformed or ambiguous answer list; "
        "review required."
    )

    def _invalid_result():
        return {
            "labels": [],
            "declared_answer_text": "",
            "valid": False,
            "issues": [malformed_issue],
        }

    if not payload or len(line) > PDF_CORRECT_ANSWER_LINE_MAX_CHARS:
        return _invalid_result()

    answer = re.fullmatch(
        rf"(?P<labels>{_PDF_ANSWER_LABEL_LIST})"
        r"(?:\s*[—–-]\s*(?P<answer_text>.+))?",
        payload,
        re.I | re.ASCII,
    )
    if not answer:
        return _invalid_result()

    raw_labels = re.findall(
        r"\b[A-Z]\b", answer.group("labels"), re.I | re.ASCII
    )
    if not raw_labels or len(raw_labels) > 26:
        return _invalid_result()

    labels = []
    duplicate_labels = []
    for raw_label in raw_labels:
        label = raw_label.upper()
        if label in labels:
            if label not in duplicate_labels:
                duplicate_labels.append(label)
            continue
        labels.append(label)

    declared_answer_text = (answer.group("answer_text") or "").strip()
    issues = []
    if duplicate_labels:
        issues.append(
            "Correct-answer heading repeats label(s) "
            + ", ".join(duplicate_labels)
            + "; duplicates were removed and review is required."
        )
    # In "B -2" the hyphen could be a minus sign or the separator before 2.
    # Keep the source evidence and mode, but do not assign ambiguous text to a label.
    suffix = payload[answer.end("labels"):].strip()
    attached_sign = re.match(r"[-–](?:\d|\.\d)", suffix)
    if declared_answer_text and (len(labels) != 1 or attached_sign):
        return {
            **_invalid_result(),
            "labels": labels,
            "declared_answer_text": suffix if attached_sign else declared_answer_text,
        }

    return {
        "labels": labels,
        "declared_answer_text": declared_answer_text,
        "valid": True,
        "issues": issues,
    }


def _pdf_page_has_images(page, *, max_depth=4):
    """Inspect direct and form-nested XObjects without decoding image data."""

    visited = set()

    def _resolve(value):
        return value.get_object() if hasattr(value, "get_object") else value

    def _contains_image(value, depth):
        if depth > max_depth:
            return False
        value = _resolve(value)
        identity = id(value)
        if identity in visited:
            return False
        visited.add(identity)
        if not hasattr(value, "get"):
            return False
        if str(value.get("/Subtype")) == "/Image":
            return True
        resources = _resolve(value.get("/Resources") or {})
        xobjects = _resolve(resources.get("/XObject") or {})
        return bool(hasattr(xobjects, "values")) and any(
            _contains_image(item, depth + 1) for item in xobjects.values()
        )

    return _contains_image(page, 0)

def _pdf_extract_pages(
    pdf_path,
    *,
    max_pages=PDF_IMPORT_MAX_PAGES,
    max_extracted_text_bytes=PDF_IMPORT_MAX_EXTRACTED_TEXT_BYTES,
    max_page_text_bytes=PDF_IMPORT_MAX_PAGE_TEXT_BYTES,
    resource_limit_error=PDFResourceLimitError,
    format_bytes=_format_bytes,
    clean_line=_pdf_clean_line,
):
    """Extract selectable PDF text within explicit page and text work limits."""
    try:
        from pypdf import PdfReader
    except Exception as exc:
        raise RuntimeError(
            "PDF & Image Import requires the 'pypdf' package. Install project requirements and rebuild the binary."
        ) from exc

    try:
        reader = PdfReader(pdf_path)
    except Exception as exc:
        raise ValueError("PDF is malformed or cannot be read.") from exc
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are not supported. Remove encryption and try again.")
    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise ValueError("PDF page structure is malformed or cannot be read.") from exc
    if page_count > max_pages:
        raise resource_limit_error(f"PDF exceeds the {max_pages:,}-page limit.")

    pages = []
    total_text_bytes = 0
    total_styled_text_bytes = 0
    total_raster_regions = 0
    for page_number, page in enumerate(reader.pages, 1):
        fragments = []
        raster_regions = []
        page_styled_text_bytes = 0
        try:
            page_width = float(page.mediabox.width)
            page_height = float(page.mediabox.height)
            page_rotation = int(page.get("/Rotate") or 0) % 360
        except Exception:
            page_width = 0.0
            page_height = 0.0
            page_rotation = 0
        try:
            resources = page.get("/Resources") or {}
            resources = (
                resources.get_object()
                if hasattr(resources, "get_object")
                else resources
            )
            xobjects = resources.get("/XObject") or {}
            xobjects = (
                xobjects.get_object()
                if hasattr(xobjects, "get_object")
                else xobjects
            )
        except Exception:
            xobjects = {}

        def _visitor_text(fragment_text, cm, tm, font_dict, font_size):
            nonlocal page_styled_text_bytes, total_styled_text_bytes
            cleaned = clean_line(str(fragment_text or "").replace("\\n", " "))
            if not cleaned:
                return
            fragment_bytes = len(cleaned.encode("utf-8"))
            page_styled_text_bytes += fragment_bytes
            total_styled_text_bytes += fragment_bytes
            if page_styled_text_bytes > max_page_text_bytes:
                raise resource_limit_error(
                    f"PDF page {page_number} exceeds the {format_bytes(max_page_text_bytes)} extracted-text limit."
                )
            if total_styled_text_bytes > max_extracted_text_bytes:
                raise resource_limit_error(
                    f"PDF exceeds the {format_bytes(max_extracted_text_bytes)} extracted-text limit."
                )
            font_name = str((font_dict or {}).get("/BaseFont") or "")
            fragments.append({
                "text": cleaned,
                "x": float(tm[4]) if tm and len(tm) > 4 else 0.0,
                "y": float(tm[5]) if tm and len(tm) > 5 else 0.0,
                "font": font_name,
                "bold": bool(re.search(r"(?:bold|black|heavy|demi|semibold)", font_name, re.I)),
            })

        def _visitor_operand_before(operator, operands, cm, _tm):
            nonlocal total_raster_regions
            if operator != b"Do" or not operands or not hasattr(xobjects, "get"):
                return
            if (
                len(raster_regions) >= PDF_IMPORT_MAX_RASTER_REGIONS_PER_PAGE
                or total_raster_regions >= PDF_IMPORT_MAX_RASTER_REGIONS
            ):
                return
            try:
                image = xobjects.get(operands[0])
                image = image.get_object() if hasattr(image, "get_object") else image
                if not hasattr(image, "get") or str(image.get("/Subtype")) != "/Image":
                    return
                a, b, c, d, e, f = (float(value) for value in cm)
                xs = (e, a + e, c + e, a + c + e)
                ys = (f, b + f, d + f, b + d + f)
                left = max(0.0, min(xs))
                bottom = max(0.0, min(ys))
                right = min(page_width, max(xs))
                top = min(page_height, max(ys))
                if right <= left or top <= bottom:
                    return
                region = {
                    "left": round(left, 3),
                    "bottom": round(bottom, 3),
                    "right": round(right, 3),
                    "top": round(top, 3),
                    "pixel_width": int(image.get("/Width") or 0),
                    "pixel_height": int(image.get("/Height") or 0),
                }
                if region not in raster_regions:
                    raster_regions.append(region)
                    total_raster_regions += 1
            except Exception:
                return

        try:
            text = page.extract_text(
                visitor_operand_before=_visitor_operand_before,
                visitor_text=_visitor_text,
            ) or ""
        except resource_limit_error:
            raise
        except Exception:
            # Style metadata is optional. Retry plain extraction only when the
            # visitor interface itself is incompatible with an otherwise valid PDF.
            total_raster_regions -= len(raster_regions)
            fragments = []
            raster_regions = []
            total_styled_text_bytes -= page_styled_text_bytes
            page_styled_text_bytes = 0
            try:
                text = page.extract_text() or ""
            except Exception as exc:
                raise ValueError(f"PDF page {page_number} could not be parsed.") from exc

        page_text_bytes = len(text.encode("utf-8"))
        if page_text_bytes > max_page_text_bytes:
            raise resource_limit_error(
                f"PDF page {page_number} exceeds the {format_bytes(max_page_text_bytes)} extracted-text limit."
            )
        total_text_bytes += page_text_bytes
        if total_text_bytes > max_extracted_text_bytes:
            raise resource_limit_error(
                f"PDF exceeds the {format_bytes(max_extracted_text_bytes)} extracted-text limit."
            )

        lines = [clean_line(line) for line in text.splitlines()]
        page_record = {
            "page": page_number,
            "lines": [line for line in lines if line],
        }
        if page_width > 0 and page_height > 0:
            page_record.update({
                "page_width": round(page_width, 3),
                "page_height": round(page_height, 3),
                "page_rotation": page_rotation,
            })
        # This is only a preflight signal.  Inspect the page resource dictionary
        # without decoding images so normal selectable-text extraction stays
        # lightweight and the OCR offer can distinguish obvious blank pages.
        try:
            page_record["has_images"] = _pdf_page_has_images(page)
        except Exception:
            page_record["has_images"] = False
        try:
            styled_lines = []
            for fragment in fragments:
                if styled_lines and abs(float(styled_lines[-1]["y"]) - float(fragment["y"])) <= 1.25:
                    styled_lines[-1]["fragments"].append(fragment)
                else:
                    styled_lines.append({"y": fragment["y"], "fragments": [fragment]})
            normalized_styled = []
            for styled in styled_lines:
                parts = sorted(styled["fragments"], key=lambda item: float(item.get("x") or 0.0))
                text_parts = [str(item.get("text") or "").strip() for item in parts if str(item.get("text") or "").strip()]
                line_text = clean_line(" ".join(text_parts))
                if line_text:
                    normalized_styled.append({"text": line_text, "y": styled["y"], "fragments": parts})
            if normalized_styled:
                page_record["styled_lines"] = normalized_styled
        except Exception:
            page_record.pop("styled_lines", None)
        if raster_regions:
            page_record["raster_regions"] = raster_regions
        pages.append(page_record)
    return pages

def _pdf_question_answer_markers(lines):
    """Find answer declarations without mistaking ordinary 'Answer:' prose for a key."""
    markers = []
    possible_first_markers = []
    option_texts = set()
    expected = ord("A")
    in_feedback = False
    for index, line in enumerate(lines):
        explicit = _pdf_match_correct_answer_line(line)
        if re.match(r"^Why The Other Options Are Incorrect", line, re.I):
            in_feedback = True
        # Shorthand requires a bounded label list and a preceding A/B choice run.
        # Requiring the run protects instructional prose and non-question sources.
        shorthand = _PDF_SHORT_ANSWER_LINE.fullmatch(line) if expected >= ord("C") else None
        if shorthand and not markers:
            # An apparent key inside an option is really content if the very next
            # structural line still extends the ordered choice run.
            for later in lines[index + 1:]:
                if _PDF_SHORT_ANSWER_LINE.fullmatch(later) or _pdf_match_correct_answer_line(later):
                    break
                following_choice = _PDF_CHOICE_LINE.match(later)
                if following_choice:
                    if ord(following_choice.group(1)) == expected:
                        shorthand = None
                    break
        if explicit is not None or shorthand:
            # Answer text can come before the labelled declaration. Keep it
            # only when no intervening labelled choice made it option prose.
            markers.extend(possible_first_markers)
            possible_first_markers.clear()
            markers.append((index, explicit if explicit is not None
                            else _pdf_match_correct_answer_line(f"Correct {line}")))
        elif not in_feedback and (markers or expected >= ord("C")):
            secondary = _PDF_SHORT_ANSWER_HEADING.fullmatch(line)
            if secondary:
                payload = secondary.group(1)
                labelled = _PDF_LABELLED_ANSWER_TEXT.fullmatch(payload)
                candidate_text = labelled[1] if labelled else payload
                if (_PDF_MALFORMED_SHORT_KEY.fullmatch(payload)
                        or pdf_choice_text_key(candidate_text.strip('"“”')) in option_texts):
                    record = (index, _pdf_match_correct_answer_line(f"Correct {line}"))
                    if markers:
                        markers.append(record)
                    else:
                        possible_first_markers.append(record)
        if not markers:
            choice = _PDF_CHOICE_LINE.match(line)
            if choice:
                possible_first_markers.clear()
                option_texts.add(pdf_choice_text_key(choice[2]))
                if ord(choice.group(1)) == expected:
                    expected += 1
    return markers


def _pdf_suppress_repeated_margins(pages):
    """
    Suppress likely repeated headers/footers/watermarks before semantic parsing.

    We intentionally do not delete arbitrary repeated body text. A line must either:
    - repeat in page margins on at least half the pages, or
    - repeat on at least half the pages and look watermark-like (short brand text,
      not question/choice/answer content).
    """
    if len(pages) < 2:
        return pages, []

    occurrences = {}
    margin_occurrences = {}
    locations = {}

    def _is_structural(line):
        return bool(
            re.match(
                r"^(?:question\s*#?\s*\d+|[A-Z][.)]\s+|why\s+the\s+other\s+options)",
                line,
                re.I,
            )
            or _pdf_match_correct_answer_line(line) is not None
            or _PDF_SHORT_ANSWER_LINE.fullmatch(line) is not None
            or _PDF_SHORT_ANSWER_HEADING.fullmatch(line) is not None
            or _PDF_TERMINAL_KEY_HEADING.fullmatch(line) is not None
            or _PDF_TERMINAL_KEY_ROW.fullmatch(line) is not None
        )

    for page in pages:
        lines = page["lines"]
        margin_indexes = set(range(min(3, len(lines))))
        margin_indexes.update(range(max(0, len(lines) - 3), len(lines)))

        seen_on_page = set()
        seen_margin_on_page = set()
        for idx, line in enumerate(lines):
            if not line or _is_structural(line):
                continue
            norm = re.sub(r"\s+", " ", line).strip().casefold()
            if not norm:
                continue
            if norm not in seen_on_page:
                occurrences[norm] = occurrences.get(norm, 0) + 1
                locations.setdefault(norm, set()).add(page["page"])
                seen_on_page.add(norm)
            if idx in margin_indexes and norm not in seen_margin_on_page:
                margin_occurrences[norm] = margin_occurrences.get(norm, 0) + 1
                seen_margin_on_page.add(norm)

    threshold = max(2, (len(pages) + 1) // 2)
    repeated = set()

    for norm, count in occurrences.items():
        if count < threshold or len(locations.get(norm, ())) < threshold:
            continue

        # Strong case: repeated in page margins.
        if margin_occurrences.get(norm, 0) >= threshold:
            repeated.add(norm)
            continue

        # Watermark-like repeated brand text anywhere on the page.
        # Keep this conservative: short, no sentence punctuation, and not study prose.
        if (
            len(norm) <= 48
            and not re.search(r"[?.!,:;]", norm)
            and len(norm.split()) <= 5
            and not re.search(
                r"\b(?:question|answer|correct|incorrect|tester|application|security|penetration|which|following)\b",
                norm,
                re.I,
            )
        ):
            repeated.add(norm)

    removed = sorted({
        line
        for page in pages
        for line in page["lines"]
        if re.sub(r"\s+", " ", line).strip().casefold() in repeated
    })

    cleaned = []
    for page in pages:
        item = {
            "page": page["page"],
            "lines": [
                line for line in page["lines"]
                if re.sub(r"\s+", " ", line).strip().casefold() not in repeated
            ],
            "has_images": bool(page.get("has_images")),
        }
        if isinstance(page.get("styled_lines"), list):
            item["styled_lines"] = [
                line for line in page["styled_lines"]
                if re.sub(r"\s+", " ", str(line.get("text") or "")).strip().casefold() not in repeated
            ]
        for metadata_key in (
            "page_width",
            "page_height",
            "page_rotation",
            "raster_regions",
        ):
            if metadata_key in page:
                item[metadata_key] = page[metadata_key]
        cleaned.append(item)
    return cleaned, removed

def _pdf_lines_to_stream(pages):
    records = []
    for page in pages:
        for line in page["lines"]:
            records.append({"page": page["page"], "text": line})
    return records

def _pdf_join_wrapped(lines):
    """Join wrapped PDF lines while preserving structural markers."""
    if not lines:
        return ""
    out = ""
    structural = re.compile(
        r"^(?:Question\s*#?\s*\d+|[A-Z][.)]\s+|Why The Other Options Are Incorrect)",
        re.I,
    )
    for raw in lines:
        line = _pdf_clean_line(raw)
        if not line:
            continue
        if not out:
            out = line
            continue
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line
        elif structural.match(line) or _pdf_match_correct_answer_line(line) is not None:
            out += "\n" + line
        else:
            out += " " + line
    return out.strip()

def _pdf_parse_question_chunk(number, records):
    lines = [r["text"] for r in records if r.get("text")]
    pages = sorted({int(r["page"]) for r in records if r.get("page")})
    if not lines:
        return None

    markers = _pdf_question_answer_markers(lines)
    answer_idx, answer_match = markers[0] if markers else (None, None)
    # Even a valid first key cannot settle an additional contradictory or malformed declaration.
    # Withhold all guessed selections and require a person to choose and confirm the key.
    repeated_answer_marker = len(markers) > 1

    choice_scan_end = answer_idx if answer_idx is not None else len(lines)
    choice_starts = []
    for i in range(choice_scan_end):
        m = _PDF_CHOICE_LINE.match(lines[i])
        if m:
            choice_starts.append((i, m.group(1).upper(), m.group(2).strip()))

    # Keep a contiguous A/B/C... option run. Explanatory A./B. lines occur after the answer marker.
    choices = []
    run = []
    if choice_starts:
        run = [choice_starts[0]]
        for item in choice_starts[1:]:
            prev_label = run[-1][1]
            if ord(item[1]) == ord(prev_label) + 1:
                run.append(item)
            elif len(run) < 2:
                run = [item]
            else:
                break
        if len(run) >= 2:
            for pos, (line_idx, label, first_text) in enumerate(run):
                end = run[pos + 1][0] if pos + 1 < len(run) else choice_scan_end
                extra = lines[line_idx + 1:end]
                text = _pdf_join_wrapped([first_text] + extra)
                choices.append({"label": label, "text": text})

    first_choice_index = run[0][0] if choices else choice_scan_end
    stem_lines = lines[:first_choice_index]
    question_text = _pdf_join_wrapped(stem_lines)
    is_fill_in = any(_pdf_is_fill_in_marker(line) for line in stem_lines)

    parsed_correct_answers = (
        list(answer_match.get("labels") or [])
        if answer_match and answer_match.get("valid") and not repeated_answer_marker
        else []
    )
    correct_label = (
        parsed_correct_answers[0] if len(parsed_correct_answers) == 1 else ""
    )
    declared_answer_text = (
        str(answer_match.get("declared_answer_text") or "")
        if answer_match
        else ""
    )

    # Some PDFs wrap the printed "Correct Answer: X — answer text" across lines.
    # Reconstruct that wrapped answer text before we decide where the explanation begins.
    answer_continuation_count = 0
    if answer_idx is not None and declared_answer_text and correct_label:
        selected_choice_text = next(
            (c["text"] for c in choices if c.get("label") == correct_label),
            "",
        )

        selected_norm = pdf_choice_text_key(selected_choice_text)
        declared_norm = pdf_choice_text_key(declared_answer_text)

        if selected_norm and declared_norm and selected_norm.startswith(declared_norm):
            candidate = declared_answer_text
            for next_line in lines[answer_idx + 1:]:
                if re.match(r"^Why The Other Options Are Incorrect", next_line, re.I):
                    break
                candidate_next = _pdf_join_wrapped([candidate, next_line])
                candidate_norm = pdf_choice_text_key(candidate_next)

                # Consume only lines that continue to be a prefix of the already-detected
                # correct choice. This prevents explanation prose from being swallowed.
                if candidate_norm and selected_norm.startswith(candidate_norm):
                    candidate = candidate_next
                    answer_continuation_count += 1
                    if candidate_norm == selected_norm:
                        break
                else:
                    break

            declared_answer_text = candidate

    explanation = ""
    feedback = {}
    if answer_idx is not None:
        conflicting_indices = {index for index, _ in markers[1:]}
        after = [
            line for index, line in enumerate(lines)
            if index >= answer_idx + 1 + answer_continuation_count
            and index not in conflicting_indices
        ]
        why_idx = next(
            (i for i, line in enumerate(after) if re.match(r"^Why The Other Options Are Incorrect", line, re.I)),
            None,
        )
        explanation_lines = after if why_idx is None else after[:why_idx]
        explanation = _pdf_join_wrapped(explanation_lines)
        feedback_lines = [] if why_idx is None else after[why_idx + 1:]
        current = None
        buffer = []
        for line in feedback_lines:
            # PDF extraction sometimes collapses "C. A true..." into "C.A true..."
            # or "/etc" examples into "A./etc...". Allow missing spaces after
            # both dotted and parenthesized labels only in the feedback section.
            m = re.match(r"^([A-Z])[.)]\s*(.+)$", line)
            if m:
                if current:
                    feedback[current] = _pdf_join_wrapped(buffer)
                current = m.group(1).upper()
                buffer = [m.group(2)]
            elif current:
                buffer.append(line)
        if current:
            feedback[current] = _pdf_join_wrapped(buffer)

    issues = list(answer_match.get("issues") or []) if answer_match else []
    if repeated_answer_marker:
        # Keep bounded source evidence visible in the review warning, not in teaching feedback.
        shown = "; ".join(lines[index][:160] for index, _ in markers[:4])
        if len(markers) > 4:
            shown += f"; plus {len(markers) - 4} more"
        issues.append(
            f"Multiple correct-answer declarations were found ({shown}). "
            "Resolve them against the source and confirm the complete correct-answer set."
        )
    ambiguous_key = repeated_answer_marker or bool(answer_match and not answer_match["valid"])
    if ambiguous_key and not repeated_answer_marker:
        issues.append(f"Check the answer declaration against the source: {lines[answer_idx][:160]}")
    status = "complete"
    labels = {c["label"] for c in choices}
    invalid_correct_answers = [
        label for label in parsed_correct_answers if label not in labels
    ]
    correct_answers = (
        parsed_correct_answers if parsed_correct_answers and not invalid_correct_answers else []
    )
    explicit_count = pdf_explicit_answer_count(question_text)
    multiple_wording = (
        explicit_count > 1 if explicit_count is not None
        else question_wording_selects_multiple(question_text)
    )
    # Contradictory declarations can still establish that multiple answers were intended.
    multiple_labels = any(len(marker["labels"]) > 1 for _, marker in markers)
    answer_mode = "multiple" if multiple_wording or multiple_labels else "single"
    if explicit_count is not None:
        answer_mode = "multiple" if explicit_count > 1 else "single"
    if multiple_wording or explicit_count is not None:
        answer_mode_evidence = "explicit_instruction"
    elif len(parsed_correct_answers) > 1:
        answer_mode_evidence = "explicit_answer_key"
    elif len(parsed_correct_answers) == 1:
        answer_mode_evidence = "explicit_answer_key"
    else:
        answer_mode_evidence = "unknown"
    if is_fill_in:
        correct_answers = []
    correct_label = correct_answers[0] if len(correct_answers) == 1 else ""
    if not question_text:
        issues.append("Question text was not detected.")
    if len(choices) < 2:
        issues.append("Fewer than two answer choices were detected.")
    if answer_match is None:
        issues.append(_PDF_MISSING_ANSWER_MARKER)
    elif invalid_correct_answers:
        ambiguous_key = True
        issues.append(
            "Correct answer label(s) "
            + ", ".join(invalid_correct_answers)
            + " do not match the detected choices; review required."
        )
    elif not correct_answers and not repeated_answer_marker:
        if not any("malformed or ambiguous" in issue for issue in issues):
            issues.append("A usable correct-answer list was not detected.")
    if is_fill_in:
        issues.append(
            "Fill-in questions are not supported by the current choice-question "
            "model; convert this record to a choice question or exclude it."
        )
    if declared_answer_text and correct_label in labels:
        selected = next((c["text"] for c in choices if c["label"] == correct_label), "")
        if pdf_choice_text_key(selected) != pdf_choice_text_key(declared_answer_text):
            ambiguous_key = True
            issues.append(
                f"Correct-answer text does not match choice {correct_label}. "
                "Check the source, then select and confirm the correct answer."
            )
    if explicit_count is not None and correct_answers and len(correct_answers) != explicit_count:
        ambiguous_key = True
        issues.append(
            f"The question asks for exactly {explicit_count} correct answer(s), but "
            f"the printed key has {len(correct_answers)} ({lines[answer_idx][:160]}). "
            "Check the source and confirm the complete key."
        )
    elif multiple_wording and len(correct_answers) == 1:
        ambiguous_key = True
        issues.append(
            f"The question requests multiple answers but lists only one ({lines[answer_idx][:160]}). "
            "Verify the answer mode and confirm the complete correct-answer set."
        )
    option_labels = [label for _, label, _ in choice_starts]
    if len(option_labels) > 26 or (
        option_labels and option_labels != [chr(ord("A") + i) for i in range(len(option_labels))]
    ):
        ambiguous_key = True
        seen_labels = ", ".join(option_labels[:26])
        issues.append(
            f"Answer-choice labels are not a clear A/B/C sequence ({seen_labels}). "
            "Check the source and repair the choices before assigning a key."
        )
    if pdf_has_duplicate_choices(choices):
        ambiguous_key = True
        issues.append("Duplicate answer choices detected. Repair or exclude this question.")
    if ambiguous_key:
        correct_label = ""
        correct_answers = []
        answer_mode_evidence = "explicit_instruction" if multiple_wording or explicit_count is not None else "unknown"

    embedded_cue = re.search(
        r"""(?ix)
        \b(
            refer\s+to\s+(?:the\s+)?(?:exhibit|image|figure|diagram|screenshot|output|result)
          | review\s+(?:the\s+)?(?:exhibit|image|figure|diagram|screenshot|output|result)
          | shown\s+below
          | displayed\s+below
          | based\s+on\s+(?:the\s+)?(?:output|result|scan|report|exhibit)
          | see\s+(?:the\s+)?following\s+(?:code|command|snippet|payload|output|result|diagram|image|figure|screenshot)
          | given\s+(?:the\s+)?following\s+(?:code|command|snippet|payload|output|result|diagram|image|figure|screenshot)
          | following\s+(?:code\s+snippet|code|command|payload|output|result|diagram|image|figure|screenshot|vulnerability)
          | analyze\s+(?:the\s+)?(?:following\s+)?(?:code|command|payload|output|result|diagram|image|figure|screenshot)
        )\b
        """,
        question_text,
    )

    # Evidence that the referenced material actually survived text extraction.
    # Do not treat a mere word such as "Nmap" as proof that its output table is present.
    embedded_material_present = re.search(
        r"""(?ix)
        <\?xml
        | <!DOCTYPE
        | </?\s*script\b
        | </?\s*[a-z][a-z0-9:_-]*\b[^>]*>
        | \b(?:powershell|cmd|bash|sh|python)\b[^\n]{0,40}[>$#]
        | \b[a-z]:\\[^\s]+
        | \\\\[a-z0-9_.-]+
        | \b(?:tcp|udp)/\d+\b
        | \b\d{1,5}/(?:tcp|udp)\b
        | \b(?:open|filtered|closed)\s+(?:ssh|smtp|http|https|nfs|rpcbind|ftp|telnet)\b
        | \bSELECT\b.+\bFROM\b
        | \bcurl\b\s+\S+
        | \bnmap\b\s+-\S+
        | \bfindstr\b\s+/
        | \bpsexec(?:\.exe)?\b
        | \bsc\s+config\b
        | \bfor\s+\w+\s+in\s+
        | \bif\s+.+:
        """,
        question_text,
    )

    # Some scanner/result blocks are plain prose rather than code. If the cue is followed
    # by several distinct data-looking clauses before the actual question, treat that as
    # preserved embedded material (for example cloud scanner findings).
    if embedded_cue and not embedded_material_present:
        cue_tail = question_text[embedded_cue.end():]
        before_question = re.split(
            r"\bWhich\s+of\s+the\s+following\b|\bWhat\s+should\b|\bBased\s+on\b",
            cue_tail,
            maxsplit=1,
            flags=re.I,
        )[0]
        data_tokens = re.findall(
            r"\b(?:vulnerability|port\s+\d+|publicly\s+accessible|server-side|cross-site|storage|ssh|http|metadata|severity|issue\s+\d+)\b",
            before_question,
            re.I,
        )
        if len(data_tokens) >= 3 and len(before_question.split()) >= 12:
            embedded_material_present = True

    if embedded_cue and not embedded_material_present:
        issues.append("Prompt references embedded/code/visual content that may not be present in extracted text.")

    if issues:
        status = "review" if question_text and len(choices) >= 2 else "incomplete"
    if is_fill_in:
        status = "incomplete"

    result = {
        "number": int(number),
        "question": question_text,
        "choices": choices,
        "correct": correct_label,
        "correct_answers": correct_answers,
        "answer_mode": answer_mode,
        "answer_mode_evidence": answer_mode_evidence,
        "declared_answer_text": declared_answer_text,
        "explanation": explanation,
        "choice_feedback": feedback,
        "pages": pages,
        "status": status,
        "issues": issues,
        "keep": True,
    }
    if ambiguous_key:
        result["correctness_confirmation_required"] = True
        result["correctness_confirmed"] = False
    if is_fill_in:
        result["source_question_type"] = "fill_in"
    return result


def _pdf_glossary_term_like(text):
    text = _pdf_clean_line(text)
    if not text or len(text) < 2 or len(text) > 120:
        return False
    if re.search(r"[.!?;:]$", text):
        return False
    if re.match(r"^(?:question|correct answer|why the other options|chapter|page)\b", text, re.I):
        return False
    words = text.split()
    if len(words) > 14:
        return False

    significant = [re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9)]+$", "", w) for w in words]
    significant = [w for w in significant if w]
    if not significant:
        return False

    titleish = 0
    for word in significant:
        raw = word.strip("()")
        if not raw:
            continue
        if raw.isupper() or raw[:1].isupper() or re.fullmatch(r"[A-Z][A-Za-z0-9+/#.-]*", raw):
            titleish += 1
    return titleish >= max(1, int(len(significant) * 0.65))

def _pdf_glossary_definition_like(text):
    text = _pdf_clean_line(text)
    if not text or len(text) < 18:
        return False
    words = text.split()
    if len(words) < 4:
        return False
    return bool(
        re.search(r"[.!?]$", text)
        or re.match(r"^(?:\(\d+\)\s*)?(?:A|An|The|Any|Evidence|Process|Method|Technique|System|Tool|Software|Hardware)\b", text)
        or re.search(r"\b(?:is|are|refers to|used to|means|describes|consists of|provides|allows|supports)\b", text, re.I)
    )

_PDF_GLOSSARY_EDITORIAL_LABELS = {
    "glossary", "terms", "definitions", "index", "example", "examples",
    "for example", "note", "notes", "important note", "warning", "tip",
    "definition", "term", "further reading", "see also", "key takeaway",
}
_PDF_GLOSSARY_BOUNDARY_ISSUE = (
    "Check where the term ends and the definition begins. "
    "Correct the split if needed, then confirm it or exclude the row."
)


_PDF_GLOSSARY_ADVISORY_ISSUE = (
    "A note or further-reading line follows this term. Remove it from the "
    "definition if unrelated, then confirm the row or exclude it."
)


def _pdf_glossary_contains_advisory(lines):
    """Distinguish an attached editorial note from a normal example."""
    for text in lines:
        label, colon, _ = _pdf_clean_line(text).partition(":")
        if colon and label.strip().casefold() in {"important note", "further reading"}:
            return True
    return False


def _pdf_glossary_editorial_line(text):
    """Leave known editorial labels with the surrounding prose."""
    label, colon, _ = _pdf_clean_line(text).partition(":")
    return bool(colon and label.strip().casefold() in _PDF_GLOSSARY_EDITORIAL_LABELS)


def _pdf_explicit_glossary_line(line):
    """Recognize a labelled entry, not an arbitrary colon inside prose."""
    entry = re.fullmatch(r"([^:]+):\s+(.+)", _pdf_clean_line(line))
    if not entry:
        return None
    term, definition = (part.strip() for part in entry.groups())
    if not _pdf_glossary_term_like(term):
        return None
    # Headings, admonitions and prose continuations aren't glossary labels.
    if term.casefold() in _PDF_GLOSSARY_EDITORIAL_LABELS:
        return None
    connectors = {"a", "an", "and", "as", "at", "for", "in", "of", "on", "or", "the", "to", "with"}
    for pos, word in enumerate(term.split()):
        first = next((char for char in word if char.isalnum()), "")
        if not first or (first.islower() and (pos == 0 or word not in connectors)):
            return None
    return term, definition


def _pdf_glossary_competing_colon(definition):
    """A second short, title-like label can be part of the actual term."""
    alternate = _pdf_explicit_glossary_line(definition)
    if not alternate:
        return False
    prefix = alternate[0]
    return (
        len(prefix.split()) <= 4
        and not re.match(r"^(?:a|an|the|this|these|those|any)\s", prefix, re.I)
    )


def _pdf_split_glossary_line(line):
    """
    Split a same-line 'Term Definition...' record conservatively.
    Candidate term prefixes must look heading-like and the remaining text must
    look like substantive definition prose.
    """
    line = _pdf_clean_line(line)
    words = line.split()
    if len(words) < 6:
        return None

    # Try short prefixes first so "Admissible Evidence Evidence that..." becomes
    # "Admissible Evidence" + "Evidence that..." rather than swallowing prose.
    max_prefix = min(12, len(words) - 4)
    for cut in range(1, max_prefix + 1):
        term = " ".join(words[:cut]).strip()
        definition = " ".join(words[cut:]).strip()
        if not _pdf_glossary_term_like(term):
            continue
        if not _pdf_glossary_definition_like(definition):
            continue

        # Avoid splitting multi-word terms after their first title-cased word.
        # A plausible definition normally starts with prose (A/An/The/This/etc.),
        # a numbered sense marker, or a repetition of the term's final word such
        # as "Admissible Evidence Evidence that...".
        first_token = definition.split()[0]
        first = first_token.strip("()")
        last_term = term.split()[-1].strip("()")
        prose_starters = {
            "a", "an", "the", "this", "these", "those", "it", "they", "any",
            "one", "two", "evidence", "information", "data", "software", "hardware",
            "process", "method", "technique", "system", "tool", "practice", "capability",
        }
        numbered = bool(re.fullmatch(r"\(?\d+[.)]?\)?", first_token))
        repeated_last_word = bool(first and last_term and first.casefold() == last_term.casefold())
        if not numbered and first.casefold() not in prose_starters and not repeated_last_word:
            if first[:1].isupper():
                continue
        return term, definition
    return None


def _pdf_glossary_prose_start(text):
    """Do not propose a guessed split for an ordinary definition sentence."""
    return bool(re.match(
        r"^(?:A|An|The|Any)\s+[a-z]|"
        r"^(?:Evidence|Process|Method|Technique|System|Tool|Software|Hardware)\s+"
        r"(?:that|which|used|designed|intended|provides|allows|supports)\b",
        text,
    ))


def _pdf_styled_glossary_header(text):
    """Return True for common glossary running headers and A-Z section dividers."""
    text = _pdf_clean_line(text)
    return bool(
        re.fullmatch(r"(?:\d+\s+Glossary|Glossary\s+\d+)", text, re.I)
        or re.fullmatch(r"[A-Z]", text)
    )


def _pdf_style_glossary_line(line):
    """Return (term, first_definition_text) for a bold-term/regular-definition line."""
    if not isinstance(line, dict):
        return None
    text = _pdf_clean_line(line.get("text"))
    if not text or _pdf_styled_glossary_header(text):
        return None
    fragments = line.get("fragments") or []
    if not isinstance(fragments, list) or len(fragments) < 2:
        return None

    term_parts, definition_parts = [], []
    saw_regular = False
    for frag in fragments:
        frag_text = _pdf_clean_line(frag.get("text"))
        if not frag_text:
            continue
        if not saw_regular and bool(frag.get("bold")):
            term_parts.append(frag_text)
            continue
        saw_regular = True
        definition_parts.append(frag_text)

    term = _pdf_clean_line(" ".join(term_parts))
    definition = _pdf_clean_line(" ".join(definition_parts))
    if not term or not definition or len(term) > 180:
        return None
    return term, definition


def _pdf_parse_glossary_styled(pages):
    """
    Use PDF font/style information when a source reliably distinguishes bold
    glossary terms from regular definition prose. Returns None if the style
    signal is too weak, leaving the existing heuristic parser as fallback.
    """
    styled_stream = []
    styled_pages = 0
    for page in pages:
        styled_lines = page.get("styled_lines")
        if not isinstance(styled_lines, list) or not styled_lines:
            continue
        styled_pages += 1
        for line in styled_lines:
            if isinstance(line, dict):
                styled_stream.append({
                    "page": int(page.get("page") or 0),
                    "line": line,
                    "text": _pdf_clean_line(line.get("text")),
                })
    if not styled_stream or not styled_pages:
        return None

    starts = []
    styled_count = 0
    for idx, rec in enumerate(styled_stream):
        parsed = _pdf_style_glossary_line(rec["line"])
        boundary_confirmation = False
        explicit = _pdf_explicit_glossary_line(rec["text"])
        if parsed:
            styled_count += 1
            # A colon that meets the bold boundary is a delimiter; colons
            # entirely within bold terms or definition prose are content.
            if explicit and explicit[0] == parsed[0].rstrip(": "):
                parsed = explicit
        elif explicit:
            # A colon alone is weaker evidence where other rows use bold labels.
            parsed = explicit
            boundary_confirmation = True
        elif not _pdf_glossary_editorial_line(rec["text"]) and not _pdf_glossary_prose_start(rec["text"]):
            # Keep an identifiable regular-font guess out of the preceding
            # bold record; it can only become active after a human checks it.
            parsed = _pdf_split_glossary_line(rec["text"])
            boundary_confirmation = bool(parsed)
        if parsed:
            starts.append((idx, parsed[0], parsed[1], rec["page"], boundary_confirmation))
    if styled_count < 4:
        return None

    terms = []
    for pos, (start_idx, term, first_definition, start_page, boundary_confirmation) in enumerate(starts):
        end_idx = starts[pos + 1][0] if pos + 1 < len(starts) else len(styled_stream)
        definition_lines = [first_definition]
        pages_used = {start_page}
        for rec in styled_stream[start_idx + 1:end_idx]:
            text = rec["text"]
            if not text or _pdf_styled_glossary_header(text):
                continue
            definition_lines.append(text)
            pages_used.add(rec["page"])
        definition = _pdf_join_wrapped(definition_lines).strip()
        issues = [_PDF_GLOSSARY_BOUNDARY_ISSUE] if boundary_confirmation else []
        if _pdf_glossary_contains_advisory(definition_lines[1:]):
            issues.append(_PDF_GLOSSARY_ADVISORY_ISSUE)
            boundary_confirmation = True
        status = "review" if boundary_confirmation else "complete"
        if not definition:
            status = "incomplete"
            issues.append("No definition text was confidently associated with this term.")
        terms.append({
            "number": len(terms) + 1,
            "term": term,
            "definition": definition,
            "pages": sorted(p for p in pages_used if p),
            "status": status,
            "issues": issues,
            **({"boundary_confirmation_required": True} if boundary_confirmation else {}),
        })

    complete = sum(1 for item in terms if item["status"] == "complete")
    # Validate the same bold family as before; additional candidate regular
    # rows do not make otherwise reliable styled boundaries disappear.
    styled_complete = sum(
        bool(item["definition"]) for item, start in zip(terms, starts) if not start[-1]
    )
    if styled_complete / styled_count < 0.90:
        return None
    return {
        "terms": terms,
        "summary": {
            "detected": len(terms),
            "complete": complete,
            "review": sum(1 for item in terms if item["status"] == "review"),
            "incomplete": sum(1 for item in terms if item["status"] == "incomplete"),
        },
        "parser_mode": "style-aware",
    }


def _pdf_parse_glossary(
    pages,
    *,
    parse_glossary_styled=None,
    lines_to_stream=None,
    split_glossary_line=None,
    glossary_term_like=None,
    glossary_definition_like=None,
    join_wrapped=None,
):
    """
    Deterministic glossary/terminology parser.

    Supported patterns:
    - standalone heading followed by definition prose
    - term and definition beginning on the same extracted line
    - definition paragraph immediately preceding a standalone term (flagged REVIEW)

    It intentionally keeps uncertain records editable instead of inventing content.
    """
    parse_glossary_styled = parse_glossary_styled or _pdf_parse_glossary_styled
    lines_to_stream = lines_to_stream or _pdf_lines_to_stream
    split_glossary_line = split_glossary_line or _pdf_split_glossary_line
    glossary_term_like = glossary_term_like or _pdf_glossary_term_like
    glossary_definition_like = glossary_definition_like or _pdf_glossary_definition_like
    join_wrapped = join_wrapped or _pdf_join_wrapped

    styled_result = parse_glossary_styled(pages)
    if isinstance(styled_result, dict) and styled_result.get("terms"):
        return styled_result

    stream = lines_to_stream(pages)
    if not stream:
        return {"terms": [], "summary": {"detected": 0, "complete": 0, "review": 0, "incomplete": 0}}

    events = []
    for idx, rec in enumerate(stream):
        text = rec["text"]
        if _pdf_glossary_editorial_line(text):
            continue
        explicit = _pdf_explicit_glossary_line(text)
        split = explicit or split_glossary_line(text)

        if split and (explicit or not _pdf_glossary_prose_start(text)):
            events.append({
                "index": idx,
                "page": rec["page"],
                "kind": "inline",
                "term": split[0],
                "inline_definition": split[1],
                "boundary_confirmation_required": (
                    explicit is None or _pdf_glossary_competing_colon(split[1])
                ),
            })
        elif glossary_term_like(text) and not glossary_definition_like(text):
            events.append({
                "index": idx,
                "page": rec["page"],
                "kind": "standalone",
                "term": text,
                "inline_definition": "",
            })

    # Detect the less-common PDF reading order where a definition paragraph is
    # emitted immediately before its standalone bold term. Claim that tail for
    # the later term so it is not also swallowed by the previous entry.
    reverse_claims = {}
    claimed_indices = set()
    for epos, event in enumerate(events):
        if event["kind"] != "standalone":
            continue
        idx = event["index"]
        next_idx = events[epos + 1]["index"] if epos + 1 < len(events) else len(stream)
        forward = [r for r in stream[idx + 1:next_idx] if r.get("text")]
        if forward:
            continue
        prev_event_idx = events[epos - 1]["index"] if epos > 0 else -1
        j = idx - 1
        tail_indices = []
        while j > prev_event_idx and len(tail_indices) < 6:
            text = str(stream[j].get("text") or "").strip()
            if not text:
                j -= 1
                continue
            tail_indices.append(j)
            prev_j = j - 1
            if prev_j <= prev_event_idx:
                break
            prev_text = str(stream[prev_j].get("text") or "").strip()
            # A sentence-ending line before the collected tail is a reasonable
            # paragraph boundary in selectable-text glossary PDFs.
            if re.search(r"[.!?]$", prev_text):
                break
            j -= 1
        tail_indices = sorted(tail_indices)
        tail_text = join_wrapped([stream[i]["text"] for i in tail_indices]).strip()
        if glossary_definition_like(tail_text):
            reverse_claims[idx] = tail_indices
            claimed_indices.update(tail_indices)

    terms = []
    for epos, event in enumerate(events):
        idx = event["index"]
        next_idx = events[epos + 1]["index"] if epos + 1 < len(events) else len(stream)
        between = [
            r for i, r in enumerate(stream[idx + 1:next_idx], start=idx + 1)
            if r.get("text") and i not in claimed_indices
        ]

        definition_lines = []
        boundary_confirmation = bool(event.get("boundary_confirmation_required"))
        issues = [_PDF_GLOSSARY_BOUNDARY_ISSUE] if boundary_confirmation else []
        pages_used = {int(event["page"])}

        if event["inline_definition"]:
            definition_lines.append(event["inline_definition"])
            definition_lines.extend(r["text"] for r in between)
            pages_used.update(int(r["page"]) for r in between)
        elif between:
            definition_lines.extend(r["text"] for r in between)
            pages_used.update(int(r["page"]) for r in between)

        definition = join_wrapped(definition_lines).strip()

        # If a standalone term has no following definition, inspect the unclaimed
        # prose immediately before it. This handles PDF reading order where the
        # definition is emitted before the bold glossary heading.
        if not definition and event["kind"] == "standalone" and idx in reverse_claims:
            tail = [stream[i] for i in reverse_claims[idx]]
            definition = join_wrapped([r["text"] for r in tail]).strip()
            pages_used.update(int(r["page"]) for r in tail)
            issues.append("Definition appeared before the term in PDF reading order; review recommended.")

        if _pdf_glossary_contains_advisory(record["text"] for record in between):
            issues.append(_PDF_GLOSSARY_ADVISORY_ISSUE)
            boundary_confirmation = True
        if not definition:
            issues.append("No definition text was confidently associated with this term.")

        status = "complete" if definition and not issues else ("review" if definition else "incomplete")
        terms.append({
            "number": len(terms) + 1,
            "term": event["term"],
            "definition": definition,
            "pages": sorted(pages_used),
            "status": status,
            "issues": issues,
            **({"boundary_confirmation_required": True} if boundary_confirmation else {}),
        })

    # Remove obvious false-positive headings and duplicate term records.
    cleaned = []
    seen = set()
    for item in terms:
        term = str(item.get("term") or "").strip()
        definition = str(item.get("definition") or "").strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        if term.casefold() in {"glossary", "terms", "definitions", "index"}:
            continue
        # A useful glossary record needs either a definition or a reviewable term.
        if len(term) < 2:
            continue
        seen.add(key)
        cleaned.append(item)

    for n, item in enumerate(cleaned, 1):
        item["number"] = n

    summary = {
        "detected": len(cleaned),
        "complete": sum(1 for t in cleaned if t["status"] == "complete"),
        "review": sum(1 for t in cleaned if t["status"] == "review"),
        "incomplete": sum(1 for t in cleaned if t["status"] == "incomplete"),
    }
    return {"terms": cleaned, "summary": summary}

def _pdf_question_start_match(text):
    """Recognize conservative question-start formats used by common PDF banks."""
    text = _pdf_clean_line(text)
    m = re.match(r"^Question\s*#?\s*(\d{1,6})\s*$", text, re.I)
    if m:
        return {"number": int(m.group(1)), "inline_stem": "", "kind": "heading"}

    # This metadata-bearing form is only a candidate here. It is promoted to a
    # boundary after the complete document proves that the family repeats with
    # monotonically increasing global/topic-local numbering.
    m = re.fullmatch(
        r"Question\s*#\s*(\d{1,6})\s+Topic\s+(\d{1,6})\s*"
        r"(?:[\u00b7\u2022]|[-\u2013\u2014])\s*Q\s*(\d{1,6})",
        text,
        re.I | re.ASCII,
    )
    if m:
        return {
            "number": int(m.group(1)),
            "inline_stem": "",
            "kind": "extended_heading",
            "topic": int(m.group(2)),
            "local_number": int(m.group(3)),
        }

    # Numbered stems are accepted only after structural validation in
    # _pdf_parse_question_bank(). Keeping this matcher narrow avoids treating
    # arbitrary numbered prose or glossary lists as question starts.
    m = re.match(r"^(\d{1,6})\s*[.)]\s+(.+)$", text)
    if m:
        stem = _pdf_clean_line(m.group(2))
        if stem:
            return {"number": int(m.group(1)), "inline_stem": stem, "kind": "numbered"}
    return None


def _pdf_filter_trusted_extended_starts(candidates):
    """Admit extended headings only when their complete family is trustworthy."""
    extended = [item for item in candidates if item[1].get("kind") == "extended_heading"]
    trusted = len(extended) >= 2
    for (_, previous), (_, current) in zip(extended, extended[1:]):
        global_increases = current["number"] > previous["number"]
        topic_increases = current["topic"] >= previous["topic"]
        local_valid = (
            current["local_number"] > previous["local_number"]
            if current["topic"] == previous["topic"]
            else True
        )
        if not (global_increases and topic_increases and local_valid):
            trusted = False
            break
    if trusted:
        return candidates
    return [item for item in candidates if item[1].get("kind") != "extended_heading"]


def _pdf_question_chunk_structure(records):
    """Return evidence that a candidate chunk really looks like MCQ content."""
    lines = [_pdf_clean_line(r.get("text")) for r in records if _pdf_clean_line(r.get("text"))]
    labels = []
    for line in lines:
        m = _PDF_CHOICE_LINE.match(line)
        if m:
            labels.append(m.group(1).upper())
    contiguous = 0
    if labels:
        run = 1
        contiguous = 1
        for prev, current in zip(labels, labels[1:]):
            if ord(current) == ord(prev) + 1:
                run += 1
                contiguous = max(contiguous, run)
            else:
                run = 1
    answer_marker = bool(_pdf_question_answer_markers(lines))
    fill_in_marker = any(_pdf_is_fill_in_marker(line) for line in lines)
    return {
        "choice_run": contiguous,
        "first_choice_label": labels[0] if labels else None,
        "answer_marker": answer_marker,
        "fill_in_marker": fill_in_marker,
    }


def _pdf_validated_question_starts(
    stream, question_start_match, question_chunk_structure, has_terminal_key=False
):
    """Return boundaries that satisfy their format-specific structural rules."""
    raw_starts = []
    for idx, record in enumerate(stream):
        match = question_start_match(record.get("text"))
        if match:
            raw_starts.append((idx, match))
    raw_starts = _pdf_filter_trusted_extended_starts(raw_starts)

    # Numbered prompts without keys need substantially stronger evidence than prose
    # numbering: an entire sequential run of actual questions with A/B/C choices.
    keyless_numbered = len(raw_starts) >= 2 and all(
        match.get("kind") == "numbered" and match["inline_stem"].endswith("?")
        and (pos == 0 or match["number"] == raw_starts[pos - 1][1]["number"] + 1)
        for pos, (_, match) in enumerate(raw_starts)
    )
    if keyless_numbered:
        for pos, (start_idx, _match) in enumerate(raw_starts):
            end_idx = raw_starts[pos + 1][0] if pos + 1 < len(raw_starts) else len(stream)
            evidence = question_chunk_structure(stream[start_idx + 1:end_idx])
            if evidence.get("first_choice_label") != "A" or evidence["choice_run"] < 3:
                keyless_numbered = False
                break

    starts = []
    for pos, (start_idx, match) in enumerate(raw_starts):
        end_idx = raw_starts[pos + 1][0] if pos + 1 < len(raw_starts) else len(stream)
        if match.get("kind") == "numbered":
            if starts and starts[-1][1].get("kind") in {
                "heading",
                "extended_heading",
            }:
                prior_structure = question_chunk_structure(
                    stream[starts[-1][0] + 1:start_idx]
                )
                if not prior_structure["answer_marker"]:
                    continue
            evidence = question_chunk_structure(stream[start_idx + 1:end_idx])
            # A missing row in a recognized terminal key must not hide an
            # otherwise clear A/B question. The key is still joined by number.
            terminal_evidence = (
                has_terminal_key
                and (match["inline_stem"].endswith("?")
                     or pdf_explicit_answer_count(match["inline_stem"]) is not None
                     or ("?" in match["inline_stem"]
                         and question_wording_selects_multiple(match["inline_stem"])))
                and evidence.get("first_choice_label") == "A"
            )
            if evidence["choice_run"] < 2 or not (
                evidence["answer_marker"] or keyless_numbered or terminal_evidence
            ):
                continue
        starts.append((start_idx, match))
    return starts


def _pdf_no_answer_question_bank_evidence(
    stream, starts, question_chunk_structure
):
    """Measure a bounded, high-confidence no-key question-bank signature."""
    headings = [
        item
        for item in starts
        if item[1].get("kind") in {"heading", "extended_heading", "numbered"}
    ]
    sequential = len(headings) >= 2 and all(
        current[1]["number"] == previous[1]["number"] + 1
        for previous, current in zip(headings, headings[1:])
    )
    if not sequential or len(headings) != len(starts):
        return {"qualified": False, "structured_ratio": 0.0}

    structured = 0
    for pos, (start_idx, _match) in enumerate(headings):
        end_idx = headings[pos + 1][0] if pos + 1 < len(headings) else len(stream)
        evidence = question_chunk_structure(stream[start_idx + 1:end_idx])
        if evidence["choice_run"] >= 2 or evidence.get("fill_in_marker"):
            structured += 1
    ratio = structured / len(headings)
    return {
        "qualified": ratio >= PDF_NO_ANSWER_BANK_MIN_STRUCTURED_RATIO,
        "structured_ratio": ratio,
    }


_PDF_TERMINAL_KEY_HEADING = re.compile(r"^Answer Key\s*:?$", re.I | re.ASCII)
_PDF_TERMINAL_KEY_ROW = re.compile(
    r"^(?P<number>[0-9]{1,6})(?:\s*[.):]\s*|\s+)"
    r"(?P<labels>[A-Z](?:(?:\s*[,/&;]\s*|\s+(?:(?:and|or)\s+)?)[A-Z])*)$",
    re.I | re.ASCII,
)
# Recognize a numeric value only inside a complete, explicitly headed terminal
# key. This keeps unsupported printed labels out of question and choice text
# without accepting them as answers or broadening general PDF row detection.
_PDF_TERMINAL_NUMERIC_KEY_ROW = re.compile(
    r"^(?P<number>[0-9]{1,6})[ ]*[.):][ ]*[0-9]{1,6}$",
    re.ASCII,
)
_PDF_MISSING_ANSWER_MARKER = "A correct-answer marker was not detected."


def _pdf_split_terminal_answer_key(stream):
    """Detach a standalone key followed exclusively by recognized or numeric rows."""
    # A key may repeat its exact heading on continuation pages. Walk backward
    # through that final run only, so a heading elsewhere is still ordinary text.
    heading_index = None
    rows_since_heading = 0
    for i in range(len(stream) - 1, -1, -1):
        text = stream[i]["text"]
        if _PDF_TERMINAL_KEY_ROW.fullmatch(text) or _PDF_TERMINAL_NUMERIC_KEY_ROW.fullmatch(text):
            rows_since_heading += 1
        elif rows_since_heading and _PDF_TERMINAL_KEY_HEADING.fullmatch(text):
            heading_index = i
            rows_since_heading = 0
        else:
            break
    if not heading_index:
        return stream, {}, []
    prefix = stream[:heading_index]
    if not any(_pdf_question_start_match(row["text"]) for row in prefix):
        return stream, {}, []
    if _pdf_question_chunk_structure(prefix)["choice_run"] < 2:
        return stream, {}, []
    keys = {}
    for row in stream[heading_index + 1:]:
        if _PDF_TERMINAL_KEY_HEADING.fullmatch(row["text"]):
            continue
        match = _PDF_TERMINAL_KEY_ROW.fullmatch(row["text"])
        if match:
            parsed = _pdf_match_correct_answer_line("Correct Answer: " + match["labels"])
        else:
            match = _PDF_TERMINAL_NUMERIC_KEY_ROW.fullmatch(row["text"])
            parsed = {"labels": [], "valid": False, "issues": [], "numeric_label": True}
        keys.setdefault(int(match["number"]), []).append((row, parsed))
    return prefix, keys, stream[heading_index:]


def _pdf_apply_terminal_answer(q, key_rows, unique_number):
    """Use a unique, agreeing source key; otherwise preserve it for review."""
    if not key_rows:
        return
    inline = q["correct_answers"]
    issues = q["issues"]
    source_snippets = "; ".join(row["text"][:120] for row, _ in key_rows[:4])
    declared = key_rows[0][1]
    labels = declared["labels"]
    choice_labels = {choice["label"] for choice in q["choices"]}
    reason = ""
    explicit_count = pdf_explicit_answer_count(q["question"])
    if not unique_number or len(key_rows) != 1:
        reason = "The terminal Answer Key has an ambiguous source question number"
    elif declared.get("numeric_label"):
        reason = "The terminal Answer Key uses an unsupported numeric answer label"
    elif not declared["valid"] or declared["issues"] or not set(labels) <= choice_labels:
        reason = "The terminal Answer Key has an ambiguous or unavailable answer label"
    elif inline and set(inline) != set(labels):
        reason = f"The inline answer ({', '.join(inline)}) and terminal Answer Key disagree"
    elif q.get("correctness_confirmation_required"):
        reason = "The terminal Answer Key does not resolve the inline or choice ambiguity"
    elif explicit_count is not None and len(labels) != explicit_count:
        reason = f"The question asks for exactly {explicit_count} correct answer(s), but the terminal key differs"
    elif q["answer_mode"] == "multiple" and len(labels) == 1:
        reason = "The question requests multiple answers but the terminal Answer Key lists one"
    elif q.get("source_question_type") == "fill_in":
        return
    if reason:
        issues.append(f"{reason} ({source_snippets}). Check the source and confirm the complete key.")
        q.update(correct="", correct_answers=[], correctness_confirmation_required=True,
                 correctness_confirmed=False)
        if q["status"] == "complete":
            q["status"] = "review"
    elif not inline and _PDF_MISSING_ANSWER_MARKER in issues:
        issues.remove(_PDF_MISSING_ANSWER_MARKER)
        q.update(correct=labels[0] if len(labels) == 1 else "", correct_answers=labels,
                 answer_mode="multiple" if len(labels) > 1 else "single",
                 answer_mode_evidence=q["answer_mode_evidence"]
                 if q["answer_mode_evidence"] == "explicit_instruction" else "explicit_answer_key")
        if not issues and q["status"] == "review":
            q["status"] = "complete"


_PDF_FINAL_MATTER_HEADING_RE = re.compile(
    r"^(?:appendix|references|resources|acknowledg(?:e)?ments?|"
    r"about\s+(?:the\s+)?(?:author|publisher)|end\s+of\s+"
    r"(?:document|questions)|closing\s+notes?)\b",
    re.I | re.ASCII,
)
_PDF_FINAL_MATTER_SIGNAL_RE = re.compile(
    r"(?:https?://|www\.|\bcontact\b|\be-?mail\b|\bcopyright\b|"
    r"\ball\s+rights\s+reserved\b|\bfurther\s+resources\b)",
    re.I | re.ASCII,
)


def _pdf_page_looks_like_final_matter(records):
    lines = [_pdf_clean_line(item.get("text")) for item in records]
    lines = [line for line in lines if line]
    if not lines:
        return False
    if any(_pdf_question_start_match(line) for line in lines):
        return False
    if any(re.match(r"^[A-Z][.)]\s+.+$", line) for line in lines):
        return False
    if any(_pdf_match_correct_answer_line(line) is not None for line in lines):
        return False
    signal_count = sum(
        bool(_PDF_FINAL_MATTER_SIGNAL_RE.search(line)) for line in lines
    )
    if _PDF_FINAL_MATTER_HEADING_RE.match(lines[0]) and signal_count >= 1:
        return True
    return signal_count >= 2


def _pdf_split_final_trailing_matter(records, question_chunk_structure):
    """Split only whole, structurally distinct tail pages after a completed prompt."""
    page_numbers = list(dict.fromkeys(int(item["page"]) for item in records))
    if len(page_numbers) < 2:
        return records, []

    for candidate_page in page_numbers[1:]:
        before = [item for item in records if int(item["page"]) < candidate_page]
        tail = [item for item in records if int(item["page"]) >= candidate_page]
        tail_pages = {
            page: [item for item in tail if int(item["page"]) == page]
            for page in page_numbers
            if page >= candidate_page
        }
        if not tail_pages or not all(
            _pdf_page_looks_like_final_matter(items)
            for items in tail_pages.values()
        ):
            continue

        structure = question_chunk_structure(before)
        fill_prompt_complete = structure.get("fill_in_marker") and "?" in _pdf_join_wrapped(
            [item.get("text") for item in before]
        )
        if structure["answer_marker"] or structure["choice_run"] >= 2 or fill_prompt_complete:
            return before, tail
    return records, []


def _pdf_add_question_review_slots(question, minimum_labels=("A", "B", "C", "D")):
    """Ensure Review & Repair always has editable choice slots for reconstruction."""
    question = dict(question or {})
    if question.get("source_question_type") == "fill_in":
        question["choices"] = [
            dict(choice)
            for choice in (question.get("choices") or [])
            if isinstance(choice, dict)
        ]
        return question
    choices = [dict(c) for c in (question.get("choices") or []) if isinstance(c, dict)]
    existing = {str(c.get("label") or "").upper() for c in choices}
    for label in minimum_labels:
        if label not in existing:
            choices.append({"label": label, "text": ""})
    choices.sort(key=lambda c: str(c.get("label") or ""))
    question["choices"] = choices
    return question


def _pdf_question_recovery_result(pages):
    """Build low-confidence, reviewable question records instead of hard-failing."""
    stream, _terminal_keys, key_records = _pdf_split_terminal_answer_key(_pdf_lines_to_stream(pages))
    candidates = []
    for idx, record in enumerate(stream):
        match = _pdf_question_start_match(record.get("text"))
        if match:
            candidates.append((idx, match))
    candidates = _pdf_filter_trusted_extended_starts(candidates)

    questions = []
    if candidates:
        for pos, (start_idx, match) in enumerate(candidates):
            end_idx = candidates[pos + 1][0] if pos + 1 < len(candidates) else len(stream)
            records = list(stream[start_idx + 1:end_idx])
            if match.get("inline_stem"):
                records.insert(0, {"page": stream[start_idx]["page"], "text": match["inline_stem"]})
            q = _pdf_parse_question_chunk(match["number"], records)
            if q:
                q = _pdf_add_question_review_slots(q)
                q["status"] = "incomplete"
                issues = list(q.get("issues") or [])
                recovery_issue = "Low-confidence recovery record. Verify/reconstruct the question, choices, correct answer, and explanation before keeping it."
                if recovery_issue not in issues:
                    issues.insert(0, recovery_issue)
                q["issues"] = issues
                questions.append(q)

    # If there are no usable question boundaries at all, preserve extracted text
    # page-by-page so the user still reaches Review & Repair and can reconstruct it.
    if not questions:
        for page in pages:
            text = _pdf_join_wrapped(page.get("lines") or [])
            if not text:
                continue
            questions.append({
                "number": len(questions) + 1,
                "question": text,
                "choices": [{"label": x, "text": ""} for x in ("A", "B", "C", "D")],
                "correct": "",
                "declared_answer_text": "",
                "explanation": "",
                "choice_feedback": {},
                "pages": [page.get("page")],
                "status": "incomplete",
                "issues": [
                    "Unstructured recovery record. DLMS preserved this page's extracted text for manual reconstruction.",
                    "Enter at least two answer choices and select a correct answer, or exclude this record.",
                ],
                "keep": True,
            })

    result = {
        "type": "multiple_choice_question_bank",
        "questions": questions,
        "summary": {
            "detected": len(questions),
            "complete": 0,
            "review": 0,
            "incomplete": len(questions),
        },
        "recovery_mode": True,
    }
    if key_records:
        result["terminal_answer_key_pages"] = sorted({int(item["page"]) for item in key_records})
    if candidates and key_records:
        # The normal parser could not associate these reliably. Keep all key
        # lines available for manual repair without creating answer-key questions.
        result["unassigned_text"] = _pdf_join_wrapped([item["text"] for item in key_records])
        result["unassigned_pages"] = sorted({int(item["page"]) for item in key_records})
    return result


def _pdf_glossary_recovery_result(pages):
    """Preserve selectable text as editable terminology recovery records."""
    terms = []
    for page in pages:
        text = _pdf_join_wrapped(page.get("lines") or [])
        if not text:
            continue
        terms.append({
            "number": len(terms) + 1,
            "term": "",
            "definition": text,
            "pages": [page.get("page")],
            "status": "incomplete",
            "issues": [
                "Unstructured recovery record. Enter the term and repair the definition, or exclude this record."
            ],
            "keep": True,
        })
    return {
        "type": "glossary",
        "terms": terms,
        "summary": {
            "detected": len(terms),
            "complete": 0,
            "review": 0,
            "incomplete": len(terms),
        },
        "recovery_mode": True,
    }


def _pdf_detect_document_type(pages, question_result=None, glossary_result=None):
    question_result = question_result if isinstance(question_result, dict) else _pdf_parse_question_bank(pages)
    glossary_result = glossary_result if isinstance(glossary_result, dict) else _pdf_parse_glossary(pages)

    stream, terminal_keys, _key_records = _pdf_split_terminal_answer_key(_pdf_lines_to_stream(pages))
    starts = _pdf_validated_question_starts(
        stream, _pdf_question_start_match, _pdf_question_chunk_structure,
        bool(terminal_keys),
    )
    question_markers = len(starts)
    answer_markers = sum(
        1 for r in stream if _pdf_match_correct_answer_line(r["text"]) is not None
    )
    if not answer_markers:
        answer_markers = sum(
            _pdf_question_chunk_structure(
                stream[start_idx + 1:starts[pos + 1][0] if pos + 1 < len(starts) else len(stream)]
            )["answer_marker"]
            for pos, (start_idx, _) in enumerate(starts)
        )
    if terminal_keys:
        # Count the key as structural evidence, not proof that any answer is right.
        answer_markers += sum(match["number"] in terminal_keys for _, match in starts)
    q_detected = int((question_result.get("summary") or {}).get("detected") or 0)
    g_detected = int((glossary_result.get("summary") or {}).get("detected") or 0)

    # Parsed question records are stronger evidence than glossary-like prose. This
    # prevents numbered MCQ banks from being misclassified as glossaries merely
    # because their question-start format differs from "Question N".
    structured_single = (
        q_detected == 1
        and question_markers >= 1
        and answer_markers >= 1
        and len(question_result.get("questions") or []) == 1
        and (
            question_result["questions"][0].get("status") == "complete"
            or (
                question_result["questions"][0].get("status") == "review"
                and question_result["questions"][0].get("correctness_confirmation_required")
            )
        )
    )
    no_answer_evidence = _pdf_no_answer_question_bank_evidence(
        stream, starts, _pdf_question_chunk_structure
    )
    no_answer_question_bank = bool(
        answer_markers == 0
        and q_detected == len(starts)
        and no_answer_evidence["qualified"]
    )
    if (
        (q_detected >= 2 and answer_markers >= 1)
        or structured_single
        or no_answer_question_bank
    ):
        detection = {
            "question_markers": question_markers,
            "answer_markers": answer_markers,
            "question_records": q_detected,
            "glossary_records": g_detected,
        }
        if no_answer_question_bank:
            detection.update({
                "no_answer_question_bank": True,
                "structured_question_ratio": no_answer_evidence["structured_ratio"],
            })
        return "question_bank", detection

    if g_detected >= 4:
        return "glossary", {
            "question_markers": question_markers,
            "answer_markers": answer_markers,
            "question_records": q_detected,
            "glossary_records": g_detected,
        }

    return "unknown", {
        "question_markers": question_markers,
        "answer_markers": answer_markers,
        "question_records": q_detected,
        "glossary_records": g_detected,
    }

def _pdf_parse_question_bank(
    pages,
    *,
    lines_to_stream=None,
    question_start_match=None,
    question_chunk_structure=None,
    parse_question_chunk=None,
):
    lines_to_stream = lines_to_stream or _pdf_lines_to_stream
    question_start_match = question_start_match or _pdf_question_start_match
    question_chunk_structure = question_chunk_structure or _pdf_question_chunk_structure
    parse_question_chunk = parse_question_chunk or _pdf_parse_question_chunk

    stream, terminal_keys, key_records = _pdf_split_terminal_answer_key(lines_to_stream(pages))
    starts = _pdf_validated_question_starts(
        stream, question_start_match, question_chunk_structure, bool(terminal_keys)
    )
    number_counts = Counter(match["number"] for _, match in starts)

    questions = []
    unassigned_records = []
    for pos, (start_idx, match) in enumerate(starts):
        end_idx = starts[pos + 1][0] if pos + 1 < len(starts) else len(stream)
        records = list(stream[start_idx + 1:end_idx])
        if pos + 1 == len(starts):
            records, unassigned_records = _pdf_split_final_trailing_matter(
                records, question_chunk_structure
            )
        if match.get("inline_stem"):
            records.insert(0, {"page": stream[start_idx]["page"], "text": match["inline_stem"]})
        q = parse_question_chunk(match["number"], records)
        if q:
            if match.get("kind") == "extended_heading":
                q["source_heading"] = {
                    "kind": "extended_heading",
                    "global_number": match["number"],
                    "topic": match["topic"],
                    "local_number": match["local_number"],
                }
            if terminal_keys:
                _pdf_apply_terminal_answer(q, terminal_keys.get(q["number"]),
                                           number_counts[q["number"]] == 1)
            questions.append(q)

    if terminal_keys:
        # Key lines with no matching question remain visible, not fake questions
        # or part of the last answer choice. Matched conflicts live on their rows.
        unused = {id(row) for number, rows in terminal_keys.items()
                  if number not in number_counts for row, _ in rows}
        if unused:
            unassigned_records.extend([key_records[0], *(
                row for row in key_records[1:] if id(row) in unused
            )])
    complete = sum(q["status"] == "complete" for q in questions)
    review = sum(q["status"] == "review" for q in questions)
    incomplete = sum(q["status"] == "incomplete" for q in questions)
    result = {
        "type": "multiple_choice_question_bank",
        "questions": questions,
        "summary": {
            "detected": len(questions),
            "complete": complete,
            "review": review,
            "incomplete": incomplete,
        },
    }
    if key_records:
        result["terminal_answer_key_pages"] = sorted({int(item["page"]) for item in key_records})
    if unassigned_records:
        result["unassigned_text"] = _pdf_join_wrapped(
            [item.get("text") for item in unassigned_records]
        )
        result["unassigned_pages"] = sorted({
            int(item["page"]) for item in unassigned_records
        })
    return result
