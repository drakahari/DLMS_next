"""Ordinary Firefox also retains and replays exact pending responses after editing."""
import sqlite3
from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark, _new_regular_study_quiz


def test_edited_carrier_migrates_exact_pending_response(browser_stack):
    browser=browser_stack.browser
    quiz_id,html=_new_regular_study_quiz(browser_stack,3)
    url=browser_stack.base_url+"/quizzes/"+html
    browser.click(".study-mode-btn")
    browser.wait_for("!!durableStudySession")
    revision=browser.evaluate("durableStudySession.assessment_revision")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyQuestionCanEdit()")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("!!document.querySelector('#studyQuestionEditDialog[open]')")
    browser.evaluate("document.querySelector('#studyQuestionEditDialog textarea').value='Changed synthetic source?';true")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion()")
    browser.click("#nextBtn")
    browser.evaluate("""(()=>{const actual=fetch.bind(window);window.fetch=(url,opts)=>String(url)==='/api/learning-events/study-response'
        ?Promise.reject(new Error('synthetic refused before acceptance')):actual(url,opts);return true})()""")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size===1 && [...studyLearningEventSaves.values()][0].state==='failed'")
    event=browser.evaluate("[...studyLearningEventSaves.values()][0].payload")
    browser.navigate(url)
    browser.wait_for("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')")
    assert "retry the original pending responses" in browser.evaluate("document.getElementById('durableStudyResume').innerText")
    browser.click("#durableStudyResume button")
    browser.wait_for("index===1 && studyLearningEventSaves.size===0 && document.getElementById('modeSelect').classList.contains('hidden')")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        row=conn.execute("SELECT sequence,was_correct,payload_json FROM study_responses WHERE event_id=?",(event["eventId"],)).fetchall()
    assert len(row)==1 and row[0][0]==event["sequence"] and row[0][1]==int(event["wasCorrect"])
    assert revision in row[0][2]
