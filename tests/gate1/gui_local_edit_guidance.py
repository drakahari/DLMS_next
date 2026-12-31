"""Actual disposable Local validation messages, recovery notice and lifecycle."""
from __future__ import annotations
import argparse
import json
from tests.gate1.qt_checks import QtChecks
from tests.gate1.gui_study_edit import setup, open_dialog, facts, pending


def main():
    p=argparse.ArgumentParser();p.add_argument("--profile",required=True)
    p.add_argument("--phase",choices=("validation","held"),required=True);args=p.parse_args()
    q=QtChecks(args.profile);receipt={"passed":False,"phase":args.phase}
    try:
        q.wait("document.querySelector('.dashboard-shutdown')?.disabled===true && !!document.getElementById('dashboardShutdownUnavailable')")
        assert q.js("document.querySelector('.dashboard-shutdown').getAttribute('aria-describedby')==='dashboardShutdownUnavailable'")
        assert q.js("document.getElementById('dashboardShutdownUnavailable').textContent.includes('Close the Desktop app or switch to Server mode')")
        assert not q.js("document.getElementById('dashboardShutdownUnavailable').textContent.includes('LAN/server mode')")
        receipt["local_sidebar_guidance"]=True
        if args.phase=="validation":
            setup(q); before=facts(q)
            for name,expression,expected in (
                ("unchanged","true","Change the question"),
                ("whitespace","document.querySelector('#studyQuestionEditDialog textarea').value='   ';true","Enter nonblank"),
                ("single_to_multi","document.querySelectorAll('#studyQuestionEditDialog input[type=checkbox]')[0].checked=true;true","Keep the current single-answer"),
            ):
                open_dialog(q);q.js(expression)
                q.js("document.querySelector('#studyQuestionEditDialog button[type=submit]').click();true")
                q.wait("document.querySelector('#studyQuestionEditDialog [role=status]')?.textContent.length>0")
                assert expected in q.js("document.querySelector('#studyQuestionEditDialog [role=status]').textContent")
                assert q.js("!document.querySelector('#studyQuestionEditDialog button[type=button]').disabled")
                assert not pending(q) and facts(q)==before
                q.js("document.querySelector('#studyQuestionEditDialog button[type=button]').click();true")
                q.wait("!document.querySelector('#studyQuestionEditDialog')")
                receipt[name]=True
        else:
            expected=json.loads((q.paths["root"]/"native-study-edit-before.json").read_text())["link"]
            q.wait("!!document.getElementById('desktopPendingStudyEditNotice')",20)
            assert q.js("document.querySelector('#desktopPendingStudyEditNotice a').getAttribute('href')")==expected
            q.js("""(async()=>{const r=await fetch('/api/study/position',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
              window.__writeBlocked=r.status})();true""")
            q.wait("window.__writeBlocked===409")
            q.go("/library");q.wait("!!document.getElementById('desktopPendingStudyEditNotice')",20)
            assert q.js("document.querySelector('#desktopPendingStudyEditNotice a').getAttribute('href')")==expected
            q.js("""(async()=>{const r=await fetch('/config/portal.json');const c=await r.json();
              const h=await(await fetch('/settings/lifecycle')).text();const d=new DOMParser().parseFromString(h,'text/html');
              window.__lifecycle=c.desktop_local_managed===true&&c.runtime_mode==='desktop_local'&&
               c.automatic_browser_shutdown_enabled===true&&c.manual_shutdown_available===false&&
               d.querySelector('input[name=automatic_browser_shutdown_enabled]').disabled&&h.includes('Managed by Desktop Local');})();true""")
            q.wait("window.__lifecycle===true && window.dlmsBrowserPresence.enabled===false")
            q.js("document.querySelector('#desktopPendingStudyEditNotice a').click();true")
            q.wait("!!document.getElementById('desktopStudyEditRecovery')",20)
            assert len(pending(q))==1
            receipt.update(dashboard_library_link=True, write_fence=True, local_lifecycle_disabled=True, retained=True)
        receipt["passed"]=True
    finally:
        (q.paths["root"]/("local-edit-guidance-"+args.phase+".json")).write_text(json.dumps(receipt))
        q.close()
    print(json.dumps(receipt),flush=True)

if __name__=="__main__":main()
