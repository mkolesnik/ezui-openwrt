function captureFieldEdit(field) {
  return [...field.querySelectorAll("input, select, textarea")].map((el) => ({
    value: el.value,
    checked: el.checked,
    selectedIndex: el.selectedIndex,
  }));
}

function restoreFieldEdit(field, snapshot, events = true) {
  if (!snapshot) return;
  const fields = [...field.querySelectorAll("input, select, textarea")];
  fields.forEach((el, index) => {
    const saved = snapshot[index];
    if (!saved) return;
    el.classList.remove("bad");
    if (el.type === "checkbox" || el.type === "radio") el.checked = saved.checked;
    else if (
      el.tagName === "SELECT" &&
      saved.value &&
      ![...el.options].some((option) => option.value === saved.value)
    ) {
      el.selectedIndex = saved.selectedIndex;
    } else {
      el.value = saved.value;
    }
  });
  if (!events) return;
  fields.forEach((el) => {
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

function cancelFieldEdits(root, except = null) {
  for (const field of root?.querySelectorAll(".edit-field.editing") || []) {
    if (field === except) continue;
    field._fieldEdit?.revert();
    if (field.classList.contains("editing")) return false;
  }
  return true;
}

function bindFieldEdit(field, options = {}) {
  if (!field || field.dataset.fieldEditBound === "1") return null;
  field.dataset.fieldEditBound = "1";
  const edit = field.querySelector("[data-field-edit]");
  const save = field.querySelector("[data-field-save]");
  const cancel = field.querySelector("[data-field-cancel]");
  if (!edit || !save || !cancel) return null;
  let snapshot = null;

  const editing = () => field.classList.contains("editing");
  const pending = () => !!field.closest("form")?.dataset.applicationPending;
  const setBusy = (busy) => {
    if (busy) field.dataset.busy = "1";
    else delete field.dataset.busy;
    [edit, save, cancel].forEach((button) => {
      button.disabled = busy || pending();
    });
  };
  const leave = () => {
    if (!editing()) return;
    const apply = () => {
      field.classList.remove("editing");
      if (typeof options.onEditingChange === "function") options.onEditingChange(false);
    };
    if (window.animateEdit) window.animateEdit(field, apply, { height: field.matches(".edit-field") });
    else apply();
  };
  const enter = () => {
    if (editing() || field.dataset.busy === "1" || pending()) return;
    if (typeof options.beforeEnter === "function" && options.beforeEnter() === false) return;
    const form = field.closest("form");
    if (!cancelFieldEdits(form, field)) return;
    const apply = () => {
      snapshot = typeof options.capture === "function" ? options.capture() : captureFieldEdit(field);
      field.classList.add("editing");
      if (typeof options.onEditingChange === "function") options.onEditingChange(true);
    };
    if (window.animateEdit) window.animateEdit(field, apply, { height: field.matches(".edit-field") });
    else apply();
    const focusable = [...field.querySelectorAll("input:not([type=hidden]), select, textarea")].find(
      (el) => !el.disabled && !el.classList.contains("hidden"),
    );
    focusable?.focus();
  };
  const revert = () => {
    if (!editing() || field.dataset.busy === "1") return;
    if (typeof options.restore === "function") options.restore(snapshot);
    else restoreFieldEdit(field, snapshot);
    leave();
  };
  const commit = async () => {
    if (!editing() || field.dataset.busy === "1") return;
    if (typeof options.validate === "function" && !options.validate()) return;
    setBusy(true);
    let ok = false;
    try {
      ok = await options.save();
    } catch {
      ok = false;
    } finally {
      setBusy(false);
    }
    if (!ok) return;
    snapshot = null;
    leave();
  };

  edit.addEventListener("click", enter);
  cancel.addEventListener("click", revert);
  save.addEventListener("click", () => {
    void commit();
  });
  field.addEventListener("keydown", (event) => {
    if (!editing() || event.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      revert();
      return;
    }
    if (event.key === "Enter" && event.target.matches?.('input:not([type="hidden"])')) {
      event.preventDefault();
      void commit();
    }
  });
  if (typeof options.onEditingChange === "function") options.onEditingChange(false);
  const controller = {
    revert,
    close: () => {
      snapshot = null;
      leave();
    },
  };
  field._fieldEdit = controller;
  return controller;
}
window.bindFieldEdit = bindFieldEdit;

function cancelFieldEditsForControl(target) {
  if (!(target instanceof Element)) return;
  if (
    target.closest(
      ".edit-field.editing, .help, .adv-check, .seen-range, .seen-iot, .filter-line, [data-sort], [data-go]",
    )
  ) {
    return;
  }
  const control = target.closest("button, input, select, textarea, label, [role='button']");
  if (!control || control.disabled) return;
  if (control.tagName === "LABEL" && control.control?.disabled) return;
  const form = control.closest("form");
  if (form) cancelFieldEdits(form);
}

document.addEventListener("click", (event) => cancelFieldEditsForControl(event.target), true);
document.addEventListener("change", (event) => cancelFieldEditsForControl(event.target), true);
document.addEventListener(
  "keydown",
  (event) => {
    if ((event.key === "Enter" || event.key === " ") && event.target.closest?.("[role='button']")) {
      cancelFieldEditsForControl(event.target);
    }
  },
  true,
);
