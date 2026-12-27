let uiActionCount = 0;

function uiActionBegin() {
  uiActionCount += 1;
  document.documentElement.dataset.ezuiBusy = "1";
}

function uiActionEnd() {
  uiActionCount = Math.max(0, uiActionCount - 1);
  if (!uiActionCount) delete document.documentElement.dataset.ezuiBusy;
}

function samePageRedirect(redirect) {
  const here = window.location.pathname + window.location.search + window.location.hash;
  if (!redirect) return { same: true, here, next: here };
  let next;
  try {
    next = new URL(redirect, window.location.href);
  } catch {
    return { same: false, href: redirect };
  }
  const same =
    next.origin === window.location.origin &&
    next.pathname === window.location.pathname;
  if (!same) return { same, here, next: next.pathname + next.search + next.hash, href: next.href };
  const search = next.search || window.location.search;
  const hash = next.hash || window.location.hash;
  const target = next.pathname + search + hash;
  return { same, here, next: target, href: next.href, target };
}

function formSelector(form) {
  if (!form) return "";
  if (form.id) return `#${CSS.escape(form.id)}`;
  const action = form.getAttribute("action") || "";
  if (!action) return "";
  const escaped = action.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  return `${form.tagName.toLowerCase()}[action="${escaped}"]`;
}

function syncPeerCardRows(doc, skipForm) {
  document.querySelectorAll("form.card.immediate").forEach((peer) => {
    if (peer === skipForm || !peer.id) return;
    const fresh = doc.querySelector(`form#${CSS.escape(peer.id)}`);
    if (!fresh) return;
    peer.querySelectorAll("table[data-rules], table[data-add]").forEach((table) => {
      const freshTable =
        (table.id && fresh.querySelector(`#${CSS.escape(table.id)}`)) ||
        (table.dataset.rules &&
          fresh.querySelector(`table[data-rules="${CSS.escape(table.dataset.rules)}"]`)) ||
        fresh.querySelector("table[data-add]");
      if (!freshTable) return;
      const preserved = [
        ...table.querySelectorAll("tr[data-draft], tr[data-more], tr[data-editing]"),
      ];
      const keptSections = new Set(
        preserved.map((row) => row.dataset.section || "").filter(Boolean),
      );
      const freshRows = [...freshTable.querySelectorAll("tr[data-set]:not([data-editing])")]
        .filter((row) => !(row.dataset.section && keptSections.has(row.dataset.section)))
        .map((row) => document.importNode(row, true));
      const oldRows = [...table.querySelectorAll("tr[data-set]")].filter(
        (row) => !preserved.includes(row) && !row.classList.contains("row-leaving"),
      );
      const rowKey = (row) =>
        row.dataset.section ||
        row.dataset.name ||
        row.children[0]?.textContent?.trim() ||
        "";
      const oldByKey = new Map();
      oldRows.forEach((row) => {
        const key = rowKey(row);
        if (key && !oldByKey.has(key)) oldByKey.set(key, row);
      });
      const freshKeys = new Set(freshRows.map((row) => rowKey(row)).filter(Boolean));
      const removed = oldRows.filter((row) => {
        const key = rowKey(row);
        return !key || !freshKeys.has(key);
      });
      const added = [];
      freshRows.forEach((row) => {
        const key = rowKey(row);
        const existing = key ? oldByKey.get(key) : null;
        if (!existing || removed.includes(existing)) {
          added.push(row);
          return;
        }
        if (!existing.isEqualNode(row)) existing.replaceWith(row);
      });
      removed.forEach((row) => {
        if (window.removeRow) {
          window.removeRow(row, {
            keepSet: true,
            after: () => window.syncEmptyLists?.(),
          });
        } else {
          row.remove();
        }
      });
      if (added.length) {
        const layout = window.captureRowLayout?.(table);
        const anchor = preserved[0] || null;
        const body = (anchor || table.querySelector("tr"))?.parentNode || table;
        added.forEach((row) => {
          if (anchor) anchor.before(row);
          else body.append(row);
        });
        if (!removed.length && layout && window.animateRowLayout) {
          window.animateRowLayout(layout, added);
        }
      }
      if (typeof window.labelHeads === "function") window.labelHeads(table);
      if (typeof window.markMarquees === "function") window.markMarquees(table);
    });
  });
}

async function refreshCardFromServer(form, options = {}) {
  const selector = formSelector(form);
  if (!selector) return null;
  let response;
  try {
    response = await fetch(window.location.pathname + window.location.search, {
      credentials: "same-origin",
      headers: { Accept: "text/html" },
      cache: "no-store",
    });
  } catch {
    return null;
  }
  if (!response.ok) return null;
  let doc;
  try {
    doc = new DOMParser().parseFromString(await response.text(), "text/html");
  } catch {
    return null;
  }
  const replacement = doc.querySelector(selector);
  if (!replacement || !form.parentNode) return null;
  const next = document.importNode(replacement, true);
  for (const extraSelector of options.extras || []) {
    const extra = doc.querySelector(extraSelector);
    if (!extra) continue;
    const existing = document.querySelector(extraSelector);
    const cloned = document.importNode(extra, true);
    if (existing) {
      if (typeof existing._cleanup === "function") existing._cleanup();
      existing.replaceWith(cloned);
    } else {
      const main = document.querySelector("main");
      if (!main) continue;
      const title = main.querySelector(":scope > .page-title");
      if (title) title.after(cloned);
      else main.prepend(cloned);
    }
  }
  const csrfMeta = doc.querySelector('meta[name="ezui-csrf"]');
  const currentMeta = document.querySelector('meta[name="ezui-csrf"]');
  if (csrfMeta && currentMeta && csrfMeta.content) currentMeta.content = csrfMeta.content;
  if (typeof window.settleRowAnimations === "function") {
    await window.settleRowAnimations(form);
  }
  if (!form.isConnected) return null;
  form.replaceWith(next);
  if (options.syncCards) syncPeerCardRows(doc, next);
  document.dispatchEvent(
    new CustomEvent("ezui:card-refreshed", {
      detail: { form: next, previous: form, selector },
    }),
  );
  if (typeof window.syncEmptyLists === "function") window.syncEmptyLists();
  return next;
}

function showApplicationRetry(form, data) {
  if (!form) return;
  const previous = form.dataset.applicationPending;
  const retryAction = data.recovery_incomplete
    ? null
    : data.retry || (previous !== "inspection" ? previous : null);
  form.dataset.applicationPending = retryAction || "inspection";
  if (form.classList.contains("immediate")) {
    form.querySelectorAll("input, select, textarea, button").forEach((el) => {
      el.disabled = true;
    });
  } else {
    form
      .querySelectorAll(
        '[data-draft-save], [data-draft-cancel], [data-confirm-del], [data-kid-delete], [data-kid-mode] button[data-mode], [data-field-edit], [data-field-save], [data-field-cancel]',
      )
      .forEach((button) => {
        button.disabled = true;
      });
  }
  form.querySelector("[data-application-retry]")?.remove();
  const notice = document.createElement("div");
  notice.dataset.applicationRetry = "1";
  const message = document.createElement("p");
  message.textContent = typeof trMsg === "function" ? trMsg(data.error) : data.error || "";
  if (retryAction) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.textContent = t("common.retry_application");
    retry.addEventListener("click", () => {
      void submitApplication(form);
    });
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
  if (samePage) {
    if (next.hash && next.hash !== window.location.hash) {
      history.replaceState(null, "", next.pathname + next.search + next.hash);
    }
    window.location.reload();
    return;
  }
  window.location.href = next.href;
}

function showActionToast(message) {
  if (typeof window.toast === "function") window.toast(message);
}

function rememberActionToast(message) {
  if (typeof window.rememberToast === "function") window.rememberToast(message);
}

async function performSubmit(form, body, action, options = {}) {
  if (form) form.dataset.submitting = "1";
  uiActionBegin();
  document.dispatchEvent(new CustomEvent("ezui:save-start", { detail: { form } }));
  let navigated = false;
  let ok = false;
  try {
    let response = null;
    let data = null;
    try {
      response = await fetch(action, {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
      });
      const text = await response.text();
      try {
        data = text ? JSON.parse(text) : null;
        if (!data) data = { ok: false, error: t("common.save_failed") };
      } catch {
        data = { ok: false, error: text.slice(0, 280) || t("common.save_failed") };
        if (response.ok || ![400, 403, 503].includes(response.status)) data.unknown = true;
      }
    } catch {
      data = { ok: false, error: t("common.save_failed"), unknown: true };
    }
    const succeeded = response?.ok && data?.ok;
    if (succeeded) {
      ok = true;
      const stay =
        options.stay || (!options.refresh && typeof options.onSuccess === "function");
      if (options.refresh) {
        const target = samePageRedirect(data.redirect);
        if (target.same) {
          if (typeof options.beforeRefresh === "function") await options.beforeRefresh(data);
          const next = await refreshCardFromServer(form, options);
          if (next) {
            if (target.next !== target.here) history.replaceState(null, "", target.target);
            if (form) form.dataset.submitting = "";
            if (typeof options.onSuccess === "function") await options.onSuccess(data);
            if (!options.noToast) {
              showActionToast(data.message || options.successMessage || t("common.changes_saved"));
            }
            return data;
          }
        }
        if (form) form.dataset.submitting = "";
        rememberActionToast(data.message || options.successMessage || t("common.changes_saved"));
        navigated = true;
        followSave(data.redirect || window.location.href);
        return data;
      }
      if (stay) {
        const target = samePageRedirect(data.redirect);
        if (!target.same) {
          if (!options.noToast) {
            rememberActionToast(data.message || options.successMessage || t("common.changes_saved"));
          }
          navigated = true;
          followSave(target.href || data.redirect);
          return data;
        }
        if (typeof options.onSuccess === "function") await options.onSuccess(data);
        if (form) form.dataset.submitting = "";
        if (target.next !== target.here) history.replaceState(null, "", target.target);
        if (!options.noToast) {
          showActionToast(data.message || options.successMessage || t("common.changes_saved"));
        }
        return data;
      }
      if (form) form.dataset.submitting = "1";
      if (!options.noToast) {
        rememberActionToast(data.message || options.successMessage || t("common.changes_saved"));
      }
      navigated = true;
      followSave(data.redirect || window.location.href);
      return data;
    }
    if (form) form.dataset.submitting = "";
    const failure = data || { ok: false, error: t("common.save_failed") };
    const handled = (await options.onFailure?.(failure)) === true;
    if (!handled) {
      if (!options.noToast) showActionToast(failure.error || t("common.save_failed"));
      if (form && (failure.saved || failure.recovery_incomplete)) {
        showApplicationRetry(form, failure);
      }
    }
    return null;
  } finally {
    document.dispatchEvent(
      new CustomEvent("ezui:save-end", { detail: { form, ok } }),
    );
    if (!navigated) uiActionEnd();
  }
}

function actionFields(form, fields) {
  const body = new FormData();
  body.set(
    "csrf",
    form?.querySelector('[name="csrf"]')?.value ||
      document.querySelector('meta[name="ezui-csrf"]')?.content ||
      "",
  );
  Object.entries(fields || {}).forEach(([key, value]) => {
    if (Array.isArray(value)) value.forEach((item) => body.append(key, String(item)));
    else if (value !== undefined && value !== null) body.set(key, String(value));
  });
  return body;
}

async function submitAction(form, action, fields = {}, options = {}) {
  if (form?.dataset.submitting === "1" || form?.dataset.applicationPending) return null;
  if (!options.applicationOnly && typeof window.adblockSaveBlocked === "function") {
    if (window.adblockSaveBlocked(form)) return null;
  }
  if (options.waitMessage) showActionToast(options.waitMessage);
  return performSubmit(form, actionFields(form, fields), action, options);
}

async function submitApplication(form) {
  if (!form || form.dataset.submitting === "1") return null;
  const action = form.dataset.applicationPending;
  if (!action) return null;
  form.querySelector("[data-application-retry]")?.remove();
  return performSubmit(form, actionFields(form, {}), action, {
    applicationOnly: true,
    noToast: true,
    onFailure: async (data) => {
      showApplicationRetry(form, data);
      return true;
    },
  });
}

window.submitAction = submitAction;
window.submitApplication = submitApplication;
window.refreshCardFromServer = refreshCardFromServer;

function actionFailureRefresh(form) {
  return async (data) => {
    if (!form) return false;
    if (data?.saved || data?.recovery_incomplete) return false;
    const next = await refreshCardFromServer(form);
    if (next) return false;
    rememberActionToast(data?.error || t("common.save_failed"));
    window.location.reload();
    return true;
  };
}

window.actionFailureRefresh = actionFailureRefresh;
