"""Real Exam, live Study edit, and Anki downloads retain two separate answers."""

import base64
import io
import sqlite3
import zipfile
from contextlib import closing

from tests.browser.test_critical_workflows import (
    _new_regular_study_quiz, browser_server, browser_stack, pytestmark,
)


def test_live_correction_uses_current_anki_key_and_keeps_exam_as_taken(browser_stack):
    browser = browser_stack.browser
    quiz_id, filename = _new_regular_study_quiz(browser_stack, 3)
    url = browser_stack.base_url + "/quizzes/" + filename
    browser.click(".exam-mode-btn")
    browser.wait_for("examMode && document.querySelector('#choices .choice')")
    # Miss only the first question; complete the other two correctly.
    for i in (1, 0, 0):
        browser.click(f"#choices .choice[data-index='{i}']")
        if browser.evaluate("index") != 2:
            browser.click("#nextBtn")
    browser.evaluate("window.confirm=()=>true;true")
    browser.click("#submitBtn")
    browser.wait_for("document.querySelector('#result').textContent.includes('saved successfully')")
    with closing(sqlite3.connect(browser_stack.data_root / "results.db")) as conn:
        attempt, key = conn.execute(
            "SELECT attempt_id,correct_letters FROM missed_questions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert key == "A"
    browser.navigate(url)
    browser.wait_for("quizRecoveryReady")
    browser.click(".study-mode-btn")
    browser.wait_for("durableStudySession && document.querySelector('#choices .choice')")
    browser.click("#choices .choice[data-index='0']")
    browser.wait_for("studyLearningEventSaves.size===0 && !document.querySelector('#studyQuestionEditControl button').hidden")
    browser.click("#studyQuestionEditControl button")
    browser.wait_for("document.querySelector('#studyQuestionEditDialog[open]')")
    browser.evaluate("""(() => {
        const form=document.querySelector('#studyQuestionEditDialog form');
        form.querySelector('textarea').value='Current reviewed wording?';
        [...form.querySelectorAll('input[type=checkbox]')].forEach((n,i)=>n.checked=i===2);
        return true;
    })()""")
    browser.click("#studyQuestionEditDialog button[type=submit]")
    browser.wait_for("!document.querySelector('#studyQuestionEditDialog') && document.querySelector('#choices .choice')?.disabled")

    def download(path, data, as_json=False):
        import json
        literal = json.dumps(data)
        status, raw = browser.evaluate(f"""(async()=>{{
            const fields={literal};
            const response=await fetch({json.dumps(path)}, {{
              method:'POST',headers:{{'X-CSRFToken':window.dlmsCsrfToken,
                'Content-Type':{'application/json' if as_json else 'application/x-www-form-urlencoded'!r}}},
              body:{'JSON.stringify(fields)' if as_json else 'new URLSearchParams(fields)'}
            }});
            const bytes=new Uint8Array(await response.arrayBuffer());
            return [response.status,btoa(Array.from(bytes,x=>String.fromCharCode(x)).join(''))];
        }})()""")
        assert status == 200, base64.b64decode(raw)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(raw))) as archive:
            collection = archive.read("collection.anki2")
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.deserialize(collection)
            (fields,), = conn.execute("SELECT flds FROM notes")
            return fields.split(chr(31))

    browser.navigate(browser_stack.base_url + f"/anki?source=missed&missed_quiz_id={quiz_id}")
    browser.wait_for("document.querySelector('#ankiPreview')?.innerText.includes('Current reviewed wording?')")
    front, back = download("/anki/export/missed", {"quiz_id": str(quiz_id)})
    assert "Current reviewed wording?" in front and "Option C" in back
    assert "Option A" not in back and "Recovery not verified" in back
    front, back = download("/export/anki", {"attempt_id": attempt, "attempt_question_numbers": [1]}, True)
    assert "Completion question 1?" in front and "Option A" in back
    assert "Option C" not in back and "as taken" in back
