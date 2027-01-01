"""Real expiring CSRF signatures, unchanged one-hour TTL and exact retry identities."""
import json
import sqlite3
import time
import socket
from urllib.parse import urlsplit
import pytest
from tests.browser.test_critical_workflows import (
    browser_server, browser_stack, pytestmark, _new_regular_study_quiz,
)


def trace(browser, *, lost=""):
    browser.evaluate("""window.__csrfTrace=[];window.__heldComplete=null;window.__holdComplete=false;
      window.__lostPath=LOST;window.__lost=false;
      const original=window.fetch.bind(window);
      window.fetch=async(url,opts)=>{
        const path=String(url), tracked=['/record_attempt','/api/generated-practice/complete','/api/csrf-token','/api/browser-presence'].includes(path);
        const row={path,body:opts?.body||null};
        if(tracked)window.__csrfTrace.push(row);
        if(path==='/api/generated-practice/complete'&&window.__holdComplete){
          window.__holdComplete=false;await new Promise(resolve=>window.__heldComplete=resolve);
        }
        const result=await original(url,opts);
        if(tracked){row.status=result.status;row.code=(await result.clone().json().catch(()=>({}))).code;}
        if(path===window.__lostPath&&result.ok&&!window.__lost){window.__lost=true;throw Error('synthetic lost response after commit');}
        return result;
      };true""".replace("LOST",json.dumps(lost)))


def tracked(browser,path):
    return [r for r in browser.evaluate("window.__csrfTrace") if r["path"]==path]


def count(stack, quiz_id):
    with sqlite3.connect(stack.data_root/"results.db") as db:
        return db.execute("SELECT count(*) FROM attempts WHERE quiz_id=?",(quiz_id,)).fetchone()[0]


def start_exam(browser):
    browser.click(".exam-mode-btn")
    browser.click("#choices .choice[data-index='0']")
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='0']")
    browser.evaluate("window.confirm=()=>true;true")


@pytest.mark.parametrize("lost",["","/record_attempt"])
def test_exam_expired_csrf_exact_retry(browser_stack,lost):
    b=browser_stack.browser
    quiz_id,_=_new_regular_study_quiz(browser_stack,2)
    assert b.evaluate("examDurationMinutes") == 90
    trace(b,lost=lost)
    start_exam(b)
    # Simulate > 1h elapsed signing time inside an actual 90 minute Exam.
    (browser_stack.data_root/"browser-signing-clock.txt").write_text("3601")
    b.click("#submitBtn")
    b.wait_for("!examAttemptSaveInProgress && !!document.querySelector('#result button')")
    attempts=tracked(b,"/record_attempt")
    assert [r.get("status") for r in attempts]==[400,200],attempts
    assert attempts[0]["code"]=="csrf_failed" and attempts[0]["body"]==attempts[1]["body"]
    assert count(browser_stack,quiz_id)==1
    if lost:
        assert b.evaluate("!!pendingExamAttempt && !!window.__lost")
        b.click("#result button[onclick='retryExamAttemptSave()']")
        b.wait_for("!pendingExamAttempt && !examAttemptSaveInProgress")
        assert len(tracked(b,"/record_attempt"))==3
        assert all(r["body"]==attempts[0]["body"] for r in tracked(b,"/record_attempt"))
    else:
        assert not b.evaluate("!!pendingExamAttempt")
    assert count(browser_stack,quiz_id)==1


@pytest.mark.parametrize("mode",["Study","Exam"])
def test_generated_completion_expired_csrf_exact_retry(browser_stack,mode):
    b=browser_stack.browser
    quiz_id=browser_stack.metadata["critical_id"]
    attempts_before=count(browser_stack,quiz_id)
    # This ordinary HTTP server fixture also represents Desktop Server's web path.
    browser_stack.base_url=browser_stack.base_url.replace("127.0.0.1","dlms-http.test")
    with sqlite3.connect(browser_stack.data_root/"results.db") as db:
        db.execute("UPDATE quizzes SET generation_kind='smart_review' WHERE id=?",(quiz_id,))
    b.navigate(browser_stack.base_url+"/quizzes/"+browser_stack.metadata["critical_html"])
    b.wait_for("quizRecoveryReady && generatedPracticeStatus?.is_transient===true")
    assert b.evaluate("window.isSecureContext") is False
    trace(b,lost="/api/generated-practice/complete")
    b.evaluate("window.__holdComplete=true;true")
    if mode=="Study":
        b.click(".study-mode-btn");b.wait_for("!!durableStudySession")
        b.click("#choices .choice[data-index='0']");b.wait_for("studyLearningEventSaves.size===0")
        b.click("#nextBtn");b.click("#choices .choice[data-index='1']");b.wait_for("studyLearningEventSaves.size===0")
        b.click("#finishReviewBtn")
    else:
        start_exam(b);b.click("#submitBtn")
    b.wait_for("typeof window.__heldComplete==='function'")
    (browser_stack.data_root/"browser-signing-clock.txt").write_text("3601")
    b.evaluate("window.__heldComplete();true")
    b.wait_for("!studyCompletionInProgress && !examAttemptSaveInProgress")
    completions=tracked(b,"/api/generated-practice/complete")
    assert [r.get("status") for r in completions]==[400,200],completions
    assert completions[0]["code"]=="csrf_failed" and completions[0]["body"]==completions[1]["body"]
    registry=browser_stack.data_root/"config/quizzes.json"
    marker=next(x for x in json.loads(registry.read_text()) if x["id"]==quiz_id)["generated_practice_completion"]
    assert b.evaluate("window.__lost")
    if mode=="Study":
        assert b.evaluate("studyCompletionFailed")
        b.click("#finishReviewBtn")
    else:
        assert count(browser_stack,quiz_id)==attempts_before+1
        b.evaluate("retryGeneratedPracticeCompletion();true")
    b.wait_for("generatedPracticeStatus.completed===true && !studyCompletionInProgress && !examAttemptSaveInProgress")
    assert len(tracked(b,"/api/generated-practice/complete"))==3
    assert all(r["body"]==completions[0]["body"] for r in tracked(b,"/api/generated-practice/complete"))
    assert next(x for x in json.loads(registry.read_text()) if x["id"]==quiz_id)["generated_practice_completion"]==marker
    assert count(browser_stack,quiz_id)==attempts_before+int(mode=="Exam")


@pytest.fixture
def presence_browser(request,monkeypatch):
    # Accelerated monitor only; signing clock still advances through actual TTL.
    monkeypatch.setenv("DLMS_BROWSER_PRESENCE_TEST_GRACE_SECONDS","3")
    monkeypatch.setenv("DLMS_BROWSER_PRESENCE_TEST_TOKEN_TTL_SECONDS","0.8")
    monkeypatch.setenv("DLMS_BROWSER_PRESENCE_TEST_WAIT_FOR_CLIENT","1")
    return request.getfixturevalue("browser_stack")


def test_presence_expired_csrf_active_page(presence_browser):
    stack=presence_browser;b=stack.browser
    b.navigate(stack.base_url+"/")
    b.wait_for("window.dlmsBrowserPresence?.enabled===true")
    assert b.evaluate("window.dlmsBrowserPresence.heartbeat()")
    trace(b)
    (stack.data_root/"browser-signing-clock.txt").write_text("3601")
    result=b.evaluate("window.dlmsBrowserPresence.heartbeat()")
    rows=tracked(b,"/api/browser-presence")
    assert result and [r.get("status") for r in rows]==[400,200],rows
    assert rows[0]["code"]=="csrf_failed" and rows[0]["body"]==rows[1]["body"]
    # Shortened fixture heartbeat manually repeated over the shutdown grace.
    for _ in range(12):
        time.sleep(.3)
        assert b.evaluate("window.dlmsBrowserPresence.heartbeat()")
    # A closed page must still expire normally; test without a real server.
    b.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'));true")
    deadline=time.monotonic()+7
    while time.monotonic()<deadline:
        try:
            with socket.create_connection((urlsplit(stack.base_url).hostname,urlsplit(stack.base_url).port),timeout=.3):pass
        except OSError:return
        time.sleep(.1)
    pytest.fail("presence-enabled synthetic server did not stop after page close")

@pytest.mark.parametrize("outcome",["renewal_failure","close_during_renewal"])
def test_presence_expired_csrf_cannot_resurrect_closed_page(presence_browser,outcome):
    stack=presence_browser;b=stack.browser
    b.navigate(stack.base_url+"/")
    b.wait_for("window.dlmsBrowserPresence?.enabled===true")
    assert b.evaluate("dlmsBrowserPresence.heartbeat()")
    trace(b)
    b.evaluate("""window.__renewHeld=null;window.__renewSettled=false;
      const fetchBeforeRenew=window.fetch;
      window.fetch=async(url,opts)=>{
        if(String(url)==='/api/csrf-token'){
          await new Promise(resolve=>window.__renewHeld=resolve);
          if(FAIL)throw Error('synthetic renewal unavailable');
        }
        return fetchBeforeRenew(url,opts);
      };true""".replace("FAIL",json.dumps(outcome=="renewal_failure")))
    (stack.data_root/"browser-signing-clock.txt").write_text("3601")
    b.evaluate("dlmsBrowserPresence.heartbeat().then(value=>{window.__renewResult=value;window.__renewSettled=true});true")
    b.wait_for("typeof window.__renewHeld==='function'")
    if outcome=="close_during_renewal":
        b.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'));true")
        b.wait_for("window.__csrfTrace.some(r=>r.path==='/api/browser-presence'&&JSON.parse(r.body).event==='closed'&&r.status!==undefined)")
    b.evaluate("window.__renewHeld();true")
    b.wait_for("window.__renewSettled")
    assert b.evaluate("window.__renewResult") is False
    rows=tracked(b,"/api/browser-presence")
    present=[r for r in rows if json.loads(r["body"])["event"]=="present"]
    assert len(present)==1 and present[0].get("code")=="csrf_failed",rows
    if outcome=="close_during_renewal":
        assert b.evaluate("dlmsBrowserPresence.heartbeat()") is False
        assert len(tracked(b,"/api/browser-presence"))==2
    # In both cases genuine absence still permits the unchanged safety timeout.
    deadline=time.monotonic()+7
    while time.monotonic()<deadline:
        try:
            with socket.create_connection((urlsplit(stack.base_url).hostname,urlsplit(stack.base_url).port),timeout=.3):pass
        except OSError:return
        time.sleep(.1)
    pytest.fail("synthetic server did not stop after persistent renewal failure/page close")
