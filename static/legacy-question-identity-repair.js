(() => {
    "use strict";

    const preview = document.getElementById("legacyIdentityPreview");
    const repair = document.getElementById("legacyIdentityApply");
    const cancel = document.getElementById("legacyIdentityCancel");
    const confirmation = document.getElementById("legacyIdentityConfirm");
    const status = document.getElementById("legacyIdentityStatus");
    const report = document.getElementById("legacyIdentityReport");
    const skipped = document.getElementById("legacyIdentitySkipped");
    const endpoint = "/api/maintenance/legacy-question-identities";
    const reasons = {
        already_identified: "Already have identifiers",
        generated_or_linked: "Generated or linked questions",
        unsupported_question_type: "Unsupported question types",
        media_or_metadata: "Media or protected metadata",
        malformed_metadata: "Unreadable metadata",
        incomplete_identity: "Incomplete or inconsistent identifiers (not verified by an exact retained mark)",
        unverified_artifact: "Playable page could not be verified",
        unverified_source: "Original question could not be verified",
    };
    let pending = false;
    let plan = null;

    const count = number => Number.isSafeInteger(number) && number >= 0;
    const quantity = (number, noun) => `${number} ${noun}${number === 1 ? "" : noun === "quiz" ? "zes" : "s"}`;

    function setPending(value) {
        // Keep the active control focused during network work; suppress its action in handlers.
        pending = value;
        for (const button of [preview, repair]) {
            if (value) button.setAttribute("aria-disabled", "true");
            else button.removeAttribute("aria-disabled");
        }
    }

    function clearPreview() {
        // A plan can be used only for the currently displayed preview in this page.
        plan = null;
        if (confirmation.contains(document.activeElement)) preview.focus();
        confirmation.hidden = true;
        report.hidden = true;
        skipped.replaceChildren();
    }

    function renderSkipped(counts) {
        let other = 0;
        for (const [reason, amount] of Object.entries(counts)) {
            if (!count(amount)) throw new Error("Invalid skipped count");
            if (!amount) continue;
            if (!Object.hasOwn(reasons, reason)) {
                other += amount;
                continue;
            }
            const item = document.createElement("li");
            item.textContent = `${reasons[reason]}: ${amount}`;
            skipped.append(item);
        }
        if (other) {
            const item = document.createElement("li");
            item.textContent = `Other safety checks: ${other}`;
            skipped.append(item);
        }
        report.hidden = !skipped.childElementCount;
    }

    preview.addEventListener("click", async () => {
        if (pending) return;
        clearPreview();
        setPending(true);
        status.textContent = "Checking older questions…";
        try {
            const response = await fetch(`${endpoint}/preview`, {cache: "no-store"});
            if (response.status === 403 || response.status === 404) {
                status.textContent = "This repair is unavailable here. Use browser-based DLMS or a compatible Desktop Server.";
                return;
            }
            if (response.status === 409) {
                status.textContent = "DLMS cannot preview the repair right now. Let any active save or maintenance finish, then try Preview again.";
                return;
            }
            const data = await response.json();
            if (!response.ok || data.status !== "ok" || !count(data.eligible_questions) ||
                !count(data.eligible_quizzes) || !data.skipped || typeof data.skipped !== "object" ||
                Array.isArray(data.skipped) || Boolean(data.eligible_questions) !== Boolean(data.eligible_quizzes) ||
                data.eligible_quizzes > data.eligible_questions ||
                (data.eligible_questions && (typeof data.plan_token !== "string" || !data.plan_token))) {
                throw new Error("Invalid preview");
            }
            renderSkipped(data.skipped);
            status.textContent = data.eligible_questions
                ? `${quantity(data.eligible_questions, "question")} in ${quantity(data.eligible_quizzes, "quiz")} can be repaired. The library is unchanged. Review the counts before choosing Confirm and Repair.`
                : "No questions qualify for repair. The library is unchanged.";
            if (data.eligible_questions) {
                plan = {token: data.plan_token, questions: data.eligible_questions, quizzes: data.eligible_quizzes};
                confirmation.hidden = false;
            }
        } catch {
            clearPreview();
            status.textContent = "Could not preview the repair. Check that DLMS is running and try Preview again.";
        } finally {
            setPending(false);
        }
    });

    cancel.addEventListener("click", () => {
        if (pending || !plan) return;
        clearPreview();
        status.textContent = "Repair cancelled. The library is unchanged.";
    });

    repair.addEventListener("click", async () => {
        if (pending || !plan) return;
        const {token, questions, quizzes} = plan;
        clearPreview();
        setPending(true);
        status.textContent = "Creating a safety backup and repairing verified questions…";
        try {
            // The shared navigation script adds the same-origin CSRF header. Never auto-retry a repair.
            const response = await fetch(`${endpoint}/apply`, {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({confirmation: "repair-legacy-question-identities", plan_token: token}),
            });
            if (response.status === 409) {
                status.textContent = "Repair was not applied. The preview may be out of date or DLMS may be busy. Let any active save or maintenance finish, then run Preview again.";
                return;
            }
            const data = await response.json();
            if (response.status === 500 &&
                data.error === "DLMS could not create and verify the safety backup. No question identities were changed.") {
                // Recognize only the backend's fixed backup outcome; never render arbitrary error text.
                status.textContent = "DLMS could not create and verify the safety backup. No question identities were changed. Leave your data intact and resolve the backup error before retrying.";
                return;
            }
            if (!response.ok || data.status !== "ok" ||
                data.repaired_questions !== questions || data.repaired_quizzes !== quizzes ||
                typeof data.backup !== "string" || !data.backup) {
                throw new Error("Unconfirmed repair");
            }
            status.textContent =
                `Repaired ${quantity(questions, "question")} in ${quantity(quizzes, "quiz")}. A safety backup was created. Start a fresh Study to use newly available editing where supported.`;
        } catch {
            status.textContent = "Could not confirm the repair result. Run Preview again to check what still qualifies before retrying.";
        } finally {
            setPending(false);
        }
    });
})();
