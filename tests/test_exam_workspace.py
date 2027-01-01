'''Prevent one legitimate pending result from crossing a cleared/restored workspace.'''

from contextlib import closing
from io import BytesIO
import errno
from pathlib import Path
import re
import sqlite3
from unittest import mock

import pytest

from tests.test_backup_consistency import profile
from tests.test_study_sessions import dlms
from dlms.persistence import exam_workspace


def generation(case):
    return case.client.get(f"/api/study/quiz/{case.quiz_id}?recover=1").json["examGeneration"]


def payload(case, key, token):
    fields = dict(quizId=case.quiz_id, fingerprint=case.fingerprint(case.quiz_id), attemptId=key,
                  mode="Exam", score=1, total=1, percent=100,
                  responseDetails=[dict(attemptQuestionNumber=1, questionType="choice", wasCorrect=True, selected=["A"])])
    if token is not None:
        fields["workspaceGeneration"] = token
    return fields


def request(case, path="/record_attempt", **kwargs):
    return case.client.post(path, headers=case.headers, **kwargs)


def stage(case, archive, monkeypatch):
    root = Path(dlms.APP_DATA_DIR)
    monkeypatch.setattr(dlms, "BACKUP_RESTORE_STAGING_FOLDER", str(root / "backups/restore_staging"))
    r = request(case, "/settings/backup/restore/stage",
                data={"backup_file": (BytesIO(archive), "synthetic.zip")})
    assert r.status_code == 200, r.get_data(as_text=True)
    return re.search(r"/settings/backup/restore/confirm/([a-f0-9]{32})", r.get_data(as_text=True))[1]


def snapshot():
    with closing(dlms.get_db()) as conn:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY id")]
                for t in ("attempts", "attempt_answers", "missed_questions", "learning_events")}


def blocked(response):
    assert response.status_code == 409
    assert response.json["code"] == "exam_workspace_changed"
    assert "reopen the quiz" in response.json["error"]


def test_restore_allows_only_exact_existing_retry_or_current_workspace(profile, monkeypatch):
    old = generation(profile)
    retained = payload(profile, "retained-in-backup", old)
    pending = payload(profile, "lost-ack-after-backup", old)
    assert request(profile, json=retained).status_code == 200
    preserved = snapshot()
    backup, _ = dlms._create_dlms_backup()
    assert request(profile, json=pending).status_code == 200
    token = stage(profile, Path(backup).read_bytes(), monkeypatch)
    assert request(profile, f"/settings/backup/restore/confirm/{token}").status_code == 200
    new = generation(profile)
    assert new != old
    assert snapshot() == preserved
    blocked(request(profile, json=pending))
    blocked(request(profile, json=payload(profile, "legacy-open-before-restore", None)))
    exact = request(profile, json=retained)
    assert exact.status_code == 200 and exact.json["already_recorded"]
    assert snapshot() == preserved
    current = payload(profile, "fresh-exam-after-restore", new)
    assert request(profile, json=current).status_code == 200
    assert request(profile, json=current).json["already_recorded"]
    assert len(snapshot()["attempts"]) == 2


def test_clear_saved_results_rotates_atomically_without_clearing_study(profile):
    old = generation(profile)
    pending = payload(profile, "pending-before-clear", old)
    assert request(profile, json=pending).status_code == 200
    assert request(profile, "/api/clear_db_history").status_code == 200
    new = generation(profile)
    assert new != old
    cleared = snapshot()
    assert not cleared["attempts"] and cleared["learning_events"]
    assert profile.client.get(f"/api/study/quiz/{profile.quiz_id}?sessionId=session-one").json["session"]
    blocked(request(profile, json=pending))
    blocked(request(profile, json=payload(profile, "unversioned-pre-clear", None)))
    assert snapshot() == cleared
    fresh = payload(profile, "post-clear", new)
    assert request(profile, json=fresh).status_code == 200
    assert request(profile, json=fresh).json["already_recorded"]


def test_rejected_cancelled_and_rolled_back_restore_keeps_workspace(profile, monkeypatch):
    old = generation(profile)
    pending = payload(profile, "pending-during-rejected-restore", old)
    before = snapshot()
    backup, _ = dlms._create_dlms_backup()
    archive = Path(backup).read_bytes()
    token = stage(profile, archive, monkeypatch)
    assert request(profile, f"/settings/backup/restore/cancel/{token}").status_code in (302, 303)
    assert request(profile, f"/settings/backup/restore/confirm/{token}").status_code == 410
    assert generation(profile) == old and snapshot() == before
    token = stage(profile, archive, monkeypatch)
    did_promote = []
    def fail_after_apply(phase, _record):
        if phase == "live_apply_completed":
            with closing(dlms.get_db()) as conn:
                assert exam_workspace.state(conn.cursor())[0] != old
            did_promote.append(True)
            raise OSError(errno.ENOSPC, "Synthetic post-apply failure")
    with mock.patch.object(dlms, "_restore_operation_checkpoint", side_effect=fail_after_apply):
        failed = request(profile, f"/settings/backup/restore/confirm/{token}")
    assert did_promote and failed.status_code == 409
    assert b"pre-restore snapshot" in failed.data
    assert generation(profile) == old and snapshot() == before
    assert request(profile, json=pending).status_code == 200
    assert request(profile, json=pending).json["already_recorded"]


def test_reopen_and_migrate_previous_database_without_rewriting_attempts(profile, tmp_path):
    # Copy the DB before dropping only the additive version-13 table to model
    # a supported previous schema containing a committed result and evidence.
    committed = payload(profile, "legacy-saved-before-migration", None)
    assert request(profile, json=committed).status_code == 200
    before = snapshot()
    copied = tmp_path / "older-results.db"
    with closing(dlms.get_db()) as source, closing(sqlite3.connect(copied)) as destination:
        source.backup(destination)
        with destination:
            from tests.history_v13_fixture import replace_empty_exam_history_tables, replace_empty_study_fact_tables
            replace_empty_exam_history_tables(destination)
            replace_empty_study_fact_tables(destination)
            destination.execute("DROP TABLE exam_workspace")
            destination.execute("UPDATE schema_meta SET version = 12")
    migrated = dlms.bootstrap_database(str(copied), require_owned_root=False)
    assert migrated["from_version"] == 12 and migrated["version"] == dlms.DLMS_SCHEMA_VERSION
    with closing(sqlite3.connect(copied)) as db:
        assert [tuple(r) for r in db.execute("SELECT * FROM attempts ORDER BY id")] == before["attempts"]
        assert [tuple(r) for r in db.execute("SELECT * FROM learning_events ORDER BY id")] == before["learning_events"]
        state = tuple(exam_workspace.state(db.cursor()))
    assert state[1] == 0
    assert dlms.bootstrap_database(str(copied), require_owned_root=False)["status"] == "current"
    with closing(sqlite3.connect(copied)) as db:
        assert tuple(exam_workspace.state(db.cursor())) == state


def test_desktop_compatibility_and_stale_submission_not_retained(profile):
    from desktop.recovery import DurableActions, RecoveryFailure
    actions = DurableActions({"root": Path(dlms.APP_DATA_DIR)}, "synthetic", dlms)
    def envelope(key, gen):
        data = payload(profile, key, gen)
        return dict(kind="exam", fingerprint=data.pop("fingerprint"), payload=data)
    old = generation(profile)
    prior = envelope("desktop-before-clear", old)
    with mock.patch.object(actions, "_manifest", return_value={"uuid": "test", "epoch": 1}):
        assert actions.accept(prior)[1] == 200
        assert actions.accept(prior)[0]["already_recorded"]
        assert request(profile, "/api/clear_db_history").status_code == 200
        for data in (prior, envelope("legacy-desktop-tab", None)):
            with pytest.raises(RecoveryFailure) as failure:
                actions.accept(data)
            assert failure.value.code == "exam_workspace_changed"
        assert not list(actions.root.glob("*.json"))
        fresh = envelope("desktop-after-clear", generation(profile))
        assert actions.accept(fresh)[1] == 200
        assert actions.accept(fresh)[0]["already_recorded"]



@pytest.mark.parametrize("scope", ["exam", "quiz", "fresh"])
def test_desktop_maintenance_validates_workspace_rotation(profile, scope):
    from desktop import maintenance
    path = Path(dlms.DB_PATH)
    before = maintenance._tables(path)
    columns = maintenance._columns(path)
    core = {"exam": dlms._clear_persistent_history, "quiz": dlms._reset_quiz_library_core,
            "fresh": dlms._full_data_reset_core}[scope]
    core()
    after = maintenance._tables(path)
    maintenance._validate_result(scope, before, after, columns)
    for invalid in (before["exam_workspace"], [], [(1, "incorrect-marker", 1)],
                    [(1, after["exam_workspace"][0][1], 0)]):
        with pytest.raises(maintenance.MaintenanceUnresolved, match="workspace did not advance"):
            maintenance._validate_result(scope, before, {**after, "exam_workspace": invalid}, columns)


def test_unrelated_study_reset_keeps_exam_workspace(profile):
    from desktop import maintenance
    path = Path(dlms.DB_PATH)
    before = maintenance._tables(path)
    old = generation(profile)
    dlms._reset_learning_intelligence_core()
    after = maintenance._tables(path)
    maintenance._validate_result("learning", before, after, maintenance._columns(path))
    assert generation(profile) == old
    with pytest.raises(maintenance.MaintenanceUnresolved, match="Unrelated table changed"):
        maintenance._validate_result("learning", before, {**after, "exam_workspace": [(1, "a" * 32, 1)]},
                                     maintenance._columns(path))
