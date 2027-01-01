"""Mark the current untouched source after editing a historical Study card."""
from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark, _new_regular_study_quiz


def test_edited_study_can_mark_and_unmark_untouched_question(browser_stack):
    browser=browser_stack.browser
    _new_regular_study_quiz(browser_stack, 3)
    browser.click(".study-mode-btn")
    browser.wait_for("!!durableStudySession && !!reviewMarkContext")
    original=browser.evaluate("quizContentFingerprint")
    revision=browser.evaluate("durableStudySession.assessment_revision")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyQuestionCanEdit()")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("!!document.querySelector('#studyQuestionEditDialog[open]')")
    browser.evaluate("document.querySelector('#studyQuestionEditDialog textarea').value='New first source?';true")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion() && !!reviewMarkContext?.fingerprint")
    assert browser.evaluate("quizContentFingerprint") == original
    assert browser.evaluate("durableStudySession.assessment_revision") == revision
    assert browser.evaluate("reviewMarkContext.fingerprint") != original
    browser.click("#nextBtn")
    browser.click("#studyAnkiBtn")
    browser.wait_for("!reviewMarkPending && reviewMarkContext.indexes.includes(1)")
    browser.click("#studyAnkiBtn")
    browser.wait_for("!reviewMarkPending && !reviewMarkContext.indexes.includes(1)")
