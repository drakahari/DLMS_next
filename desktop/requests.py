"""Small Desktop acceptance records and read-only status for existing request IDs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading

from .isolation import assert_safe_leaf
from .profile_state import atomic_json, read_manifest
from .recovery import canonical, digest, fsync_directory, RecoveryFailure

MAX_RECORDS = 256
MAX_BODY = 128 * 1024
KINDS = {
    "study_mistakes": "/api/quiz-composer/study-mistakes/create",
    "review_save": "/api/review-marks/save",
    "review_generate": "/api/review-marks/generate",
    "study_question_edit": "/api/study/question-edit",
}
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{16,100}\Z")


class PendingRequests:
    def __init__(self, paths, name, app, gate: threading.RLock):
        self.paths, self.name, self.app, self.gate = paths, name, app, gate
        self.root = paths["root"] / "pending-requests"
        if self.root.is_symlink() or (self.root.exists() and not self.root.is_dir()):
            raise RecoveryFailure("Desktop pending-request directory is unsafe", 500)
        self.root.mkdir(mode=0o700, exist_ok=True)
        # On a first launch the origin manifest is published only after
        # authenticated readiness. There cannot yet be accepted records.
        if read_manifest(paths, name) is not None:
            self.validate_all()
        elif list(self.root.iterdir()):
            raise RecoveryFailure("Request evidence exists without Desktop identity", 500)

    def context(self):
        manifest = read_manifest(self.paths, self.name)
        if manifest is None:
            raise RecoveryFailure("Desktop profile identity is unavailable", 503)
        return {"profile_uuid": manifest["uuid"], "epoch": manifest["epoch"]}

    def _require_context(self, requested):
        if not isinstance(requested, dict) or requested != self.context():
            raise RecoveryFailure("Request belongs to another Desktop dataset; evidence was not replayed", 409, "stale_dataset")

    def _parts(self, envelope):
        if not isinstance(envelope, dict) or set(envelope) != {"kind", "payload", "context"}:
            raise RecoveryFailure("Invalid Desktop request envelope", 400)
        kind, payload = envelope["kind"], envelope["payload"]
        if kind not in KINDS or not isinstance(payload, dict):
            raise RecoveryFailure("Unsupported Desktop request", 400)
        identifier = payload.get("editId" if kind == "study_question_edit" else "request_id")
        if kind == "study_question_edit" and isinstance(identifier, str):
            identifier = identifier.strip()
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise RecoveryFailure("Invalid immutable request ID", 400)
        self._require_context(envelope["context"])
        return kind, payload, identifier

    def _path(self, kind, identifier):
        return self.root / f"{kind}-{hashlib.sha256(identifier.encode()).hexdigest()}.json"

    def _record(self, kind, payload, identifier, context):
        value = {"version": 1, "kind": kind, "id": identifier,
                 "payload": payload, "payload_hash": digest(payload), "context": context}
        value["record_hash"] = digest(value)
        return value

    def _read(self, path):
        assert_safe_leaf(path)
        if path.stat().st_size > MAX_BODY:
            raise RecoveryFailure("Desktop request record is oversized", 500)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(value, dict) or set(value) != {"version", "kind", "id", "payload",
                    "payload_hash", "context", "record_hash"} or value["version"] != 1
                    or value["kind"] not in KINDS or not IDENTIFIER.fullmatch(value["id"])
                    or self._path(value["kind"], value["id"]) != path
                    or (value["kind"] == "study_question_edit" and
                        (not isinstance(value["payload"].get("editId"), str)
                         or value["payload"]["editId"].strip() != value["id"]))
                    or digest(value["payload"]) != value["payload_hash"]
                    or digest({k: v for k, v in value.items() if k != "record_hash"}) != value["record_hash"]):
                raise ValueError("invalid record")
            return value
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise RecoveryFailure(f"Desktop request record needs inspection: {path.name}", 500) from exc

    def validate_all(self):
        with self.gate:
            files = list(self.root.glob("*.json"))
            if len(files) > MAX_RECORDS:
                raise RecoveryFailure("Too many pending Desktop requests", 500)
            context = self.context()
            for path in files:
                value = self._read(path)
                if value["context"] != context:
                    raise RecoveryFailure("Pending Desktop request belongs to another dataset; inspect its evidence", 500)

    def list_records(self):
        with self.gate:
            self.validate_all()
            return [{"kind": item["kind"], "payload": item["payload"],
                     "payload_hash": item["payload_hash"], "context": item["context"]}
                    for item in (self._read(path) for path in sorted(self.root.glob("*.json")))]

    def envelope(self, record):
        return {"kind": record["kind"], "payload": record["payload"], "context": record["context"]}

    def count(self):
        return len(list(self.root.glob("*.json")))

    def has_study_edit(self):
        return bool(list(self.root.glob("study_question_edit-*.json")))

    def study_edit_recovery_notice(self):
        """Only an exact retained profile request chooses the recovery link."""
        if not self.has_study_edit():
            return None
        records = [record for record in self.list_records() if record["kind"] == "study_question_edit"]
        if not records:
            return None
        link = None
        if len(records) == 1:
            quiz_id = records[0]["payload"].get("quizId")
            if type(quiz_id) is int and quiz_id > 0:
                try:
                    from dlms.services import exam_plans
                    entry = self.app._quiz_registry_entry(self.app.load_registry(), quiz_id)
                    if entry:
                        link = exam_plans.valid_link(entry, data_folder=self.app.DATA_FOLDER,
                            quiz_folder=self.app.QUIZ_FOLDER, artifact_names=self.app._quiz_artifact_names)
                except (ValueError, OSError, TypeError, KeyError):
                    pass
        return {"count": len(records), "url": link}

    def _archive_path(self, kind, identifier):
        # Keep immutable audit evidence across restore/reset, but give the
        # newly published profile epoch its own bounded archive allowance.
        folder = {"study_question_edit": "rejected-study-edits",
                  "review_save": "rejected-review-marks"}[kind]
        root = self.paths["root"] / folder
        scoped = root / digest(self.context())
        for directory in (root, scoped):
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise RecoveryFailure("Rejected evidence directory is unsafe", 500)
        path = scoped / self._path(kind, identifier).name
        assert_safe_leaf(path)
        return path

    def _read_archive(self, path):
        assert_safe_leaf(path)
        if path.stat().st_size > MAX_BODY:
            raise RecoveryFailure("Rejected evidence needs inspection", 500)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(value, dict) or set(value) != {"version", "kind", "id", "payload", "payload_hash",
                    "context", "record_hash"} or value.get("version") != 1
                    or value["kind"] not in {"study_question_edit", "review_save"}
                    or not isinstance(value["id"], str) or not IDENTIFIER.fullmatch(value["id"])
                    or self._path(value["kind"],value["id"]).name != path.name
                    or digest(value["payload"]) != value["payload_hash"]
                    or digest({k:v for k,v in value.items() if k!="record_hash"}) != value["record_hash"]):
                raise ValueError("invalid archive")
            return value
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RecoveryFailure("Rejected evidence needs inspection", 500) from exc

    def _archived(self, kind, envelope, identifier):
        scoped = self._archive_path(kind, identifier)
        # Older candidates stored a flat archive. Retain it unchanged and
        # recognize only evidence belonging to the exact current epoch.
        legacy = scoped.parent.parent / scoped.name
        expected = self._record(kind, envelope["payload"], identifier, envelope["context"])
        for path in (scoped, legacy):
            assert_safe_leaf(path)
            if not path.exists():
                continue
            value = self._read_archive(path)
            if path == legacy and value["context"] != envelope["context"]:
                continue
            if value != expected:
                raise RecoveryFailure("Rejected identity has different content", 409)
            return True
        return False

    def _archive_capacity(self, destination):
        current = self.context()
        count = len(list(destination.parent.glob("*.json")))
        for path in destination.parent.parent.glob("*.json"):
            if self._read_archive(path)["context"] == current:
                count += 1
        return count

    def _move_archive(self, path, destination):
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._archive_capacity(destination) >= MAX_RECORDS:
            raise RecoveryFailure("Rejected evidence storage is full for this dataset; retain the request", 507)
        if destination.exists():
            raise RecoveryFailure("Rejected evidence already exists; retain the request", 409)
        path.rename(destination)
        for directory in (self.root, destination.parent, destination.parent.parent, self.paths["root"]):
            fsync_directory(directory)

    def _rejected_edit_path(self, identifier):
        return self._archive_path("study_question_edit", identifier)

    def _rejected_edit(self, envelope, identifier):
        return self._archived("study_question_edit", envelope, identifier)

    def discard_study_edit(self, envelope):
        """Explicitly resolve only an exact, positively proven unsaved edit."""
        kind, payload, identifier = self._parts(envelope)
        if kind != "study_question_edit":
            raise RecoveryFailure("Only an unsaved Study correction can be discarded here", 400)
        with self.gate:
            if self._rejected_edit(envelope, identifier):
                return {"ok": True, "already_cleared": True}
            if self.status(envelope)["state"] != "absent":
                raise RecoveryFailure("Correction is saved or cannot be proven unsaved; keep its evidence", 409)
            path = self._path(kind, identifier)
            assert_safe_leaf(path)
            if not path.exists():
                return {"ok": True, "already_cleared": True}
            # Preserve the original record; a confirmed discard is not a
            # request replay and must never silently erase uncertain evidence.
            destination = self._rejected_edit_path(identifier)
            if self._read(path) != self._record(kind, payload, identifier, envelope["context"]):
                raise RecoveryFailure("Request identity already has different content", 409)
            self._move_archive(path, destination)
            return {"ok": True, "discarded_unsaved": True}

    def _rejected_review_path(self, identifier):
        return self._archive_path("review_save", identifier)

    def _rejected_review(self, envelope, identifier):
        return self._archived("review_save", envelope, identifier)

    def resolve_stale_review_mark(self, envelope):
        """Archive only an exact obsolete mark positively proven not written."""
        kind, payload, identifier = self._parts(envelope)
        if kind != "review_save" or payload.get("action") != "mark":
            raise RecoveryFailure("Only an obsolete unsaved question mark can be archived here", 400)
        with self.gate:
            if self._rejected_review(envelope, identifier):
                return {"ok": True, "already_cleared": True}
            proof = self.status(envelope)
            if proof.get("state") != "stale" or proof.get("no_write") is not True or proof.get("retained") is not True:
                raise RecoveryFailure("Mark is saved, retryable, or cannot be proven unsaved; keep its evidence", 409)
            path = self._path(kind, identifier)
            if self._read(path) != self._record(kind, payload, identifier, envelope["context"]):
                raise RecoveryFailure("Request identity already has different content", 409)
            destination = self._rejected_review_path(identifier)
            self._move_archive(path, destination)
            return {"ok": True, "archived_unsaved": True}

    def study_source_journal(self):
        from dlms.services import study_edit_recovery
        root = Path(self.app._quiz_publication_staging_root())
        return study_edit_recovery.pending(root) or study_edit_recovery.scratch_pending(root)

    def _source_journals(self):
        root = Path(self.app._quiz_publication_staging_root())
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            return True
        return self.study_source_journal() or (bool(list(root.glob("publication_*.json*"))) if root.exists() else False)

    def status(self, envelope):
        kind, payload, identifier = self._parts(envelope)
        conn = self.app.get_db()
        try:
            if kind == "study_question_edit":
                from .study_edit_status import study_edit_status
                # Native status is also bound to the exact retained transport
                # payload, not merely the immutable server correction hash.
                if self._rejected_edit(envelope, identifier):
                    return {"state": "rejected", "request_id": identifier}
                path = self._path(kind, identifier)
                assert_safe_leaf(path)
                if path.exists() and self._read(path) != self._record(kind, payload, identifier, envelope["context"]):
                    raise RecoveryFailure("Request identity already has different content", 409)
                if len(canonical(self._record(kind, payload, identifier, envelope["context"])).encode()) > MAX_BODY:
                    raise RecoveryFailure("This correction exceeds the Local recovery limit; no edit was retained", 413)
                return study_edit_status(self.app, conn, payload, publication_pending=self._source_journals)
            retained_review = False
            if kind == "review_save":
                if self._rejected_review(envelope, identifier):
                    return {"state": "rejected", "request_id": identifier}
                path = self._path(kind, identifier)
                assert_safe_leaf(path)
                retained_review = path.exists()
                if retained_review and self._read(path) != self._record(kind, payload, identifier, envelope["context"]):
                    raise RecoveryFailure("Request identity already has different content", 409)
            if kind == "study_mistakes":
                from dlms.services import study_mistakes as mistakes
                expected = mistakes.digest(payload)
                row = conn.execute("SELECT * FROM study_mistake_actions WHERE request_id=?", (identifier,)).fetchone()
                generation = mistakes.state(conn.cursor())
            else:
                from dlms.services import exam_plans
                expected = exam_plans.digest(payload)
                row = conn.execute("SELECT * FROM review_mark_actions WHERE request_id=?", (identifier,)).fetchone()
                review_state = conn.execute("SELECT generation,revision FROM review_mark_state WHERE id=1").fetchone()
                generation = review_state["generation"]
            if row is None:
                if self._source_journals():
                    return {"state": "unknown", "request_id": identifier}
                if generation != payload.get("generation"):
                    return {"state": "stale", "request_id": identifier}
                if kind == "study_mistakes":
                    try:
                        current = mistakes.pool(conn.cursor(), mistakes.scope(**payload["scope"]), self.app._study_mistake_options())
                        if current["fingerprint"] != payload.get("fingerprint"):
                            return {"state": "stale", "request_id": identifier}
                    except (ValueError, TypeError, KeyError):
                        return {"state": "stale", "request_id": identifier}
                elif kind == "review_save":
                    from dlms.services import review_marks
                    # A mark and its exact receipt commit in one SQL transaction.
                    # Same generation, absent receipt, and settled publication
                    # prove no write; only then may an obsolete mark be resolved.
                    try:
                        if type(payload.get("revision")) is not int or review_state["revision"] != payload.get("revision"):
                            raise review_marks.Conflict("Marks changed. Reload before saving.")
                        review_marks.validate_mark(conn.cursor(), payload, {
                            "registry": self.app.load_registry(), "data_folder": self.app.DATA_FOLDER,
                            "artifact_names": self.app._quiz_artifact_names,
                        })
                    except (ValueError, TypeError, KeyError, IndexError) as exc:
                        if self._source_journals():
                            return {"state": "unknown", "request_id": identifier}
                        return {"state": "stale", "request_id": identifier, "retained": retained_review,
                                "no_write": True, "detail": str(exc)}
                    if self._source_journals():
                        return {"state": "unknown", "request_id": identifier}
                    return {"state": "absent", "request_id": identifier, "retained": retained_review}
                elif review_state["revision"] != payload.get("revision"):
                    return {"state": "stale", "request_id": identifier}
                return {"state": "absent", "request_id": identifier}
            row = dict(row)
            if row["input_hash"] != expected or row["generation"] != payload.get("generation"):
                return {"state": "stale", "request_id": identifier}
            state = row["state"]
            if kind == "study_mistakes" and state == "published":
                url = mistakes.destination(row, self.app._study_mistake_options())
                return {"state": "committed", "request_id": identifier, "url": url} if url else {"state": "unknown", "request_id": identifier}
            if kind == "review_save" and state == "done":
                return {"state": "committed", "request_id": identifier, "result": json.loads(row["result_json"])}
            if kind == "review_generate" and state == "published":
                from dlms.services import exam_plans
                # Status is read-only. _exam_plan_options also loads portal
                # config, and that loader may create or repair a file.
                registry = self.app.load_registry()
                entry = next((item for item in registry if item.get("id") == row["quiz_id"] and item.get("html") == row["html"]), None)
                url = exam_plans.valid_link(entry, data_folder=self.app.DATA_FOLDER,
                                            quiz_folder=self.app.QUIZ_FOLDER,
                                            artifact_names=self.app._quiz_artifact_names) if entry else None
                return {"state": "committed", "request_id": identifier, "url": url} if url else {"state": "unknown", "request_id": identifier}
            if state == "retryable":
                if generation != row["generation"]:
                    return {"state": "stale", "request_id": identifier}
                if kind != "study_mistakes" and review_state["revision"] != payload.get("revision"):
                    return {"state": "stale", "request_id": identifier}
                return {"state": "retryable", "request_id": identifier}
            if state in {"reserved", "committed", "pending"}:
                return {"state": "pending", "request_id": identifier,
                        "detail": "Original request has an unfinished server action; restart recovery before retrying"}
            return {"state": "unknown", "request_id": identifier}
        finally:
            conn.close()

    def accept(self, envelope):
        kind, payload, identifier = self._parts(envelope)
        record = self._record(kind, payload, identifier, envelope["context"])
        if len(canonical(record).encode()) > MAX_BODY:
            raise RecoveryFailure("Desktop request is too large", 413)
        with self.gate:
            path = self._path(kind, identifier)
            assert_safe_leaf(path)
            if kind == "review_save" and self.status(envelope)["state"] != "absent":
                raise RecoveryFailure("Review mark is not a verified retryable request; no new mark was retained", 409)
            if path.exists():
                if self._read(path) != record:
                    raise RecoveryFailure("Request ID was already used with different content", 409)
            else:
                if self.count() >= MAX_RECORDS:
                    raise RecoveryFailure("Desktop request recovery storage is full", 507)
                if kind == "study_question_edit":
                    if self.count() or self.status(envelope)["state"] != "absent":
                        raise RecoveryFailure("Study correction is not a verified new request; no edit was retained", 409)
                atomic_json(path, record)
            return KINDS[kind], record

    def acknowledge(self, envelope):
        kind, payload, identifier = self._parts(envelope)
        with self.gate:
            path = self._path(kind, identifier)
            assert_safe_leaf(path)
            if not path.exists():
                if kind == "study_question_edit" and self.status(envelope)["state"] != "committed":
                    raise RecoveryFailure("Study correction result is not verified", 409)
                return {"ok": True, "already_cleared": True}
            record = self._read(path)
            if record["payload"] != payload or record["context"] != envelope["context"]:
                raise RecoveryFailure("Request acknowledgment has different content", 409)
            status = self.status(envelope)
            if status["state"] != "committed":
                raise RecoveryFailure("Request result is not committed; evidence was retained", 409)
            try:
                if (os.environ.get("DLMS_DESKTOP_AUTOMATED") == "1"
                        and os.environ.get("DLMS_DESKTOP_TEST_FAIL_REQUEST_CLEANUP") == "1"):
                    raise OSError("Synthetic Desktop request cleanup failure")
                path.unlink()
                fsync_directory(self.root)
            except OSError as exc:
                raise RecoveryFailure("Request saved, but recovery cleanup failed; keep this evidence", 500) from exc
            return {"ok": True, "result": status}
