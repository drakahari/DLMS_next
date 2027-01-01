"""Portable backup creation, inspection, and isolated staging services."""

import json
from contextlib import ExitStack, nullcontext
import time
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from dlms.persistence import json_files


class BackupRestoreLimitError(ValueError):
    """An archive exceeds a supported restore resource boundary."""


BACKUP_RESTORE_LIMIT_MESSAGE = (
    "Backup not created: it would exceed the supported restore size or resource limits. "
    "Review Storage health in Backup & Restore. Archive unnecessary study content "
    "outside DLMS and remove it through the appropriate DLMS controls, then retry. "
    "Keep verified copies before removing anything. Older backup ZIPs are excluded "
    "from new backups, so deleting them will not reduce this archive's size."
)


def backup_display_label(filename):
    """Return a concise label while leaving the real filename authoritative."""
    name = str(filename or "")
    match = re.fullmatch(
        r"DLMS-backup-\d{8}-\d{6}-(.+)\.zip", name, flags=re.IGNORECASE
    )
    label = match.group(1) if match else re.sub(r"\.zip$", "", name, flags=re.IGNORECASE)
    label = re.sub(r"-[0-9a-f]{32}$", "", label, flags=re.IGNORECASE)
    label = re.sub(r"[-_]+", " ", label).strip()
    if not label:
        return "DLMS backup"
    words = label.split()
    if len(words) >= 2 and words[0].casefold() == "pre":
        return "Pre-" + words[1].casefold() + (
            " " + " ".join(word.capitalize() for word in words[2:])
            if len(words) > 2 else ""
        )
    return " ".join(word.capitalize() for word in words)


# Keep the filename contract scoped to roots that the repository actually
# writes atomically. Installed content packs may legitimately contain arbitrary
# similarly named files and must remain portable.
_ATOMIC_JSON_BACKUP_ROOTS = frozenset({
    "data",
    "pdf_import_drafts",
    "pdf_question_banks",
    "pdf_terminology_banks",
})


def _is_repository_atomic_persistence_temp(parts):
    target_name = json_files._atomic_persistence_target_name(parts[-1])
    if target_name is None:
        return False

    root = parts[0].casefold()
    if root == "config":
        return len(parts) == 2 and target_name.casefold() in {
            "law.json", "portal.json", "quizzes.json"
        }
    if root in _ATOMIC_JSON_BACKUP_ROOTS:
        return target_name.lower().endswith(".json")
    if root == "law" and len(parts) >= 3:
        if parts[1].casefold() == "cases":
            return target_name.lower().endswith(".json")
        if parts[1].casefold() == "imports":
            return target_name.lower().endswith(".txt")
    return False


def backup_rel_is_excluded(
    rel_path,
    *,
    data_root_marker,
    excluded_top_level,
):
    rel = str(rel_path or "").replace("\\", "/").strip("/")
    if not rel:
        return True
    parts = rel.split("/")
    if len(parts) == 1 and parts[0].casefold() in {
        data_root_marker.casefold(), ".secret_key"
    }:
        return True
    if parts[0].casefold() in excluded_top_level:
        return True
    if len(parts) >= 3 and parts[0].casefold() == "static" and parts[1].casefold() == "logos" and parts[2] == "_temp":
        return True
    if parts[0].casefold() in {"results.db-wal", "results.db-shm", "results.db-journal"}:
        return True
    return False


def backup_file_inventory(
    app_data_dir,
    db_path,
    *,
    rel_is_excluded,
):
    """Return stable runtime files to include in a portable DLMS backup."""
    files = []
    for root_dir, dirs, names in os.walk(app_data_dir, followlinks=False):
        rel_root = os.path.relpath(root_dir, app_data_dir)
        if rel_root == ".":
            rel_root = ""

        # Never descend into excluded or symbolic-link directories.
        kept_dirs = []
        for dirname in dirs:
            full = os.path.join(root_dir, dirname)
            rel = os.path.join(rel_root, dirname) if rel_root else dirname
            if os.path.islink(full) or rel_is_excluded(rel):
                continue
            kept_dirs.append(dirname)
        dirs[:] = kept_dirs

        for name in names:
            full = os.path.join(root_dir, name)
            if os.path.islink(full):
                continue
            rel = os.path.join(rel_root, name) if rel_root else name
            rel = rel.replace("\\", "/")
            if rel_is_excluded(rel) or _is_repository_atomic_persistence_temp(
                rel.split("/")
            ):
                continue
            # results.db is added from SQLite's online backup API for consistency.
            if os.path.normcase(os.path.realpath(full)) == os.path.normcase(os.path.realpath(db_path)):
                continue
            if os.path.isfile(full):
                files.append((full, rel))
    files.sort(key=lambda item: item[1].casefold())
    return files


def backup_summary(
    *,
    db_path,
    content_pack_folder,
    pdf_question_bank_folder,
    pdf_terminology_bank_folder,
    load_registry,
    sqlite_module=sqlite3,
):
    summary = {
        "quizzes": 0,
        "attempts": 0,
        "content_packs": 0,
        "pdf_question_banks": 0,
        "pdf_terminology_banks": 0,
    }
    try:
        summary["quizzes"] = len(load_registry())
    except Exception:
        pass
    conn = None
    try:
        conn = sqlite_module.connect(db_path)
        row = conn.execute("SELECT COUNT(*) FROM attempts").fetchone()
        summary["attempts"] = int(row[0] or 0) if row else 0
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
    try:
        summary["content_packs"] = sum(
            1 for name in os.listdir(content_pack_folder)
            if os.path.isdir(os.path.join(content_pack_folder, name))
        )
    except Exception:
        pass
    for key, folder in [
        ("pdf_question_banks", pdf_question_bank_folder),
        ("pdf_terminology_banks", pdf_terminology_bank_folder),
    ]:
        try:
            summary[key] = sum(
                1 for name in os.listdir(folder) if name.lower().endswith(".json")
            )
        except Exception:
            pass
    return summary


def create_dlms_backup(
    label="manual",
    *,
    ensure_runtime_data_dirs,
    backup_folder,
    app_data_dir,
    db_path,
    app_version,
    backup_schema_version,
    backup_manifest,
    backup_data_prefix,
    file_inventory,
    summary,
    restore_upload_max_bytes,
    validate_restore_archive,
    now=datetime.now,
    platform=None,
    sqlite_module=sqlite3,
    snapshot_guard=nullcontext,
    validate_snapshot=None,
):
    """Create a portable ZIP snapshot without mutating the live data set."""
    stamp = now().strftime("%Y%m%d-%H%M%S")
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "-", str(label or "manual")).strip("-")[:40] or "manual"
    temp_path = None
    snapshot = None
    try:
        # Live stores are accessed only within this common boundary. Compression
        # and no-replace publication then use our private immutable copy.
        with snapshot_guard():
            ensure_runtime_data_dirs()
            inventory = file_inventory()
            total_bytes = sum(os.path.getsize(path) for path, _ in inventory)
            from dlms.services.storage_health import require_capacity
            db_bytes = os.path.getsize(db_path) if os.path.isfile(db_path) else 0
            if os.path.isfile(str(db_path) + "-wal"):
                db_bytes += os.path.getsize(str(db_path) + "-wal")
            # Enough for the copied snapshot plus ZIP even on one filesystem.
            needed = int(2 * (total_bytes + db_bytes) * 1.02)
            require_capacity(backup_folder, needed)
            require_capacity(tempfile.gettempdir(), needed)
            snapshot = tempfile.mkdtemp(prefix="dlms-backup-snapshot-")
            db_temp = None
            if os.path.isfile(db_path):
                db_temp = os.path.join(snapshot, "results.db")
                with ExitStack() as connections:
                    src_conn = sqlite_module.connect(db_path)
                    connections.callback(src_conn.close)
                    dst_conn = sqlite_module.connect(db_temp)
                    connections.callback(dst_conn.close)
                    deadline = time.monotonic() + 30
                    def progress(_status, _remaining, _total):
                        if time.monotonic() >= deadline:
                            raise SnapshotConsistencyError("Database snapshot could not finish; retry after current saves complete.")
                    src_conn.backup(dst_conn, pages=128, progress=progress, sleep=0.025)
                total_bytes += os.path.getsize(db_temp)
            captured = []
            for full, rel in inventory:
                destination = os.path.join(snapshot, *rel.split("/"))
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                shutil.copyfile(full, destination)
                captured.append((destination, rel))
            if validate_snapshot is not None:
                validate_snapshot(snapshot)
            # Uncertain publication remains available for established recovery;
            # it must not become a successful-looking portable snapshot.
            journals = Path(snapshot, ".quiz_publications")
            if journals.exists() and (any(journals.glob("publication_*.json*"))
                    or any(journals.glob("study_edit_*")) or any(journals.glob(".studyedit-scratch-*"))):
                raise SnapshotConsistencyError("Quiz publication recovery is pending. Restart DLMS to retry recovery before taking a backup.")
            included_roots = sorted({rel.split("/", 1)[0] for _, rel in captured} | ({"results.db"} if db_temp else set()))
            manifest = {
                "schema_version": backup_schema_version,
                "kind": "dlms-portable-backup",
                "created_at": now().astimezone().isoformat(timespec="seconds"),
                "dlms_version": app_version,
                "platform": sys.platform if platform is None else platform,
                "data_root_name": os.path.basename(os.path.normpath(app_data_dir)) or "DLMS",
                "file_count": len(captured) + (1 if db_temp else 0),
                "total_uncompressed_bytes": total_bytes,
                "included_roots": included_roots,
                # These are representative exclusions, not a restorable-file
                # allowlist. Root ownership markers and atomic working files
                # are also omitted by the live inventory policy.
                "excluded_runtime_paths": [
                    ".restore_operations/", ".secret_key", "backups/", "uploads/",
                    "content_pack_staging/", "external_ai_drafts/", "static/logos/_temp/",
                    "results.db-wal", "results.db-shm", "results.db-journal",
                ],
                "summary": summary(),
            }
        fd, temp_path = tempfile.mkstemp(prefix=".dlms-backup-", suffix=".zip.tmp", dir=backup_folder)
        os.close(fd)
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            archive.writestr(backup_manifest, json.dumps(manifest, indent=2, ensure_ascii=False))
            for full, rel in captured:
                archive.write(full, backup_data_prefix + rel)
            if db_temp:
                archive.write(db_temp, backup_data_prefix + "results.db")

        # Qualify the actual bytes, including manifest and ZIP overhead, using
        # the same validator as restore. Never publish an incompatible backup.
        if os.path.getsize(temp_path) > restore_upload_max_bytes:
            raise BackupRestoreLimitError("Backup exceeds the restore upload limit")
        validate_restore_archive(temp_path)
        with open(temp_path, "r+b") as handle:
            os.fsync(handle.fileno())
        # A hard link publishes complete bytes atomically and refuses to replace
        # an existing snapshot. Both names are on the same filesystem. If this
        # filesystem cannot support that guarantee, fail safely rather than
        # expose a partially copied backup or overwrite an older one.
        for _ in range(32):
            filename = f"DLMS-backup-{stamp}-{safe_label}-{uuid.uuid4().hex}.zip"
            final_path = os.path.join(backup_folder, filename)
            try:
                os.link(temp_path, final_path)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("Unable to reserve a distinct backup filename")
        json_files._fsync_json_directory(backup_folder)
        return final_path, manifest
    finally:
        if snapshot:
            shutil.rmtree(snapshot, ignore_errors=True)
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def safe_backup_member_name(name):
    raw = str(name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:/", raw):
        raise ValueError("Backup contains an absolute or empty path")
    parts = [p for p in raw.split("/") if p not in {"", "."}]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("Backup contains an unsafe relative path")
    return "/".join(parts)


def validate_dlms_backup(
    zip_path,
    *,
    backup_manifest,
    backup_data_prefix,
    backup_schema_version,
    max_files,
    max_uncompressed,
    max_compressed,
    max_single_file,
    max_compression_ratio,
    ratio_min_uncompressed,
    rel_is_excluded,
    safe_member_name=safe_backup_member_name,
):
    """Validate archive structure, CRCs, limits, and the DLMS backup manifest."""
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("Selected file is not a valid ZIP archive")

    total_size = 0
    total_compressed = 0
    file_count = 0
    seen = set()
    data_members = []
    data_roots = {}

    with zipfile.ZipFile(zip_path, "r") as archive:
        manifest_member = None
        infos = archive.infolist()
        if len(infos) > max_files:
            raise BackupRestoreLimitError(f"Backup contains more than {max_files} members")

        for info in infos:
            normalized = safe_member_name(info.filename)
            key = normalized.casefold()
            if key in seen:
                raise ValueError(f"Backup contains duplicate path: {normalized}")
            seen.add(key)

            unix_mode = (info.external_attr >> 16) & 0xFFFF
            unix_type = unix_mode & 0o170000
            if unix_type == 0o120000:
                raise ValueError(f"Backup contains a symbolic link: {normalized}")
            if unix_type not in {0, 0o040000, 0o100000}:
                raise ValueError(f"Backup contains an unsupported special file: {normalized}")
            # DLMS produces Deflate ZIPs; Stored is also portable. Refuse other
            # methods before any decompression (including CRC verification),
            # because supported Python runtimes differ in bounded decoding.
            if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise ValueError("Backup contains an unsupported compression method")
            if normalized.startswith(backup_data_prefix):
                rel = normalized[len(backup_data_prefix):]
                if rel:
                    root = rel.split("/", 1)[0]
                    root_key = root.casefold()
                    previous = data_roots.setdefault(root_key, root)
                    if previous != root:
                        raise ValueError(
                            "Backup contains case-colliding top-level roots: "
                            f"{previous} and {root}"
                        )
            if info.is_dir():
                continue

            file_count += 1
            uncompressed_size = int(info.file_size or 0)
            compressed_size = int(info.compress_size or 0)
            if uncompressed_size < 0 or compressed_size < 0:
                raise ValueError(f"Backup contains invalid member sizes: {normalized}")
            total_size += uncompressed_size
            total_compressed += compressed_size
            if file_count > max_files:
                raise BackupRestoreLimitError(f"Backup contains more than {max_files} files")
            if compressed_size > max_compressed or total_compressed > max_compressed:
                raise BackupRestoreLimitError("Backup compressed data exceeds the permitted restore safety limit")
            if uncompressed_size > max_single_file:
                raise BackupRestoreLimitError(f"Backup contains an oversized single file: {normalized}")
            if total_size > max_uncompressed:
                raise BackupRestoreLimitError("Backup expands beyond the permitted restore safety limit")
            if uncompressed_size >= ratio_min_uncompressed:
                if compressed_size == 0 or uncompressed_size / compressed_size > max_compression_ratio:
                    raise BackupRestoreLimitError(f"Backup member has a suspicious compression ratio: {normalized}")

            if normalized == backup_manifest:
                manifest_member = info
                continue
            if not normalized.startswith(backup_data_prefix):
                raise ValueError(f"Unexpected file outside DLMS_DATA/: {normalized}")
            rel = normalized[len(backup_data_prefix):]
            if not rel:
                continue
            if rel_is_excluded(rel):
                raise ValueError(f"Backup attempts to restore a protected runtime path: {rel}")
            data_members.append((info, rel))

        if total_size >= ratio_min_uncompressed:
            if total_compressed == 0 or total_size / total_compressed > max_compression_ratio:
                raise BackupRestoreLimitError("Backup has a suspicious overall compression ratio")

        if manifest_member is None:
            raise ValueError("Backup is missing DLMS_BACKUP_MANIFEST.json")

        # CRC validation decompresses archive members. It must remain after all
        # central-directory path, type, count, size, and expansion checks.
        try:
            bad_crc = archive.testzip()
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise ValueError(f"Backup integrity check failed: {exc}") from exc
        if bad_crc:
            raise ValueError(f"Backup integrity check failed near {bad_crc}")

        try:
            manifest = json.loads(archive.read(manifest_member).decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Backup manifest is not valid JSON: {exc}") from exc

        if not isinstance(manifest, dict):
            raise ValueError("Backup manifest must be a JSON object")
        if manifest.get("kind") != "dlms-portable-backup":
            raise ValueError("This ZIP is not a DLMS portable backup")
        if int(manifest.get("schema_version", 0)) != backup_schema_version:
            raise ValueError(f"Unsupported backup schema_version {manifest.get('schema_version')!r}")

        declared_count = manifest.get("file_count")
        if isinstance(declared_count, int) and declared_count != len(data_members):
            raise ValueError("Backup manifest file count does not match archive contents")

    return {
        "manifest": manifest,
        "file_count": len(data_members),
        "uncompressed_bytes": sum(int(info.file_size or 0) for info, _ in data_members),
        "members": [(info.filename, rel) for info, rel in data_members],
    }


# Extract only entries approved by validation, and only into an empty staging directory.
def extract_validated_backup(
    zip_path,
    target_root,
    report,
    *,
    backup_data_prefix,
    safe_member_name=safe_backup_member_name,
):
    os.makedirs(target_root, exist_ok=True)
    if os.listdir(target_root):
        raise ValueError("Restore staging directory is not empty")
    real_root = os.path.realpath(target_root)
    allowed = {name for name, _ in report.get("members", [])}
    with zipfile.ZipFile(zip_path, "r") as archive:
        for info in archive.infolist():
            if info.filename not in allowed or info.is_dir():
                continue
            normalized = safe_member_name(info.filename)
            rel = normalized[len(backup_data_prefix):]
            target = os.path.realpath(os.path.join(target_root, rel))
            if target != real_root and not target.startswith(real_root + os.sep):
                raise ValueError("Backup extraction path escapes the restore staging directory")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _reject_newer_backup_database(conn, core_db_schema, sqlite_schema_version):
    """Read the ordinary version marker only; never run a newer schema's programs."""
    from dlms.persistence.schema_programs import sql_tokens
    from dlms.services.restore import RestoreFutureSchemaError

    conn.execute("PRAGMA trusted_schema = OFF")
    catalog = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    if not core_db_schema.keys() <= catalog.keys() or not catalog.get("schema_meta"):
        return
    expected = """
        CREATE TABLE schema_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            version INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """
    if sql_tokens(catalog["schema_meta"]) != sql_tokens(expected):
        return
    versions = conn.execute("SELECT id, version FROM main.schema_meta LIMIT 2").fetchall()
    if (len(versions) == 1 and versions[0][0] == 1
            and type(versions[0][1]) is int and versions[0][1] > sqlite_schema_version):
        raise RestoreFutureSchemaError("Backup results database declares a newer schema")


def validate_restored_sqlite(
    path,
    relative_path="results.db",
    *,
    core_db_schema,
    sqlite_module=sqlite3,
):
    """Validate a restored DLMS database without running writable migrations."""
    try:
        uri = Path(os.path.abspath(path)).as_uri() + "?mode=ro"
        conn = sqlite_module.connect(uri, uri=True)
    except sqlite_module.Error as exc:
        raise ValueError(f"{relative_path} is not a readable SQLite database") from exc
    try:
        from dlms.persistence.schema_programs import validate_schema_programs
        if relative_path == "results.db":
            from dlms.persistence.database import DLMS_SCHEMA_VERSION
            _reject_newer_backup_database(conn, core_db_schema, DLMS_SCHEMA_VERSION)
        validate_schema_programs(conn)
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        if integrity_rows != [("ok",)]:
            detail = str(integrity_rows[0][0]) if integrity_rows else "no result"
            raise ValueError(f"{relative_path} failed SQLite integrity_check: {detail[:160]}")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()}
        for table, required_columns in core_db_schema.items():
            if table not in tables:
                raise ValueError(f"{relative_path} is missing required table {table}")
            columns = {row[1] for row in conn.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()}
            missing = sorted(required_columns - columns)
            if missing:
                raise ValueError(
                    f"{relative_path} table {table} is missing required column(s): {', '.join(missing)}"
                )
    except sqlite_module.DatabaseError as exc:
        raise ValueError(f"{relative_path} is corrupt or not a DLMS SQLite database") from exc
    finally:
        conn.close()
    return {"path": relative_path, "integrity": "ok", "schema": "compatible"}


def validate_restored_json(
    path,
    relative_path,
    *,
    critical_json_types,
    raster_image_formats,
    canonical_law_case_id,
):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{relative_path} is not valid JSON") from exc

    normalized = relative_path.replace("\\", "/")
    expected_type = critical_json_types.get(normalized)
    if expected_type is not None and not isinstance(value, expected_type):
        kind = "object" if expected_type is dict else "list"
        raise ValueError(f"{relative_path} must contain a JSON {kind}")
    if normalized == "config/portal.json" and isinstance(value, dict):
        for key in ("title", "theme", "background_image"):
            if key in value and value[key] is not None and not isinstance(value[key], str):
                raise ValueError(f"config/portal.json field {key} has an incompatible value")
        background = value.get("background_image")
        if background and (
            os.path.basename(background) != background
            or os.path.splitext(background)[1].lower() not in raster_image_formats
        ):
            raise ValueError("config/portal.json background_image is not a safe raster filename")
    elif normalized == "config/quizzes.json" and isinstance(value, list):
        if any(not isinstance(item, dict) for item in value):
            raise ValueError("config/quizzes.json entries must be objects")
        for item in value:
            for key in ("title", "html", "logo", "folder"):
                if key in item and item[key] is not None and not isinstance(item[key], str):
                    raise ValueError(f"config/quizzes.json field {key} has an incompatible value")
            quiz_html = item.get("html")
            if quiz_html and (os.path.basename(quiz_html) != quiz_html or not quiz_html.lower().endswith(".html")):
                raise ValueError("config/quizzes.json contains an unsafe quiz HTML filename")
            logo = item.get("logo")
            if logo and (
                os.path.basename(logo) != logo
                or os.path.splitext(logo)[1].lower() not in raster_image_formats
            ):
                raise ValueError("config/quizzes.json contains an unsafe logo filename")
    elif normalized == "config/law.json" and isinstance(value, dict):
        for key in ("cases", "folders"):
            if key in value and not isinstance(value[key], list):
                raise ValueError(f"config/law.json field {key} must be a list")
        seen_case_ids = set()
        for case in value.get("cases", []):
            if not isinstance(case, dict):
                raise ValueError("config/law.json case entries must be objects")
            case_id = case.get("id")
            if canonical_law_case_id(case_id) != case_id:
                raise ValueError("config/law.json contains a noncanonical Law case ID")
            if case_id in seen_case_ids:
                raise ValueError("config/law.json contains a duplicate Law case ID")
            seen_case_ids.add(case_id)
    elif normalized.startswith("law/cases/") and normalized.endswith(".json"):
        if not isinstance(value, dict):
            raise ValueError(f"{relative_path} must contain a JSON object")
        case_id = value.get("id")
        if canonical_law_case_id(case_id) != case_id:
            raise ValueError(f"{relative_path} contains a noncanonical Law case ID")
    return value


def validate_restored_law_imports(
    staged_data_root,
    *,
    canonical_law_import_filename,
):
    """Require restored raw Law imports to be canonical top-level files."""
    imports_root = os.path.join(staged_data_root, "law", "imports")
    if not os.path.lexists(imports_root):
        return []
    if os.path.islink(imports_root) or not os.path.isdir(imports_root):
        raise ValueError("Restored Law imports path is not a safe directory")

    validated = []
    with os.scandir(imports_root) as entries:
        for entry in entries:
            relative_path = f"law/imports/{entry.name}"
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                raise ValueError(
                    "Restored Law imports must contain only top-level files"
                )
            if canonical_law_import_filename(entry.name) != entry.name:
                raise ValueError(
                    f"Restored Law import has a noncanonical filename: {relative_path}"
                )
            validated.append(relative_path)
    return sorted(validated, key=str.casefold)


def validate_restored_browser_data(
    staged_data_root,
    *,
    browser_served_data_extensions,
):
    """Allow only the runtime JSON and parser logs served beneath /data."""
    data_root = os.path.join(staged_data_root, "data")
    if not os.path.lexists(data_root):
        return []
    if os.path.islink(data_root) or not os.path.isdir(data_root):
        raise ValueError("Restored browser data path is not a safe directory")

    validated = []
    for current_root, _dirs, filenames in os.walk(data_root, followlinks=False):
        for filename in filenames:
            path = os.path.join(current_root, filename)
            relative_path = os.path.relpath(path, staged_data_root).replace("\\", "/")
            extension = os.path.splitext(filename)[1].lower()
            if extension not in browser_served_data_extensions:
                allowed = ", ".join(sorted(browser_served_data_extensions))
                raise ValueError(
                    f"Unsafe restored browser-served file {relative_path}: "
                    f"only {allowed} files are supported beneath data/"
                )
            validated.append(relative_path)
    return sorted(validated, key=str.casefold)


def normalize_restored_portal_custom_ai_url(
    staged_data_root,
    *,
    validate_restored_json,
    validate_custom_ai_url,
    atomic_write_json,
):
    """Clear an unsafe optional AI URL without rejecting an otherwise safe backup."""
    portal_path = os.path.join(staged_data_root, "config", "portal.json")
    if not os.path.exists(portal_path):
        return {"status": "absent"}
    portal = validate_restored_json(portal_path, "config/portal.json")
    if "ai_custom_url" not in portal:
        return {"status": "absent"}

    raw_url = portal.get("ai_custom_url")
    try:
        safe_url = validate_custom_ai_url(raw_url)
        status = "valid"
    except ValueError:
        safe_url = ""
        status = "normalized"

    if raw_url != safe_url:
        status = "normalized"
        portal["ai_custom_url"] = safe_url
        atomic_write_json(portal_path, portal, indent=4, expected_type=dict)
    return {"status": status}


# Check restored files as data before allowing the staged profile to become live.
def validate_restored_assets(
    staged_data_root,
    *,
    raster_image_formats,
    passive_pack_image_extensions,
    decode_raster_image,
    validate_staged_content_pack,
):
    validated = []
    for relative_root, extensions in [
        ("static/bg", raster_image_formats),
        ("static/logos", raster_image_formats),
        ("quiz_assets", passive_pack_image_extensions),
        ("image_builder_drafts", passive_pack_image_extensions),
    ]:
        root = os.path.join(staged_data_root, *relative_root.split("/"))
        if not os.path.isdir(root):
            continue
        # Only static/logos/_temp is excluded by the portable archive path
        # policy. A nested directory with the same name is ordinary saved
        # content and must pass the same image validation as its siblings.
        for current_root, _dirs, filenames in os.walk(root, followlinks=False):
            for filename in filenames:
                path = os.path.join(current_root, filename)
                relative_path = os.path.relpath(path, staged_data_root).replace("\\", "/")
                try:
                    decode_raster_image(path, extensions)
                except ValueError as exc:
                    raise ValueError(f"Unsafe restored image asset {relative_path}: {exc}") from exc
                validated.append(relative_path)

    packs_root = os.path.join(staged_data_root, "content_packs")
    if os.path.isdir(packs_root):
        for name in sorted(os.listdir(packs_root), key=str.casefold):
            pack_root = os.path.join(packs_root, name)
            if not os.path.isdir(pack_root):
                raise ValueError(f"Content Pack entry {name} is not a directory")
            result = validate_staged_content_pack(pack_root)
            if not result.get("valid"):
                details = "; ".join(result.get("errors") or ["invalid Content Pack"])
                raise ValueError(f"Restored Content Pack {name} is invalid: {details}")
    return validated


def validate_backup_manifest_semantics(
    manifest,
    staged_data_root,
    *,
    backup_schema_version,
):
    if not isinstance(manifest, dict):
        raise ValueError("Backup manifest must be a JSON object")
    if manifest.get("kind") != "dlms-portable-backup":
        raise ValueError("Backup manifest kind is incompatible with DLMS")
    schema_version = manifest.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != backup_schema_version
    ):
        raise ValueError(f"Unsupported backup schema_version {manifest.get('schema_version')!r}")
    for field, expected in (("created_at", str), ("dlms_version", str), ("included_roots", list), ("summary", dict)):
        if field in manifest and not isinstance(manifest[field], expected):
            raise ValueError(f"Backup manifest field {field} has an incompatible value")
    if (
        "file_count" not in manifest
        or not isinstance(manifest["file_count"], int)
        or isinstance(manifest["file_count"], bool)
        or manifest["file_count"] < 0
    ):
        raise ValueError("Backup manifest file_count is missing or invalid")
    if isinstance(manifest.get("included_roots"), list):
        declared = manifest["included_roots"]
        if any(not isinstance(item, str) or not item or "/" in item or "\\" in item for item in declared):
            raise ValueError("Backup manifest included_roots contains an invalid root")
        actual = sorted(os.listdir(staged_data_root), key=str.casefold)
        declared_keys = [item.casefold() for item in declared]
        actual_keys = [item.casefold() for item in actual]
        if len(declared_keys) != len(set(declared_keys)):
            raise ValueError("Backup manifest included_roots contains duplicate roots")
        if len(actual_keys) != len(set(actual_keys)):
            raise ValueError("Restored data contains case-colliding top-level roots")
        if set(declared_keys) != set(actual_keys):
            raise ValueError("Backup manifest included_roots does not match restored data")


class SnapshotConsistencyError(ValueError):
    """A safe public diagnostic for incomplete cross-store backup content."""


def _validate_question_content(conn, quiz_id, payload):
    """Compare persisted representations without imposing grading readiness.

    Older columns/defaults and label-ordered legacy choices are supported. This
    is a read-only consistency check, not a serializer or content repair.
    """
    choice_columns = {row[1] for row in conn.execute("PRAGMA table_info(choices)")}
    order = "choice_order, label, id" if "choice_order" in choice_columns else "label, id"
    questions = conn.execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY question_number, id", (quiz_id,)).fetchall()
    for ordinal, (record, item) in enumerate(zip(questions, payload), 1):
        row = dict(record)
        def fail(reason):
            raise SnapshotConsistencyError(f"Backup quiz ID {quiz_id}, question {ordinal}: saved file and database disagree ({reason}). No content was changed.")
        if not isinstance(item, dict):
            fail("question structure")
        choices = [dict(r) for r in conn.execute(f"SELECT * FROM choices WHERE question_id=? ORDER BY {order}", (row['id'],))]
        kind = item.get('type') or 'choice'
        text = item.get('question') or item.get('text') or ''
        db_kind = row.get('question_type') or 'choice'
        if kind == 'hotspot':
            # This is the explicit Study Pack representation, not an exemption
            # for arbitrary mismatched records. Geometry exists only in JSON.
            expected = [('A', item.get('target_label'), True)]
            actual = [(c['label'], c['text'], bool(c['is_correct'])) for c in choices]
            if db_kind != 'choice' or row['question_text'] != text + ' [Image hotspot]' or actual != expected:
                fail("image hotspot surrogate")
            continue
        if kind != db_kind or text != (row['question_text'] or ''):
            fail("question type or text")
        if 'explanation' in row and (item.get('explanation') or '') != (row['explanation'] or ''):
            fail("explanation")
        if kind == 'matching':
            pairs = [dict(r) for r in conn.execute("SELECT * FROM matching_pairs WHERE question_id=? ORDER BY pair_order, id", (row['id'],))]
            raw_pairs = item.get('pairs', [])
            if not isinstance(raw_pairs, list) or any(not isinstance(p, dict) for p in raw_pairs):
                fail("matching pairs")
            if [(p.get('left',''), p.get('right','')) for p in raw_pairs] != [(p['left_text'], p['right_text']) for p in pairs]:
                fail("matching pair content/order")
            if 'matching_round_size' in row and item.get('round_size') != row['matching_round_size']:
                fail("matching round size")
            if 'matching_direction' in row and (item.get('direction') or 'term_to_definition') != (row['matching_direction'] or 'term_to_definition'):
                fail("matching direction")
        else:
            raw_choices = item.get('choices', [])
            if not isinstance(raw_choices, list) or any(not isinstance(c, dict) for c in raw_choices):
                fail("choices")
            # Legacy runtime artifacts may omit flags and carry a correct-label
            # list instead. Never derive one duplicate label's flag from another.
            positioned = 'choice_order' in choice_columns and all(c['choice_order'] is not None for c in choices)
            def matches(stored, runtime):
                return (stored['label'] == runtime.get('label') and
                        stored['text'] == runtime.get('text') and
                        ('is_correct' not in runtime or bool(stored['is_correct']) == bool(runtime['is_correct'])))
            if positioned:
                valid = len(choices) == len(raw_choices) and all(matches(c, r) for c, r in zip(choices, raw_choices))
            else:
                # Old artifacts can use a different order. Match explicit flags
                # first, preserving multiplicity; omitted flags cannot hide a
                # contradiction in another choice with the same label/text.
                remaining = list(choices)
                valid = len(remaining) == len(raw_choices)
                for runtime in sorted(raw_choices, key=lambda c: 'is_correct' not in c):
                    match = next((i for i, stored in enumerate(remaining) if matches(stored, runtime)), None)
                    if match is None:
                        valid = False
                        break
                    remaining.pop(match)
            if not valid:
                fail("choice labels, text, order or correctness")
            if 'correct' in item:
                correct = item['correct']
                if not isinstance(correct, list) or any(not isinstance(c, str) for c in correct) or set(correct) != {c['label'] for c in choices if c['is_correct']}:
                    fail("correct-answer references")
        if 'media_json' in row:
            try:
                stored_media = json.loads(row['media_json'] or '{}')
            except ValueError:
                fail("media metadata")
            media = item.get('media') or {key:item[key] for key in ('image_url','image_alt','image_edits','image_source') if item.get(key) is not None}
            if not isinstance(media, dict):
                fail("media metadata")
            media = dict(media)
            for key in ('source_number', 'composition_sources'):
                if item.get(key) is not None:
                    media[key] = item[key]
            if media != stored_media:
                fail("media metadata")


def validate_quiz_relationships(root):
    """Check active Library references; preserve DB-only history and payloads.

    HTML is derived and rebuilt on restore. Runtime hotspot JSON intentionally
    differs from its database grading surrogate; content is never regenerated
    or normalized here. Existing file/schema validators run first on restore.
    """
    # A portable archive must never import an unresolved inline-edit operation.
    from .study_edit_recovery import pending, scratch_pending, MESSAGE
    if pending(Path(root, ".quiz_publications")) or scratch_pending(Path(root, ".quiz_publications")):
        raise SnapshotConsistencyError(MESSAGE)
    registry = Path(root, "config", "quizzes.json")
    if not registry.exists():
        return {"registered": 0, "legacy_without_id": 0}
    entries = json.loads(registry.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise SnapshotConsistencyError("Backup Library registry is not a list.")
    from dlms.rendering.quiz_artifacts import _quiz_artifact_names
    database = Path(root, "results.db")
    if not database.is_file():
        raise SnapshotConsistencyError("Backup is missing its quiz database.")
    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        quiz_ids = {row[0] for row in conn.execute("SELECT id FROM quizzes")}
        counts = dict(conn.execute("SELECT quiz_id, COUNT(*) FROM questions GROUP BY quiz_id"))
        checked = legacy = 0
        for entry in entries:
            if not isinstance(entry, dict):
                raise SnapshotConsistencyError("Backup Library entries must be objects.")
            raw_id = entry.get("id")
            quiz_id = None
            if raw_id is not None:
                try:
                    if isinstance(raw_id, bool) or str(int(raw_id)) != str(raw_id) or int(raw_id) <= 0:
                        raise ValueError()
                    quiz_id = int(raw_id)
                except (ValueError, TypeError):
                    raise SnapshotConsistencyError("Backup Library contains an invalid quiz ID.") from None
                if quiz_id not in quiz_ids:
                    raise SnapshotConsistencyError(f"Backup contains incomplete quiz data (quiz ID {quiz_id}): the Library entry has no database record.")
            if not entry.get("html"):
                # Legacy metadata without a saved page is retained as before.
                continue
            try:
                _html, name = _quiz_artifact_names(entry, basename=os.path.basename)
                payload_path = Path(root, "data", name)
                if payload_path.is_symlink() or not payload_path.is_file():
                    raise ValueError()
                payload = json.loads(payload_path.read_text(encoding="utf-8"))
                if not isinstance(payload, list):
                    raise ValueError()
            except (ValueError, OSError, TypeError):
                label = f"quiz ID {quiz_id}" if quiz_id else "legacy quiz"
                raise SnapshotConsistencyError(f"Backup contains incomplete quiz data ({label}): the Library entry has no readable question file.") from None
            if quiz_id is not None and len(payload) != counts.get(quiz_id, 0):
                raise SnapshotConsistencyError(f"Backup contains incomplete quiz data (quiz ID {quiz_id}): question counts disagree between the saved file and database.")
            if quiz_id is not None:
                _validate_question_content(conn, quiz_id, payload)
            checked += 1
            legacy += quiz_id is None
        return {"registered": checked, "legacy_without_id": legacy}
    finally:
        conn.close()


def validate_staged_backup_semantics(
    staged_data_root,
    manifest,
    *,
    validate_manifest_semantics,
    validate_restored_sqlite,
    validate_restored_json,
    validate_restored_browser_data,
    normalize_restored_portal_custom_ai_url,
    validate_restored_assets,
    validate_restored_law_imports,
):
    """Validate extracted backup data completely before any live-data mutation."""
    if not os.path.isdir(staged_data_root):
        raise ValueError("Backup staging data is missing")
    validate_manifest_semantics(manifest, staged_data_root)

    json_files = []
    sqlite_files = []
    for current_root, dirs, filenames in os.walk(staged_data_root, followlinks=False):
        for dirname in dirs:
            if os.path.islink(os.path.join(current_root, dirname)):
                raise ValueError("Backup staging contains an unexpected symbolic link")
        for filename in filenames:
            path = os.path.join(current_root, filename)
            relative_path = os.path.relpath(path, staged_data_root).replace("\\", "/")
            if os.path.islink(path):
                raise ValueError(f"Backup staging contains an unexpected symbolic link: {relative_path}")
            extension = os.path.splitext(filename)[1].lower()
            if extension in {".db", ".sqlite", ".sqlite3"}:
                sqlite_files.append(validate_restored_sqlite(path, relative_path))
            elif extension == ".json":
                validate_restored_json(path, relative_path)
                json_files.append(relative_path)

    if not any(item["path"] == "results.db" for item in sqlite_files):
        raise ValueError("Backup is missing required DLMS database results.db")

    quiz_relationships = validate_quiz_relationships(staged_data_root)
    browser_data = validate_restored_browser_data(staged_data_root)
    portal_config = normalize_restored_portal_custom_ai_url(staged_data_root)
    assets = validate_restored_assets(staged_data_root)
    law_imports = validate_restored_law_imports(staged_data_root)
    return {
        "status": "valid",
        "sqlite": sqlite_files,
        "json_files": json_files,
        "browser_data": browser_data,
        "quiz_relationships": quiz_relationships,
        "portal_config": portal_config,
        "assets": assets,
        "law_imports": law_imports,
        "compatibility": "schema-version-1; optional descriptive manifest fields may be absent",
    }


def restore_staging_dir(token, *, token_pattern, restore_staging_folder):
    if not token_pattern.fullmatch(str(token or "")):
        raise ValueError("Invalid restore token")
    return os.path.join(restore_staging_folder, token)


def create_backup_restore_stage(stage_dir):
    os.makedirs(stage_dir, exist_ok=False)


def stage_backup_restore(
    upload,
    token,
    *,
    stage_dir,
    upload_max_bytes,
    bounded_save_upload,
    validate_backup,
    extract_backup,
    validate_semantics,
    atomic_write_json,
    staging_state_filename,
    staging_marker,
    staging_version,
    now=datetime.now,
):
    """Validate one uploaded archive entirely inside a helper-owned stage."""
    upload_path = os.path.join(stage_dir, "restore.zip")
    try:
        bounded_save_upload(upload, upload_path, upload_max_bytes, "Backup ZIP")
        report = validate_backup(upload_path)
        from dlms.services.storage_health import require_capacity
        require_capacity(stage_dir, 2 * report["uncompressed_bytes"])
        semantic_root = os.path.join(stage_dir, "semantic_check")
        extract_backup(upload_path, semantic_root, report)
        try:
            semantic_result = validate_semantics(semantic_root, report["manifest"])
        finally:
            shutil.rmtree(semantic_root, ignore_errors=True)
        with open(os.path.join(stage_dir, "report.json"), "w", encoding="utf-8") as handle:
            saved_report = {key: value for key, value in report.items() if key != "members"}
            saved_report["semantic_validation"] = semantic_result
            json.dump(saved_report, handle, indent=2)
        atomic_write_json(
            os.path.join(stage_dir, staging_state_filename),
            {
                "marker": staging_marker,
                "schema_version": staging_version,
                "token": token,
                "created_at": now().astimezone().isoformat(timespec="seconds"),
            },
            expected_type=dict,
        )
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    return report, semantic_result
