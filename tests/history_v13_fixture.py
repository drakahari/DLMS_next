"""Authentic schema-13 table definitions for disposable old-profile fixtures."""
from pathlib import Path
import re

SQL = (Path(__file__).parent / "fixtures/history_v13/init.sql").read_text()


def replace_empty_exam_history_tables(conn):
    """Old schema-three tests retain exact historical Exam table shapes.

    Only empty fixture tables may be replaced. The pre-existing synthetic
    legacy test deliberately leaves later optional tables present to exercise
    idempotent earlier migrations; don't pretend v14 tables are old tables.
    """
    for table in ("attempt_answers", "missed_questions"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        conn.execute(f"DROP TABLE {table}")
        ddl = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\);", SQL, re.S)
        conn.execute(ddl[0])
    for statement in re.findall(r"CREATE INDEX IF NOT EXISTS .*?;", SQL, re.S):
        if " ON attempt_answers" in statement or " ON missed_questions" in statement:
            conn.execute(statement)


def replace_empty_study_fact_tables(conn):
    """Exact v13 Study response shapes for old schema workspace fixtures."""
    for table in ("study_responses","study_legacy_responses"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        conn.execute(f"DROP TABLE {table}")
        ddl=re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\);",SQL,re.S)
        conn.execute(ddl[0])
    for statement in re.findall(r"CREATE INDEX IF NOT EXISTS .*?;",SQL,re.S):
        if " ON study_responses" in statement or " ON study_legacy_responses" in statement:
            conn.execute(statement)
