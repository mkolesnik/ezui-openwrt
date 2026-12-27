const SSH_KEY_LIST = "[data-ssh-keys]";
const SSH_KEY_TEMPLATE = "template[data-ssh-key-template]";
const SSH_ADD_DRAFT_KEY = "ezui-ssh-add-draft";

const SSH_PRESET_SECONDS = (() => {
  const presets = {};
  for (let days = 0; days <= 7; days += 1) {
    for (const hours of [0, 1, 2, 4, 8, 12]) {
      if (!days && !hours) continue;
      const label = (days ? `${days}d` : "") + (hours ? `${hours}h` : "");
      presets[label] = days * 86400 + hours * 3600;
    }
  }
  return presets;
})();

let keyRowSeq = 0;

function keyNow() {
  return window.routerNowSeconds();
}

function keyFormatRemaining(total) {
  if (total <= 0) return t("settings.ssh_expiring");
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const d = t("time.day_short");
  const h = t("time.hour_short");
  const m = t("time.minute_short");
  const s = t("time.second_short");
  if (days > 0) return `${days}${d} ${String(hours).padStart(2, "0")}${h}`;
  if (hours > 0) return `${hours}${h} ${String(minutes).padStart(2, "0")}${m}`;
  return `${String(minutes).padStart(2, "0")}${m} ${String(seconds).padStart(2, "0")}${s}`;
}

function keyFormatDateTime(seconds) {
  const date = new Date(Number(seconds) * 1000);
  try {
    return date.toLocaleString(document.documentElement.lang || undefined, {
      year: "numeric",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return date.toISOString();
  }
}

function keyDisplayComment(value) {
  const chars = Array.from(String(value || ""));
  return chars.length > 200 ? `${chars.slice(0, 199).join("")}…` : chars.join("");
}

function keyShortFp(fp) {
  return fp.length <= 21 ? fp : `${fp.slice(0, 20)}…`;
}

function keyRows(form) {
  return [...(form?.querySelectorAll(`${SSH_KEY_LIST} > li[data-set]`) || [])];
}

function keyRowTitle(row) {
  const comment = row.dataset.keyComment || "";
  if (comment) return keyDisplayComment(comment);
  const type = row.dataset.keyType || "";
  const fp = row.dataset.keyFp || "";
  if (type && fp) return `${type} · ${keyShortFp(fp)}`;
  if (type) return type;
  return t("settings.key_no_comment");
}

function keyRowSpecial(row) {
  return row.dataset.keySpecial === "1";
}

function keyRowEnabled(row) {
  return !!row.querySelector("[data-key-enabled]")?.checked;
}

function keyTemplateRow(form) {
  const tpl = form.querySelector(SSH_KEY_TEMPLATE);
  return tpl?.content?.firstElementChild?.cloneNode(true) || null;
}

function ensureKeyRowIds(row) {
  const panel = row.querySelector("[data-key-expiry-panel]");
  const text = row.querySelector("[data-key-text]");
  if (panel && !panel.id) panel.id = `ssh-key-expiry-${++keyRowSeq}`;
  if (text && !text.id) text.id = `ssh-key-text-${++keyRowSeq}`;
  const clock = row.querySelector("[data-key-clock]");
  if (clock && panel) clock.setAttribute("aria-controls", panel.id);
  const disc = row.querySelector("[data-key-disclosure]");
  if (disc && text) disc.setAttribute("aria-controls", text.id);
}

function keyStateFromRow(row) {
  return {
    index: Number(row.dataset.keyIndex || 0),
    fp: row.dataset.keyFp || "",
    comment: row.dataset.keyComment || "",
    type: row.dataset.keyType || "",
    options: row.dataset.keyOptions || "",
    blob: row.dataset.keyBlob || "",
    special: row.dataset.keySpecial === "1",
    savedExpiry: Number(row.dataset.keyExpiry || 0),
    enabled: keyRowEnabled(row),
  };
}

function keyStateFromServer(key) {
  return {
    index: key.index,
    fp: key.fingerprint || "",
    comment: key.comment || "",
    type: key.key_type || "",
    options: key.options || "",
    blob: key.blob || "",
    special: !!key.special,
    savedExpiry: Number(key.expires_at || 0),
    enabled: key.enabled !== false,
  };
}

function keyActiveExpiry(row) {
  if (!keyRowEnabled(row)) return 0;
  return Number(row.dataset.keyExpiry || 0);
}

function syncKeyPresetRadios(row) {
  const daysInputs = [...row.querySelectorAll("[data-key-days]")];
  const hourInputs = [...row.querySelectorAll("[data-key-hours]")];
  if (!daysInputs.length || !hourInputs.length) return;
  const hours0 = hourInputs.find((input) => input.value === "0");
  const days = daysInputs.find((input) => input.checked);
  const zeroDays = !days || days.value === "0";
  if (hours0) hours0.disabled = zeroDays;
  if (zeroDays && hours0?.checked) {
    const one = hourInputs.find((input) => input.value === "1") || hourInputs[0];
    if (one) one.checked = true;
  }
}

function keyPresetSelection(row) {
  const daysInputs = [...row.querySelectorAll("[data-key-days]")];
  const hourInputs = [...row.querySelectorAll("[data-key-hours]")];
  if (!daysInputs.length || !hourInputs.length) return;
  let days = daysInputs.find((input) => input.checked)?.value;
  let hours = hourInputs.find((input) => input.checked)?.value;
  if (!days && !hours) {
    days = "0";
    hours = "1";
  }
  daysInputs.forEach((input) => {
    input.checked = input.value === days;
  });
  hourInputs.forEach((input) => {
    input.checked = input.value === hours;
  });
  syncKeyPresetRadios(row);
}

function keySelectedPreset(row) {
  const days = Number(row.querySelector("[data-key-days]:checked")?.value || 0);
  const hours = Number(row.querySelector("[data-key-hours]:checked")?.value || 0);
  if (!days && !hours) return "";
  return (days ? `${days}d` : "") + (hours ? `${hours}h` : "");
}

function syncKeyCountdown(row) {
  const active = keyActiveExpiry(row);
  const clock = row.querySelector("[data-key-clock]");
  const countdown = row.querySelector("[data-key-countdown]");
  if (clock) {
    clock.classList.toggle("active", active > 0);
    clock.title = active > 0 ? t("settings.ssh_temp_active") : t("settings.ssh_enable_temporarily");
  }
  if (countdown) {
    countdown.textContent = active > 0 ? keyFormatRemaining(Math.ceil(active - keyNow())) : "";
  }
}

function syncKeyRow(row) {
  const form = row.closest("form");
  const enabled = keyRowEnabled(row);
  row.classList.toggle("is-disabled", !enabled);
  const toggle = row.querySelector(".ssh-key-toggle");
  if (toggle) toggle.title = enabled ? t("settings.ssh_disable_key") : t("settings.ssh_enable_key");
  const box = row.querySelector("[data-key-enabled]");
  if (box) box.setAttribute("aria-label", t("settings.key_toggle_aria"));
  const title = row.querySelector("[data-key-title]");
  if (title && !row.querySelector(".ssh-key-title-input")) title.textContent = keyRowTitle(row);
  syncKeyCountdown(row);
  const panel = row.querySelector("[data-key-expiry-panel]");
  if (panel) {
    const saved = Number(row.dataset.keyExpiry || 0);
    const summary = row.querySelector("[data-key-expiry-summary]");
    const cancelWrap = row.querySelector("[data-key-expiry-cancel-wrap]");
    const cancelBtn = row.querySelector("[data-key-cancel-timer]");
    const expiryForm = row.querySelector("[data-key-expiry-form]");
    if (summary && cancelWrap && expiryForm) {
      if (saved > 0) {
        summary.classList.remove("hidden");
        cancelWrap.classList.remove("hidden");
        expiryForm.classList.add("hidden");
        if (cancelBtn) cancelBtn.classList.remove("hidden");
        summary.textContent = t("settings.ssh_enabled_until", { time: keyFormatDateTime(saved) });
      } else {
        summary.classList.add("hidden");
        cancelWrap.classList.add("hidden");
        expiryForm.classList.remove("hidden");
        keyPresetSelection(row);
      }
    }
    const lastNote = row.querySelector("[data-key-expiry-last-note]");
    if (lastNote) {
      const loginEnabled = keyRows(form).filter((item) => !keyRowSpecial(item) && keyRowEnabled(item));
      const last = enabled && !keyRowSpecial(row) && loginEnabled.length === 1 && loginEnabled[0] === row;
      lastNote.classList.toggle("hidden", !(last && saved > 0));
    }
  }
}

function syncKeyWarnings(form) {
  const wrap = form.querySelector("[data-key-warning-wrap]");
  const note = form.querySelector("[data-key-warning-note]");
  const rows = keyRows(form);
  const loginRows = rows.filter((row) => !keyRowSpecial(row));
  const enabled = loginRows.filter(keyRowEnabled);
  let message = "";
  if (enabled.length === 1 && keyActiveExpiry(enabled[0]) > 0) {
    message = t("settings.key_timer_warning");
  } else if (rows.length > 0 && enabled.length === 0) {
    message = t("settings.key_none_enabled_warning");
  }
  if (wrap) wrap.classList.toggle("hidden", !message);
  if (note) {
    if (!message) {
      note.classList.add("hidden");
      note.textContent = "";
    } else {
      note.textContent = message;
    }
  }
  rows.forEach(syncKeyRow);
}

function syncKeyEmpty(form) {
  const empty = form.querySelector("[data-ssh-empty]");
  if (empty) empty.classList.toggle("hidden", keyRows(form).length > 0);
}

function applyKeyState(row, key) {
  row.dataset.keyIndex = String(key.index ?? "");
  row.dataset.keyFp = key.fp || "";
  row.dataset.keyComment = key.comment || "";
  row.dataset.keyType = key.type || "";
  row.dataset.keyOptions = key.options || "";
  row.dataset.keySpecial = key.special ? "1" : "0";
  row.dataset.keyExpiry = String(key.savedExpiry || 0);
  row.dataset.keyBlob = key.blob || "";
  delete row.dataset.keyArmed;
  const box = row.querySelector("[data-key-enabled]");
  if (box) box.checked = key.enabled !== false;
  const typeChip = row.querySelector("[data-key-type]");
  if (typeChip) {
    typeChip.textContent = row.dataset.keyType || "";
    typeChip.classList.toggle("hidden", !row.dataset.keyType);
  }
  const optionsChip = row.querySelector("[data-key-options]");
  if (optionsChip) {
    optionsChip.textContent = row.dataset.keyOptions || "";
    optionsChip.classList.toggle("hidden", !row.dataset.keyOptions);
  }
  const blob = row.querySelector("[data-key-blob]");
  if (blob) blob.textContent = row.dataset.keyBlob || "";
  const disc = row.querySelector("[data-key-disclosure]");
  const text = row.querySelector("[data-key-text]");
  if (text) window.setShown(text, false, false);
  if (disc) {
    disc.textContent = ">";
    disc.setAttribute("aria-expanded", "false");
    disc.setAttribute("aria-label", t("settings.ssh_show_key"));
  }
  const clock = row.querySelector("[data-key-clock]");
  const panel = row.querySelector("[data-key-expiry-panel]");
  if (panel) window.setShown(panel, false, false);
  if (clock) clock.setAttribute("aria-expanded", "false");
  const title = row.querySelector("[data-key-title]");
  if (title) title.classList.remove("hidden");
  const oldInput = row.querySelector(".ssh-key-title-input");
  if (oldInput) oldInput.remove();
  ensureKeyRowIds(row);
  syncKeyRow(row);
}

function renderKeyRows(form, keys) {
  const list = form.querySelector(SSH_KEY_LIST);
  if (!list) return;
  const oldRows = [...list.querySelectorAll(":scope > li[data-set]")].filter(
    (row) => !row.classList.contains("row-leaving"),
  );
  const oldByIdentity = new Map();
  const oldSeen = new Map();
  oldRows.forEach((row) => {
    const fp = row.dataset.keyFp || "";
    const occurrence = oldSeen.get(fp) || 0;
    oldSeen.set(fp, occurrence + 1);
    oldByIdentity.set(`${fp}#${occurrence}`, row);
  });
  const layout = window.captureRowLayout?.(list);
  const matched = new Set();
  const targetRows = [];
  const newRows = [];
  const targetSeen = new Map();
  keys.forEach((key) => {
    const fp = key.fp || "";
    const occurrence = targetSeen.get(fp) || 0;
    targetSeen.set(fp, occurrence + 1);
    const identity = `${fp}#${occurrence}`;
    const existing = oldByIdentity.get(identity);
    if (existing) {
      matched.add(existing);
      applyKeyState(existing, key);
      targetRows.push(existing);
      return;
    }
    const row = keyTemplateRow(form);
    if (!row) return;
    applyKeyState(row, key);
    targetRows.push(row);
    newRows.push(row);
  });
  const removed = oldRows.filter((row) => !matched.has(row));
  removed.forEach((row) => {
    if (window.removeRow) window.removeRow(row);
    else row.remove();
  });
  newRows.forEach((row) => {
    const index = targetRows.indexOf(row);
    const anchor = targetRows.slice(index + 1).find((item) => item.isConnected) || null;
    if (anchor) list.insertBefore(row, anchor);
    else list.append(row);
  });
  if (!removed.length && newRows.length && layout && window.animateRowLayout) {
    window.animateRowLayout(layout, newRows);
  }
}

function keyPanel(row) {
  return row.querySelector("[data-key-expiry-panel]");
}

function closeKeyPanel(row) {
  const panel = keyPanel(row);
  if (panel) window.setShown(panel, false, true);
  row.querySelector("[data-key-clock]")?.setAttribute("aria-expanded", "false");
  const cancel = row.querySelector("[data-key-cancel-timer]");
  if (cancel?.dataset.armed) {
    delete cancel.dataset.armed;
    cancel.classList.remove("armed");
    cancel.title = t("settings.key_timer_remove");
    cancel.setAttribute("aria-label", t("settings.key_timer_remove"));
  }
}

function setDisclosure(row, open) {
  const text = row.querySelector("[data-key-text]");
  const disc = row.querySelector("[data-key-disclosure]");
  if (text) window.setShown(text, open, true);
  if (disc) {
    disc.textContent = open ? "∨" : ">";
    disc.setAttribute("aria-expanded", String(open));
    disc.setAttribute("aria-label", open ? t("settings.ssh_hide_key") : t("settings.ssh_show_key"));
  }
}

function setKeyRowBusy(row, busy) {
  if (!row) return;
  row.dataset.keyBusy = busy ? "1" : "0";
  row
    .querySelectorAll(
      "[data-key-enabled], [data-key-clock], [data-key-expiry-start], [data-key-cancel-timer], [data-key-expiry-close], [data-row-del]",
    )
    .forEach((control) => {
      control.disabled = busy;
    });
}

async function keyImmediateAction(form, row, fields) {
  if (!form || row?.dataset.keyBusy === "1") return false;
  const payload = {
    action: fields.action,
    index: row?.dataset.keyIndex || "",
    fingerprint: row?.dataset.keyFp || "",
    version: form.querySelector("input[name='keys_version']")?.value || "",
  };
  if (fields.preset) payload.preset = fields.preset;
  if (fields.confirmLast) payload.confirm_last = "1";
  if (fields.line) payload.line = fields.line;
  if (fields.comment !== undefined) payload.comment = fields.comment;
  setKeyRowBusy(row, true);
  try {
    const data = await window.submitAction(null, "/settings/keys/action", payload, {
      stay: true,
      noToast: true,
      onSuccess: async (result) => {
        const version = form.querySelector("input[name='keys_version']");
        if (version && result.ssh_keys_version) version.value = result.ssh_keys_version;
        if (fields.rerender) {
          renderKeyRows(form, (result.keys || []).map(keyStateFromServer));
        } else if (row) {
          const target = (result.keys || []).find(
            (key) =>
              Number(key.index) === Number(row.dataset.keyIndex) &&
              String(key.fingerprint || "") === String(row.dataset.keyFp || ""),
          );
          if (target) applyKeyState(row, keyStateFromServer(target));
        }
        if (fields.success) window.toast(fields.success);
        syncKeyWarnings(form);
        syncKeyEmpty(form);
      },
      onFailure: (failure) => {
        window.toast(failure?.error || t("common.save_failed"));
        return true;
      },
    });
    return !!data;
  } finally {
    setKeyRowBusy(row, false);
  }
}

async function handleImmediateKeyToggle(form, row, box) {
  const enabled = box.checked;
  if (!enabled) {
    const others = keyRows(form).filter(
      (other) => other !== row && !keyRowSpecial(other) && keyRowEnabled(other),
    );
    const last = !keyRowSpecial(row) && others.length === 0;
    if (last && !row.dataset.keyArmed) {
      box.checked = true;
      row.dataset.keyArmed = "1";
      window.clearTimeout(row._keyArmTimer);
      row._keyArmTimer = window.setTimeout(() => {
        if (!row.isConnected) return;
        delete row.dataset.keyArmed;
      }, 5000);
      window.toast(t("settings.key_last_disable_confirm"));
      syncKeyWarnings(form);
      return;
    }
    delete row.dataset.keyArmed;
    window.clearTimeout(row._keyArmTimer);
    const ok = await keyImmediateAction(form, row, {
      action: "disable",
      confirmLast: last,
      success: t("settings.key_disabled_toast"),
    });
    if (!ok) {
      box.checked = true;
      syncKeyWarnings(form);
    }
    return;
  }
  delete row.dataset.keyArmed;
  window.clearTimeout(row._keyArmTimer);
  const ok = await keyImmediateAction(form, row, {
    action: "enable",
    success: t("settings.key_enabled_toast"),
  });
  if (!ok) {
    box.checked = false;
    syncKeyWarnings(form);
  }
}

async function handleImmediateStartTimer(form, button) {
  const row = button.closest("li[data-set]");
  if (!row || row.dataset.keyBusy === "1") return;
  const preset = keySelectedPreset(row);
  if (!preset || !SSH_PRESET_SECONDS[preset]) return;
  await keyImmediateAction(form, row, {
    action: "timer",
    preset,
    success: t("settings.ssh_timer_set_toast"),
  });
}

async function handleImmediateCancelTimer(form, button) {
  const row = button.closest("li[data-set]");
  if (!row || row.dataset.keyBusy === "1") return;
  disarmKeyButtons(
    form,
    "[data-key-cancel-timer]",
    t("settings.key_timer_remove"),
    button,
  );
  if (!armButton(button, t("settings.ssh_timer_delete_armed"), t("settings.key_timer_remove"))) {
    button.setAttribute("aria-label", t("settings.ssh_timer_delete_armed"));
    return;
  }
  disarmButton(button, t("settings.key_timer_remove"));
  button.setAttribute("aria-label", t("settings.key_timer_remove"));
  const ok = await keyImmediateAction(form, row, {
    action: "cancel_timer",
    success: t("settings.ssh_timer_removed_toast"),
  });
  if (!ok) syncKeyWarnings(form);
}

function startTitleEdit(form, row, title) {
  if (row.dataset.keyBusy === "1" || row.querySelector(".ssh-key-title-input")) return;
  const original = row.dataset.keyComment || "";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "ssh-key-title-input";
  input.value = original;
  input.maxLength = 200;
  input.placeholder = t("settings.ssh_comment_placeholder");
  input.setAttribute("aria-label", t("settings.ssh_comment_aria"));
  const measure = (value) => {
    const mirror = document.createElement("span");
    mirror.className = "ssh-key-title measuring";
    mirror.textContent = value || " ";
    title.before(mirror);
    const width = mirror.getBoundingClientRect().width;
    mirror.remove();
    return width;
  };
  input.style.width = `${Math.max(measure(original) + 2, 16)}px`;
  const startEdit = () => {
    title.classList.add("hidden");
    title.after(input);
    input.focus();
    input.select();
  };
  if (window.animateEdit) window.animateEdit(row, startEdit, { height: false });
  else startEdit();
  let done = false;
  const finish = () => {
    if (done || !input.isConnected) return false;
    done = true;
    const endEdit = () => {
      input.remove();
      title.classList.remove("hidden");
    };
    if (window.animateEdit) window.animateEdit(row, endEdit, { height: false });
    else endEdit();
    return true;
  };
  const cancel = () => {
    if (finish()) requestAnimationFrame(() => title.focus());
  };
  const commit = async () => {
    const value = input.value.trim();
    if (!finish()) return;
    await keyImmediateAction(form, row, {
      action: "comment",
      comment: value,
      success: t("common.changes_saved"),
    });
  };
  input.addEventListener("input", () => {
    input.style.width = `${Math.max(measure(input.value) + 2, 16)}px`;
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void commit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      cancel();
    }
  });
  input.addEventListener("blur", cancel);
}

function resetAddForm(form) {
  const open = form.querySelector("[data-ssh-add-open]");
  const addForm = form.querySelector("[data-ssh-add-form]");
  const input = form.querySelector("[data-ssh-add-input]");
  if (!open || !addForm || !input) return;
  const area = addForm.closest(".ssh-add-area") || addForm.parentElement;
  const apply = () => {
    addForm.classList.add("hidden");
    open.classList.remove("hidden");
    input.classList.remove("bad");
    input.value = "";
    try {
      sessionStorage.removeItem(SSH_ADD_DRAFT_KEY);
    } catch {
      /* ignore */
    }
  };
  if (window.animateEdit) window.animateEdit(area, apply);
  else apply();
}

function rememberAddDraft(input) {
  try {
    const value = input.value;
    if (value.length > 16384 || /PRIVATE KEY|PuTTY-User-Key-File/i.test(value)) {
      sessionStorage.removeItem(SSH_ADD_DRAFT_KEY);
    } else if (value) {
      sessionStorage.setItem(SSH_ADD_DRAFT_KEY, value);
    } else {
      sessionStorage.removeItem(SSH_ADD_DRAFT_KEY);
    }
  } catch {
    /* ignore */
  }
}

function showAddForm(form) {
  const open = form.querySelector("[data-ssh-add-open]");
  const addForm = form.querySelector("[data-ssh-add-form]");
  const input = form.querySelector("[data-ssh-add-input]");
  if (!open || !addForm || !input) return;
  const area = addForm.closest(".ssh-add-area") || addForm.parentElement;
  const apply = () => {
    open.classList.add("hidden");
    addForm.classList.remove("hidden");
    if (!input.value) {
      try {
        const draft = sessionStorage.getItem(SSH_ADD_DRAFT_KEY) || "";
        if (draft && !/PRIVATE KEY|PuTTY-User-Key-File/i.test(draft) && draft.length <= 16384) {
          input.value = draft;
        }
      } catch {
        /* ignore */
      }
    }
  };
  if (window.animateEdit) window.animateEdit(area, apply);
  else apply();
  input.focus();
}

async function addImmediateKeys(form) {
  if (form.dataset.keyAddBusy === "1") return;
  const input = form.querySelector("[data-ssh-add-input]");
  if (!input) return;
  const controls = [
    input,
    form.querySelector("[data-ssh-add-save]"),
    form.querySelector("[data-ssh-add-cancel]"),
  ].filter(Boolean);
  const lines = input.value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
  if (!lines.length) {
    input.classList.add("bad");
    window.toast(t("table.public_key"));
    return;
  }
  form.dataset.keyAddBusy = "1";
  controls.forEach((control) => {
    control.disabled = true;
  });
  try {
    const ok = await keyImmediateAction(form, null, {
      action: "add",
      line: lines.join("\n"),
      success: t("common.changes_saved"),
      rerender: true,
    });
    if (!ok) return;
    resetAddForm(form);
    syncKeyEmpty(form);
    form
      .querySelector(`${SSH_KEY_LIST} > li[data-set]:last-child`)
      ?.scrollIntoView({ block: "nearest" });
  } finally {
    delete form.dataset.keyAddBusy;
    controls.forEach((control) => {
      control.disabled = false;
    });
  }
}

function armButton(button, armedTitle, resetTitle) {
  const now = Date.now();
  const armed = Number(button.dataset.armed || 0);
  if (armed && now - armed < 5000) return true;
  button.dataset.armed = String(now);
  button.classList.add("armed");
  button.title = armedTitle;
  window.clearTimeout(button._armTimer);
  button._armTimer = window.setTimeout(() => {
    if (!button.isConnected) return;
    delete button.dataset.armed;
    button.classList.remove("armed");
    button.title = resetTitle;
  }, 5000);
  return false;
}

function disarmButton(button, resetTitle) {
  delete button.dataset.armed;
  button.classList.remove("armed");
  button.title = resetTitle;
  window.clearTimeout(button._armTimer);
}

function disarmKeyButtons(form, selector, label, except) {
  form.querySelectorAll(selector).forEach((button) => {
    if (button === except) return;
    disarmButton(button, label);
    button.setAttribute("aria-label", label);
  });
}

function isLastEnabledLoginKey(form, row) {
  if (keyRowSpecial(row) || !keyRowEnabled(row)) return false;
  return keyRows(form).every((other) => other === row || keyRowSpecial(other) || !keyRowEnabled(other));
}

async function handleImmediateKeyDelete(form, button) {
  const row = button.closest("li[data-set]");
  if (!row) return;
  const last = isLastEnabledLoginKey(form, row);
  disarmKeyButtons(form, "[data-row-del]", t("common.delete"), button);
  if (!armButton(button, t("settings.ssh_delete_armed_title"), t("common.delete"))) {
    if (last) window.toast(t("settings.key_last_delete_confirm"));
    button.setAttribute("aria-label", t("settings.ssh_delete_armed_aria"));
    return;
  }
  disarmButton(button, t("common.delete"));
  button.setAttribute("aria-label", t("common.delete"));
  const ok = await keyImmediateAction(form, row, {
    action: "delete",
    confirmLast: last,
    success: t("common.changes_saved"),
    rerender: true,
  });
  if (!ok) syncKeyWarnings(form);
}

function bindKeyList(form) {
  form.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const disc = target.closest("[data-key-disclosure]");
    if (disc) {
      const row = disc.closest("li[data-set]");
      if (!row) return;
      setDisclosure(row, disc.getAttribute("aria-expanded") !== "true");
      return;
    }
    const clock = target.closest("[data-key-clock]");
    if (clock) {
      const row = clock.closest("li[data-set]");
      if (row?.dataset.keyBusy === "1") return;
      const panel = row && keyPanel(row);
      if (!row || !panel) return;
      if (clock.getAttribute("aria-expanded") !== "true") {
        syncKeyRow(row);
        window.setShown(panel, true, true);
        clock.setAttribute("aria-expanded", "true");
      } else {
        closeKeyPanel(row);
      }
      return;
    }
    const close = target.closest("[data-key-expiry-close]");
    if (close) {
      const row = close.closest("li[data-set]");
      if (!row) return;
      closeKeyPanel(row);
      row.querySelector("[data-key-clock]")?.focus();
      return;
    }
    const cancelTimer = target.closest("[data-key-cancel-timer]");
    if (cancelTimer) {
      void handleImmediateCancelTimer(form, cancelTimer);
      return;
    }
    const startTimer = target.closest("[data-key-expiry-start]");
    if (startTimer) {
      void handleImmediateStartTimer(form, startTimer);
      return;
    }
    const addOpen = target.closest("[data-ssh-add-open]");
    if (addOpen) {
      showAddForm(form);
      return;
    }
    const addCancel = target.closest("[data-ssh-add-cancel]");
    if (addCancel) {
      resetAddForm(form);
      form.querySelector("[data-ssh-add-open]")?.focus();
      return;
    }
    const addSave = target.closest("[data-ssh-add-save]");
    if (addSave) {
      void addImmediateKeys(form);
      return;
    }
    const remove = target.closest("[data-row-del]");
    if (remove) {
      void handleImmediateKeyDelete(form, remove);
      return;
    }
    const title = target.closest("[data-key-title]");
    if (title) {
      const row = title.closest("li[data-set]");
      if (row) startTitleEdit(form, row, title);
    }
  });

  form.addEventListener("change", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.matches("[data-key-enabled]")) {
      const row = target.closest("li[data-set]");
      if (row && row.dataset.keyBusy !== "1") void handleImmediateKeyToggle(form, row, target);
      return;
    }
    if (target.matches("[data-key-days], [data-key-hours]")) {
      const row = target.closest("li[data-set]");
      if (row) syncKeyPresetRadios(row);
      return;
    }
  });

  form.addEventListener("input", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.matches("[data-ssh-add-input]")) {
      target.classList.remove("bad");
      rememberAddDraft(target);
    }
  });

  form.addEventListener("keydown", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.matches("[data-key-title]") && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      const row = target.closest("li[data-set]");
      if (row) startTitleEdit(form, row, target);
      return;
    }
    if (target.matches("[data-ssh-add-input]") && event.key === "Escape") {
      event.preventDefault();
      resetAddForm(form);
      form.querySelector("[data-ssh-add-open]")?.focus();
    }
  });
}

async function submitGeneralAction(form, action, fields, onSuccess) {
  return window.submitAction(
    form,
    "/settings/general/action",
    { action, ...fields },
    {
      waitMessage: t("common.saving_changes"),
      successMessage: t("common.changes_saved"),
      stay: true,
      onSuccess,
    },
  );
}

function submitTimeAction(fields, onSuccess) {
  return window.submitAction(timeForm, "/settings/time", fields, {
    waitMessage: t("common.saving_changes"),
    successMessage: t("settings.time_saved"),
    stay: true,
    onSuccess,
  });
}

function bindSettingToggle(form, box, action) {
  box.addEventListener("change", async () => {
    if (form.dataset.submitting === "1") {
      box.checked = !box.checked;
      window.toast(t("common.saving_changes"));
      return;
    }
    const want = box.checked;
    box.disabled = true;
    const result = await submitGeneralAction(form, action, { value: want ? "1" : "0" });
    box.disabled = !!form.dataset.applicationPending;
    if (!result && !form.dataset.applicationPending) box.checked = !want;
    if (action === "ssh") window.syncSshVisibility?.();
    if (action === "auto_update") window.syncAutoUpdateSchedule?.();
  });
}

const generalForm = document.querySelector("#general-form");
if (generalForm) {
  generalForm.querySelectorAll(`${SSH_KEY_LIST} > li[data-set]`).forEach((row) => {
    applyKeyState(row, keyStateFromRow(row));
  });
  bindKeyList(generalForm);
  syncKeyWarnings(generalForm);
  syncKeyEmpty(generalForm);
  window.setInterval(() => {
    document.querySelectorAll(`${SSH_KEY_LIST} > li[data-set]`).forEach(syncKeyCountdown);
  }, 1000);

  const hostnameField = generalForm.querySelector('[data-edit-field="hostname"]');
  if (hostnameField && hostInput) {
    window.bindFieldEdit(hostnameField, {
      capture: () => hostInput.value,
      restore: (value) => {
        if (typeof value === "string") hostInput.value = value;
        hostInput.classList.remove("bad");
        syncReadouts();
      },
      save: async () => {
        const value = hostInput.value.trim();
        const result = await submitGeneralAction(
          generalForm,
          "hostname",
          { value },
          () => {
            hostInput.value = value;
            syncReadouts();
          },
        );
        if (result) return true;
        if (generalForm.dataset.applicationPending) {
          hostInput.value = value;
          syncReadouts();
          return true;
        }
        return false;
      },
    });
  }
  generalForm.addEventListener("submit", (event) => event.preventDefault());

  ["cast_discovery", "auto_update", "trusted_rebind_domains", "ssh"].forEach((action) => {
    const box = generalForm.querySelector(`[data-setting="${action}"]`);
    if (box) bindSettingToggle(generalForm, box, action);
  });

  const sshPassword = generalForm.querySelector("#ssh-password");
  if (sshPassword) {
    let armedUntil = 0;
    let armedTimer = 0;
    const saveSshPassword = async (wanted) => {
      if (generalForm.dataset.submitting === "1") {
        sshPassword.checked = !wanted;
        window.toast(t("common.saving_changes"));
        return;
      }
      sshPassword.disabled = true;
      const result = await submitGeneralAction(generalForm, "ssh_password", {
        value: wanted ? "1" : "0",
      });
      sshPassword.disabled = !!generalForm.dataset.applicationPending;
      if (!result && !generalForm.dataset.applicationPending) {
        sshPassword.checked = !wanted;
        sshPassword.disabled = false;
      }
    };
    sshPassword.addEventListener("click", () => {
      if (sshPassword.checked) {
        armedUntil = 0;
        window.clearTimeout(armedTimer);
        void saveSshPassword(true);
        return;
      }
      const now = Date.now();
      if (now < armedUntil) {
        armedUntil = 0;
        window.clearTimeout(armedTimer);
        void saveSshPassword(false);
        return;
      }
      armedUntil = now + 5000;
      sshPassword.checked = true;
      window.toast(t("settings.ssh_password_confirm"));
      window.clearTimeout(armedTimer);
      armedTimer = window.setTimeout(() => {
        armedUntil = 0;
      }, 5000);
    });
  }

  const schedule = generalForm.querySelector("[data-auto-update-schedule]");
  if (schedule) {
    const scheduleValues = () => {
      const value = (selector) => generalForm.querySelector(selector)?.value || "";
      return {
        cadence: value("#auto-update-cadence"),
        time: value("#auto-update-time"),
        weekday: value("#auto-update-weekday"),
        month_day: value("#auto-update-month-day"),
        unit: value("#auto-update-unit"),
        interval: value("#auto-update-interval"),
      };
    };
    let savedSchedule = scheduleValues();
    const restoreSchedule = () => {
      const set = (selector, value) => {
        const field = generalForm.querySelector(selector);
        if (field) field.value = value;
      };
      set("#auto-update-cadence", savedSchedule.cadence);
      set("#auto-update-time", savedSchedule.time);
      set("#auto-update-weekday", savedSchedule.weekday);
      set("#auto-update-month-day", savedSchedule.month_day);
      set("#auto-update-unit", savedSchedule.unit);
      set("#auto-update-interval", savedSchedule.interval);
      window.syncAutoUpdateSchedule?.();
    };
    const submitSchedule = async () => {
      if (generalForm.dataset.submitting === "1") return;
      const values = scheduleValues();
      const result = await submitGeneralAction(
        generalForm,
        "auto_update_schedule",
        values,
      );
      if (result) savedSchedule = scheduleValues();
      else if (!generalForm.dataset.applicationPending) restoreSchedule();
    };
    schedule.querySelectorAll("select").forEach((select) => {
      select.addEventListener("change", () => {
        if (generalForm.dataset.submitting === "1") return;
        void submitSchedule();
      });
    });
    generalForm.querySelector("#auto-update-time")?.addEventListener("change", () => {
      if (generalForm.dataset.submitting === "1") return;
      void submitSchedule();
    });
  }
}

function resetPasswordFields(form) {
  form
    .querySelectorAll(
      'input[autocomplete="current-password"], input[autocomplete="new-password"]',
    )
    .forEach((input) => {
      input.value = "";
      input.type = "password";
      input.classList.remove("bad");
    });
  form.querySelectorAll(".bad").forEach((element) => element.classList.remove("bad"));
  paintPwRules();
}

const passwordForm = document.querySelector("#password-form");
if (passwordForm) {
  const editCard = passwordForm.querySelector("[data-password-edit-card]");
  let editShown = false;
  const syncPasswordEdit = (editing) => {
    editCard?.querySelectorAll("input, select, textarea").forEach((field) => {
      field.disabled = !editing;
    });
    if (editCard) window.setShown(editCard, editing, editShown);
    editShown = true;
  };
  passwordForm.addEventListener("submit", (event) => event.preventDefault());
  window.bindFieldEdit(passwordForm, {
    beforeEnter: () => {
      if (passwordForm.dataset.submitting === "1" || passwordForm.dataset.applicationPending) {
        window.toast(t("common.saving_changes"));
        return false;
      }
      return true;
    },
    capture: () => null,
    restore: () => resetPasswordFields(passwordForm),
    onEditingChange: syncPasswordEdit,
    validate: () => {
      const next = passwordForm.querySelector("#new-pass");
      const again = passwordForm.querySelector("#new-pass-2");
      const ok = window.passwordOk(next?.value || "");
      next?.classList.toggle("bad", !ok);
      const match = (next?.value || "") === (again?.value || "");
      again?.classList.toggle("bad", !match);
      return ok && match;
    },
    save: async () => {
      if (passwordForm.dataset.submitting === "1") return false;
      const current = passwordForm.querySelector('input[name="current"]');
      const next = passwordForm.querySelector("#new-pass");
      const data = await window.submitAction(
        passwordForm,
        "/settings/password",
        { current: current?.value || "", new: next?.value || "" },
        {
          waitMessage: t("common.saving_changes"),
          successMessage: t("settings.password_changed"),
          stay: true,
          onSuccess: () => {
            resetPasswordFields(passwordForm);
            const row = passwordForm.querySelector(".pw-current .pw-field");
            if (row && row.querySelector(".pw-empty")) {
              row.innerHTML = `<input type="password" name="current" autocomplete="current-password"><button type="button" class="icon eye" aria-label="${t("common.show_password")}">${svgIcon("eye")}</button>`;
            }
          },
        },
      );
      return !!data;
    },
  });
}

const timeForm = document.querySelector("#time-settings");
if (timeForm) {
  let savedTimeZone = zoneInput?.value || "UTC";
  let savedWeekStart = weekSelect?.value || "mon";
  const timeZoneField = timeForm.querySelector('[data-edit-field="timezone"]');
  const zoneEditor = timeZoneField
    ? window.bindFieldEdit(timeZoneField, {
        beforeEnter: () => {
          if (timeForm.dataset.submitting === "1") {
            window.toast(t("common.saving_changes"));
            return false;
          }
          return true;
        },
        capture: () => savedTimeZone,
        restore: (value) => {
          if (typeof value === "string") setTimezone(value);
          syncReadouts();
          paintClock();
        },
        save: async () => {
          if (timeForm.dataset.submitting === "1") return false;
          const wanted = zoneInput?.value || "";
          if (!wanted) {
            window.toast(t("settings.timezone_missing"));
            return false;
          }
          const result = await submitTimeAction(
            { timezone: wanted, week_start: savedWeekStart },
            () => {
              savedTimeZone = wanted;
              setTimezone(wanted);
              syncReadouts();
              paintClock();
            },
          );
          if (!result && timeForm.dataset.applicationPending) {
            savedTimeZone = wanted;
            setTimezone(wanted);
            syncReadouts();
            paintClock();
            return true;
          }
          return !!result;
        },
      })
    : null;
  timeForm.addEventListener("submit", (event) => event.preventDefault());
  if (weekSelect) {
    weekSelect.addEventListener("change", async () => {
      if (timeForm.dataset.submitting === "1") {
        weekSelect.value = savedWeekStart;
        window.toast(t("common.saving_changes"));
        return;
      }
      const wanted = weekSelect.value;
      if (wanted !== "sun" && wanted !== "mon") {
        weekSelect.value = savedWeekStart;
        window.toast(t("validation.default"));
        return;
      }
      if (wanted === savedWeekStart) return;
      weekSelect.disabled = true;
      const result = await submitTimeAction(
        { timezone: savedTimeZone, week_start: wanted },
        () => {
          savedWeekStart = wanted;
          syncReadouts();
        },
      );
      if (!result && timeForm.dataset.applicationPending) {
        savedWeekStart = wanted;
        syncReadouts();
      }
      if (!result && !timeForm.dataset.applicationPending) {
        weekSelect.value = savedWeekStart;
      }
      weekSelect.disabled = !!timeForm.dataset.applicationPending;
    });
  }
  timeForm.querySelector("#sync-time")?.addEventListener("click", async () => {
    if (timeForm.dataset.submitting === "1") return;
    const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    const matched = resolveTz(browserZone, tzCatalog);
    if (!matched) {
      window.toast(t("settings.timezone_missing"));
      return;
    }
    const week = typeof weekFromZone === "function" ? weekFromZone(matched) : "mon";
    await submitTimeAction(
      {
        timezone: matched,
        week_start: week,
        client_ms: String(Date.now()),
      },
      () => {
        savedTimeZone = matched;
        savedWeekStart = week;
        setTimezone(matched);
        if (weekSelect) weekSelect.value = week;
        zoneEditor?.close();
        syncReadouts();
        paintClock();
        refreshClock();
      },
    );
  });
}
