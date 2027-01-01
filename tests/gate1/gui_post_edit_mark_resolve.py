"""Reopen and resolve a disposable pre-fix obsolete native Review Mark."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from desktop.requests import PendingRequests
from desktop.profile_state import atomic_json
from tests.gate1.qt_checks import QtChecks
from tests.gate1.gui_study_edit import setup, open_dialog, submit, facts


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--profile",required=True)
    parser.add_argument("--phase",choices=("seed","reopen","lose-archive-ack","reopen-after-lost"),required=True)
    args=parser.parse_args()
    q=QtChecks(args.profile)
    record_path=None
    receipt={"passed":False,"phase":args.phase}
    try:
        if args.phase=="seed":
            link=setup(q);q.wait("!!reviewMarkContext && !!desktopReviewIdentity")
            obsolete=json.loads(q.js("""JSON.stringify({kind:'review_save',context:desktopReviewIdentity,payload:{
              action:'mark',request_id:createLearningSessionId(),quiz_id:Number(window.QUIZ_ID),fingerprint:quizContentFingerprint,
              generation:reviewMarkContext.generation,revision:reviewMarkContext.revision,assessment_revision:reviewMarkContext.assessment_revision,
              indexes:[1],marked:true,legacy:false}})"""))
            open_dialog(q);submit(q)
            q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion()",20)
            # Model only the old version's stranded accepted record, after
            # shutting down the disposable profile; the fixed version refuses
            # to create such an obsolete record in the first place.
            (q.paths["root"]/"obsolete-review-fixture.json").write_text(json.dumps({"link":link,"envelope":obsolete,"facts":facts(q)}))
            reader=object.__new__(PendingRequests);reader.root=q.paths["root"]/"pending-requests"
            identifier=obsolete["payload"]["request_id"]
            record_path=reader._path("review_save",identifier)
            record=reader._record("review_save",obsolete["payload"],identifier,obsolete["context"])
            receipt["passed"]=True
        else:
            data=json.loads((q.paths["root"]/"obsolete-review-fixture.json").read_text())
            envelope=data["envelope"];identifier=envelope["payload"]["request_id"]
            reader=object.__new__(PendingRequests);reader.root=q.paths["root"]/"pending-requests"
            active=reader._path("review_save",identifier)
            archived=q.paths["root"]/"rejected-review-marks"/__import__("desktop.recovery",fromlist=["digest"]).digest(envelope["context"])/active.name
            original=(archived if args.phase=="reopen-after-lost" else active).read_bytes()
            q.go(data["link"]);q.wait("quizRecoveryReady && !!(document.querySelector('#durableStudyResume button') || document.querySelector('.quiz-recovery-resume'))",20)
            q.js("(document.querySelector('#durableStudyResume button') || document.querySelector('.quiz-recovery-resume')).click();true")
            q.wait("!!durableStudySession && !!reviewMarkPending && !!document.querySelector('#choices .choice')",20)
            if q.js("index===0"):
                q.js("document.querySelector('#nextBtn').click();true")
            q.wait("index===1")
            q.js("document.querySelector('#studyAnkiBtn').click();true")
            if args.phase!="reopen-after-lost":
                q.wait("!!document.getElementById('resolveObsoleteReviewMark')",20)
                if args.phase=="lose-archive-ack":
                    q.js("""(()=>{const actual=window.fetch.bind(window);window.__archiveDropped=false;
                        window.fetch=async(url,opts)=>{const r=await actual(url,opts);
                          if(String(url)==='/_desktop/request/resolve-stale-review-mark'&&r.ok&&!window.__archiveDropped){
                            window.__archiveDropped=true;throw Error('synthetic archive reply lost')}
                          return r};return true})()""")
                q.js("document.getElementById('resolveObsoleteReviewMark').click();true")
            if args.phase=="lose-archive-ack":
                q.wait("window.__archiveDropped && !!reviewMarkPending && !!localStorage.getItem(reviewMarkPendingKey)",20)
                assert not active.exists() and archived.read_bytes()==original
                receipt.update(passed=True, archived_exact=True, browser_pending_retained=True)
            else:
                q.wait("!reviewMarkPending && !document.getElementById('resolveObsoleteReviewMark')",20)
                assert not active.exists() and archived.read_bytes()==original
                if args.phase=="reopen-after-lost":
                    assert q.js("document.getElementById('reviewMarkStatus').textContent.includes('not saved')")
                q.window._local_switch_preflight()
                # The next deliberate current mark is a new request, not a
                # replay of the obsolete one which was never committed.
                q.js("document.querySelector('#studyAnkiBtn').click();true")
                q.wait("!reviewMarkPending && reviewMarkContext.indexes.includes(1)",20)
                now=facts(q)
                assert json.loads(json.dumps(now["responses"])) == data["facts"]["responses"]
                assert now["session"][1]==data["facts"]["session"][1]
                receipt.update(passed=True, archived_exact=True, switch_preflight=True, fresh_mark=True, history_unchanged=True)
    finally:
        q.close()
        if record_path is not None:
            atomic_json(record_path,record)
        (q.paths["root"]/("obsolete-review-"+args.phase+".json")).write_text(json.dumps(receipt))
    print(json.dumps(receipt),flush=True)

if __name__=="__main__":main()
