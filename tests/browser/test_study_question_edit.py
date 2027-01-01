"""An in-place correction publishes once while the original review remains usable."""

import json
import sqlite3

import pytest

from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark, _new_regular_study_quiz, _set_theme


def test_study_edit_action_joins_question_counter_without_shifting_prompt(browser_stack):
    browser = browser_stack.browser
    _new_regular_study_quiz(browser_stack, 3)
    browser.set_viewport(1440, 940)
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    assert browser.evaluate("document.querySelector('#studyQuestionEditControl').hidden")
    before = browser.evaluate("document.querySelector('#qText').offsetTop")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("!document.querySelector('#studyQuestionEditControl').hidden")
    assert browser.evaluate("document.querySelector('#qText').offsetTop") == before
    assert browser.evaluate("""(() => {
        const header = document.querySelector('#qHeader');
        const counter = header.querySelector('#qHeaderText');
        const button = header.querySelector('#studyQuestionEditControl button');
        const c = counter.getBoundingClientRect();
        const b = button.getBoundingClientRect();
        const h = header.getBoundingClientRect();
        return counter.textContent === 'Question 1 of 3'
            && b.left > c.right && Math.abs((c.top+c.bottom)-(b.top+b.bottom)) < 3
            && h.right - b.right < 30;
    })()""")
    browser.set_viewport(320, 800)
    assert browser.evaluate("""(() => {
        const h = document.querySelector('#qHeader').getBoundingClientRect();
        const b = document.querySelector('#studyQuestionEditControl button').getBoundingClientRect();
        const c = document.querySelector('#qHeaderText').getBoundingClientRect();
        return b.width > 0 && b.left >= h.left && b.right <= h.right
            && b.bottom <= h.bottom && (b.left >= c.right || b.top >= c.bottom);
    })()""")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
    browser.click("#studyQuestionEditDialog button[type=button]")
    browser.wait_for("document.activeElement === document.querySelector('#studyQuestionEditControl button')")
    browser.click("#nextBtn")
    assert browser.evaluate("document.querySelector('#qHeaderText').textContent === 'Question 2 of 3'")
    assert browser.evaluate("document.querySelector('#studyQuestionEditControl').hidden")


def test_middle_study_correction_preserves_position_history_and_reopens(browser_stack):
    browser = browser_stack.browser
    quiz_id, html = _new_regular_study_quiz(browser_stack, 3)
    url = browser_stack.base_url + "/quizzes/" + html
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size === 0")
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size === 0 && !document.querySelector('#studyQuestionEditControl button').hidden")
    session = browser.evaluate("learningSessionId")
    previous = browser.evaluate("durableStudySession.assessment_revision")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
    browser.evaluate("document.querySelector('#studyQuestionEditDialog textarea').value='Abandoned edit';true")
    browser.click("#studyQuestionEditDialog button[type=button]")
    assert browser.evaluate("index===1 && document.querySelector('#qText').textContent.includes('Completion question 2')")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
    browser.evaluate("""(() => {
       const form=document.querySelector('#studyQuestionEditDialog form');
       form.querySelector('textarea').value='Corrected middle question?';
       [...form.querySelectorAll('input[type=checkbox]')].forEach(n=>n.checked=false);
       return true;
    })()""")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog [role=status]').textContent.includes('at least one')")
    assert browser.evaluate("document.querySelector('#studyQuestionEditDialog textarea').value") == "Corrected middle question?"
    browser.evaluate("""(() => {
       const form=document.querySelector('#studyQuestionEditDialog form');
       form.querySelectorAll('input[type=checkbox]')[2].checked=true;
       window.studyEditBodies=[];
       const actual=window.fetch.bind(window);
       window.fetch=async (url,options)=>{
         const body=options?.body && JSON.parse(options.body);
         if (String(url)==='/api/study/question-edit' && body?.editId) {
           studyEditBodies.push(options.body);
           const response=await actual(url,options);
           window.studyEditResponse = [response.status,await response.clone().text()]; if (studyEditBodies.length===1 && response.ok) throw new Error('synthetic lost acknowledgement');
           return response;
         }
         return actual(url,options);
       };
       return true;
    })()""")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("window.studyEditResponse")
    assert browser.evaluate("studyEditResponse[0]") == 200, browser.evaluate("studyEditResponse")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog [role=status]').textContent.includes('not confirmed')")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && index === 1")
    assert browser.evaluate("studyEditBodies.length===2 && studyEditBodies[0]===studyEditBodies[1]")
    assert browser.evaluate("document.querySelector('#qText').textContent") == "Completion question 2?"
    assert browser.evaluate("document.querySelector('#choices .choice').disabled && userAnswers.q0.join()==='0' && userAnswers.q1.join()==='0'")
    assert browser.evaluate("!document.querySelector('#studyQuestionEditNotice').hidden && document.querySelector('#studyQuestionEditNotice').textContent.includes('Correction saved')")
    assert browser.evaluate("document.querySelector('#studyQuestionEditControl').hidden")
    # Continue immediately without reloading; return to the original frozen card.
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("index===2 && studyLearningEventSaves.size===0")
    browser.click("#prevBtn")
    browser.evaluate("durableStudyPositionSave.then(()=>true)")
    browser.navigate(url)
    browser.wait_for("quizRecoveryReady && document.querySelector('#durableStudyResume button')")
    browser.click("#durableStudyResume button")
    browser.wait_for("durableStudySession && index===1 && document.querySelector('#choices .choice')?.disabled")
    assert browser.evaluate("learningSessionId") == session
    assert browser.evaluate("document.querySelector('#qText').textContent") == "Completion question 2?"
    browser.click("#nextBtn")
    assert browser.evaluate("userAnswers.q2.join()") == "0"
    browser.click("#finishReviewBtn")
    browser.wait_for("studyCompletionMessage.includes('Review completed')")
    with sqlite3.connect(browser_stack.data_root / "results.db") as conn:
        assert conn.execute("SELECT assessment_revision FROM study_sessions WHERE id=?", (session,)).fetchone()[0] == previous
        assert conn.execute("SELECT ordinal,was_correct FROM study_responses WHERE session_id=? ORDER BY sequence",
                            (session,)).fetchall() == [(1, 1), (2, 1), (3, 1)]
    browser.navigate(url)
    browser.wait_for("quizRecoveryReady")
    assert browser.evaluate("rawQuiz[1].question") == "Corrected middle question?"
    browser.click(".exam-mode-btn")
    browser.wait_for("examMode && document.querySelector('#choices .choice')")
    assert browser.evaluate("document.querySelector('#studyQuestionEditControl')?.hidden !== false")
    browser.click("#nextBtn")
    assert browser.evaluate("quiz[1].correct") == ["C"]


@pytest.mark.parametrize("storage_failure", [False, True], ids=["normal", "retry-storage-failure"])
def test_multiple_corrections_across_reload_keep_same_clean_checkpoint_and_view(browser_stack, storage_failure):
    browser = browser_stack.browser
    quiz_id, html = _new_regular_study_quiz(browser_stack, 3)
    url = browser_stack.base_url + "/quizzes/" + html
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    session = browser.evaluate("learningSessionId")
    previous = browser.evaluate("durableStudySession.assessment_revision")

    def correct_and_reopen(position, key):
        browser.click("#choices .choice[data-index='0']")
        browser.wait_for("studyLearningEventSaves.size===0 && !document.querySelector('#studyQuestionEditControl button').hidden")
        if position == 0:
            browser.click("#studyAnkiBtn")
            browser.wait_for("reviewMarkContext?.indexes.includes(0) && reviewMarkPending===null")
            # Simulate the legacy browser Anki selection carried by older checkpoints.
            browser.evaluate("studyAnkiSelections.add(0);studyAnkiSelections.add(2);setMatchingInteractionMode('select');true")
        browser.click("#studyQuestionEditControl button")
        browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
        browser.evaluate(f"""(() => {{
            const form=document.querySelector('#studyQuestionEditDialog form');
            form.querySelector('textarea').value='Corrected source row {position + 1}?';
            [...form.querySelectorAll('input[type=checkbox]')].forEach((n,i)=>n.checked=i==={key});
            return true;
        }})()""")
        browser.click("#studyQuestionEditDialog button[type=submit]")
        browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && document.querySelector('#choices .choice')?.disabled")
        browser.navigate(url)
        browser.wait_for("quizRecoveryReady && document.querySelector('#durableStudyResume button')")
        if storage_failure and position == 0:
            before = browser.evaluate("localStorage.getItem(quizRecoveryController.storageKey)")
            assert json.loads(before)["view"]["ankiQuestionIndexes"] == [0, 2]
            # Only fail the first replacement of this quiz's own checkpoint.
            browser.evaluate("""(() => {
                const set = Storage.prototype.setItem;
                const key = quizRecoveryController.storageKey;
                window.syntheticCheckpointFailures = 0;
                Storage.prototype.setItem = function (name, value) {
                    if (this === localStorage && name === key && !window.syntheticCheckpointFailures) {
                        window.syntheticCheckpointFailures++;
                        throw new DOMException('Synthetic storage limit', 'QuotaExceededError');
                    }
                    return set.call(this, name, value);
                };
                return true;
            })()""")
            browser.click("#durableStudyResume button")
            browser.wait_for("document.body.innerText.includes('previous checkpoint was not discarded')")
            assert browser.evaluate("window.syntheticCheckpointFailures") == 1
            assert browser.evaluate("localStorage.getItem(quizRecoveryController.storageKey)") == before
        browser.click("#durableStudyResume button")
        browser.wait_for(f"durableStudySession && index==={position} && document.querySelector('#choices .choice')?.disabled")
        assert browser.evaluate("learningSessionId") == session
        assert browser.evaluate("studyAnkiSelections.has(0) && studyAnkiSelections.has(2) && matchingInteractionMode==='select'")
        assert browser.evaluate("editableLegacyReviewIndexes().join()==='2'")
        assert browser.evaluate("getComputedStyle(document.querySelector('#studyAnkiBtn')).display==='none'")
        assert browser.evaluate("document.querySelector('#qText').textContent") == f"Completion question {position + 1}?"
        assert browser.evaluate(f"userAnswers.q{position}.join()") == "0"

    correct_and_reopen(0, 1)
    browser.click("#nextBtn")
    correct_and_reopen(1, 2)
    browser.click("#prevBtn")
    assert browser.evaluate("index===0 && document.querySelector('#choices .choice').disabled")
    assert browser.evaluate("quiz[0].correct") == ["A"]
    browser.click("#nextBtn")
    browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size===0")
    browser.click("#finishReviewBtn")
    browser.wait_for("studyCompletionMessage.includes('Review completed')")
    with sqlite3.connect(browser_stack.data_root / "results.db") as conn:
        assert conn.execute("SELECT assessment_revision FROM study_sessions WHERE id=?", (session,)).fetchone()[0] == previous
        assert conn.execute("SELECT ordinal,was_correct FROM study_responses WHERE session_id=? ORDER BY sequence",
                            (session,)).fetchall() == [(1, 1), (2, 1), (3, 1)]


@pytest.mark.parametrize("width,scale,theme", [(1100, 1, "light"), (640, 2, "dark")])
def test_study_editor_focus_ring_clears_field_labels(browser_stack, width, scale, theme):
    browser = browser_stack.browser
    browser.context = browser.command('browsingContext.create', {'type': 'tab'})['context']
    browser.navigate(browser_stack.base_url + "/")
    _set_theme(browser, theme)
    _new_regular_study_quiz(browser_stack, 3)
    browser.activate()
    browser.wait_for('document.hasFocus()')
    browser.set_viewport(width, 820)
    browser.evaluate(f"document.documentElement.style.zoom='{scale}'; true")
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("!document.querySelector('#studyQuestionEditControl').hidden")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open] textarea') === document.activeElement")
    names = browser.evaluate("[...document.querySelectorAll('#studyQuestionEditDialog label:has(textarea) > span')].map(label => label.textContent)")
    assert names[0] == "Question" and names[-1] == "Explanation"
    assert any(name.startswith("Choice ") for name in names)
    for name in names:
        browser.wait_for(f"document.activeElement.previousElementSibling?.textContent === {json.dumps(name)}")
        ring = browser.evaluate("""(() => {
            const field = document.activeElement;
            const css = getComputedStyle(field);
            return {gap: (field.getBoundingClientRect().top -
                field.previousElementSibling.getBoundingClientRect().bottom) / (field.currentCSSZoom || Number(document.documentElement.style.zoom)),
                outset: parseFloat(css.outlineWidth) + parseFloat(css.outlineOffset),
                style: css.outlineStyle,
                padBlock: parseFloat(css.paddingBlockStart), padInline: parseFloat(css.paddingInlineStart)};
        })()""")
        # The same visible outer ring must clear the label after autofocus
        # and as Tab moves the keyboard among the other text fields.
        assert ring["gap"] >= max(6, ring["outset"]) + 1, (name, ring)
        assert ring["padBlock"] >= 8 and ring["padInline"] >= 10, (name, ring)
        assert ring["style"] == "solid" and ring["outset"] == 6, (name, ring)
        if name != names[-1]:
            browser.press_key("\ue004")
            if name.startswith("Choice "):
                browser.wait_for("document.activeElement.type === 'checkbox'")
                browser.press_key("\ue004")
    browser.press_key("x")
    assert browser.evaluate("document.activeElement.value.includes('x')")
    browser.press_key("\ue00c")
    browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && document.activeElement === document.querySelector('#studyQuestionEditControl button')")
    assert browser.evaluate("document.querySelector('#qText').textContent.includes('Completion question 1')")


def test_corrected_missed_questions_open_as_fresh_practice(browser_stack):
    browser=browser_stack.browser
    browser_stack.base_url=browser_stack.base_url.replace('127.0.0.1','dlms-http.test')
    quiz_id,html=_new_regular_study_quiz(browser_stack,3)
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    session=browser.evaluate("learningSessionId")
    for position,key in ((0,2),(1,1)):
        browser.click("#choices .choice[data-index='1']")
        browser.wait_for("studyLearningEventSaves.size===0")
        browser.click("#choices .choice[data-index='0']")
        browser.wait_for("studyLearningEventSaves.size===0 && !document.querySelector('#studyQuestionEditControl button').hidden")
        browser.click("#studyQuestionEditControl button")
        browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
        browser.evaluate(f"""(() => {{
            const form=document.querySelector('#studyQuestionEditDialog form');
            form.querySelector('textarea').value='Corrected missed source {position+1}?';
            [...form.querySelectorAll('input[type=checkbox]')].forEach((n,i)=>n.checked=i==={key});
            return true;
        }})()""")
        browser.click("#studyQuestionEditDialog button[type=submit]")
        browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && document.querySelector('#choices .choice').disabled")
        assert browser.evaluate(f"document.querySelector('#qText').textContent==='Completion question {position+1}?'")
        browser.click("#nextBtn")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size===0")
    browser.click("#finishReviewBtn")
    browser.wait_for("studyCompletionMessage.includes('Review completed')")
    with sqlite3.connect(browser_stack.data_root/'results.db') as db:
        before=list(db.execute('SELECT * FROM study_responses WHERE session_id=? ORDER BY sequence',(session,)))
        assert [r[0] for r in db.execute('SELECT was_correct FROM study_responses WHERE session_id=? ORDER BY sequence',(session,))]==[0,1,0,1,1]
    browser.click("#practiceMissedQuestionsBtn")
    browser.wait_for('location.pathname.startsWith("/quizzes/smart_review_") && quizRecoveryReady && !!durableStudySession && !examMode')
    browser.wait_for('document.querySelector("#missedPracticeSummary")?.textContent.includes("2 corrected version(s) included as fresh practice")')
    assert browser.evaluate('quiz.length')==2
    assert browser.evaluate('learningSessionId')!=session
    assert dict(browser.evaluate('rawQuiz.map(q=>[q.question,q.correct])'))=={"Corrected missed source 1?":["C"],"Corrected missed source 2?":["B"]}
    with sqlite3.connect(browser_stack.data_root/'results.db') as db:
        assert list(db.execute('SELECT * FROM study_responses WHERE session_id=? ORDER BY sequence',(session,)))==before
        assert db.execute("SELECT count(*) FROM quizzes WHERE generation_kind='smart_review'").fetchone()[0]==1
