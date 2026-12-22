async function submitCardForm(form, options) {
  if (!form || form.dataset.submitting === "1") return false;
  if (form.dataset.applicationPending && !options?.applicationOnly) return false;
  if (!options?.applicationOnly && window.adblockSaveBlocked?.(form)) return false;
  const wait =
    options?.waitMessage ||
    form.dataset.editCard ||
    form.dataset.waitSave ||
    t("common.saving_changes");
  form.dataset.submitting = "1";
  if (typeof window.toast === "function") window.toast(wait);
  form.querySelectorAll("input, select, textarea").forEach((el) => {
    if (el.dataset.keepDisabled === "1" || el.dataset.draftHold === "1") return;
    if (el.closest("tr[data-draft], tr[data-more], tr[data-editing]")) return;
    el.disabled = false;
  });
  if (typeof options?.pack === "function") options.pack(form);
  const action = options?.applicationOnly
    ? form.dataset.applicationPending
    : form.getAttribute("action") || window.location.pathname;
  const method = (form.getAttribute("method") || "POST").toUpperCase();
  const body = options?.applicationOnly ? new FormData() : new FormData(form);
  if (options?.applicationOnly) body.set("csrf", form.querySelector('[name="csrf"]').value);
  document.dispatchEvent(new CustomEvent("ezui:save-start", { detail: { form } }));
  if (typeof window.lockActionButtons === "function") window.lockActionButtons(form);
  let saved = false;
  try {
    const response = await fetch(action, {
      method,
      body,
      credentials: "same-origin",
      headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
    });
    let data = null;
    const text = await response.text();
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { ok: false, error: text.slice(0, 280) || t("common.save_failed") };
    }
    if (!response.ok || !data?.ok) {
      const message = data?.error || t("common.save_failed");
      if (typeof window.toast === "function") window.toast(message);
      form.dataset.submitting = "";
      if (typeof window.releaseOpenRows === "function") window.releaseOpenRows(form);
      if (typeof window.unlockActionButtons === "function") window.unlockActionButtons(form);
      if (options?.applicationOnly || data?.saved || data?.recovery_incomplete) {
        showApplicationRetry(form, data);
      }
      return false;
    }
    if (typeof window.rememberToast === "function") window.rememberToast(data.message || t("common.changes_saved"));
    followSave(data.redirect);
    saved = true;
    return true;
  } catch {
    if (typeof window.toast === "function") window.toast(t("common.save_failed"));
    form.dataset.submitting = "";
    if (typeof window.releaseOpenRows === "function") window.releaseOpenRows(form);
    if (typeof window.unlockActionButtons === "function") window.unlockActionButtons(form);
    if (form.dataset.applicationPending) {
      showApplicationRetry(form, { retry: form.dataset.applicationPending });
    }
    return false;
  } finally {
    document.dispatchEvent(
      new CustomEvent("ezui:save-end", { detail: { form, ok: saved } }),
    );
  }
}

function showApplicationRetry(form, data) {
  const previous = form.dataset.applicationPending;
  const retryAction = data.recovery_incomplete
    ? null
    : data.retry || (previous !== "inspection" ? previous : null);
  form.dataset.applicationPending = retryAction || "inspection";
  form.querySelectorAll('button[type="submit"], button[formaction], [data-net-save], [data-set-save]')
    .forEach((button) => { button.disabled = true; });
  let notice = form.querySelector("[data-application-retry]");
  notice?.remove();
  notice = document.createElement("div");
  notice.dataset.applicationRetry = "1";
  const message = document.createElement("p");
  message.textContent = typeof trMsg === "function" ? trMsg(data.error) : data.error;
  if (retryAction) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.textContent = t("common.retry_application");
    retry.addEventListener("click", () => submitCardForm(form, { applicationOnly: true }));
    notice.append(retry, " ");
  }
  const inspect = document.createElement("a");
  inspect.href = data.inspect || window.location.pathname;
  inspect.textContent = t("common.inspect_settings");
  notice.prepend(message);
  notice.append(inspect);
  form.append(notice);
}

function followSave(redirect) {
  if (!redirect) {
    window.location.reload();
    return;
  }
  let next;
  try {
    next = new URL(redirect, window.location.href);
  } catch {
    window.location.href = redirect;
    return;
  }
  const samePage =
    next.origin === window.location.origin &&
    next.pathname === window.location.pathname &&
    next.search === window.location.search;
  if (!samePage) {
    window.location.href = next.href;
    return;
  }
  const here = window.location.pathname + window.location.search + window.location.hash;
  const there = next.pathname + next.search + next.hash;
  if (here !== there) history.replaceState(null, "", there);
  window.location.reload();
}

window.submitCardForm = submitCardForm;
