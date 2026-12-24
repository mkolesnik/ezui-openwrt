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
    lockCard(form);
  }

  function enter() {
    if (form.classList.contains("editing")) return;
    confirmed = spec.capture(form);
    render(confirmed, true);
    relockAllCards();
    syncEmptyLists();
  }

  function leave() {
    if (!form.classList.contains("editing")) return;
    if (form.dataset.policyApplied === "0") {
      window.location.reload();
      return;
    }
    lockActionButtons(form);
    render(confirmed, false);
    relockAllCards();
    clearPinLinks(form);
    clearFieldErrors(form);
    syncEmptyLists();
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
    } else {
      unlockActionButtons(form);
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
    if (adblockSaveBlocked(form)) return;
    if (!discardOpenRows(form)) return;
    holdOpenRows(form);
    const done = () => releaseOpenRows(form);
    const pending = submitCardForm(form, {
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
  lockCard(form);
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
