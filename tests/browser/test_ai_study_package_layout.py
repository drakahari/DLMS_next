"""Actual isolated Firefox geometry and evidence package presentation."""
import json
import re
import sqlite3
import time

import pytest

from dlms.themes import THEME_IDS
from tests.browser.test_critical_workflows import (
    browser_server, browser_stack, _new_regular_study_quiz, _wait_for_quiz_mode_controls,
    _theme_contrast_snapshot,
)

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("browser_server", ["empty"], indirect=True)
def test_ai_study_package_geometry_all_themes(browser_stack):
    b, base = browser_stack.browser, browser_stack.base_url
    b.navigate(base + "/ai-study-package")
    b.wait_for_page_ready("document.body.innerText.includes('No user-created subject folders')")
    for width in (320, 1440):
        b.set_viewport(width, 900)
        assert b.evaluate("""(()=>{const c=document.querySelector('.ai-study-package-panel');
          return parseFloat(getComputedStyle(c).paddingLeft)>=16 &&
             document.documentElement.scrollWidth<=innerWidth+1 &&
             c.textContent.includes('How to use your package') &&
             c.textContent.includes('No separate study prompt is needed');})()""")
    quiz_id, html = _new_regular_study_quiz(browser_stack, 2)
    b.navigate(base + "/library")
    b.wait_for_page_ready("window.dlmsCsrfToken")
    folder = ("Synthetic study subject " + "long folder name " * 6).strip()
    assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:""" + json.dumps(folder) + """,csrf_token:window.dlmsCsrfToken});
        return (await fetch('/add_quiz_folder',{method:'POST',body})).ok;})()""")
    assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:""" + json.dumps(folder) + """,id:""" + json.dumps(str(quiz_id)) + """,csrf_token:window.dlmsCsrfToken});
        return (await fetch('/move_quiz_folder',{method:'POST',body})).ok;})()""")
    # Include a second empty subject to exercise native checkbox layout
    # and the combined empty-evidence count in every rendered theme.
    assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:'Other empty subject',csrf_token:window.dlmsCsrfToken});
        return (await fetch('/add_quiz_folder',{method:'POST',body})).ok;})()""")
    # Populate a deliberately large synthetic configured folder catalog
    # without eighty unrelated application writes. The other two folders
    # above were created through the ordinary Library route.
    portal_path=browser_stack.data_root/"config/portal.json"
    cfg=json.loads(portal_path.read_text())
    extra=[f"Archived practice {i:02d} " + "long subject name " * 7 for i in range(1,79)]
    cfg["quiz_folders"] += [name.strip() for name in extra]
    portal_path.write_text(json.dumps(cfg))
    b.navigate(base + "/quizzes/" + html)
    _wait_for_quiz_mode_controls(b, 2)
    b.click(".study-mode-btn")
    b.wait_for("!!durableStudySession && document.querySelector('#choices .choice')")
    b.click("#choices .choice[data-index='1']")
    b.wait_for("studyLearningEventSaves.size===0")
    b.click("#choices .choice[data-index='0']")
    b.wait_for("studyLearningEventSaves.size===0")
    # CSS is theme-independent, but native fields, wrapping and theme palette
    # still need a real Firefox check for every currently available theme.
    for theme in sorted(THEME_IDS):
        b.navigate(base + "/settings")
        b.wait_for_page_ready("window.dlmsCsrfToken")
        assert b.evaluate("fetch('/api/theme',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:"+json.dumps(theme)+"})}).then(r=>r.status)") == 200
        b.navigate(base + "/learning-intelligence")
        b.wait_for_page_ready("document.querySelector('.learning-intelligence-summary')")
        for width in (1440, 320):
            b.set_viewport(width, 900)
            gap = b.evaluate("""(()=>{const a=document.querySelector('.learning-intelligence-actions-panel').getBoundingClientRect(), s=document.querySelector('.learning-intelligence-summary').getBoundingClientRect();return s.top-a.bottom})()""")
            assert gap >= 16, (theme, width, gap)
        b.click('a[href="/ai-study-package"]')
        b.wait_for_page_ready("document.getElementById('aiStudyPackageForm')")
        assert b.evaluate("!packageSubjectPicker.open && packageSubjectCount.textContent==='Choose subject folders' && packageSubjectNames.hidden")
        b.click("#packageSubjectPickerSummary")
        assert b.evaluate("""(()=>{const f=document.getElementById('aiStudyPackageForm');const checks=[...f.querySelectorAll('[name=folder]')];
            checks.slice(0,2).forEach(c=>c.click());
            f.elements.exam_date.value='2027-03-01';f.elements.minutes.value='20';return checks.length===80 && checks.filter(c=>c.checked).length===2 && f.checkValidity()})()""")
        assert b.evaluate("packageSubjectCount.textContent==='2 selected' && packageSubjectNames.textContent.includes('Other empty subject')")
        b.click("#packageSubjectPickerSummary")
        assert b.evaluate("!packageSubjectPicker.open && document.querySelector('.ai-study-package-subject-list').getClientRects().length===0")
        b.click("#aiStudyPackageForm button[type=submit]")
        b.wait_for_page_ready("document.getElementById('aiStudyPackageDownload')")
        assert b.evaluate("document.getElementById('aiStudyPackagePreview').textContent.includes('1 complete verified incorrect responses') && document.getElementById('packagePreview').textContent.includes('2 subjects')")
        assert b.evaluate("""(()=>{const scope=document.getElementById('packageVerifiedEvidence'), history=document.getElementById('packageHistoricalEvidence');
          const count=(root,origin,key)=>Number(root.querySelector(`[data-evidence-origin=${origin}] [data-count=${key}]`).textContent);
          return count(scope,'original','misses')===1 && count(scope,'original','correct')===1
                 && count(scope,'generated','misses')===0 && count(scope,'generated','correct')===0
                 && Number(history.querySelector('[data-count=historical-study]').textContent)===0
                 && document.querySelectorAll('.ai-study-package-subject-evidence').length===2;})()""")
        assert b.evaluate("!packageSubjectPicker.open && packageSubjectCount.textContent==='2 selected' && packageSubjectNames.textContent.includes('Other empty subject')")
        b.evaluate("document.querySelector('#aiStudyPackagePreview details').open=true;true")
        assert b.evaluate("document.querySelector('#aiStudyPackageForm input[name=exam_date]').value === '2027-03-01' && document.querySelector('#aiStudyPackageForm input[name=minutes]').value === '20'")
        for width in (1440, 768, 390, 320):
            b.set_viewport(width, 900)
            compact=b.evaluate("""(()=>{const picker=document.getElementById('packageSubjectPicker'), summary=document.getElementById('packageSubjectPickerSummary'), list=picker.querySelector('.ai-study-package-subject-list');
                return {closed:!picker.open,height:picker.getBoundingClientRect().height,summaryHeight:summary.getBoundingClientRect().height,hidden:list.getClientRects().length===0,contained:picker.scrollWidth<=picker.clientWidth+1}})()""")
            assert compact["closed"] and compact["hidden"] and compact["contained"] and 44<=compact["height"]<=100, (theme,width,compact)
            b.click("#packageSubjectPickerSummary")
            assert b.evaluate("packageSubjectPicker.open")
            scroll=b.evaluate("""(()=>{const list=document.querySelector('.ai-study-package-subject-list');
                return {client:list.clientHeight,scroll:list.scrollHeight,overflow:getComputedStyle(list).overflowY}})()""")
            assert 100<=scroll["client"]<=320 and scroll["scroll"]>scroll["client"] and scroll["overflow"]=="auto", (theme,width,scroll)
            # Global hover animation intentionally scales buttons by 3%.
            # Measure normal layout rather than a pointer left over the CTA.
            b.command('input.performActions', {'context': b.context, 'actions': [
                {'type': 'pointer', 'id': 'layout-pointer', 'parameters': {'pointerType': 'mouse'},
                 'actions': [{'type': 'pointerMove', 'x': 1, 'y': 1, 'origin': 'viewport'}]}]})
            b.wait_for("""[...document.querySelectorAll('.ai-study-package-panel button')].every(n=>getComputedStyle(n).transform === 'none')""")
            geometry = b.evaluate("""(()=>{
              const cards=[...document.querySelectorAll('main > section.ai-study-package-panel')],r=cards.map(x=>x.getBoundingClientRect());
              const form=document.getElementById('aiStudyPackageForm'), preview=document.getElementById('aiStudyPackagePreview');
              const fits=(node,outer)=>{const a=node.getBoundingClientRect(), z=outer.getBoundingClientRect();return a.left>=z.left+15 && a.right<=z.right-15};
              const fields=[...form.querySelectorAll('.ai-study-package-fields label')].map(label=>{
                const field=label.querySelector('input,select'), range=document.createRange();
                range.selectNode(label.firstChild);
                return {gap:field.getBoundingClientRect().top-range.getBoundingClientRect().bottom,
                   height:field.getBoundingClientRect().height,fit:fits(field,cards[0])}
              });
              return {padding:cards.map(x=>parseFloat(getComputedStyle(x).paddingLeft)),gap:r[1].top-r[0].bottom,
                fields, subjects:[...form.querySelectorAll('.ai-study-package-subject-list label')].map(label=>({fit:fits(label,cards[0]),height:label.getBoundingClientRect().height,checked:label.querySelector('input').checked,contained:label.scrollWidth<=label.clientWidth+1})), buttons:[fits(form.querySelector('button'),cards[0]),fits(preview.querySelector('button'),cards[1])],
                disclosures:preview.querySelector('details').open && fits(preview.querySelector('details'),cards[1]) &&
                  preview.querySelector('details').scrollWidth<=preview.querySelector('details').clientWidth+1,
                evidence:[...preview.querySelectorAll('.ai-study-package-origin, .ai-study-package-historical-summary, .ai-study-package-subject-evidence')].map(x=>({fit:fits(x,cards[1]),contained:x.scrollWidth<=x.clientWidth+1,padding:parseFloat(getComputedStyle(x).paddingLeft)})),
                contained:document.documentElement.scrollWidth<=innerWidth+1 && cards.every(c=>c.scrollWidth<=c.clientWidth+1)};
            })()""")
            assert min(geometry["padding"]) >= 16 and geometry["gap"] >= 16, (theme,width,geometry)
            assert all(f["fit"] and f["height"] >= 44 and f["gap"] >= 4 for f in geometry["fields"]), (theme,width,geometry)
            assert len(geometry["subjects"])==80 and sum(f["checked"] for f in geometry["subjects"])==2 and all(f["fit"] and f["height"]>=44 and f["contained"] for f in geometry["subjects"]), (theme,width,geometry)
            assert all(geometry["buttons"]) and geometry["disclosures"] and geometry["contained"], (theme,width,geometry)
            assert len(geometry["evidence"])==9 and all(x["fit"] and x["contained"] and x["padding"]>=10 for x in geometry["evidence"]), (theme,width,geometry)
            b.click("#packageSubjectPickerSummary")
        b.click("#packageSubjectPickerSummary")
        colors = _theme_contrast_snapshot(b, {
            "subject": ".ai-study-package-subject-list label span",
            "date": ".ai-study-package-fields input[type=date]",
            "minutes": ".ai-study-package-fields input[type=number]",
            "summary": "#aiStudyPackagePreview summary",
            "guidance": ".ai-study-package-guidance p",
            "verified": "#packageVerifiedEvidence .ai-study-package-origin span",
            "historical": "#packageHistoricalEvidence .ai-study-package-historical-summary p",
            "subject_evidence": ".ai-study-package-subject-evidence h4",
        })
        assert all(c["contrast"] >= 4.5 for c in colors.values()), (theme,colors)
        # Navigate to the final row by the real pointer helper, which scrolls
        # the independently bounded list. Selection updates the closed summary
        # and stale-preview lock; reverting the checkbox restores the preview.
        b.click(".ai-study-package-subject-list label:last-child input")
        assert b.evaluate("document.querySelector('.ai-study-package-subject-list').scrollTop>0 && packageSubjectCount.textContent==='3 selected' && packageSubjectNames.textContent.includes('+ 1 more') && aiStudyPackageDownload.querySelector('button').disabled")
        b.click(".ai-study-package-subject-list label:last-child input")
        assert b.evaluate("packageSubjectCount.textContent==='2 selected' && !aiStudyPackageDownload.querySelector('button').disabled")
        b.click("#packageSubjectPickerSummary")
        assert b.evaluate("!packageSubjectPicker.open && packageSubjectCount.textContent==='2 selected'")
        print("PASS", theme, "CTA and compact 80-folder picker 1440/768/390/320")
    # An invalid optional field is rejected by the actual server even if a
    # client bypasses native validation. Ensure its error card is contained.
    b.evaluate("""(()=>{const f=document.getElementById('aiStudyPackageForm');f.elements.minutes.value='1441';f.submit();return true})()""")
    b.wait_for_page_ready("document.querySelector('[role=alert]')")
    assert b.evaluate("document.querySelector('[role=alert]').textContent.includes('minutes')")
    assert b.evaluate("document.documentElement.scrollWidth<=innerWidth+1 && getComputedStyle(document.querySelector('[role=alert]')).paddingLeft !== '0px'")


@pytest.mark.parametrize("browser_server", ["empty"], indirect=True)
def test_ai_study_package_multiple_subject_download_and_selection_change(browser_stack, browser_server):
    b, base = browser_stack.browser, browser_stack.base_url
    subjects = ("First Alpha", "Second Beta", "Unselected Gamma")
    quiz_ids = []
    for folder in subjects:
        # Same titles across independent subjects, distinct original stems to
        # remain separate in the real Mixed Quiz catalog's deduplication.
        b.navigate(base+"/create_short_quiz?count=2")
        b.wait_for_page_ready("document.querySelector('[name=question_2]') && window.dlmsCsrfToken")
        b.evaluate("document.querySelector('[name=quiz_title]').value='Same quiz title';"+
            "for(let n=1;n<=2;n++){document.querySelector(`[name=question_${n}]`).value="+json.dumps(folder+" question ")+"+n+'?';"+
            "for(const letter of ['A','B','C','D'])document.querySelector(`[name=choice_${n}_${letter}]`).value='Option '+letter;"+
            "document.querySelector(`[name=correct_${n}_A]`).checked=true;}true")
        b.click("#create-short-quiz-form button[type=submit]")
        b.wait_for("location.pathname.startsWith('/edit_quiz/')")
        quiz_id=int(b.evaluate("location.pathname.split('/').pop()"))
        registry=json.loads((browser_stack.data_root/"config/quizzes.json").read_text())
        html=next(item["html"] for item in registry if item["id"]==quiz_id)
        quiz_ids.append(quiz_id)
        b.navigate(base + "/library")
        b.wait_for_page_ready("window.dlmsCsrfToken")
        assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:"""+json.dumps(folder)+""",csrf_token:window.dlmsCsrfToken});
            return (await fetch('/add_quiz_folder',{method:'POST',body})).ok;})()""")
        assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:"""+json.dumps(folder)+""",id:"""+json.dumps(str(quiz_id))+""",csrf_token:window.dlmsCsrfToken});
            return (await fetch('/move_quiz_folder',{method:'POST',body})).ok;})()""")
        b.navigate(base+"/quizzes/"+html)
        _wait_for_quiz_mode_controls(b,2)
        b.click(".study-mode-btn")
        b.wait_for("!!durableStudySession && document.querySelector('#choices .choice')")
        b.click("#choices .choice[data-index='1']")
        b.wait_for("studyLearningEventSaves.size===0")
        b.click("#choices .choice[data-index='0']")
        b.wait_for("studyLearningEventSaves.size===0")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        ids=[str(conn.execute("SELECT id FROM questions WHERE quiz_id=? ORDER BY id",(qid,)).fetchone()[0]) for qid in quiz_ids]
    # Use the real Mixed Quiz creation route, then record actual Study
    # responses from all three originals, including the unselected third.
    b.navigate(base+"/library")
    b.wait_for_page_ready("window.dlmsCsrfToken")
    assert b.evaluate("""(async()=>{const body=new URLSearchParams({title:'MIX TITLE NOT EXPORTED',csrf_token:window.dlmsCsrfToken});
        for(const id of """+json.dumps(ids)+""")body.append('question_ids',id);
        return (await fetch('/quiz-composer/create',{method:'POST',body})).ok;})()""")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        mixed=conn.execute("SELECT id FROM quizzes WHERE generation_kind='mixed_quiz'").fetchone()[0]
    registry=json.loads((browser_stack.data_root/"config/quizzes.json").read_text())
    html=next(item["html"] for item in registry if item["id"]==mixed)
    b.navigate(base+"/quizzes/"+html)
    _wait_for_quiz_mode_controls(b,3)
    b.click(".study-mode-btn")
    b.wait_for("!!durableStudySession && document.querySelector('#choices .choice')")
    for position in range(3):
        if position:
            b.click("#nextBtn")
            b.wait_for("index==="+str(position))
        b.click("#choices .choice[data-index='1']")
        b.wait_for("studyLearningEventSaves.size===0")
        b.click("#choices .choice[data-index='0']")
        b.wait_for("studyLearningEventSaves.size===0")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        before=conn.execute("SELECT * FROM study_responses ORDER BY rowid").fetchall()
        assert len(before)==12
        assert conn.execute("SELECT count(*) FROM study_responses WHERE was_correct=0").fetchone()[0]==6
    b.context=b.command("browsingContext.create",{"type":"tab"})["context"]
    b.activate()
    b.navigate(base+"/ai-study-package")
    b.wait_for_page_ready("document.getElementById('aiStudyPackageForm')")
    b.set_viewport(390,900)
    # Select one normal folder using actual click, preview one subject.
    assert b.evaluate("!packageSubjectPicker.open && packageSubjectCount.textContent==='Choose subject folders'")
    b.click("#packageSubjectPickerSummary")
    b.click("input[name=folder][value='first alpha']")
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("document.getElementById('aiStudyPackageDownload')")
    assert b.evaluate("packagePreview.textContent.includes('First Alpha') && !packageSubjectPicker.open && packageSubjectCount.textContent==='1 selected' && packageSubjectNames.textContent==='First Alpha'")
    b.click("#packageSubjectPickerSummary")
    # Add second subject and confirm stale download cannot be taken by mistake.
    b.click("input[type=checkbox][name=folder][value='second beta']")
    assert b.evaluate("aiStudyPackageDownload.querySelector('button').disabled && !packagePreviewChanged.hidden")
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("packagePreview.textContent.includes('2 subjects')")
    assert b.evaluate("!aiStudyPackageDownload.querySelector('button').disabled && packagePreviewChanged.hidden && !packageSubjectPicker.open && packageSubjectCount.textContent==='2 selected'")
    assert b.evaluate("new FormData(aiStudyPackageDownload).getAll('folder').length===2")
    assert b.evaluate("""(()=>{const scope=document.getElementById('packageVerifiedEvidence'), rows=document.querySelectorAll('.ai-study-package-subject-evidence');
        const count=(root,origin,key)=>Number(root.querySelector(`[data-evidence-origin=${origin}] [data-count=${key}]`).textContent);
        return rows.length===2 && [...rows].every(row=>count(row,'original','misses')===1 && count(row,'original','correct')===1
            && count(row,'generated','misses')===1 && count(row,'generated','correct')===1)
            && count(scope,'original','misses')===2 && count(scope,'generated','misses')===2
            && count(scope,'original','correct')===2 && count(scope,'generated','correct')===2
            && count(scope,'original','dated-after-miss')===2 && count(scope,'generated','dated-after-miss')===2
            && [...document.querySelectorAll('#aiStudyPackageForm input[name=folder]')].length===3;
        })()""")
    # Actual keyboard-native checkbox toggling; resetting exact selection re-enables preview.
    b.activate()
    b.wait_for("document.hasFocus()")
    b.evaluate("packageSubjectPickerSummary.focus();true")
    assert b.evaluate("document.activeElement===packageSubjectPickerSummary")
    b.press_key("\ue00d")
    assert b.evaluate("packageSubjectPicker.open")
    b.evaluate("document.querySelector('input[type=checkbox][value=\"second beta\"]').focus();true")
    assert b.evaluate("document.activeElement.value === 'second beta'")
    b.press_key("\ue00d")
    assert b.evaluate("aiStudyPackageDownload.querySelector('button').disabled")
    b.press_key("\ue00d")
    assert b.evaluate("!aiStudyPackageDownload.querySelector('button').disabled && packageSubjectCount.textContent==='2 selected'")
    b.evaluate("packageSubjectPickerSummary.focus();true")
    b.press_key("\ue00d")
    assert b.evaluate("!packageSubjectPicker.open")
    b.click("#aiStudyPackageDownload button[type=submit]")
    deadline=time.monotonic()+20
    while time.monotonic()<deadline:
        files=list(browser_server.work_root.glob("firefox-session-*/downloads/DLMS-AI-Study-Package-First-Alpha-and-Second-Beta-*.md"))
        if files:
            text=files[0].read_text()
            try:
                doc=json.loads(text.split("\n```json\n",1)[1].rsplit("\n```",1)[0])
                break
            except (ValueError,IndexError):pass
        time.sleep(.1)
    else:raise AssertionError("No complete Markdown attachment")
    assert re.fullmatch(r"DLMS-AI-Study-Package-First-Alpha-and-Second-Beta-\d{4}-\d{2}-\d{2}T\d{6}Z\.md", files[0].name)
    assert {s["folder"] for s in doc["scope"]["subject_folders"]}==set(subjects[:2])
    assert doc["counts"]["verified_question_versions"]==2
    assert doc["counts"]["complete_verified_misses"]==4
    assert doc["counts"]["verified_original_misses"]==doc["counts"]["verified_generated_or_mixed_misses"]==2
    assert doc["counts"]["verified_original_correct_responses"]==doc["counts"]["verified_generated_or_mixed_correct_responses"]==2
    assert all(q["miss_count"]==2 and sum(r["origin"]=="verified generated or mixed copy" for r in q["responses"])==2 for q in doc["verified_missed_question_versions"])
    assert {q["source_subject_folder"] for q in doc["verified_missed_question_versions"]}==set(subjects[:2])
    assert "Unselected Gamma" not in text and "MIX TITLE NOT EXPORTED" not in text
    assert len(files)==1
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        assert conn.execute("SELECT * FROM study_responses ORDER BY rowid").fetchall()==before


@pytest.mark.parametrize("browser_server", ["empty"], indirect=True)
def test_ai_study_package_historical_reports_and_no_misses(browser_stack, browser_server):
    """A saved old-format durable grade is evidence, not a historical key snapshot."""
    b, base = browser_stack.browser, browser_stack.base_url
    quiz_id, html = _new_regular_study_quiz(browser_stack, 2)
    b.navigate(base + "/library")
    b.wait_for_page_ready("window.dlmsCsrfToken")
    for name in ("Older study subject", "Empty subject"):
        assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:""" + json.dumps(name) + """,csrf_token:window.dlmsCsrfToken});
            return (await fetch('/add_quiz_folder',{method:'POST',body})).ok;})()""")
    assert b.evaluate("""(async()=>{const body=new URLSearchParams({folder:'Older study subject',id:""" + json.dumps(str(quiz_id)) + """,csrf_token:window.dlmsCsrfToken});
        return (await fetch('/move_quiz_folder',{method:'POST',body})).ok;})()""")
    b.navigate(base + "/quizzes/" + html)
    _wait_for_quiz_mode_controls(b, 2)
    b.click(".study-mode-btn")
    b.wait_for("!!durableStudySession && document.querySelector('#choices .choice')")
    b.click("#choices .choice[data-index='0']")
    b.wait_for("studyLearningEventSaves.size===0")
    session_id=b.evaluate("durableStudySession.id")
    study_context=b.context
    b.context=b.command("browsingContext.create",{"type":"tab"})["context"]
    b.activate()
    preview_context=b.context
    b.navigate(base + "/ai-study-package")
    b.wait_for_page_ready("document.getElementById('aiStudyPackageForm')")
    b.click("#packageSubjectPickerSummary")
    b.click("input[name=folder][value='older study subject']")
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("document.getElementById('aiStudyPackageDownload')")
    assert b.evaluate("""packageNoMisses.textContent.includes('does not prove')
        && Number(document.querySelector('#packageHistoricalEvidence [data-count=historical-study]').textContent)===0
        && !document.getElementById('packageSubjectEvidence')""")
    # The less-proven legacy projection is explicitly omitted, not silently
    # promoted to historical durable evidence or interpreted as a perfect result.
    payload={"quizId":quiz_id,"eventId":"synthetic-legacy-projection",
             "questionOrdinal":1,"questionType":"choice","selected":["B"],"wasCorrect":False}
    assert b.evaluate("""(async()=>{const f=document.getElementById('aiStudyPackageForm');
        const r=await fetch('/api/learning-events/study-response',{method:'POST',
          headers:{'Content-Type':'application/json','X-CSRFToken':f.elements.csrf_token.value},
          body:JSON.stringify("""+json.dumps(payload)+""")});return r.status;})()""")==200
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("document.getElementById('packageNoUsableEvidence')")
    assert b.evaluate("""!document.getElementById('packageNoMisses')
        && packageNoUsableEvidence.textContent.includes('missing evidence does not prove a perfect result')
        && aiStudyPackagePreview.textContent.includes('Legacy Study misses without a verified grading revision')
        && aiStudyPackagePreview.textContent.includes('Known recorded dates (UTC)')""")
    # Record the second response through real Study, then model the historical
    # durable format (version stamps did not exist). Change ONLY that synthetic
    # session's manifest item, retaining its original response envelope/grade,
    # ordinal, IDs, timestamps and assessment revision. The separate legacy
    # endpoint lacks that durable session proof and is intentionally not used.
    b.context=study_context
    b.activate()
    b.click("#nextBtn")
    b.wait_for("index===1")
    b.click("#choices .choice[data-index='1']")
    b.wait_for("studyLearningEventSaves.size===0")
    b.click("#finishReviewBtn")
    b.wait_for("studyCompletionMessage.includes('Review completed') && !studyCompletionInProgress")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        session=conn.execute("SELECT manifest_json,completed_at,purpose FROM study_sessions WHERE id=?",(session_id,)).fetchone()
        assert session and session[1] and session[2]=="regular"
        manifest=json.loads(session[0])
        saved=conn.execute("SELECT ordinal,was_correct,question_id FROM study_responses WHERE session_id=? ORDER BY sequence",(session_id,)).fetchall()
        assert len(saved)==2 and saved[0][:2]==(1,1) and saved[1][:2]==(2,0)
        item=manifest[1]
        assert item["id"]==saved[1][2] and "question_evidence_v1" in item
        item.pop("question_evidence_v1")
        assert "source_evidence_v1" not in item
        assert all(item.get(key) is None for key in ("source_id","source_revision","variant"))
        conn.execute("UPDATE study_sessions SET manifest_json=? WHERE id=?",(json.dumps(manifest),session_id))
    b.context=preview_context
    b.activate()
    # A stale preview must not silently download, even though its picker did
    # not change. The stale response refreshes evidence instead.
    stale = b.evaluate("""(async()=>{const f=document.getElementById('aiStudyPackageDownload');
        const r=await fetch(f.getAttribute('action'),{method:'POST',body:new URLSearchParams(new FormData(f))});
        return {status:r.status,attachment:r.headers.get('Content-Disposition')};})()""")
    assert stale == {"status":409,"attachment":None}
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("document.querySelector('#packageHistoricalEvidence [data-count=historical-study]')?.textContent==='1'")
    assert b.evaluate("""(()=>{const h=document.getElementById('packageHistoricalEvidence');
        return h.querySelector('[data-count=historical-study]').textContent==='1'
            && h.querySelector('[data-count=current-references]').textContent==='1'
            && h.textContent.includes('references only') && h.textContent.includes('not as the old wording')
            && h.textContent.includes('Recorded dates (UTC)')
            && !document.getElementById('packageNoMisses')
            && document.querySelector('#packageVerifiedEvidence [data-count=misses]').textContent==='0';})()""")
    b.click("#packageSubjectPickerSummary")
    b.click("input[name=folder][value='empty subject']")
    assert b.evaluate("aiStudyPackageDownload.querySelector('button').disabled")
    b.click("#aiStudyPackageForm button[type=submit]")
    b.wait_for_page_ready("packagePreview.textContent.includes('2 subjects')")
    b.set_viewport(320, 900)
    assert b.evaluate("""(()=>{const rows=[...document.querySelectorAll('.ai-study-package-subject-evidence')];
          const old=rows.find(row=>row.textContent.includes('Older study subject'));
          const empty=rows.find(row=>row.textContent.includes('Empty subject'));
          return old.querySelector('[data-count=historical-study]').textContent==='1'
              && old.querySelector('[data-count=current-references]').textContent==='1'
              && empty.querySelector('[data-evidence-origin=original] [data-count=misses]').textContent==='0'
              && document.documentElement.scrollWidth<=innerWidth+1;})()""")
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        before=(conn.execute("SELECT * FROM study_responses ORDER BY rowid").fetchall(),
                conn.execute("SELECT * FROM study_legacy_responses ORDER BY rowid").fetchall())
    b.click("#aiStudyPackageDownload button[type=submit]")
    deadline=time.monotonic()+20
    while time.monotonic()<deadline:
        files=list(browser_server.work_root.glob("firefox-session-*/downloads/DLMS-AI-Study-Package-Empty-subject-and-Older-study-subject-*.md"))
        if files:
            try:
                text=files[0].read_text()
                doc=json.loads(text.split("\n```json\n",1)[1].rsplit("\n```",1)[0])
                break
            except (ValueError,IndexError):pass
        time.sleep(.1)
    else:raise AssertionError("No complete Markdown attachment")
    assert re.fullmatch(r"DLMS-AI-Study-Package-Empty-subject-and-Older-study-subject-\d{4}-\d{2}-\d{2}T\d{6}Z\.md", files[0].name)
    assert doc["counts"]["historical_study_misses"]==1
    assert doc["counts"]["historical_study_current_question_references"]==1
    assert doc["counts"]["complete_verified_misses"]==0
    assert doc["historical_study_misses_not_version_linked"]
    with sqlite3.connect(browser_stack.data_root/"results.db") as conn:
        assert before==(conn.execute("SELECT * FROM study_responses ORDER BY rowid").fetchall(),
                        conn.execute("SELECT * FROM study_legacy_responses ORDER BY rowid").fetchall())
