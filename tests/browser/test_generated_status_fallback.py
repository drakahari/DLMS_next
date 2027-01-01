"""A transient status read must not silently omit generated Study completion."""
import json
import sqlite3
import pytest
from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark


@pytest.mark.parametrize("generated", [True, False])
def test_unknown_initial_generated_status_uses_authoritative_completion(browser_stack, generated):
    browser=browser_stack.browser
    qid=browser_stack.metadata["critical_id"]
    if generated:
        with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
            conn.execute("UPDATE quizzes SET generation_kind='native_spaced_review' WHERE id=?",(qid,))
    browser.navigate(f"{browser_stack.base_url}/quizzes/{browser_stack.metadata['critical_html']}")
    browser.wait_for("quizRecoveryReady === true")
    # This is the exact fallback value stored by loadQuiz when the status
    # request receives an error. Simulate the first completion request also
    # failing and verify that recovery is retained until it is acknowledged.
    browser.evaluate("""(() => {
        generatedPracticeStatus = null;
        const original=window.fetch.bind(window);let fail=true;
        window.fetch=(...args)=>{if(fail && String(args[0]).includes('/api/generated-practice/complete')){
            fail=false;return Promise.resolve(new Response(JSON.stringify({error:'forced completion retry'}),{status:503,headers:{'Content-Type':'application/json'}}));}
            return original(...args);};
        return true;
    })()""")
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession !== null")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size === 0")
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='1']")
    browser.wait_for("studyLearningEventSaves.size === 0")
    browser.click("#finishReviewBtn")
    browser.wait_for("studyCompletionFailed === true && studyCompletionMessage.includes('forced completion retry')")
    browser.click("#finishReviewBtn")
    browser.wait_for("studyCompletionFailed === false && studyCompletionMessage.includes('Review completed')")
    assert browser.evaluate("generatedPracticeStatus.is_transient") is generated
    registry=json.loads((browser_stack.data_root/"config/quizzes.json").read_text())
    entry=next(row for row in registry if row["id"]==qid)
    assert bool(entry.get("generated_practice_completion")) is generated
