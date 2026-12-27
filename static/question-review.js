(() => {
  document.getElementById("menuButton")?.addEventListener("click", () => {
    document.getElementById("dashboardSidebar")?.classList.toggle("open");
  });

  const cards = [...document.querySelectorAll(".pdf-import-question-card")];
  const selectionCount = document.getElementById("pdfSelectionCount");
  const confirmSelectedButton = document.getElementById(
    "questionReviewConfirmSelected",
  );
  const bulkConfirmationStatus = document.getElementById(
    "questionReviewBulkConfirmationStatus",
  );
  const skippedDetails = document.getElementById("questionReviewSkippedDetails");
  const skippedSummary = document.getElementById("questionReviewSkippedSummary");
  const skippedList = document.getElementById("questionReviewSkippedList");
  const reviewForm = document.getElementById("pdfReviewForm");
  const labels = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";

  // A reviewer approved the previous question and answer set, not later edits.
  function resetCorrectnessConfirmation(card) {
    if (reviewForm?.dataset.reviewResetConfirmationOnEdit !== "true") return;
    const confirmation = card.querySelector(
      '[data-pdf-role="correctness-confirmed"]',
    );
    if (confirmation) confirmation.checked = false;
  }

  function updateSelectionCount() {
    const selected = cards.filter(
      (card) => card.querySelector('[data-pdf-role="select"]')?.checked,
    ).length;
    if (selectionCount) selectionCount.textContent = `${selected} selected`;
    if (confirmSelectedButton) confirmSelectedButton.disabled = selected === 0;
  }

  function selectedCards() {
    return cards.filter(
      (card) => card.querySelector('[data-pdf-role="select"]')?.checked,
    );
  }

  function choiceRows(card) {
    return [...card.querySelectorAll('[data-pdf-role="choice-row"]')];
  }

  // Normalize text for comparisons without changing what the reviewer typed.
  function normalizedReviewText(value) {
    return String(value || "")
      .normalize("NFKC")
      .trim()
      .replace(/\s+/g, " ")
      .toLocaleLowerCase();
  }

  function currentQuestionTextIsDuplicated(card) {
    const current = normalizedReviewText(
      card.querySelector('[data-pdf-role="question"]')?.value,
    );
    if (!current) return false;
    return cards.some((candidate) => {
      if (candidate === card) return false;
      if (candidate.querySelector('[data-pdf-role="delete"]')?.checked) return false;
      return normalizedReviewText(
        candidate.querySelector('[data-pdf-role="question"]')?.value,
      ) === current;
    });
  }

  // Bulk confirmation is a convenience check. The server validates the submitted draft again.
  function currentQuestionIsStructurallyValid(card) {
    if (card.querySelector('[data-pdf-role="delete"]')?.checked) {
      return { valid: false, reason: "excluded" };
    }
    if (!String(card.querySelector('[data-pdf-role="question"]')?.value || "").trim()) {
      return { valid: false, reason: "needs repair" };
    }
    const rejectDuplicateQuestions =
      reviewForm?.dataset.reviewRejectDuplicateQuestions !== "false";
    if (rejectDuplicateQuestions && currentQuestionTextIsDuplicated(card)) {
      return { valid: false, reason: "duplicates another included question" };
    }
    const rows = choiceRows(card);
    if (rows.length < 2 || rows.length > 26) {
      return { valid: false, reason: "needs 2–26 choices" };
    }
    const choiceTexts = rows.map((row) => {
      const text = row.querySelector('[data-pdf-role="choice"]')?.value || "";
      // PDF choices may differ only by a unit, sign or significant punctuation.
      return reviewForm?.dataset.reviewExactChoices === "true"
        ? text.normalize("NFC").trim().replace(/\s+/g, " ")
        : normalizedReviewText(text);
    });
    if (choiceTexts.some((value) => !value)) {
      return { valid: false, reason: "has an empty choice" };
    }
    if (new Set(choiceTexts).size !== choiceTexts.length) {
      return { valid: false, reason: "has duplicate choices" };
    }
    const mode = card.querySelector('[data-pdf-role="answer-mode"]')?.value;
    const selector =
      mode === "multiple"
        ? '[data-pdf-role="multiple-correct"]:checked'
        : '[data-pdf-role="single-correct"]:checked';
    const correctCount = card.querySelectorAll(selector).length;
    if (
      (mode === "single" && correctCount !== 1) ||
      (mode === "multiple" && correctCount < 2) ||
      !["single", "multiple"].includes(mode)
    ) {
      return { valid: false, reason: "has an invalid correct-answer set" };
    }
    const requireExplanation =
      reviewForm?.dataset.reviewRequireExplanation !== "false";
    if (
      requireExplanation &&
      !String(card.querySelector('[data-pdf-role="explanation"]')?.value || "").trim()
    ) {
      return { valid: false, reason: "needs an explanation" };
    }
    const concepts = String(
      card.querySelector('[data-pdf-role="concepts"]')?.value || "",
    )
      .split(/\r?\n/)
      .map((value) => value.trim())
      .filter(Boolean);
    const normalizedConcepts = concepts.map(normalizedReviewText);
    if (
      concepts.length > 24 ||
      concepts.some((value) => value.length > 120) ||
      new Set(normalizedConcepts).size !== normalizedConcepts.length
    ) {
      return { valid: false, reason: "has invalid concepts" };
    }
    return { valid: true, reason: "" };
  }

  function setChoiceMessage(card, message) {
    const status = card.querySelector('[data-pdf-role="choice-message"]');
    if (status) status.textContent = message;
  }

  // Choice labels follow display order; stable row keys keep feedback with the original choice.
  function syncChoiceEditor(card) {
    const rows = choiceRows(card);
    const mode =
      card.querySelector('[data-pdf-role="answer-mode"]')?.value || "single";
    rows.forEach((row, index) => {
      const label = labels[index];
      row.dataset.choiceLabel = label;
      const feedback = card.querySelector(
        `[data-feedback-choice-key="${row.dataset.choiceKey}"] [data-pdf-role="feedback"]`,
      );
      if (feedback) {
        feedback.dataset.choiceLabel = label;
        const feedbackLabel = feedback
          .closest("label")
          ?.querySelector('[data-pdf-role="feedback-label"]');
        if (feedbackLabel) feedbackLabel.textContent = `${label} feedback`;
      }
      const labelText = row.querySelector('[data-pdf-role="choice-label"]');
      if (labelText) labelText.textContent = label;
      const textInput = row.querySelector('[data-pdf-role="choice"]');
      if (textInput) textInput.dataset.choiceLabel = label;
      row
        .querySelectorAll(
          '[data-pdf-role="single-correct"],[data-pdf-role="multiple-correct"]',
        )
        .forEach((input) => {
          input.value = label;
          input.dataset.choiceLabel = label;
        });
      row.querySelectorAll("[data-pdf-action]").forEach((button) => {
        const action = button.dataset.pdfAction;
        const verb = action === "choice-delete" ? "Delete" : "Move";
        const direction =
          action === "choice-up" ? " up" : action === "choice-down" ? " down" : "";
        button.setAttribute("aria-label", `${verb} choice ${label}${direction}`);
      });
      const singleControl = row.querySelector(
        '[data-pdf-role="single-correct-control"]',
      );
      const multipleControl = row.querySelector(
        '[data-pdf-role="multiple-correct-control"]',
      );
      const singleInput = singleControl?.querySelector(
        '[data-pdf-role="single-correct"]',
      );
      const multipleInput = multipleControl?.querySelector(
        '[data-pdf-role="multiple-correct"]',
      );
      singleControl?.toggleAttribute("hidden", mode !== "single");
      multipleControl?.toggleAttribute("hidden", mode !== "multiple");
      if (singleInput) singleInput.disabled = mode !== "single";
      if (multipleInput) multipleInput.disabled = mode !== "multiple";
      const up = row.querySelector('[data-pdf-action="choice-up"]');
      const down = row.querySelector('[data-pdf-action="choice-down"]');
      const remove = row.querySelector('[data-pdf-action="choice-delete"]');
      if (up) up.disabled = index === 0;
      if (down) down.disabled = index === rows.length - 1;
      if (remove) remove.disabled = rows.length <= 2;
    });
    const feedbackGrid = card.querySelector(".pdf-feedback-grid");
    if (feedbackGrid) {
      rows.forEach((row) => {
        const feedbackRow = card.querySelector(
          `[data-feedback-choice-key="${row.dataset.choiceKey}"]`,
        );
        if (feedbackRow) feedbackGrid.appendChild(feedbackRow);
      });
    }
    const add = card.querySelector('[data-pdf-action="choice-add"]');
    if (add) add.disabled = rows.length >= 26;
  }

  function createChoiceRow(card) {
    const rows = choiceRows(card);
    if (rows.length >= 26) return null;
    const row = rows[0]?.cloneNode(true);
    if (!row) return null;
    row.dataset.choiceKey = `choice-new-${Date.now()}-${rows.length}`;
    row.dataset.labelOrigin = "manual";
    row.querySelector('[data-pdf-role="label-origin"]')?.remove();
    const input = row.querySelector('[data-pdf-role="choice"]');
    if (input) input.value = "";
    row
      .querySelectorAll('input[type="radio"],input[type="checkbox"]')
      .forEach((control) => {
        control.checked = false;
      });
    return row;
  }

  // Filtering changes visibility, not the existing selection or exclusion flags.
  document.querySelectorAll(".pdf-import-filter-row button").forEach((button) => {
    button.addEventListener("click", () => {
      document
        .querySelectorAll(".pdf-import-filter-row button")
        .forEach((item) => {
          const selected = item === button;
          item.classList.toggle("active", selected);
          item.setAttribute("aria-pressed", String(selected));
        });
      const filter = button.dataset.filter;
      cards.forEach((card) => {
        card.hidden = filter !== "all" && card.dataset.status !== filter;
      });
    });
  });

  cards.forEach((card) => {
    card
      .querySelector('[data-pdf-role="select"]')
      ?.addEventListener("change", updateSelectionCount);
  });
  document.getElementById("pdfSelectAllVisible")?.addEventListener("click", () => {
    cards.filter((card) => !card.hidden).forEach((card) => {
      const box = card.querySelector('[data-pdf-role="select"]');
      if (box) box.checked = true;
    });
    updateSelectionCount();
  });
  document.getElementById("pdfClearSelection")?.addEventListener("click", () => {
    cards.forEach((card) => {
      const box = card.querySelector('[data-pdf-role="select"]');
      if (box) box.checked = false;
    });
    updateSelectionCount();
  });
  document.getElementById("pdfDeleteSelected")?.addEventListener("click", () => {
    const selected = selectedCards();
    if (!selected.length) return;
    if (!confirm(`Mark ${selected.length} selected question(s) for deletion/exclusion?`)) {
      return;
    }
    selected.forEach((card) => {
      const box = card.querySelector('[data-pdf-role="delete"]');
      if (box) box.checked = true;
    });
  });
  document.getElementById("pdfKeepSelected")?.addEventListener("click", () => {
    selectedCards().forEach((card) => {
      const box = card.querySelector('[data-pdf-role="delete"]');
      if (box) box.checked = false;
    });
  });
  // Confirm only eligible cards and report exactly why the others were skipped.
  confirmSelectedButton?.addEventListener("click", () => {
    const selected = selectedCards();
    const confirmed = [];
    const skipped = [];
    selected.forEach((card) => {
      const confirmation = card.querySelector(
        '[data-pdf-role="correctness-confirmed"]',
      );
      const eligibility = currentQuestionIsStructurallyValid(card);
      if (!confirmation || !eligibility.valid) {
        if (confirmation) confirmation.checked = false;
        skipped.push({
          number: card.dataset.questionNumber || "?",
          reason:
            eligibility.reason ||
            (confirmation ? "cannot be confirmed" : "does not require confirmation"),
        });
        return;
      }
      confirmation.checked = true;
      confirmed.push(card.dataset.questionNumber || "?");
    });
    if (!bulkConfirmationStatus) return;
    bulkConfirmationStatus.textContent = `${confirmed.length} question${
      confirmed.length === 1 ? "" : "s"
    } confirmed. ${skipped.length} skipped.`;
    bulkConfirmationStatus.hidden = false;
    if (skippedDetails && skippedSummary && skippedList) {
      skippedDetails.open = false;
      skippedList.replaceChildren();
      skipped.forEach((item) => {
        const detail = document.createElement("li");
        detail.textContent = `Question ${item.number}: ${item.reason}.`;
        skippedList.appendChild(detail);
      });
      skippedSummary.textContent = `Show skipped questions (${skipped.length})`;
      skippedDetails.hidden = skipped.length === 0;
    }
  });

  cards.forEach((card) => {
    // Keep the checked choice across modes, but do not silently drop extra correct answers.
    const modeSelect = card.querySelector('[data-pdf-role="answer-mode"]');
    let previousMode = modeSelect?.value || "single";
    modeSelect?.addEventListener("change", () => {
      if (modeSelect.value === "multiple") {
        const selected = card.querySelector('[data-pdf-role="single-correct"]:checked');
        card
          .querySelectorAll('[data-pdf-role="multiple-correct"]')
          .forEach((input) => {
            input.checked = false;
          });
        if (selected) {
          const matching = [
            ...card.querySelectorAll('[data-pdf-role="multiple-correct"]'),
          ].find((input) => input.dataset.choiceLabel === selected.dataset.choiceLabel);
          if (matching) matching.checked = true;
        }
      } else {
        const selected = [
          ...card.querySelectorAll('[data-pdf-role="multiple-correct"]:checked'),
        ];
        if (selected.length > 1) {
          modeSelect.value = previousMode;
          setChoiceMessage(
            card,
            reviewForm?.dataset.singleModeSafeguard ||
              "Choose one correct answer before switching to single-answer mode.",
          );
          syncChoiceEditor(card);
          return;
        }
        if (selected.length === 1) {
          const matching = [
            ...card.querySelectorAll('[data-pdf-role="single-correct"]'),
          ].find(
            (input) => input.dataset.choiceLabel === selected[0].dataset.choiceLabel,
          );
          if (matching) matching.checked = true;
        }
      }
      previousMode = modeSelect.value;
      resetCorrectnessConfirmation(card);
      setChoiceMessage(card, "");
      syncChoiceEditor(card);
    });
    card.addEventListener("click", (event) => {
      const button = event.target.closest("[data-pdf-action]");
      if (!button) return;
      const action = button.dataset.pdfAction;
      const row = button.closest('[data-pdf-role="choice-row"]');
      const list = card.querySelector('[data-pdf-role="choice-list"]');
      if (action === "choice-add") {
        const added = createChoiceRow(card);
        if (added && list) {
          list.appendChild(added);
          added.querySelector('[data-pdf-role="choice"]')?.focus();
        }
      } else if (action === "choice-delete" && row && choiceRows(card).length > 2) {
        card
          .querySelector(`[data-feedback-choice-key="${row.dataset.choiceKey}"]`)
          ?.remove();
        row.remove();
      } else if (action === "choice-up" && row && row.previousElementSibling) {
        list.insertBefore(row, row.previousElementSibling);
      } else if (action === "choice-down" && row && row.nextElementSibling) {
        list.insertBefore(row.nextElementSibling, row);
      }
      resetCorrectnessConfirmation(card);
      setChoiceMessage(card, "");
      syncChoiceEditor(card);
    });
    card.addEventListener("input", (event) => {
      if (event.target.matches('[data-pdf-role="question"],[data-pdf-role="choice"]')) {
        resetCorrectnessConfirmation(card);
      }
    });
    card.addEventListener("change", (event) => {
      if (
        event.target.matches(
          '[data-pdf-role="single-correct"],[data-pdf-role="multiple-correct"]',
        )
      ) {
        resetCorrectnessConfirmation(card);
      }
    });
    syncChoiceEditor(card);
  });
  updateSelectionCount();

  if (reviewForm) {
    // Serialize the final display order and explicit correctness decisions, including hidden cards.
    const serializeReview = () => {
      const payload = [];
      document.querySelectorAll(".pdf-import-question-card").forEach((card) => {
        const choices = [];
        card.querySelectorAll('[data-pdf-role="choice-row"]').forEach((row) => {
          const input = row.querySelector('[data-pdf-role="choice"]');
          choices.push({
            label: row.dataset.choiceLabel || "",
            text: input?.value || "",
          });
        });
        const feedback = {};
        card.querySelectorAll('[data-pdf-role="feedback"]').forEach((input) => {
          feedback[input.dataset.choiceLabel || ""] = input.value || "";
        });
        const conceptInput = card.querySelector('[data-pdf-role="concepts"]');
        const concepts = conceptInput
          ? conceptInput.value
              .split(/\r?\n/)
              .map((value) => value.trim())
              .filter(Boolean)
          : [];
        const answerMode =
          card.querySelector('[data-pdf-role="answer-mode"]')?.value || "single";
        const correctSelector =
          answerMode === "multiple"
            ? '[data-pdf-role="multiple-correct"]:checked'
            : '[data-pdf-role="single-correct"]:checked';
        payload.push({
          index: Number(card.dataset.questionIndex || 0),
          number: Number(card.dataset.questionNumber || 0),
          delete: !!card.querySelector('[data-pdf-role="delete"]')?.checked,
          question: card.querySelector('[data-pdf-role="question"]')?.value || "",
          choices,
          answer_mode: answerMode,
          correct_answers: [...card.querySelectorAll(correctSelector)].map(
            (input) => input.dataset.choiceLabel || "",
          ),
          correctness_confirmed:
            !card.querySelector('[data-pdf-role="correctness-confirmed"]') ||
            !!card.querySelector('[data-pdf-role="correctness-confirmed"]')?.checked,
          explanation:
            card.querySelector('[data-pdf-role="explanation"]')?.value || "",
          concepts,
          feedback,
        });
      });
      const hidden = document.getElementById("pdfReviewPayload");
      if (hidden) hidden.value = JSON.stringify(payload);
    };
    reviewForm.addEventListener("submit", serializeReview);
    reviewForm.addEventListener("dlms:serialize-review", serializeReview);
  }
})();
