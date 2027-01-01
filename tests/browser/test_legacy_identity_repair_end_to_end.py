"""The real browser repair controls must agree with the real backend."""
import sqlite3
from contextlib import closing
from zipfile import ZipFile

from tests.browser.test_critical_workflows import (
    _new_regular_study_quiz, browser_server, browser_stack, pytestmark,
)


def test_system_tools_repairs_two_original_quizzes_in_one_pass(browser_stack):
    browser = browser_stack.browser
    first, page = _new_regular_study_quiz(browser_stack, 5)
    second, _ = _new_regular_study_quiz(browser_stack, 4)
    path = browser_stack.data_root / "results.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("""UPDATE questions SET question_uid=NULL,canonical_question_uid=NULL
                         WHERE quiz_id IN (?,?) AND question_number=1""", (first, second))
        conn.commit()

    # Navigate to the real Flask page and use its real CSRF-authorized requests.
    browser.navigate(browser_stack.base_url + "/admin/maintenance")
    browser.wait_for("document.querySelector('#legacyIdentityPreview') && window.dlmsCsrfToken")
    browser.click("#legacyIdentityPreview")
    browser.wait_for("!document.querySelector('#legacyIdentityConfirm').hidden")
    assert browser.evaluate("document.querySelector('#legacyIdentityStatus').textContent.includes('2 questions in 2 quizzes')")
    assert not list(browser_stack.data_root.glob("backups/*legacy-question-identities*.zip"))
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM questions WHERE question_uid IS NULL").fetchone() == (2,)

    browser.click("#legacyIdentityApply")
    browser.wait_for("document.querySelector('#legacyIdentityStatus').textContent.includes('Repaired 2 questions in 2 quizzes')")
    backups = list(browser_stack.data_root.glob("backups/*legacy-question-identities*.zip"))
    assert len(backups) == 1
    with ZipFile(backups[0]) as z:
        assert "DLMS_DATA/results.db" in z.namelist()
        assert z.testzip() is None
    with closing(sqlite3.connect(path)) as conn:
        pairs = conn.execute("""SELECT question_uid,canonical_question_uid FROM questions
                                WHERE quiz_id IN (?,?) AND question_number=1""", (first, second)).fetchall()
        assert len(pairs) == 2 and len({a for a, _ in pairs}) == 2
        assert all(a and a == b for a, b in pairs)

    browser.click("#legacyIdentityPreview")
    browser.wait_for("document.querySelector('#legacyIdentityStatus').textContent.includes('No questions qualify')")
    assert browser.evaluate("document.querySelector('#legacyIdentityConfirm').hidden")
    browser.navigate(browser_stack.base_url + "/quizzes/" + page)
    browser.wait_for("quizRecoveryReady && quiz.length === 5")
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    browser.click("#choices .choice[data-index='1']")
    browser.wait_for("!document.querySelector('#studyQuestionEditControl').hidden")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
