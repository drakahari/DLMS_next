"""Actual isolated Firefox geometry and evidence package presentation."""
import json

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
        assert b.evaluate("""(()=>{const f=document.getElementById('aiStudyPackageForm'),s=f.querySelector('select');s.selectedIndex=1;
            f.elements.exam_date.value='2027-03-01';f.elements.minutes.value='20';return !!s.value && f.checkValidity()})()""")
        b.click("#aiStudyPackageForm button[type=submit]")
        b.wait_for_page_ready("document.getElementById('aiStudyPackageDownload')")
        assert b.evaluate("document.getElementById('aiStudyPackagePreview').textContent.includes('1 complete verified incorrect responses')")
        b.evaluate("document.querySelector('#aiStudyPackagePreview details').open=true;true")
        assert b.evaluate("document.querySelector('#aiStudyPackageForm input[name=exam_date]').value === '2027-03-01' && document.querySelector('#aiStudyPackageForm input[name=minutes]').value === '20'")
        for width in (1440, 768, 390, 320):
            b.set_viewport(width, 900)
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
              const fields=[...form.querySelectorAll('label')].map(label=>{
                const field=label.querySelector('input,select'), range=document.createRange();
                range.selectNode(label.firstChild);
                return {gap:field.getBoundingClientRect().top-range.getBoundingClientRect().bottom,
                   height:field.getBoundingClientRect().height,fit:fits(field,cards[0])}
              });
              return {padding:cards.map(x=>parseFloat(getComputedStyle(x).paddingLeft)),gap:r[1].top-r[0].bottom,
                fields, buttons:[fits(form.querySelector('button'),cards[0]),fits(preview.querySelector('button'),cards[1])],
                disclosures:preview.querySelector('details').open && fits(preview.querySelector('details'),cards[1]) &&
                  preview.querySelector('details').scrollWidth<=preview.querySelector('details').clientWidth+1,
                contained:document.documentElement.scrollWidth<=innerWidth+1 && cards.every(c=>c.scrollWidth<=c.clientWidth+1)};
            })()""")
            assert min(geometry["padding"]) >= 16 and geometry["gap"] >= 16, (theme,width,geometry)
            assert all(f["fit"] and f["height"] >= 44 and f["gap"] >= 4 for f in geometry["fields"]), (theme,width,geometry)
            assert all(geometry["buttons"]) and geometry["disclosures"] and geometry["contained"], (theme,width,geometry)
        colors = _theme_contrast_snapshot(b, {
            "subject": ".ai-study-package-fields select",
            "date": ".ai-study-package-fields input[type=date]",
            "minutes": ".ai-study-package-fields input[type=number]",
            "summary": "#aiStudyPackagePreview summary",
            "guidance": ".ai-study-package-guidance p",
        })
        assert all(c["contrast"] >= 4.5 for c in colors.values()), (theme,colors)
        print("PASS", theme, "CTA and package 1440/768/390/320")
    # An invalid optional field is rejected by the actual server even if a
    # client bypasses native validation. Ensure its error card is contained.
    b.evaluate("""(()=>{const f=document.getElementById('aiStudyPackageForm');f.elements.minutes.value='1441';f.submit();return true})()""")
    b.wait_for_page_ready("document.querySelector('[role=alert]')")
    assert b.evaluate("document.querySelector('[role=alert]').textContent.includes('minutes')")
    assert b.evaluate("document.documentElement.scrollWidth<=innerWidth+1 && getComputedStyle(document.querySelector('[role=alert]')).paddingLeft !== '0px'")
