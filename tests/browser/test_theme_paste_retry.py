"""Combined browser coverage for safe theme changes on a retained paste retry."""

import json

from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark


def test_retained_paste_retry_theme_cancel_and_safe_get(browser_stack):
    browser, base = browser_stack.browser, browser_stack.base_url
    source = (
        '1. Select the two colors.\n'
        'A. Blue\nB. Green\nC. Desk\n'
        'Correct Answers: A, B\nSuggested Answer: C\n'
    )
    fields = "[document.querySelector('[name=quiz_title]').value,document.querySelector('[name=quiz_text]').value]"
    browser.set_viewport(1280, 900)
    browser.navigate(base + '/paste')
    browser.wait_for("document.querySelector('#dlmsQuickTheme')?.value==='purple-gold'")
    browser.evaluate(
        "document.querySelector('[name=quiz_title]').value='Synthetic retained draft'; "
        f"document.querySelector('[name=quiz_text]').value={json.dumps(source)}; true"
    )
    browser.click('form.build-workspace button[type=submit]')
    browser.wait_for("location.pathname==='/preview_paste'")
    browser.click('form[action="/process_paste"] button[type=submit]')
    browser.wait_for(
        "location.pathname==='/process_paste' && document.getElementById('pasteRetryHeading') && "
        "document.querySelector('#dlmsQuickTheme')?.value==='purple-gold'"
    )

    assert browser.evaluate(fields) == ['Synthetic retained draft', source]
    portal = browser_stack.data_root / 'config/portal.json'
    before_config = portal.read_bytes()
    theme_change = """(() => {const e=document.querySelector('#dlmsQuickTheme');
        e.focus();e.value='dark';e.dispatchEvent(new Event('change',{bubbles:true})); return true;})()"""
    browser.evaluate("window.confirm=message=>{window.guardMessage=message;return false;}; " + theme_change)
    assert browser.evaluate("window.guardMessage.includes('discards unsaved quiz edits')")
    assert browser.evaluate(
        "location.pathname==='/process_paste' && document.querySelector('#dlmsQuickTheme').value==='purple-gold' "
        "&& document.activeElement.name==='quiz_text'"
    )
    assert browser.evaluate(fields) == ['Synthetic retained draft', source]
    assert portal.read_bytes() == before_config

    browser.evaluate("window.confirm=()=>true; " + theme_change)
    browser.wait_for("location.pathname==='/paste' && document.querySelector('#dlmsQuickTheme')?.dataset.previous==='dark'")
    assert not browser.evaluate("document.getElementById('pasteRetryHeading')!==null")
    assert browser.evaluate(fields) == ['', '']
    assert json.loads(portal.read_text())['theme'] == 'dark'
