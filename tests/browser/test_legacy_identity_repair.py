"""Real Firefox coverage for the repair confirmation surface, with a stubbed API."""

from tests.browser.test_critical_workflows import browser_server, browser_stack, pytestmark


def test_identity_repair_preview_cancel_stale_and_confirm_at_narrow_width(browser_stack):
    browser = browser_stack.browser
    browser.set_viewport(375, 800)
    browser.navigate(browser_stack.base_url + "/admin/maintenance")
    browser.wait_for("document.querySelector('#legacyIdentityPreview') && window.dlmsCsrfToken")
    # Stub only the new API so the browser drives the actual card, keyboard focus order and confirmation;
    # the maintenance service's separate tests cover contents and database writes.
    browser.evaluate("""(() => {
        const normalFetch = window.fetch;
        let previewCount = 0;
        window.repairCalls = [];
        window.fetch = (url, options = {}) => {
            if (!String(url).includes('/legacy-question-identities/')) return normalFetch(url, options);
            if (String(url).endsWith('/preview')) {
                window.repairCalls.push('preview');
                previewCount++;
                return Promise.resolve(Response.json({
                    status: 'ok', eligible_questions: 1, eligible_quizzes: 1,
                    skipped: {generated_or_linked: 2, 'private path sentinel': 1},
                    plan_token: 'preview-' + previewCount
                }));
            }
            const body = JSON.parse(options.body);
            window.repairCalls.push(body);
            if (body.plan_token === 'preview-2') {
                return Promise.resolve(Response.json({error: 'private path sentinel'}, {status: 409}));
            }
            return Promise.resolve(Response.json({
                status: 'ok', repaired_questions: 1, repaired_quizzes: 1, backup: 'safety.zip'
            }));
        };
        return true;
    })()""")
    assert browser.evaluate("getComputedStyle(document.querySelector('#legacyIdentityConfirm')).display") == "none"
    # Start from the existing preceding action and Tab to the new control.
    browser.evaluate("document.querySelector('#rebuildAllBtn').focus(); true")
    browser.press_key("\ue004")  # Tab reaches Help first.
    assert browser.evaluate("document.activeElement.hash") == "#repair-older-questions"
    browser.press_key("\ue004")
    assert browser.evaluate("document.activeElement.id") == "legacyIdentityPreview"
    browser.click("#legacyIdentityPreview")
    browser.wait_for("!document.querySelector('#legacyIdentityConfirm').hidden")
    assert browser.evaluate("window.repairCalls") == ["preview"]
    assert browser.evaluate("document.querySelector('#legacyIdentityStatus').textContent.includes('1 question in 1 quiz')")
    assert browser.evaluate("document.querySelector('#legacyIdentitySkipped').textContent.includes('Generated or linked questions: 2')")
    assert not browser.evaluate("document.querySelector('#legacyIdentitySkipped').textContent.includes('private path sentinel')")
    assert browser.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    browser.press_key("\ue004")
    assert browser.evaluate("document.activeElement.id") == "legacyIdentityApply"
    browser.press_key("\ue004")
    assert browser.evaluate("document.activeElement.id") == "legacyIdentityCancel"
    browser.click("#legacyIdentityCancel")
    assert browser.evaluate("window.repairCalls") == ["preview"]
    assert browser.evaluate("document.querySelector('#legacyIdentityStatus').textContent.includes('cancelled')")
    assert browser.evaluate("document.activeElement.id") == "legacyIdentityPreview"
    browser.click("#legacyIdentityPreview")
    browser.wait_for("!document.querySelector('#legacyIdentityConfirm').hidden")
    browser.click("#legacyIdentityApply")
    browser.wait_for("document.querySelector('#legacyIdentityStatus').textContent.includes('not applied')")
    assert browser.evaluate("document.querySelector('#legacyIdentityConfirm').hidden")
    assert browser.evaluate("document.activeElement.id") == "legacyIdentityPreview"
    assert not browser.evaluate("document.querySelector('#legacyIdentityStatus').textContent.includes('private path sentinel')")
    browser.click("#legacyIdentityPreview")
    browser.wait_for("!document.querySelector('#legacyIdentityConfirm').hidden")
    browser.click("#legacyIdentityApply")
    browser.wait_for("document.querySelector('#legacyIdentityStatus').textContent.includes('safety backup was created')")
    assert browser.evaluate("window.repairCalls") == [
        "preview", "preview", {"confirmation": "repair-legacy-question-identities", "plan_token": "preview-2"},
        "preview", {"confirmation": "repair-legacy-question-identities", "plan_token": "preview-3"},
    ]
    assert browser.evaluate("document.querySelector('#legacyIdentityConfirm').hidden")
