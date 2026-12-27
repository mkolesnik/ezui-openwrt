function syncAdblockAiToggle(form, animate) {
  const box = form?.querySelector('input[name="ai_descriptions"][type="checkbox"]');
  const card = form?.querySelector("[data-ai-key-card]");
  if (!box || !card) return;
  window.setShown(card, box.checked, animate);
}

function initAdblockGlobalForm(form) {
  if (!form || form.dataset.adblockGlobalBound === "1") return;
  form.dataset.adblockGlobalBound = "1";
  const aiToggle = form.querySelector('input[name="ai_descriptions"][type="checkbox"]');
  aiToggle?.addEventListener("change", () => syncAdblockAiToggle(form, true));
  syncAdblockAiToggle(form, false);
  const aiField = form.querySelector('[data-edit-field="ai"]');
  if (aiField) {
    window.bindFieldEdit(aiField, {
      onEditingChange: () => window.syncAdblockFieldLocks?.(),
      save: async () => {
        if (form.dataset.submitting === "1" || form.dataset.applicationPending) return false;
        const box = aiField.querySelector('input[name="ai_descriptions"][type="checkbox"]');
        const keyInput = form.querySelector("#pollinations-key");
        const result = await window.submitAction(
          form,
          form.getAttribute("action"),
          {
            action: "ai",
            ai_descriptions: box?.checked ? "1" : "0",
            pollinations_key: keyInput?.value || "",
          },
          {
            waitMessage: form.dataset.waitSave || t("adblock.will_restart"),
            refresh: true,
          },
        );
        return !!result;
      },
    });
  }

  ["nftforce", "safesearch"].forEach((name) => {
    const box = form.querySelector(`input[name="${name}"]`);
    box?.addEventListener("change", async () => {
      if (box.disabled || form.dataset.submitting === "1") return;
      const wanted = box.checked;
      let failure = null;
      const result = await window.submitAction(
        form,
        form.getAttribute("action"),
        { action: "flag", flag: name, value: wanted ? "1" : "0" },
        {
          waitMessage: form.dataset.waitSave || t("adblock.will_restart"),
          stay: true,
          noToast: true,
          onFailure: async (problem) => {
            failure = problem;
            return true;
          },
        },
      );
      if (!result) {
        toast(adblockFailureText(failure, t("adblock.toggle_failed")));
        if (!failure?.saved) box.checked = !wanted;
        return;
      }
      toast(t("common.changes_saved"));
    });
  });
}

function initAdblockFeedsForm(form) {
  if (!form || form.dataset.adblockFeedsBound === "1") return;
  form.dataset.adblockFeedsBound = "1";
  form.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    if (!target.matches("input[data-list], input[data-bundle]")) return;
    if (target.disabled || form.dataset.submitting === "1") return;
    const selected = [...form.querySelectorAll("input[data-list]:checked")].map((box) => box.value);
    void window.submitAction(
      form,
      form.getAttribute("action"),
      { feed: selected },
      {
        waitMessage: form.dataset.waitSave || t("adblock.will_restart"),
        refresh: true,
        onFailure: window.actionFailureRefresh?.(form),
      },
    );
  });
}

function initAdblockState(root = document) {
  initAdblockGlobalForm(root.querySelector("form[action='/adblock/global/action']"));
  initAdblockFeedsForm(root.querySelector("form[action='/adblock/feeds']"));
}

initAdblockState(document);
document.addEventListener("ezui:card-refreshed", (event) => {
  const form = event.detail?.form;
  if (form) initAdblockState(form.parentNode || document);
});
