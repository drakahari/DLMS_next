(() => {
  const button = document.getElementById("externalAiDraftDownload");
  const form = document.getElementById("pdfReviewForm");
  const status = document.getElementById("externalAiDraftDownloadStatus");
  if (!button || !form || !status) return;

  // Enter in a text field must not implicitly discard, publish or export work.
  // Keyboard activation of the explicit action buttons remains available.
  form.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing &&
        event.target instanceof HTMLInputElement &&
        ["text", "number", "url", "search"].includes(event.target.type)) {
      event.preventDefault();
    }
  });

  async function prepareDownload() {
    if (button.disabled) return;
    button.disabled = true;
    status.textContent = "Preparing your draft file…";
    try {
      form.dispatchEvent(new Event("dlms:serialize-review"));
      const response = await fetch(button.dataset.prepareUrl, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        redirect: "error", body: new FormData(form),
      });
      if (!response.ok) throw new Error("Draft preparation failed");
      const { download_url } = await response.json();
      if (typeof download_url !== "string" || !/^\/external-ai\/draft-download\/[a-f0-9]{32}$/.test(download_url)) {
        throw new Error("Unexpected draft download");
      }
      // An ordinary same-origin attachment uses existing native download
      // handling. No blob or embedded frame needs additional permission.
      const link = document.createElement("a");
      link.href = download_url;
      link.download = "DLMS-external-ai-draft.json";
      document.body.appendChild(link);
      link.click();
      link.remove();
      status.textContent = "Download requested. Check where your browser or DLMS saved it.";
    } catch (_error) {
      status.textContent = "Draft download couldn't be prepared. Your open edits are still here. Try again.";
    } finally {
      button.disabled = false;
    }
  }

  button.addEventListener("click", (event) => {
    if (event.isTrusted) void prepareDownload();
  });
  button.addEventListener("keydown", (event) => {
    if (!event.isTrusted || event.key !== "Enter" || event.isComposing) return;
    // Treat Enter on this focused button as its own gesture, not a form submit.
    event.preventDefault();
    if (!event.repeat) void prepareDownload();
  });
})();
