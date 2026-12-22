function bindEditableCard(form, spec) {
  if (!form || form.dataset.cardState === "1") return;
  form.dataset.cardState = "1";

  const edit = form.querySelector("[data-net-edit], [data-set-edit], [data-kid-edit]");
  const cancel = form.querySelector("[data-net-cancel], [data-set-cancel], [data-kid-cancel]");
  const save = form.querySelector("[data-net-save], [data-set-save], [data-kid-save]");
  let confirmed = null;

  function render(state, editing) {
    form.classList.toggle("editing", editing);
    if (typeof spec.render === "function") spec.render(form, state, { editing });
    if (typeof window.lockCard === "function") window.lockCard(form);
  }

  function enter() {
    if (form.classList.contains("editing")) return;
    confirmed = spec.capture(form);
    render(confirmed, true);
    if (typeof window.relockAllCards === "function") window.relockAllCards();
    if (typeof window.syncEmptyLists === "function") window.syncEmptyLists();
  }

  function leave() {
    if (!form.classList.contains("editing")) return;
    if (form.dataset.policyApplied === "0") {
      window.location.reload();
      return;
    }
    if (typeof window.lockActionButtons === "function") window.lockActionButtons(form);
    render(confirmed, false);
    if (typeof window.relockAllCards === "function") window.relockAllCards();
    if (typeof window.clearPinLinks === "function") window.clearPinLinks(form);
    if (typeof window.clearFieldErrors === "function") window.clearFieldErrors(form);
    if (typeof window.syncEmptyLists === "function") window.syncEmptyLists();
    if (typeof spec.afterCancel === "function") spec.afterCancel(form);
    confirmed = null;
    if (form.dataset.applicationPending) {
      form
        .querySelectorAll(
          '[data-net-save], [data-set-save], [data-kid-save], button[type="submit"], button[formaction]',
        )
        .forEach((button) => {
          button.disabled = true;
        });
      form
        .querySelectorAll("[data-net-edit], [data-set-edit], [data-kid-edit], [data-net-cancel], [data-set-cancel], [data-kid-cancel]")
        .forEach((button) => {
          button.disabled = false;
        });
    } else if (typeof window.unlockActionButtons === "function") {
      window.unlockActionButtons(form);
    }
  }

  function saveCard() {
    if (!form.classList.contains("editing")) return;
    if (form.dataset.submitting === "1" || form.dataset.applicationPending) return;
    if (typeof spec.validate === "function" && !spec.validate(form)) return;
    if (typeof spec.submit === "function") {
      spec.submit(form);
      return;
    }
    if (typeof spec.prepare === "function" && spec.prepare(form) === false) return;
    if (window.adblockSaveBlocked?.(form)) return;
    if (typeof window.discardOpenRows === "function" && !window.discardOpenRows(form)) return;
    if (typeof window.holdOpenRows === "function") window.holdOpenRows(form);
    const done = () => {
      if (typeof window.releaseOpenRows === "function") window.releaseOpenRows(form);
    };
    const pending = window.submitCardForm(form, {
      pack: spec.pack,
      waitMessage: form.dataset.editCard || form.dataset.waitSave,
    });
    if (pending && typeof pending.finally === "function") pending.finally(done);
    else done();
  }

  edit?.addEventListener("click", (event) => {
    if (edit.type === "submit") return;
    event.preventDefault();
    enter();
  });
  cancel?.addEventListener("click", (event) => {
    if (cancel.type === "submit") return;
    event.preventDefault();
    leave();
  });
  save?.addEventListener("click", (event) => {
    if (save.type === "submit") return;
    event.preventDefault();
    saveCard();
  });
  form.addEventListener("submit", (event) => {
    if (event.submitter?.getAttribute("formaction")) return;
    if (!form.classList.contains("editing") || form.dataset.applicationPending) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    saveCard();
  });
  if (typeof window.lockCard === "function") window.lockCard(form);
}

function cardFields(form) {
  return [...form.querySelectorAll("input, select, textarea")].filter(
    (field) =>
      !field.closest("table, [data-picker], .filter-line") &&
      !field.matches("[data-mode], [data-live], .seen-range, .seen-iot"),
  );
}

function captureCardFields(form) {
  return cardFields(form).map((field) => ({
    value: field.value,
    checked: field.checked,
    selectedIndex: field.selectedIndex,
  }));
}

function renderCardFields(form, state) {
  cardFields(form).forEach((field, index) => {
    const saved = state[index];
    if (!saved) return;
    field.classList.remove("bad");
    if (field.type === "checkbox" || field.type === "radio") {
      field.checked = saved.checked;
    } else if (
      field.tagName === "SELECT" &&
      saved.value &&
      ![...field.options].some((option) => option.value === saved.value)
    ) {
      field.selectedIndex = saved.selectedIndex;
    } else {
      field.value = saved.value;
    }
  });
  cardFields(form).forEach((field) => {
    field.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

window.captureCardFields = captureCardFields;
window.renderCardFields = renderCardFields;
window.bindEditableCard = bindEditableCard;
