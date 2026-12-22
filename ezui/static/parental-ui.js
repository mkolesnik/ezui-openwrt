const KID_DEVICE_TRASH = `<button type="button" class="icon icon-trash" data-device-del aria-label="${t('common.delete')}">${ICON_TRASH}</button>`;

function csrfToken() {
  if (typeof csrfFromMeta === "function") return csrfFromMeta();
  return document.querySelector('meta[name="ezui-csrf"]')?.content || "";
}

const NO_CHILDREN_MESSAGE = t("parental.no_children");

const DAY_LABELS = {
  0: t("day.short.0"),
  1: t("day.short.1"),
  2: t("day.short.2"),
  3: t("day.short.3"),
  4: t("day.short.4"),
  5: t("day.short.5"),
  6: t("day.short.6"),
};
const DAY_FULL = {
  0: t("day.full.0"),
  1: t("day.full.1"),
  2: t("day.full.2"),
  3: t("day.full.3"),
  4: t("day.full.4"),
  5: t("day.full.5"),
  6: t("day.full.6"),
};

function weekKey() {
  return document.querySelector('meta[name="ezui-week-start"]')?.content === "sun" ? "sun" : "mon";
}

function weekOrder() {
  return weekKey() === "sun" ? [6, 0, 1, 2, 3, 4, 5] : [0, 1, 2, 3, 4, 5, 6];
}

function displayDays(days) {
  return weekOrder()
    .filter((day) => days.includes(day))
    .map((day) => DAY_LABELS[day])
    .join(" ");
}

function fillClocks(sh, sm, eh, em, preset) {
  const hours = Array.from({ length: 24 }, (_, h) => String(h).padStart(2, "0"));
  const minutes = ["00", "15", "30", "45"];
  const opts = (values, selected, blank) => {
    const head = blank ? `<option value="">${blank}</option>` : "";
    return head + values.map((v) => `<option value="${v}"${v === selected ? " selected" : ""}>${v}</option>`).join("");
  };
  sh.innerHTML = opts(hours, preset?.sh || "", t("parental.hour_placeholder"));
  sm.innerHTML = opts(minutes, preset?.sm || "", t("parental.minute_placeholder"));
  const syncEnd = () => {
    const start =
      sh.value !== "" && sm.value !== "" ? Number(sh.value) * 60 + Number(sm.value) : null;
    if (start === null) {
      eh.innerHTML = opts([], "", t("parental.hour_placeholder"));
      em.innerHTML = opts([], "", t("parental.minute_placeholder"));
      return;
    }
    const endHours = hours.filter((h) => Number(h) * 60 + 45 > start);
    endHours.push("24");
    eh.innerHTML = opts(endHours, eh.value || preset?.eh || "", t("parental.hour_placeholder"));
    let endMinutes = [];
    if (eh.value === "24") endMinutes = ["00"];
    else if (eh.value !== "") endMinutes = minutes.filter((m) => Number(eh.value) * 60 + Number(m) > start);
    em.innerHTML = opts(endMinutes, em.value || preset?.em || "", t("parental.minute_placeholder"));
  };
  syncEnd();
  sh.addEventListener("change", syncEnd);
  sm.addEventListener("change", syncEnd);
  eh.addEventListener("change", syncEnd);
  return syncEnd;
}

function mountTimes(table) {
  if (!table || table.dataset.ready) return;
  table.dataset.ready = "1";
  const draft = table.querySelector("[data-draft]");
  if (!draft) return;
  const sh = draft.querySelector("[data-t='sh']");
  const sm = draft.querySelector("[data-t='sm']");
  const eh = draft.querySelector("[data-t='eh']");
  const em = draft.querySelector("[data-t='em']");
  table.querySelectorAll("tr[data-set]").forEach((row) => {
    if (!row.querySelector("[data-row-edit]") && row.children[2]) row.children[2].innerHTML = rowViewButtons();
  });
  const rejectTime = (dayButtons, startH, startM, endH, endM) => {
    dayButtons.forEach((button) => button.classList.remove("bad"));
    [startH, startM, endH, endM].forEach((el) => el?.classList.remove("bad"));
    const picked = dayButtons.filter((button) => button.classList.contains("on"));
    if (!picked.length) {
      dayButtons.forEach((button) => button.classList.add("bad"));
      window.toast(t("parental.pick_day"));
      return true;
    }
    const missing = [startH, startM, endH, endM].filter((el) => el && !el.value);
    if (missing.length) {
      missing.forEach((el) => el.classList.add("bad"));
      window.toast(t("parental.pick_start_end"));
      return true;
    }
    return false;
  };
  const parseDays = (text) =>
    String(text || "")
      .trim()
      .split(/\s+/)
      .map(Number)
      .filter((day) => DAY_LABELS[day]);
  fillClocks(sh, sm, eh, em);
  const paintRow = (row, days, start, end) => {
    delete row.dataset.editing;
    row.dataset.days = days.join(" ");
    row.dataset.start = start;
    row.dataset.end = end;
    row.children[0].className = "";
    row.children[0].textContent = displayDays(days);
    row.children[1].textContent = `${start} - ${end}`;
    row.children[2].innerHTML = rowViewButtons();
  };
  const beginRowEdit = (row) => {
    const days = parseDays(row.dataset.days);
    const start = row.dataset.start || "";
    const end = row.dataset.end || "";
    row.dataset.editing = "";
    const chosen = new Set(days);
    row.children[0].className = "days";
    row.children[0].innerHTML = weekOrder()
      .map(
        (day) =>
          `<button type="button" data-day="${day}" class="${chosen.has(day) ? "on" : ""}">${DAY_LABELS[day]}</button>`,
      )
      .join("");
    row.children[1].innerHTML = `<span class="when"><span class="clock"><select data-t="sh" aria-label="${t("parental.start_hour")}"></select><span>:</span><select data-t="sm" aria-label="${t("parental.start_minute")}"></select></span><span>-</span><span class="clock"><select data-t="eh" aria-label="${t("parental.end_hour")}"></select><span>:</span><select data-t="em" aria-label="${t("parental.end_minute")}"></select></span></span>`;
    const [psh, psm] = start.split(":");
    const [peh, pem] = end.split(":");
    const rsh = row.querySelector("[data-t='sh']");
    const rsm = row.querySelector("[data-t='sm']");
    const reh = row.querySelector("[data-t='eh']");
    const rem = row.querySelector("[data-t='em']");
    const refill = fillClocks(rsh, rsm, reh, rem, { sh: psh, sm: psm, eh: peh, em: pem });
    rsh.addEventListener("change", refill);
    rsm.addEventListener("change", refill);
    reh.addEventListener("change", refill);
    row.children[2].innerHTML = rowEditButtons();
  };
  table.addEventListener("click", (event) => {
    const day = event.target.closest("[data-day]");
    if (day && table.contains(day)) {
      day.classList.toggle("on");
      return;
    }
    const edit = event.target.closest("[data-row-edit]");
    if (edit) {
      beginRowEdit(edit.closest("tr"));
      return;
    }
    const save = event.target.closest("[data-row-save]");
    if (save) {
      const row = save.closest("tr");
      const days = weekOrder().filter(
        (day) => row.querySelector(`[data-day="${day}"]`)?.classList.contains("on"),
      );
      const rsh = row.querySelector("[data-t='sh']");
      const rsm = row.querySelector("[data-t='sm']");
      const reh = row.querySelector("[data-t='eh']");
      const rem = row.querySelector("[data-t='em']");
      if (rejectTime([...row.querySelectorAll("[data-day]")], rsh, rsm, reh, rem)) return;
      paintRow(row, days, `${rsh.value}:${rsm.value}`, `${reh.value}:${rem.value}`);
      syncKids();
      return;
    }
    const cancel = event.target.closest("[data-row-cancel]");
    if (cancel) {
      const row = cancel.closest("tr");
      paintRow(row, parseDays(row.dataset.days), row.dataset.start, row.dataset.end);
      syncKids();
      return;
    }
    const del = event.target.closest("[data-row-del]");
    if (del) {
      del.closest("tr")?.remove();
      syncKids();
      return;
    }
    const add = event.target.closest("[data-row-add]");
    if (!add) return;
    if (table.querySelectorAll("tr[data-set]").length >= 10) {
      window.toast(t("parental.max_windows"));
      return;
    }
    const days = [...draft.querySelectorAll("[data-day].on")].map((button) => Number(button.dataset.day));
    if (rejectTime([...draft.querySelectorAll("[data-day]")], sh, sm, eh, em)) return;
    draft.before(timeSetRow(days, `${sh.value}:${sm.value}`, `${eh.value}:${em.value}`));
    draft.querySelectorAll("[data-day]").forEach((button) => button.classList.remove("on"));
    sh.value = "";
    sm.value = "";
    eh.value = "";
    em.value = "";
    sh.dispatchEvent(new Event("change"));
    syncKids();
  });
}

const ALLOWED = "#4caf50";
const BLOCKED = "#c62828";

function parseWindows(table) {
  if (!table) return [];
  return [...table.querySelectorAll("tr[data-set]")].flatMap((row) => {
    const days = String(row.dataset.days || "")
      .trim()
      .split(/\s+/)
      .map(Number)
      .filter((day) => DAY_LABELS[day]);
    if (!days.length) return [];
    const toMin = (text) => {
      const [h, m] = String(text || "").split(":").map(Number);
      return Number.isFinite(h) ? h * 60 + (m || 0) : null;
    };
    const start = toMin(row.dataset.start);
    const end = toMin(row.dataset.end);
    if (start === null || end === null) return [];
    return [{ days, start, end }];
  });
}

function weekBars(windows, now, mode) {
  const today = (now.getDay() + 6) % 7;
  const mins = now.getHours() * 60 + now.getMinutes();
  return weekOrder()
    .map((day) => {
      const name = DAY_FULL[day];
      const colors = [];
      for (let slice = 0; slice < 96; slice += 1) {
        const at = slice * 15;
        let on = windows.some((slot) => slot.days.includes(day) && at >= slot.start && at < slot.end);
        if (mode === "deny") on = false;
        if (mode === "allow") on = true;
        colors.push(on ? ALLOWED : BLOCKED);
      }
      const step = 100 / colors.length;
      const gradient = `linear-gradient(90deg,${colors
        .map((color, index) => `${color} ${(index * step).toFixed(3)}% ${((index + 1) * step).toFixed(3)}%`)
        .join(",")})`;
      const mark =
        day === today
          ? `<span class="day-now" style="left:${((mins / 1440) * 100).toFixed(3)}%" title="${t("parental.now")}">${svgIcon("now", "0 0 12 10")}</span>`
          : "";
      return `<div class="day-row${day === today ? " today" : ""}"><span class="day-label">${name}</span><div class="day-track"><div class="day-fill" style="background:${gradient}" role="img" aria-label="${name}"></div>${mark}</div></div>`;
    })
    .join("");
}

function applyWeekOrder(root = document) {
  root.querySelectorAll("td.days").forEach((cell) => {
    const buttons = [...cell.querySelectorAll("[data-day]")];
    weekOrder().forEach((day) => {
      const button = buttons.find((item) => Number(item.dataset.day) === day);
      if (button) cell.append(button);
    });
  });
  root.querySelectorAll("table.time-table tr[data-set]").forEach((row) => {
    const cell = row.children[0];
    if (!cell || cell.querySelector("input, button")) return;
    const days = String(row.dataset.days || "")
      .trim()
      .split(/\s+/)
      .map(Number)
      .filter((day) => DAY_LABELS[day]);
    cell.textContent = displayDays(days);
  });
}
window.applyWeekOrder = applyWeekOrder;

function triOverrideMode(card) {
  const tri = card.querySelector("[data-kid-mode]");
  const mode = tri?.dataset.kidMode || tri?.getAttribute("data-kid-mode") || "schedule";
  if (mode === "deny" || mode === "allow" || mode === "schedule") return mode;
  return "schedule";
}

function timeSetRow(days, start, end) {
  const row = document.createElement("tr");
  row.dataset.set = "";
  row.dataset.days = days.join(" ");
  row.dataset.start = start;
  row.dataset.end = end;
  row.innerHTML = `<td></td><td></td><td>${rowViewButtons()}</td>`;
  row.children[0].textContent = displayDays(days);
  row.children[1].textContent = `${start} - ${end}`;
  return row;
}

function resetTimeDraft(table) {
  const draft = table?.querySelector("[data-draft]");
  if (!draft) return;
  draft.querySelectorAll("[data-day]").forEach((button) => button.classList.remove("on"));
  const sh = draft.querySelector("[data-t='sh']");
  const sm = draft.querySelector("[data-t='sm']");
  if (sh) sh.value = "";
  if (sm) sm.value = "";
  sh?.dispatchEvent(new Event("change"));
}

function captureKidCard(card) {
  return {
    name: card.querySelector("[data-kid-name]")?.textContent?.trim() || "",
    schedule: collectSchedule(card.querySelector("table.time-table")),
    devices: collectDevices(card.querySelector("[data-kid-devices]")),
  };
}

function kidDeviceRow(device) {
  const row = document.createElement("tr");
  row.dataset.set = "";
  row.dataset.name = device.label || "";
  row.dataset.mac = device.mac || "";
  row.dataset.hostname = device.hostname || "";
  row.dataset.match = device.match || (device.mac ? "mac" : "hostname");
  if (row.dataset.match === "hostname") row.dataset.randomized = "1";
  row.innerHTML = `<td class="who"></td><td></td><td class="act"><span class="act-v">${KID_DEVICE_TRASH}</span><span class="act-pin"></span></td>`;
  if (device.label) row.children[0].textContent = device.label;
  else {
    const mark = document.createElement("span");
    mark.className = "unknown";
    mark.textContent = t("device.unknown");
    row.children[0].append(mark);
  }
  row.children[1].textContent = (device.mac || device.hostname || "").split(/\s+/)[0];
  if (row.dataset.match === "hostname") row.children[1].append(warningNode());
  if (typeof markMarquees === "function") markMarquees(row);
  return row;
}

function renderKidCard(card, state, options) {
  const editing = !!options?.editing;
  const nameEl = card.querySelector("[data-kid-name]");
  if (nameEl) nameEl.textContent = state.name;
  const input = card.querySelector("[data-kid-name-input]");
  if (input) {
    input.value = state.name;
    input.classList.remove("bad");
  }
  const table = card.querySelector("table.time-table");
  if (table) {
    table.querySelectorAll("tr[data-set]").forEach((row) => row.remove());
    const draft = table.querySelector("tr[data-draft]");
    state.schedule.forEach((item) => draft?.before(timeSetRow(item.days, item.start, item.end)));
    if (typeof labelHeads === "function") labelHeads(table);
    resetTimeDraft(table);
  }
  const devices = card.querySelector("[data-kid-devices]");
  if (devices) {
    devices.querySelectorAll("tr[data-set]").forEach((row) => row.remove());
    state.devices.forEach((device) => devices.append(kidDeviceRow(device)));
    if (typeof labelHeads === "function") labelHeads(devices);
  }
  card.querySelectorAll(".kid-edit").forEach((el) => {
    if (typeof window.setShown === "function") {
      window.setShown(el, editing, card.dataset.kidEditShown === "1");
    } else {
      el.classList.toggle("hidden", !editing);
    }
  });
  if (editing) card.dataset.kidEditShown = "1";
  applyWeekOrder(card);
  refreshKnownPools();
  syncKid(card);
  syncAllTriFromKids();
  if (typeof window.clearFieldErrors === "function") window.clearFieldErrors(card);
}

const DEVICE_ADD_BTN = `<button type="button" class="icon icon-ok" data-device-add aria-label="${t('common.add')}">${svgIcon("ok")}</button>`;
let warningSeq = 0;

function isRandomRow(row) {
  return row.dataset.randomized === "1" || row.dataset.match === "hostname";
}

function deviceKey(row) {
  const hostname = (row.dataset.hostname || row.dataset.name || "").trim().toLowerCase();
  const mac = (row.dataset.mac || "").trim().toLowerCase();
  if (isRandomRow(row) && hostname) return `host:${hostname}`;
  if (mac) return `mac:${mac}`;
  return hostname ? `host:${hostname}` : "";
}

function warningNode() {
  const id = `random-mac-js-${++warningSeq}`;
  const wrap = document.createElement("span");
  wrap.className = "random-warning";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "help warning";
  button.dataset.note = id;
  button.setAttribute("aria-label", t("parental.random_mac_about"));
  button.innerHTML = svgIcon("warning");
  const note = document.createElement("p");
  note.className = "hint warning-text hidden";
  note.id = id;
  note.textContent = t("parental.random_mac_note");
  wrap.append(button, note);
  return wrap;
}

function copyDeviceRow(source, buttonHtml) {
  const made = document.createElement("tr");
  ["ago", "iot", "name", "mac", "hostname", "match", "randomized"].forEach((key) => {
    if (source.dataset[key] !== undefined) made.dataset[key] = source.dataset[key];
  });
  const label = (source.dataset.name || source.querySelector(".who")?.textContent || "").trim();
  const mac = source.dataset.mac || source.children[1]?.textContent?.trim() || "";
  made.innerHTML = `<td class="who"></td><td></td><td class="act"><span class="act-v">${buttonHtml}</span><span class="act-pin"></span></td>`;
  if (label) made.children[0].textContent = label;
  else {
    const mark = document.createElement("span");
    mark.className = "unknown";
    mark.textContent = t("device.unknown");
    made.children[0].append(mark);
  }
  made.children[1].textContent = mac.split(/\s+/)[0];
  if (isRandomRow(source)) made.children[1].append(warningNode());
  return made;
}

function hideDevice(row, animate) {
  if (!row || typeof window.wipeRow !== "function") {
    row?.remove();
    return;
  }
  row.dataset.pageHide = "1";
  window.wipeRow(row, true, !!animate);
}

const knownDevices = new Map();

function rememberDevice(row) {
  const key = deviceKey(row);
  if (!key) return;
  const copy = copyDeviceRow(row, DEVICE_ADD_BTN);
  copy.dataset.ago = "0";
  copy.dataset.lastSeen = String(Math.floor(Date.now() / 1000));
  delete copy.dataset.set;
  knownDevices.set(key, copy);
}

function rememberKnownFromDom() {
  document.querySelectorAll("article.card[id]").forEach((card) => {
    card.querySelectorAll("table[data-pool='other'] tr[data-mac], table[data-kid-devices] tr[data-mac]").forEach(rememberDevice);
  });
}

function assignedDeviceKeys(card) {
  const keys = new Set();
  card.querySelectorAll("table[data-kid-devices] tr[data-mac]").forEach((row) => {
    if (row.dataset.wipe === "out") return;
    const key = deviceKey(row);
    if (key) keys.add(key);
  });
  return keys;
}

function renewWarningIds(row) {
  row.querySelectorAll(".random-warning").forEach((wrap) => {
    const note = wrap.querySelector(".warning-text");
    const button = wrap.querySelector("button.warning");
    if (!note || !button) return;
    const id = `random-mac-js-${++warningSeq}`;
    note.id = id;
    button.dataset.note = id;
  });
}

function refreshKnownPools() {
  const cards = [...document.querySelectorAll("article.card[id], article.card[data-kid-new]")];
  const assigned = new Set();
  cards.forEach((card) => assignedDeviceKeys(card).forEach((key) => assigned.add(key)));
  cards.forEach((card) => {
    const table = card.querySelector("table[data-pool='other']");
    if (!table) return;
    table.querySelectorAll("tr[data-mac], tr[data-hostname]").forEach((row) => {
      const key = deviceKey(row);
      if (!key || assigned.has(key)) {
        if (!row.classList.contains("is-leaving")) row.remove();
      } else {
        row.hidden = false;
        row.classList.remove("is-out", "is-leaving");
        delete row.dataset.pageHide;
        delete row.dataset.wipe;
        delete row.dataset.wipeBusy;
        row.style.maxHeight = "";
        row.style.opacity = "";
        row.style.transition = "";
      }
    });
    knownDevices.forEach((template, key) => {
      if (assigned.has(key)) return;
      if ([...table.querySelectorAll("tr[data-mac], tr[data-hostname]")].some((row) => deviceKey(row) === key)) return;
      const row = template.cloneNode(true);
      renewWarningIds(row);
      row.hidden = true;
      row.classList.add("is-out");
      table.append(row);
    });
    if (typeof window.labelHeads === "function") window.labelHeads(table);
  });
  if (typeof window.applySeenFilters === "function") window.applySeenFilters();
}

window.refreshKnownPools = refreshKnownPools;

function bindGear(gear) {
  if (!gear || gear.dataset.ready) return;
  gear.dataset.ready = "1";
  const card = gear.closest("article") || document;
  const kidDevices = gear.querySelector("[data-kid-devices]");
  if (!kidDevices) return;
  gear.addEventListener("click", (event) => {
    const add = event.target.closest("[data-device-add]");
    if (add && !add.closest("table.time-table")) {
      const row = add.closest("tr");
      rememberDevice(row);
      const made = copyDeviceRow(row, KID_DEVICE_TRASH);
      made.dataset.set = "";
      const randomized = row.dataset.randomized === "1" || row.dataset.match === "hostname";
      const hostname = row.dataset.name || "";
      if (randomized && hostname) {
        made.dataset.match = "hostname";
        made.dataset.hostname = hostname;
        made.dataset.mac = row.dataset.mac || "";
        made.dataset.randomized = "1";
      } else {
        made.dataset.match = "mac";
        made.dataset.mac = row.dataset.mac || "";
        made.dataset.hostname = hostname || "";
      }
      made.hidden = true;
      made.classList.add("is-out");
      kidDevices.appendChild(made);
      if (typeof window.labelHeads === "function") window.labelHeads(kidDevices);
      hideDevice(row, true);
      if (typeof window.wipeRow === "function") window.wipeRow(made, false, true);
      syncKid(card);
      refreshKnownPools();
      if (typeof syncEmptyLists === "function") syncEmptyLists();
      return;
    }
    const remove = event.target.closest("[data-device-del]");
    if (!remove || !kidDevices.contains(remove)) return;
    const row = remove.closest("tr");
    const name = (row?.dataset.name || row?.querySelector(".who")?.textContent || "").trim() || t("parental.this_device");
    const finish = () => {
      rememberDevice(row);
      if (typeof window.wipeRow === "function") window.wipeRow(row, true, true);
      else row?.remove();
      if (typeof syncEmptyLists === "function") syncEmptyLists(true);
      refreshKnownPools();
      window.setTimeout(() => {
        if (row?.dataset.wipe === "out") row.remove();
        if (typeof syncEmptyLists === "function") syncEmptyLists(false);
      }, 320);
      syncKid(card);
    };
    if (typeof window.confirmDelete === "function") window.confirmDelete(remove, finish, name);
    else finish();
  });
}

function kidPhrase(card, status, mode) {
  if (card.hasAttribute("data-kid-new")) return t("parental.blocked");
  if (card.dataset.policyApplied === "0") return t("parental.not_applied");
  if (mode === "deny") return t("parental.temp_blocked");
  if (mode === "allow") return t("parental.temp_allowed");
  const reason = status?.dataset?.statusReason || "";
  if (reason === "unapplied") return t("parental.not_applied");
  if (reason === "allow") return t("parental.temp_allowed");
  if (reason === "manual") return t("parental.temp_blocked");
  const until = status?.dataset?.statusUntil || t("parental.later");
  return status?.dataset?.statusBlocked === "1"
    ? t("parental.blocked_until", { until })
    : t("parental.allowed_until", { until });
}

function syncKid(card) {
  const table = card.querySelector("table.time-table");
  const status = card.querySelector("[data-kid-status]");
  const mode = triOverrideMode(card);
  if (status) status.textContent = kidPhrase(card, status, mode);
  const bars = card.querySelector("[data-kid-bars]");
  if (bars && table) {
    const inner = bars.querySelector(".week-bars") || bars;
    inner.innerHTML = weekBars(parseWindows(table), new Date(), mode);
  }
}

let statusEpoch = 0;

async function refreshKidStatuses() {
  if (pendingChildAction()) return;
  const epoch = statusEpoch;
  try {
    const res = await fetch("/api/parental/status", {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    if (!res.ok || epoch !== statusEpoch) return;
    const data = await res.json();
    if (epoch !== statusEpoch) return;
    const byId = new Map((data.children || []).map((row) => [row.id, row]));
    document.querySelectorAll("article.card[id]").forEach((card) => {
      if (childActionPending(card)) return;
      const row = byId.get(card.id);
      if (!row) return;
      const status = card.querySelector("[data-kid-status]");
      if (status) {
        status.dataset.statusReason = row.reason || "";
        status.dataset.statusBlocked = row.blocked ? "1" : "0";
        status.dataset.statusUntil = row.until || "";
      }
      if (row.applied) delete card.dataset.policyApplied;
      else card.dataset.policyApplied = "0";
      syncKid(card);
    });
    syncAllTriFromKids();
  } catch {}
}

function syncKids() {
  document.querySelectorAll("[data-kid-mode]").forEach((tri) => {
    const card = tri.closest("article");
    if (card) syncKid(card);
  });
  document.querySelectorAll("article.card[id]").forEach((card) => {
    if (!card.querySelector("[data-kid-mode]")) syncKid(card);
  });
  if (typeof syncEmptyLists === "function") syncEmptyLists();
}

function collectSchedule(table) {
  return [...table.querySelectorAll("tr[data-set]")].map((row) => ({
    days: String(row.dataset.days || "")
      .trim()
      .split(/\s+/)
      .map(Number)
      .filter((day) => DAY_LABELS[day]),
    start: row.dataset.start || "",
    end: row.dataset.end || "",
  }));
}

function collectDevices(table) {
  return [...table.querySelectorAll("tr[data-set]")].map((row) => ({
    label: row.dataset.name || row.querySelector(".who")?.textContent.trim() || "",
    mac: row.dataset.mac || "",
    hostname: row.dataset.hostname || "",
    match: row.dataset.match || (row.dataset.mac ? "mac" : "hostname"),
  }));
}

function kidFormBody(card, name) {
  const table = card.querySelector("table.time-table");
  const devices = card.querySelector("[data-kid-devices]");
  const body = new FormData();
  body.set("csrf", csrfToken());
  body.set("name", name);
  body.set("schedule_json", JSON.stringify(collectSchedule(table)));
  body.set("devices_json", JSON.stringify(collectDevices(devices)));
  return body;
}

let childCreateUnknown = false;

function showUnknownChildCreate(card) {
  childCreateUnknown = true;
  let notice = card.querySelector("[data-kid-create-unknown]");
  if (!notice) {
    notice = document.createElement("p");
    notice.dataset.kidCreateUnknown = "1";
    notice.className = "error";
    notice.setAttribute("role", "alert");
    notice.textContent = `${t("parental.save_unknown")} `;
    const reload = document.createElement("button");
    reload.type = "button";
    reload.className = "quiet";
    reload.textContent = t("parental.reload_inspect");
    reload.addEventListener("click", () => window.location.reload());
    notice.append(reload);
    card.querySelector(".card-head").after(notice);
  }
  window.toast(t("parental.save_unknown_toast"));
}

async function submitKid(card, name) {
  statusEpoch += 1;
  const creating = card.hasAttribute("data-kid-new");
  let outcomeKnown = !creating;
  try {
    const res = await fetch(creating ? "/parental" : `/parental/${card.id}`, {
      method: "POST", body: kidFormBody(card, name), credentials: "same-origin", redirect: "manual",
    });
    if (redirectOk(res)) {
      window.location.assign(res.headers.get("Location") || "/parental");
      return;
    }
    outcomeKnown = outcomeKnown || res.status === 400 || res.status === 403 || res.status === 503;
    const error = res.headers.get("Content-Type")?.includes("application/json") ? await res.json() : {};
    if (!outcomeKnown) showUnknownChildCreate(card);
    else {
      if (creating && error.saved && error.child_id) {
        window.location.assign(`/parental?notice=saved#${error.child_id}`);
        return;
      }
      if (error.saved) {
        card.dataset.policyApplied = "0";
        syncKid(card);
        syncAllTriFromKids();
      }
      window.toast(error.error || t("parental.save_failed"));
    }
  } catch {
    if (!outcomeKnown) showUnknownChildCreate(card);
    else window.toast(t("parental.save_connection_failed"));
  } finally {
    card.dataset.pending = "0";
    if (typeof window.unlockActionButtons === "function") window.unlockActionButtons(card);
  }
}

function redirectOk(res) {
  return res.ok || res.status === 303 || res.type === "opaqueredirect";
}

function triServerMode(uiMode) {
  if (uiMode === "block") return "deny";
  if (uiMode === "allow") return "allow";
  return "schedule";
}

function allChildrenPhrase(uiMode, applied = true) {
  if (!applied) return t("parental.not_applied");
  if (!uiMode) return t("parental.individually");
  const mode = triServerMode(uiMode);
  if (mode === "deny") return t("parental.all_blocked");
  if (mode === "allow") return t("parental.all_allowed");
  return t("parental.all_schedule");
}

function syncAllTriFromKids() {
  const allTri = document.querySelector(".tri[data-all-mode]");
  if (!allTri) return;
  const children = [...document.querySelectorAll("article.card[id]")];
  const hasChildren = children.length > 0;
  allTri.querySelectorAll("button[data-mode]").forEach((button) => {
    button.disabled = !hasChildren;
  });
  const state = document.querySelector("#block-all-state");
  if (!hasChildren) {
    allTri.dataset.allMode = "schedule";
    markTri(allTri, "");
    if (state) state.textContent = NO_CHILDREN_MESSAGE;
    return;
  }
  const modes = new Set(
    children.map(
      (card) => card.querySelector(".tri[data-kid-mode]")?.dataset.kidMode || "schedule",
    ),
  );
  const mode = modes.size === 1 ? modes.values().next().value : "";
  const uiMode =
    mode === "deny" ? "block" : mode === "allow" ? "allow" : mode === "schedule" ? "schedule" : "";
  allTri.dataset.allMode = mode || "schedule";
  markTri(allTri, uiMode);
  const applied = !children.some((card) => card.dataset.policyApplied === "0");
  if (state) state.textContent = allChildrenPhrase(uiMode, applied);
}

async function postTriForm(tri, uiMode) {
  const action = tri?.dataset?.triAction || tri?.getAttribute?.("action");
  if (!action) return false;
  const body = new FormData();
  body.set("csrf", csrfToken());
  body.set("mode", triServerMode(uiMode));
  const ids = tri.dataset.allMode !== undefined
    ? [...document.querySelectorAll("article.card[id]")].map((card) => card.id)
    : [tri.closest("article.card[id]")?.id].filter(Boolean);
  for (const id of ids) body.append("ids", id);
  const res = await fetch(action, {
    method: "POST", body, credentials: "same-origin", redirect: "manual",
    headers: { "X-EZUI-Submit": "1" },
  });
  if (res.status === 503) {
    if (action.startsWith("/quick-toggle")) {
      window.location.assign("/quick-toggle");
      return false;
    }
    let data = null;
    try {
      data = await res.json();
    } catch {}
    window.toast?.(data?.error || t("parental.mode_failed"));
    if (data?.saved && tri.dataset.allMode === undefined) {
      const card = tri.closest("article.card[id]");
      tri.dataset.kidMode = triServerMode(uiMode);
      markTri(tri, uiMode);
      if (card) {
        card.dataset.policyApplied = "0";
        syncKid(card);
      }
      syncAllTriFromKids();
    }
    if (tri.dataset.allMode !== undefined) window.location.reload();
    return false;
  }
  const ok = redirectOk(res);
  if (ok) {
    if (tri.dataset.allMode !== undefined) {
      document.querySelectorAll("article.card[id]").forEach((item) => {
        delete item.dataset.policyApplied;
      });
    } else {
      const card = tri.closest("article.card[id]");
      if (card) delete card.dataset.policyApplied;
    }
  }
  return ok;
}

function triButtons(tri) {
  return [...(tri?.querySelectorAll("button[data-mode]") || [])];
}

function childActionPending(card) {
  return card?.dataset.pending === "1";
}

function setTriPending(tri, pending) {
  if (!tri) return;
  tri.dataset.pending = pending ? "1" : "0";
  const card = tri.closest("article.card");
  if (card) card.dataset.pending = pending ? "1" : "0";
  triButtons(tri).forEach((button) => {
    button.disabled = pending || !!card?.hasAttribute("data-kid-new");
  });
}

function pendingChildAction() {
  return [...document.querySelectorAll("article.card")].some((card) =>
    childActionPending(card),
  );
}

function bindTri(tri, apply) {
  if (!tri || tri.dataset.triBound) return;
  tri.dataset.triBound = "1";
  tri.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-mode]");
    if (!button || !tri.contains(button) || tri.dataset.pending === "1") return;
    const bulk = tri.dataset.allMode !== undefined;
    if (bulk && pendingChildAction()) {
      window.toast?.(t("parental.wait_change"));
      return;
    }
    const targets = bulk
      ? [tri, ...document.querySelectorAll("article.card[id] .tri[data-kid-mode]")]
      : [tri];
    const cards = bulk
      ? [...document.querySelectorAll("article.card[id]")]
      : [tri.closest("article.card[id]")].filter(Boolean);
    statusEpoch += 1;
    targets.forEach((item) => setTriPending(item, true));
    if (typeof window.lockActionButtons === "function") cards.forEach((card) => window.lockActionButtons(card));
    let applied = false;
    try {
      applied = (await apply(button.dataset.mode)) !== false;
    } catch {
      window.toast?.(t("parental.mode_failed"));
    } finally {
      targets.forEach((item) => setTriPending(item, false));
      if (typeof window.unlockActionButtons === "function") cards.forEach((card) => window.unlockActionButtons(card));
      if (applied) refreshKidStatuses();
    }
  });
}

function markTri(tri, uiMode) {
  tri.querySelectorAll("button[data-mode]").forEach((item) => {
    const on = item.dataset.mode === uiMode;
    item.classList.toggle("on", on);
    item.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function blankKid() {
  const tpl = document.querySelector("#blank-kid-template");
  if (!tpl?.content?.firstElementChild) return null;
  return tpl.content.firstElementChild.cloneNode(true);
}

function kidNameTaken(card, name) {
  const lower = name.toLowerCase();
  return [...document.querySelectorAll("article.card [data-kid-name]")].some((el) => {
    if (el.closest("article") === card) return false;
    return el.textContent.trim().toLowerCase() === lower;
  });
}

function saveKid(card) {
  if (card.hasAttribute("data-kid-new") && childCreateUnknown) {
    showUnknownChildCreate(card);
    return;
  }
  if (typeof window.discardOpenRows === "function" && !window.discardOpenRows(card)) return;
  const input = card.querySelector("[data-kid-name-input]");
  const name = input?.value.trim().replace(/\s+/g, " ") || "";
  input?.classList.remove("bad");
  if (!name) {
    input?.classList.add("bad");
    window.toast(t("parental.name_required"));
    return;
  }
  if (input && !kidNamePrefixOk(name)) {
    input.classList.add("bad");
    window.toast(t("parental.name_invalid"));
    return;
  }
  if (kidNameTaken(card, name)) {
    input?.classList.add("bad");
    window.toast(t("parental.name_taken"));
    return;
  }
  if (input) input.value = name;
  const kidName = card.querySelector("[data-kid-name]");
  if (kidName) kidName.textContent = name;
  window.toast(t("common.saving_changes"));
  card.dataset.pending = "1";
  if (typeof window.lockActionButtons === "function") window.lockActionButtons(card);
  submitKid(card, name);
}

function bindKid(card) {
  if (!card || card.dataset.kidBound) return;
  card.dataset.kidBound = "1";
  mountTimes(card.querySelector("table.time-table"));
  const tri = card.querySelector("[data-kid-mode]");
  tri?.querySelectorAll("button[data-mode]").forEach((btn) => {
    btn.type = "button";
    if (card.hasAttribute("data-kid-new")) btn.disabled = true;
  });
  bindTri(tri, async (mode) => {
    if (card.hasAttribute("data-kid-new")) return false;
    if (!tri?.dataset?.triAction) return false;
    if (!(await postTriForm(tri, mode))) return false;
    window.toast?.(t("parental.updated"));
    tri.dataset.kidMode = triServerMode(mode);
    markTri(tri, mode);
    syncKid(card);
    syncAllTriFromKids();
    return true;
  });
  if (card.hasAttribute("data-kid-new")) {
    const cancel = card.querySelector("[data-kid-cancel]");
    const save = card.querySelector("[data-kid-save]");
    cancel?.addEventListener("click", () => {
      if (typeof window.lockActionButtons === "function") window.lockActionButtons(card);
      card.querySelectorAll("table[data-kid-devices] tr[data-mac]").forEach(rememberDevice);
      card.remove();
      refreshKnownPools();
      syncAllTriFromKids();
    });
    save?.addEventListener("click", () => saveKid(card));
  }
  card.querySelector("[data-kid-delete]")?.addEventListener("click", (event) => {
    if (card.hasAttribute("data-kid-new")) {
      card.querySelectorAll("table[data-kid-devices] tr[data-mac]").forEach(rememberDevice);
      card.remove();
      refreshKnownPools();
      return;
    }
    const button = event.currentTarget;
    const action = button.dataset.kidDeleteAction;
    if (!action) return;
    const name =
      card.querySelector("[data-kid-name]")?.textContent?.trim() ||
      card.querySelector("[data-kid-name-input]")?.value?.trim() ||
      t("parental.this_child");
    const finish = async () => {
      statusEpoch += 1;
      card.querySelectorAll("table[data-kid-devices] tr[data-mac]").forEach(rememberDevice);
      card.dataset.pending = "1";
      if (typeof window.lockActionButtons === "function") window.lockActionButtons(card);
      const csrf = document.querySelector('meta[name="ezui-csrf"]')?.getAttribute("content") || "";
      const body = new FormData();
      body.set("csrf", csrf);
      let res;
      try {
        res = await fetch(action, { method: "POST", body, credentials: "same-origin", redirect: "manual" });
      } catch {
        card.dataset.pending = "0";
        if (typeof window.unlockActionButtons === "function") window.unlockActionButtons(card);
        if (typeof window.toast === "function") {
          window.toast(t("parental.delete_unknown"));
        }
        return;
      }
      if (!redirectOk(res)) {
        card.dataset.pending = "0";
        if (typeof window.unlockActionButtons === "function") window.unlockActionButtons(card);
        let message = t("parental.delete_failed");
        let data = null;
        try {
          data = await res.json();
          message = data.error || message;
        } catch {}
        if (typeof window.toast === "function") window.toast(message);
        if (data?.saved) {
          card.dataset.policyApplied = "0";
          syncKid(card);
          syncAllTriFromKids();
        }
        return;
      }
      card.remove();
      refreshKnownPools();
      if (typeof syncEmptyLists === "function") syncEmptyLists();
      syncAllTriFromKids();
    };
    if (typeof window.confirmDelete === "function") window.confirmDelete(button, finish, name);
    else finish();
  });
  bindGear(card.querySelector("[data-kid-gear]"));
  syncKid(card);
}

document.querySelectorAll("article.card[id], article.card[data-kid-new]").forEach(bindKid);
document.querySelectorAll("article.card[id]").forEach((card) => {
  if (!card.querySelector("[data-kid-edit]") || typeof window.bindEditableCard !== "function") return;
  window.bindEditableCard(card, {
    capture: captureKidCard,
    render: renderKidCard,
    submit: (target) => saveKid(target),
  });
});
rememberKnownFromDom();
if (typeof window.mountKnownFilters === "function") window.mountKnownFilters();
refreshKnownPools();
const liveKidPhrases = document.querySelector("[data-kid-bars]") || document.body.classList.contains("quick");
if (liveKidPhrases) {
  syncKids();
  refreshKidStatuses();
  if (typeof syncEmptyLists === "function") syncEmptyLists();
  window.setInterval(() => {
    refreshKidStatuses();
    syncKids();
  }, 60000);
}

applyWeekOrder();
document.querySelector("#week-start")?.addEventListener("change", () => applyWeekOrder());

document.querySelector("#add-child")?.addEventListener("click", () => {
  if (document.querySelector("article[data-kid-new]")) {
    window.toast(t("parental.save_first"));
    return;
  }
  const card = blankKid();
  const addBox = document.querySelector("#add-child")?.closest(".add-box");
  if (!card || !addBox) return;
  addBox.before(card);
  bindKid(card);
  card.querySelectorAll("table.fixed").forEach((table) => {
    if (typeof labelHeads === "function") labelHeads(table);
  });
  card.querySelectorAll("table[data-known]").forEach((table) => {
    if (typeof mountKnownFilter === "function") mountKnownFilter(table);
  });
  applyWeekOrder(card);
  refreshKnownPools();
  syncKid(card);
  syncAllTriFromKids();
  card.querySelector("[data-kid-name-input]")?.focus();
});

if (location.hash) {
  const card = document.getElementById(location.hash.slice(1));
  if (card) {
    card.querySelector("[data-kid-edit]")?.click();
    card.scrollIntoView({ block: "start" });
  }
}

function bindAllTri() {
  const allTri = document.querySelector(".tri[data-all-mode]");
  if (!allTri) return;
  allTri.querySelectorAll("button[data-mode]").forEach((btn) => {
    btn.type = "button";
  });
  bindTri(allTri, async (mode) => {
    const phrase = allChildrenPhrase(mode);
    if (!(await postTriForm(allTri, mode))) return false;
    document.querySelectorAll("article.card[id] .tri[data-kid-mode]").forEach((kidTri) => {
      kidTri.dataset.kidMode = triServerMode(mode);
      markTri(kidTri, mode);
    });
    syncAllTriFromKids();
    syncKids();
    window.toast?.(phrase);
    return true;
  });
}
bindAllTri();
syncAllTriFromKids();

const notice = new URLSearchParams(location.search).get("notice");
if (notice === "saved") {
  const url = new URL(location.href);
  url.searchParams.delete("notice");
  history.replaceState(null, "", url.pathname + url.search + url.hash);
  window.toast?.(t("parental.saved_not_applied"));
}
