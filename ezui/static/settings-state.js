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
  return typeof window.routerNowSeconds === "function"
    ? window.routerNowSeconds()
    : Date.now() / 1000;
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
    kind: row.dataset.keyKind === "new" ? "new" : "existing",
    index: Number(row.dataset.keyIndex || 0),
    fp: row.dataset.keyFp || "",
    comment: row.dataset.keyComment || "",
    commentDirty: row.dataset.keyCommentDirty === "1",
    type: row.dataset.keyType || "",
    options: row.dataset.keyOptions || "",
    blob: row.dataset.keyBlob || "",
    line: row.dataset.keyLine || "",
    special: row.dataset.keySpecial === "1",
    savedExpiry: Number(row.dataset.keyExpiry || 0),
    timerChoice: row.dataset.keyTimerChoice || "",
    draftExpiry: row.dataset.keyDraftExpiry || "none",
    previewExpiry: Number(row.dataset.keyPreviewExpiry || 0),
    enabled: keyRowEnabled(row),
  };
}

function keyActiveExpiry(row) {
  if (!keyRowEnabled(row)) return 0;
  const saved = Number(row.dataset.keyExpiry || 0);
  const choice = row.dataset.keyTimerChoice || "";
  if (saved > 0) return choice === "cancel" ? 0 : saved;
  const draft = row.dataset.keyDraftExpiry || "none";
  if (draft !== "none") return Number(row.dataset.keyPreviewExpiry || 0);
  return 0;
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
  const draft = row.dataset.keyDraftExpiry || "none";
  const match = /^(?:(\d+)d)?(?:(\d+)h)?$/.exec(draft);
  let days = match && match[1] ? Number(match[1]) : 0;
  let hours = match && match[2] ? Number(match[2]) : 0;
  if (!days && !hours) {
    days = 0;
    hours = 1;
  }
  daysInputs.forEach((input) => {
    input.checked = Number(input.value) === days;
  });
  hourInputs.forEach((input) => {
    input.checked = Number(input.value) === hours;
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
    const choice = row.dataset.keyTimerChoice || "";
    const draft = row.dataset.keyDraftExpiry || "none";
    const preview = Number(row.dataset.keyPreviewExpiry || 0);
    const pendingClear = saved > 0 && choice === "cancel";
    const savedActive = saved > 0 && choice !== "cancel";
    const draftActive = saved <= 0 && draft !== "none" && preview > 0;
    const summary = row.querySelector("[data-key-expiry-summary]");
    const cancelWrap = row.querySelector("[data-key-expiry-cancel-wrap]");
    const cancelBtn = row.querySelector("[data-key-cancel-timer]");
    const expiryForm = row.querySelector("[data-key-expiry-form]");
    if (summary && cancelWrap && expiryForm) {
      if (savedActive || draftActive || pendingClear) {
        summary.classList.remove("hidden");
        cancelWrap.classList.remove("hidden");
        expiryForm.classList.add("hidden");
        if (cancelBtn) cancelBtn.classList.toggle("hidden", pendingClear);
        if (savedActive) summary.textContent = t("settings.ssh_enabled_until", { time: keyFormatDateTime(saved) });
        else if (draftActive) summary.textContent = t("settings.ssh_enabled_until", { time: keyFormatDateTime(preview) });
        else summary.textContent = t("settings.ssh_timer_will_clear");
      } else {
        summary.classList.add("hidden");
        cancelWrap.classList.add("hidden");
        expiryForm.classList.remove("hidden");
        keyPresetSelection(row);
      }
    }
    const enableNote = row.querySelector("[data-key-expiry-enable-note]");
    if (enableNote) enableNote.classList.toggle("hidden", enabled || savedActive || draftActive || pendingClear);
    const lastNote = row.querySelector("[data-key-expiry-last-note]");
    if (lastNote) {
      const loginEnabled = keyRows(form).filter((item) => !keyRowSpecial(item) && keyRowEnabled(item));
      const last = enabled && !keyRowSpecial(row) && loginEnabled.length === 1 && loginEnabled[0] === row;
      lastNote.classList.toggle("hidden", !(last && (savedActive || draftActive)));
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

function markKeysDirty(form) {
  form.dataset.keysDirty = "1";
}

function applyKeyState(row, key) {
  const kind = key.kind === "new" ? "new" : "existing";
  row.dataset.keyKind = kind;
  row.dataset.keyComment = key.comment || "";
  row.dataset.keyCommentDirty = key.commentDirty ? "1" : "0";
  row.dataset.keyType = key.type || "";
  row.dataset.keyOptions = key.options || "";
  row.dataset.keySpecial = key.special ? "1" : "0";
  const saved = Number(key.savedExpiry || 0);
  row.dataset.keyExpiry = String(saved);
  row.dataset.keyTimerChoice = key.timerChoice || (saved > 0 ? "keep" : "");
  row.dataset.keyDraftExpiry = key.draftExpiry || "none";
  row.dataset.keyPreviewExpiry = String(key.previewExpiry || 0);
  if (kind === "existing") {
    row.dataset.keyIndex = String(key.index ?? "");
    row.dataset.keyFp = key.fp || "";
    row.dataset.keyBlob = key.blob || "";
    delete row.dataset.keyLine;
  } else {
    delete row.dataset.keyIndex;
    delete row.dataset.keyFp;
    row.dataset.keyLine = key.line || "";
    row.dataset.keyBlob = key.blob || key.line || "";
  }
  delete row.dataset.keyArmed;
  delete row.dataset.deleteArmed;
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
  if (text) text.classList.add("hidden");
  if (disc) {
    disc.textContent = ">";
    disc.setAttribute("aria-expanded", "false");
    disc.setAttribute("aria-label", t("settings.ssh_show_key"));
  }
  const clock = row.querySelector("[data-key-clock]");
  const panel = row.querySelector("[data-key-expiry-panel]");
  if (panel) panel.classList.add("hidden");
  if (clock) clock.setAttribute("aria-expanded", "false");
  const expiredTitle = row.querySelector("[data-key-title]");
  if (expiredTitle) {
    expiredTitle.classList.remove("hidden");
    expiredTitle.title = t("settings.ssh_edit_comment");
  }
  const oldInput = row.querySelector(".ssh-key-title-input");
  if (oldInput) oldInput.remove();
  ensureKeyRowIds(row);
  syncKeyRow(row);
}

function renderKeyRows(form, keys) {
  const list = form.querySelector(SSH_KEY_LIST);
  if (!list) return;
  list.querySelectorAll("li[data-set]").forEach((row) => row.remove());
  keys.forEach((key) => {
    const row = keyTemplateRow(form);
    if (!row) return;
    applyKeyState(row, key);
    list.append(row);
  });
}

function parseDraftKeyLine(raw) {
  const line = String(raw || "").trim();
  const tokens = [];
  let index = 0;
  while (index < line.length) {
    while (index < line.length && /\s/.test(line[index])) index += 1;
    if (index >= line.length) break;
    const start = index;
    let quoted = false;
    while (index < line.length) {
      const ch = line[index];
      if (ch === "\\" && quoted && index + 1 < line.length) {
        index += 2;
        continue;
      }
      if (ch === '"') quoted = !quoted;
      else if (/\s/.test(ch) && !quoted) break;
      index += 1;
    }
    tokens.push({ text: line.slice(start, index), start, end: index });
  }
  const layouts = [];
  if (tokens.length >= 2) layouts.push({ keyIndex: 0, options: "" });
  if (tokens.length >= 3) layouts.push({ keyIndex: 1, options: tokens[0].text });
  for (const layout of layouts) {
    const type = tokens[layout.keyIndex].text;
    const blob = tokens[layout.keyIndex + 1].text;
    try {
      const decoded = window.atob(blob);
      if (decoded.length < 5) continue;
      const n = (decoded.charCodeAt(0) << 24) | (decoded.charCodeAt(1) << 16) | (decoded.charCodeAt(2) << 8) | decoded.charCodeAt(3);
      if (n <= 0 || n >= decoded.length - 4) continue;
      if (decoded.slice(4, 4 + n) !== type) continue;
      let comment = line.slice(tokens[layout.keyIndex + 1].end).trim();
      comment = comment.replace(/\s*\[ezui-exp=\d+\]\s*$/, "").trim();
      const pieces = layout.options.replace(/,/g, " ").split(/\s+/);
      return {
        type,
        blob,
        options: layout.options,
        comment,
        special: pieces.includes("@cert-authority") || pieces.includes("@revoked"),
      };
    } catch {
      /* try next layout */
    }
  }
  return { type: "", blob: "", options: "", comment: "", special: false };
}

function draftKeyState(line) {
  const parsed = parseDraftKeyLine(line);
  return {
    kind: "new",
    index: 0,
    fp: "",
    comment: parsed.comment,
    commentDirty: false,
    type: parsed.type,
    options: parsed.options,
    blob: parsed.blob,
    line: String(line || "").trim(),
    special: parsed.special,
    savedExpiry: 0,
    timerChoice: "",
    draftExpiry: "none",
    previewExpiry: 0,
    enabled: true,
  };
}

function keyPanel(row) {
  return row.querySelector("[data-key-expiry-panel]");
}

function closeKeyPanel(row) {
  const panel = keyPanel(row);
  if (panel) panel.classList.add("hidden");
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
  if (text) text.classList.toggle("hidden", !open);
  if (disc) {
    disc.textContent = open ? "∨" : ">";
    disc.setAttribute("aria-expanded", String(open));
    disc.setAttribute("aria-label", open ? t("settings.ssh_hide_key") : t("settings.ssh_show_key"));
  }
}

function keyRowIsEditing() {
  return !!document.querySelector("#general-form.editing");
}

function keyStateFromServer(key) {
  return {
    kind: "existing",
    index: key.index,
    fp: key.fingerprint || "",
    comment: key.comment || "",
    commentDirty: false,
    type: key.key_type || "",
    options: key.options || "",
    blob: key.blob || "",
    special: !!key.special,
    savedExpiry: Number(key.expires_at || 0),
    timerChoice: Number(key.expires_at || 0) > 0 ? "keep" : "",
    draftExpiry: "none",
    previewExpiry: 0,
    enabled: key.enabled !== false,
  };
}

function setKeyRowBusy(row, busy) {
  row.dataset.keyBusy = busy ? "1" : "0";
  row
    .querySelectorAll(
      "[data-key-enabled], [data-key-clock], [data-key-expiry-start], [data-key-cancel-timer], [data-key-expiry-close]",
    )
    .forEach((control) => {
      control.disabled = busy;
    });
}

async function keyImmediateAction(form, row, fields) {
  if (!form || !row || row.dataset.keyBusy === "1") return false;
  const body = new FormData();
  body.set("csrf", form.querySelector("input[name='csrf']")?.value || "");
  body.set("action", fields.action);
  body.set("index", row.dataset.keyIndex || "");
  body.set("fingerprint", row.dataset.keyFp || "");
  body.set("version", form.querySelector("input[name='keys_version']")?.value || "");
  if (fields.preset) body.set("preset", fields.preset);
  if (fields.confirmLast) body.set("confirm_last", "1");
  setKeyRowBusy(row, true);
  try {
    const response = await fetch("/settings/keys/action", {
      method: "POST",
      body,
      credentials: "same-origin",
      headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data?.ok) {
      throw new Error(data?.error || t("common.save_failed"));
    }
    const version = form.querySelector("input[name='keys_version']");
    if (version && data.ssh_keys_version) version.value = data.ssh_keys_version;
    const target = (data.keys || []).find(
      (key) =>
        Number(key.index) === Number(row.dataset.keyIndex) &&
        String(key.fingerprint || "") === String(row.dataset.keyFp || ""),
    );
    if (target) applyKeyState(row, keyStateFromServer(target));
    if (fields.success) window.toast(fields.success);
    syncKeyWarnings(form);
    return true;
  } catch (err) {
    window.toast(err?.message || t("common.save_failed"));
    return false;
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
  if (!keyRowIsEditing() || row.querySelector(".ssh-key-title-input")) return;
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
  title.classList.add("hidden");
  title.after(input);
  input.focus();
  input.select();
  let done = false;
  const cancel = () => {
    if (done || !input.isConnected) return;
    done = true;
    input.remove();
    title.classList.remove("hidden");
  };
  const commit = () => {
    if (done) return;
    done = true;
    const value = input.value;
    input.remove();
    title.classList.remove("hidden");
    row.dataset.keyComment = value;
    row.dataset.keyCommentDirty = "1";
    markKeysDirty(form);
    syncKeyWarnings(form);
  };
  input.addEventListener("input", () => {
    input.style.width = `${Math.max(measure(input.value) + 2, 16)}px`;
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      commit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      cancel();
      requestAnimationFrame(() => title.focus());
    }
  });
  input.addEventListener("blur", cancel);
  input._keyCommit = commit;
}

function commitOpenKeyTitleEdits(form) {
  form.querySelectorAll(".ssh-key-title-input").forEach((input) => {
    if (typeof input._keyCommit === "function") input._keyCommit();
  });
}

function resetAddForm(form, clearDraft = true) {
  const open = form.querySelector("[data-ssh-add-open]");
  const addForm = form.querySelector("[data-ssh-add-form]");
  const input = form.querySelector("[data-ssh-add-input]");
  if (!open || !addForm || !input) return;
  addForm.classList.add("hidden");
  open.classList.remove("hidden");
  input.classList.remove("bad");
  if (clearDraft) {
    input.value = "";
    try {
      sessionStorage.removeItem(SSH_ADD_DRAFT_KEY);
    } catch {
      /* ignore */
    }
  }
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
  input.focus();
}

function addDraftKeys(form) {
  const input = form.querySelector("[data-ssh-add-input]");
  const list = form.querySelector(SSH_KEY_LIST);
  if (!input || !list) return;
  const lines = input.value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
  if (!lines.length) {
    input.classList.add("bad");
    window.toast(t("table.public_key"));
    return;
  }
  lines.forEach((line) => {
    const row = keyTemplateRow(form);
    if (!row) return;
    applyKeyState(row, draftKeyState(line));
    list.append(row);
  });
  markKeysDirty(form);
  resetAddForm(form);
  syncKeyWarnings(form);
  syncKeyEmpty(form);
  list.lastElementChild?.scrollIntoView({ block: "nearest" });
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

function disarmKeyButtons(form, selector, resetTitle, resetAria, except) {
  form.querySelectorAll(selector).forEach((button) => {
    if (button === except) return;
    disarmButton(button, resetTitle);
    button.setAttribute("aria-label", resetAria);
  });
}

function isLastEnabledLoginKey(form, row) {
  if (keyRowSpecial(row) || !keyRowEnabled(row)) return false;
  return keyRows(form).every((other) => other === row || keyRowSpecial(other) || !keyRowEnabled(other));
}

function handleKeyToggle(form, box) {
  const row = box.closest("li[data-set]");
  if (!row) return;
  if (!box.checked) {
    if (!keyRowSpecial(row)) {
      const others = keyRows(form).filter((other) => other !== row && !keyRowSpecial(other) && keyRowEnabled(other));
      if (others.length === 0 && !row.dataset.keyArmed) {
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
      if (others.length === 0 && row.dataset.keyArmed) {
        delete row.dataset.keyArmed;
        window.clearTimeout(row._keyArmTimer);
        form.dataset.keysConfirmLast = "1";
      }
    }
    const saved = Number(row.dataset.keyExpiry || 0);
    if (saved > 0) row.dataset.keyTimerChoice = "cancel";
    row.dataset.keyDraftExpiry = "none";
    row.dataset.keyPreviewExpiry = "0";
  } else if (row.dataset.keyArmed) {
    delete row.dataset.keyArmed;
    window.clearTimeout(row._keyArmTimer);
  }
  markKeysDirty(form);
  syncKeyWarnings(form);
}

function handleKeyDelete(form, button) {
  const row = button.closest("li[data-set]");
  if (!row) return;
  const last = isLastEnabledLoginKey(form, row);
  disarmKeyButtons(form, "[data-row-del]", t("common.delete"), t("common.delete"), button);
  if (!armButton(button, t("settings.ssh_delete_armed_title"), t("common.delete"))) {
    if (last) window.toast(t("settings.key_last_delete_confirm"));
    button.setAttribute("aria-label", t("settings.ssh_delete_armed_aria"));
    return;
  }
  disarmButton(button, t("common.delete"));
  button.setAttribute("aria-label", t("common.delete"));
  if (last) form.dataset.keysConfirmLast = "1";
  row.remove();
  markKeysDirty(form);
  syncKeyWarnings(form);
  syncKeyEmpty(form);
}

function handleCancelTimer(form, button) {
  const row = button.closest("li[data-set]");
  if (!row) return;
  disarmKeyButtons(
    form,
    "[data-key-cancel-timer]",
    t("settings.key_timer_remove"),
    t("settings.key_timer_remove"),
    button,
  );
  if (!armButton(button, t("settings.ssh_timer_delete_armed"), t("settings.key_timer_remove"))) {
    button.setAttribute("aria-label", t("settings.ssh_timer_delete_armed"));
    return;
  }
  disarmButton(button, t("settings.key_timer_remove"));
  button.setAttribute("aria-label", t("settings.key_timer_remove"));
  const saved = Number(row.dataset.keyExpiry || 0);
  if (saved > 0) row.dataset.keyTimerChoice = "cancel";
  else {
    row.dataset.keyDraftExpiry = "none";
    row.dataset.keyPreviewExpiry = "0";
  }
  markKeysDirty(form);
  closeKeyPanel(row);
  syncKeyWarnings(form);
}

function startDraftTimer(form, button) {
  const row = button.closest("li[data-set]");
  if (!row) return;
  const preset = keySelectedPreset(row);
  const seconds = SSH_PRESET_SECONDS[preset];
  if (!preset || !seconds) return;
  const box = row.querySelector("[data-key-enabled]");
  if (box) box.checked = true;
  row.dataset.keyDraftExpiry = preset;
  row.dataset.keyPreviewExpiry = String(Math.floor(keyNow()) + seconds);
  markKeysDirty(form);
  closeKeyPanel(row);
  syncKeyWarnings(form);
}

function bindKeyList(form) {
  form.addEventListener(
    "pointerdown",
    (event) => {
      const target = event.target instanceof Element ? event.target : null;
      if (target?.closest("[data-set-save]")) commitOpenKeyTitleEdits(form);
    },
    true,
  );
  form.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const disc = target.closest("[data-key-disclosure]");
    if (disc) {
      const row = disc.closest("li[data-set]");
      if (!row) return;
      setDisclosure(row, row.querySelector("[data-key-text]")?.classList.contains("hidden"));
      return;
    }
    const clock = target.closest("[data-key-clock]");
    if (clock) {
      const row = clock.closest("li[data-set]");
      if (row?.dataset.keyBusy === "1") return;
      const panel = row && keyPanel(row);
      if (!row || !panel) return;
      if (panel.classList.contains("hidden")) {
        syncKeyRow(row);
        panel.classList.remove("hidden");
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
      if (keyRowIsEditing()) handleCancelTimer(form, cancelTimer);
      else void handleImmediateCancelTimer(form, cancelTimer);
      return;
    }
    const startTimer = target.closest("[data-key-expiry-start]");
    if (startTimer) {
      if (keyRowIsEditing()) startDraftTimer(form, startTimer);
      else void handleImmediateStartTimer(form, startTimer);
      return;
    }
    const addOpen = target.closest("[data-ssh-add-open]");
    if (addOpen) {
      if (!keyRowIsEditing()) return;
      showAddForm(form);
      return;
    }
    const addCancel = target.closest("[data-ssh-add-cancel]");
    if (addCancel) {
      if (!keyRowIsEditing()) return;
      resetAddForm(form);
      form.querySelector("[data-ssh-add-open]")?.focus();
      return;
    }
    const addSave = target.closest("[data-ssh-add-save]");
    if (addSave) {
      if (!keyRowIsEditing()) return;
      addDraftKeys(form);
      return;
    }
    const remove = target.closest("[data-row-del]");
    if (remove) {
      if (!keyRowIsEditing()) return;
      handleKeyDelete(form, remove);
      return;
    }
    const title = target.closest("[data-key-title]");
    if (title) {
      if (!keyRowIsEditing()) return;
      const row = title.closest("li[data-set]");
      if (row) startTitleEdit(form, row, title);
    }
  });

  form.addEventListener("change", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.matches("[data-key-enabled]")) {
      if (keyRowIsEditing()) {
        handleKeyToggle(form, target);
      } else {
        const row = target.closest("li[data-set]");
        if (row && row.dataset.keyBusy !== "1") void handleImmediateKeyToggle(form, row, target);
      }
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
      if (!keyRowIsEditing()) return;
      event.preventDefault();
      const row = target.closest("li[data-set]");
      if (row) startTitleEdit(form, row, target);
      return;
    }
    if (target.matches("[data-ssh-add-input]") && event.key === "Escape") {
      event.preventDefault();
      if (!keyRowIsEditing()) return;
      resetAddForm(form);
      form.querySelector("[data-ssh-add-open]")?.focus();
    }
  });
}

function captureKeyRow(row) {
  return keyStateFromRow(row);
}

function captureGeneral(form) {
  return {
    hostname: form.querySelector("#hostname")?.value || "",
    cast: !!form.querySelector("#cast-discovery")?.checked,
    autoUpdate: !!form.querySelector("#auto-update")?.checked,
    autoUpdateCadence: form.querySelector("#auto-update-cadence")?.value || "daily",
    autoUpdateTime: form.querySelector("#auto-update-time")?.value || "04:00",
    autoUpdateWeekday: form.querySelector("#auto-update-weekday")?.value || "mon",
    autoUpdateMonthDay: form.querySelector("#auto-update-month-day")?.value || "1",
    autoUpdateUnit: form.querySelector("#auto-update-unit")?.value || "days",
    autoUpdateInterval: form.querySelector("#auto-update-interval")?.value || "1",
    rebind: !!form.querySelector("#trusted-rebind-domains")?.checked,
    ssh: !!form.querySelector("#ssh-on")?.checked,
    sshPassword: !!form.querySelector("#ssh-password")?.checked,
    keys: keyRows(form).map(captureKeyRow),
  };
}

function renderGeneral(form, state, options = {}) {
  const hostname = form.querySelector("#hostname");
  if (hostname) {
    hostname.value = state.hostname;
    hostname.dispatchEvent(new Event("input", { bubbles: true }));
    hostname.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const cast = form.querySelector("#cast-discovery");
  if (cast) {
    cast.checked = state.cast;
    cast.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdate = form.querySelector("#auto-update");
  if (autoUpdate) {
    autoUpdate.checked = state.autoUpdate;
    autoUpdate.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateCadence = form.querySelector("#auto-update-cadence");
  if (autoUpdateCadence) {
    autoUpdateCadence.value = state.autoUpdateCadence;
    autoUpdateCadence.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateTime = form.querySelector("#auto-update-time");
  if (autoUpdateTime) {
    autoUpdateTime.value = state.autoUpdateTime;
    autoUpdateTime.dispatchEvent(new Event("input", { bubbles: true }));
    autoUpdateTime.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateWeekday = form.querySelector("#auto-update-weekday");
  if (autoUpdateWeekday) {
    autoUpdateWeekday.value = state.autoUpdateWeekday;
    autoUpdateWeekday.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateMonthDay = form.querySelector("#auto-update-month-day");
  if (autoUpdateMonthDay) {
    autoUpdateMonthDay.value = state.autoUpdateMonthDay;
    autoUpdateMonthDay.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateUnit = form.querySelector("#auto-update-unit");
  if (autoUpdateUnit) {
    autoUpdateUnit.value = state.autoUpdateUnit;
    autoUpdateUnit.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const autoUpdateInterval = form.querySelector("#auto-update-interval");
  if (autoUpdateInterval) {
    autoUpdateInterval.value = state.autoUpdateInterval;
    autoUpdateInterval.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const rebind = form.querySelector("#trusted-rebind-domains");
  if (rebind) {
    rebind.checked = state.rebind;
    rebind.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const ssh = form.querySelector("#ssh-on");
  if (ssh) {
    ssh.checked = state.ssh;
    ssh.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const sshPassword = form.querySelector("#ssh-password");
  if (sshPassword) {
    sshPassword.checked = state.sshPassword;
    sshPassword.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (!options.editing) resetAddForm(form);
  renderKeyRows(form, state.keys || []);
  form.dataset.keysDirty = "0";
  delete form.dataset.keysConfirmLast;
  syncKeyWarnings(form);
  syncKeyEmpty(form);
}

function keyRowPayload(row) {
  const kind = row.dataset.keyKind === "new" ? "new" : "existing";
  const saved = kind === "existing" && Number(row.dataset.keyExpiry || 0) > 0;
  const timerChoice = row.dataset.keyTimerChoice || "";
  let expiry = row.dataset.keyDraftExpiry || "none";
  if (saved) expiry = timerChoice === "cancel" ? "cancel" : "keep";
  const payload = {
    kind,
    index: kind === "existing" ? Number(row.dataset.keyIndex) : -1,
    fingerprint: kind === "existing" ? row.dataset.keyFp || "" : "",
    line: kind === "new" ? row.dataset.keyLine || "" : "",
    enabled: keyRowEnabled(row),
    expiry,
  };
  if (row.dataset.keyCommentDirty === "1") payload.comment = row.dataset.keyComment || "";
  return payload;
}

function packSshKeys(form) {
  if (!form) return;
  form
    .querySelectorAll(
      "input[name='keys_json'], input[name='keys_save'], input[name='keys_confirm_last']",
    )
    .forEach((el) => el.remove());
  if (form.dataset.keysDirty !== "1" || !form.querySelector(SSH_KEY_LIST)) return;
  const hidden = document.createElement("input");
  hidden.type = "hidden";
  hidden.name = "keys_json";
  hidden.value = JSON.stringify(keyRows(form).map(keyRowPayload));
  form.append(hidden);
  const marker = document.createElement("input");
  marker.type = "hidden";
  marker.name = "keys_save";
  marker.value = "1";
  form.append(marker);
  if (form.dataset.keysConfirmLast === "1") {
    const confirmed = document.createElement("input");
    confirmed.type = "hidden";
    confirmed.name = "keys_confirm_last";
    confirmed.value = "1";
    form.append(confirmed);
  }
}
window.packSshKeys = packSshKeys;

const generalForm = document.querySelector("#general-form");
if (generalForm) {
  generalForm.querySelectorAll(`${SSH_KEY_LIST} > li[data-set]`).forEach((row) => {
    row.dataset.keyDraftExpiry = "none";
    row.dataset.keyPreviewExpiry = "0";
    row.dataset.keyCommentDirty = "0";
    if (!row.dataset.keyTimerChoice) {
      row.dataset.keyTimerChoice = Number(row.dataset.keyExpiry || 0) > 0 ? "keep" : "";
    }
    applyKeyState(row, keyStateFromRow(row));
  });
  bindKeyList(generalForm);
  syncKeyWarnings(generalForm);
  syncKeyEmpty(generalForm);
  window.setInterval(() => {
    document.querySelectorAll(`${SSH_KEY_LIST} > li[data-set]`).forEach(syncKeyCountdown);
  }, 1000);
  window.bindEditableCard(generalForm, {
    capture: captureGeneral,
    render: renderGeneral,
    pack: (form) => packSshKeys(form),
    afterCancel: (form) => packSshKeys(form),
  });
}

function capturePassword() {
  return {};
}

function renderPassword(form) {
  const controls = new Set([
    ...form.querySelectorAll(
      'input[autocomplete="current-password"], input[autocomplete="new-password"]',
    ),
    ...form.querySelectorAll('#new-pass, #new-pass-2, input[name="current"]'),
  ]);
  controls.forEach((input) => {
    input.value = "";
    input.type = "password";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  form.querySelectorAll(".bad").forEach((element) => element.classList.remove("bad"));
}

function validatePassword(form) {
  const next = form.querySelector("#new-pass");
  const again = form.querySelector("#new-pass-2");
  const ok =
    typeof window.passwordOk === "function" ? window.passwordOk(next?.value || "") : false;
  next?.classList.toggle("bad", !ok);
  if (!ok) return false;
  const match = (next?.value || "") === (again?.value || "");
  again?.classList.toggle("bad", !match);
  return match;
}

const passwordForm = document.querySelector("#password-form");
if (passwordForm) {
  window.bindEditableCard(passwordForm, {
    capture: capturePassword,
    render: renderPassword,
    validate: validatePassword,
  });
}

function captureTime(form) {
  return {
    timezone: form.querySelector("#timezone")?.value || "",
    week: form.querySelector("#week-start")?.value || "sun",
    clientMs: form.querySelector("#client-ms")?.value || "",
  };
}

function renderTime(form, state) {
  const timezone = form.querySelector("#timezone");
  if (timezone) timezone.value = state.timezone;
  if (typeof window.setTimezone === "function") window.setTimezone(state.timezone);
  const week = form.querySelector("#week-start");
  if (week) {
    week.value = state.week;
    week.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const trunk = form.querySelector("#tz-trunk");
  if (trunk) trunk.dispatchEvent(new Event("change", { bubbles: true }));
  const clientMs = form.querySelector("#client-ms");
  if (clientMs) clientMs.value = state.clientMs;
}

const timeForm = document.querySelector("#time-settings");
if (timeForm) {
  window.bindEditableCard(timeForm, {
    capture: captureTime,
    render: renderTime,
    prepare: (form) => {
      const clientMs = form.querySelector("#client-ms");
      if (clientMs && clientMs.value) clientMs.value = String(Date.now());
    },
  });
}
