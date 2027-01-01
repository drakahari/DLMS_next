"""Independent Firefox user contexts on a common isolated server."""
import json
import sqlite3

import pytest
from tests.browser.test_critical_workflows import (
    browser_server, browser_stack, _new_regular_study_quiz, _study_mistakes_browser_source,
)

pytestmark=pytest.mark.browser

def read(db, query, *args):
    with sqlite3.connect(db) as conn:
        return conn.execute(query, args).fetchall()

def test_generated_cross_context_dashboard(browser_stack):
    s = browser_stack
    b = s.browser
    db = s.data_root / 'results.db'
    _, _, original_sid = _study_mistakes_browser_source(s)
    original_history = read(db, 'select * from study_responses where session_id=? order by sequence', original_sid)
    b.click('#practiceMissedQuestionsBtn')
    b.wait_for('location.pathname.startsWith("/quizzes/smart_review_") && quizRecoveryReady && !!durableStudySession')
    sid = b.evaluate('learningSessionId')
    qid = b.evaluate('durableStudySession.quiz_id')
    b.click('#choices .choice[data-index="1"]')
    b.wait_for('studyLearningEventSaves.size===0')
    b.click('#nextBtn')
    b.wait_for('index===1')
    b.evaluate('durableStudyPositionSave.then(()=>true)')
    # Keep old Study tab live; inspect a same-browser Dashboard in another tab.
    original = b.context
    dashboard = b.command('browsingContext.create', {'type': 'tab'})['context']
    before = read(db, 'select * from study_sessions where id=?', sid)
    b.context = dashboard
    b.navigate(s.base_url + '/')
    b.wait_for('!document.getElementById("serverSavedStudy").hidden')
    card = f'[data-quiz-id="{qid}"]'
    assert b.evaluate(f'document.querySelectorAll(`#continueStudyPanel {card}`).length') == 1
    assert b.evaluate(f'!!document.querySelector(`#serverSavedStudyList {card} [data-clear-recovery]`)')
    assert read(db, 'select * from study_sessions where id=?', sid) == before
    user = b.command('browser.createUserContext', {})['userContext']
    second = b.command('browsingContext.create', {'type': 'tab', 'userContext': user})['context']
    try:
        b.context = second
        b.navigate(s.base_url + '/')
        b.wait_for('!document.getElementById("serverSavedStudy").hidden')
        assert b.evaluate(f'document.querySelectorAll(`#continueStudyPanel {card}`).length') == 1
        assert b.evaluate(f'document.querySelector(`#serverSavedStudyList {card} a`).search') == '?resumeStudy=' + sid
        assert read(db, 'select * from study_sessions where id=?', sid) == before
        b.navigate(s.base_url + '/library?view=visible&smart=unfinished')
        b.wait_for('document.body.classList.contains("library-smart-view-ready")')
        assert b.evaluate('document.querySelector("#libraryThisViewStat strong").textContent') == '0'
        b.navigate(s.base_url + '/')
        b.wait_for('!document.getElementById("serverSavedStudy").hidden')
        b.click("#serverSavedStudyList " + card + " a")
        b.wait_for('quizRecoveryReady && document.querySelector("#durableStudyResume button")')
        assert read(db, 'select * from study_sessions where id=?', sid) == before
        b.click('#durableStudyResume button')
        b.wait_for('!!durableStudySession && index===1')
        assert b.evaluate('learningSessionId') == sid
        assert b.evaluate('userAnswers.q0') == [1]
        # Explicit takeover comes from the trusted action, never from discovery.
        after_claim = read(db, 'select * from study_responses where session_id=? order by sequence', sid)
        b.context = original
        b.click('#choices .choice[data-index="1"]')
        b.wait_for('document.querySelector(".study-learning-save-message")?.textContent.includes("another tab")')
        assert read(db, 'select * from study_responses where session_id=? order by sequence', sid) == after_claim
        b.context = second
        b.click('#choices .choice[data-index="0"]')
        b.wait_for('studyLearningEventSaves.size===0')
        b.click('#finishReviewBtn')
        b.wait_for('durableStudySession.completed_at !== null')
        assert read(db, 'select count(*) from study_sessions where quiz_id=?', qid) == [(1,)]
        assert read(db, 'select * from study_responses where session_id=? order by sequence', original_sid) == original_history
        b.navigate(s.base_url + '/')
        b.wait_for('document.getElementById("dailyReviewCount").textContent!=="Loading…"')
        assert b.evaluate('document.getElementById("serverSavedStudy").hidden')
        print("PASS generated dashboard exact link, browser duplicate merge, no ownership on GET, stale owner refusal, completion and original history")
    finally:
        b.context = original
        b.command('browsingContext.close', {'context': second})
        b.command('browser.removeUserContext', {'userContext': user})
        b.command('browsingContext.close', {'context': dashboard})


@pytest.mark.parametrize("mixed", [False, True])
def test_older_server_review_visibility_and_stale_link(browser_stack, mixed):
    s = browser_stack
    b = s.browser
    db = s.data_root / 'results.db'
    if mixed:
        source_id, _, _ = _study_mistakes_browser_source(s)
        b.navigate(s.base_url + '/quiz-composer/study-mistakes?quizzes=' + str(source_id))
        b.wait_for_page_ready('mistakeCounts.textContent.includes("2 eligible questions") && !startMistakePass.disabled')
        b.click('#startMistakePass')
        # Reload after starting the pass restores the draft and checks recovery.
        # Enter values only once the real create action is enabled.
        b.wait_for_page_ready('mistakePassSummary.textContent.includes("2 remaining") && !createMistakeMix.disabled')
        b.evaluate("mistakeTitle.value='Older mixed practice';mistakeCount.value=2;mistakeTitle.dispatchEvent(new Event('input',{bubbles:true}));mistakeCount.dispatchEvent(new Event('input',{bubbles:true}));true")
        assert b.evaluate('mistakeCreateForm.checkValidity() && !createMistakeMix.disabled')
        b.click('#createMistakeMix')
        b.wait_for('!openMistakeMix.hidden')
        b.click('#openMistakeMix')
        b.wait_for('quizRecoveryReady && !!durableStudySession')
        older = b.evaluate('durableStudySession.quiz_id')
        assert read(db, 'select generation_kind from quizzes where id=?', older) == [('mixed_quiz',)]
    else:
        older, _ = _new_regular_study_quiz(s, 2)
        b.click('.study-mode-btn')
        b.wait_for('!!durableStudySession')
    b.click('#choices .choice[data-index="1"]')
    b.wait_for('studyLearningEventSaves.size===0')
    old_sid = b.evaluate('learningSessionId')
    old_owner = read(db, 'select owner from study_sessions where id=?', old_sid)
    latest, _ = _new_regular_study_quiz(s, 2)
    b.click('.study-mode-btn')
    b.wait_for('!!durableStudySession')
    b.click('#choices .choice[data-index="0"]')
    b.wait_for('studyLearningEventSaves.size===0')
    latest_sid = b.evaluate('learningSessionId')
    original = b.context
    user = b.command('browser.createUserContext', {})['userContext']
    second = b.command('browsingContext.create', {'type': 'tab', 'userContext': user})['context']
    registry_path = s.data_root / 'config/quizzes.json'
    portal_path = s.data_root / 'config/portal.json'
    registry_before = registry_path.read_bytes()
    portal_before = portal_path.read_bytes()
    original_fingerprint = read(db, 'select fingerprint from study_sessions where id=?', old_sid)[0][0]
    try:
        b.context = second
        def read_plan():
            b.navigate(s.base_url + '/')
            b.wait_for('document.getElementById("dailyReviewCount").textContent!=="Loading…"')
            return b.evaluate('fetch("/api/daily-review-plan").then(r=>r.json())')
        plan = read_plan()
        assert plan['regular_study']['session_id'] == latest_sid
        assert [row['session_id'] for row in plan['server_saved_study']] == [old_sid]
        assert read(db, 'select owner from study_sessions where id=?', old_sid) == old_owner
        assert b.evaluate(f'document.querySelectorAll(`#continueStudyPanel [data-quiz-id="{latest}"]`).length') == 1
        saved_url = plan['server_saved_study'][0]['url']
        for width in (320, 1280):
            b.set_viewport(width, 900)
            assert b.evaluate('document.documentElement.scrollWidth<=innerWidth')
        registry = json.loads(registry_before)
        entry = next(item for item in registry if item['id'] == older)
        entry['hidden'] = True
        registry_path.write_text(json.dumps(registry))
        assert read_plan()['server_saved_study'] == []
        entry['hidden'] = False
        entry['folder'] = 'Audit hidden'
        registry_path.write_text(json.dumps(registry))
        portal = json.loads(portal_before)
        portal['quiz_folders'] = list(portal.get('quiz_folders', [])) + ['Audit hidden']
        portal['hidden_quiz_folders'] = ['Audit hidden']
        portal_path.write_text(json.dumps(portal))
        assert read_plan()['server_saved_study'] == []
        registry_path.write_bytes(registry_before)
        portal_path.write_bytes(portal_before)
        assert read_plan()['server_saved_study'][0]['session_id'] == old_sid
        # Synthetic stale fingerprint after dashboard read: exact URL must refuse.
        with sqlite3.connect(db) as c:
            c.execute('update study_sessions set fingerprint=? where id=?', ('stale-synthetic', old_sid))
        assert read_plan()['server_saved_study'] == []
        b.navigate(s.base_url + saved_url)
        b.wait_for('quizRecoveryReady && document.querySelector("#durableStudyResume")')
        assert 'older quiz revision' in b.evaluate('document.getElementById("durableStudyResume").textContent')
        assert b.evaluate('!document.querySelector("#durableStudyResume button")')
        assert read(db, 'select owner from study_sessions where id=?', old_sid) == old_owner
        print('PASS older regular discovered, individual/folder hidden omitted, stale link refused, owner unchanged, narrow/wide')
    finally:
        registry_path.write_bytes(registry_before)
        portal_path.write_bytes(portal_before)
        with sqlite3.connect(db) as c:
            c.execute('update study_sessions set fingerprint=? where id=?', (original_fingerprint, old_sid))
        b.context=original
        b.command('browsingContext.close', {'context': second})
        b.command('browser.removeUserContext', {'userContext': user})
