"""Source Qt, disposable profile only: managed Local edit and abrupt backend loss."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import sqlite3
import time
from pathlib import Path

from tests.gate1.qt_checks import QtChecks
from desktop.isolation import PROJECT


def facts(q):
    with closing(sqlite3.connect(q.paths["backend"] / "results.db")) as conn:
        return {
            "questions": conn.execute("SELECT id,question_text,explanation FROM questions ORDER BY id").fetchall(),
            "responses": conn.execute("SELECT event_id,session_id,sequence,ordinal,was_correct,payload_json FROM study_responses ORDER BY sequence").fetchall(),
            "session": conn.execute("SELECT id,assessment_revision,manifest_json,completed_at FROM study_sessions ORDER BY rowid DESC LIMIT 1").fetchone(),
        }


def pending(q):
    return list((q.paths["root"] / "pending-requests").glob("study_question_edit-*.json"))


def setup(q):
    text = (PROJECT / "fixtures/gate1-neutral-quiz.txt").read_text()
    q.js("""(async()=>{const form=new FormData();form.append('quiz_title','Native Edit Synthetic');
      form.append('file',new File([TEXT],'neutral.txt',{type:'text/plain'}));
      const cookie=document.cookie.split('; ').find(x=>x.startsWith('dlms_csrf_token='));
      form.append('csrf_token',decodeURIComponent(cookie?.split('=')[1]||''));
      const r=await fetch('/process',{method:'POST',body:form,credentials:'same-origin'});
      window.__nativeImport=r.status; })();true""".replace("TEXT", json.dumps(text)))
    q.wait("window.__nativeImport===200", 25)
    q.go("/library")
    q.wait("!!document.querySelector('a[href^=\"/quizzes/\"]')", 15)
    link = q.js("document.querySelector('a[href^=\"/quizzes/\"]').getAttribute('href')")
    q.go(link)
    q.wait("quizRecoveryReady && document.querySelector('.study-mode-btn')?.disabled === false", 20)
    q.js("document.querySelector('.study-mode-btn').click();true")
    q.wait("!!document.querySelector('#choices .choice') && !!durableStudySession")
    q.js("document.querySelector('#choices .choice[data-index=\"0\"]').click();true")
    q.wait("studyLearningEventSaves.size===0 && durableStudySession.editable_question_positions?.includes(0)")
    q.js("document.querySelector('#choices .choice[data-index=\"1\"]').click();true")
    q.wait("studyLearningEventSaves.size===0 && studyQuestionCanEdit()")
    return link


def stale_proposal(q):
    q.js("""(async()=>{const identity={...studyCredentials(),position:index,sequence:studyLearningEventSequence,
        carrierFingerprint:quizContentFingerprint};
      const {question}=await desktopStudyEditCall('study-edit-open',localStudyEditEnvelope('study_question_edit_open',identity));
      const payload={...identity,owner:'foreign-owner',editId:createLearningSessionId(),questionUid:question.uid,
        expectedRevision:question.revision,correction:{question:'Unowned proposal',choices:question.choices,
          correct:question.correct,explanation:question.explanation}};
      const env=localStudyEditEnvelope('study_question_edit',payload);
      const status=await desktopStudyEditCall('status',env);let denied=false;
      try { await desktopStudyEditCall('action',env); } catch(error) { denied=error.status===409; }
      window.__staleProposal=status.state==='stale' && denied;})();true""")
    q.wait("window.__staleProposal===true")
    assert not pending(q)


def held_boundary(q):
    record = json.loads(pending(q)[0].read_text())
    envelope = {k: record[k] for k in ("kind", "payload", "context")}
    q.js("""(async()=>{const env=ENVELOPE;let foreign=false,changed=false;
      try { await desktopStudyEditCall('status',{...env,context:{...env.context,epoch:-1}}); }
      catch(error) { foreign=error.status===409; }
      try { await desktopStudyEditCall('ack',{...env,payload:{...env.payload,owner:'different-owner'}}); }
      catch(error) { changed=error.status===409; }
      const takeover=await fetch('/api/study/session',{method:'POST',headers:{'Content-Type':'application/json'},
         body:JSON.stringify({...env.payload,takeover:true,owner:'different-owner'})});
      const blocked=await fetch('/_desktop/recovery/action',{method:'POST',headers:{'Content-Type':'application/json',
         'X-DLMS-Recovery-Client':'1'},body:JSON.stringify({kind:'study',payload:env.payload,fingerprint:env.payload.carrierFingerprint})});
      window.__heldBoundary=foreign&&changed&&takeover.status===409&&blocked.status===409;})();true""".replace("ENVELOPE",json.dumps(envelope)))
    q.wait("window.__heldBoundary===true")
    assert len(pending(q)) == 1


def open_dialog(q):
    q.js("document.querySelector('#studyQuestionEditControl button').click();true")
    q.wait("!!document.querySelector('#studyQuestionEditDialog[open]')")


def submit(q, *, drop=False):
    q.js("""(()=>{const f=document.querySelector('#studyQuestionEditDialog form');
      f.querySelector('textarea').value='Corrected future synthetic question?';
      [...f.querySelectorAll('input[type=checkbox]')].forEach(n=>n.checked=false);
      f.querySelectorAll('input[type=checkbox]')[2].checked=true;return true})()""")
    if drop:
        q.js("""(()=>{const actual=window.fetch.bind(window);window.__dropped=false;window.__editCalls=0;
          window.fetch=async(url,opts)=>{const r=await actual(url,opts);
            if(String(url)==='/_desktop/request/action'&&JSON.parse(opts.body||'{}').kind==='study_question_edit'){
                window.__editCalls++;if(r.ok&&!window.__dropped){window.__dropped=true;throw Error('synthetic lost acknowledgement')}}
            return r;};return true})()""")
    q.js("document.querySelector('#studyQuestionEditDialog button[type=submit]').click();true")


def continue_study(q, before):
    q.wait("!document.querySelector('#studyQuestionEditDialog') && frozenStudyQuestion()", 20)
    assert q.js("document.querySelector('#qText').textContent.includes('What is two plus two?')")
    after = facts(q)
    assert after["responses"] == before["responses"], (after, before)
    assert after["session"][1] == before["session"][1]
    assert after["questions"][0][1] == "Corrected future synthetic question?"
    assert not pending(q)
    for idx, selected in ((1, 2), (2, 0), (3, 1)):
        q.js("document.querySelector('#nextBtn').click();true")
        q.wait(f"index==={idx} && !frozenStudyQuestion()")
        q.js(f"document.querySelector('#choices .choice[data-index=\"{selected}\"]').click();true")
        q.wait("studyLearningEventSaves.size===0", 15)
    q.wait("!document.getElementById('finishReviewBtn')?.disabled")
    q.js("document.getElementById('finishReviewBtn').click();true")
    q.wait("!!durableStudySession?.completed_at", 20)
    result = facts(q)
    assert result["responses"][:len(before["responses"])] == before["responses"]
    assert result["session"][1] == before["session"][1]
    assert result["session"][3]
    # Local missed-practice entry remains separately denied.
    q.js("""(async()=>{const r=await fetch('/api/study/practice-misses',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        window.__missGate=r.status})();true""")
    q.wait("window.__missGate===409")
    return len(result["responses"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--phase", choices=("normal", "accepted", "committed", "reopen", "reopen-discard"), required=True)
    args = parser.parse_args()
    q = QtChecks(args.profile, abort_request=args.phase if args.phase in {"accepted", "committed"} else None)
    receipt = {"phase": args.phase, "passed": False}
    marker = q.paths["root"] / "native-study-edit-before.json"
    try:
        if args.phase not in {"reopen", "reopen-discard"}:
            link = setup(q)
            before = facts(q)
            stale_proposal(q)
            assert facts(q) == before
            receipt["stale_owner_no_write"] = True
            # A canceled editor is read-only; it must not leave a native file.
            open_dialog(q)
            q.js("document.querySelector('#studyQuestionEditDialog textarea').value='Canceled proposal';true")
            q.js("document.querySelector('#studyQuestionEditDialog button[type=button]').click();true")
            q.wait("!document.querySelector('#studyQuestionEditDialog') && studyQuestionCanEdit()")
            assert facts(q) == before and not pending(q)
            # Direct source write is blocked; native open capability is separate.
            q.js("""(async()=>{const r=await fetch('/api/study/question-edit',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
                window.__directEdit=r.status})();true""")
            q.wait("window.__directEdit===409")
            marker.write_text(json.dumps({"link": link, "facts": before}))
            open_dialog(q)
            submit(q, drop=args.phase == "normal")
            if args.phase == "normal":
                q.wait("window.__dropped && document.querySelector('#studyQuestionEditDialog [role=status]')?.textContent.includes('not confirmed')", 20)
                assert len(pending(q)) == 1
                held_boundary(q)
                receipt["held_foreign_epoch_changed_ack_takeover_response_blocked"] = True
                try:
                    q.window._local_switch_preflight()
                    raise AssertionError("Native mode switch was not blocked")
                except RuntimeError as exc:
                    assert "unresolved" in str(exc).lower() or "reconciled" in str(exc).lower(), str(exc)
                q.js("document.querySelector('#studyQuestionEditDialog button[type=submit]').click();true")
                receipt["responses"] = continue_study(q, before)
                assert q.js("window.__editCalls===1")
                receipt["lost_ack_one_action"] = True
            else:
                deadline = time.monotonic()+15
                while q.window.backend.poll() is None and time.monotonic()<deadline:
                    q.delay(.1)
                assert q.window.backend.poll() is not None and len(pending(q)) == 1
                current = facts(q)
                assert current["responses"] == before["responses"]
                assert current["questions"][0][1] == ("What is two plus two?" if args.phase=="accepted" else "Corrected future synthetic question?")
                receipt["backend_exit"] = q.window.backend.poll()
        else:
            data = json.loads(marker.read_text())
            before = {k: [tuple(row) for row in v] if k != "session" else tuple(v) for k, v in data["facts"].items()}
            q.go(data["link"])
            q.wait("!!document.getElementById('desktopStudyEditRecovery')", 20)
            assert len(pending(q)) == 1
            held_boundary(q)
            receipt["held_foreign_epoch_changed_ack_takeover_response_blocked"] = True
            if args.phase == "reopen-discard":
                original = pending(q)[0].read_bytes()
                q.js("document.querySelectorAll('#desktopStudyEditRecovery button')[1].click();true")
                q.wait("quizRecoveryReady && !document.getElementById('desktopStudyEditRecovery')", 25)
                assert facts(q) == before and not pending(q)
                archived = list((q.paths["root"] / "rejected-study-edits").rglob("*.json"))
                assert len(archived) == 1 and archived[0].read_bytes() == original
                q.window._local_switch_preflight()  # no real server contacted
                receipt["unsaved_archived_and_switch_preflight_clear"] = True
            else:
                q.js("document.querySelector('#desktopStudyEditRecovery button').click();true")
                q.wait("quizRecoveryReady && !document.getElementById('desktopStudyEditRecovery')", 25)
                q.wait("!!document.querySelector('#durableStudyResume button')", 20)
                q.js("document.querySelector('#durableStudyResume button').click();true")
                receipt["responses"] = continue_study(q, before)
                receipt["reopened"] = True
        receipt["passed"] = True
    finally:
        (q.paths["root"] / ("native-study-edit-"+args.phase+".json")).write_text(json.dumps(receipt, indent=2))
        q.close()
    print(json.dumps(receipt), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
