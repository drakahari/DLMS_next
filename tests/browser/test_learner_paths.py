"""Real Firefox checks for the author-to-practice and narrow review entry points."""
import json

import pytest

from tests.browser.test_critical_workflows import (
    RUN_BROWSER_TESTS,
    browser_server,
    browser_stack,
)

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not RUN_BROWSER_TESTS, reason="requires isolated Firefox"),
]


def _create_quiz_from_form(stack, title):
    b = stack.browser
    b.navigate(stack.base_url + "/create_short_quiz?count=1")
    b.wait_for("document.querySelector('[name=question_1]') !== null && window.dlmsCsrfToken")
    # Use the actual builder, not a direct database write, so the handoff is exercised from its redirect.
    b.evaluate("""
      document.querySelector('[name=quiz_title]').value=""" + json.dumps(title) + """;
      document.querySelector('[name=question_1]').value='Which choice is correct?';
      for (const letter of ['A','B','C','D']) document.querySelector(`[name=choice_1_${letter}]`).value=`Option ${letter}`;
      document.querySelector('[name=correct_1_A]').checked=true;
      true
    """)
    b.click("#create-short-quiz-form button[type=submit]")
    b.wait_for("location.pathname.startsWith('/edit_quiz/') && document.querySelector('[data-dlms-quick-start=study]')")
    return b.evaluate("location.href")


def test_build_pdf_link_and_new_quiz_start_actions(browser_stack):
    b = browser_stack.browser
    b.navigate(browser_stack.base_url + "/upload")
    assert "/pdf-import" == b.evaluate("document.querySelector('.build-tip-card a').getAttribute('href')")
    b.click(".build-tip-card a")
    b.wait_for("location.pathname === '/pdf-import'")

    _create_quiz_from_form(browser_stack, "Workflow Exam")
    assert b.evaluate("document.querySelector('a[href$=edit-quiz-form]') !== null")
    b.click("[data-dlms-quick-start=exam]")
    b.wait_for("location.pathname.startsWith('/quizzes/') && typeof examMode !== 'undefined' && examMode && !document.getElementById('quiz').classList.contains('hidden')")

    edit_page = _create_quiz_from_form(browser_stack, "Workflow Study")
    b.click("[data-dlms-quick-start=study]")
    b.wait_for("location.pathname.startsWith('/quizzes/') && typeof durableStudySession !== 'undefined' && !!durableStudySession && !examMode")
    b.navigate(edit_page)
    b.click("[data-dlms-quick-start=exam]")
    # Quick-start never replaces existing Study work; the chooser still offers Resume.
    b.wait_for("!!document.querySelector('.quiz-recovery-resume, #durableStudyResume button') && !document.getElementById('modeSelect').classList.contains('hidden')")
    assert b.evaluate("!examMode && !sessionStorage.getItem('dlms.quick-start')")


def test_smart_review_no_evidence_keeps_topic_controls(browser_stack):
    b = browser_stack.browser
    b.navigate(browser_stack.base_url + "/learning-intelligence")
    b.wait_for("document.getElementById('liLoading').hidden && window.dlmsCsrfToken")
    if b.evaluate("!document.getElementById('liToggleZeroEvidence').hidden"):
        b.click("#liToggleZeroEvidence")
    b.click('[data-li-filter="weak"]')
    b.evaluate("document.getElementById('liSearch').value='browser-concept'; true")
    b.click("#liSmartReviewButton")
    b.wait_for("document.getElementById('liSmartReviewStatus').textContent.includes('evidence threshold')")
    assert b.evaluate("""
      location.pathname === '/learning-intelligence' &&
      document.querySelector('[data-li-filter=weak]').getAttribute('aria-pressed') === 'true' &&
      document.getElementById('liSearch').value === 'browser-concept' &&
      !document.getElementById('liSmartReviewAlternatives').hidden
    """)

    # A focused review is the alternative when there is not enough weak-topic evidence.
    b.click('[data-li-filter="all"]')
    b.evaluate("""
      const search = document.getElementById('liSearch');
      search.value = '';
      search.dispatchEvent(new Event('input', { bubbles: true }));
      true
    """)
    b.wait_for("!!document.querySelector('#liRows tr:first-child .li-concept-review-form button')")
    b.click('#liRows tr:first-child .li-concept-review-form button')
    b.wait_for("!!document.querySelector('#liRows tr:first-child a[data-dlms-quick-start=study]:not([hidden])')")
    b.click('#liRows tr:first-child a[data-dlms-quick-start=study]')
    b.wait_for("location.pathname.startsWith('/quizzes/') && typeof durableStudySession !== 'undefined' && !!durableStudySession && !examMode")
