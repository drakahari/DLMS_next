"""Offline schema-14 admission and verified pre-upgrade portable backup.

Original requires an explicit migration-only command with all old writers
stopped. Managed Desktop may migrate only in its protected Local backend.
Neither the ordinary app startup nor restore replay may migrate live old data.
"""
from contextlib import contextmanager, closing, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import stat
import sys
import tempfile
import zipfile

from . import database, profile_snapshot
from .json_files import _atomic_write_text

SCHEMA = 14
_ORIGINAL_PORT = 9001
MARKER_NAME = ".dlms-data-root"
PENDING_MESSAGE = (
    "History upgrade stopped: this profile has older or uncertain recovery evidence. "
    "Keep all backups and recovery files. Reopen it with the previous DLMS version, "
    "settle pending saves/restores, close it normally, then retry the upgrade."
)
CURRENT_RECOVERY_MESSAGE = (
    "Current DLMS recovery needs inspection. Keep the existing files and safety backup; "
    "do not replace the database or run an older application against this profile."
)
OFFLINE_MESSAGE = (
    "This profile needs an offline history upgrade. Stop every previous DLMS service, "
    "Original/WSGI worker and Local app using this profile. Then run the new Original "
    "with --upgrade-history-offline against the same data root. It makes a verified "
    "portable backup, upgrades the database, and exits. Restart normally afterward."
)
DESKTOP_MESSAGE = (
    "Local history upgrade could not safely complete. Your previous-version data and "
    "recovery evidence were retained. Close DLMS, settle pending work with the previous "
    "Desktop version, check backup space, then reopen. Server mode remains separate."
)
# Shared portable format (unchanged by database schema 14).
BACKUP_MANIFEST = "DLMS_BACKUP_MANIFEST.json"
BACKUP_DATA_PREFIX = "DLMS_DATA/"
BACKUP_SCHEMA_VERSION = 1
BACKUP_MAX_BYTES = 2 * 1024**3
BACKUP_UPLOAD_MAX_BYTES = 1024**3
EXCLUDED_TOP_LEVEL = {".restore_operations", "backups", "uploads", "content_pack_staging", "external_ai_drafts"}
_desktop_authority = None


class UpgradeRequired(RuntimeError):
    """No live mutation or normal profile startup is authorized."""


def resolve_root(app_name="DLMS"):
    override = os.getenv("QUIZAPP_DATA_DIR")
    if override:
        return Path(os.path.abspath(os.path.expanduser(override)))
    if sys.platform == "win32":
        base = os.getenv("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.getenv("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(os.path.abspath(os.path.expanduser(os.path.join(base, app_name))))


def _regular(path):
    if path.is_symlink():
        raise UpgradeRequired("History upgrade found a linked data or recovery file; original retained.")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise UpgradeRequired("History upgrade requires private regular data/recovery files.")
    return info


def _marker(root, *, required=False):
    path = Path(root) / MARKER_NAME
    if not os.path.lexists(path):
        if required:
            raise UpgradeRequired("History upgrade requires a verified owned DLMS data folder. Open and close the previous version first.")
        return None
    _regular(path)
    if path.stat().st_size > 8192:
        raise UpgradeRequired("DLMS data-root marker needs inspection.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or value.get("marker") != "dlms-application-data-root"
                or value.get("version") != 1 or value.get("application") != "DLMS"
                or ("history_schema" in value and value["history_schema"] != SCHEMA)):
            raise ValueError("marker")
        return value
    except (OSError, ValueError, TypeError) as exc:
        raise UpgradeRequired("DLMS data-root marker needs inspection.") from exc


def seal(root):
    """Publish only after a verified schema-14 DB commit; retain ownership."""
    root = Path(root)
    value = _marker(root, required=True)
    if value.get("history_schema") == SCHEMA:
        return
    value["history_schema"] = SCHEMA
    _atomic_write_text(str(root / MARKER_NAME), json.dumps(value, indent=2) + "\n")
    if _marker(root, required=True).get("history_schema") != SCHEMA:
        raise UpgradeRequired("History upgrade completed but its marker could not be verified. Keep the safety backup and retry startup.")


def _children(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise UpgradeRequired(PENDING_MESSAGE)
    return tuple(path.iterdir()) if path.exists() else ()


def _pending(root):
    root = Path(root)
    return any(_children(root / label) for label in (".quiz_publications", ".restore_operations"))


def _old_pending(root):
    root=Path(root)
    backups=root/"backups"
    if backups.is_symlink() or (backups.exists() and not backups.is_dir()):
        raise UpgradeRequired(PENDING_MESSAGE)
    return _pending(root) or bool(_children(backups/"restore_staging"))


def _fingerprint(path):
    info = _regular(path)
    fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0))
    with os.fdopen(fd,"rb") as handle:
        descriptor=os.fstat(handle.fileno())
        if (descriptor.st_dev,descriptor.st_ino)!=(info.st_dev,info.st_ino) or not stat.S_ISREG(descriptor.st_mode):
            raise UpgradeRequired("Profile file identity changed during verification.")
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    later = _regular(path)
    keys = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
    if tuple(getattr(info,k) for k in keys) != tuple(getattr(later,k) for k in keys):
        raise UpgradeRequired("Profile changed during offline verification. Stop all old DLMS writers and retry.")
    return (*[getattr(info,k) for k in keys], digest)


def _source_signatures(root):
    files = {}
    for name in ("results.db", "results.db-wal", "results.db-shm", "results.db-journal"):
        path = Path(root) / name
        if os.path.lexists(path):
            files[name] = _fingerprint(path)
    return files


@contextmanager
def private_database(root):
    """Inspect an exact private copy; SQLite may recover/checkpoint it, never the source."""
    from dlms.services.storage_health import require_capacity
    root = Path(root)
    before = _source_signatures(root)
    if "results.db" not in before:
        raise UpgradeRequired("The expected profile database is missing.")
    require_capacity(tempfile.gettempdir(), sum(info[2] for info in before.values()) * 2)
    with tempfile.TemporaryDirectory(prefix="dlms-history-check-") as folder:
        private = Path(folder)
        for name, expected in before.items():
            destination = private / name
            fd=os.open(root/name,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0))
            with os.fdopen(fd,"rb") as source, destination.open("xb") as output:
                info=os.fstat(source.fileno())
                if (info.st_dev,info.st_ino)!=(expected[0],expected[1]) or not stat.S_ISREG(info.st_mode):
                    raise UpgradeRequired("Profile file identity changed during copying.")
                shutil.copyfileobj(source,output,1024*1024)
            with destination.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != expected[-1]:
                    raise UpgradeRequired("Profile changed while copying its database; stop all writers.")
        if _source_signatures(root) != before:
            raise UpgradeRequired("Profile changed during offline verification. Stop all old DLMS writers and retry.")
        yield private / "results.db", before


def _version(path):
    # Only the private database copy can be opened writable if SQLite needs
    # to recover an interrupted transaction or read a committed WAL.
    from .schema_programs import validate_schema_programs
    with closing(sqlite3.connect(path)) as conn:
        validate_schema_programs(conn)
        tables = database._database_table_names(conn)
        if not tables:
            return None
        if not database.DLMS_LEGACY_CORE_TABLES <= tables:
            raise UpgradeRequired("Existing database is not a complete supported DLMS profile; original retained.")
        return database._read_database_schema_version(conn, tables) or 1


def _rel_excluded(path):
    from dlms.services.backups import backup_rel_is_excluded
    return backup_rel_is_excluded(path, data_root_marker=MARKER_NAME, excluded_top_level=EXCLUDED_TOP_LEVEL)


def validate_portable(path):
    from dlms.services.backups import validate_dlms_backup
    return validate_dlms_backup(path, backup_manifest=BACKUP_MANIFEST,
        backup_data_prefix=BACKUP_DATA_PREFIX, backup_schema_version=BACKUP_SCHEMA_VERSION,
        max_files=20000, max_uncompressed=BACKUP_MAX_BYTES, max_compressed=BACKUP_MAX_BYTES,
        max_single_file=768*1024**2, max_compression_ratio=1000,
        ratio_min_uncompressed=16*1024**2, rel_is_excluded=_rel_excluded)


@contextmanager
def _archive_database(archive):
    from dlms.services.storage_health import require_capacity
    archive = Path(archive)
    _regular(archive)
    validate_portable(archive)
    with zipfile.ZipFile(archive) as z:
        name = BACKUP_DATA_PREFIX + "results.db"
        size = z.getinfo(name).file_size
        require_capacity(tempfile.gettempdir(), size * 2)
        with tempfile.TemporaryDirectory(prefix="dlms-history-archive-readback-") as folder:
            target = Path(folder) / "results.db"
            with z.open(name) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, 1024*1024)
            yield target


def _missing_v14_recovery_authority(root, marker, *, require_seal=True):
    """A missing DB is never fresh when older/unknown recovery exists."""
    if require_seal and (not marker or marker.get("history_schema") != SCHEMA):
        return False
    if _children(root / ".quiz_publications"):
        return False
    entries = _children(root / ".restore_operations")
    journals = [p for p in entries if re.fullmatch(r"restore_[a-f0-9]{32}\.json",p.name)]
    if len(journals) != 1:
        return False
    journal = journals[0]
    _regular(journal)
    if journal.stat().st_size > 32768:
        return False
    value = json.loads(journal.read_text(encoding="utf-8"))
    operation = journal.stem.removeprefix("restore_")
    for child in entries:
        if child == journal:
            continue
        if child.name == "recovery_" + operation and child.is_dir() and not child.is_symlink():
            continue
        if child.name == journal.name + ".tmp":
            _regular(child)
            continue
        return False
    from dlms.services import restore, quiz_publication
    states={"safety_backup_created","live_apply_started","live_apply_completed","post_apply_validated",
            "reconciliation_completed","complete","rollback_pending","rollback_started","rollback_completed"}
    def safe_name(value, *, label, suffix=None):
        return restore.restore_operation_safe_name(value,label=label,suffix=suffix,
            safe_name=quiz_publication.safe_quiz_publication_name)
    def target(base,name,*,label):
        return quiz_publication.safe_quiz_publication_target(base,name,label=label,app_data_dir=str(root),
            canonical_data_root=os.path.realpath,is_same_path_or_ancestor=lambda a,p:os.path.commonpath([a,p])==a)
    validated=restore.validate_restore_operation_journal(value,str(journal),
        journal_marker="dlms-restore-operation",journal_version=1,
        operation_id_pattern=re.compile(r"[a-f0-9]{32}"),states=states,
        token_pattern=re.compile(r"[a-f0-9]{32}"),max_files=20000,
        data_root_marker=MARKER_NAME,excluded_top_level=EXCLUDED_TOP_LEVEL,
        backup_folder=str(root/"backups"),restore_staging_folder=str(root/"backups/restore_staging"),
        operation_root=lambda:str(root/".restore_operations"),safe_name=safe_name,safe_target=target)
    # An operation still in its pre-mutation phase cannot explain a missing
    # database. Do not let ordinary cleanup turn it into an empty profile.
    if require_seal and value.get("state") == "safety_backup_created":
        return False
    name = Path(validated["safety"]).name
    with _archive_database(root / "backups" / name) as private:
        if _version(private) != SCHEMA:
            return False
        with closing(sqlite3.connect(private)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
                return False
            conn.row_factory = sqlite3.Row
            database._validate_current_database_schema(conn)
        return True


def _require_fresh_root(root, marker):
    # First-use may have empty directories, an ownership marker, or a secret
    # written before DB creation. Any other retained file could be live data.
    # Do not initialize over an existing library whose database disappeared.
    if marker and marker.get("history_schema") == SCHEMA:
        raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
    def unreadable(error):
        raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE) from error
    for base, directories, files in os.walk(root, followlinks=False, onerror=unreadable):
        parent = Path(base)
        for name in directories:
            if (parent / name).is_symlink():
                raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
        for name in files:
            path = parent / name
            if parent == root and name in {MARKER_NAME, ".secret_key", "results.db"}:
                _regular(path)
            else:
                raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)


def inspect(root):
    """Read-only admission state: existing version or uninitialized profile."""
    root = Path(root)
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise UpgradeRequired("DLMS data root is unsafe.")
    if not root.exists():
        return None
    marker = _marker(root)
    if not os.path.lexists(root / "results.db"):
        if _pending(root):
            try:
                if _missing_v14_recovery_authority(root, marker):
                    return SCHEMA
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                pass
            raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE if marker and marker.get("history_schema")==SCHEMA else PENDING_MESSAGE)
        if _old_pending(root):
            raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE if marker and marker.get("history_schema")==SCHEMA else PENDING_MESSAGE)
        _require_fresh_root(root, marker)
        return None
    try:
        with private_database(root) as (copy, _):
            version = _version(copy)
    except (sqlite3.Error, ValueError, RuntimeError) as exc:
        # A valid v14 restore may have survived with an unreadable partial
        # database, not only a missing file. Require the same exact sealed
        # safety-archive authority before its existing rollback can run.
        if marker and marker.get("history_schema")==SCHEMA and _children(root/".restore_operations"):
            try:
                if _missing_v14_recovery_authority(root,marker):
                    return SCHEMA
            except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
                pass
            raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE) from exc
        if _pending(root):
            raise UpgradeRequired(PENDING_MESSAGE) from exc
        raise UpgradeRequired(f"The existing database could not be verified. Keep the original and backups. {exc}") from exc
    if version is not None and version < SCHEMA:
        if marker and marker.get("history_schema") == SCHEMA:
            raise UpgradeRequired("A previously upgraded profile now contains an older database. Keep the backups and use the previous version with a separate restored data folder.")
        if _old_pending(root):
            raise UpgradeRequired(PENDING_MESSAGE)
    elif version is None:
        # A file copy interrupted immediately after creation can leave a
        # valid SQLite container with no schema. Like a missing or corrupt
        # DB, it may recover only from exact sealed current-version authority.
        if marker and marker.get("history_schema")==SCHEMA and _children(root/".restore_operations"):
            try:
                if _missing_v14_recovery_authority(root,marker):
                    return SCHEMA
            except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
                pass
            raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
        if _old_pending(root):
            raise UpgradeRequired(PENDING_MESSAGE)
        _require_fresh_root(root, marker)
    elif version is not None and version > SCHEMA:
        raise UpgradeRequired("This profile was created by a newer DLMS database schema; original retained.")
    elif version == SCHEMA and _children(root/".restore_operations"):
        try:
            if not _missing_v14_recovery_authority(root,marker,require_seal=False):
                raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
        except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:
            raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE) from exc
    return version


@contextmanager
def desktop_authority(root, writer):
    """Process-local authorization, installed only by managed backend code."""
    global _desktop_authority
    from desktop.platform_files import writer_path, owns_writer_handle
    if not owns_writer_handle(writer):
        raise UpgradeRequired(DESKTOP_MESSAGE)
    expected = writer_path(Path(root).parent / "backend-writer.lock")
    info = os.fstat(writer.fileno())
    target = _regular(expected)
    if (_desktop_authority is not None or writer.closed or not stat.S_ISREG(info.st_mode)
            or (info.st_dev,info.st_ino)!=(target.st_dev,target.st_ino)):
        raise UpgradeRequired(DESKTOP_MESSAGE)
    _desktop_authority = (Path(root).resolve(), writer)
    try:
        yield
    finally:
        _desktop_authority = None


def normal_startup(root, *, app_version):
    version = inspect(root)
    if version is not None and version < SCHEMA:
        if (_desktop_authority is None or _desktop_authority[0] != Path(root).resolve()
                or _desktop_authority[1].closed):
            raise UpgradeRequired(OFFLINE_MESSAGE)
        try:
            upgrade(root, app_version=app_version)
        except UpgradeRequired:
            raise
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise UpgradeRequired(f"Managed history upgrade stopped; retain the old profile and backup. {exc}") from exc
    return version


def _validate_old(path, version):
    from .schema_programs import validate_schema_programs
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        validate_schema_programs(conn)
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
            raise UpgradeRequired("The old database failed integrity validation; keep its backups and ask for help.")
        if _version(path) != version:
            raise UpgradeRequired("The old database version changed during verification.")
        if version == 13:
            conn.row_factory = sqlite3.Row
            columns = {name: set(fields)-{"live_question_id","owner_attempt_id"} for name,fields in database.DLMS_SCHEMA_COLUMNS.items()}
            indexes = database.DLMS_SCHEMA_INDEXES - database.history_schema.LIVE_INDEXES
            database._validate_current_database_schema(conn,schema_columns=columns,schema_indexes=indexes)


def _logical_digest(path):
    with closing(sqlite3.connect(path)) as conn:
        return _logical_digest_connection(conn)


def _logical_digest_connection(conn):
    """Stream rows (including rowids and storage class) rather than a full SQL dump."""
    digest = hashlib.sha256()
    def add(value):
        if isinstance(value, bytes):
            data = value
            tag = b"B"
        else:
            data = repr(value).encode("utf-8")
            tag = type(value).__name__.encode("ascii")
        digest.update(tag+b":"+str(len(data)).encode("ascii")+b":"+data)
    conn.execute("PRAGMA trusted_schema=OFF")
    for row in conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"):
        for value in row:
            add(value)
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        quoted=table.replace('"','""')
        for row in conn.execute(f'SELECT rowid,* FROM "{quoted}" ORDER BY rowid'):
            for value in row:
                add(value)
    return digest.hexdigest()


def _build_backup(root, private_db, app_version):
    from dlms.services import backups
    from dlms.services.storage_health import available_space, require_capacity
    backup_folder = root / "backups"
    if backup_folder.is_symlink() or not backup_folder.is_dir():
        raise UpgradeRequired("The verified old profile must have its ordinary backups folder available.")
    inventory=backups.backup_file_inventory(root,root/"results.db",rel_is_excluded=_rel_excluded)
    total=private_db.stat().st_size+sum(os.path.getsize(path) for path,_ in inventory)
    for volume,needed in ((root,private_db.stat().st_size*3),(backup_folder,total*2),(tempfile.gettempdir(),total*2)):
        if available_space(volume)[1] is None:
            raise UpgradeRequired("Available backup or temporary storage could not be verified; original retained.")
        require_capacity(volume,needed)
    registry_path = root / "config" / "quizzes.json"
    def registry():
        return json.loads(registry_path.read_text()) if registry_path.is_file() else []
    return backups.create_dlms_backup("pre-history-schema14",
        ensure_runtime_data_dirs=lambda: None, backup_folder=str(backup_folder), app_data_dir=str(root),
        db_path=str(private_db), app_version=app_version, backup_schema_version=BACKUP_SCHEMA_VERSION,
        backup_manifest=BACKUP_MANIFEST, backup_data_prefix=BACKUP_DATA_PREFIX,
        file_inventory=lambda: inventory,
        summary=lambda: backups.backup_summary(db_path=private_db,content_pack_folder=root/"content_packs",
            pdf_question_bank_folder=root/"pdf_question_banks",pdf_terminology_bank_folder=root/"pdf_terminology_banks",
            load_registry=registry), restore_upload_max_bytes=BACKUP_UPLOAD_MAX_BYTES,
        validate_restore_archive=validate_portable, validate_snapshot=backups.validate_quiz_relationships)


def _migrate(path, *, verify_before_migration=None):
    # Unlike ordinary application bootstrap this is the explicitly authorized,
    # offline operation and has already qualified the prior portable backup.
    return database.bootstrap_database(str(path),schema_version=SCHEMA,
        legacy_schema_version=database.DLMS_LEGACY_SCHEMA_VERSION,legacy_core_tables=database.DLMS_LEGACY_CORE_TABLES,
        migrations=database.DLMS_SCHEMA_MIGRATIONS,create_current_schema=lambda _: (_ for _ in ()).throw(UpgradeRequired("Missing old database.")),
        database_table_names=database._database_table_names,read_schema_version=database._read_database_schema_version,
        validate_current_schema=database._validate_current_database_schema,
        verify_before_migration=verify_before_migration)


def upgrade(root, *, app_version):
    root = Path(root)
    resolved = root.resolve()
    forbidden = {Path.home().resolve(), Path(resolved.anchor), *(Path(name).resolve() for name in
        ("/bin","/boot","/dev","/etc","/lib","/media","/mnt","/opt","/proc","/run","/sbin","/srv","/sys","/tmp","/usr","/var") if Path(name).exists())}
    if root.is_symlink() or resolved in forbidden or not root.is_dir():
        raise UpgradeRequired("The configured history-upgrade data folder is unsafe.")
    with profile_snapshot.access(root, exclusive=True):
        if root.resolve()!=resolved:
            raise UpgradeRequired("The configured history-upgrade data folder changed during verification.")
        _marker(root, required=True)
        version = inspect(root)
        if version == SCHEMA:
            if _pending(root) or not (root/"results.db").is_file():
                raise UpgradeRequired("A current database has pending recovery; start it normally with the matching version.")
            with private_database(root) as (copy,_):
                with closing(sqlite3.connect(copy)) as conn:
                    conn.row_factory = sqlite3.Row
                    database._validate_current_database_schema(conn)
            seal(root)
            return {"status":"current","version":SCHEMA}
        if version is None or _old_pending(root):
            raise UpgradeRequired("No verified older database is available for upgrade.")
        # An old hot rollback journal needs the previous runtime to settle it.
        journal = root/"results.db-journal"
        if journal.exists() and journal.stat().st_size:
            raise UpgradeRequired(PENDING_MESSAGE)
        with private_database(root) as (copy,before):
            _validate_old(copy,version)
            old_digest = _logical_digest(copy)
            archive,_ = _build_backup(root,copy,app_version)
            with _archive_database(archive) as restored:
                _validate_old(restored,version)
                if _logical_digest(restored) != old_digest:
                    raise UpgradeRequired("The pre-upgrade portable backup did not match the old database. Original retained.")
            # Test the actual migration on a disposable copy before touching the old profile.
            _migrate(copy)
            if _old_pending(root) or _source_signatures(root) != before:
                raise UpgradeRequired("The old profile changed during backup; no live migration was attempted. Keep the new safety backup.")
            def verify_live(conn):
                # A late writer may commit between the filesystem check and
                # BEGIN IMMEDIATE. Compare the actual locked old dataset with
                # the verified backup, not a second unlocked file read.
                from .schema_programs import validate_schema_programs
                validate_schema_programs(conn)
                tables = database._database_table_names(conn)
                live_version = database._read_database_schema_version(conn, tables) or 1
                if live_version != version or _logical_digest_connection(conn) != old_digest:
                    raise UpgradeRequired("The old profile changed before the migration transaction. Keep the safety backup, stop all old writers and retry.")
            result = _migrate(root/"results.db",verify_before_migration=verify_live)
            seal(root)
            return {**result,"backup":str(archive)}


@contextmanager
def stopped_original_port():
    """Additional check of the normal Original listener, not WSGI process discovery."""
    sockets=[]
    try:
        try:
            for family,address in ((socket.AF_INET,("0.0.0.0",_ORIGINAL_PORT)),(socket.AF_INET6,("::",_ORIGINAL_PORT))):
                if family==socket.AF_INET6 and not socket.has_ipv6:
                    continue
                sock=socket.socket(family,socket.SOCK_STREAM);sockets.append(sock)
                if family==socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1)
                if os.name=="nt":
                    sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                sock.bind(address)
        except OSError as exc:
            raise UpgradeRequired("Original's usual port 9001 could not be reserved. Stop all old DLMS services and workers before retrying.") from exc
        yield
    finally:
        for sock in sockets:sock.close()


def run_offline(root, *, app_version):
    root=Path(root)
    # Do not let an omitted or forged launcher environment bypass Desktop's
    # separate owner and accepted-action journals.
    managed_root=(root.name=="backend" and any(os.path.lexists(root.parent/name)
        for name in ("desktop-profile.json","backend-writer.lock","durable-actions","pending-requests","desktop-data-transition.json")))
    if os.environ.get("DLMS_DESKTOP_PROFILE") or managed_root:
        raise UpgradeRequired("The migration-only Original command cannot act on a managed Desktop profile; open it in its normal Local app.")
    with stopped_original_port():
        return upgrade(root,app_version=app_version)


def require_v14_recovery_preimage(root):
    """Old maintenance/removal recovery must run in the previous runtime."""
    root = Path(root)
    with private_database(root) as (copy, _):
        if _version(copy) != SCHEMA:
            raise UpgradeRequired(PENDING_MESSAGE)
        with closing(sqlite3.connect(copy)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
                raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
            conn.row_factory = sqlite3.Row
            database._validate_current_database_schema(conn)


def _maintenance_preflight(paths, name, writer):
    """Admit only the existing reconciler, never normal app initialization."""
    from desktop import maintenance
    from desktop.backend import acquire_writer_lock
    root = paths["backend"]
    marker = maintenance.read_marker(name)
    if marker is None:
        return None
    # A partial reset can remove its own DB/marker. Prove the current-version
    # recovery authority under the same actual writer lock used by rollback.
    # Early shell callers take and release it; the backend already owns it.
    with (closing(acquire_writer_lock(paths["root"] / "backend-writer.lock")) if writer is None else nullcontext(writer)) as handle:
        with desktop_authority(root, handle):
            marker, _, _ = maintenance.verified_recovery(name, paths)
            if root.is_symlink() or (root.exists() and not root.is_dir()):
                raise UpgradeRequired(CURRENT_RECOVERY_MESSAGE)
            if marker["phase"] == "mutation_started":
                if not os.path.lexists(root / "results.db"):
                    return SCHEMA
                try:
                    with private_database(root) as (copy, _):
                        version = _version(copy)
                except sqlite3.DatabaseError:
                    return SCHEMA  # only exact verified preimage may roll back
                if version is None:
                    return SCHEMA
                if version != SCHEMA:
                    raise UpgradeRequired(PENDING_MESSAGE)
            return inspect(root)


def desktop_preflight(paths, name, *, writer=None):
    """Reject older accepted work before app import or transition."""
    root = paths["root"]
    backend = paths["backend"]
    try:
        maintenance_version = _maintenance_preflight(paths, name, writer)
    except UpgradeRequired:
        raise
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise UpgradeRequired(f"{CURRENT_RECOVERY_MESSAGE} {exc}") from exc
    if maintenance_version is not None:
        return maintenance_version
    version = inspect(backend)
    if version is not None and version >= SCHEMA:
        return version
    from desktop.profile_state import read_manifest
    from desktop.transition import read_transition
    from desktop.import_operations import unresolved_count as imports_pending
    from desktop.pack_operations import unresolved_count as packs_pending
    try:
        identity = read_manifest(paths, name)
        if read_transition(paths) is not None:
            raise UpgradeRequired(PENDING_MESSAGE)
        if any(_children(root / label) for label in ("durable-actions", "pending-requests")):
            raise UpgradeRequired(PENDING_MESSAGE)
        if identity is None:
            if version is not None or _children(root / "imports") or _children(root / "durable-actions-quarantine"):
                raise UpgradeRequired(PENDING_MESSAGE)
            return version
        if imports_pending(root, identity["epoch"]) or packs_pending(root, identity["epoch"]):
            raise UpgradeRequired(PENDING_MESSAGE)
        # Confirmed/claimed backup selection is accepted work. Ordinary
        # unconfirmed selections and completed archived receipts stay intact.
        for child in _children(root / "imports"):
            _regular(child)
            if re.fullmatch(r"[a-f0-9]{32}\.lock",child.name) or re.fullmatch(r"[a-f0-9]{32}\.zip",child.name):
                continue
            if not re.fullmatch(r"[a-f0-9]{32}\.json", child.name) or child.stat().st_size > 32768:
                raise UpgradeRequired(PENDING_MESSAGE)
            receipt = json.loads(child.read_text(encoding="utf-8"))
            import uuid
            uuid.UUID(receipt.get("epoch"))
            if (receipt.get("token") != child.stem or receipt.get("profile") != name
                    or receipt.get("profile_uuid") != identity["uuid"]
                    or receipt.get("state") not in {"ready","confirmed","claimed","completed","refused","canceled"}):
                raise UpgradeRequired(PENDING_MESSAGE)
            if receipt.get("epoch") == identity["epoch"] and receipt.get("state") in {"confirmed","claimed"}:
                raise UpgradeRequired(PENDING_MESSAGE)
        # A Desktop quarantine is historical only after its epoch retired.
        # Never relaunch a current uncertain accepted action on new schema.
        for child in _children(root / "durable-actions-quarantine"):
            _regular(child)
            if child.suffix != ".json" or child.stat().st_size > 1024*1024:
                raise UpgradeRequired(PENDING_MESSAGE)
            record=json.loads(child.read_text(encoding="utf-8"))
            if record.get("profile_uuid") != identity["uuid"] or not isinstance(record.get("epoch"),str) or record["epoch"] == identity["epoch"]:
                raise UpgradeRequired(PENDING_MESSAGE)
    except UpgradeRequired:
        raise
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        raise UpgradeRequired(PENDING_MESSAGE) from exc
    return version
