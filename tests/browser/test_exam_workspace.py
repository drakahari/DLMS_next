"""Real browser recovery across the original Exam workspace."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.browser.test_critical_workflows import browser_server, browser_stack


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get("DLMS_RUN_BROWSER_TESTS") != "1", reason="isolated Firefox only"),
]


def rows(stack):
    with closing(sqlite3.connect(stack.data_root / "results.db")) as db:
        return db.execute("SELECT id, score, total FROM attempts ORDER BY id").fetchall()


def take_exam(browser):
    browser.click(".exam-mode-btn")
    browser.click("#choices .choice[data-index='1']")
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='1']")
    browser.evaluate("window.confirm=()=>true; true")
    browser.click("#submitBtn")


def saved_checkpoint(browser, quiz_id):
    key = json.dumps(f"dlms.quiz-progress.v1:{quiz_id}")
    return browser.evaluate(f"JSON.parse(localStorage.getItem({key}))")


@pytest.mark.parametrize("boundary", ["restore", "clear", "ordinary-reload"])
def test_lost_exam_acknowledgement_cannot_cross_workspace(browser_stack, browser_server, boundary):
    b, base = browser_stack.browser, browser_stack.base_url
    # This stack owns a new Flask subprocess, profile, port and Firefox browser.
    root = browser_stack.data_root.resolve()
    assert root.is_relative_to(browser_server.work_root.resolve())
    assert root == Path(browser_server.env["QUIZAPP_DATA_DIR"]).resolve()
    qid = browser_stack.metadata["critical_id"]
    quiz_url = base + "/quizzes/" + browser_stack.metadata["critical_html"]
    initial = rows(browser_stack)
    b.navigate(quiz_url)
    b.wait_for("quizRecoveryReady === true")
    b.evaluate(
        "window.__fetchForExam=window.fetch.bind(window); window.fetch=async (...args)=>{"
        "const r=await window.__fetchForExam(...args);"
        "if(String(args[0]).includes('/record_attempt')) throw new Error('Synthetic lost acknowledgement');"
        "return r;}; true"
    )
    take_exam(b)
    b.wait_for("document.getElementById('result').textContent.includes('not confirmed as retained or saved')")
    submitted = rows(browser_stack)
    assert len(submitted) == len(initial) + 1
    checkpoint = saved_checkpoint(b, qid)
    old = checkpoint["timer"]["workspaceGeneration"]
    pending = checkpoint["pendingAttempt"]
    assert pending and any(row[0] == pending["attemptId"] for row in submitted)

    if boundary == "restore":
        original = b.context
        b.context = b.command("browsingContext.create", {"type": "tab"})["context"]
        b.activate()
        b.navigate(base + "/settings/backup")
        b.wait_for("document.querySelector('#backupFile')")
        b.set_files("#backupFile", [browser_stack.metadata["restore_path"]])
        b.click("form[action='/settings/backup/restore/stage'] button[type='submit']")
        b.wait_for_page_ready("document.querySelector('h1')?.textContent.includes('Review backup before restore')")
        b.click("form[action*='/restore/confirm/'] button[type='submit']")
        b.wait_for_page_ready("document.querySelector('h1')?.textContent.includes('Restore complete')", timeout=15)
        assert rows(browser_stack) == initial
        b.context = original
        b.activate()
        b.evaluate("window.fetch=window.__fetchForExam; true")
        b.click("button[onclick='retryExamAttemptSave()']")
    else:
        if boundary == "clear":
            b.navigate(base + "/settings/reset-remove")
            b.wait_for("document.querySelector('#clearDBBtn')")
            b.evaluate("window.confirm=()=>true; true")
            b.click("#clearDBBtn")
            b.wait_for("document.querySelector('#clearDBStatus').textContent.toLowerCase().includes('history cleared')")
            assert rows(browser_stack) == []
        b.navigate(quiz_url)
        b.wait_for("document.querySelector('.quiz-recovery-resume')?.textContent.includes('Finish Saving')")
        assert saved_checkpoint(b, qid)["timer"]["workspaceGeneration"] == old
        b.click(".quiz-recovery-resume")

    if boundary == "ordinary-reload":
        b.wait_for("document.getElementById('result').textContent.includes('saved successfully')")
        assert rows(browser_stack) == submitted
        assert saved_checkpoint(b, qid) is None
        return

    b.wait_for("document.getElementById('result').textContent.includes('workspace was restored or cleared')")
    assert "Check History" in b.evaluate("document.getElementById('result').innerText")
    assert not b.evaluate("[...document.querySelectorAll('#result button')].some(e=>e.textContent.includes('Retry Saving Attempt'))")
    after = saved_checkpoint(b, qid)
    if boundary == "clear":
        assert after["timer"]["workspaceGeneration"] == old and after["pendingAttempt"] == pending
    else:
        # Successful Restore already clears local checkpoints by design. The
        # old tab still holds the failed pending action, but cannot save it.
        assert after is None
        assert b.evaluate("pendingExamAttempt.attemptId") == pending["attemptId"]
    assert rows(browser_stack) == (initial if boundary == "restore" else [])
    b.navigate(quiz_url)
    b.wait_for("quizRecoveryReady === true")
    if boundary == "clear":
        b.wait_for("document.querySelector('.quiz-recovery-start-over')")
        b.evaluate("window.confirm=()=>true; true")
        b.click(".quiz-recovery-start-over")
        b.wait_for("document.querySelector('.quiz-recovery-panel')?.hidden")
    take_exam(b)
    b.wait_for("document.getElementById('result').textContent.includes('saved successfully')")
    fresh = rows(browser_stack)
    assert len(fresh) == (len(initial) if boundary == "restore" else 0) + 1
    assert not any(row[0] == pending["attemptId"] for row in fresh)
