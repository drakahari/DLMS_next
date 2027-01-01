/* Direct Start actions hand off once within this tab. A quiz URL alone never starts an attempt. */
(() => {
    document.addEventListener("click", event => {
        const link = event.target.closest?.("a[data-dlms-quick-start]");
        if (!link || event.defaultPrevented || event.button !== 0
            || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        const target = new URL(link.href, location.href);
        const mode = link.dataset.dlmsQuickStart;
        if (target.origin !== location.origin || !target.pathname.startsWith("/quizzes/")
            || !["study", "exam"].includes(mode)) return;
        try {
            sessionStorage.setItem("dlms.quick-start", JSON.stringify({path: target.pathname, mode, at: Date.now()}));
        } catch (_error) {
            // With storage blocked, the ordinary quiz link and its mode picker still work.
        }
    });
})();
