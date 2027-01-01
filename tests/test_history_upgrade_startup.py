"""Offline upgrade and actual protected Local backend, disposable profiles only."""
from contextlib import closing, nullcontext
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid
import zipfile

from dlms.persistence import history_upgrade as upgrade
from dlms.persistence import profile_snapshot

SOURCE = Path(__file__).resolve().parents[1]
OLD_ARCHIVE = SOURCE/"tests/fixtures/history_v13/portable.zip"


def fixture(root):
    root.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(OLD_ARCHIVE) as archive:
        for name in archive.namelist():
            if name.startswith("DLMS_DATA/"):
                target=root/name.removeprefix("DLMS_DATA/")
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(archive.read(name))
    (root/"backups").mkdir()
    (root/".dlms-data-root").write_text(json.dumps(
        {"marker":"dlms-application-data-root","version":1,"application":"DLMS","created_at":"synthetic"}))
    (root/".secret_key").write_text("synthetic fixture key only")
    return root


def hashes(root):
    return {str(path.relative_to(root)):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def child_env(root):
    return {**{k:v for k,v in os.environ.items() if not k.startswith(("DLMS_","QUIZAPP_"))},
        "QUIZAPP_DATA_DIR":str(root),"PYTHONDONTWRITEBYTECODE":"1"}


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        return listener.getsockname()[1]


def cli(root, args, *, port=None, code=None):
    env=child_env(root)
    if port is None:
        command=[sys.executable,"-B","app.py",*args]
    else:
        # Test-only override is internal, not a user-facing option that could
        # bypass Original's actual fixed port check. Real sockets are used.
        script=f"""import runpy,sys
from dlms.persistence import history_upgrade as h
h._ORIGINAL_PORT={port}
sys.argv={["app.py",*args]!r}
{code or ""}
runpy.run_path('app.py',run_name='__main__')
"""
        command=[sys.executable,"-B","-c",script]
    return subprocess.run(command,cwd=SOURCE,env=env,capture_output=True,text=True,timeout=30)


class UpgradeStartupTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="dlms-offline-upgrade-")
        self.addCleanup(temporary.cleanup)
        self.area=Path(temporary.name)
        self.root=fixture(self.area/"old-profile")

    def test_normal_cli_and_help_refuse_old_without_changing_profile(self):
        before=hashes(self.root)
        result=cli(self.root,["--no-browser"])
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertIn("--upgrade-history-offline",result.stderr)
        self.assertEqual(hashes(self.root),before)
        for args in (["--help"],["--upgrade-history-offline","--no-browser"],["--upgrade-history-offline=yes"]):
            response=cli(self.root,args)
            self.assertEqual(response.returncode,0 if args==["--help"] else 2,response.stderr)
            self.assertEqual(hashes(self.root),before)

    def test_real_listener_blocks_cli_then_offline_cli_exits_and_backup_is_exact(self):
        before=hashes(self.root)
        digest=upgrade._logical_digest(self.root/"results.db")
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1",0));occupied.listen()
            port=occupied.getsockname()[1]
            refused=cli(self.root,["--upgrade-history-offline"],port=port)
            self.assertEqual(refused.returncode,2,refused.stderr)
            self.assertIn("could not be reserved",refused.stderr)
            self.assertEqual(hashes(self.root),before)
        result=cli(self.root,["--upgrade-history-offline"],port=free_port())
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("Verified pre-upgrade backup",result.stdout)
        self.assertEqual(upgrade.inspect(self.root),14)
        self.assertEqual(upgrade._marker(self.root)["history_schema"],14)
        backups=list((self.root/"backups").glob("*.zip"))
        self.assertEqual(len(backups),1)
        with upgrade._archive_database(backups[0]) as restored:
            self.assertEqual(upgrade._version(restored),13)
            self.assertEqual(upgrade._logical_digest(restored),digest)
        # No normal Flask startup or unrelated configuration writes.
        after=hashes(self.root)
        for name,value in before.items():
            if name not in {".dlms-data-root","results.db"}:
                self.assertEqual(after[name],value)
        second=cli(self.root,["--upgrade-history-offline"],port=free_port())
        self.assertEqual(second.returncode,0,second.stderr)
        self.assertEqual(hashes(self.root),after)

    def test_old_pending_unknown_and_missing_db_never_reconcile_or_initialize(self):
        for path in (".quiz_publications/.studyedit-scratch-bad",".restore_operations/unknown","backups/restore_staging/old-upload"):
            target=self.root/path;target.parent.mkdir(exist_ok=True,parents=True);target.write_text("retain exactly")
            before=hashes(self.root)
            response=cli(self.root,["--no-browser"])
            self.assertEqual(response.returncode,2,response.stderr)
            self.assertIn("recovery evidence",response.stderr)
            self.assertEqual(hashes(self.root),before)
            invalid=cli(self.root,["--upgrade-history-offline"],port=free_port())
            self.assertEqual(invalid.returncode,2)
            self.assertEqual(hashes(self.root),before)
            target.unlink()
        journal=self.root/".restore_operations"/"restore_malformed.json"
        journal.write_text("{}")
        (self.root/"results.db").rename(self.root/"results.db.retained")
        before=hashes(self.root)
        refused=cli(self.root,["--no-browser"])
        self.assertEqual(refused.returncode,2,refused.stderr)
        self.assertEqual(hashes(self.root),before)
        self.assertFalse((self.root/"results.db").exists())

    def test_space_and_snapshot_lock_failure_without_old_data_change(self):
        before=hashes(self.root)
        with mock.patch("dlms.services.storage_health.available_space",return_value=(100,0)):
            with self.assertRaises(OSError):
                upgrade.upgrade(self.root,app_version="3.3.12")
        self.assertEqual(hashes(self.root),before)
        with profile_snapshot.access(self.root,exclusive=True):
            result=cli(self.root,["--upgrade-history-offline"],port=free_port())
            self.assertEqual(result.returncode,2,result.stderr)
        self.assertEqual(hashes(self.root),before)

    def test_original_offline_refuses_managed_backend_path_even_without_environment(self):
        managed=self.area/"desktop-profile";managed.mkdir()
        (managed/"desktop-profile.json").write_text("{}")
        root=fixture(managed/"backend")
        before=hashes(root)
        result=cli(root,["--upgrade-history-offline"],port=free_port())
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertIn("managed Desktop profile",result.stderr)
        self.assertEqual(hashes(root),before)

    def test_failed_backup_and_readback_leave_original_files_untouched(self):
        before=hashes(self.root)
        with mock.patch.object(upgrade,"_build_backup",side_effect=OSError("synthetic disk full")):
            with self.assertRaises(OSError):
                upgrade.upgrade(self.root,app_version="3.3.12")
        self.assertEqual(hashes(self.root),before)
        with mock.patch.object(upgrade,"_archive_database",side_effect=ValueError("synthetic archive CRC failure")):
            with self.assertRaisesRegex(ValueError,"CRC failure"):
                upgrade.upgrade(self.root,app_version="3.3.12")
        after=hashes(self.root)
        self.assertEqual({k:v for k,v in after.items() if not k.startswith("backups/")},before)
        self.assertEqual(len(list((self.root/"backups").glob("*.zip"))),1)
        self.assertEqual(upgrade.inspect(self.root),13)

    def test_interruption_after_commit_before_seal_reopens_without_second_backup(self):
        code="h.seal=lambda root: __import__('os')._exit(71)"
        result=cli(self.root,["--upgrade-history-offline"],port=free_port(),code=code)
        self.assertEqual(result.returncode,71,result.stderr)
        self.assertEqual(upgrade.inspect(self.root),14)
        self.assertNotIn("history_schema",upgrade._marker(self.root))
        backups=list((self.root/"backups").glob("*.zip"))
        self.assertEqual(len(backups),1)
        # Import the actual normal application, not its run-server main.
        current=subprocess.run([sys.executable,"-B","-c","import app; print(app.DLMS_SCHEMA_VERSION)"],cwd=SOURCE,
            env=child_env(self.root),capture_output=True,text=True,timeout=30)
        self.assertEqual(current.returncode,0,current.stderr)
        self.assertEqual(upgrade._marker(self.root)["history_schema"],14)
        self.assertEqual(list((self.root/"backups").glob("*.zip")),backups)

    def test_failure_before_live_commit_retains_preupgrade_backup(self):
        code="""old=h._migrate
def crash(path, **kwargs):
 if str(path).startswith(str(h.resolve_root())):
  import sqlite3,os
  con=sqlite3.connect(path);con.execute('PRAGMA foreign_keys=ON');con.execute('BEGIN IMMEDIATE')
  h.database.history_schema.migrate(con)
  os._exit(72)
 return old(path, **kwargs)
h._migrate=crash"""
        result=cli(self.root,["--upgrade-history-offline"],port=free_port(),code=code)
        self.assertEqual(result.returncode,72,result.stderr)
        self.assertEqual(upgrade.inspect(self.root),13)
        self.assertNotIn("history_schema",upgrade._marker(self.root))
        self.assertEqual(len(list((self.root/"backups").glob("*.zip"))),1)

    def test_missing_sealed_database_without_exact_recovery_is_not_fresh(self):
        upgrade.upgrade(self.root,app_version="3.3.12")
        (self.root/"results.db").rename(self.root/"results.db.retained")
        before=hashes(self.root)
        refused=cli(self.root,["--no-browser"])
        self.assertEqual(refused.returncode,2,refused.stderr)
        self.assertIn("Current DLMS recovery needs inspection",refused.stderr)
        self.assertEqual(hashes(self.root),before)
        self.assertFalse((self.root/"results.db").exists())

    def test_missing_or_zero_schema_with_existing_data_is_never_fresh(self):
        (self.root/"results.db").rename(self.root/"results.db.retained")
        for empty in (False, True):
            if empty:
                (self.root/"results.db").touch()
            before=hashes(self.root)
            refused=cli(self.root,["--no-browser"])
            self.assertEqual(refused.returncode,2,refused.stderr)
            self.assertIn("Current DLMS recovery needs inspection",refused.stderr)
            self.assertEqual(hashes(self.root),before)
        unowned=self.area/"unowned";unowned.mkdir();(unowned/"foreign-file.txt").write_text("retain")
        before=hashes(unowned)
        denied=cli(unowned,["--no-browser"])
        self.assertEqual(denied.returncode,2,denied.stderr)
        self.assertEqual(hashes(unowned),before)
        for empty in (False, True):
            fresh=self.area/f"fresh-{empty}";fresh.mkdir()
            if empty:
                # A previously interrupted first-use initialization can have
                # its owned marker, empty runtime directories and empty DB.
                (fresh/"config").mkdir()
                (fresh/".dlms-data-root").write_text(json.dumps({"marker":"dlms-application-data-root","version":1,"application":"DLMS","created_at":"synthetic"}))
                (fresh/"results.db").touch()
            current=subprocess.run([sys.executable,"-B","-c","import app; print(app.DLMS_SCHEMA_VERSION)"],cwd=SOURCE,
                env=child_env(fresh),capture_output=True,text=True,timeout=30)
            self.assertEqual(current.returncode,0,current.stderr)
            self.assertEqual(upgrade.inspect(fresh),14)

    def test_late_sqlite_commit_after_final_file_check_refuses_before_migration(self):
        original=upgrade._migrate
        old_digest=upgrade._logical_digest(self.root/"results.db")
        def late_write(path, **kwargs):
            if path == self.root/"results.db":
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute("UPDATE schema_meta SET created_at='synthetic late committed value'")
            return original(path, **kwargs)
        with mock.patch.object(upgrade,"_migrate",side_effect=late_write):
            with self.assertRaisesRegex(upgrade.UpgradeRequired,"changed before the migration transaction"):
                upgrade.upgrade(self.root,app_version="3.3.12")
        self.assertEqual(upgrade.inspect(self.root),13)
        self.assertNotIn("history_schema",upgrade._marker(self.root))
        with closing(sqlite3.connect(self.root/"results.db")) as conn:
            self.assertEqual(conn.execute("SELECT created_at FROM schema_meta").fetchone()[0],"synthetic late committed value")
        backups=list((self.root/"backups").glob("*.zip"));self.assertEqual(len(backups),1)
        with upgrade._archive_database(backups[0]) as restored:
            self.assertEqual(upgrade._logical_digest(restored),old_digest)

    def test_committed_wal_is_included_in_verified_backup(self):
        with closing(sqlite3.connect(self.root/"results.db")) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE schema_meta SET created_at='synthetic WAL value'")
            writer.commit()
            self.assertTrue((self.root/"results.db-wal").exists())
            # Keep the connection present but idle to prove committed WAL
            # content isn't ignored by the read-only preimage inspection.
            with upgrade.private_database(self.root) as (private,_):
                old_digest=upgrade._logical_digest(private)
            result=upgrade.upgrade(self.root,app_version="3.3.12")
            with upgrade._archive_database(result["backup"]) as restored:
                self.assertEqual(upgrade._logical_digest(restored),old_digest)
                self.assertEqual(upgrade._version(restored),13)
            self.assertEqual(writer.execute("SELECT created_at FROM schema_meta").fetchone()[0],"synthetic WAL value")

    def test_corrupt_pre_mutation_restore_keeps_journal_and_staging(self):
        self._recover_partial_v14(corrupt=True, state="safety_backup_created")

    def test_known_v14_corrupt_db_restore_recovers_actual_profile(self):
        self._recover_partial_v14(corrupt=True)

    def test_known_v14_missing_db_restore_recovers_actual_profile(self):
        self._recover_partial_v14(corrupt=False)

    def test_known_v14_empty_db_restore_recovers_exact_facts(self):
        self._recover_partial_v14(corrupt=False, empty=True)

    def test_empty_pre_mutation_restore_keeps_evidence(self):
        self._recover_partial_v14(corrupt=False, empty=True, state="safety_backup_created")

    def test_empty_unsealed_restore_keeps_evidence(self):
        self._recover_partial_v14(corrupt=False, empty=True, unsealed=True)

    def test_empty_malformed_restore_keeps_evidence(self):
        self._recover_partial_v14(corrupt=False, empty=True, malformed=True)

    def _recover_partial_v14(self, *, corrupt, empty=False, unsealed=False, malformed=False, state="live_apply_started"):
        upgrade.upgrade(self.root,app_version="3.3.12")
        def facts(path):
            with closing(sqlite3.connect(path)) as conn:
                return {table:conn.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid").fetchall()
                        for table in ("study_sessions","study_responses","study_legacy_responses","attempt_answers","missed_questions")}
        expected=facts(self.root/"results.db")
        with upgrade.private_database(self.root) as (private,_):
            safety, manifest=upgrade._build_backup(self.root,private,"3.3.12")
        safety_hash=hashlib.sha256(Path(safety).read_bytes()).hexdigest()
        operation="a"*32;token="b"*32
        restore_root=self.root/".restore_operations";restore_root.mkdir()
        (self.root/"backups"/"restore_staging"/token).mkdir(parents=True)
        journal={"marker":"dlms-restore-operation","schema_version":1,"operation_id":operation,
                 "created_at":"synthetic","updated_at":"synthetic","state":state,
                 "safety_backup":{"name":Path(safety).name},"staging":{"token":token},
                 "backup_identity":{"created_at":"synthetic","dlms_version":"3.3.12"},
                 "live_roots":{"restore":manifest["included_roots"],"safety":manifest["included_roots"]}}
        path=restore_root/f"restore_{operation}.json";path.write_text(json.dumps(journal if not malformed else {**journal,"operation_id":"invalid"}))
        if unsealed:
            marker=upgrade._marker(self.root);marker.pop("history_schema")
            (self.root/upgrade.MARKER_NAME).write_text(json.dumps(marker))
        if corrupt:
            (self.root/"results.db").write_bytes(b"synthetic interrupted partial database")
        elif empty:
            (self.root/"results.db").write_bytes(b"")
        else:
            (self.root/"results.db").unlink()
        if state == "safety_backup_created" or unsealed or malformed:
            before=hashes(self.root)
            refused=cli(self.root,["--no-browser"])
            self.assertEqual(refused.returncode,2,refused.stderr)
            self.assertEqual(hashes(self.root),before)
            self.assertTrue(path.exists())
            self.assertTrue((self.root/"backups"/"restore_staging"/token).is_dir())
            return
        self.assertEqual(upgrade.inspect(self.root),14)
        current=subprocess.run([sys.executable,"-B","-c","import app; print(app.DLMS_SCHEMA_VERSION)"],cwd=SOURCE,
            env=child_env(self.root),capture_output=True,text=True,timeout=30)
        self.assertEqual(current.returncode,0,current.stderr)
        self.assertTrue((self.root/"results.db").is_file())
        self.assertEqual(upgrade.inspect(self.root),14)
        self.assertFalse(path.exists())
        self.assertEqual(facts(self.root/"results.db"),expected)
        self.assertEqual(hashlib.sha256(Path(safety).read_bytes()).hexdigest(),safety_hash)


class MaintenanceAdmissionTests(unittest.TestCase):
    def test_current_native_missing_and_corrupt_db_reconcile_exact_preimage(self):
        from desktop import isolation, maintenance
        from desktop.backend import acquire_writer_lock
        from desktop.profile_state import new_manifest, publish_manifest
        for damage in ("missing", "corrupt", "empty"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory(prefix="dlms-native-partial-reset-") as folder:
                area=Path(folder);profiles=area/"profiles"
                with mock.patch.object(isolation,"AREA",area), mock.patch.object(isolation,"PROFILES",profiles), mock.patch.object(maintenance,"AREA",area):
                    name="resetlocal";paths=isolation.profile_paths(name)
                    root=paths["backend"];fixture(root)
                    identity=new_manifest(name,free_port());publish_manifest(paths,identity)
                    upgrade.upgrade(root,app_version="3.3.12")
                    with closing(acquire_writer_lock(paths["root"]/"backend-writer.lock")):
                        operation=uuid.uuid4().hex;recovery=maintenance._recovery_dir(name,operation)
                        maintenance._owned_dir(recovery,create=True)
                        preimage=recovery/"backend"
                        digest=maintenance._copy_verified(root,preimage)
                        marker={"version":1,"name":name,"scope":"fresh","operation_id":operation,
                            "profile_uuid":identity["uuid"],"epoch":identity["epoch"],"new_epoch":str(uuid.uuid4()),
                            "preimage_sha256":digest,"phase":"mutation_started","safety_backup":None,
                            "postimage_sha256":None,"preimage_directories":maintenance._digest(maintenance._directory_inventory(preimage)),
                            "postimage_directories":None}
                        maintenance._write(name,marker)
                        if damage == "missing": (root/"results.db").unlink()
                        else: (root/"results.db").write_bytes(b"partial database" if damage == "corrupt" else b"")
                    expected=hashes(preimage)
                    before=hashes(root)
                    # Mere journal presence isn't enough: stale identity and
                    # damaged preimage both refuse before mutating the root.
                    maintenance._write(name,{**marker,"epoch":str(uuid.uuid4())})
                    with self.assertRaises(RuntimeError): upgrade.desktop_preflight(paths,name)
                    self.assertEqual(hashes(root),before)
                    maintenance._write(name,{**marker,"preimage_sha256":"0"*64})
                    with self.assertRaises(RuntimeError): upgrade.desktop_preflight(paths,name)
                    self.assertEqual(hashes(root),before)
                    maintenance._write(name,marker)
                    # Even correct old-profile identity and digest cannot
                    # authorize newer runtime recovery of a v13 preimage.
                    old_fixture=fixture(recovery/"old-v13")
                    old_db=(old_fixture/"results.db").read_bytes()
                    current_db=(preimage/"results.db").read_bytes()
                    (preimage/"results.db").write_bytes(old_db)
                    maintenance._write(name,{**marker,"preimage_sha256":maintenance._digest(maintenance._file_inventory(preimage))})
                    with self.assertRaises(upgrade.UpgradeRequired): upgrade.desktop_preflight(paths,name)
                    self.assertEqual(hashes(root),before)
                    (preimage/"results.db").write_bytes(current_db)
                    maintenance._write(name,marker)
                    self.assertEqual(upgrade.desktop_preflight(paths,name),14)
                    self.assertEqual(hashes(root),before)  # admission only
                    result=maintenance.reconcile(name)
                    self.assertEqual(result["phase"],"rolled_back")
                    self.assertEqual(hashes(root),expected)
                    self.assertEqual(hashes(preimage),expected)
                    self.assertEqual(maintenance.reconcile(name)["phase"],"rolled_back")
                    self.assertEqual(hashes(root),expected)

@unittest.skipUnless(os.name=="posix" and sys.platform!="darwin","POSIX synthetic subprocess ownership harness")
class ManagedLocalStartupTests(unittest.TestCase):
    def test_actual_desktop_backend_upgrades_only_under_writer_lock(self):
        temporary=tempfile.TemporaryDirectory(prefix="dlms-native-upgrade-")
        self.addCleanup(temporary.cleanup)
        area=Path(temporary.name);profile=area/"profiles"/"oldlocal";profile.mkdir(parents=True)
        root=fixture(profile/"backend")
        for name in ("home","web/storage","web/cache","xdg/data","xdg/config","xdg/cache","tmp","downloads","logs"):
            (profile/name).mkdir(parents=True)
        nonce="synthetic-local-upgrade-token-0123456789"
        sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen(128);port=sock.getsockname()[1]
        self.addCleanup(sock.close)
        manifest={"version":1,"name":"oldlocal","uuid":str(uuid.uuid4()),"epoch":str(uuid.uuid4()),"port":port}
        (profile/"desktop-profile.json").write_text(json.dumps(manifest))
        readfd,writefd=os.pipe()
        env={**child_env(root),"HOME":str(profile/"home"),"DLMS_DESKTOP_PROFILE_NAME":"oldlocal",
             "DLMS_DESKTOP_PROFILE":str(profile),"DLMS_DESKTOP_NONCE":nonce,
             "DLMS_DESKTOP_PARENT_PID":str(os.getpid()),"DLMS_DESKTOP_PARENT_GROUP":str(os.getpgrp()),
             "DLMS_DESKTOP_PARENT_PIPE":str(readfd),"DLMS_DESKTOP_SOCKET_FD":str(sock.fileno()),
             "DLMS_DESKTOP_PORT":str(port),"DLMS_NO_BROWSER":"1"}
        script=f"""from pathlib import Path
from desktop import isolation
isolation.AREA=Path({str(area)!r});isolation.PROFILES=isolation.AREA/'profiles'
from desktop.backend import main
raise SystemExit(main())"""
        # Environment alone is never upgrade authority.
        denied=subprocess.run([sys.executable,"-B","-c","import app"],cwd=SOURCE,env=env,capture_output=True,text=True,timeout=30)
        self.assertNotEqual(denied.returncode,0)
        self.assertEqual(upgrade.inspect(root),13)
        # Existing accepted native evidence prevents the actual worker
        # from beginning migration or replaying a previous-version action.
        pending=profile/"pending-requests";pending.mkdir()
        evidence=pending/"unknown-old-action.json";evidence.write_text("retain this exact old evidence")
        before=hashes(root)
        refused=subprocess.run([sys.executable,"-B","-c",script],cwd=SOURCE,env=env,
            pass_fds=(readfd,sock.fileno()),capture_output=True,text=True,start_new_session=True,timeout=15)
        self.assertEqual(refused.returncode,79,refused.stdout+refused.stderr)
        self.assertEqual(hashes(root),before)
        self.assertEqual(evidence.read_text(),"retain this exact old evidence")
        evidence.unlink()  # Synthetic fixture only.
        child=subprocess.Popen([sys.executable,"-B","-c",script],cwd=SOURCE,env=env,
            pass_fds=(readfd,sock.fileno()),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,start_new_session=True)
        os.close(readfd)
        try:
            deadline=time.monotonic()+20
            ready=False
            while time.monotonic()<deadline and child.poll() is None:
                try:
                    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=.2)
                    conn.request("GET","/_desktop/ready",headers={"X-DLMS-Desktop-Token":nonce,"X-DLMS-Desktop-Nonce":nonce})
                    response=conn.getresponse();ready=response.status==200;response.read();conn.close()
                    if ready:break
                except OSError:pass
                time.sleep(.1)
            self.assertTrue(ready)
            self.assertEqual(upgrade.inspect(root),14)
            self.assertEqual(upgrade._marker(root)["history_schema"],14)
            self.assertEqual(json.loads((profile/"desktop-profile.json").read_text()),manifest)
            self.assertEqual(len(list((root/"backups").glob("*.zip"))),1)
        finally:
            os.close(writefd)
            try: output=child.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired: child.kill();output=child.communicate()[0]
            if not ready:print(output)
