"""Migration and deletion preserve exact saved facts without relinking IDs."""
from contextlib import closing
import json
import hashlib
from unittest import mock
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
import unittest

from tests.history_v13_fixture import SQL
from dlms.persistence import history_schema as schema, database
from tests import test_study_sessions as foundation

app = foundation.dlms


def seed_v13(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(SQL)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO quizzes(id,title,source_file) VALUES(1,'Fixture','fixture')")
        conn.execute("INSERT INTO quizzes(id,title,source_file) VALUES(2,'Other','other')")
        for qid, quiz in ((1,1),(2,1),(3,2)):
            conn.execute("INSERT INTO questions(id,quiz_id,question_number,question_text) VALUES(?,?,?,'Same text')",(qid,quiz,qid))
        conn.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode) VALUES('exam',1,1,2,50,'Exam')")
        conn.execute("ALTER TABLE attempt_answers ADD COLUMN response_json TEXT")
        conn.execute("INSERT INTO attempt_answers(id,attempt_id,question_id,selected_labels,was_correct,response_json) VALUES(7,'exam',1,?,0,?)",(sqlite3.Binary(b'A\x00B'),'{"legacy":true}'))
        conn.execute("INSERT INTO missed_questions(id,attempt_id,question_id,question_text) VALUES(3,'exam',1,'historical text')")
        conn.execute("INSERT INTO missed_questions(id,attempt_id,question_id,question_text) VALUES(4,'exam',NULL,'modern snapshot')")
        conn.execute("UPDATE sqlite_sequence SET seq=100 WHERE name='attempt_answers'")
        conn.execute("INSERT INTO study_sessions(id,quiz_id,purpose,fingerprint,assessment_revision,manifest_json,owner,generation,started_at,completed_at) VALUES('study',1,'regular','f','r','[]','o','g','then','now')")
        conn.execute("INSERT INTO study_responses(rowid,event_id,session_id,sequence,question_id,ordinal,kind,was_correct,payload_json,saved_at) VALUES(10,'e1','study',1,1,1,'response',0,'{}','then')")
        conn.execute("INSERT INTO study_responses(rowid,event_id,session_id,sequence,question_id,ordinal,kind,was_correct,payload_json,saved_at) VALUES(40,'e2','study',2,2,2,'response',1,'{}','now')")
        conn.execute("INSERT INTO study_legacy_responses(id,quiz_id,question_id,attempt_id,response_json) VALUES(9,1,1,'legacy','{}')")
        conn.execute("INSERT INTO study_legacy_responses(id,quiz_id,question_id,attempt_id,response_json) VALUES(19,1,3,'mismatch','{}')")
        conn.execute("INSERT INTO study_legacy_responses(id,quiz_id,question_id,attempt_id,response_json) VALUES(29,NULL,NULL,'unknown',NULL)")


def project(conn):
    return {table: conn.execute(f'SELECT {schema._projection(schema._expected_columns(table,schema._columns(conn,table)))} FROM {table} ORDER BY rowid').fetchall() for table in schema.TABLES}


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="dlms-factual-v14-")
        self.addCleanup(temporary.cleanup)
        self.path=Path(temporary.name)/"results.db"
        seed_v13(self.path)

    def test_exact_storage_rowid_and_sequence_restore_and_id_reuse(self):
        with closing(sqlite3.connect(self.path)) as old:
            raw=project(old)
            old_generation=old.execute("SELECT generation FROM study_state").fetchone()
        result=app.bootstrap_database(str(self.path), require_owned_root=False)
        self.assertEqual(result,{"status":"migrated","version":14,"from_version":13})
        with closing(database.get_db(self.path)) as conn,conn:
            self.assertEqual({k:[tuple(row) for row in v] for k,v in project(conn).items()},raw)
            self.assertEqual(tuple(conn.execute("SELECT generation FROM study_state").fetchone()),old_generation)
            self.assertEqual(conn.execute("SELECT seq FROM sqlite_sequence WHERE name='attempt_answers'").fetchone()[0],100)
            self.assertEqual([tuple(r) for r in conn.execute("SELECT live_question_id FROM study_legacy_responses ORDER BY id")],[(1,),(None,),(None,)])
            conn.execute("DELETE FROM questions WHERE id=1")
            conn.execute("INSERT INTO questions(id,quiz_id,question_number,question_text) VALUES(1,1,1,'Same text')")
            self.assertEqual({k:[tuple(row) for row in v] for k,v in project(conn).items()},raw)
            for table in schema.TABLES:
                self.assertFalse(conn.execute(f"SELECT 1 FROM {table} WHERE question_id=1 AND live_question_id IS NOT NULL").fetchone())
            self.assertEqual(conn.execute("SELECT live_question_id FROM study_responses WHERE event_id='e2'").fetchone()[0],2)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(),[])
        self.assertEqual(app.bootstrap_database(str(self.path),require_owned_root=False)["status"],"current")

    def test_interruption_before_commit_rolls_back_exact_v13(self):
        with closing(sqlite3.connect(self.path)) as conn:
            before=list(conn.iterdump())
        code="""import os,sqlite3,sys
from dlms.persistence.history_schema import migrate
c=sqlite3.connect(sys.argv[1]);c.execute('PRAGMA foreign_keys=ON');c.execute('BEGIN IMMEDIATE')
migrate(c); os._exit(73)
"""
        result=subprocess.run([sys.executable,"-B","-c",code,str(self.path)],check=False)
        self.assertEqual(result.returncode,73)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(list(conn.iterdump()),before)
        self.assertEqual(app.bootstrap_database(str(self.path),require_owned_root=False)["version"],14)

    def test_orphan_parent_refuses_and_preserves_old_database(self):
        with closing(sqlite3.connect(self.path)) as conn,conn:
            conn.execute("INSERT INTO missed_questions(attempt_id,question_id,question_text) VALUES('orphan',1,'Keep me')")
        with closing(sqlite3.connect(self.path)) as conn:
            before=list(conn.iterdump())
        with self.assertRaisesRegex(RuntimeError,"missing or ambiguous"):
            app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(list(conn.iterdump()),before)

    def test_actual_legacy_rebuild_orphans_are_retained_detached_and_never_relinked(self):
        with closing(sqlite3.connect(self.path)) as conn,conn:
            # Use the actual shipped v2 rebuild; it intentionally creates a
            # snapshot table with no foreign keys, even at v13 afterwards.
            database._rebuild_legacy_missed_questions(conn,schema._columns(conn,"missed_questions"))
            self.assertEqual(conn.execute("PRAGMA foreign_key_list(missed_questions)").fetchall(),[])
            conn.execute("PRAGMA foreign_keys=ON")
            # A real parent deletion of the v2 table leaves its old snapshots.
            conn.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode) VALUES('deleted',2,0,1,0,'Exam')")
            conn.execute("INSERT INTO missed_questions(id,attempt_id,question_id,question_text) VALUES(11,'deleted',3,'Detached old fact')")
            conn.execute("INSERT INTO missed_questions(id,attempt_id,question_id,question_text) VALUES(12,'deleted',NULL,'Detached snapshot')")
            conn.execute("DELETE FROM attempts WHERE id='deleted'")
            raw=project(conn)
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn,conn:
            self.assertEqual({k:[tuple(r) for r in v] for k,v in project(conn).items()},raw)
            self.assertEqual([tuple(r) for r in conn.execute("SELECT id,owner_attempt_id,live_question_id FROM missed_questions ORDER BY id")],
                [(3,'exam',1),(4,'exam',None),(11,None,None),(12,None,None)])
            conn.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode) VALUES('deleted',2,0,1,0,'Exam')")
            # Reuse the original attempt and question identities: old orphans
            # remain detached from every current consumer and new results.
            self.assertFalse(conn.execute("SELECT 1 FROM missed_questions WHERE owner_attempt_id='deleted'").fetchone())
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE missed_questions SET live_question_id=3 WHERE id=11")
            schema.validate(conn)
            conn.execute("DELETE FROM attempts WHERE id='exam'")
            self.assertEqual([tuple(r) for r in conn.execute("SELECT id,owner_attempt_id,live_question_id FROM missed_questions ORDER BY id")],[(11,None,None),(12,None,None)])
            self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(app.bootstrap_database(str(self.path),require_owned_root=False)["status"],"current")

    def _make_legacy_public_reference(self):
        # Historical profile with separate public identifier and no old
        # parent FK: history previously used the alternate public reference.
        with closing(sqlite3.connect(self.path)) as conn,conn:
            conn.execute("ALTER TABLE attempts ADD COLUMN attempt_id TEXT")
            conn.execute("UPDATE attempts SET attempt_id='public-exam' WHERE id='exam'")
            conn.execute("ALTER TABLE missed_questions RENAME TO old_misses")
            conn.execute("""CREATE TABLE missed_questions (id INTEGER PRIMARY KEY AUTOINCREMENT,
                attempt_id TEXT NOT NULL, question_id INTEGER, correct_letters TEXT,question_text TEXT,
                choices_text TEXT,selected_letters TEXT,selected_text TEXT,correct_text TEXT,
                attempt_question_number INTEGER,question_type TEXT DEFAULT 'choice',response_json TEXT)""")
            conn.execute("INSERT INTO missed_questions SELECT * FROM old_misses")
            conn.execute("DROP TABLE old_misses")
            conn.execute("UPDATE missed_questions SET attempt_id='public-exam'")

    def test_legacy_public_attempt_reference_keeps_exact_owner(self):
        self._make_legacy_public_reference()
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn,conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT attempt_id,owner_attempt_id FROM missed_questions ORDER BY id")],
                             [('public-exam','exam'),('public-exam','exam')])
            conn.execute("DELETE FROM attempts WHERE id='exam'")
            self.assertEqual(conn.execute("SELECT count(*) FROM missed_questions").fetchone()[0],0)

    def test_ambiguous_public_attempt_reference_fails_before_migration_commit(self):
        self._make_legacy_public_reference()
        with closing(sqlite3.connect(self.path)) as conn,conn:
            conn.execute("INSERT INTO attempts(id,attempt_id,quiz_id,score,total,percent,mode) VALUES('other','public-exam',1,1,2,50,'Exam')")
        with closing(sqlite3.connect(self.path)) as conn:
            before=list(conn.iterdump())
        with self.assertRaisesRegex(RuntimeError,"missing or ambiguous"):
            app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(list(conn.iterdump()),before)

    def test_validator_rejects_wrong_owner_after_question_is_detached(self):
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn,conn:
            conn.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode) VALUES('second',1,1,2,50,'Exam')")
            conn.execute("DELETE FROM questions WHERE id=1")
            before=project(conn)
            for table in schema.EXAM_TABLES:
                conn.execute(f"UPDATE {table} SET owner_attempt_id='second' WHERE attempt_id='exam'")
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
                with self.assertRaisesRegex(RuntimeError,"conflicting historical attempt owner"):
                    schema.validate(conn)
                conn.execute(f"UPDATE {table} SET owner_attempt_id='exam' WHERE attempt_id='exam'")
                schema.validate(conn)
                self.assertEqual(project(conn),before)

    def test_explicit_old_primary_authority_preserved_but_ambiguous_lookup_refused(self):
        with closing(sqlite3.connect(self.path)) as conn,conn:
            conn.execute("ALTER TABLE attempts ADD COLUMN attempt_id TEXT")
            conn.execute("INSERT INTO attempts(id,attempt_id,quiz_id,score,total,percent,mode) VALUES('other','exam',1,1,2,50,'Exam')")
        # Exact original FK points to PK 'exam', not the new public alias.
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT owner_attempt_id FROM missed_questions WHERE id=3").fetchone()[0],"exam")
            self.assertIsNone(app._resolve_attempt_row(conn.cursor(),"exam"))
            self.assertIsNotNone(app._resolve_attempt_row(conn.cursor(),"other"))
            schema.validate(conn)

    def test_required_historical_index_shapes_and_constraints(self):
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn:
            for replacement, expected in (
                ("", "unique event/response sequence"),
                ("UNIQUE(session_id,event_id)", "unique event/response sequence"),
            ):
                with self.subTest(replacement=replacement):
                    conn.execute("BEGIN IMMEDIATE")
                    sql=conn.execute("SELECT sql FROM sqlite_master WHERE name='study_responses'").fetchone()[0]
                    old=sql.replace("UNIQUE(session_id, sequence),", (replacement+",") if replacement else "")
                    conn.execute("ALTER TABLE study_responses RENAME TO old_responses")
                    conn.execute(old)
                    conn.execute("INSERT INTO study_responses SELECT * FROM old_responses")
                    conn.execute("DROP TABLE old_responses")
                    for statement in schema.INDEXES:
                        conn.execute(statement)
                    with self.assertRaisesRegex(RuntimeError,expected):
                        schema.validate(conn)
                    conn.rollback()
                    schema.validate(conn)
            for index, wrong in (
                ("idx_answers_question","CREATE INDEX idx_answers_question ON attempt_answers(selected_labels)"),
                ("idx_study_responses_question","CREATE INDEX idx_study_responses_question ON study_responses(question_id,sequence,session_id)"),
            ):
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DROP INDEX "+index);conn.execute(wrong)
                with self.assertRaisesRegex(RuntimeError,"invalid required index"):
                    schema.validate(conn)
                conn.rollback()
                schema.validate(conn)

    def test_grade_and_identity_values_are_exact_without_rewriting_free_form_storage(self):
        app.bootstrap_database(str(self.path), require_owned_root=False)
        with closing(database.get_db(self.path)) as conn:
            before=project(conn)
            invalid=(
                ("study_responses","was_correct",2),("study_responses","was_correct","not-a-grade"),
                ("study_legacy_responses","was_correct",2),("attempt_answers","was_correct",2),
                ("study_responses","ordinal",0),("study_responses","ordinal",1.5),
                ("study_legacy_responses","question_id","not-an-id"),
                ("missed_questions","attempt_question_number",1.5),
                ("study_responses","event_id",sqlite3.Binary(b"bad-id")),
            )
            for table,column,value in invalid:
                with self.subTest(table=table,column=column,value=value):
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(f"UPDATE {table} SET {column}=? WHERE rowid=(SELECT min(rowid) FROM {table})",(value,))
                    with self.assertRaisesRegex(RuntimeError,"invalid identity or grade"):
                        schema.validate(conn)
                    conn.rollback()
                    self.assertEqual(project(conn),before)
            self.assertEqual(conn.execute("SELECT typeof(selected_labels) FROM attempt_answers WHERE id=7").fetchone()[0],"blob")
            schema.validate(conn)

    def test_explicit_quiz_delete_cascades_owned_history_only(self):
        app.bootstrap_database(str(self.path),require_owned_root=False)
        with closing(database.get_db(self.path)) as conn,conn:
            conn.execute("DELETE FROM quizzes WHERE id=1")
            for table in ("attempt_answers","missed_questions","study_responses"):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM study_legacy_responses").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT count(*) FROM quizzes WHERE id=2").fetchone()[0],1)


class PortableBackupTests(unittest.TestCase):
    def test_legacy_orphan_preupgrade_backup_and_real_restore_keep_detached_facts(self):
        from tests.test_history_upgrade_startup import fixture, cli, free_port
        from dlms.persistence import history_upgrade
        temporary=tempfile.TemporaryDirectory(prefix="dlms-orphan-portable-")
        self.addCleanup(temporary.cleanup)
        root=fixture(Path(temporary.name)/"old")
        with closing(sqlite3.connect(root/"results.db")) as db,db:
            database._rebuild_legacy_missed_questions(db,schema._columns(db,"missed_questions"))
            db.execute("CREATE INDEX idx_missed_questions_attempt_number ON missed_questions(attempt_id,attempt_question_number)")
            qid=db.execute("SELECT id FROM questions ORDER BY id LIMIT 1").fetchone()[0]
            db.execute("INSERT INTO missed_questions(attempt_id,question_id,question_text,attempt_question_number) VALUES('legacy-deleted',?,'Unowned preserved snapshot',1)",(qid,))
            db.execute("INSERT INTO missed_questions(attempt_id,question_id,question_text,attempt_question_number) VALUES('legacy-deleted',NULL,'Unowned preserved snapshot 2',2)")
            raw=project(db)
        result=cli(root,["--upgrade-history-offline"],port=free_port())
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(history_upgrade.inspect(root),14)
        archive,=list((root/"backups").glob("*.zip"))
        original_hash=hashlib.sha256(archive.read_bytes()).hexdigest()
        with history_upgrade._archive_database(archive) as old, closing(sqlite3.connect(old)) as db:
            self.assertEqual(project(db),raw)
        with closing(database.get_db(root/"results.db")) as current:
            self.assertEqual({k:[tuple(r) for r in v] for k,v in project(current).items()},raw)
            self.assertEqual([tuple(r) for r in current.execute("SELECT owner_attempt_id,live_question_id FROM missed_questions WHERE attempt_id='legacy-deleted'")],[(None,None),(None,None)])

        t=foundation.StudySessionTests();t.setUp();self.addCleanup(t.doCleanups)
        stage=Path(app.APP_DATA_DIR)/"backup_restore_staging";stage.mkdir(exist_ok=True)
        with mock.patch.object(app,"BACKUP_RESTORE_STAGING_FOLDER",str(stage)):
            with archive.open("rb") as file:
                response=t.client.post("/settings/backup/restore/stage",data={"backup_file":(file,"legacy-orphan-v13.zip")},headers=t.headers)
            self.assertEqual(response.status_code,200,response.data[:700])
            token,=[p.name for p in stage.iterdir() if p.is_dir()]
            response=t.client.post("/settings/backup/restore/confirm/"+token,headers=t.headers)
            self.assertEqual(response.status_code,200,response.data[:700])
        with closing(app.get_db()) as db,db:
            self.assertEqual({k:[tuple(r) for r in v] for k,v in project(db).items()},raw)
            quiz_id=db.execute("SELECT id FROM quizzes ORDER BY id LIMIT 1").fetchone()[0]
            db.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode) VALUES('legacy-deleted',?,0,1,0,'Exam')",(quiz_id,))
        # Actual public history and Anki must not reattach NULL-owned rows
        # when the same old recorded attempt identity is reused later.
        response=t.client.get("/api/missed_questions?attempt=legacy-deleted")
        self.assertEqual(response.status_code,200,response.data)
        self.assertNotIn(b"Unowned preserved snapshot",response.data)
        self.assertEqual(app._load_anki_attempt_missed_rows("legacy-deleted"),[])
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),original_hash)
        recovered,_=app._create_dlms_backup("detached-history-v14")
        with history_upgrade._archive_database(recovered) as restored, closing(database.get_db(restored)) as db:
            schema.validate(db)
            self.assertEqual([tuple(r) for r in db.execute("SELECT owner_attempt_id,live_question_id FROM missed_questions WHERE attempt_id='legacy-deleted'")],[(None,None),(None,None)])

    def test_authentic_v13_portable_archive_through_actual_restore_routes(self):
        root=Path(__file__).parent/"fixtures/history_v13"
        archive=root/"portable.zip"
        expected_hash="9e24dc04ac1d6bad0f16d901f32d73dd960b5271556ea722bd6107cede92c754"
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),expected_hash)
        old=json.loads((root/"portable-rows.json").read_text())
        t=foundation.StudySessionTests(); t.setUp(); self.addCleanup(t.doCleanups)
        stage=Path(app.APP_DATA_DIR)/"backup_restore_staging"; stage.mkdir(exist_ok=True)
        with mock.patch.object(app,"BACKUP_RESTORE_STAGING_FOLDER",str(stage)):
            with archive.open("rb") as file:
                response=t.client.post("/settings/backup/restore/stage",
                        data={"backup_file":(file,"v13.zip")},headers=t.headers)
            self.assertEqual(response.status_code,200,response.data[:700])
            tokens=[p.name for p in stage.iterdir() if p.is_dir()]
            self.assertEqual(len(tokens),1)
            response=t.client.post("/settings/backup/restore/confirm/"+tokens[0],headers=t.headers)
            self.assertEqual(response.status_code,200,response.data[:700])
        with closing(app.get_db()) as db:
            self.assertEqual(db.execute("SELECT version FROM schema_meta").fetchone()[0],14)
            for table, old_rows in old.items():
                if table=="attempts":
                    columns=[r[1] for r in db.execute("PRAGMA table_info(attempts)")]
                else:
                    columns=schema._expected_columns(table,schema._columns(db,table))
                new_rows=[list(r) for r in db.execute(f"SELECT rowid,{','.join(columns)} FROM {table} ORDER BY rowid")]
                self.assertEqual(new_rows,old_rows,table)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),expected_hash)
        self.assertEqual(len(list(Path(app.BACKUP_FOLDER).glob("*.zip"))),1)


    def test_malformed_owner_in_real_uploaded_archive_is_rejected_without_live_change(self):
        t=foundation.StudySessionTests(); t.setUp(); self.addCleanup(t.doCleanups)
        root=Path(app.APP_DATA_DIR)
        with closing(app.get_db()) as conn,conn:
            for aid in ("first","second"):
                conn.execute("INSERT INTO attempts(id,quiz_id,score,total,percent,mode,completed_at) VALUES(?,?,0,1,0,'Exam','2026-12-30T10:00:00')",(aid,t.quiz_id))
            conn.execute("INSERT INTO missed_questions(attempt_id,owner_attempt_id,question_id,live_question_id,question_text,attempt_question_number) VALUES('first','first',NULL,NULL,'First historical modern miss',1)")
            conn.execute("INSERT INTO attempt_answers(attempt_id,owner_attempt_id,question_id,live_question_id,selected_labels,was_correct) VALUES('first','first',999,NULL,'C',0)")
        with closing(app.get_db()) as db:
            before=list(db.iterdump())
        valid,_=app._create_dlms_backup("synthetic-owner-validation")
        stage=root/"backup_restore_staging";stage.mkdir(exist_ok=True)
        for table in schema.EXAM_TABLES:
            with self.subTest(table=table):
                # Construct a valid ZIP envelope and FK-clean DB with only
                # the recorded-owner relation tampered. No real data.
                with tempfile.TemporaryDirectory(prefix="owner-fixture-") as scratch:
                    scratch=Path(scratch); bad_db=scratch/"results.db"; bad_zip=scratch/"malformed.zip"
                    with zipfile.ZipFile(valid) as source:
                        members={name:source.read(name) for name in source.namelist()}
                    db_name="DLMS_DATA/results.db"; old_size=len(members[db_name])
                    bad_db.write_bytes(members[db_name])
                    with closing(database.get_db(bad_db)) as db,db:
                        db.execute(f"UPDATE {table} SET owner_attempt_id='second' WHERE attempt_id='first'")
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                    members[db_name]=bad_db.read_bytes()
                    manifest=json.loads(members["DLMS_BACKUP_MANIFEST.json"])
                    manifest["total_uncompressed_bytes"]+=len(members[db_name])-old_size
                    members["DLMS_BACKUP_MANIFEST.json"]=json.dumps(manifest).encode()
                    with zipfile.ZipFile(bad_zip,"w",zipfile.ZIP_DEFLATED) as archive:
                        for name,value in members.items():archive.writestr(name,value)
                    # Envelope checks pass, but the actual read-only DB
                    # validator refuses the mismatched owner before swap.
                    app._validate_dlms_backup(bad_zip)
                    with self.assertRaisesRegex(RuntimeError,"conflicting historical attempt owner"):
                        app._validate_restored_sqlite(bad_db)
                    bad_hash=hashlib.sha256(bad_zip.read_bytes()).hexdigest()
                    with mock.patch.object(app,"BACKUP_RESTORE_STAGING_FOLDER",str(stage)):
                        with bad_zip.open("rb") as file:
                            response=t.client.post("/settings/backup/restore/stage",
                                data={"backup_file":(file,"malformed.zip")},headers=t.headers)
                        self.assertEqual(response.status_code,400,response.data[:700])
                    self.assertEqual(hashlib.sha256(bad_zip.read_bytes()).hexdigest(),bad_hash)
                    with closing(app.get_db()) as db:
                        self.assertEqual(list(db.iterdump()),before)
        # A duplicate public alias must not expose the other attempt's data.
        with closing(app.get_db()) as db,db:
            db.execute("ALTER TABLE attempts ADD COLUMN attempt_id TEXT")
            db.execute("UPDATE attempts SET attempt_id='first' WHERE id='second'")
            db.execute("INSERT INTO missed_questions(attempt_id,owner_attempt_id,question_text,attempt_question_number) VALUES('second','second','Second private historical miss',1)")
        response=t.client.get("/api/missed_questions?attempt=first")
        self.assertEqual(response.status_code,404,response.data)
        self.assertNotIn(b"Second private historical miss",response.data)


    def test_duplicate_and_gap_backup_without_unique_sequence_is_rejected(self):
        from dlms.services import study_sessions
        t=foundation.StudySessionTests();t.setUp();self.addCleanup(t.doCleanups)
        for sequence in (1,2,3):
            self.assertEqual(t.save(t.payload(sequence,correct=False)).status_code,200)
        self.assertEqual(t.finish(3).status_code,200)
        with closing(app.get_db()) as conn:
            before=list(conn.iterdump())
        valid,_=app._create_dlms_backup("synthetic-sequence-validation")
        stage=Path(app.APP_DATA_DIR)/"backup_restore_staging";stage.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="sequence-fixture-") as scratch:
            scratch=Path(scratch);bad_db=scratch/"results.db";bad_zip=scratch/"gap.zip"
            with zipfile.ZipFile(valid) as source:
                members={name:source.read(name) for name in source.namelist()}
            db_name="DLMS_DATA/results.db"; old_size=len(members[db_name]);bad_db.write_bytes(members[db_name])
            with closing(database.get_db(bad_db)) as conn,conn:
                sql=conn.execute("SELECT sql FROM sqlite_master WHERE name='study_responses'").fetchone()[0]
                conn.execute("ALTER TABLE study_responses RENAME TO old_responses")
                conn.execute(sql.replace("UNIQUE(session_id, sequence),",""))
                conn.execute("INSERT INTO study_responses SELECT * FROM old_responses")
                conn.execute("DROP TABLE old_responses")
                for statement in schema.INDEXES:conn.execute(statement)
                conn.execute("UPDATE study_responses SET sequence=1 WHERE sequence=2")
                self.assertEqual([r[0] for r in conn.execute("SELECT sequence FROM study_responses ORDER BY sequence")],[1,1,3])
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
                saved=conn.execute("SELECT * FROM study_sessions WHERE id='session-one'").fetchone()
                self.assertFalse(study_sessions.public_session(conn.cursor(),saved)["sequence_complete"])
                with self.assertRaisesRegex(RuntimeError,"unique event/response sequence"):
                    schema.validate(conn)
            members[db_name]=bad_db.read_bytes()
            manifest=json.loads(members["DLMS_BACKUP_MANIFEST.json"]);manifest["total_uncompressed_bytes"]+=len(members[db_name])-old_size
            members["DLMS_BACKUP_MANIFEST.json"]=json.dumps(manifest).encode()
            with zipfile.ZipFile(bad_zip,"w",zipfile.ZIP_DEFLATED) as archive:
                for name,value in members.items():archive.writestr(name,value)
            app._validate_dlms_backup(bad_zip)
            with self.assertRaisesRegex(RuntimeError,"unique event/response sequence"):
                app._validate_restored_sqlite(bad_db)
            with mock.patch.object(app,"BACKUP_RESTORE_STAGING_FOLDER",str(stage)):
                with bad_zip.open("rb") as file:
                    response=t.client.post("/settings/backup/restore/stage",data={"backup_file":(file,"gap.zip")},headers=t.headers)
                self.assertEqual(response.status_code,400,response.data[:700])
            with closing(app.get_db()) as db:
                self.assertEqual(list(db.iterdump()),before)


    def test_wrong_answer_text_affinity_backup_cannot_flip_false_to_true(self):
        t=foundation.StudySessionTests();t.setUp();self.addCleanup(t.doCleanups)
        self.assertEqual(t.save(t.payload(1,correct=False)).status_code,200)
        self.assertEqual(t.finish(1).status_code,200)
        self.assertFalse(t.facts()["observations"]["0"]["first"]["correct"])
        with closing(app.get_db()) as db:
            before=list(db.iterdump())
        valid,_=app._create_dlms_backup("synthetic-grade-affinity")
        stage=Path(app.APP_DATA_DIR)/"backup_restore_staging";stage.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="grade-type-fixture-") as scratch:
            scratch=Path(scratch);bad_db=scratch/"results.db";bad_zip=scratch/"wrong-grade.zip"
            with zipfile.ZipFile(valid) as source:
                members={name:source.read(name) for name in source.namelist()}
            db_name="DLMS_DATA/results.db";old_size=len(members[db_name]);bad_db.write_bytes(members[db_name])
            with closing(database.get_db(bad_db)) as db,db:
                sql=db.execute("SELECT sql FROM sqlite_master WHERE name='study_responses'").fetchone()[0]
                db.execute("ALTER TABLE study_responses RENAME TO old_responses")
                db.execute(sql.replace("was_correct INTEGER","was_correct TEXT"))
                db.execute("INSERT INTO study_responses SELECT * FROM old_responses")
                db.execute("DROP TABLE old_responses")
                for statement in schema.INDEXES:db.execute(statement)
                self.assertEqual(tuple(db.execute("SELECT was_correct,typeof(was_correct) FROM study_responses").fetchone()),("0","text"))
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                with self.assertRaisesRegex(RuntimeError,"invalid declared type for was_correct"):
                    schema.validate(db)
            members[db_name]=bad_db.read_bytes()
            manifest=json.loads(members["DLMS_BACKUP_MANIFEST.json"])
            manifest["total_uncompressed_bytes"]+=len(members[db_name])-old_size
            members["DLMS_BACKUP_MANIFEST.json"]=json.dumps(manifest).encode()
            with zipfile.ZipFile(bad_zip,"w",zipfile.ZIP_DEFLATED) as archive:
                for name,value in members.items():archive.writestr(name,value)
            app._validate_dlms_backup(bad_zip)
            with self.assertRaisesRegex(RuntimeError,"invalid declared type for was_correct"):
                app._validate_restored_sqlite(bad_db)
            original_hash=hashlib.sha256(bad_zip.read_bytes()).hexdigest()
            with mock.patch.object(app,"BACKUP_RESTORE_STAGING_FOLDER",str(stage)):
                with bad_zip.open("rb") as file:
                    response=t.client.post("/settings/backup/restore/stage",
                        data={"backup_file":(file,"wrong-grade.zip")},headers=t.headers)
                self.assertEqual(response.status_code,400,response.data[:700])
            self.assertEqual(hashlib.sha256(bad_zip.read_bytes()).hexdigest(),original_hash)
            with closing(app.get_db()) as db:self.assertEqual(list(db.iterdump()),before)
        self.assertFalse(t.facts()["observations"]["0"]["first"]["correct"])
