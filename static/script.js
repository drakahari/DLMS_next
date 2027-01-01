/* =====================================================
   GLOBAL STATE
===================================================== */
let quiz = [];
let rawQuiz = [];
let index = 0;
let examMode = false;
let userAnswers = {};
let matchingOptionOrders = {};
let matchingInteractionMode = "drag";
let matchingPendingRightIndex = null;
let studyAnkiSelections = new Set();
let paused = false;
let examTimer = null;
const DEFAULT_EXAM_MINUTES = 90;
const configuredExamMinutes = Number(window.examDurationMinutes);
const examDurationMinutes =
    Number.isFinite(configuredExamMinutes) && configuredExamMinutes > 0
        ? Math.floor(configuredExamMinutes)
        : DEFAULT_EXAM_MINUTES;
let timeRemaining = examDurationMinutes * 60;
let examStartTime = null;
let examStartedAt = null;
let learningSessionId = null;
let studyAIConfig = null;
let studyAIConfigRequest = null;
let pendingExamAttempt = null;
let examAttemptSaveInProgress = false;
let examAttemptSettlePromise = null;
let desktopClosing = false;
let recoverySessionId = null;
let quizRecoveryController = null;
let quizRecoveryReady = false;
let studyModeStartPending = false;
let studyLearningEventSequence = 0;
const studyLearningEventSaves = new Map();
let quizContentFingerprint = null;
let studyQuestionEditedOnPage = false;
let studyQuestionEditorOpening = false;
let generatedPracticeStatus = null;
let studyCompletionInProgress = false;
let studyCompletionFailed = false;
let studyCompletionMessage = "";
let missedPracticeCredentials = null;
let missedPracticePending = false;
let missedPracticeNotice = "";
let studyCompletionRevision = 0;
let pendingGeneratedPracticeCompletion = null;

const durableStudySupported = Number.isSafeInteger(Number(window.QUIZ_ID)) && Number(window.QUIZ_ID) > 0;
let durableStudySession = null;
let durableStudyGeneration = null;
// Capture the workspace when this page opens and retain the original value
// through normal replay; a fresh read must never relabel pending Exam answers.
let pageExamWorkspaceGeneration = null;
let activeExamWorkspaceGeneration = null;
let durableStudyReady = Promise.resolve();
let durableStudyPositionSave = Promise.resolve();
const durableStudyOwner = createLearningSessionId();

const CHOICE_ANSWER_ENCODING = "choice-labels-v1";
let desktopRecoveryCapability = null;
let desktopRecoveryPending = 0;
let desktopRecoveryWarnings = [];
async function desktopRecoveryEnabled() {
    if (!desktopRecoveryCapability) desktopRecoveryCapability = (async () => {
        const response = await fetch("/_desktop/recovery/capabilities", {
            headers: {"X-DLMS-Recovery-Client": "1"}, cache: "no-store"
        });
        if (response.status === 404) return false; // ordinary web installation
        const capability = response.ok ? await response.json() : null;
        if (!response.ok || capability?.enabled !== true) {
            throw new Error("Desktop recovery is unavailable. This action has not been confirmed.");
        }
        desktopRecoveryPending = Number(capability.recovery?.count || 0);
        desktopRecoveryWarnings = Array.isArray(capability.recovery?.warnings) ? capability.recovery.warnings : [];
        return true;
    })();
    return desktopRecoveryCapability;
}

async function persistDesktopOrWebAction(kind, payload, webUrl, webFetch) {
    if (!(await desktopRecoveryEnabled())) return webFetch(webUrl, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
    });
    if (!quizContentFingerprint) throw new Error("Quiz source identity is unavailable. This action has not been retained.");
    // Desktop already binds the fingerprint in its envelope. Preserve its journal payload.
    if (kind === "exam") {
        payload = {...payload};
        delete payload.fingerprint;
    }
    return fetch("/_desktop/recovery/action", {
        method: "POST", headers: {"Content-Type": "application/json", "X-DLMS-Recovery-Client": "1"},
        body: JSON.stringify({kind, payload, fingerprint: quizContentFingerprint})
    });
}
// Native Local accepts a correction into a durable request file before
// changing its source. Web and Desktop Server still use the ordinary route.
let desktopStudyEditContext = null;
let desktopStudyEditBlocked = false;
let desktopStudyEditInFlight = null;
let desktopStudyEditSubmitted = false;

async function desktopStudyEditCall(path, envelope) {
    const response = await studyFetch("/_desktop/request/" + path, {
        method: "POST", cache: "no-store",
        // The normal same-origin fetch wrapper attaches the *current* CSRF
        // token, including after studyFetch renews it for an exact retry.
        headers: {"Content-Type": "application/json", "X-DLMS-Recovery-Client": "1"},
        body: JSON.stringify(envelope),
    });
    const value = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(value.error || "Desktop correction could not be verified.");
        error.status = response.status;
        throw error;
    }
    return value;
}

function localStudyEditEnvelope(kind, payload) {
    return {kind, payload, context: desktopStudyEditContext};
}

async function settleDesktopStudyEdit(envelope, alreadyRetained = false) {
    // The native record has a 128 KiB bound; reserve room for its envelope
    // and hashes. Match the conservative ASCII JSON encoding used on disk.
    if (!alreadyRetained && JSON.stringify(envelope).replace(/[^\x00-\x7f]/g, "XXXXXX").length > 120 * 1024) {
        const error = new Error("This correction is too large for Local recovery (120 KiB). Shorten it or edit in the Quiz Library.");
        error.status = 413;
        throw error;
    }
    let status = await desktopStudyEditCall("status", envelope);
    if (status.state === "absent") {
        // A reply can be lost after the native journal fsync. From now on
        // preserve the exact payload and never offer a new edit ID or Cancel.
        desktopStudyEditSubmitted = true;
        await desktopStudyEditCall("action", envelope);
        status = await desktopStudyEditCall("status", envelope);
    }
    if (status.state !== "committed" || status.result?.saved !== true ||
            status.result?.position !== envelope.payload.position ||
            status.assessment_revision !== envelope.payload.assessmentRevision) {
        const error = new Error(status.state === "invalid" && !desktopStudyEditSubmitted && !alreadyRetained
            ? status.detail || "Correct the question before saving."
            : "Original correction is " + (status.state || "unverified") + "; keep its recovery evidence.");
        // Before any action was sent, nothing was retained by this dialog.
        // Let the user correct or cancel the proposal rather than trapping it.
        if (!desktopStudyEditSubmitted && !alreadyRetained) error.status = status.state === "invalid" ? 400 : 409;
        throw error;
    }
    desktopStudyEditSubmitted = true;
    await desktopStudyEditCall("ack", envelope);
    desktopStudyEditSubmitted = false;
    // A committed receipt is readable after takeover, but it does not give
    // the previous owner permission to resume or write another answer.
    return {...status.result, owner_current: status.owner_current, review_completed: status.review_completed};
}

async function initializeDesktopStudyEditRecovery() {
    const response = await fetch("/_desktop/request/context", {
        headers: {"X-DLMS-Recovery-Client": "1"}, cache: "no-store"
    });
    if (response.status === 404) return true; // browser / Desktop Server
    if (!response.ok) throw new Error("Desktop recovery could not be checked. Reopen before studying.");
    const capability = await response.json();
    if (capability.study_question_edit !== true) return true; // older protected native backend
    desktopStudyEditContext = capability.context;
    const listed = await fetch("/_desktop/request/list", {
        headers: {"X-DLMS-Recovery-Client": "1"}, cache: "no-store"
    });
    if (!listed.ok) throw new Error("Desktop correction records could not be checked. Reopen before studying.");
    const records = (await listed.json()).records.filter(record => record.kind === "study_question_edit");
    if (!records.length) return true;
    desktopStudyEditBlocked = true;
    setQuizModeButtonsEnabled(false);
    const panel = document.createElement("section");
    panel.id = "desktopStudyEditRecovery";
    panel.className = "study-learning-save-status";
    const message = document.createElement("p");
    message.setAttribute("role", "status");
    message.textContent = "An earlier Local Study correction needs confirmation before starting or resuming a review. Its original request is retained.";
    panel.append(message);
    if (records.length === 1) {
        const envelope = {kind: records[0].kind, payload: records[0].payload, context: records[0].context};
        const retry = document.createElement("button");
        retry.type = "button"; retry.textContent = "Check and retry saved correction";
        retry.addEventListener("click", async () => {
            retry.disabled = discard.disabled = true;
            try {
                desktopStudyEditInFlight = settleDesktopStudyEdit(envelope, true);
                await desktopStudyEditInFlight;
                location.reload();
            } catch (error) {
                message.textContent = error.message + " No recovery evidence was discarded.";
            } finally {
                desktopStudyEditInFlight = null;
                retry.disabled = discard.disabled = false;
            }
        });
        const discard = document.createElement("button");
        discard.type = "button"; discard.textContent = "Discard only if correction was not saved";
        discard.addEventListener("click", async () => {
            retry.disabled = discard.disabled = true;
            try {
                await desktopStudyEditCall("discard-study-edit", envelope);
                location.reload();
            } catch (error) {
                message.textContent = error.message + " No recovery evidence was discarded.";
            } finally {
                retry.disabled = discard.disabled = false;
            }
        });
        // Both controls resolve the same exact record, never in parallel.
        panel.append(retry, discard);
    } else {
        message.textContent = "Multiple Local correction records need inspection. Reopen the profile or inspect recovery evidence; no request was replayed.";
    }
    document.getElementById("modeSelect")?.append(panel);
    return false;
}

function choiceIndexesForLabels(question, labels) {
    return labels.map(label => question.choices.findIndex(choice => choice.label === label)).sort((a,b) => a-b);
}
function choiceLabelsForIndexes(question, indexes) {
    return indexes.map(value => question.choices[value]?.label);
}
function requiresActualChoiceLabels(questions = rawQuiz) {
    return questions.some(q => (q.type || 'choice') === 'choice' && q.choices.some((c,i) => c.label !== String.fromCharCode(65+i)));
}
async function checkQuizReadiness() {
    if (!durableStudySupported) return;
    const response = await fetch(`/api/study/quiz/${window.QUIZ_ID}`, {cache: "no-store"});
    if (!response.ok) throw new Error("Quiz readiness could not be checked. Keep recovery data and try again.");
    const data = await response.json();
    if (data.readiness && !data.readiness.ready) throw new Error("This quiz needs review before Study or Exam. Review and edit it in Quiz Library. Saved history and recovery are retained.");
}

async function studyFetch(url, options) {
    const response = await fetch(url, options);
    if (response.status !== 400) return response;
    const rejection = await response.clone().json().catch(() => ({}));
    if (rejection.code !== "csrf_failed") return response;
    try {
        if (!window.dlmsRefreshCsrfToken) throw new Error("Security renewal is unavailable");
        await window.dlmsRefreshCsrfToken();
    } catch (_error) {
        throw new Error("Security verification could not be renewed. Keep this tab open and select Retry. No responses were discarded.");
    }
    // CSRF rejection happens before the handler. Retry once with exactly the
    // same identity, sequence and body; never replay an uncertain network save.
    return fetch(url, options);
}

async function studyRequest(url, payload) {
    const response = await studyFetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok !== true) {
        const error=new Error(data.error || "Study progress could not be saved. Retry without leaving this page.");
        error.status=response.status;
        throw error;
    }
    return data;
}

function studyCredentials() {
    return {quizId: Number(window.QUIZ_ID), sessionId: learningSessionId, owner: durableStudyOwner,
        answerEncoding: CHOICE_ANSWER_ENCODING, generation: durableStudyGeneration, assessmentRevision: durableStudySession?.assessment_revision};
}

async function claimDurableStudy(takeover = false, {serverRecovery = false} = {}) {
    const variants = captureQuizRecoveryState().matchingVariants;
    const result = await studyRequest("/api/study/session", {
        ...studyCredentials(), fingerprint: quizContentFingerprint, variants, takeover,
        ...(serverRecovery ? {serverRecovery: true} : {}),
    });
    durableStudySession = result.session;
    studyLearningEventSequence = Math.max(studyLearningEventSequence, result.session.sequence);
    if (takeover) {
        for (const record of studyLearningEventSaves.values()) {
            if (record.payload.contract !== 2 || record.payload.generation !== durableStudyGeneration) {
                throw new Error("This browser queue predates a reset, restore or the new Study contract. Start a new review; saved history is retained.");
            }
            record.payload.owner = durableStudyOwner;
            studyLearningEventSequence = Math.max(studyLearningEventSequence, record.payload.sequence);
        }
    }
    return result.session;
}

async function loadDurableStudy() {
    if (!durableStudySupported) return null;
    const requested = new URLSearchParams(window.location.search).get("resumeStudy");
    const lookup = new URLSearchParams({recover: "1"});
    if (requested !== null) lookup.set("resumeId", requested);
    const response = await fetch('/api/study/quiz/' + window.QUIZ_ID + '?' + lookup, {cache: "no-store"});
    if (!response.ok) throw new Error("Saved Study progress could not be loaded. Reload before starting Study.");
    const data = await response.json();
    durableStudyGeneration = data.generation;
    pageExamWorkspaceGeneration = data.examGeneration || null;
    return {saved: data.session, blocked: data.recovery_blocked, requested};
}

function renderDurableStudyResume(recoveryStatus) {
    document.getElementById("durableStudyResume")?.remove();
    const {saved, blocked, requested} = recoveryStatus || {};
    const local = quizRecoveryController?.savedSessionSummary;
    const modeHeading = document.querySelector("#modeSelect .mode-center h2");
    if (modeHeading) modeHeading.textContent = saved || local || blocked ? "Start a new session" : "Select Mode";
    if (!saved) {
        if (!blocked) return;
        const reasons = {
            older_revision: "This saved Study review was made with an older quiz revision. It cannot resume on the current quiz. Its saved answers are still in Study History.",
            missing_saves: "This saved Study review is missing earlier saves. Retry them in the original quiz tab if it is still available. Saved history is retained.",
            missing: "That Study review could not be found for this quiz. No other review was selected.",
            completed: "That Study review is already finished. It remains in Study History.",
            unavailable: "That Study review cannot be resumed from this page. Its saved history has not been changed.",
        };
        const panel = document.createElement("section");
        panel.id = "durableStudyResume";
        panel.className = "study-learning-save-status";
        const description = document.createElement("p");
        description.textContent = (reasons[blocked] || reasons.unavailable) + " Select Study Mode to start a new review.";
        const history = document.createElement("a");
        history.href = "/study-history";
        history.textContent = "Open Study History";
        panel.append(description, history);
        document.getElementById("modeSelect")?.append(panel);
        return;
    }
    // The browser action restores its pending queue and reconciles the same
    // durable session. Do not offer a competing server-only path for that work.
    if (local && !local.stale && local.mode === "Study" && local.learningSessionId === saved.id) {
        const browserPanel = document.querySelector(".quiz-recovery-panel");
        let summary = document.getElementById("quizRecoveryDurableSummary");
        if (browserPanel && !summary) {
            summary = document.createElement("p");
            summary.id = "quizRecoveryDurableSummary";
            browserPanel.insertBefore(summary, browserPanel.querySelector(".quiz-recovery-actions"));
        }
        if (summary) summary.textContent = `${saved.reviewed} of ${saved.total} questions reviewed on the server. Finish Review has not been saved.`;
        return;
    }
    const container = document.getElementById("modeSelect");
    if (!container) return;
    const panel = document.createElement("section");
    panel.id = "durableStudyResume";
    panel.className = "study-learning-save-status";
    const description = document.createElement("p");
    const selection = requested !== null && requested !== undefined ? "Study review selected from History" : "Unfinished Study review saved on this server";
    description.textContent = selection + ": " + saved.reviewed + " of " + saved.total
        + " questions reviewed. Resume and take over continues this review and stops other tabs from saving to it.";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Resume and take over";
    button.addEventListener("click", async () => {
        if (studyModeStartPending) return;
        const recovery = quizRecoveryController?.savedSessionSummary;
        const cleanEditedCheckpoint = recovery?.stale && Object.keys(saved.edited_question_snapshots || {}).length
            ? quizRecoveryController?.editedStudyCheckpoint?.(saved.id, saved.edited_study_carrier_fingerprint) : null;
        const pendingEditedCheckpoint = recovery?.stale
            ? quizRecoveryController?.pendingEditedStudyCheckpoint?.(saved) : null;
        if (recovery && !cleanEditedCheckpoint && !pendingEditedCheckpoint) {
            if (recovery.stale) {
                quizRecoveryController.showModeStartConflict();
            } else if (recovery.mode === "Study" && recovery.learningSessionId === saved.id) {
                document.querySelector(".quiz-recovery-resume")?.click();
            } else {
                showQuizRecoveryNotice("This browser has a different saved session. Resume it first, or explicitly choose Start Over before taking over the server review. Nothing has been discarded.");
            }
            return;
        }
        button.disabled = true;
        studyModeStartPending = true;
        try {
            if (pendingEditedCheckpoint && await desktopRecoveryEnabled()
                    && (desktopRecoveryPending || desktopRecoveryWarnings.length)) {
                throw new Error("An accepted native save still needs inspection. Reopen this profile before migrating the retained browser response.");
            }
            examMode = false;
            learningSessionId = saved.id;
            recoverySessionId = createLearningSessionId();
            const variants = Object.fromEntries(saved.manifest.flatMap((item, i) => item.variant ? [[String(i), item.variant]] : []));
            quiz = prepareQuizForAttempt(variants);
            matchingOptionOrders = {};
            Object.entries(variants).forEach(([i, variant]) => { if (variant.optionOrder) matchingOptionOrders[`q${i}`] = variant.optionOrder.slice(); });
            userAnswers = {};
            Object.entries(saved.answers).forEach(([i, answer]) => {
                userAnswers[`q${i}`] = answer.type === "choice" ? choiceIndexesForLabels(quiz[Number(i)], answer.selected) : answer.selected;
            });
            index = saved.position;
            studyLearningEventSaves.clear();
            studyLearningEventSequence = saved.sequence;
            durableStudyReady = claimDurableStudy(true, {serverRecovery: true});
            const current = await durableStudyReady;
            if (pendingEditedCheckpoint) {
                const migrated=quizRecoveryController.migratePendingEditedCheckpoint(current,pendingEditedCheckpoint);
                if (!migrated) throw new Error("The retained responses could not be verified or migrated. The earlier checkpoint is unchanged; do not discard it to resume.");
                // Successful restoration returns normally; only explicit false signals failure.
                if ((await restoreQuizRecoveryState(migrated)) === false) {
                    quizRecoveryController.refreshRecoveryPanel();
                    return;
                }
                checkpointQuizRecovery();
                return;
            }
            applyStudyEditSnapshots(current);
            userAnswers = {};
            Object.entries(current.answers).forEach(([i, answer]) => {
                userAnswers[`q${i}`] = answer.type === "choice" ? choiceIndexesForLabels(quiz[Number(i)], answer.selected) : answer.selected;
            });
            index = current.position;
            // Another tab may have created recovery while the claim was in
            // flight. Never replace that record with this server-only resume.
            if (cleanEditedCheckpoint) {
                const view = quizRecoveryController.replaceEditedStudyCheckpoint(
                    saved.id, saved.edited_study_carrier_fingerprint, cleanEditedCheckpoint);
                if (!view) throw new Error("The updated browser checkpoint could not be saved. The previous checkpoint was not discarded. Select Resume and take over to retry.");
                studyAnkiSelections = new Set(view.ankiQuestionIndexes);
                matchingInteractionMode = view.matchingInteractionMode;
            } else if (quizRecoveryReady && !quizRecoveryController.claimNew({preserveExisting: true})) {
                throw new Error("Saved work appeared in this browser while this review was loading. Its recovery record is retained. Resume that work or reload to choose between the sessions.");
            }
            showActiveQuizUI();
            renderQuestion();
        } catch (error) {
            description.textContent = error.message;
            if (error.status === 409) {
                button.hidden = true;
                description.textContent += " Reload the quiz for current recovery options.";
            }
        } finally {
            studyModeStartPending = false;
            button.disabled = false;
        }
    });
    if (local) {
        const alternative = document.createElement("p");
        const clean=local.stale && quizRecoveryController?.editedStudyCheckpoint?.(saved.id,saved.edited_study_carrier_fingerprint);
        const pending=local.stale && quizRecoveryController?.pendingEditedStudyCheckpoint?.(saved);
        if (clean || pending) {
            alternative.textContent= pending
                ? "This is the earlier carrier of the same Study review. Resume and take over will verify and retry the original pending responses. Do not Start Over."
                : "This is the earlier carrier of the same Study review. Resume and take over will preserve its saved answers and view settings. No Start Over is needed.";
            const browserPanel=document.querySelector(".quiz-recovery-panel");
            const explanation=browserPanel?.querySelectorAll("p")[1];
            if(explanation) explanation.textContent=alternative.textContent;
            const title=browserPanel?.querySelector("#quizRecoveryTitle");
            if(title) title.textContent="Continue this edited Study review";
        } else {
            alternative.textContent = local.stale
                ? (local.pendingStudySaves
                    ? "The pending responses remain in browser recovery, but this review cannot verify them against the current source. Do not Start Over unless you choose to discard these unsaved responses."
                    : "This browser has an older quiz revision that cannot be verified for this review. Start Over explicitly discards its browser checkpoint only.")
                : "This is a different review from the saved session in this browser. Resume that session first, or choose Start Over to discard only its browser recovery before taking over this review.";
        }
        panel.append(alternative);
    }
    panel.append(description, button);
    container.append(panel);
}

function saveDurableStudyPosition() {
    if (examMode || !durableStudySession || durableStudySession.completed_at) return;
    const payload = {...studyCredentials(), position: index};
    // Keep rapid Next/Previous writes in navigation order, independently of
    // concurrent answer saves. Capture the claim before another review starts.
    durableStudyPositionSave = durableStudyPositionSave.then(() => studyRequest("/api/study/position", payload)).catch(error => {
        showQuizRecoveryNotice(`Navigation position was not saved. ${error.message}`);
    });
}

function loadStudyAIConfig() {
    if (studyAIConfigRequest) return studyAIConfigRequest;

    studyAIConfigRequest = fetch("/config/portal.json", { cache: "no-store" })
        .then(res => res.json())
        .then(config => {
            studyAIConfig = config;
            return config;
        })
        .catch(err => {
            console.error("[AI Study Mode] Failed to load config:", err);
            studyAIConfig = null;
            return null;
        })
        .finally(() => {
            studyAIConfigRequest = null;
        });

    return studyAIConfigRequest;
}

loadStudyAIConfig();

function createLearningSessionId() {
    return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : `study-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function createStudyLearningEventId() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    // IDs are opaque. Only response creation may allocate a sequence number.
    return `${learningSessionId || "study"}-${Date.now()}-${studyLearningEventSequence}-${Math.random().toString(16).slice(2)}`;
}

function ensureStudyLearningEventStatus() {
    let status = document.getElementById("studyLearningEventStatus");
    if (status) return status;

    const choices = document.getElementById("choices");
    if (!choices) return null;

    status = document.createElement("div");
    status.id = "studyLearningEventStatus";
    status.className = "study-learning-save-status";
    status.hidden = true;
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    const message = document.createElement("span");
    message.className = "study-learning-save-message";
    status.appendChild(message);

    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "study-learning-save-retry";
    retry.textContent = "Retry";
    retry.addEventListener("click", () => {
        if (Array.from(studyLearningEventSaves.values()).some(record => record.state === "failed")) {
            void retryStudyLearningEventSaves();
        } else {
            void finishGeneratedPracticeReview();
        }
    });
    status.appendChild(retry);

    const practice = document.createElement("button");
    practice.type = "button";
    practice.id = "practiceMissedQuestionsBtn";
    practice.textContent = "Practice missed questions";
    practice.hidden = true;
    practice.addEventListener("click", () => { void practiceCompletedStudyMisses(); });
    status.appendChild(practice);

    choices.insertAdjacentElement("afterend", status);
    return status;
}

function updateStudyLearningEventStatus() {
    updateStudyQuestionEditControl();
    const failed = Array.from(studyLearningEventSaves.values())
        .filter(record => record.state === "failed");
    const retrying = Array.from(studyLearningEventSaves.values())
        .some(record => record.retrying === true);
    const status = document.getElementById("studyLearningEventStatus")
        || ((failed.length || retrying || studyCompletionMessage || studyCompletionInProgress)
            ? ensureStudyLearningEventStatus() : null);
    if (!status) return;

    const message = status.querySelector(".study-learning-save-message");
    const retry = status.querySelector(".study-learning-save-retry");
    const practice = status.querySelector("#practiceMissedQuestionsBtn");
    if (practice) {
        practice.hidden = examMode || !missedPracticeCredentials
            || missedPracticeCredentials.sessionId !== learningSessionId;
        practice.disabled = missedPracticePending || studyCompletionInProgress;
    }
    if (!failed.length && !retrying && !studyCompletionMessage && !studyCompletionInProgress
        && (!practice || practice.hidden)) {
        status.hidden = true;
        return;
    }

    status.hidden = false;
    status.classList.toggle("is-retrying", (retrying || studyCompletionInProgress) && !failed.length);
    if (message) {
        if (failed.length) {
            const detail = failed.find(record => record.error)?.error || "Select Retry without leaving this page.";
            message.textContent = `${failed.length} Study response${failed.length === 1 ? "" : "s"} awaiting save confirmation. ${detail}${studyCompletionMessage ? " " + studyCompletionMessage : ""}`;
        } else if (studyCompletionInProgress) {
            message.textContent = studyLearningEventSaves.size
                ? "Waiting for learning progress to save…"
                : "Saving review completion…";
        } else if (retrying) {
            message.textContent = "Retrying learning progress save…";
        } else {
            message.textContent = studyCompletionMessage;
        }
    }
    if (retry) {
        retry.hidden = failed.length === 0 && !studyCompletionFailed;
        retry.disabled = retrying || studyCompletionInProgress;
    }
}

async function practiceCompletedStudyMisses() {
    if (!missedPracticeCredentials || missedPracticePending || examMode
        || missedPracticeCredentials.sessionId !== learningSessionId) return;
    const credentials = missedPracticeCredentials;
    missedPracticePending = true;
    studyCompletionMessage = "Preparing verified misses from this completed review…";
    updateStudyLearningEventStatus();
    try {
        const result = await studyRequest("/api/study/practice-misses", credentials);
        if (credentials !== missedPracticeCredentials || learningSessionId !== credentials.sessionId) return;
        if (!result.url) {
            // A missing/invalid count is not evidence that every answer was
            // correct. A recorded miss can also have no verifiable live source.
            if (Number.isSafeInteger(result.recorded) && result.recorded > 0) {
                studyCompletionMessage = Number.isSafeInteger(result.skipped) && result.skipped >= 0
                    ? "No verified missed questions are available. " + result.skipped + " skipped (grading content changed, source unavailable/unverifiable, or unsupported)."
                    : "No verified missed questions are available. The skipped count could not be confirmed.";
            } else if (result.recorded === 0) {
                studyCompletionMessage = "No recorded missed-question sources were found. Nothing was created.";
            } else {
                studyCompletionMessage = "Missed-question count could not be confirmed. Retry to check this saved review.";
            }
            return;
        }
        const target = new URL(result.url, location.origin);
        if (target.origin !== location.origin || !/^\/quizzes\/[A-Za-z0-9_.-]+\.html$/.test(target.pathname))
            throw new Error("The saved practice link is unavailable.");
        const notice = (result.replayed ? "Already created practice: " : "") + result.included + " verified missed question(s) from your completed review."
            + (result.corrected ? " " + result.corrected + " corrected version(s) included as fresh practice; your original grades are unchanged." : "")
            + (result.skipped ? " " + result.skipped + " skipped (grading content changed, source unavailable/unverifiable, or unsupported)." : "");
        // The same quick-start mechanism used by the Library honors any
        // existing resume state, instead of replacing it with a new Study run.
        sessionStorage.setItem("dlms.quick-start", JSON.stringify({
            path: target.pathname, mode: "study", at: Date.now(), missedPracticeNotice: notice
        }));
        location.assign(target.pathname);
    } catch (error) {
        if (credentials === missedPracticeCredentials) studyCompletionMessage = error.message
            || "Practice was not confirmed. Retry this same review; no duplicate quiz will be created.";
    } finally {
        missedPracticePending = false;
        updateStudyLearningEventStatus();
    }
}

function startStudyLearningEventSave(record, retrying = false) {
    const request = saveStudyLearningEvent(record, retrying);
    record.savePromise = request;
    return request;
}

async function saveStudyLearningEvent(record, retrying = false) {
    const current = studyLearningEventSaves.get(record.eventId);
    if (!current || current.eventId !== record.eventId) return false;

    record.state = "saving";
    record.retrying = retrying;
    updateStudyLearningEventStatus();
    checkpointQuizRecovery();
    try {
        await durableStudyReady;
        const response = await persistDesktopOrWebAction("study", record.payload,
            "/api/learning-events/study-response", studyFetch);
        let data = null;
        try {
            data = await response.json();
        } catch (_error) {
            data = null;
        }
        if (
            !response.ok
            || !data
            || data.ok !== true
            || String(data.event_id || "") !== record.eventId
        ) {
            const failure = new Error(data?.error || `Learning event acknowledgement failed (HTTP ${response.status})`);
            failure.conflict = response.status === 409;
            throw failure;
        }

        const latest = studyLearningEventSaves.get(record.eventId);
        if (latest && latest.eventId === record.eventId) {
            studyLearningEventSaves.delete(record.eventId);
            if (!studyLearningEventSaves.size) studyCompletionMessage = "";
            updateStudyLearningEventStatus();
            if (!completeStudyRecoveryIfReady()) checkpointQuizRecovery();
            if (data.cleanup_pending) showQuizRecoveryNotice("Response saved; Desktop recovery-record cleanup is pending and will retry on restart.");
        }
        return true;
    } catch (error) {
        const latest = studyLearningEventSaves.get(record.eventId);
        if (latest && latest.eventId === record.eventId) {
            record.state = "failed";
            record.retrying = false;
            record.error = error.message;
            studyCompletionMessage = error.conflict ? error.message : "";
            updateStudyLearningEventStatus();
            checkpointQuizRecovery();
        }
        console.warn("Learning event save failed (quiz remains usable):", error);
        return false;
    }
}

async function retryStudyLearningEventSaves() {
    const failed = Array.from(studyLearningEventSaves.values())
        .filter(record => record.state === "failed");
    if (!failed.length) return;

    failed.forEach(record => {
        record.retrying = true;
    });
    updateStudyLearningEventStatus();
    await Promise.all(failed.map(record => startStudyLearningEventSave(record, true)));
}

async function recordStudyLearningEvent(q, wasCorrect, selected, kind = "response", questionOrdinal = index + 1) {
    if (desktopClosing) return;
    if (examMode || !q || !window.QUIZ_ID || !durableStudySupported) return;
    // Finish freezes the session's event set. A clipboard promise can resolve
    // after that boundary; it must not leave an unsavable event behind.
    if (studyCompletionInProgress) return;
    if (durableStudySession?.completed_at) { showQuizRecoveryNotice("This review is finished. Reload and start a new review to answer again."); return; }
    studyCompletionRevision += 1;
    studyCompletionFailed = false;
    studyCompletionMessage = "";
    const eventId = createStudyLearningEventId();
    const payload = {
        quizId: window.QUIZ_ID,
        questionOrdinal,
        questionType: q.type || "choice",
        eventId: eventId,
        sessionId: learningSessionId,
        wasCorrect: wasCorrect,
        selected: selected,
        contract: 2, kind, sequence: ++studyLearningEventSequence, ...studyCredentials()
    };
    const record = {
        eventId: eventId,
        questionKey: `${learningSessionId || "study"}:${payload.questionOrdinal}`,
        payload: payload,
        state: "saving",
        retrying: false
    };
    studyLearningEventSaves.set(record.eventId, record);
    checkpointQuizRecovery();
    await startStudyLearningEventSave(record);
}



/* =====================================================
   LEGACY QUIZ HTML COMPATIBILITY
===================================================== */
document.addEventListener("DOMContentLoaded", () => {
    // Replace the saved page's inline handlers rather than adding a second
    // activation. Older generated quizzes then get the same event-aware behavior.
    const nextButton = document.getElementById("nextBtn") ||
        document.querySelector('#quiz button[onclick="next()"]');
    const previousButton = document.getElementById("prevBtn") ||
        document.querySelector('#quiz button[onclick="prev()"]');
    if (nextButton) nextButton.onclick = next;
    if (previousButton) previousButton.onclick = prev;

    // Existing saved quiz pages may still contain the old generated subtitle.
    // New pages omit it in build_quiz_html; remove only that known legacy markup.
    const hero = document.querySelector("#quizWrapper > .container > .hero-title");
    const subtitle = hero?.querySelector(":scope > span");
    if (subtitle && subtitle.textContent.trim() === String(window.quiz_title || "").trim()) {
        if (subtitle.previousElementSibling?.tagName === "BR") subtitle.previousElementSibling.remove();
        subtitle.remove();
    }

    // Find submit button
    const submitBtn = document.getElementById("submitBtn");
    if (!submitBtn) return;   // nothing to do

    // Find top-left bar target
    const topLeft = document.querySelector(".top-left");
    if (!topLeft) return;     // quiz HTML doesn't support it → do nothing

    // If it's already in top-left, leave it alone
    if (submitBtn.parentElement === topLeft) return;

    console.log("Relocating Submit Exam button to top-left...");
    topLeft.appendChild(submitBtn);
});





/* =====================================================
   LOAD QUIZ JSON
===================================================== */
function setQuizModeButtonsEnabled(enabled) {
    document.querySelectorAll(".study-mode-btn, .exam-mode-btn, #studyModeBtn, #examModeBtn").forEach(button => {
        button.disabled = !enabled;
        button.setAttribute("aria-disabled", String(!enabled));
    });
}

function showQuizRecoveryNotice(message) {
    let notice = document.getElementById("quizRecoveryNotice");
    const modeSelect = document.getElementById("modeSelect");
    const quizPanel = document.getElementById("quiz");
    const host = modeSelect && !modeSelect.classList.contains("hidden") ? modeSelect : quizPanel;
    if (!notice) {
        if (!host) return;
        notice = document.createElement("p");
        notice.id = "quizRecoveryNotice";
        notice.className = "quiz-recovery-notice";
        notice.setAttribute("role", "status");
        notice.setAttribute("aria-live", "polite");
        host.prepend(notice);
    }
    if (host && notice.parentElement !== host) host.prepend(notice);
    notice.textContent = String(message);
}

function loadQuizRecoveryRuntime() {
    if (window.DLMSQuizRecovery) return Promise.resolve(window.DLMSQuizRecovery);
    return new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "/static/quiz-recovery.js";
        script.async = true;
        script.addEventListener("load", () => resolve(window.DLMSQuizRecovery));
        script.addEventListener("error", () => reject(new Error("Quiz recovery module failed to load")));
        document.head.appendChild(script);
    });
}

function takeQuickStartIntent() {
    // Consume the same-tab gesture once, and don't let stale or pasted quiz URLs start sessions.
    try {
        const entry = sessionStorage.getItem("dlms.quick-start");
        sessionStorage.removeItem("dlms.quick-start");
        const intent = JSON.parse(entry);
        const age = Date.now() - intent?.at;
        if (intent?.path === location.pathname && ["study", "exam"].includes(intent.mode)
            && age >= 0 && age < 30000) {
            if (typeof intent.missedPracticeNotice === "string") missedPracticeNotice = intent.missedPracticeNotice.slice(0, 300);
            return intent.mode;
        }
    } catch (_error) { /* Leave the mode picker available. */ }
    return null;
}

async function loadQuiz() {
    const quickStart = takeQuickStartIntent();
    let freshStartVerified = false;
    setQuizModeButtonsEnabled(false);
    try {
        if (!(await initializeDesktopStudyEditRecovery())) return;
        const file = (typeof QUIZ_FILE !== "undefined") ? QUIZ_FILE : "quiz.json";
        console.log("Loading quiz:", file);
        const res = await fetch(file, {cache: "no-store"});
        if (!res.ok) throw new Error("HTTP " + res.status);
        const rawQuizText = await res.text();
        const parsed = JSON.parse(rawQuizText);
        if (!Array.isArray(parsed) || parsed.length === 0) throw new Error("Quiz has no questions");
        rawQuiz = parsed.map(q => ({...q, type: (q.type || "choice").toLowerCase()}));
        quiz = [];
        try {
            const statusResponse = await fetch(`/api/generated-practice/status/${window.QUIZ_ID}`, {cache: "no-store"});
            if (!statusResponse.ok) throw new Error("Generated Practice status unavailable");
            generatedPracticeStatus = await statusResponse.json();
        } catch (_error) {
            generatedPracticeStatus = null;
        }
        // Establish the assessment before any Resume control can restore its
        // saved variant; initial loading must never overwrite resumed work.
        await checkQuizReadiness();
        quiz = prepareQuizForAttempt();
        try {
            const recovery = await loadQuizRecoveryRuntime();
            if (!recovery) throw new Error("Quiz recovery module did not initialize");
            const fingerprint = await recovery.quizFingerprint({
                rawQuizText,
                quizId: window.QUIZ_ID,
                quizFile: file,
                examMinutes: examDurationMinutes,
            });
            quizContentFingerprint = fingerprint;
            const completedStudy = durableStudySupported
                ? await recovery.reconcileCompletedStudy({quizId: window.QUIZ_ID, limit: 1}) : new Set();
            if (completedStudy.size) showQuizRecoveryNotice("This Study review is already finished. Select Study Mode to start a new review.");
            let savedStudy = null;
            try {
                savedStudy = await loadDurableStudy();
                freshStartVerified = durableStudySupported && savedStudy && !savedStudy.saved && !savedStudy.blocked;
            } catch (error) { showQuizRecoveryNotice(error.message); }
            quizRecoveryController = recovery.createController({
                quizId: window.QUIZ_ID,
                quizFile: file,
                examMinutes: examDurationMinutes,
                fingerprint,
                rawQuiz,
                capture: captureQuizRecoveryState,
                restore: restoreQuizRecoveryState,
                canRestore: record => !studyModeStartPending && canRestoreChoiceRecovery(record),
                isCompleted: record => record.session.mode === "Study" && completedStudy.has(record.learningSessionId),
                finishSubmission: recoveredAttempt => { void submitQuiz(true, recoveredAttempt); },
                startOver: () => renderDurableStudyResume(savedStudy),
                recoveryChanged: () => renderDurableStudyResume(savedStudy),
                notify: showQuizRecoveryNotice,
            });
            quizRecoveryController.initialize();
            quizRecoveryReady = true;
            renderDurableStudyResume(savedStudy);
        } catch (recoveryError) {
            console.warn("Quiz recovery unavailable; continuing without it:", recoveryError);
            showQuizRecoveryNotice(quizContentFingerprint
                ? "Quiz recovery is unavailable in this browser. The quiz will continue normally."
                : "DLMS could not verify this quiz. Reload the page before starting an Exam.");
        }
        console.log("Quiz loaded. Questions:", quiz.length);
        setQuizModeButtonsEnabled(true);
        try {
            if (await desktopRecoveryEnabled() && (desktopRecoveryPending > 0 || desktopRecoveryWarnings.length > 0)) {
                setQuizModeButtonsEnabled(false);
                showQuizRecoveryNotice(`${desktopRecoveryPending} accepted Desktop action(s) still need reconciliation. ${desktopRecoveryWarnings.length} recovery warning(s) need inspection. Reopen this profile or inspect its recovery evidence before starting new work.`);
            } else if (quickStart && freshStartVerified && quizRecoveryReady
                       && !quizRecoveryController.savedSessionSummary) {
                // A direct link is a convenience, not permission to replace browser or server recovery.
                await startQuiz(quickStart === "exam");
            }
        } catch (error) {
            setQuizModeButtonsEnabled(false);
            showQuizRecoveryNotice(error.message || "Desktop recovery status is unavailable.");
        }
        if (missedPracticeNotice) {
            const notice = document.createElement("p");
            notice.className = "quiz-recovery-notice";
            notice.id = "missedPracticeSummary";
            notice.setAttribute("role", "status");
            notice.textContent = missedPracticeNotice;
            const modePanel = document.getElementById("modeSelect");
            const host = modePanel && !modePanel.classList.contains("hidden") ? modePanel : document.getElementById("quiz");
            host?.prepend(notice);
        }
    } catch (err) {
        console.error("Failed to load quiz:", err);
        showQuizRecoveryNotice(err.message || "Failed to load quiz questions.");
    }
}
loadQuiz();

/* =====================================================
   UI UPGRADE — Create Top Bar + Move Submit + Timer
   Works for OLD quizzes only.
   If new layout already exists → does nothing.
===================================================== */
document.addEventListener("DOMContentLoaded", () => {

    // If new top-bar already exists (new quizzes), do nothing
    if (document.querySelector(".top-bar")) {
        console.log("Top bar already exists — layout OK");
        return;
    }

    const quizDiv = document.getElementById("quiz");
    const progress = document.getElementById("progressBarOuter");
    const timer = document.getElementById("timer");
    const controls = document.querySelector(".controls");

    // Fail-safe: if we can't find required elements, do nothing
    if (!quizDiv || !progress || !timer || !controls) {
        console.warn("Top bar patch skipped — layout elements missing");
        return;
    }

    // Find submit button
    const submitBtn =
        document.getElementById("submitBtn") ||
        document.querySelector("button[onclick='submitQuiz()']");

    if (!submitBtn) {
        console.warn("Submit button not found — skipping patch");
        return;
    }

    console.log("Applying TOP BAR UI upgrade...");

    // Create top bar containers
    const topBar = document.createElement("div");
    topBar.className = "top-bar";

    const left = document.createElement("div");
    left.className = "top-left";

    const right = document.createElement("div");
    right.className = "top-right";

    // Move submit into left
    left.appendChild(submitBtn);

    // Move timer into right
    right.appendChild(timer);

    // Assemble bar
    topBar.appendChild(left);
    topBar.appendChild(right);

    // Insert bar RIGHT AFTER progress bar
    progress.insertAdjacentElement("afterend", topBar);
});




function prepareQuestionForAttempt(q, savedVariant = null) {
    if (q.type !== "matching" || !Array.isArray(q.pairs)) return q;
    const allPairs = q.pairs.map(pair => ({
        ...pair,
        verification: (pair && typeof pair.verification === "object" && pair.verification) ? {...pair.verification} : {},
        source: (pair && typeof pair.source === "object" && pair.source) ? {...pair.source} : {}
    }));
    let sourcePairIndexes;
    if (savedVariant) {
        sourcePairIndexes = savedVariant.sourcePairIndexes.slice();
    } else {
        sourcePairIndexes = allPairs.map((_, pairIndex) => pairIndex);
        const requested = Number(q.round_size);
        if (Number.isFinite(requested) && requested >= 2 && requested < allPairs.length) {
            sourcePairIndexes = shuffledIndexes(allPairs.length).slice(0, Math.floor(requested));
        }
    }
    let pairs = sourcePairIndexes.map(pairIndex => allPairs[pairIndex]);
    let direction = q.direction || "term_to_definition";
    if (savedVariant) {
        direction = savedVariant.direction;
    } else if (direction === "random") {
        direction = Math.random() < 0.5 ? "term_to_definition" : "definition_to_term";
    }
    if (direction === "definition_to_term") {
        pairs = pairs.map(pair => ({...pair, left: pair.right, right: pair.left}));
    }
    return {
        ...q,
        pairs,
        active_direction: direction,
        _matching_variant: {sourcePairIndexes, direction},
    };
}

function prepareQuizForAttempt(savedVariants = null) {
    return rawQuiz.map((question, questionIndex) => prepareQuestionForAttempt(
        {...question},
        savedVariants ? savedVariants[String(questionIndex)] : null
    ));
}

/* =====================================================
   RENDER QUESTION
===================================================== */
function renderQuestionMedia(q) {
    if (!q || !q.image_url) return "";
    const source = (q.image_source && typeof q.image_source === "object") ? q.image_source : {};
    const attribution = source.attribution
        ? `<div class="question-media-attribution">${escapeHtml(source.attribution)}${source.license ? ` · ${escapeHtml(source.license)}` : ""}</div>`
        : "";
    return `<div class="question-media-block">
        <div class="question-media-wrap">
            <img class="question-media-image" src="${escapeHtml(q.image_url)}" alt="${escapeHtml(q.image_alt || "Question image")}" draggable="false">
            ${renderImageStudyEdits(q.image_edits)}
        </div>
        ${attribution}
    </div>`;
}


// Answering rebuilds #choices synchronously. Remember only the control that
// owned focus on this question, never a selection or a pending save.
function captureAnswerFocus(choices) {
    const active = document.activeElement;
    if (!choices.contains(active) || !active.matches("button, select")) return null;

    const controls = Array.from(choices.querySelectorAll("button, select"));
    const position = controls.indexOf(active);
    // Matching chips disappear and Clear buttons change the order of later rows.
    const row = active.closest(".matching-drag-row");
    return {
        position,
        choice: active.dataset.index,
        answer: active.dataset.matchAnswer,
        target: row?.querySelector("[data-match-target]")?.dataset.matchTarget,
        clear: active.matches(".matching-clear-match"),
    };
}

function restoreAnswerFocus(choices, previous) {
    if (!previous || paused || document.activeElement !== document.body ||
        document.querySelector('#pauseOverlay.show, dialog[open], [aria-modal="true"]:not([hidden])')) return;

    const controls = Array.from(choices.querySelectorAll("button, select"));
    let target = controls[previous.position];
    if (previous.choice !== undefined) {
        target = controls.find(el => el.dataset.index === previous.choice);
    } else if (previous.answer !== undefined) {
        target = controls.find(el => el.dataset.matchAnswer === previous.answer);
    } else if (previous.target !== undefined) {
        target = controls.find(el => el.dataset.matchTarget === previous.target);
        if (previous.clear) {
            // Clearing a match removes its button. Return to that row's target.
            target = target?.closest(".matching-drag-row")?.querySelector(".matching-clear-match") || target;
        }
    }

    const usable = el => el && !el.matches(":disabled") && !el.closest("[inert], [hidden]") &&
        el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    if (!usable(target)) {
        target = controls.slice(previous.position).find(usable) ||
            controls.slice(0, previous.position).reverse().find(usable) ||
            Array.from(document.querySelectorAll("#nextBtn, #finishReviewBtn, #submitBtn")).find(usable);
    }
    target?.focus();
}


function frozenStudyQuestion() {
    return !examMode && Boolean(durableStudySession?.edited_question_snapshots?.[String(index)]);
}

function applyStudyEditSnapshots(session) {
    // Do not replace the fresh source array or let Exam inherit an old key.
    for (const [position, question] of Object.entries(session?.edited_question_snapshots || {})) {
        quiz[Number(position)] = prepareQuestionForAttempt({...question, type: "choice",
            correct: question.correct || question.choices.filter(choice => choice.is_correct).map(choice => choice.label)});
    }
}

function studyQuestionCanEdit() {
    const question = quiz[index];
    return !examMode && !studyCompletionInProgress && !studyQuestionEditorOpening
        && !reviewMarkPending && !reviewMarkSaving
        && durableStudySession?.purpose === "regular" && !durableStudySession.completed_at
        && durableStudySession.editable_question_positions?.includes(index)
        && !frozenStudyQuestion() && question?.type === "choice"
        && !question.image_url && !question.target
        && studyLearningEventSaves.size === 0
        && studyAnswerIsComplete(question, userAnswers[`q${index}`]);
}

function updateStudyQuestionEditControl() {
    const header = document.getElementById("qHeader");
    const prompt = document.getElementById("qText");
    if (!header || !prompt) return;
    let control = document.getElementById("studyQuestionEditControl");
    let notice = document.getElementById("studyQuestionEditNotice");
    if (!control) {
        // Add the header slots at runtime so playable quizzes generated before
        // this update also get the layout without rewriting their saved HTML.
        const count = document.createElement("span");
        count.id = "qHeaderText";
        header.tabIndex = -1;
        control = document.createElement("div");
        control.id = "studyQuestionEditControl";
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Edit this question";
        button.addEventListener("click", openStudyQuestionEditor);
        control.append(button);
        header.replaceChildren(count, control);

        // Keep the longer confirmation with the question, not in the compact header.
        notice = document.createElement("div");
        notice.id = "studyQuestionEditNotice";
        notice.setAttribute("aria-live", "polite");
        prompt.insertAdjacentElement("afterend", notice);
    }
    const button = control.querySelector("button");
    button.hidden = !studyQuestionCanEdit();
    control.hidden = button.hidden;
    const isFrozen = frozenStudyQuestion();
    notice.hidden = !isFrozen;
    const message = isFrozen
        ? "Correction saved for future attempts. This review keeps the original question and saved answer." : "";
    if (notice.textContent !== message) notice.textContent = message;
}

async function openStudyQuestionEditor() {
    if (!studyQuestionCanEdit()) return;
    studyQuestionEditorOpening = true;
    updateStudyQuestionEditControl();
    const position = index;
    const identity = {...studyCredentials(), position, sequence: studyLearningEventSequence,
        carrierFingerprint: quizContentFingerprint};
    try {
        await durableStudyPositionSave;
        const {question} = desktopStudyEditContext
            ? await desktopStudyEditCall("study-edit-open", localStudyEditEnvelope("study_question_edit_open", identity))
            : await studyRequest("/api/study/question-edit", identity);
        if (examMode || index !== position || learningSessionId !== identity.sessionId
                || studyLearningEventSaves.size || studyLearningEventSequence !== identity.sequence) return;
        const dialog = document.createElement("dialog");
        const heading = document.createElement("h2");
        heading.id = "study-question-edit-title";
        heading.textContent = "Edit this question";
        dialog.id = "studyQuestionEditDialog";
        dialog.setAttribute("aria-labelledby", heading.id);
        const form = document.createElement("form");
        const intro = document.createElement("p");
        intro.textContent = "The source quiz updates immediately. This answered card keeps its original wording and grade."
            + (desktopStudyEditContext ? " Local corrections use a protected recovery record (120 KiB limit)."
                + (question.correct.length > 1 ? " Keep multiple correct choices." : " Keep exactly one correct choice.") : "");
        form.append(heading, intro);
        function input(labelText, value, limit, required) {
            const label = document.createElement("label");
            const description = document.createElement("span");
            description.textContent = labelText;
            const field = document.createElement("textarea");
            field.required = required;
            field.maxLength = limit;
            field.rows = 2;
            field.value = value;
            label.append(description, field);
            form.append(label);
            return field;
        }
        const prompt = input("Question", question.question, 10000, true);
        const rows = question.choices.map(choice => {
            const text = input(`Choice ${choice.label}`, choice.text, 10000, true);
            const label = document.createElement("label");
            const check = document.createElement("input");
            check.type = "checkbox";
            check.checked = question.correct.includes(choice.label);
            label.append(check, `Choice ${choice.label} is correct`);
            form.append(label);
            return {label: choice.label, text, check};
        });
        const explanation = input("Explanation", question.explanation, 20000, false);
        const error = document.createElement("p");
        error.setAttribute("role", "status");
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.textContent = "Cancel";
        const save = document.createElement("button");
        save.type = "submit";
        save.textContent = "Save & keep studying";
        const discard = document.createElement("button");
        discard.type = "button";
        discard.textContent = "Discard only if correction was not saved";
        discard.hidden = true;
        form.append(error, cancel, save, discard);
        dialog.append(form);
        document.body.append(dialog);
        let payload = null;
        let saving = false;
        const fields = [prompt, explanation, ...rows.flatMap(row => [row.text, row.check])];
        cancel.addEventListener("click", () => { if (!saving && !payload) dialog.close(); });
        discard.addEventListener("click", async () => {
            if (!desktopStudyEditContext || !payload || saving) return;
            saving = true;
            discard.disabled = save.disabled = true;
            try {
                await desktopStudyEditCall("discard-study-edit", localStudyEditEnvelope("study_question_edit", payload));
                desktopStudyEditSubmitted = false;
                payload = null;
                dialog.close();
            } catch (problem) {
                error.textContent = problem.message;
            } finally {
                saving = false;
                discard.disabled = save.disabled = false;
            }
        });
        dialog.addEventListener("cancel", event => { if (saving || payload) event.preventDefault(); });
        dialog.addEventListener("close", () => {
            dialog.remove();
            studyQuestionEditorOpening = false;
            updateStudyQuestionEditControl();
            const focus = document.querySelector("#studyQuestionEditControl button:not([hidden])")
                || document.getElementById("qHeader");
            focus?.focus();
        });
        form.addEventListener("submit", async event => {
            event.preventDefault();
            if (saving) return;
            if (examMode || index !== position || learningSessionId !== identity.sessionId
                    || studyLearningEventSaves.size || studyLearningEventSequence !== identity.sequence) {
                error.textContent = "The current Study answer or position changed. Cancel and reopen the editor.";
                return;
            }
            if (!payload && desktopStudyEditContext && !rows.some(row => row.check.checked)) {
                error.textContent = "Select at least one existing correct answer.";
                return;
            }
            if (!payload) {
                payload = {...identity, editId: createLearningSessionId(), questionUid: question.uid,
                    expectedRevision: question.revision, correction: {
                    question: prompt.value,
                    choices: rows.map(row => ({label: row.label, text: row.text.value})),
                    correct: rows.filter(row => row.check.checked).map(row => row.label),
                    explanation: explanation.value,
                }};
            }
            saving = true;
            cancel.disabled = save.disabled = discard.disabled = true;
            fields.forEach(field => field.disabled = true);
            error.textContent = "";
            try {
                let res;
                if (desktopStudyEditContext) {
                    desktopStudyEditInFlight = settleDesktopStudyEdit(localStudyEditEnvelope("study_question_edit", payload));
                    res = await desktopStudyEditInFlight;
                } else res = await studyRequest("/api/study/question-edit", payload);
                if (!res.saved || res.position !== position) throw new Error("Correction acknowledgement was not verified.");
                if (desktopStudyEditContext && (!res.owner_current || res.review_completed)) {
                    desktopStudyEditBlocked = true;
                    location.reload(); // resume explicitly under current ownership
                    return;
                }
                durableStudySession.edited_question_snapshots ||= {};
                // The currently rendered question is still the exact old card.
                durableStudySession.edited_question_snapshots[String(position)] = {...quiz[position]};
                studyQuestionEditedOnPage = true;
                // Keep the old Study carrier for responses, but drop the
                // former source-bound mark context before rendering another card.
                invalidateReviewMarkContext();
                payload = null;
                dialog.close();
                renderQuestion();
                checkpointQuizRecovery();
            } catch (problem) {
                if ((!desktopStudyEditContext || !desktopStudyEditSubmitted)
                        && [400, 409, 413].includes(problem.status)) {
                    payload = null;
                    fields.forEach(field => field.disabled = false);
                    cancel.disabled = false;
                    error.textContent = problem.message;
                } else {
                    // An uncertain acknowledgement keeps one immutable request
                    // available for retry. It must not mint another correction.
                    error.textContent = "Save not confirmed. Select Retry to check this same correction.";
                    save.textContent = "Retry save";
                    discard.hidden = !desktopStudyEditContext || !desktopStudyEditSubmitted;
                }
            } finally {
                desktopStudyEditInFlight = null;
                saving = false;
                save.disabled = discard.disabled = false;
            }
        });
        dialog.showModal();
        prompt.focus();
        return;
    } catch (error) {
        showQuizRecoveryNotice(error.message);
    } finally {
        if (!document.getElementById("studyQuestionEditDialog")) {
            studyQuestionEditorOpening = false;
            updateStudyQuestionEditControl();
        }
    }
}

function renderQuestion() {
    if (!quiz.length) return;

    const q = quiz[index];
    const key = `q${index}`;
    const selected = userAnswers[key] || [];
    updateStudyQuestionEditControl();

    const headerEl = document.getElementById("qHeaderText") || document.getElementById("qHeader");
    const textEl = document.getElementById("qText");
    const choicesEl = document.getElementById("choices");

    if (headerEl) {
        headerEl.innerText = `Question ${index + 1} of ${quiz.length}`;
    }
    if (textEl) {
        textEl.innerText = q.question || "";
    }

    if (!choicesEl) return;
    const previous = choicesEl.dataset.questionKey === key ? captureAnswerFocus(choicesEl) : null;
    choicesEl.dataset.questionKey = key;

    // Matching v1 is intentionally kept out of AI/Anki single-choice helpers.
    // Those workflows assume A-Z choices and can be extended separately later.
    const studyAiBtn = document.getElementById("studyAiBtn");
    const studyCopyBtn = document.getElementById("studyCopyBtn");
    const studyAnkiBtn = document.getElementById("studyAnkiBtn");
    if (studyAiBtn) studyAiBtn.style.display = (!examMode && q.type === "choice" && !frozenStudyQuestion()) ? "inline-block" : "none";
    if (studyCopyBtn) studyCopyBtn.style.display = (!examMode && q.type === "choice" && !frozenStudyQuestion()) ? "inline-block" : "none";
    if (studyAnkiBtn) studyAnkiBtn.style.display = (!examMode && q.type === "choice") ? "inline-block" : "none";
    const copyStatus = document.getElementById("questionCopyStatus");
    if (copyStatus) copyStatus.textContent = "";

    if (q.type === "hotspot") {
        renderHotspotQuestion(q, key, selected, choicesEl);
        updateProgressBar();
        updateNavButtons();
        updatePauseButtonUI();
        updateTimerLabelUI();
        updateStudyModeBadge();
        updateStudyAnkiButton();
        updateStudyAnkiExportButton();
        restoreAnswerFocus(choicesEl, previous);
        return;
    }

    if (q.type === "matching") {
        renderMatchingQuestion(q, key, selected, choicesEl);
        updateProgressBar();
        updateNavButtons();
        updatePauseButtonUI();
        updateTimerLabelUI();
        updateStudyModeBadge();
        updateStudyAnkiButton();
        updateStudyAnkiExportButton();
        restoreAnswerFocus(choicesEl, previous);
        return;
    }

    choicesEl.innerHTML = renderQuestionMedia(q);
    const isMultiChoice = Array.isArray(q.correct) && q.correct.length > 1;
    choicesEl.setAttribute("role", "group");
    choicesEl.setAttribute(
        "aria-label", isMultiChoice ? "Select all correct answers" : "Select one answer"
    );
    (q.choices || []).forEach((choice, i) => {
        let cls = "choice";


// Only visually “select” answers in EXAM MODE
if (examMode && selected.includes(i)) {
    cls += " selected";
}


        const choiceElement = document.createElement("button");
        choiceElement.type = "button";
        choiceElement.className = cls;
        choiceElement.dataset.index = String(i);
        choiceElement.setAttribute("aria-pressed", String(selected.includes(i)));
        choiceElement.setAttribute(
            "aria-label", `${String(choice.label ?? "")}. ${String(choice.text ?? "")}`
        );
        if (frozenStudyQuestion()) choiceElement.disabled = true;
        choiceElement.addEventListener("click", () => selectChoice(i));

        const labelElement = document.createElement("b");
        labelElement.textContent = `${String(choice.label ?? "")}.`;
        choiceElement.appendChild(labelElement);
        choiceElement.appendChild(document.createTextNode(` ${String(choice.text ?? "")}`));
        choicesEl.appendChild(choiceElement);
    });

    // Study mode: immediately show correct/incorrect colors
   if (!examMode && selected.length > 0) {
    applyStudyFeedback();
}


    updateProgressBar();
    updateNavButtons();
    updatePauseButtonUI();
    updateTimerLabelUI();
    updateStudyModeBadge();
    updateStudyAnkiButton();
    updateStudyAnkiExportButton();
    restoreAnswerFocus(choicesEl, previous);
}


function pointInHotspot(x, y, shape) {
    if (!shape || typeof shape !== "object") return false;

    if (shape.type === "circle") {
        const dx = x - Number(shape.x);
        const dy = y - Number(shape.y);
        const radius = Number(shape.radius);
        return Number.isFinite(radius) && (dx * dx + dy * dy) <= radius * radius;
    }

    if (shape.type === "polygon" && Array.isArray(shape.points) && shape.points.length >= 3) {
        let inside = false;
        const pts = shape.points;
        for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            const xi = Number(pts[i][0]), yi = Number(pts[i][1]);
            const xj = Number(pts[j][0]), yj = Number(pts[j][1]);
            const intersects = ((yi > y) !== (yj > y)) &&
                (x < (xj - xi) * (y - yi) / ((yj - yi) || Number.EPSILON) + xi);
            if (intersects) inside = !inside;
        }
        return inside;
    }

    return false;
}

const hotspotCursors = {};
function moveHotspotCursor(event) {
    if (paused) return;
    const movement = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    if (!movement[event.key]) return;
    event.preventDefault();
    const point = hotspotCursors[index] || {x: 0.5, y: 0.5};
    const step = event.shiftKey ? 0.1 : 0.01;
    point.x = Math.max(0, Math.min(1, point.x + movement[event.key][0] * step));
    point.y = Math.max(0, Math.min(1, point.y + movement[event.key][1] * step));
    hotspotCursors[index] = point;
    const marker = event.currentTarget.querySelector(".hotspot-keyboard-cursor");
    marker.style.left = `${point.x * 100}%`;
    marker.style.top = `${point.y * 100}%`;
    document.getElementById("hotspotPosition").textContent = `Cursor: ${Math.round(point.x * 100)}% across, ${Math.round(point.y * 100)}% down. Not submitted.`;
}

function renderImageStudyEdits(edits) {
    if (!Array.isArray(edits) || !edits.length) return "";
    return `<span class="quiz-image-edit-overlay">${edits.map(edit => {
        if (!edit || typeof edit !== "object") return "";
        if (edit.type === "mask") {
            const style = ["blur","white","black"].includes(edit.style) ? edit.style : "blur";
            return `<span class="quiz-image-edit mask ${style}" style="left:${Number(edit.x)*100}%;top:${Number(edit.y)*100}%;width:${Number(edit.w)*100}%;height:${Number(edit.h)*100}%"></span>`;
        }
        if (edit.type === "text") {
            const tone = edit.tone === "dark" ? "dark" : "light";
            return `<span class="quiz-image-edit text ${tone}" style="left:${Number(edit.x)*100}%;top:${Number(edit.y)*100}%;font-size:${Math.max(10,Math.min(48,Number(edit.size)||18))}px">${escapeHtml(edit.text || "")}</span>`;
        }
        return "";
    }).join("")}</span>`;
}

function renderHotspotQuestion(q, key, selected, choicesEl) {
    const answer = (selected && typeof selected === "object" && !Array.isArray(selected)) ? selected : null;
    const hasAnswer = answer && Number.isFinite(Number(answer.x)) && Number.isFinite(Number(answer.y));
    const isCorrect = hasAnswer ? pointInHotspot(Number(answer.x), Number(answer.y), q.target) : false;

    const cursor = hotspotCursors[index] || {x: 0.5, y: 0.5};
    let marker = `<span class="hotspot-keyboard-cursor" aria-hidden="true" style="left:${cursor.x * 100}%;top:${cursor.y * 100}%">+</span>`;
    if (hasAnswer) {
        marker += `<span class="hotspot-click-marker ${(!examMode && isCorrect) ? "correct" : (!examMode ? "wrong" : "")}"
            style="left:${Number(answer.x) * 100}%;top:${Number(answer.y) * 100}%"></span>`;
    }

    let feedback = "";
    if (!examMode && hasAnswer) {
        let details = `<div>Try another location on the image.</div>`;
        if (isCorrect) {
            const verification = q.verification || {};
            const verified = verification.status === "source-checked"
                ? `<span class="matching-study-chip verified">✓ Source checked</span>` : "";
            const explanation = q.explanation
                ? `<div class="matching-study-explanation">${escapeHtml(q.explanation)}</div>` : "";
            const referenceBasis = verification.reference_basis
                ? `<div class="matching-study-source">Reference basis: ${escapeHtml(verification.reference_basis)}</div>` : "";
            details = `<div class="matching-study-correct-answer"><strong>Structure:</strong> ${escapeHtml(q.target_label || "")}</div>
                <div class="matching-study-meta">${verified}</div>
                ${explanation}
                ${referenceBasis}`;
        }

        feedback = `<div class="matching-study-feedback ${isCorrect ? "is-correct" : "is-wrong"}">
            <div class="matching-study-feedback-title">${isCorrect ? "✓ Correct" : "✕ Not quite"}</div>
            ${details}
        </div>`;
    }

    const source = q.image_source || {};
    const attribution = source.attribution
        ? `<div class="hotspot-attribution">${escapeHtml(source.attribution)}${source.license ? ` · ${escapeHtml(source.license)}` : ""}</div>`
        : "";

    choicesEl.innerHTML = `
        <div class="hotspot-question">
            <div class="matching-instructions" id="hotspot-instructions-${key}">Click a position to submit it. With the image focused, use arrow keys to position the cursor (Shift for larger steps), then Enter or Space to submit. The cursor starts in the centre; it is not the answer.</div>
            <button type="button" class="hotspot-image-wrap" onclick="selectHotspot(event)" onkeydown="moveHotspotCursor(event)" aria-label="Position and submit image answer" aria-describedby="hotspot-instructions-${key}">
                <img class="hotspot-image" src="${escapeHtml(q.image_url || "")}" alt="${escapeHtml(q.image_alt || "Anatomy image")}" draggable="false">
                ${renderImageStudyEdits(q.image_edits)}
                ${marker}
            </button>
            <output id="hotspotPosition" aria-live="polite">Cursor: ${Math.round(cursor.x * 100)}% across, ${Math.round(cursor.y * 100)}% down.</output>
            ${attribution}
            ${feedback}
        </div>`;
}

function answerChangesBlocked() {
    if (studyQuestionEditorOpening) return true;
    if (examMode) return paused;
    if (studyCompletionInProgress) {
        showQuizRecoveryNotice("Review is finishing. Wait for confirmation before changing answers.");
        return true;
    }
    if (durableStudySession?.completed_at) {
        showQuizRecoveryNotice("This review is finished. Reload to start another review.");
        return true;
    }
    return false;
}

function selectHotspot(event) {
    if (answerChangesBlocked()) return;
    if (!quiz.length) return;
    const q = quiz[index];
    if (!q || q.type !== "hotspot") return;

    let x;
    let y;
    if (event.detail === 0) {
        ({x, y} = hotspotCursors[index] || {x: 0.5, y: 0.5});
    } else {
        const wrap = event.currentTarget;
        const img = wrap.querySelector(".hotspot-image");
        if (!img) return;

        const rect = img.getBoundingClientRect();
        if (!rect.width || !rect.height) return;

        x = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
        y = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
    }

    hotspotCursors[index] = {x, y};
    userAnswers[`q${index}`] = {x, y};
    checkpointQuizRecovery();
    if (!examMode) {
        void recordStudyLearningEvent(q, pointInHotspot(x, y, q.target), {x, y});
    }
    renderQuestion();
}

function shuffledIndexes(length) {
    const arr = Array.from({length}, (_, i) => i);
    for (let i = arr.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [arr[i], arr[j]] = [arr[j], arr[i]];
    }
    return arr;
}

function matchingFeedbackHtml(q, pair, leftIndex, chosen) {
    if (examMode || chosen === "") return "";
    const isCorrect = Number(chosen) === leftIndex;
    let details = `<div>Try a different match.</div>`;
    if (isCorrect) {
        const category = pair.category ? `<span class="matching-study-chip">${escapeHtml(pair.category)}</span>` : "";
        const verification = (pair.verification && typeof pair.verification === "object") ? pair.verification : {};
        const source = (pair.source && typeof pair.source === "object")
            ? pair.source
            : ((q.source && typeof q.source === "object") ? q.source : {});
        const verificationStatus = String(verification.status || "").toLowerCase();
        const isSourceChecked = ["source-checked", "source-aligned", "source-basis-verified", "verified"].includes(verificationStatus);
        const verified = isSourceChecked ? `<span class="matching-study-chip verified">✓ Source checked</span>` : "";
        const explanation = pair.explanation ? `<div class="matching-study-explanation">${escapeHtml(pair.explanation)}</div>` : "";
        const referenceText = verification.reference_basis || safeProvenanceLabel(source);
        const sourceUrls = Array.isArray(verification.source_urls) ? verification.source_urls.filter(Boolean) : [];
        const sourceUrl = safeExternalUrl(sourceUrls[0] || source.url || "");
        const referenceBasis = referenceText ? `<div class="matching-study-source"><strong>Reference basis:</strong> ${escapeHtml(referenceText)}</div>` : "";
        const sourceLink = sourceUrl ? `<div class="matching-study-source"><strong>Source:</strong> <a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(sourceUrl)}</a></div>` : "";
        details = `<div class="matching-study-meta">${category}${verified}</div>${explanation}${referenceBasis}${sourceLink}`;
    }
    return `<div class="matching-study-feedback ${isCorrect ? "is-correct" : "is-wrong"}">
        <div class="matching-study-feedback-title">${isCorrect ? "✓ Correct" : "✕ Not quite"}</div>
        ${details}
    </div>`;
}

function getMatchingAnswers(key) {
    const selected = userAnswers[key];
    return (selected && typeof selected === "object" && !Array.isArray(selected)) ? selected : {};
}

function renderMatchingQuestion(q, key, selected, choicesEl) {
    const pairs = Array.isArray(q.pairs) ? q.pairs : [];
    if (!matchingOptionOrders[key] || matchingOptionOrders[key].length !== pairs.length) {
        matchingOptionOrders[key] = shuffledIndexes(pairs.length);
    }
    const answers = (selected && typeof selected === "object" && !Array.isArray(selected)) ? selected : {};
    const order = matchingOptionOrders[key];
    const modeControls = `<div class="matching-mode-controls" role="group" aria-label="Matching interaction">
        <button type="button" class="matching-mode-button ${matchingInteractionMode === "drag" ? "active" : ""}" onclick="setMatchingInteractionMode('drag')">Drag &amp; Drop</button>
        <button type="button" class="matching-mode-button ${matchingInteractionMode === "select" ? "active" : ""}" onclick="setMatchingInteractionMode('select')">Dropdowns</button>
    </div>`;

    if (matchingInteractionMode === "select") {
        const options = order.map(idx => `<option value="${idx}">${escapeHtml(pairs[idx].right)}</option>`).join("");
        choicesEl.innerHTML = renderQuestionMedia(q) + `<div class="matching-question">${modeControls}<div class="matching-instructions">Choose the matching answer for each item. You can switch back to Drag &amp; Drop at any time.</div>${pairs.map((pair, leftIndex) => {
            const chosen = answers[leftIndex] === undefined ? "" : String(answers[leftIndex]);
            let cls = "matching-row";
            if (!examMode && chosen !== "") cls += Number(chosen) === leftIndex ? " matching-correct" : " matching-wrong";
            return `<div class="${cls}"><div class="matching-left"><span class="matching-left-number">${leftIndex + 1}</span>${escapeHtml(pair.left)}</div><select class="matching-select" onchange="selectMatch(${leftIndex}, this.value)"><option value="">Select a match…</option>${options}</select>${matchingFeedbackHtml(q, pair, leftIndex, chosen)}</div>`;
        }).join("")}</div>`;
        choicesEl.querySelectorAll(".matching-select").forEach((select, idx) => {
            if (answers[idx] !== undefined) select.value = String(answers[idx]);
        });
        return;
    }

    const assigned = new Set(Object.values(answers).map(Number).filter(Number.isFinite));
    const pool = order.filter(idx => !assigned.has(idx));
    const poolHtml = pool.map(idx => `<button type="button" class="matching-answer-chip${matchingPendingRightIndex === idx ? " selected" : ""}" draggable="true" data-match-answer="${idx}" aria-pressed="${matchingPendingRightIndex === idx ? "true" : "false"}">${escapeHtml(pairs[idx].right)}</button>`).join("");
    const rowsHtml = pairs.map((pair, leftIndex) => {
        const chosen = answers[leftIndex] === undefined ? "" : String(answers[leftIndex]);
        const chosenIndex = chosen === "" ? null : Number(chosen);
        let cls = "matching-drag-row";
        if (!examMode && chosen !== "") cls += chosenIndex === leftIndex ? " matching-correct" : " matching-wrong";
        const targetText = chosenIndex !== null && pairs[chosenIndex] ? escapeHtml(pairs[chosenIndex].right) : "Drop or tap an answer here";
        return `<div class="${cls}">
            <div class="matching-left"><span class="matching-left-number">${leftIndex + 1}</span>${escapeHtml(pair.left)}</div>
            <button type="button" class="matching-drop-target${chosen !== "" ? " filled" : ""}" data-match-target="${leftIndex}" aria-label="Match for ${escapeHtml(pair.left)}">${targetText}</button>
            ${chosen !== "" ? `<button type="button" class="matching-clear-match" onclick="clearMatch(${leftIndex})" aria-label="Clear match for ${escapeHtml(pair.left)}">×</button>` : '<span class="matching-clear-spacer"></span>'}
            ${matchingFeedbackHtml(q, pair, leftIndex, chosen)}
        </div>`;
    }).join("");

    choicesEl.innerHTML = renderQuestionMedia(q) + `<div class="matching-question">${modeControls}
        <div class="matching-instructions"><strong>Drag &amp; Drop:</strong> drag an answer into a target. On touch or keyboard, tap/select an answer first, then tap/select its target.</div>
        <div class="matching-answer-pool" aria-label="Answer pool"><div class="matching-answer-pool-title">Answer pool</div><div class="matching-answer-pool-items">${poolHtml || '<span class="matching-pool-empty">All answers are placed.</span>'}</div></div>
        <div class="matching-drag-list">${rowsHtml}</div>
    </div>`;
    bindMatchingDragInteractions();
}

function setMatchingInteractionMode(mode) {
    if (paused) return;
    matchingInteractionMode = mode === "select" ? "select" : "drag";
    matchingPendingRightIndex = null;
    checkpointQuizRecovery();
    renderQuestion();
}

function commitMatchingAnswer(leftIndex, rightIndex) {
    if (answerChangesBlocked()) return;
    if (!quiz.length) return;
    const q = quiz[index];
    const key = `q${index}`;
    let answers = getMatchingAnswers(key);
    answers = {...answers};
    Object.keys(answers).forEach(existingLeft => {
        if (Number(answers[existingLeft]) === Number(rightIndex) && Number(existingLeft) !== Number(leftIndex)) delete answers[existingLeft];
    });
    answers[leftIndex] = Number(rightIndex);
    userAnswers[key] = answers;
    matchingPendingRightIndex = null;
    checkpointQuizRecovery();
    if (!examMode) {
        const pairs = Array.isArray(q.pairs) ? q.pairs : [];
        const complete = pairs.length >= 2 && pairs.every((_, pairIndex) => answers[pairIndex] !== undefined);
        const correct = complete ? pairs.every((_, pairIndex) => Number(answers[pairIndex]) === pairIndex) : null;
        void recordStudyLearningEvent(q, correct, answers);
    }
    renderQuestion();
}

function clearMatch(leftIndex) {
    if (answerChangesBlocked()) return;
    const key = `q${index}`;
    const answers = {...getMatchingAnswers(key)};
    delete answers[leftIndex];
    userAnswers[key] = answers;
    if (!examMode) void recordStudyLearningEvent(quiz[index], null, answers);
    matchingPendingRightIndex = null;
    checkpointQuizRecovery();
    renderQuestion();
}

function bindMatchingDragInteractions() {
    document.querySelectorAll("[data-match-answer]").forEach(chip => {
        const rightIndex = Number(chip.dataset.matchAnswer);
        chip.addEventListener("dragstart", event => {
            event.dataTransfer.setData("text/plain", String(rightIndex));
            event.dataTransfer.effectAllowed = "move";
            chip.classList.add("dragging");
        });
        chip.addEventListener("dragend", () => chip.classList.remove("dragging"));
        chip.addEventListener("click", () => {
            if (paused) return;
            matchingPendingRightIndex = matchingPendingRightIndex === rightIndex ? null : rightIndex;
            renderQuestion();
        });
    });
    document.querySelectorAll("[data-match-target]").forEach(target => {
        const leftIndex = Number(target.dataset.matchTarget);
        target.addEventListener("dragover", event => {
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            target.classList.add("drag-over");
        });
        target.addEventListener("dragleave", () => target.classList.remove("drag-over"));
        target.addEventListener("drop", event => {
            event.preventDefault();
            target.classList.remove("drag-over");
            const rightIndex = Number(event.dataTransfer.getData("text/plain"));
            if (Number.isInteger(rightIndex)) commitMatchingAnswer(leftIndex, rightIndex);
        });
        target.addEventListener("click", () => {
            if (Number.isInteger(matchingPendingRightIndex)) commitMatchingAnswer(leftIndex, matchingPendingRightIndex);
        });
    });
}

function selectMatch(leftIndex, rightIndexValue) {
    if (!quiz.length) return;
    if (rightIndexValue === "") {
        clearMatch(leftIndex);
        return;
    }
    commitMatchingAnswer(leftIndex, Number(rightIndexValue));
}

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;"}[ch]));
}

function safeExternalUrl(value) {
    const raw = String(value ?? "").trim();
    if (!raw) return "";
    try {
        const url = new URL(raw);
        if (!["http:", "https:"].includes(url.protocol)) return "";
        const hostname = url.hostname.toLowerCase().replace(/\.$/, "");
        const isLoopback = hostname === "localhost"
            || hostname.endsWith(".localhost")
            || hostname === "0.0.0.0"
            || hostname === "::1"
            || hostname === "[::1]"
            || /^127(?:\.\d{1,3}){3}$/.test(hostname);
        if (isLoopback || url.origin === window.location.origin) return "";
        return url.href;
    } catch (_error) {
        return "";
    }
}

function safeProvenanceLabel(source, fallback = "") {
    const values = [source?.dataset, source?.work, source?.organization];
    for (const value of values) {
        const label = String(value ?? "").trim();
        if (!label) continue;
        if (/^https?:/i.test(label) && !safeExternalUrl(label)) continue;
        if (/(?:^|[\\/])[^\\/]+\.(?:html?|json)(?:[?#].*)?$/i.test(label)) continue;
        return label;
    }
    return fallback;
}

function choiceStudyState(q, selected) {
    const correctIndexes = choiceIndexesForLabels(q, q.correct || []);
    const isMulti = correctIndexes.length > 1;
    const evaluable = !isMulti || selected.length === correctIndexes.length;
    const isCorrect = evaluable
        ? selected.length === correctIndexes.length && selected.every((value, idx) => value === correctIndexes[idx])
        : null;
    return {
        correctIndexes,
        isCorrect,
        hasIncorrectSelection: selected.some(value => !correctIndexes.includes(value)),
    };
}

/* =====================================================
   SELECT CHOICE
===================================================== */
function selectChoice(i) {
    if (answerChangesBlocked() || frozenStudyQuestion()) return;
    if (!quiz.length) return;

    const q = quiz[index];
    const key = `q${index}`;

    const isMulti = Array.isArray(q.correct) && q.correct.length > 1;
    let arr = userAnswers[key] || [];

    // --- STUDY MODE ---
    if (!examMode) {

        if (!isMulti) {
            // A second activation of the same single choice is not a new
            // response. In particular it must not mint a second eventId
            // while the first Desktop save is awaiting its acknowledgment.
            if (Array.isArray(userAnswers[key]) && userAnswers[key].length === 1 && userAnswers[key][0] === i) return;
            // single-answer question → normal behavior
            arr = [i];
        } else {
            // MULTI-ANSWER STUDY MODE → toggle selections
            if (arr.includes(i)) {
                arr = arr.filter(v => v !== i);
            } else {
                arr.push(i);
                arr.sort((a,b) => a-b);
            }
        }

        userAnswers[key] = arr;
        checkpointQuizRecovery();
        const state = choiceStudyState(q, arr);
        void recordStudyLearningEvent(q, state.isCorrect, choiceLabelsForIndexes(q, arr));
        renderQuestion();
        return;
    }

    // --- EXAM MODE ---
    if (!isMulti) {
        arr = [i];
    } else {
        if (arr.includes(i)) {
            arr = arr.filter(v => v !== i);
        } else {
            arr.push(i);
            arr.sort((a,b) => a-b);
        }
    }

    userAnswers[key] = arr;
    checkpointQuizRecovery();
    renderQuestion();
}



/* =====================================================
   NAVIGATION
===================================================== */
function focusQuestionAfterKeyboardNavigation(event) {
    // Native keyboard and assistive activation clicks have no pointer count.
    // Focus the new prompt (not an answer) so the next Tab enters the answers.
    // Mouse, touch and scripted navigation retain their previous behavior.
    if (!event?.isTrusted || event.detail !== 0) return;
    const prompt = document.getElementById("qText");
    if (!prompt) return;
    prompt.tabIndex = -1;
    prompt.focus({ preventScroll: true });
    prompt.scrollIntoView({ block: "start", inline: "nearest", behavior: "instant" });
}

function next(event) {
    if (studyQuestionEditorOpening) return;
    if (paused || !quiz.length) return;
    if (index < quiz.length - 1) {
        index++;
        saveDurableStudyPosition();
        renderQuestion();
        checkpointQuizRecovery();
        focusQuestionAfterKeyboardNavigation(event);
    }
}

function prev(event) {
    if (studyQuestionEditorOpening) return;
    if (paused || !quiz.length) return;
    if (index > 0) {
        index--;
        saveDurableStudyPosition();
        renderQuestion();
        checkpointQuizRecovery();
        focusQuestionAfterKeyboardNavigation(event);
    }
}

/* =====================================================
   NAV BUTTON VISIBILITY (HIDE NEXT ON LAST QUESTION)
===================================================== */
function updateNavButtons() {
    // Try common ways to find the buttons (works across old/new quiz HTML)
    const buttons = Array.from(document.querySelectorAll("button"));

    const nextBtn =
        document.getElementById("nextBtn") ||
        buttons.find(b => (b.getAttribute("onclick") || "").includes("next(")) ||
        buttons.find(b => (b.textContent || "").trim().toLowerCase() === "next") ||
        buttons.find(b => (b.textContent || "").toLowerCase().includes("next"));

    const prevBtn =
        document.getElementById("prevBtn") ||
        buttons.find(b => (b.getAttribute("onclick") || "").includes("prev(")) ||
        buttons.find(b => (b.textContent || "").trim().toLowerCase() === "prev") ||
        buttons.find(b => (b.textContent || "").toLowerCase().includes("prev"));

    // If we can't find the buttons on this quiz HTML, do nothing safely
    if (!quiz.length) return;

    // Prev disabled on first question (nice UX; safe)
    if (prevBtn) prevBtn.disabled = (index === 0);

    // Hide Next on last question; show otherwise
    if (nextBtn) {
        const isLast = (index === quiz.length - 1);
        nextBtn.style.display = isLast ? "none" : "inline-block";
    }

    const showFinish = durableStudySupported && !examMode && index === quiz.length - 1;
    let finishBtn = document.getElementById("finishReviewBtn");
    if (showFinish && !finishBtn) {
        const nav = nextBtn?.parentElement || document.querySelector(".quiz-nav-buttons");
        if (nav) {
            finishBtn = document.createElement("button");
            finishBtn.id = "finishReviewBtn";
            finishBtn.type = "button";
            finishBtn.textContent = "Finish Review";
            finishBtn.addEventListener("click", () => { void finishGeneratedPracticeReview(); });
            nav.appendChild(finishBtn);
        }
    }
    if (finishBtn) {
        finishBtn.style.display = showFinish ? "inline-block" : "none";
        finishBtn.disabled = studyCompletionInProgress;
    }
    ["studyAiBtn", "studyCopyBtn"].forEach(id => {
        const button = document.getElementById(id);
        if (button) button.disabled = studyCompletionInProgress;
    });
}

/* =====================================================
   STUDY MODE UI VISIBILITY
===================================================== */
function updateStudyModeUI() {
    const timer = document.getElementById("timer");
    const pauseBtn =
        document.getElementById("pauseBtn") ||
        document.querySelector("button[onclick='pauseQuiz()']");

    if (!examMode) {
        // Study mode → hide timer + pause
        if (timer) timer.style.display = "none";
        if (pauseBtn) pauseBtn.style.display = "none";
    } else {
        // Exam mode → restore
        if (timer) timer.style.display = "";
        if (pauseBtn) pauseBtn.style.display = "";
    }
}


/* =====================================================
   PAUSE BUTTON VISIBILITY
===================================================== */
function updatePauseButtonUI() {
    const pauseBtn =
        document.getElementById("pauseBtn") ||
        document.querySelector("button[onclick='pauseQuiz()']");

    if (!pauseBtn) return;

    // Study mode → hide pause
    pauseBtn.style.display = examMode ? "inline-block" : "none";
}


/* =====================================================
   TIMER LABEL VISIBILITY
===================================================== */
function updateTimerLabelUI() {
    const timerLabel = document.querySelector(
        "#timer, .timer, .time-remaining, #timeRemaining"
    );

    if (!timerLabel) return;

    timerLabel.style.display = examMode ? "" : "none";
}


/* =====================================================
   STUDY MODE BADGE
===================================================== */
function updateStudyModeBadge() {
    let badge = document.getElementById("studyModeBadge");
    let sessionIntro = document.getElementById("studySessionIntro");

    if (!examMode) {
        if (!sessionIntro) {
            const topLeft = document.querySelector(".top-bar .top-left");
            if (topLeft) {
                sessionIntro = document.createElement("div");
                sessionIntro.id = "studySessionIntro";
                sessionIntro.className = "study-session-intro";
                sessionIntro.innerHTML = `
                    <span class="study-session-eyebrow">Study Session</span>
                    <h3>Learn at your own pace</h3>
                    <p>Untimed practice with feedback as you answer.</p>
                `;
                topLeft.appendChild(sessionIntro);
            }
        }
        if (!badge) {
            badge = document.createElement("div");
            badge.id = "studyModeBadge";
            badge.className = "study-mode-badge";
            badge.innerHTML = '<svg class="dlms-icon dlms-inline-icon" aria-hidden="true" focusable="false"><use href="/static/icons.svg#study"></use></svg><span>Study Mode</span>';

            const timer = document.getElementById("timer");
            if (timer && timer.parentNode) {
                timer.parentNode.insertBefore(badge, timer.nextSibling);
            }
        }
        if (sessionIntro) sessionIntro.hidden = false;
        if (badge) badge.hidden = false;
    } else {
        if (sessionIntro) sessionIntro.hidden = true;
        if (badge) badge.hidden = true;
    }
}



/* =====================================================
   STUDY-MODE FEEDBACK
===================================================== */
function applyStudyFeedback() {
    if (!quiz.length) return;

    const q = quiz[index];
    if (!q.correct || !Array.isArray(q.correct)) return;

    const key = `q${index}`;
    const selected = userAnswers[key] || [];

    const state = choiceStudyState(q, selected);
    const correctIndexes = state.correctIndexes;

    const buttons = document.querySelectorAll("#choices .choice");

    // Clear previous feedback
    buttons.forEach(btn => {
        btn.classList.remove("correct-choice", "wrong-choice");
        btn.setAttribute("aria-pressed", String(selected.includes(Number(btn.dataset.index))));
    });

    // Mark ONLY what the user picked
    selected.forEach(idx => {
        if (!buttons[idx]) return;

        if (correctIndexes.includes(idx)) {
            buttons[idx].classList.add("correct-choice");   // green
            buttons[idx].setAttribute("aria-label", `${buttons[idx].getAttribute("aria-label")}. Correct.`);
        } else {
            buttons[idx].classList.add("wrong-choice");     // red
            buttons[idx].setAttribute("aria-label", `${buttons[idx].getAttribute("aria-label")}. Incorrect.`);
        }
    });

    const choicesEl = document.getElementById("choices");
    if (choicesEl) {
        choicesEl.querySelector(".choice-study-explanation")?.remove();
        if (selected.length) {
            if (state.isCorrect) {
                const source = (q.source && typeof q.source === "object") ? q.source : {};
                const explanation = q.explanation
                    ? `<div class="matching-study-explanation">${escapeHtml(q.explanation)}</div>` : "";
                const sourceUrl = safeExternalUrl(source.url);
                const sourceLine = sourceUrl
                    ? `<div class="matching-study-source"><strong>Source:</strong> <a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(safeProvenanceLabel(source, sourceUrl))}</a></div>` : "";
                choicesEl.insertAdjacentHTML("beforeend", `<div class="matching-study-feedback is-correct choice-study-explanation"><div class="matching-study-feedback-title">✓ Correct</div>${explanation}${sourceLine}</div>`);
            } else {
                const message = state.hasIncorrectSelection
                    ? "✕ Not quite — try another answer."
                    : "Keep going — select all correct answers.";
                choicesEl.insertAdjacentHTML("beforeend", `<div class="matching-study-feedback is-wrong choice-study-explanation"><div class="matching-study-feedback-title">${message}</div></div>`);
            }
        }
    }
}




const reviewMarkMissingSource = 'This quiz page cannot verify its source. Open a registered current quiz, or regenerate an older saved quiz, before saving marks. Existing browser marks are retained.';
let reviewMarkContext = null;
let reviewMarkLoad = null;
let reviewMarkContextVersion = 0;
let reviewMarkSaving = false;
function invalidateReviewMarkContext() {
    reviewMarkContextVersion++;
    reviewMarkContext = null;
    reviewMarkLoad = null;
}
let reviewMarkPending = null;
let legacyReviewMarksAdopted = false;
let desktopReviewIdentity = null;
let desktopReviewChecked = false;
function sameReviewPayload(a,b) {
    const stable=value=>Array.isArray(value)?value.map(stable):value&&typeof value==='object'?
        Object.fromEntries(Object.keys(value).sort().map(key=>[key,stable(value[key])])):value;
    return JSON.stringify(stable(a))===JSON.stringify(stable(b));
}
const reviewMarkPendingKey = `dlms.reviewMarkPending.${window.QUIZ_ID}`;
try { reviewMarkPending=JSON.parse(localStorage.getItem(reviewMarkPendingKey) || 'null'); } catch (_) { /* Keep unreadable storage untouched. */ }
const reviewMarkBrowserRecord=reviewMarkPending;
if (reviewMarkPending?.context && reviewMarkPending?.payload) reviewMarkPending=reviewMarkPending.payload;

function reviewMarkStatus(message) {
    let node = document.getElementById("reviewMarkStatus");
    if (!node) {
        node = document.createElement("p"); node.id="reviewMarkStatus"; node.setAttribute("role","status");
        document.getElementById("questionTools")?.append(node);
    }
    node.textContent=message;
}
async function loadReviewMarks() {
    if (!quizContentFingerprint || !durableStudySupported) return null;
    const contextVersion = reviewMarkContextVersion;
    if (!desktopReviewChecked) {
        const identity=await fetch('/_desktop/request/context',{headers:{'X-DLMS-Recovery-Client':'1'},cache:'no-store'});
        if (identity.status !== 404) {
            if (!identity.ok) throw new Error('Desktop Review recovery context is unavailable; no mark was sent.');
            desktopReviewIdentity=(await identity.json()).context;
            const listed=await fetch('/_desktop/request/list',{headers:{'X-DLMS-Recovery-Client':'1'},cache:'no-store'});
            if (!listed.ok) throw new Error('Desktop Review recovery records cannot be checked; no mark was sent.');
            const records=(await listed.json()).records.filter(record=>record.kind==='review_save' && record.payload.quiz_id===Number(window.QUIZ_ID));
            if (reviewMarkBrowserRecord?.context) {
                if (!sameReviewPayload(reviewMarkBrowserRecord.context,desktopReviewIdentity))
                    throw new Error('Mark browser evidence belongs to another Desktop dataset; it was not replayed.');
            } else if (reviewMarkBrowserRecord && !records.length) {
                throw new Error('Unbound older mark evidence needs inspection; it was not relabeled.');
            }
            if (records.length>1 || (records.length && reviewMarkPending && !sameReviewPayload(records[0].payload,reviewMarkPending)))
                throw new Error('Conflicting saved Review evidence needs inspection; no mark was sent.');
            if (records.length) reviewMarkPending=records[0].payload;
        }
        desktopReviewChecked=true;
    }
    // The old page carrier is still required for its Study history. Ask the
    // server to verify the live source separately for unedited mark positions.
    const continuation = studyQuestionEditedOnPage
        ? {...studyCredentials(), carrierFingerprint:quizContentFingerprint} : null;
    const data=await studyRequest('/api/review-marks/context',{quiz_id:Number(window.QUIZ_ID),fingerprint:quizContentFingerprint,
        ...(continuation ? {studyContinuation:continuation} : {})});
    if (contextVersion !== reviewMarkContextVersion) return null;
    reviewMarkContext={...data, ...(continuation ? {studyContinuation:continuation} : {})};
    if (reviewMarkPending) reviewMarkStatus('A mark request is awaiting confirmation. Select the mark button to retry it; your previous browser marks are retained.');
    return reviewMarkContext;
}
function editableLegacyReviewIndexes() {
    // Keep local selections but do not adopt an old frozen card as a mark for
    // the corrected source. Existing server marks remain revision-bound.
    return [...studyAnkiSelections].filter(position => !durableStudySession?.edited_question_snapshots?.[String(position)]);
}
function offerLegacyReviewMarks() {
    // Adoption is explicit and never removes the local recovery record on failure.
    const existing = document.getElementById('adoptLegacyMarks');
    const available = editableLegacyReviewIndexes();
    if (!available.length || legacyReviewMarksAdopted) { existing?.remove(); return; }
    if (existing) return;
    const button=document.createElement('button'); button.id='adoptLegacyMarks'; button.type='button';
    button.textContent='Save previous browser marks to DLMS';
    button.onclick=()=>saveReviewMarkIndexes(editableLegacyReviewIndexes(),true,button);
    document.getElementById('questionTools')?.append(button);
}
async function desktopReviewCall(path, envelope) {
    const response=await studyFetch('/_desktop/request/'+path,{method:'POST',headers:{'Content-Type':'application/json',
        'X-DLMS-Recovery-Client':'1'},body:JSON.stringify(envelope),cache:'no-store'});
    const value=await response.json().catch(()=>({}));
    if(!response.ok) throw new Error(value.error||'Review outcome is uncertain; original evidence was retained.');
    return value;
}

function offerObsoleteReviewResolution(envelope) {
    if (document.getElementById('resolveObsoleteReviewMark')) return;
    const button=document.createElement('button'); button.type='button'; button.id='resolveObsoleteReviewMark';
    button.textContent='Archive the unsaved obsolete mark';
    button.onclick=async()=>{
        button.disabled=true;
        try {
            await desktopReviewCall('resolve-stale-review-mark',envelope);
            localStorage.removeItem(reviewMarkPendingKey);
            reviewMarkPending=null;
            button.remove();
            invalidateReviewMarkContext();
            reviewMarkStatus('The obsolete mark was not saved; its recovery evidence was kept. Select the current question to mark it.');
            await loadReviewMarks();
            updateStudyAnkiButton();
        } catch(problem) {
            reviewMarkStatus(problem.message+' The original evidence was retained.');
            button.disabled=false;
        }
    };
    document.getElementById('questionTools')?.append(button);
}

async function saveReviewMarkIndexes(indexes, marked, adoptedButton=null) {
    if (!indexes.length || reviewMarkSaving) return;
    reviewMarkSaving=true;
    const button=document.getElementById('studyAnkiBtn'); if (button) button.disabled=true;
    let reviewCommitted=false;
    try {
        if (!reviewMarkContext) await loadReviewMarks();
        if (!reviewMarkContext) throw new Error(reviewMarkMissingSource);
        if (!reviewMarkPending) reviewMarkPending={action:'mark',request_id:createLearningSessionId(),quiz_id:Number(window.QUIZ_ID),fingerprint:reviewMarkContext.fingerprint || quizContentFingerprint,
            generation:reviewMarkContext.generation,revision:reviewMarkContext.revision,assessment_revision:reviewMarkContext.assessment_revision,indexes,marked,legacy:Boolean(adoptedButton),
            ...(reviewMarkContext.studyContinuation ? {studyContinuation:reviewMarkContext.studyContinuation} : {})};
        localStorage.setItem(reviewMarkPendingKey,JSON.stringify(desktopReviewIdentity ?
            {context:desktopReviewIdentity,payload:reviewMarkPending} : reviewMarkPending));
        if (desktopReviewIdentity) {
            const envelope={kind:'review_save',payload:reviewMarkPending,context:desktopReviewIdentity};
            const current=await desktopReviewCall('status',envelope);
            if(current.state==='rejected') {
                // The native archive may have completed before its reply was
                // lost. Verify the exact already-cleared receipt; never treat
                // an unrelated rejected state as a successful mark.
                const resolution=await desktopReviewCall('resolve-stale-review-mark',envelope);
                if(resolution.ok!==true || resolution.already_cleared!==true)
                    throw new Error('The earlier mark archive was not confirmed.');
                localStorage.removeItem(reviewMarkPendingKey);
                reviewMarkPending=null;
                document.getElementById('resolveObsoleteReviewMark')?.remove();
                invalidateReviewMarkContext();
                reviewMarkStatus('The obsolete mark was not saved. Its earlier recovery archive was verified. Select the current question to mark it.');
                await loadReviewMarks();
                return;
            }
            if(current.state==='stale' && current.no_write===true) {
                if(current.retained===true) {
                    offerObsoleteReviewResolution(envelope);
                    reviewMarkStatus('The obsolete mark was not saved. Archive its retained recovery evidence before marking again.');
                } else {
                    localStorage.removeItem(reviewMarkPendingKey);
                    reviewMarkPending=null;
                    invalidateReviewMarkContext();
                    reviewMarkStatus('The quiz or marks changed; no mark was saved. Reload or resume and mark the current question.');
                }
                return;
            }
            if(current.state==='absent'||current.state==='retryable') await desktopReviewCall('action',envelope);
            else if(current.state!=='committed') throw new Error(`Original mark request is ${current.state}. Check saved marks before retrying.`);
            reviewCommitted=true;
            await desktopReviewCall('ack',envelope);
        } else await studyRequest('/api/review-marks/save',reviewMarkPending);
        localStorage.removeItem(reviewMarkPendingKey);
        reviewMarkPending=null;
        await loadReviewMarks();
        if (adoptedButton) { legacyReviewMarksAdopted=true; adoptedButton.remove(); }
        reviewMarkStatus('Review marks saved in DLMS. Marked questions offers Anki export and focused practice.');
    } catch (error) {
        reviewMarkStatus(reviewCommitted ?
            `Review mark saved, but recovery cleanup failed: ${error.message} Keep the original request for verification.` :
            error.message+' The original request and selection were retained; check saved marks before retrying.');
        if (!desktopReviewIdentity && [400,409].includes(error.status) && !document.getElementById('refreshRejectedMark')) {
            const reset=document.createElement('button'); reset.type='button'; reset.id='refreshRejectedMark';
            reset.textContent='Keep old browser request and reload current marks';
            reset.onclick=async()=>{
                // Retain the rejected transfer as well as the original recovery record.
                // A rejected source/version is never adopted into the new question set.
                if (reviewMarkPending) localStorage.setItem(`dlms.reviewMarkRejected.${reviewMarkPending.request_id}`,JSON.stringify(reviewMarkPending));
                localStorage.removeItem(reviewMarkPendingKey); reviewMarkPending=null; reviewMarkContext=null;
                try { await loadReviewMarks(); reset.remove(); updateStudyAnkiButton(); reviewMarkStatus('Current marks reloaded. The rejected browser request is retained separately and has not been transferred.'); }
                catch (problem) { reviewMarkStatus(problem.message); }
            };
            document.getElementById('questionTools')?.append(reset);
        }
    }
    finally { reviewMarkSaving=false; if (button) button.disabled=false; updateStudyAnkiButton(); updateStudyQuestionEditControl(); }
}
async function toggleCurrentQuestionForAnki() {
    if (examMode || frozenStudyQuestion() || reviewMarkSaving) return;
    const position=index, session=learningSessionId, contextVersion=reviewMarkContextVersion;
    try {
        if (!reviewMarkContext) await loadReviewMarks();
        // Do not report or save an old selection after the learner moved
        // or the current Study/source context was replaced during verification.
        if (position!==index || session!==learningSessionId || contextVersion!==reviewMarkContextVersion
            || examMode || frozenStudyQuestion() || reviewMarkSaving) return;
        if (!reviewMarkContext) {
            reviewMarkStatus(reviewMarkMissingSource);
            return;
        }
        await saveReviewMarkIndexes([position],!reviewMarkContext.indexes.includes(position));
    } catch(error) { reviewMarkStatus(error.message); }
}
function updateStudyAnkiButton() {
    const btn=document.getElementById('studyAnkiBtn'); if (!btn) return;
    btn.style.display=(examMode || frozenStudyQuestion())?'none':'inline-block';
    const marked=reviewMarkContext?.indexes.includes(index) || false;
    btn.textContent=reviewMarkPending ? (reviewMarkPending.indexes.length===1 ? `Retry mark for question ${reviewMarkPending.indexes[0]+1}` : `Retry saving ${reviewMarkPending.indexes.length} marks`) : marked?'✓ Marked for review':'☆ Mark for review';
    if (reviewMarkPending) btn.removeAttribute('aria-pressed'); else btn.setAttribute('aria-pressed',String(marked));
    if (!examMode && quizContentFingerprint && !reviewMarkLoad) {
        reviewMarkLoad=loadReviewMarks().then(()=>updateStudyAnkiButton()).catch(error=>reviewMarkStatus(error.message));
    }
    if (!examMode) offerLegacyReviewMarks();
}
function updateStudyAnkiExportButton() {
    const btn=document.getElementById('studyAnkiExportBtn'); if (!btn) return;
    btn.style.display=examMode?'none':'inline-block'; btn.textContent='Marked questions';
}
function exportStudyAnkiSelections() {
    if (!examMode) window.location.href=`/marked-questions?quiz=${encodeURIComponent(window.QUIZ_ID)}`;
}

/* =====================================================
   PROGRESS BAR
===================================================== */
function updateProgressBar() {
    const bar = document.getElementById("progressBarInner");
    if (!bar || !quiz.length) return;

    const pct = ((index + 1) / quiz.length) * 100;
    bar.style.width = pct + "%";
}

function cloneRecoveryValue(value) {
    return JSON.parse(JSON.stringify(value));
}

function checkpointQuizRecovery() {
    if (quizRecoveryController?.ownsState) quizRecoveryController.checkpoint();
}

function recoverySelectedForQuestion(questionIndex) {
    const question = quiz[questionIndex];
    const answer = userAnswers[`q${questionIndex}`];
    if (question.type === "hotspot") {
        return answer && typeof answer === "object" && !Array.isArray(answer)
            ? {x: Number(answer.x), y: Number(answer.y)} : null;
    }
    if (question.type === "matching") {
        return answer && typeof answer === "object" && !Array.isArray(answer)
            ? cloneRecoveryValue(answer) : {};
    }
    return Array.isArray(answer) ? answer.slice() : [];
}

function studyAnswerIsComplete(question, selected, matchingVariant = null) {
    if (!question) return false;
    if (question.type === "hotspot") {
        return Boolean(
            selected
            && typeof selected === "object"
            && !Array.isArray(selected)
            && Number.isFinite(Number(selected.x))
            && Number.isFinite(Number(selected.y))
        );
    }
    if (question.type === "matching") {
        if (!selected || typeof selected !== "object" || Array.isArray(selected)) return false;
        const expectedCount = Array.isArray(matchingVariant?.sourcePairIndexes)
            ? matchingVariant.sourcePairIndexes.length
            : Array.isArray(question.pairs) ? question.pairs.length : 0;
        return expectedCount >= 2
            && Array.from({length: expectedCount}, (_, pairIndex) => String(pairIndex))
                .every(pairIndex => Object.hasOwn(selected, pairIndex));
    }
    if (!Array.isArray(selected)) return false;
    const correctCount = Array.isArray(question.correct) ? question.correct.length : 0;
    return correctCount > 1 ? selected.length === correctCount : selected.length === 1;
}

function studyRecoveryRecordIsComplete(record, questions = rawQuiz) {
    if (
        record?.session?.mode !== "Study"
        || record.session.phase !== "active"
        || record.pendingAttempt !== null
        || !Array.isArray(record.unacknowledgedStudyEvents)
        || record.unacknowledgedStudyEvents.length !== 0
        || !Array.isArray(questions)
        || questions.length === 0
    ) return false;
    return questions.every((question, questionIndex) => {
        const answer = record.answers?.[String(questionIndex)];
        return answer && studyAnswerIsComplete(
            question,
            answer.selected,
            record.matchingVariants?.[String(questionIndex)] || null,
        );
    });
}

function generatedPracticeStudyAnswers() {
    return quiz.map((question, questionIndex) => {
        let selected = userAnswers[`q${questionIndex}`];
        if (question.type === "hotspot") {
            selected = selected ? {x: Number(selected.x), y: Number(selected.y)} : null;
        } else if (question.type === "matching") {
            selected = selected && typeof selected === "object" ? {...selected} : {};
        } else {
            selected = Array.isArray(selected)
                ? choiceLabelsForIndexes(question, selected) : [];
        }
        return {ordinal: questionIndex + 1, selected};
    });
}

async function requestGeneratedPracticeCompletion(mode, reference) {
    // This follow-up is an ordinary Flask write even for a protected Local
    // save. Only an explicit pre-handler CSRF rejection permits one exact retry.
    const response = await studyFetch("/api/generated-practice/complete", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
            quizId: window.QUIZ_ID,
            answerEncoding: CHOICE_ANSWER_ENCODING,
            mode,
            reference,
            questionCount: quiz.length,
            fingerprint: quizContentFingerprint,
            answers: mode === "Study" ? generatedPracticeStudyAnswers() : undefined,
        }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok !== true) {
        throw new Error(data.error || "Review completion could not be saved.");
    }
    generatedPracticeStatus = {is_transient: Boolean(data.applicable), completed: Boolean(data.applicable)};
    return data;
}

function completeStudyRecoveryIfReady() {
    // Only an acknowledged explicit Finish Review clears a Study resume point.
    return false;
}

async function finishGeneratedPracticeReview() {
    if (
        examMode
        || studyQuestionEditorOpening
        || !quiz.length
        || index !== quiz.length - 1
        || studyCompletionInProgress
    ) return false;
    studyCompletionFailed = false;
    studyCompletionMessage = "";
    studyCompletionInProgress = true;
    updateNavButtons();
    updateStudyLearningEventStatus();
    try {
        // Study answers can save concurrently. Wait for every request already
        // started before asking the server to verify the completed session.
        while (true) {
            const saving = Array.from(studyLearningEventSaves.values())
                .filter(record => record.state === "saving");
            if (!saving.length) break;
            await Promise.all(saving.map(record => record.savePromise));
        }
        if (studyLearningEventSaves.size !== 0) {
            studyCompletionMessage = "Retry the failed Study save, then select Finish Review.";
            return false;
        }
        const incompleteIndex = quiz.findIndex((question, questionIndex) => !studyAnswerIsComplete(
            question,
            userAnswers[`q${questionIndex}`],
            question.type === "matching" ? question._matching_variant : null,
        ));
        if (incompleteIndex !== -1) {
            studyCompletionMessage = `Question ${incompleteIndex + 1} needs a complete answer before you can finish this review.`;
            return false;
        }
        const revision = studyCompletionRevision;
        const sessionId = learningSessionId;
        await durableStudyReady;
        const completion = await studyRequest("/api/study/finish", {...studyCredentials(), sequence: studyLearningEventSequence});
        durableStudySession = completion.session;
        // If the status read failed, let the server verify whether this is generated practice.
        if (generatedPracticeStatus?.is_transient !== false) await requestGeneratedPracticeCompletion("Study", sessionId);
        if (
            revision !== studyCompletionRevision
            || studyLearningEventSaves.size !== 0
            || sessionId !== learningSessionId
        ) {
            studyCompletionMessage = "Answers changed while finishing. Select Finish Review again after they save.";
            checkpointQuizRecovery();
            return false;
        }
        if (quizRecoveryController?.ownsState && quizRecoveryController.complete() === false) {
            studyCompletionFailed = true;
            studyCompletionMessage = "Review saved, but this browser could not clear its resume point. Select Finish Review to retry.";
            return false;
        }
        missedPracticeCredentials = null;
        const navigationMessage = "You can return to Dashboard or Quiz Library.";
        studyCompletionMessage = "Review completed. " + navigationMessage;
        if (completion.missed_practice_available === true) {
            // Capability is not a miss count. Only the saved Finish response
            // can prove zero; client answers may conceal earlier incorrect tries.
            const recorded = completion.recorded_incorrect_responses;
            const confirmed = completion.session?.id === sessionId
                && typeof completion.session.completed_at === "string"
                && completion.session.completed_at.length > 0
                && Number.isSafeInteger(recorded) && recorded >= 0;
            if (confirmed && recorded === 0) {
                studyCompletionMessage = "Review completed. No missed questions to practice. " + navigationMessage;
            } else {
                const {answerEncoding, ...credentials} = studyCredentials();
                missedPracticeCredentials = credentials;
                // Older servers can still verify misses when the learner asks.
                if (!confirmed) studyCompletionMessage = "Review completed. Missed-question count could not be confirmed. "
                    + "You can check for practice below or return to Dashboard or Quiz Library.";
            }
        }
        return true;
    } catch (error) {
        studyCompletionFailed = true;
        studyCompletionMessage = `Finish Review was not confirmed. ${error.message || "Select Finish Review to retry without leaving this page."}`;
        console.warn("Generated Practice completion save failed:", error);
        checkpointQuizRecovery();
        return false;
    } finally {
        studyCompletionInProgress = false;
        updateStudyLearningEventStatus();
        updateNavButtons();
    }
}

function captureQuizRecoveryState() {
    const answers = {};
    Object.keys(userAnswers).forEach(key => {
        const questionIndex = Number(key.replace(/^q/, ""));
        const question = quiz[questionIndex];
        if (!question || !Number.isInteger(questionIndex)) return;
        answers[String(questionIndex)] = {
            type: ["hotspot", "matching"].includes(question.type) ? question.type : "choice",
            selected: cloneRecoveryValue(userAnswers[key]),
        };
    });
    const matchingVariants = {};
    quiz.forEach((question, questionIndex) => {
        if (question.type !== "matching") return;
        matchingVariants[String(questionIndex)] = {
            sourcePairIndexes: question._matching_variant.sourcePairIndexes.slice(),
            direction: question._matching_variant.direction,
            optionOrder: matchingOptionOrders[`q${questionIndex}`]?.slice() || null,
        };
    });
    return {
        recoverySessionId,
        mode: examMode ? "Exam" : "Study",
        phase: pendingExamAttempt ? "submitting" : "active",
        view: {
            questionIndex: index,
            answerEncoding: CHOICE_ANSWER_ENCODING,
            ankiQuestionIndexes: Array.from(studyAnkiSelections).sort((a, b) => a - b),
            matchingInteractionMode,
        },
        answers,
        matchingVariants,
        timer: examMode ? {
            remainingSeconds: Math.max(0, Math.floor(timeRemaining)),
            paused,
            startedAt: examStartTime,
            ...(activeExamWorkspaceGeneration ? {workspaceGeneration: activeExamWorkspaceGeneration} : {}),
        } : null,
        learningSessionId,
        unacknowledgedStudyEvents: Array.from(studyLearningEventSaves.values()).map(record => ({
            eventId: record.eventId,
            questionKey: record.questionKey,
            payload: cloneRecoveryValue(record.payload),
            state: record.state === "failed" ? "failed" : "saving",
        })),
        pendingAttempt: pendingExamAttempt?.recovery || null,
    };
}

function showActiveQuizUI() {
    const questionTools = document.getElementById("questionTools");
    if (questionTools) questionTools.style.display = examMode ? "none" : "block";
    const studyAiBtn = document.getElementById("studyAiBtn");
    if (studyAiBtn) studyAiBtn.style.display = examMode ? "none" : "inline-block";
    const studyCopyBtn = document.getElementById("studyCopyBtn");
    if (studyCopyBtn) studyCopyBtn.style.display = examMode ? "none" : "inline-block";
    const studyAnkiBtn = document.getElementById("studyAnkiBtn");
    if (studyAnkiBtn) studyAnkiBtn.style.display = examMode ? "none" : "inline-block";
    const submitBtn = document.querySelector("button[onclick='submitQuiz()']");
    if (submitBtn) submitBtn.style.display = examMode ? "inline-block" : "none";
    const modeSelect = document.getElementById("modeSelect");
    const quizDiv = document.getElementById("quiz");
    const resultDiv = document.getElementById("result");
    const timerDiv = document.getElementById("timer");
    if (modeSelect) modeSelect.classList.add("hidden");
    if (quizDiv) quizDiv.classList.remove("hidden");
    if (resultDiv) {
        resultDiv.classList.add("hidden");
        resultDiv.style.display = "none";
    }
    if (timerDiv) timerDiv.classList.toggle("hidden", !examMode);
    updatePauseButtonUI();
    updateTimerLabelUI();
    updateStudyModeBadge();
}

function canRestoreChoiceRecovery(record) {
    if (requiresActualChoiceLabels() && (record.view.answerEncoding !== CHOICE_ANSWER_ENCODING
        || record.unacknowledgedStudyEvents.some(event => event.payload.answerEncoding !== CHOICE_ANSWER_ENCODING))) {
        showQuizRecoveryNotice("This older recovery record cannot safely encode this quiz's choice labels. Keep it for review; it was not replayed or deleted. Use the current page for new work.");
        return false;
    }
    return true;
}

async function restoreQuizRecoveryState(record) {
    if (!canRestoreChoiceRecovery(record)) return false;
    try { await checkQuizReadiness(); } catch (error) { showQuizRecoveryNotice(error.message); return false; }
    stopExamTimer();
    quiz = prepareQuizForAttempt(record.matchingVariants);
    index = record.view.questionIndex;
    examMode = record.session.mode === "Exam";
    userAnswers = {};
    Object.entries(record.answers).forEach(([questionIndex, answer]) => {
        userAnswers[`q${questionIndex}`] = cloneRecoveryValue(answer.selected);
    });
    matchingOptionOrders = {};
    Object.entries(record.matchingVariants).forEach(([questionIndex, variant]) => {
        if (variant.optionOrder) matchingOptionOrders[`q${questionIndex}`] = variant.optionOrder.slice();
    });
    matchingInteractionMode = record.view.matchingInteractionMode;
    matchingPendingRightIndex = null;
    studyAnkiSelections = new Set(record.view.ankiQuestionIndexes);
    recoverySessionId = record.session.id;
    learningSessionId = record.learningSessionId;
    studyLearningEventSequence = 0;
    studyLearningEventSaves.clear();
    studyCompletionInProgress = false;
    studyCompletionFailed = false;
    studyCompletionMessage = "";
    studyCompletionRevision = 0;
    record.unacknowledgedStudyEvents.forEach(saved => {
        studyLearningEventSaves.set(saved.eventId, {
            eventId: saved.eventId,
            questionKey: saved.questionKey,
            payload: cloneRecoveryValue(saved.payload),
            state: "failed",
            retrying: false,
        });
    });
    updateStudyLearningEventStatus();
    pendingExamAttempt = null;
    if (examMode) {
        timeRemaining = record.timer.remainingSeconds;
        // A legacy pending submission can still carry a stale pause flag.
        paused = record.session.phase === "active" && record.timer.paused;
        examStartTime = record.timer.startedAt;
        activeExamWorkspaceGeneration = record.timer.workspaceGeneration || null;
    } else {
        paused = false;
        examStartTime = null;
    }
    if (!examMode && durableStudySupported) {
        durableStudyReady = claimDurableStudy(true);
        try {
            await durableStudyReady;
            // A lost acknowledgement may be safely retried. A queue conflicting
            // with another tab must remain visible instead of overwriting facts.
            await retryStudyLearningEventSaves();
            if (studyLearningEventSaves.size) throw new Error(studyCompletionMessage || "Some Study saves still need retrying. Resume again to retry, or use Start Over to discard this browser queue; saved history is retained.");
            durableStudyReady = claimDurableStudy(false);
            const current = await durableStudyReady;
            applyStudyEditSnapshots(current);
            userAnswers = {};
            Object.entries(current.answers).forEach(([i, answer]) => {
                userAnswers[`q${i}`] = answer.type === "choice" ? choiceIndexesForLabels(quiz[Number(i)], answer.selected) : answer.selected;
            });
            // A failed position write must not undo the latest recovered answer's
            // navigation. Preserve server precedence if another browser saved
            // newer responses than this queue (or this queue was empty).
            const recoveredLatest = record.unacknowledgedStudyEvents.some(
                saved => saved.payload.sequence === current.sequence,
            );
            index = recoveredLatest ? record.view.questionIndex : current.position;
            if (recoveredLatest) saveDurableStudyPosition();
        } catch (error) {
            studyCompletionMessage = error.message;
            updateStudyLearningEventStatus();
            showQuizRecoveryNotice(error.message);
            return false;
        }
    }
    showActiveQuizUI();
    renderQuestion();
    updateExamPauseUI();
    if (!examMode) queueMicrotask(() => completeStudyRecoveryIfReady());
    if (record.session.phase === "submitting") {
        stopExamTimer();
    } else if (examMode) {
        startExamTimer();
    }
}

/* =====================================================
   START QUIZ (Study or Exam)
===================================================== */
async function startQuiz(isExam) {
    if (desktopStudyEditBlocked || desktopStudyEditSubmitted) return;
    missedPracticeCredentials = null;
    if (studyQuestionEditedOnPage) {
        showQuizRecoveryNotice("Reload the quiz to start another Study or Exam with the corrected questions.");
        return;
    }
    if (paused || !quiz.length) return;
    if (isExam && !quizContentFingerprint) {
        showQuizRecoveryNotice("DLMS could not verify this quiz. Reload the page before starting an Exam.");
        return;
    }
    if (isExam && durableStudySupported && !pageExamWorkspaceGeneration) {
        showQuizRecoveryNotice("The Exam workspace could not be verified. Reload before starting an Exam.");
        return;
    }
    if (quizRecoveryReady && quizRecoveryController.showModeStartConflict()) return;
    // Loading verifies readiness before enabling mode controls. Durable claims
    // and every save independently recheck the current server assessment.
    setQuizModeButtonsEnabled(false);
    examMode = isExam;
    activeExamWorkspaceGeneration = isExam ? pageExamWorkspaceGeneration : null;
    quiz = prepareQuizForAttempt();
    index = 0;
    userAnswers = {};
    matchingOptionOrders = {};
    matchingPendingRightIndex = null;
    studyAnkiSelections.clear();
    recoverySessionId = createLearningSessionId();
    learningSessionId = createLearningSessionId();
    studyLearningEventSequence = 0;
    studyLearningEventSaves.clear();
    studyCompletionInProgress = false;
    studyCompletionFailed = false;
    studyCompletionMessage = "";
    studyCompletionRevision = 0;
    pendingGeneratedPracticeCompletion = null;
    updateStudyLearningEventStatus();

    durableStudySession = null;
    if (!examMode && durableStudySupported) {
        try {
            if (!durableStudyGeneration) throw new Error("Saved Study service is unavailable. Reload before starting Study.");
            // If another tab's checkpoint appears while awaiting this claim,
            // do not let this tab's new Study claim race a Resume in this tab.
            studyModeStartPending = true;
            durableStudyReady = claimDurableStudy();
            await durableStudyReady;
        } catch (error) { showQuizRecoveryNotice(error.message); setQuizModeButtonsEnabled(true); return; }
        finally { studyModeStartPending = false; }
    }
    paused = false;
    if (examMode) timeRemaining = examDurationMinutes * 60;
    examStartTime = new Date().toISOString();
    // Study's server claim can await. Reread before taking the only browser slot
    // so a newer checkpoint wins; a quota failure still permits warned practice.
    const recoveryClaimed = !quizRecoveryReady || quizRecoveryController.claimNew({preserveExisting: true});
    if (!recoveryClaimed && quizRecoveryController.showModeStartConflict()) {
        setQuizModeButtonsEnabled(true);
        return;
    }
    console.log("START QUIZ. examMode =", examMode);
    const timerDiv = document.getElementById("timer");
    showActiveQuizUI();
    if (!recoveryClaimed) showQuizRecoveryNotice("Quiz recovery is unavailable in this browser. The quiz will continue normally.");
    if (!examMode && !durableStudySupported) showQuizRecoveryNotice("Untracked practice: this older preview has no registered quiz identity. Study evidence and verified completion cannot be saved. Open a registered quiz from Quiz Library to save a review.");

    updateExamPauseUI();

    // In Study mode: no timer
    if (!examMode) {
        if (timerDiv) timerDiv.classList.add("hidden");
        stopExamTimer();
    } else {
        // Exam mode: show timer + start the quiz-specific countdown.
        // Older quizzes without a configured duration safely default to 90 minutes.
        if (timerDiv) timerDiv.classList.remove("hidden");
        startExamTimer();
    }
    renderQuestion();
    // Matching generates the order when first rendered; preserve it as before.
    if (quiz[0]?.type === "matching") checkpointQuizRecovery();
}


/* =====================================================
   EXAM TIMER + PAUSE / RESUME
===================================================== */
function startExamTimer() {
    console.log("TIMER START");
    const display = document.getElementById("timeDisplay");

    if (display) {
        const minutes = Math.floor(timeRemaining / 60);
        const seconds = timeRemaining % 60;
        display.innerText = `${minutes}:${seconds.toString().padStart(2, "0")}`;
    }

    if (examTimer) {
        clearInterval(examTimer);
        examTimer = null;
    }

    examTimer = setInterval(() => {
        if (paused) return;

        timeRemaining--;
        if (timeRemaining % 5 === 0) checkpointQuizRecovery();

        const m = Math.floor(timeRemaining / 60);
        const s = timeRemaining % 60;

        if (display) {
            display.innerText = `${m}:${s.toString().padStart(2, "0")}`;
        }

        if (timeRemaining <= 0) {
            clearInterval(examTimer);
            examTimer = null;
            submitQuiz(true);

        }
    }, 1000);
}

function updateExamPauseUI() {
    const overlay = document.getElementById("pauseOverlay");
    const wrapper = document.getElementById("quizWrapper");
    // Old saved quiz pages have the same pause overlay but no dialog
    // semantics. Add its name/description in place, without changing the file.
    if (overlay) {
        const title = overlay.querySelector(".pause-overlay-content h2");
        const description = overlay.querySelector(".pause-overlay-content p");
        overlay.setAttribute("role", "dialog");
        if (paused) overlay.setAttribute("aria-modal", "true");
        else overlay.removeAttribute("aria-modal");
        if (title) {
            title.id ||= "pauseOverlayTitle";
            overlay.setAttribute("aria-labelledby", title.id);
        }
        if (description) {
            description.id ||= "pauseOverlayDescription";
            overlay.setAttribute("aria-describedby", description.id);
        }
        overlay.inert = !paused;
        overlay.setAttribute("aria-hidden", String(!paused));
    }
    if (wrapper) wrapper.inert = paused;
    // The existing skip link sits outside the blurred wrapper.
    const skip = document.querySelector('.dlms-skip-link');
    if (skip) skip.inert = paused;
    document.body.classList.toggle("blurred", paused);
    overlay?.classList.toggle("show", paused);
    if (paused) overlay?.querySelector("button")?.focus();
}

// Resume is deliberately explicit: Escape must not silently restart a timed
// Exam. This single-button modal also keeps Tab and Shift+Tab on Resume.
document.addEventListener("keydown", event => {
    if (!examMode || !paused || event.altKey || event.ctrlKey || event.metaKey || !["Tab", "Escape"].includes(event.key)) return;
    const resume = document.querySelector("#pauseOverlay.show button");
    if (!resume) return;
    event.preventDefault();
    resume.focus();
});

function pauseExam() {
    if (!examMode || paused) return;
    paused = true;
    updateExamPauseUI();
    checkpointQuizRecovery();
}

function resumeExam() {
    if (!examMode || !paused) return;
    paused = false;
    updateExamPauseUI();
    document.getElementById("pauseBtn")?.focus();
    checkpointQuizRecovery();
}

function stopExamTimer() {
    if (examTimer) {
        clearInterval(examTimer);
        examTimer = null;
    }
}

function renderExamResult(pending, state) {
    const quizDiv = document.getElementById("quiz");
    const resultDiv = document.getElementById("result");
    if (quizDiv) quizDiv.classList.add("hidden");
    if (!resultDiv) return;

    const saved = state === "saved";
    const saving = state === "saving";
    const uncertainExisting = state === "uncertain-existing";
    const uncertainValidation = state === "uncertain-validation";
    const needsHistoryCheck = uncertainExisting || uncertainValidation || pending.workspaceChanged;
    const reviewAttempt = encodeURIComponent(String(pending.attemptId));
    const persistenceStatus = saved
        ? `<p role="status">Your attempt was saved successfully.</p>${pending.cleanupPending ? '<p role="alert">Desktop recovery-record cleanup is pending and will retry on restart.</p>' : ''}`
        : saving
            ? `<p role="status">Saving your attempt…</p>`
            : pending.workspaceChanged
                ? `<p role="alert">This workspace was restored or cleared. This pending Exam was not saved, and retrying cannot add it. Check History for saved results, then reopen the quiz. If the page offers the earlier pending work, select Start Over and confirm before starting a new Exam.</p>`
            : pending.sourceChanged
                ? `<p role="alert">The quiz changed or could not be verified. This attempt was not saved. Keep this tab open and retry after restoring the original quiz. Your answers are still pending here.</p>`
            : uncertainExisting
                ? `<p role="alert">This Exam attempt may already have been saved. Check History for this attempt before taking another action. Keep the pending recovery record until you confirm the result.</p>`
            : uncertainValidation
                ? `<p role="alert">This Exam attempt was not confirmed as retained or saved. Its current source or request content could not be verified. Check History for this attempt before trying again; keep the pending recovery evidence.</p>`
            : pending.retained
                ? `<p role="alert">Your attempt is retained for Desktop recovery, but its save to History is not yet confirmed. Retry or reopen this profile.</p>`
                : `<p role="alert">Your score was calculated, but this attempt was not confirmed as retained or saved. Retry before leaving this page.</p>`;
    const persistenceAction = saved
        ? `<button onclick="location.href='/history?attempt=${reviewAttempt}'">
                <svg class="dlms-icon dlms-inline-icon" aria-hidden="true" focusable="false"><use href="/static/icons.svg#review"></use></svg> Review This Attempt
            </button>`
        : saving
            ? `<button disabled aria-disabled="true">Saving Attempt…</button>`
            : needsHistoryCheck
                ? `<button onclick="location.href='/history?attempt=${reviewAttempt}'">Check This Attempt in History</button>`
            : `<button onclick="retryExamAttemptSave()">Retry Saving Attempt</button>`;
    const completionNotice = saved && pendingGeneratedPracticeCompletion
        ? `<p role="alert">The Exam attempt was saved, but Generated Practice completion was not recorded.</p>
           <button type="button" onclick="retryGeneratedPracticeCompletion()">Retry Review Completion</button>`
        : "";

    resultDiv.classList.remove("hidden");
    resultDiv.style.display = "block";
    resultDiv.innerHTML = `
        <h2>Exam Results</h2>
        <p><b>Score:</b> ${pending.score} / ${pending.total} (${pending.percent}%)</p>
        ${persistenceStatus}
        ${persistenceAction}
        ${completionNotice}

        <button onclick="location.href='/history'">
            <svg class="dlms-icon dlms-inline-icon" aria-hidden="true" focusable="false"><use href="/static/icons.svg#history"></use></svg> View Full History
        </button>

        ${saved ? `<button onclick="location.reload()">
            <svg class="dlms-icon dlms-inline-icon" aria-hidden="true" focusable="false"><use href="/static/icons.svg#refresh"></use></svg> Retake Exam
        </button>` : ''}

        <button onclick="location.href='/'">
            <svg class="dlms-icon dlms-inline-icon" aria-hidden="true" focusable="false"><use href="/static/icons.svg#home"></use></svg> Return to Dashboard
        </button>
    `;
}

async function savePendingExamAttempt() {
    const pending = pendingExamAttempt;
    if (!pending || examAttemptSaveInProgress) return;

    examAttemptSaveInProgress = true;
    let settleExamSave;
    examAttemptSettlePromise = new Promise(resolve => { settleExamSave = resolve; });
    checkpointQuizRecovery();
    renderExamResult(pending, "saving");
    try {
        const response = await persistDesktopOrWebAction("exam", pending.payload,
            "/record_attempt", studyFetch); // Native Local still uses its own managed action journal.
        const data = await response.json().catch(() => ({}));
        pending.retained = data.retained === true;
        pending.sourceChanged = data.code === "exam_source_changed";
        pending.workspaceChanged = data.code === "exam_workspace_changed";
        pending.uncertainExisting = data.code === "exam_existing_unverifiable";
        pending.uncertainValidation = data.code === "exam_validation_unconfirmed";
        if (
            !response.ok ||
            data.ok !== true ||
            String(data.attempt_id || "") !== String(pending.attemptId)
        ) {
            throw new Error(data.error || `Attempt save failed (HTTP ${response.status})`);
        }

        try {
            saveHistory(
                pending.percent,
                pending.score,
                pending.total,
                pending.missed,
                pending.attemptId
            );
        } catch (historyError) {
            console.warn("Local history mirror could not be updated:", historyError);
        }
        pendingExamAttempt = null;
        quizRecoveryController?.complete();
        pending.cleanupPending = data.cleanup_pending === true;
        renderExamResult(pending, "saved");
        if (generatedPracticeStatus?.is_transient !== false) {
            try {
                await requestGeneratedPracticeCompletion("Exam", pending.attemptId);
            } catch (completionError) {
                pendingGeneratedPracticeCompletion = {
                    mode: "Exam", reference: pending.attemptId, pending,
                };
                renderExamResult(pending, "saved");
                console.warn("Generated Practice completion save failed:", completionError);
            }
        }
        console.log("RESULT UI RENDERED. Attempt ID:", pending.attemptId);
    } catch (error) {
        console.error("Attempt persistence failed:", error);
        renderExamResult(pending, pending.uncertainExisting ? "uncertain-existing" : pending.uncertainValidation ? "uncertain-validation" : "failed");
        checkpointQuizRecovery();
    } finally {
        examAttemptSaveInProgress = false;
        settleExamSave();
        examAttemptSettlePromise = null;
    }
}

async function dlmsDesktopBeforeClose() {
    desktopClosing = true;
    stopExamTimer();
    const inFlight = [...studyLearningEventSaves.values()].map(record => record.savePromise).filter(Boolean);
    if (examAttemptSettlePromise) inFlight.push(examAttemptSettlePromise);
    if (desktopStudyEditInFlight) inFlight.push(desktopStudyEditInFlight);
    await Promise.allSettled(inFlight);
    checkpointQuizRecovery();
    return {settled: true, pendingStudy: studyLearningEventSaves.size, pendingExam: !!pendingExamAttempt};
}

async function retryGeneratedPracticeCompletion() {
    const pending = pendingGeneratedPracticeCompletion;
    if (!pending) return;
    try {
        await requestGeneratedPracticeCompletion(pending.mode, pending.reference);
        pendingGeneratedPracticeCompletion = null;
        renderExamResult(pending.pending, "saved");
    } catch (error) {
        console.warn("Generated Practice completion retry failed:", error);
    }
}

function retryExamAttemptSave() {
    void savePendingExamAttempt();
}

/* =====================================================
   SUBMIT — EXAM ONLY
===================================================== */
/* =====================================================
   SUBMIT — EXAM ONLY
===================================================== */
async function submitQuiz(force = false, recoveredAttempt = null) {

    // Do nothing in Study Mode
    if (!examMode) {
        console.log("submitQuiz called but examMode = false; ignoring.");
        return;
    }

    if (paused || pendingExamAttempt || examAttemptSaveInProgress) {
        return;
    }

    // Manual submit confirmation
    if (!force) {
        const ok = confirm("Are you sure you want to submit your exam?");
        if (!ok) {
            console.log("User cancelled exam submission.");
            return;
        }
    }


    console.log("SUBMIT EXAM");

    if (!quiz || !Array.isArray(quiz) || quiz.length === 0) {
        console.error("Quiz is empty or not loaded.");
        alert("Quiz failed to load.");
        return;
    }

    let correct = 0;
    let missed = [];
    let answerDetails = [];

    console.log("QUESTIONS:", quiz.length);

    try {
        for (let i = 0; i < quiz.length; i++) {
            const q = quiz[i];

            if (!q) continue;

            const key = `q${i}`;
            let ans = userAnswers[key];

            if (q.type === "hotspot") {
                const point = (ans && typeof ans === "object" && !Array.isArray(ans)) ? ans : null;
                const isCorrect = point &&
                    Number.isFinite(Number(point.x)) &&
                    Number.isFinite(Number(point.y)) &&
                    pointInHotspot(Number(point.x), Number(point.y), q.target);

                answerDetails.push({
                    attemptQuestionNumber: i + 1,
                    questionType: "hotspot",
                    wasCorrect: !!isCorrect,
                    selected: point ? {x: Number(point.x), y: Number(point.y)} : null
                });
                if (isCorrect) {
                    correct++;
                } else {
                    missed.push({
                        attemptQuestionNumber: i + 1,
                        number: q.number || (i + 1),
                        question: q.question,
                        questionType: "hotspot",
                        choices: [{label: "A", text: q.target_label || "Target structure"}],
                        correctLetters: ["A"],
                        correctText: [q.target_label || "Target structure"],
                        selectedIndexes: [],
                        selectedLetters: [],
                        selectedText: [point ? "Image location selected" : "[No answer]"],
                        hotspot: {
                            selected: point ? {x: Number(point.x), y: Number(point.y)} : null,
                            target: q.target || {},
                            targetLabel: q.target_label || "Target structure",
                            imageUrl: q.image_url || "",
                            imageAlt: q.image_alt || "Study image",
                            imageEdits: q.image_edits || [],
                            explanation: q.explanation || "",
                            verification: q.verification || {},
                            imageSource: q.image_source || {}
                        }
                    });
                }
                continue;
            }

            if (q.type === "matching") {
                const pairs = Array.isArray(q.pairs) ? q.pairs : [];
                const matchAns = (ans && typeof ans === "object" && !Array.isArray(ans)) ? ans : {};
                const isCorrect = pairs.length >= 2 && pairs.every((pair, pairIndex) => Number(matchAns[pairIndex]) === pairIndex);
                answerDetails.push({
                    attemptQuestionNumber: i + 1,
                    questionType: "matching",
                    wasCorrect: !!isCorrect,
                    selected: matchAns,
                    matchingVariant: q._matching_variant ? {
                        sourcePairIndexes: q._matching_variant.sourcePairIndexes.slice(),
                        direction: q._matching_variant.direction
                    } : null
                });
                if (isCorrect) {
                    correct++;
                } else {
                    missed.push({
                        attemptQuestionNumber: i + 1,
                        number: q.number || (i + 1),
                        question: q.question,
                        questionType: "matching",
                        choices: pairs.map((pair, pairIndex) => ({ label: String(pairIndex + 1), text: `${pair.left} ↔ ${pair.right}` })),
                        correctLetters: [],
                        correctText: pairs.map(pair => `${pair.left} ↔ ${pair.right}`),
                        selectedIndexes: [],
                        selectedLetters: [],
                        selectedText: pairs.map((pair, pairIndex) => {
                            const chosenIndex = matchAns[pairIndex];
                            const chosen = pairs[chosenIndex];
                            return `${pair.left} ↔ ${chosen ? chosen.right : "[No answer]"}`;
                        })
                    });
                }
                continue;
            }

            if (!q.correct || !Array.isArray(q.correct)) {
                console.warn("Choice question missing 'correct' field:", q);
                continue;
            }

            // Normalize answer to an array of indexes
            if (!Array.isArray(ans)) {
                ans = (ans === undefined || ans === null) ? [] : [ans];
            }

            // Convert ["A"] -> [0], ["D"] -> [3], etc.
            const correctIndexes = choiceIndexesForLabels(q, q.correct);

            // Compare arrays safely
            const isCorrect =
                ans.length === correctIndexes.length &&
                ans.every((v, idx) => v === correctIndexes[idx]);

            answerDetails.push({
                attemptQuestionNumber: i + 1,
                questionType: "choice",
                wasCorrect: !!isCorrect,
                selected: choiceLabelsForIndexes(q, ans)
            });

            if (isCorrect) {
                correct++;
            } else {
    missed.push({
        attemptQuestionNumber: i + 1,
        number: q.number || (i + 1),
        question: q.question,

        // Full snapshot of all choices.
        choices: q.choices.map(c => ({
            label: c.label,
            text: c.text
        })),

        // Correct Answers
        correctLetters: q.correct,
        correctText: q.correct.map(letter => {
            const choice = q.choices.find(
                c => c.label.toUpperCase() === letter.toUpperCase()
            );

            if (!choice) {
                console.error(
                    "SCORING ERROR: Missing choice for letter",
                    letter,
                    "Question:",
                    q
                );
                return `${letter} — [Missing choice]`;
            }

            return `${letter} — ${choice.text}`;
        }),

        // What the user actually selected
        selectedIndexes: ans,
        selectedLetters: choiceLabelsForIndexes(q, ans),
        selectedText: ans.map(idx =>
            `${q.choices[idx].label} — ${q.choices[idx].text}`
        )
    });

}

        }
    } catch (e) {
        console.error("ERROR DURING SCORING:", e);
        alert("Something went wrong while scoring the exam.");
        return;
    }

    console.log("SCORING COMPLETE. Correct:", correct);

    const total = quiz.length;
    const percent = Math.round((correct / total) * 100);

    stopExamTimer();

    const attemptId = recoveredAttempt?.attemptId || ((window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : String(Date.now()));
    const completedAt = recoveredAttempt?.completedAt || new Date().toISOString();
    const submittedStartedAt = recoveredAttempt?.startedAt || examStartTime;
    const submittedTimeRemaining = recoveredAttempt?.timeRemaining ?? timeRemaining;

    const attemptPayload = {
            fingerprint: quizContentFingerprint,
            ...(activeExamWorkspaceGeneration ? {workspaceGeneration: activeExamWorkspaceGeneration} : {}),
            quizTitle: window.quiz_title || QUIZ_FILE || "Unknown Quiz",
            quizId: window.QUIZ_ID,
            answerEncoding: CHOICE_ANSWER_ENCODING,

            score: correct,
            total: total,
            percent: percent,
            attemptId: attemptId,
            startedAt: submittedStartedAt,
            completedAt: completedAt,
            timeRemaining: submittedTimeRemaining,

            mode: "Exam",
            sessionId: learningSessionId,
            responseDetails: answerDetails,

            missedDetails: missed
    };
    pendingExamAttempt = {
        attemptId: attemptId,
        score: correct,
        total: total,
        percent: percent,
        missed: missed,
        payload: attemptPayload,
        recovery: recoveredAttempt || {
            attemptId,
            quizId: String(window.QUIZ_ID),
            startedAt: submittedStartedAt,
            completedAt,
            timeRemaining: submittedTimeRemaining,
            responses: quiz.map((question, questionIndex) => ({
                questionIndex,
                type: ["matching", "hotspot"].includes(question.type) ? question.type : "choice",
                selected: recoverySelectedForQuestion(questionIndex),
            })),
        },
    };
    checkpointQuizRecovery();
    await savePendingExamAttempt();
}


/* =====================================================
   SAVE HISTORY (localStorage, per-quiz)
===================================================== */
/* =====================================================
   SAVE HISTORY (localStorage, per-quiz)
===================================================== */
function saveHistory(percent, correct, total, missed, attemptId) {
    const HISTORY_KEY = "serverplus_history_v2";

    let store;
    try {
        store = JSON.parse(localStorage.getItem(HISTORY_KEY) || "{}");
    } catch (e) {
        console.warn("Failed to parse history store, resetting.", e);
        store = {};
    }

    /* --------------------------------------------
       Determine Quiz KEY for grouping history
       Priority:
       1. User-supplied quiz name (from your portal)
       2. Existing QUIZ_FILE fallback (old behavior)
    -------------------------------------------- */
    let quizKey = "Unnamed Quiz";

    // If you already store quiz title globally, catch it
    if (window.quiz_title && window.quiz_title.trim()) {
        quizKey = window.quiz_title.trim();
    }

    // If you capture quiz name from an input box
    else if (document.getElementById("quiz_title")) {
        const val = document.getElementById("quiz_title").value.trim();
        if (val) quizKey = val;
    }

    // FINAL fallback to filename (keeps compatibility)
    else if (typeof QUIZ_FILE !== "undefined") {
        quizKey = QUIZ_FILE;
    }

    if (!store[quizKey]) {
        store[quizKey] = [];
    }

    if (store[quizKey].some(entry => String(entry?.id || "") === String(attemptId))) {
        return;
    }

    store[quizKey].push({
        id: attemptId,
        date: new Date().toLocaleString(),
        score: correct,      
        total: total,        
        percent: percent,    
        timeRemaining: timeRemaining,
        mode: "Exam",
        missed: missed       
    });

    localStorage.setItem(HISTORY_KEY, JSON.stringify(store));
    console.log("History saved for quizKey:", quizKey, "Attempt:", attemptId);
}

function resetDatabase() {
    const msg =
        "WARNING\n\n" +
        "This will permanently delete:\n" +
        "• ALL quizzes\n" +
        "• ALL attempts\n" +
        "• ALL missed-question history\n\n" +
        "Quiz numbering will restart from the beginning.\n\n" +
        "This action CANNOT be undone.\n\n" +
        "Click OK to continue.";

    if (!confirm(msg)) {
        return;
    }

    fetch("/wipe_database", {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        }
    })
    .then(res => {
        if (!res.ok) {
            throw new Error("Database reset failed");
        }
        return res.json();
    })
    .then(() => {
        alert("Database reset complete.");
        window.location.reload();
    })
    .catch(err => {
        console.error(err);
        alert("Error resetting database. See console.");
    });
}

/* =====================================================
   Study question AI prompt and actions
===================================================== */
function copyStudyAIPromptSynchronously(text) {
    if (window.dlmsManualAI) return window.dlmsManualAI.copySynchronously(text);
    const previousFocus = document.activeElement;
    const scrollX = window.scrollX;
    const scrollY = window.scrollY;
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.style.position = "fixed";
    textarea.style.left = "-9999px";
    textarea.style.top = "-9999px";

    try {
        document.body.appendChild(textarea);
        textarea.focus({preventScroll: true});
        textarea.select();
        return document.execCommand("copy");
    } finally {
        if (textarea.parentNode) textarea.parentNode.removeChild(textarea);
        if (previousFocus?.isConnected) previousFocus.focus({preventScroll: true});
        if (window.scrollX !== scrollX || window.scrollY !== scrollY) {
            window.scrollTo(scrollX, scrollY);
        }
    }
}

async function copyStudyAIPromptWithFallback(text) {
    if (window.dlmsManualAI) return window.dlmsManualAI.copyWithFallback(text);
    try {
        if (window.isSecureContext && typeof navigator.clipboard?.writeText === "function") {
            await navigator.clipboard.writeText(text);
            return true;
        }
    } catch (error) {
        console.warn("[AI Study Mode] Modern clipboard copy failed; trying fallback:", error);
    }
    return copyStudyAIPromptSynchronously(text) === true;
}

function buildCurrentQuestionAIPrompt() {
    if (examMode || !quiz[index] || quiz[index].type !== "choice") {
        throw new Error("AI review is available only for Study Mode choice questions.");
    }

    const q = quiz[index];
    const selected = userAnswers[`q${index}`] || [];
    const choicesText = q.choices.map(choice => `${choice.label}. ${choice.text}`).join("\n");
    const userAnswer = selected.length
        ? choiceLabelsForIndexes(q, selected).join(", ")
        : "Not answered yet.";

    // Match Study's reveal policy. A partial selection never reveals the rest of the key.
    let correctText = "(Correct answer not visible)";
    const feedback = [];
    if (selected.length && Array.isArray(q.correct)) {
        const state = choiceStudyState(q, selected);
        if (state.isCorrect) {
            correctText = userAnswer;
            feedback.push("✓ Correct");
            if (q.explanation) feedback.push(q.explanation);
            const sourceUrl = safeExternalUrl(q.source?.url);
            if (sourceUrl) feedback.push(`Source: ${safeProvenanceLabel(q.source, sourceUrl)}`);
        } else {
            feedback.push(state.hasIncorrectSelection
                ? "✕ Not quite — try another answer."
                : "Keep going — select all correct answers.");
        }
    }

    const questionBlock = `Question
---------------------
${q.question}

Answer Choices:
${choicesText}

Correct Answer:
${correctText}

My Answer:
${userAnswer}`;

    const feedbackBlock = feedback.length ? `\n\nFeedback:\n${feedback.join("\n")}` : "";

// =========================
// STUDY MODE AI PROMPT
// =========================
    return `I am studying this question and want help understanding it.

Please:
1. Explain the core concept being tested in simple terms.
2. Identify the correct answer.
3. Explain why the correct answer is correct.
4. Briefly explain why the other answer choices are not the best answer.
5. Keep the explanation concise and beginner-friendly, and offer to go deeper if I ask.

---

${questionBlock}${feedbackBlock}`;
}

window.reviewCurrentQuestionWithAI = function() {
    if (studyCompletionInProgress) return;
    try {
        const aiConfig = studyAIConfig;

        if (!aiConfig) {
            loadStudyAIConfig();
            alert("AI Helper settings are still loading. Please try again.");
            return;
        }

        if (!aiConfig.ai_helper_enabled) {
            alert("AI Helper is disabled in Settings.");
            return;
        }

        const finalPrompt = buildCurrentQuestionAIPrompt();

        // =========================
        // COPY TO CLIPBOARD
        // =========================
        try {
            if (copyStudyAIPromptSynchronously(finalPrompt) === true) {
                void recordStudyLearningEvent(quiz[index], null, null, "prompt_copy");
            }
        } catch (copyErr) {
            console.warn("[AI Study Mode] Clipboard copy failed:", copyErr);
        }

        // =========================
        // OPEN AI
        // =========================
        const providers = {
            chatgpt: "https://chatgpt.com/",
            claude: "https://claude.ai/",
            gemini: "https://gemini.google.com/"
        };

        const url = window.dlmsManualAI ? window.dlmsManualAI.provider(aiConfig) : aiConfig.ai_provider === "local"
            ? (aiConfig.ai_custom_url || "").trim()
            : providers[aiConfig.ai_provider];

        if (!url) {
            alert("No AI provider configured in Settings.");
            return;
        }

        void recordStudyLearningEvent(quiz[index], null, null, "ai_open");
        window.open(url, "_blank", "noopener,noreferrer");

    } catch (err) {
        console.error("[AI Study Mode] Failed:", err);
        alert("AI feature failed:\n\n" + err.message);
    }
};

window.copyCurrentQuestion = async function() {
    if (studyCompletionInProgress) return;
    const status = document.getElementById("questionCopyStatus");
    if (status) status.textContent = "";
    try {
        const question = quiz[index];
        const questionOrdinal = index + 1;
        const sessionId = learningSessionId;
        const prompt = buildCurrentQuestionAIPrompt();
        const copied = await copyStudyAIPromptWithFallback(prompt);
        if (!copied) throw new Error("Clipboard copy failed.");
        // Clipboard permission can resolve after navigation. Attribute the
        // observed copy to its original question, never to a replacement session.
        if (sessionId === learningSessionId) {
            void recordStudyLearningEvent(question, null, null, "prompt_copy", questionOrdinal);
        }
        if (status) status.textContent = "Copied to clipboard";
    } catch (error) {
        console.warn("[AI Study Mode] Clipboard copy failed:", error);
        if (status) status.textContent = "Could not copy question. Check clipboard permission and try again.";
    }
};
