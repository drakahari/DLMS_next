"""Crash recovery for one inline Study correction, not general quiz editing.

The Study receipt and edited source rows commit together in SQLite. A durable
journal retains *both* exact file sets before any live artifact is replaced.
Restart can select either proven state without rewriting SQLite or guessing.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from . import study_sessions as study
from .generated_practice_lifecycle import COMPLETION_KEY


PREFIX = "study_edit_"
SCRATCH_PREFIX = ".studyedit-scratch-"
SCRATCH_NAME = re.compile(r"\.studyedit-scratch-[0-9a-f]{32}\Z")
RESERVATION_NAME = re.compile(r"(\.studyedit-scratch-[0-9a-f]{32})\.reservation\.json\Z")
MUTATION_NAME = re.compile(r"mutation_[a-z0-9_]{8}\Z")
WRITING_NAME = re.compile(r"\.study-edit-writing-[a-z0-9_]{8}\Z")
NAME = re.compile(r"study_edit_[0-9a-f]{32}\.json\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_FILE = 32 * 1024 * 1024
MAX_JOURNAL = 128 * 1024 * 1024
MESSAGE = "A Study correction needs recovery. Restart DLMS before continuing or taking a backup. No saved history was discarded."


class RecoveryRequired(RuntimeError):
    pass


def digest(value):
    return hashlib.sha256(study.encode(value).encode()).hexdigest()


def signature(record, key):
    # The persistent application secret binds recovery evidence to this
    # profile. A recomputed unkeyed checksum is not authority to replace files.
    if isinstance(key, str):
        key = key.encode()
    if not isinstance(key, bytes) or not key:
        raise RecoveryRequired(MESSAGE)
    return hmac.new(key, b"dlms-study-edit-recovery-v1\0" + study.encode(record).encode(), hashlib.sha256).hexdigest()


def checkpoint(_phase):
    """Private deterministic fault-injection seam; production does nothing."""


def sync_dir(path):
    # Windows does not expose POSIX directory fsync through os.open/fsync.
    # File bytes are still flushed and replaced atomically; this does not
    # claim physical-power-loss durability on any platform.
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _linked(info):
    # Windows junctions and other reparse points must not lead cleanup outside
    # the reserved directory; lstat detects them without traversing the link.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def safe_path(root, path, *, directory=False, missing=False):
    """Only private regular files below the configured, owned data root."""
    # Permit an OS-managed ancestor alias (e.g. /var -> /private/var).
    # The configured data-root leaf and all owned descendants must be real
    # directories/files; do not resolve away a link inside the profile.
    configured, supplied = Path(os.path.abspath(root)), Path(os.path.abspath(path))
    info = configured.lstat()
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        raise RecoveryRequired(MESSAGE)
    root = configured.resolve(strict=True)
    # Internal callers may pass a path already validated by this helper.
    base = configured if supplied.is_relative_to(configured) else root
    if not supplied.is_relative_to(base) or supplied == base:
        raise RecoveryRequired(MESSAGE)
    relative = supplied.relative_to(base)
    path = root / relative
    parent = root
    for part in relative.parts[:-1]:
        parent /= part
        parent_info = parent.lstat()
        if not stat.S_ISDIR(parent_info.st_mode) or _linked(parent_info):
            raise RecoveryRequired(MESSAGE)
    if missing and not os.path.lexists(path):
        return path
    info = path.lstat()
    if _linked(info) or (directory and not stat.S_ISDIR(info.st_mode)) or (
        not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)
    ):
        raise RecoveryRequired(MESSAGE)
    return path


def pending(root):
    """Unknown records also fence requests; do not parse on every request."""
    parent = Path(root)
    if not os.path.lexists(parent):
        return False
    try:
        info = parent.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            return True
        return any(p.name.startswith(PREFIX) for p in parent.iterdir())
    except OSError:
        return True


def scratch_pending(parent):
    """A backup must not exclude scratch merely because its name looks familiar."""
    parent = Path(parent)
    if not os.path.lexists(parent):
        return False
    try:
        info = parent.lstat()
        return _linked(info) or not stat.S_ISDIR(info.st_mode) or any(
            p.name.startswith(SCRATCH_PREFIX) for p in parent.iterdir())
    except OSError:
        return True


def _reserve_scratch(parent, token, purpose, names, *, root, marker, key):
    """Publish ownership before creating any directory or renderer output.

    A crash before directory creation leaves a signed, marker-only reservation.
    Malformed/partial reservation writes remain blocked for inspection.
    """
    path = Path(parent) / (SCRATCH_PREFIX + token)
    reservation = path.with_suffix(".reservation.json")
    if not SCRATCH_NAME.fullmatch(path.name):
        raise RecoveryRequired(MESSAGE)
    safe_path(root, parent, directory=True)
    safe_path(root, reservation, missing=True)
    body = {"version": 1, "scratch": path.name, "purpose": purpose,
            "leaves": names, "root_marker": digest(marker)}
    body["signature"] = signature(body, key)
    fd = os.open(reservation, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(study.encode(body).encode())
        handle.flush()
        os.fsync(handle.fileno())
    sync_dir(Path(parent))
    checkpoint("scratch-reserved")
    path.mkdir(mode=0o700)
    sync_dir(Path(parent))
    checkpoint("scratch-created")
    return path


def _clean_scratch(path, *, root, marker, key):
    """Remove only positively authenticated, structurally bounded scratch.

    Validate every leaf before deleting even the first one. A partial cleanup
    is restartable because the reservation remains until after the empty
    directory is removed; unknown files, links and malformed markers stay.
    """
    path = Path(path)
    if not SCRATCH_NAME.fullmatch(path.name):
        raise RecoveryRequired(MESSAGE)
    reservation = path.with_suffix(".reservation.json")
    record = json.loads(_bytes(root, reservation, 16 * 1024))
    required = {"version", "scratch", "purpose", "leaves", "root_marker", "signature"}
    if (not isinstance(record, dict) or set(record) != required or record["version"] != 1
            or record["scratch"] != path.name or marker is None
            or record["root_marker"] != digest(marker)
            or not isinstance(record["signature"], str)
            or not hmac.compare_digest(record["signature"],
                signature({k: v for k, v in record.items() if k != "signature"}, key))):
        raise RecoveryRequired(MESSAGE)
    leaves = record["leaves"]
    if record["purpose"] == "renderer":
        if (not isinstance(leaves, list) or len(leaves) != 2
                or not all(isinstance(n, str) and n == Path(n).name and "/" not in n and "\\" not in n for n in leaves)
                or not leaves[0].endswith(".html") or leaves[1] != leaves[0][:-5] + ".json"):
            raise RecoveryRequired(MESSAGE)
        allowed = set(leaves) | {"previous_0_" + name for name in leaves}
    elif record["purpose"] == "recovery" and leaves == []:
        allowed = set()
    else:
        raise RecoveryRequired(MESSAGE)
    files, directories = [], []
    if os.path.lexists(path):
        safe_path(root, path, directory=True)
        children = list(path.iterdir())
        if record["purpose"] == "renderer":
            if len(children) > 1:
                raise RecoveryRequired(MESSAGE)
            if children:
                folder = children[0]
                if not MUTATION_NAME.fullmatch(folder.name):
                    raise RecoveryRequired(MESSAGE)
                safe_path(root, folder, directory=True)
                directories.append(folder)
                children = list(folder.iterdir())
        for child in children:
            if child.name not in allowed and not WRITING_NAME.fullmatch(child.name):
                raise RecoveryRequired(MESSAGE)
            files.append(safe_path(root, child))
        directories.append(path)
    for child in files:
        child.unlink()
    for folder in directories:
        folder.rmdir()
    checkpoint("scratch-directory-cleaned")
    safe_path(root, reservation).unlink()
    sync_dir(path.parent)


def _clean_all_scratch(parent, *, root, marker, key):
    if not scratch_pending(parent):
        return True
    safe_path(root, parent, directory=True)
    names = set()
    for child in Path(parent).iterdir():
        if not child.name.startswith(SCRATCH_PREFIX):
            continue
        match = RESERVATION_NAME.fullmatch(child.name)
        if match:
            names.add(match.group(1))
        elif SCRATCH_NAME.fullmatch(child.name):
            names.add(child.name)
        else:
            raise RecoveryRequired(MESSAGE)
    for name in sorted(names):
        _clean_scratch(Path(parent) / name, root=root, marker=marker, key=key)
    return True


def _bytes(root, path, limit=MAX_FILE):
    path = safe_path(root, path)
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise RecoveryRequired("This quiz is too large for safe inline correction. Use the regular editor.")
    return data


def _atomic_bytes(root, path, data, *, new=False, temporary_dir=None):
    path = safe_path(root, path, missing=new)
    folder = Path(temporary_dir) if temporary_dir else path.parent
    fd, tmp = tempfile.mkstemp(prefix=".study-edit-writing-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if new:
            # An operation ID collision must not replace a recovery record.
            if os.path.lexists(path):
                raise RecoveryRequired(MESSAGE)
            os.rename(tmp, path)
        else:
            os.replace(tmp, path)
        sync_dir(path.parent)
        if folder != path.parent:
            sync_dir(folder)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _row(cur, sql, args):
    row = cur.execute(sql, args).fetchone()
    if row is None:
        raise RecoveryRequired(MESSAGE)
    return dict(row)


def database_proof(cur, quiz_id, session_id):
    """Hash exact relational records, not inferred content or similarity."""
    session = _row(cur, "SELECT * FROM study_sessions WHERE id=?", (session_id,))
    if session["quiz_id"] != quiz_id:
        raise RecoveryRequired(MESSAGE)
    def rows(sql):
        return [dict(r) for r in cur.execute(sql, (quiz_id,))]
    quiz = _row(cur, "SELECT * FROM quizzes WHERE id=?", (quiz_id,))
    source = [
        quiz,
        rows("SELECT * FROM questions WHERE quiz_id=? ORDER BY id"),
        rows("SELECT c.* FROM choices c JOIN questions q ON q.id=c.question_id WHERE q.quiz_id=? ORDER BY c.id"),
        rows("SELECT p.* FROM matching_pairs p JOIN questions q ON q.id=p.question_id WHERE q.quiz_id=? ORDER BY p.id"),
    ]
    responses = [dict(r) for r in cur.execute("SELECT * FROM study_responses WHERE session_id=? ORDER BY sequence", (session_id,))]
    revision, fingerprint = study.continuation_descriptor(session)
    return {
        "generation": study.generation(cur),
        "session": digest(session), "source": digest(source), "responses": digest(responses),
        "revision": study.assessment_revision(cur, quiz_id),
        "continuation_revision": revision, "fingerprint": fingerprint,
    }


def _item(cur, operation):
    session = _row(cur, "SELECT * FROM study_sessions WHERE id=?", (operation["session_id"],))
    manifest = json.loads(session["manifest_json"])
    position = operation["position"]
    if session["quiz_id"] != operation["quiz_id"] or not 0 <= position < len(manifest):
        raise RecoveryRequired(MESSAGE)
    item = manifest[position]
    source = _row(cur, "SELECT * FROM questions WHERE id=? AND quiz_id=?", (item["id"], operation["quiz_id"]))
    if item["id"] != operation["question_id"] or source["question_uid"] != operation["uid"]:
        raise RecoveryRequired(MESSAGE)
    receipts = [(i, item["study_edit"]) for i, item in enumerate(manifest)
                if item.get("study_edit", {}).get("id") == operation["edit_id"]]
    return receipts


def _classify(cur, operation):
    current = database_proof(cur, operation["quiz_id"], operation["session_id"])
    receipts = _item(cur, operation)
    if current == operation["old_db"] and not receipts:
        return "old"
    if current == operation["new_db"] and len(receipts) == 1:
        position, receipt = receipts[0]
        if (position == operation["position"] and receipt["request"] == operation["request_hash"]
                and receipt["response"] == {"ok": True, "saved": True, "position": position}):
            return "new"
    raise RecoveryRequired(MESSAGE)


def _encoded(data):
    return {"sha": hashlib.sha256(data).hexdigest(), "bytes": base64.b64encode(data).decode("ascii")}


def _decoded(value):
    if not isinstance(value, dict) or set(value) != {"sha", "bytes"}:
        raise RecoveryRequired(MESSAGE)
    data = base64.b64decode(value["bytes"], validate=True)
    if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != value["sha"]:
        raise RecoveryRequired(MESSAGE)
    return data


def _registry(data):
    value = json.loads(data)
    if not isinstance(value, list) or not all(isinstance(e, dict) for e in value):
        raise RecoveryRequired(MESSAGE)
    return value


def _entry(registry, quiz_id):
    found = [e for e in registry if e.get("id") == quiz_id]
    if len(found) != 1 or sum(e.get("html") == found[0].get("html") for e in registry) != 1:
        raise RecoveryRequired(MESSAGE)
    return found[0]


def _fingerprint(entry, quiz_id, name, data):
    identity = "\0".join(("quiz-recovery-v1", "1", str(quiz_id), f"/data/{name}",
                          str(entry.get("exam_minutes") or 90), data.decode("utf-8")))
    return "sha256:" + hashlib.sha256(identity.encode()).hexdigest()


def _validate(record, path, *, root, marker, key, data_folder, quiz_folder, registry_path, artifact_names):
    required = {"version", "operation_id", "root_marker", "operation", "files", "record_hash"}
    if (not isinstance(record, dict) or set(record) != required or record["version"] != 1
            or path.name != PREFIX + record["operation_id"] + ".json" or not NAME.fullmatch(path.name)
            or record["root_marker"] != digest(marker)
            or not isinstance(record["record_hash"], str)
            or not hmac.compare_digest(record["record_hash"], signature({k: v for k, v in record.items() if k != "record_hash"}, key))):
        raise RecoveryRequired(MESSAGE)
    op = record["operation"]
    if set(op) != {"quiz_id", "session_id", "position", "question_id", "uid", "edit_id", "request_hash", "old_db", "new_db"}:
        raise RecoveryRequired(MESSAGE)
    if any(type(op[k]) is not int or op[k] < 1 for k in ("quiz_id", "question_id")) or type(op["position"]) is not int or op["position"] < 0:
        raise RecoveryRequired(MESSAGE)
    if not all(isinstance(op[k], str) and 0 < len(op[k]) <= 128 for k in ("session_id", "edit_id", "uid")) or not HEX.fullmatch(op["request_hash"]):
        raise RecoveryRequired(MESSAGE)
    fields = {"generation", "session", "source", "responses", "revision", "continuation_revision", "fingerprint"}
    for state in (op["old_db"], op["new_db"]):
        if set(state) != fields or not all(HEX.fullmatch(state[k]) for k in ("session","source","responses","revision","continuation_revision")):
            raise RecoveryRequired(MESSAGE)
    old_db, new_db = op["old_db"], op["new_db"]
    if (old_db["generation"] != new_db["generation"] or old_db["responses"] != new_db["responses"]
            or old_db["session"] == new_db["session"] or old_db["source"] == new_db["source"]
            or old_db["revision"] != old_db["continuation_revision"] or new_db["revision"] != new_db["continuation_revision"]):
        raise RecoveryRequired(MESSAGE)
    if set(record["files"]) != {"json", "html", "registry"}:
        raise RecoveryRequired(MESSAGE)
    files = {}
    for name, pair in record["files"].items():
        if set(pair) != {"old", "new"}:
            raise RecoveryRequired(MESSAGE)
        files[name] = {state: _decoded(pair[state]) for state in ("old", "new")}
    old_registry, new_registry = (_registry(files["registry"][state]) for state in ("old", "new"))
    old_entry, new_entry = (_entry(reg, op["quiz_id"]) for reg in (old_registry, new_registry))
    expected_registry = [dict(e) for e in old_registry]
    _entry(expected_registry, op["quiz_id"]).pop(COMPLETION_KEY, None)
    if expected_registry != new_registry:
        raise RecoveryRequired(MESSAGE)
    html, name = artifact_names(old_entry)
    if artifact_names(new_entry) != (html, name) or html == name:
        raise RecoveryRequired(MESSAGE)
    paths = {"json": Path(data_folder) / name, "html": Path(quiz_folder) / html, "registry": Path(registry_path)}
    if len(set(paths.values())) != 3:
        raise RecoveryRequired(MESSAGE)
    for label, target in paths.items():
        safe_path(root, target)
        if label == "json":
            for state, entry in (("old", old_entry), ("new", new_entry)):
                if _fingerprint(entry, op["quiz_id"], name, files[label][state]) != op[state + "_db"]["fingerprint"]:
                    raise RecoveryRequired(MESSAGE)
                payload = json.loads(files[label][state])
                if not isinstance(payload, list) or not 0 <= op["position"] < len(payload):
                    raise RecoveryRequired(MESSAGE)
    return op, paths, files


def recover_one(path, *, root, marker, key, get_db, data_folder, quiz_folder, registry_path, artifact_names):
    """Preflight every target and DB proof before touching a single byte."""
    options = dict(root=root, marker=marker, key=key, data_folder=data_folder, quiz_folder=quiz_folder,
                   registry_path=registry_path, artifact_names=artifact_names)
    record = json.loads(_bytes(root, path, MAX_JOURNAL))
    op, paths, files = _validate(record, Path(path), **options)
    conn = get_db()
    try:
        state = _classify(conn.cursor(), op)
    finally:
        conn.close()
    # Reject missing/third-state bytes across all files before modifying any.
    current = {label: _bytes(root, target) for label, target in paths.items()}
    if any(current[label] not in pair.values() for label, pair in files.items()):
        raise RecoveryRequired(MESSAGE)
    # Recovery's replacement files are also disposable private scratch.
    # Keep them off the live folders if another process exits mid-recovery.
    scratch = _reserve_scratch(Path(path).parent, secrets.token_hex(16), "recovery", [],
                               root=root, marker=marker, key=key)
    try:
        for label, target in paths.items():
            if current[label] != files[label][state]:
                _atomic_bytes(root, target, files[label][state], temporary_dir=scratch)
            checkpoint("recovery-" + label)
    finally:
        # This is disposable; preserve unfamiliar debris instead of deleting it.
        try:
            _clean_scratch(scratch, root=root, marker=marker, key=key)
        except (OSError, ValueError, TypeError, KeyError, RecoveryRequired):
            pass
    if any(_bytes(root, target) != files[label][state] for label, target in paths.items()):
        raise RecoveryRequired(MESSAGE)
    # The signed reservation also survives a crash before journal creation.
    # For old renderer scratch, cleanup follows the same strict shape proof.
    old_scratch = Path(path).parent / (SCRATCH_PREFIX + record["operation_id"])
    try:
        _clean_scratch(old_scratch, root=root, marker=marker, key=key)
    except (OSError, ValueError, TypeError, KeyError, RecoveryRequired):
        pass
    safe_path(root, path).unlink()
    sync_dir(Path(path).parent)
    return state


def recover_all(journal_root, **options):
    """Recover only our own named journals; unknown/corrupt evidence is retained."""
    result = {"processed": 0, "preserved": 0, "rolled_back": 0, "unsafe": 0, "failed": 0}
    try:
        if not pending(journal_root):
            _clean_all_scratch(journal_root, **{k: options[k] for k in ("root", "marker", "key")})
            return result
        safe_path(options["root"], journal_root, directory=True)
        paths = [p for p in Path(journal_root).iterdir() if p.name.startswith(PREFIX)]
        # Exclusive inline editing creates at most one outstanding correction.
        if len(paths) != 1 or not NAME.fullmatch(paths[0].name):
            raise RecoveryRequired(MESSAGE)
        result["processed"] = 1
        state = recover_one(paths[0], **options)
        result["preserved" if state == "new" else "rolled_back"] = 1
        _clean_all_scratch(journal_root, **{k: options[k] for k in ("root", "marker", "key")})
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecoveryRequired):
        result["unsafe"] = 1
    return result


def publish(conn, quiz_id, bind, operation, *, journal_root, root, marker, key,
            get_db, data_folder, quiz_folder, registry_path, artifact_names,
            load_registry, stage_artifacts, promote_artifacts, save_registry, commit):
    """Save a verified correction using the existing renderer and SQL receipt."""
    if pending(journal_root) or scratch_pending(journal_root):
        raise RecoveryRequired(MESSAGE)
    staged = None
    journal = None
    scratch = None
    options = dict(root=root, marker=marker, key=key, data_folder=data_folder, quiz_folder=quiz_folder,
                   registry_path=registry_path, artifact_names=artifact_names)
    try:
        registry = load_registry()
        updated = [dict(e) for e in registry]
        entry = _entry(updated, quiz_id)
        # Signed scratch is never authority. A crash before the journal leaves
        # only a reservation and disposable derived output. Startup validates
        # the exact reserved structure before removing it.
        token = secrets.token_hex(16)
        Path(journal_root).mkdir(mode=0o700, exist_ok=True)
        safe_path(root, journal_root, directory=True)
        scratch = _reserve_scratch(journal_root, token, "renderer", list(artifact_names(entry)),
                                   root=root, marker=marker, key=key)
        staged = stage_artifacts(conn, quiz_id, entry, scratch)
        json_staged, json_target = staged["files"][0]
        html_staged, html_target = staged["files"][1]
        bind(json_staged, entry)
        entry.pop(COMPLETION_KEY, None)
        operation = operation | {"new_db": database_proof(conn.cursor(), quiz_id, operation["session_id"])}
        if _classify(conn.cursor(), operation) != "new":
            raise RecoveryRequired(MESSAGE)
        # Record the old bytes and the exact new bytes before replacing anything.
        # Registry uses the same encoding/indentation as its existing writer.
        old_registry = _bytes(root, registry_path)
        if _registry(old_registry) != registry:
            raise RecoveryRequired(MESSAGE)
        new_registry = json.dumps(updated, indent=4, ensure_ascii=True).replace("\n", os.linesep).encode("utf-8")
        payload = {
            "json": {"old": _encoded(_bytes(root, json_target)), "new": _encoded(_bytes(root, json_staged))},
            "html": {"old": _encoded(_bytes(root, html_target)), "new": _encoded(_bytes(root, html_staged))},
            "registry": {"old": _encoded(old_registry), "new": _encoded(new_registry)},
        }
        record = {"version": 1, "operation_id": token, "root_marker": digest(marker),
                  "operation": operation, "files": payload}
        record["record_hash"] = signature(record, key)
        journal = Path(journal_root) / (PREFIX + token + ".json")
        _validate(record, journal, **options)
        data = study.encode(record).encode("utf-8")
        if len(data) > MAX_JOURNAL:
            raise RecoveryRequired("This quiz is too large for safe inline correction. Use the regular editor.")
        safe_path(root, journal_root, directory=True)
        # Persist the staged bytes too, so the promotion never installs an
        # unflushed artifact. The journal retains independent immutable copies.
        for source, _ in staged["files"]:
            with open(source, "rb+") as handle:
                os.fsync(handle.fileno())
        sync_dir(staged["staging_dir"])
        checkpoint("before-journal")
        _atomic_bytes(root, journal, data, new=True, temporary_dir=staged["staging_dir"])
        checkpoint("journal")
        # Keep the old generic promotion seam for handled failure regression;
        # the immutable journal, not its temporary rollback files, is authority.
        for label, pair in zip(("json", "html"), staged["files"], strict=True):
            promote_artifacts(staged | {"files": [pair]})
            target = pair[1]
            if _bytes(root, target) != _decoded(payload[label]["new"]):
                raise RecoveryRequired(MESSAGE)
            with open(target, "rb+") as handle:
                os.fsync(handle.fileno())
            sync_dir(Path(target).parent)
            checkpoint("promoted-" + label)
        checkpoint("artifacts")
        save_registry(updated)
        if _bytes(root, registry_path) != new_registry:
            raise RecoveryRequired(MESSAGE)
        checkpoint("registry")
        checkpoint("before-commit")
        commit(conn)
        checkpoint("committed")
        # Confirm durable state and exact bytes before removing the journal.
        if recover_one(journal, get_db=get_db, **options) != "new":
            raise RecoveryRequired(MESSAGE)
    except Exception:
        conn.rollback()
        if journal is not None and os.path.lexists(journal):
            # Handles normal write failures as well as a commit that succeeded
            # but reported an error. Unknown state stays fenced for restart.
            if recover_one(journal, get_db=get_db, **options) == "new":
                return
        raise
    finally:
        if scratch is not None:
            try:
                _clean_scratch(scratch, root=root, marker=marker, key=key)
            except (OSError, ValueError, TypeError, KeyError, RecoveryRequired):
                pass  # Unknown debris must remain available for inspection.
