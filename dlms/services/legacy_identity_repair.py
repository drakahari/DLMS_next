"""Review and initialize missing identities on verified, physical source rows only."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from .question_identity import is_generated_quiz, valid_question_uid
from ..rendering.quiz_artifacts import _quiz_artifact_names


SKIP_REASONS = (
    "already_identified", "generated_or_linked", "unsupported_question_type",
    "media_or_metadata", "malformed_metadata", "incomplete_identity",
    "unverified_artifact", "unverified_source",
)
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
RUNTIME_MEDIA_FIELDS = {"image_url", "image_alt", "image_edits", "image_source", "target",
                        "source_number", "composition_sources"}


class RepairBackupError(RuntimeError):
    """No identity writer was entered because a backup could not be verified."""


class RepairConflict(RuntimeError):
    """The reviewed repair isn't authorized by the current library snapshot."""


@dataclass
class RepairPlan:
    rows: list
    skipped: dict
    digest: str

    def counts(self):
        return {
            "eligible_questions": len(self.rows),
            "eligible_quizzes": len({quiz_id for quiz_id, _question_id in self.rows}),
            "skipped": self.skipped,
        }


def _decode(raw):
    # Reject duplicate JSON fields rather than letting the last value win.
    def fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("Unsupported JSON number")

    return json.loads(raw, object_pairs_hook=fields, parse_constant=invalid_constant)


def _read_artifact(folder, name, *, data_root):
    # Permit OS ancestor aliases, never links within the owned profile.
    from .study_edit_recovery import safe_path, RecoveryRequired
    try:
        path = safe_path(data_root, Path(os.path.abspath(folder)) / name)
    except RecoveryRequired as exc:
        raise ValueError("Quiz artifact is outside its verified data root") from exc
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_ARTIFACT_BYTES:
        raise ValueError("Unsupported quiz artifact")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        identity = lambda row: (row.st_dev, row.st_ino, row.st_mode, row.st_nlink, row.st_size, row.st_mtime_ns)
        if identity(before) != identity(opened):
            raise ValueError("Quiz artifact changed before review")
        raw = handle.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) != opened.st_size or identity(os.fstat(handle.fileno())) != identity(opened):
            raise ValueError("Quiz artifact changed during review")
    return raw


def _marked_partial_proof(conn, row):
    """A unique existing UID plus an exact saved mark on this physical source.

    Do not infer which process assigned the UID. No canonical/source references
    may already exist, and a changed or relocated mark cannot supply authority.
    """
    uid = row["question_uid"]
    if (not valid_question_uid(uid) or row["canonical_question_uid"] is not None
            or row["source_question_uid"] is not None or row["is_generated_copy"] != 0
            or conn.execute("SELECT count(*) FROM questions WHERE question_uid=?", (uid,)).fetchone()[0] != 1
            or conn.execute("SELECT 1 FROM questions WHERE canonical_question_uid=? OR source_question_uid=?", (uid,uid)).fetchone()):
        return None
    from .study_sessions import question_revision
    revision = question_revision(conn.cursor(), row["id"])
    matches = conn.execute("""SELECT * FROM review_marks
        WHERE question_uid=? AND question_revision=? AND quiz_id=?
        AND question_number=? AND question_text=?""",
        (uid,revision,row["quiz_id"],row["question_number"],row["question_text"])).fetchall()
    return dict(matches[0]) if len(matches) == 1 else None


def _classify(row, *, original, marked_partial=False):
    if not original or row["is_generated_copy"] != 0 or row["source_question_uid"] is not None:
        return "generated_or_linked"
    uid, canonical = row["question_uid"], row["canonical_question_uid"]
    if uid is not None or canonical is not None:
        if valid_question_uid(uid) and uid == canonical:
            return "already_identified"
        if not marked_partial:
            return "incomplete_identity"
    if row["question_type"] != "choice":
        return "unsupported_question_type"
    try:
        media = _decode(row["media_json"] or "{}")
    except (TypeError, ValueError):
        return "malformed_metadata"
    if not isinstance(media, dict):
        return "malformed_metadata"
    if media:
        # Nonempty metadata is outside this tool, even if it is not an image.
        return "media_or_metadata"
    return None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _source_choices_agree(row, card, choices):
    # Match the saved physical position, ordinary prompt, ordered choices and
    # explicit grading. Similar or duplicated text never supplies identity.
    if card.get("question") != row["question_text"] or not _text(row["question_text"]):
        return False
    displayed = card.get("choices")
    if not isinstance(displayed, list) or len(displayed) != len(choices) or not 2 <= len(choices) <= 26:
        return False
    labels, key, selected_text = set(), [], []
    for stored, shown in zip(choices, displayed, strict=True):
        label, text, is_correct, _order, _id = stored
        if (not isinstance(label, str) or not re.fullmatch(r"[A-Z]", label) or label in labels
                or not _text(text) or is_correct not in (0, 1) or not isinstance(shown, dict)
                or shown.get("label") != label or shown.get("text") != text or
                ("is_correct" in shown and (type(shown["is_correct"]) is not bool or shown["is_correct"] != bool(is_correct)))):
            return False
        labels.add(label)
        if is_correct:
            key.append(label)
            selected_text.append(text)
    if not key:
        return False
    # Some published pages carry only complete per-choice flags. Never let
    # missing or partly present flags stand in for an explicit grading key.
    flagged = ["is_correct" in choice for choice in displayed]
    if (any(flagged) and not all(flagged)) or ("correct" not in card and not all(flagged)):
        return False
    if "correct" in card and card["correct"] != key:
        return False
    letters = row["correct_letters"]
    if letters and (not isinstance(letters, str)
                    or sorted(key) != sorted(x.strip() for x in letters.split(","))):
        return False
    return not row["correct_text"] or row["correct_text"] in selected_text


def plan_repair(conn, *, registry, quiz_folder, data_folder, data_root, profile_key, generation, only_quiz_id=None):
    """Return a deterministic private plan; expose only counts and its signed digest."""
    if not isinstance(registry, list) or any(not isinstance(row, dict) for row in registry):
        raise RepairConflict("The quiz registry could not be verified. No repair was started.")
    registry_ids, registry_html = defaultdict(list), Counter()
    for entry in registry:
        if type(entry.get("id")) is int:
            registry_ids[entry["id"]].append(entry)
        if isinstance(entry.get("html"), str):
            registry_html[entry["html"].casefold()] += 1
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    digest = hashlib.sha256()

    def add(value):
        digest.update(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        digest.update(b"\n")

    add(["legacy-question-identities-v1", profile_key, generation])
    ready = []
    quizzes = (conn.execute("SELECT * FROM quizzes ORDER BY id").fetchall() if only_quiz_id is None
               else conn.execute("SELECT * FROM quizzes WHERE id=?", (only_quiz_id,)).fetchall())
    for quiz in quizzes:
        quiz_id = quiz["id"]
        kind = quiz["generation_kind"]
        original = kind in (None, "source") and not is_generated_quiz(
            generation_kind=kind, source_file=quiz["source_file"], title=quiz["title"]
        )
        rows = conn.execute(
            "SELECT * FROM questions WHERE quiz_id=? ORDER BY question_number,id", (quiz_id,)
        ).fetchall()
        candidates = []
        for position, row in enumerate(rows, 1):
            mark = _marked_partial_proof(conn, row) if original and row["canonical_question_uid"] is None and row["question_uid"] is not None else None
            reason = _classify(row, original=original, marked_partial=mark is not None)
            add(["row", quiz_id, position, row["id"], reason, mark])
            if reason is None:
                candidates.append((position, row))
            else:
                skipped[reason] += 1
        if not candidates:
            continue
        try:
            entries = registry_ids[quiz_id]
            if len(entries) != 1:
                raise ValueError("Quiz registry identity is ambiguous")
            entry, = entries
            html_name, json_name = _quiz_artifact_names(entry)
            if registry_html[html_name.casefold()] != 1:
                raise ValueError("Quiz artifact may be shared")
            html = _read_artifact(quiz_folder, html_name, data_root=data_root)
            raw = _read_artifact(data_folder, json_name, data_root=data_root)
            artifact = _decode(raw)
            html_text = html.decode("utf-8")
            page_ids = re.findall(r"(?m)^\s*window\.QUIZ_ID\s*=\s*([0-9]+)\s*;", html_text)
            data_paths = re.findall(r'(?m)^\s*const\s+QUIZ_FILE\s*=\s*"([^"\n]+)"\s*;', html_text)
            if (page_ids != [str(quiz_id)] or data_paths != [f"/data/{json_name}"]
                    or not isinstance(artifact, list) or len(artifact) != len(rows)
                    or [row["question_number"] for row in rows] != list(range(1, len(rows) + 1))
                    or any(not isinstance(card, dict) or type(card.get("number")) is not int
                           or card["number"] != i for i, card in enumerate(artifact, 1))):
                raise ValueError("Physical question order is uncertain")
        except (OSError, TypeError, ValueError, RecursionError):
            skipped["unverified_artifact"] += len(candidates)
            add(["unverified_artifact", quiz_id])
            continue
        add(["artifact", quiz_id, entry, hashlib.sha256(html).hexdigest(), hashlib.sha256(raw).hexdigest()])
        choices_by_id = defaultdict(list)
        for choice in conn.execute("""
            SELECT c.question_id,c.label,c.text,c.is_correct,c.choice_order,c.id
            FROM choices c JOIN questions q ON q.id=c.question_id WHERE q.quiz_id=?
            ORDER BY c.question_id,c.choice_order,c.label,c.id
        """, (quiz_id,)):
            choices_by_id[choice[0]].append(tuple(choice)[1:])
        has_pairs = {r[0] for r in conn.execute("""
            SELECT DISTINCT p.question_id FROM matching_pairs p JOIN questions q ON q.id=p.question_id WHERE q.quiz_id=?
        """, (quiz_id,))}
        for position, row in candidates:
            card = artifact[position - 1]
            qid = row["id"]
            choices = choices_by_id[qid]
            if card.get("type", "choice") != "choice" or RUNTIME_MEDIA_FIELDS.intersection(card):
                skipped["media_or_metadata"] += 1
                add(["media_or_metadata", quiz_id, position])
                continue
            if (qid in has_pairs or not _source_choices_agree(row, card, choices)):
                skipped["unverified_source"] += 1
                add(["unverified_source", quiz_id, position])
                continue
            add(["eligible", dict(quiz), dict(row), choices])
            ready.append((quiz_id, qid))
    return RepairPlan(ready, skipped, digest.hexdigest())


def apply_plan(conn, plan):
    """Set missing identities only; retain a proven marked source UID exactly."""
    for quiz_id, question_id in plan.rows:
        original = conn.execute("SELECT * FROM questions WHERE id=? AND quiz_id=?", (question_id,quiz_id)).fetchone()
        if original is None:
            raise RepairConflict("The reviewed source is unavailable. No identities were written.")
        if original["question_uid"] is not None:
            proof = _marked_partial_proof(conn, original)
            if proof is None:
                raise RepairConflict("The exact saved mark no longer verifies this partial identity.")
            uid = original["question_uid"]
            changes = conn.total_changes
            result = conn.execute("""UPDATE questions SET canonical_question_uid=?
                WHERE id=? AND quiz_id=? AND question_uid=? AND canonical_question_uid IS NULL
                AND source_question_uid IS NULL AND is_generated_copy=0""", (uid,question_id,quiz_id,uid))
            if result.rowcount != 1 or conn.total_changes - changes != 1:
                raise RepairConflict("The reviewed update changed unexpected data. No identities were written.")
            stored = conn.execute("SELECT question_uid,canonical_question_uid FROM questions WHERE id=?", (question_id,)).fetchone()
            if stored is None or tuple(stored) != (uid,uid):
                raise RepairConflict("The saved question identity did not match the repair.")
            continue
        for _ in range(16):
            uid = uuid4().hex
            if not conn.execute("""
                SELECT 1 FROM questions WHERE question_uid=? OR canonical_question_uid=? OR source_question_uid=?
            """, (uid, uid, uid)).fetchone():
                break
        else:
            raise RepairConflict("A unique question identity could not be assigned.")
        # rowcount excludes trigger writes. Require exactly one actual change,
        # then verify that the two intended values are the ones now stored.
        changes = conn.total_changes
        result = conn.execute("""
            UPDATE questions SET question_uid=?,canonical_question_uid=?
            WHERE id=? AND quiz_id=? AND question_uid IS NULL AND canonical_question_uid IS NULL
                  AND source_question_uid IS NULL AND is_generated_copy=0
        """, (uid, uid, question_id, quiz_id))
        if result.rowcount != 1 or conn.total_changes - changes != 1:
            raise RepairConflict("The reviewed update changed unexpected data. No identities were written.")
        stored = conn.execute(
            "SELECT question_uid,canonical_question_uid FROM questions WHERE id=? AND quiz_id=?",
            (question_id, quiz_id),
        ).fetchone()
        if stored is None or tuple(stored) != (uid, uid):
            raise RepairConflict("The saved question identity did not match the repair. No identities were written.")
