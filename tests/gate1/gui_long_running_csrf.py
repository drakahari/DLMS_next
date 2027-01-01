"""Protected source Qt Local: expire only the actual signed CSRF cookie in a disposable profile."""
import argparse
import json
from contextlib import closing
import sqlite3
from unittest.mock import patch
from itsdangerous import TimestampSigner, URLSafeTimedSerializer
from tests.gate1.qt_checks import QtChecks
from desktop.isolation import PROJECT


def main():
    p=argparse.ArgumentParser();p.add_argument("--profile",required=True);args=p.parse_args()
    q=QtChecks(args.profile);receipt={"passed":False}
    try:
        text=(PROJECT/"fixtures/gate1-neutral-quiz.txt").read_text()
        q.js("""(async()=>{const f=new FormData();f.append('quiz_title','Expiry generated synthetic');
          f.append('file',new File([TEXT],'neutral.txt',{type:'text/plain'}));
          const cookie=document.cookie.split('; ').find(x=>x.startsWith('dlms_csrf_token='));
          f.append('csrf_token',decodeURIComponent(cookie?.split('=')[1]||''));
          const r=await fetch('/process',{method:'POST',body:f,credentials:'same-origin'});window.__import=r.status;})();true""".replace("TEXT",json.dumps(text)))
        q.wait("window.__import===200",25)
        db_path=q.paths["backend"]/"results.db"
        with closing(sqlite3.connect(db_path)) as db,db:
            quiz_id=db.execute("SELECT id FROM quizzes WHERE title='Expiry generated synthetic'").fetchone()[0]
            db.execute("UPDATE quizzes SET generation_kind='smart_review' WHERE id=?",(quiz_id,))
        registry_path=q.paths["backend"]/"config/quizzes.json"
        entry=next(row for row in json.loads(registry_path.read_text()) if row["id"]==quiz_id)
        q.go("/quizzes/"+entry["html"])
        q.wait("quizRecoveryReady && generatedPracticeStatus?.is_transient===true",20)
        q.js("desktopRecoveryEnabled().then(value=>window.__nativeRecoveryEnabled=value);true")
        q.wait("window.__nativeRecoveryEnabled===true && dlmsBrowserPresence.enabled===false")
        q.js("""window.__trace=[];window.__hold=null;window.__lost=false;window.confirm=()=>true;
          const actual=window.fetch.bind(window);
          window.fetch=async(url,opts)=>{
            const path=String(url),row={path,body:opts?.body||null};
            if(path==='/api/generated-practice/complete'||path==='/_desktop/recovery/action'||path==='/api/csrf-token')window.__trace.push(row);
            if(path==='/api/generated-practice/complete'&&!window.__hold)
              await new Promise(resolve=>window.__hold=resolve);
            const result=await actual(url,opts);
            row.status=result.status;row.code=(await result.clone().json().catch(()=>({}))).code;
            if(path==='/api/generated-practice/complete'&&result.ok&&!window.__lost){window.__lost=true;throw Error('synthetic lost post-handler reply');}
            return result;
          };true""")
        q.js("document.querySelector('.exam-mode-btn').click();true")
        for index in range(4):
            q.wait(f"index==={index} && !!document.querySelector('#choices .choice')")
            q.js("document.querySelector('#choices .choice[data-index=\"0\"]').click();true")
            if index<3:q.js("document.querySelector('#nextBtn').click();true")
        q.js("document.getElementById('submitBtn').click();true")
        q.wait("typeof window.__hold==='function'",20)
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("SELECT count(*) FROM attempts WHERE quiz_id=?",(quiz_id,)).fetchone()[0]==1
        assert not list((q.paths["root"]/"durable-actions").glob("*.json"))
        # Re-sign the *same* fixture session token with an old timestamp. This
        # proves actual Flask-WTF validation inside the real private worker;
        # no production clock or security configuration is modified.
        current=q.js("decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('dlms_csrf_token=')).split('=')[1])")
        secret=(q.paths["backend"] / ".secret_key").read_text().strip()
        serializer=URLSafeTimedSerializer(secret,salt="wtf-csrf-token")
        raw=serializer.loads(current,max_age=3600)
        now=TimestampSigner.get_timestamp(None)
        with patch.object(TimestampSigner,"get_timestamp",lambda _self:now-3601):
            expired=serializer.dumps(raw)
        q.js("document.cookie="+json.dumps("dlms_csrf_token="+expired+"; SameSite=Strict; Path=/")+";window.__hold();true")
        q.wait("!examAttemptSaveInProgress && !!pendingGeneratedPracticeCompletion",20)
        rows=json.loads(q.js("JSON.stringify(window.__trace)"))
        native=[row for row in rows if row["path"]=="/_desktop/recovery/action"]
        completion=[row for row in rows if row["path"]=="/api/generated-practice/complete"]
        assert len(native)==1 and native[0]["status"]==200, [(row["path"],row.get("status"),row.get("code")) for row in rows]
        assert [row["status"] for row in completion]==[400,200] and completion[0]["code"]=="csrf_failed",completion
        assert completion[0]["body"]==completion[1]["body"] and q.js("window.__lost")
        marker=next(row for row in json.loads(registry_path.read_text()) if row["id"]==quiz_id)["generated_practice_completion"]
        q.js("retryGeneratedPracticeCompletion();true")
        q.wait("!pendingGeneratedPracticeCompletion && generatedPracticeStatus.completed",20)
        retries=[row for row in json.loads(q.js("JSON.stringify(window.__trace)")) if row["path"]=="/api/generated-practice/complete"]
        assert len(retries)==3 and all(row["body"]==completion[0]["body"] for row in retries)
        assert next(row for row in json.loads(registry_path.read_text()) if row["id"]==quiz_id)["generated_practice_completion"]==marker
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("SELECT count(*) FROM attempts WHERE quiz_id=?",(quiz_id,)).fetchone()[0]==1
        receipt.update(passed=True,native_exam_one_action=True,actual_expired_followup=True,
                       exact_retry=True,lost_ack_explicit_retry=True,unchanged_marker=True)
    finally:
        (q.paths["root"]/"long-running-csrf.json").write_text(json.dumps(receipt))
        q.close()
    print(json.dumps(receipt),flush=True)

if __name__=="__main__":main()
