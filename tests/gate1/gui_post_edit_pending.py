"""Disposable actual Local renderer: exact pending-response migration after edits."""
from __future__ import annotations
import argparse
import json
from tests.gate1.qt_checks import QtChecks
from tests.gate1.gui_study_edit import setup, open_dialog, submit, facts


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--profile",required=True);args=parser.parse_args()
    q=QtChecks(args.profile); receipt={"passed":False}
    try:
        link=setup(q)
        before=facts(q)
        open_dialog(q);submit(q)
        q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion()",20)
        q.go(link);q.wait("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')",20)
        assert q.js("document.getElementById('durableStudyResume').innerText.includes('No Start Over is needed')")
        q.js("document.querySelector('#durableStudyResume button').click();true")
        q.wait("frozenStudyQuestion() && index===0",20)
        q.js("document.querySelector('#nextBtn').click();true");q.wait("index===1")
        q.js("document.querySelector('#choices .choice[data-index=\"2\"]').click();true")
        q.wait("studyLearningEventSaves.size===0 && studyQuestionCanEdit()")
        open_dialog(q)
        q.js("document.querySelector('#studyQuestionEditDialog textarea').value='Second corrected synthetic question?';true")
        q.js("document.querySelector('#studyQuestionEditDialog button[type=submit]').click();true")
        q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion()",20)
        q.js("document.querySelector('#nextBtn').click();true");q.wait("index===2")
        q.window.interceptor.blocked_internal_paths.add('/_desktop/recovery/action')
        q.js("document.querySelector('#choices .choice[data-index=\"1\"]').click();true")
        q.wait("(()=>{let r=JSON.parse(localStorage.getItem('dlms.quiz-progress.v1:'+window.QUIZ_ID)||'null');return r?.unacknowledgedStudyEvents?.length===1})()",20)
        raw=q.js("localStorage.getItem('dlms.quiz-progress.v1:'+window.QUIZ_ID)")
        saved=json.loads(raw); pending=saved["unacknowledgedStudyEvents"][0]
        db_before=facts(q)
        assert not any(row[0]==pending["eventId"] for row in db_before["responses"])
        assert not list((q.paths["root"]/"durable-actions").glob("*.json"))
        q.window.interceptor.blocked_internal_paths.clear()
        # A mismatched immutable revision must keep its queue untouched and not
        # silently get relabeled to the current source.
        # First navigate to the unowned resume picker. Otherwise the old
        # active page's normal close checkpoint legitimately overwrites this
        # synthetic storage tamper with its own current in-memory queue.
        q.go(link);q.wait("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')",20)
        raw=q.js("localStorage.getItem('dlms.quiz-progress.v1:'+window.QUIZ_ID)")
        broken=json.loads(raw);broken["unacknowledgedStudyEvents"][0]["payload"]["assessmentRevision"]="invalid"
        q.js("localStorage.setItem('dlms.quiz-progress.v1:'+window.QUIZ_ID,"+json.dumps(json.dumps(broken))+");true")
        q.go(link);q.wait("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')",20)
        q.js("document.querySelector('#durableStudyResume button').click();true");q.delay(.25)
        actual=json.loads(q.js("localStorage.getItem('dlms.quiz-progress.v1:'+window.QUIZ_ID)"))
        assert actual==broken and facts(q)["responses"]==db_before["responses"]
        # Restore the exact fixture bytes and exercise the positively verified
        # migration. The original queued event, sequence and grade must survive.
        q.js("localStorage.setItem('dlms.quiz-progress.v1:'+window.QUIZ_ID,"+json.dumps(raw)+");true")
        q.go(link);q.wait("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')",20)
        assert q.js("document.getElementById('durableStudyResume').innerText.includes('retry the original pending responses')")
        q.js("document.querySelector('#durableStudyResume button').click();true")
        q.wait("index===2 && studyLearningEventSaves.size===0 && document.getElementById('modeSelect').classList.contains('hidden')",25)
        after=facts(q)
        rows=[row for row in after["responses"] if row[0]==pending["eventId"]]
        assert len(rows)==1
        assert rows[0][2]==pending["payload"]["sequence"] and rows[0][4]==int(pending["payload"]["wasCorrect"])
        recorded=json.loads(rows[0][-1])
        assert recorded["assessmentRevision"]==pending["payload"]["assessmentRevision"]==before["session"][1]
        assert recorded["selected"]==pending["payload"]["selected"]
        assert after["responses"][:len(db_before["responses"])]==db_before["responses"]
        assert q.js("JSON.parse(localStorage.getItem('dlms.quiz-progress.v1:'+window.QUIZ_ID)).unacknowledgedStudyEvents.length===0")
        receipt.update(passed=True, clean_guidance=True, incompatible_retained=True, same_event_once=True,
                       original_revision_grade_preserved=True, pending_replayed=True)
    finally:
        (q.paths["root"]/"post-edit-pending.json").write_text(json.dumps(receipt))
        q.close()
    print(json.dumps(receipt),flush=True)

if __name__=="__main__":main()
