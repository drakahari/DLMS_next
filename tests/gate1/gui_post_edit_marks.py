"""Actual disposable Qt: Review Marks use current source without relabeling Study."""
from __future__ import annotations
import argparse
import json
from contextlib import closing
import sqlite3

from tests.gate1.qt_checks import QtChecks
from tests.gate1.gui_study_edit import setup, open_dialog, submit, facts


def marks(q):
    with closing(sqlite3.connect(q.paths["backend"] / "results.db")) as conn:
        return conn.execute("SELECT question_text,marked FROM review_marks ORDER BY question_text").fetchall()


def pending(q):
    return list((q.paths["root"] / "pending-requests").glob("*.json"))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    args=parser.parse_args()
    q=QtChecks(args.profile)
    receipt={"passed":False}
    try:
        link=setup(q)
        q.wait("!!reviewMarkContext")
        initial=q.js("quizContentFingerprint")
        before=facts(q)
        open_dialog(q);submit(q)
        q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion() && !!reviewMarkContext?.fingerprint",20)
        assert q.js("quizContentFingerprint") == initial
        assert q.js("reviewMarkContext.fingerprint") != initial
        assert facts(q)["responses"] == before["responses"]
        assert facts(q)["session"][1] == before["session"][1]
        q.js("document.querySelector('#nextBtn').click();true");q.wait("index===1 && !frozenStudyQuestion()")
        # Lost native mark reply: exact receipt, not a duplicate action.
        q.js("""(()=>{const actual=window.fetch.bind(window);window.__markCalls=0;
          window.fetch=async(url,opts)=>{const r=await actual(url,opts);
            if(String(url)==='/_desktop/request/action'&&JSON.parse(opts.body||'{}').kind==='review_save'){
              window.__markCalls++;if(window.__markCalls===1&&r.ok)throw Error('synthetic lost mark reply')}
            return r;};return true})()""")
        q.js("document.querySelector('#studyAnkiBtn').click();true")
        q.wait("!!reviewMarkPending && document.querySelector('#reviewMarkStatus')?.textContent.includes('retained')",20)
        assert len(pending(q))==1
        q.js("document.querySelector('#studyAnkiBtn').click();true")
        q.wait("!reviewMarkPending && document.querySelector('#studyAnkiBtn')?.textContent.includes('Marked for review')",20)
        assert q.js("window.__markCalls===1")
        assert marks(q)==[("Which shape has three sides?",1)] and not pending(q)
        q.js("document.querySelector('#studyAnkiBtn').click();true")
        q.wait("!reviewMarkPending && document.querySelector('#studyAnkiBtn')?.textContent.includes('Mark for review')",20)
        assert marks(q)==[("Which shape has three sides?",0)] and not pending(q)
        # Capture an exact old context, then make another correction in the same
        # Study review. A stale proposal cannot create a new native record.
        stale=json.loads(q.js("""JSON.stringify({kind:'review_save',context:desktopReviewIdentity,payload:{
          action:'mark',request_id:createLearningSessionId(),quiz_id:Number(window.QUIZ_ID),fingerprint:reviewMarkContext.fingerprint,
          generation:reviewMarkContext.generation,revision:reviewMarkContext.revision,assessment_revision:reviewMarkContext.assessment_revision,
          indexes:[2],marked:true,legacy:false,studyContinuation:reviewMarkContext.studyContinuation}})"""))
        q.js("document.querySelector('#choices .choice[data-index=\"2\"]').click();true")
        q.wait("studyLearningEventSaves.size===0 && studyQuestionCanEdit()")
        before_second=facts(q)
        open_dialog(q)
        q.js("document.querySelector('#studyQuestionEditDialog textarea').value='Second corrected synthetic question?';true")
        q.js("document.querySelector('#studyQuestionEditDialog button[type=submit]').click();true")
        q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion() && !!reviewMarkContext?.fingerprint",20)
        assert facts(q)["responses"] == before_second["responses"]
        q.js("""(async()=>{const e=ENV;const s=await desktopReviewCall('status',e);let denied=false;
          try{await desktopReviewCall('action',e)}catch(_e){denied=true}
          window.__staleMark=s.state==='stale'&&s.no_write===true&&s.retained===false&&denied})();true""".replace("ENV",json.dumps(stale)))
        q.wait("window.__staleMark===true")
        assert not pending(q)
        q.js("document.querySelector('#nextBtn').click();true");q.wait("index===2 && !frozenStudyQuestion()")
        q.js("document.querySelector('#studyAnkiBtn').click();true")
        q.wait("!reviewMarkPending && document.querySelector('#studyAnkiBtn')?.textContent.includes('Marked for review')",20)
        assert ("Which word names a color?",1) in marks(q) and not pending(q)
        q.js("durableStudyPositionSave.then(()=>window.__positionSaved=true);true");q.wait("window.__positionSaved===true")
        q.go(link);q.wait("quizRecoveryReady && !!document.querySelector('#durableStudyResume button')",20)
        q.js("document.querySelector('#durableStudyResume button').click();true")
        q.wait("index===2 && !!reviewMarkContext && !frozenStudyQuestion()",20)
        assert q.js("document.querySelector('#studyAnkiBtn')?.textContent.includes('Marked for review')")
        q.js("document.querySelector('#nextBtn').click();true");q.wait("index===3")
        q.js("document.querySelector('#studyAnkiBtn').click();true")
        q.wait("!reviewMarkPending && document.querySelector('#studyAnkiBtn')?.textContent.includes('Marked for review')",20)
        assert ("Which item is a fruit?",1) in marks(q) and not pending(q)
        assert facts(q)["responses"]==before_second["responses"]
        assert facts(q)["session"][1]==before["session"][1]
        q.window._local_switch_preflight()
        receipt.update(passed=True, lost_ack_one_action=True, two_edits=True, stale_no_file=True,
                       preserved_study=True, mark_unmark=True, reload_continue=True, switch_preflight=True)
    finally:
        (q.paths["root"]/"post-edit-marks.json").write_text(json.dumps(receipt,indent=2))
        q.close()
    print(json.dumps(receipt),flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
