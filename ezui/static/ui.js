let gaugeSeq = 0;

const TOAST_MS = 3000;
const TOAST_FADE_MS = 250;
let toastSeq = 0;

function toast(text) {
  let el = document.querySelector(".toast");
  if (!el) {
    el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
  } else {
    el.classList.remove("hide");
  }
  clearTimeout(toast._hide);
  clearTimeout(toast._remove);
  const seq = ++toastSeq;
  el.textContent = typeof trMsg === "function" ? trMsg(text) : text;
  toast._hide = window.setTimeout(() => {
    if (seq !== toastSeq) return;
    el.classList.add("hide");
    toast._remove = window.setTimeout(() => {
      if (seq !== toastSeq) return;
      el.remove();
    }, TOAST_FADE_MS);
  }, TOAST_MS);
}
window.toast = toast;

const TOAST_KEY = "ezui.toast";
const TOAST_RESTORE_MS = 10000;

function rememberToast(text) {
  try {
    sessionStorage.setItem(TOAST_KEY, JSON.stringify({ text, ts: Date.now() }));
  } catch {}
}
window.rememberToast = rememberToast;

function restoreToast() {
  let savedToast = null;
  try {
    savedToast = sessionStorage.getItem(TOAST_KEY);
    sessionStorage.removeItem(TOAST_KEY);
  } catch {
    return;
  }
  try {
    const saved = JSON.parse(savedToast || "null");
    const age = Date.now() - Number(saved?.ts);
    if (saved?.text && Number.isFinite(age) && age >= 0 && age < TOAST_RESTORE_MS) {
      toast(saved.text);
    }
  } catch {}
}
restoreToast();

document.querySelectorAll("[data-toast-on-load]").forEach((el) => {
  toast(el.dataset.toastOnLoad);
});

function foldOf(el) {
  const parent = el.parentElement;
  if (parent && parent.classList.contains("fold")) return parent;
  const wrap = document.createElement("div");
  wrap.className = "fold";
  if (!el.classList.contains("hidden")) {
    wrap.classList.add("open");
    wrap.style.maxHeight = "none";
  }
  el.before(wrap);
  wrap.append(el);
  return wrap;
}

function watchFold(wrap, after) {
  if (wrap._foldDone) wrap.removeEventListener("transitionend", wrap._foldDone);
  wrap._foldDone = (event) => {
    if (event.target !== wrap || event.propertyName !== "max-height") return;
    wrap.removeEventListener("transitionend", wrap._foldDone);
    wrap._foldDone = null;
    after();
  };
  wrap.addEventListener("transitionend", wrap._foldDone);
}

function setShown(el, show, animate) {
  if (!el) return;
  const existing = el.parentElement && el.parentElement.classList.contains("fold") ? el.parentElement : null;
  const current = existing ? existing.classList.contains("open") : !el.classList.contains("hidden");
  if (current === !!show) return;
  const wrap = foldOf(el);
  if (!animate) {
    wrap.style.transition = "none";
    wrap.hidden = !show;
    el.classList.toggle("hidden", !show);
    wrap.classList.toggle("open", !!show);
    wrap.style.maxHeight = show ? "none" : "0px";
    void wrap.offsetHeight;
    wrap.style.transition = "";
    return;
  }
  if (show) {
    wrap.hidden = false;
    el.classList.remove("hidden");
    wrap.style.maxHeight = "none";
    const height = Math.max(el.scrollHeight, el.offsetHeight);
    wrap.style.maxHeight = "0px";
    void wrap.offsetHeight;
    wrap.classList.add("open");
    wrap.style.maxHeight = height ? `${height}px` : "none";
    const settle = () => {
      if (wrap.classList.contains("open")) wrap.style.maxHeight = "none";
    };
    watchFold(wrap, settle);
    window.setTimeout(settle, 320);
    return;
  }
  wrap.hidden = false;
  wrap.style.maxHeight = `${wrap.scrollHeight}px`;
  void wrap.offsetHeight;
  wrap.classList.remove("open");
  wrap.style.maxHeight = "0px";
  const finishHide = () => {
    if (wrap.classList.contains("open")) return;
    el.classList.add("hidden");
    wrap.hidden = true;
  };
  watchFold(wrap, finishHide);
  window.setTimeout(finishHide, 320);
}
window.setShown = setShown;

function needle(pct, prominent) {
  const rot = -90 + Math.max(0, Math.min(100, pct)) * 1.8;
  const half = prominent ? 3.2 : 2.2;
  const color = prominent ? "#1c2430" : "#7d8b99";
  const points = `100,8 ${100 - half},36 ${100 + half},36`;
  return `<g transform="rotate(${rot}, 100, 100)"><polygon points="${points}" fill="${color}"/></g>`;
}

function heatStops() {
  const marks = [
    [0, "#4caf50"],
    [20, "#4caf50"],
    [30, "#ffc107"],
    [70, "#ffc107"],
    [80, "#f44336"],
    [100, "#f44336"],
  ];
  return marks
    .map(([pct, color]) => {
      const x = 100 + 80 * Math.cos(((180 - pct * 1.8) * Math.PI) / 180);
      const offset = ((x - 20) / 160) * 100;
      return `<stop offset="${offset.toFixed(2)}%" stop-color="${color}"/>`;
    })
    .join("");
}

function gauge(label, value, sub, pct, heat) {
  gaugeSeq += 1;
  const id = `heat-${gaugeSeq}`;
  const color = heat ? `url(#${id})` : "#4caf50";
  return `<div class="gauge-wrap"><svg viewBox="0 0 200 118" class="gauge-svg">
    <defs><linearGradient id="${id}" x1="20" y1="100" x2="180" y2="100">${heatStops()}</linearGradient></defs>
    <path d="M20 100 A80 80 0 0 1 180 100" fill="none" stroke="${color}" stroke-width="16" stroke-linecap="round"/>
    ${needle(pct, true)}
    <text class="gauge-value" x="100" y="82" text-anchor="middle">${value}</text>
    <text class="gauge-sub" x="100" y="104" text-anchor="middle">${sub}</text>
  </svg><div class="gauge-label">${label}</div></div>`;
}

function speedOne(bps) {
  let div = 1;
  let unit = "bps";
  if (bps >= 1e9) {
    div = 1e9;
    unit = "Gbps";
  } else if (bps >= 1e6) {
    div = 1e6;
    unit = "Mbps";
  } else if (bps >= 1e3) {
    div = 1e3;
    unit = "Kbps";
  }
  return { value: String(Math.round(bps / div)), unit };
}

function bytesText(value) {
  let size = Number(value) || 0;
  for (const unit of ["B", "KB", "MB", "GB", "TB"]) {
    if (size < 1024 || unit === "TB") return `${size.toFixed(1)} ${unit}`;
    size /= 1024;
  }
  return `${value} B`;
}

function bytesPairText(used, total) {
  const usedText = bytesText(used);
  const totalText = bytesText(total);
  const usedParts = usedText.split(" ");
  const totalParts = totalText.split(" ");
  if (usedParts[1] === totalParts[1]) {
    return `${usedParts[0]}/${totalParts[0]} ${usedParts[1]}`;
  }
  return `${usedText}/${totalText}`;
}

function percentText(used, total) {
  return total ? Math.round((100 * used) / total) : 0;
}

function shortCount(value) {
  const count = Number(value) || 0;
  if (count >= 1e6) return `${(count / 1e6).toFixed(1)}M`;
  if (count >= 1e3) return `${(count / 1e3).toFixed(1)}K`;
  return String(count);
}

function formatUptime(seconds) {
  if (seconds === null || seconds === undefined || seconds === "") return "-";
  const total = Number(seconds);
  if (!Number.isFinite(total) || total < 0) return "-";
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const day = t("time.day_short");
  const hour = t("time.hour_short");
  const minute = t("time.minute_short");
  if (days) return `${days}${day} ${hours}${hour} ${minutes}${minute}`;
  return `${hours}${hour} ${minutes}${minute}`;
}

function observationGauges(observation) {
  const cpu = observation.cpu || {};
  const memory = observation.memory;
  const disk = observation.disk;
  const connections = observation.connections || {};
  const connectionPct = connections.max
    ? Math.min(100, Math.round((100 * connections.count) / connections.max))
    : 0;
  return [
    {
      label: t("dashboard.cpu"),
      value: cpu.pct == null ? "-" : `${cpu.pct}%`,
      sub: cpu.temp_c == null ? "-" : `${Math.round(cpu.temp_c)}°C`,
      pct: cpu.pct || 0,
      heat: true,
    },
    {
      label: t("dashboard.memory"),
      value: memory ? `${percentText(memory.used, memory.total)}%` : "-",
      sub: memory ? bytesPairText(memory.used, memory.total) : "",
      pct: memory ? percentText(memory.used, memory.total) : 0,
      heat: true,
    },
    {
      label: t("dashboard.disk"),
      value: disk ? `${percentText(disk.used, disk.total)}%` : "-",
      sub: disk ? bytesPairText(disk.used, disk.total) : "",
      pct: disk ? percentText(disk.used, disk.total) : 0,
      heat: true,
    },
    {
      label: t("dashboard.connections"),
      value: connections.count == null ? "-" : String(connections.count),
      sub: t("dashboard.active"),
      pct: connectionPct,
      heat: true,
    },
  ];
}

function paintGauges(root, observation) {
  if (observation) {
    const box = root.querySelector("[data-gauges]");
    if (box) {
      box.innerHTML = observationGauges(observation)
        .map((row) => gauge(row.label, row.value, row.sub, Number(row.pct) || 0, !!row.heat))
        .join("");
    }
    root.querySelectorAll("[data-speed-down]").forEach((el) => {
      const rate = (observation.ifaces || []).find((row) => row.name === el.dataset.iface) || {};
      const down = Number(rate.down) || 0;
      const up = Number(rate.up) || 0;
      const downSpeed = speedOne(down);
      const upSpeed = speedOne(up);
      const link = 1e9;
      el.innerHTML =
        gauge(t("dashboard.down"), downSpeed.value, downSpeed.unit, (down / link) * 100, false) +
        gauge(t("dashboard.up"), upSpeed.value, upSpeed.unit, (up / link) * 100, false);
    });
  }
}

function paintOverview(observation, timezone) {
  const line = document.querySelector("[data-overview]");
  if (!line || !observation) return;
  if (timezone) window._ezuiDashboardTimezone = timezone;
  const connections = observation.connections || {};
  line.textContent =
    `${formatClockText(new Date(observation.now), window._ezuiDashboardTimezone)} · ` +
    `${t("dashboard.uptime", { value: formatUptime(observation.uptime) })} · ` +
    `${t("dashboard.wan_ip", { value: observation.wan || t("dashboard.none") })} · ` +
    `${t("dashboard.active_connections", { value: connections.count ?? "-" })}`;
}

function paintUptimes(uptimes) {
  Object.entries(uptimes || {}).forEach(([name, seconds]) => {
    const line = document.querySelector(`[data-iface-up="${name}"]`);
    if (line) line.textContent = formatUptime(seconds);
  });
}

function paintCounters(root) {
  root.querySelectorAll("[data-counter]").forEach((el) => {
    if (el.dataset.bytes === "") {
      el.textContent = "-";
      return;
    }
    el.textContent = `${bytesText(Number(el.dataset.bytes) || 0)} ${t("dashboard.packets", { count: shortCount(el.dataset.packets) })}`;
  });
}

function paintDashboard(observation, uptimes, timezone) {
  paintOverview(observation, timezone);
  paintGauges(document, observation);
  paintUptimes(uptimes);
  paintCounters(document);
}

function actionButtons(card) {
  if (!card) return [];
  return [
    ...card.querySelectorAll(
      "[data-net-edit], [data-set-edit], [data-kid-edit], [data-net-save], [data-set-save], [data-kid-save], [data-net-cancel], [data-set-cancel], [data-kid-cancel], [data-confirm-del], [data-kid-delete], [data-kid-mode] button[data-mode]",
    ),
  ];
}

function lockActionButtons(card) {
  actionButtons(card).forEach((button) => {
    button.disabled = true;
  });
}

function unlockActionButtons(card) {
  if (card?.dataset.pending === "1") return;
  const newChild = card?.hasAttribute("data-kid-new");
  actionButtons(card).forEach((button) => {
    if (newChild && button.matches("[data-kid-mode] button[data-mode]")) return;
    button.disabled = false;
  });
  card?.dispatchEvent(new Event("change", { bubbles: true }));
}

window.lockActionButtons = lockActionButtons;
window.unlockActionButtons = unlockActionButtons;

function lockCard(form) {
  const locked = !form.classList.contains("editing");
  const wanDhcp = document.querySelector("#wan-proto")?.checked;
  const fieldset = form.querySelector("fieldset.net-fields");
  const netPage = document.body.classList.contains("net");
  const scope = netPage && fieldset ? fieldset : fieldset || form;
  const vlanOff = form.querySelector("[data-vlan]") && !form.querySelector("[data-vlan]").checked;
  scope.querySelectorAll("input, select, textarea").forEach((el) => {
    if (
      el.type === "hidden" ||
      el.dataset.keepDisabled === "1" ||
      el.matches("[data-mode]") ||
      el.matches("[data-live]")
    )
      return;
    if (
      locked &&
      !form.dataset.applicationPending &&
      el.matches("[data-key-enabled], .ssh-expiry-panel input[type='radio']")
    )
      return;
    if (vlanOff && el.closest("[data-vlan-on]")) {
      el.disabled = true;
      return;
    }
    if (fieldset && el.matches("[data-wan-live], [data-wan-dns]")) {
      el.disabled = locked || !!wanDhcp;
      return;
    }
    if (fieldset && el.closest(".checks") && !locked) return;
    el.disabled = locked;
  });
  if (fieldset && locked) {
    fieldset.querySelectorAll(".checks input").forEach((el) => {
      if (el.dataset.keepDisabled !== "1") el.disabled = true;
    });
  }
  if (fieldset && !locked && typeof window.syncPorts === "function") window.syncPorts();
}
window.lockCard = lockCard;

function relockAllCards() {
  document.querySelectorAll("form.card, form.set, form.plain, article.card").forEach((form) => {
    if (form.querySelector("[data-net-edit], [data-set-edit], [data-kid-edit]")) lockCard(form);
  });
}
window.relockAllCards = relockAllCards;

function confirmDelete(button, done, detail, message) {
  if (button.classList.contains("icon-trash")) {
    done();
    return;
  }
  const now = Date.now();
  const armed = Number(button.dataset.armed || 0);
  if (armed && now - armed < 5000) {
    delete button.dataset.armed;
    button.classList.remove("armed");
    done();
    return;
  }
  button.dataset.armed = String(now);
  button.classList.add("armed");
  const text = button.querySelector(".btn-label");
  const previous = text ? text.textContent : "";
  if (text) text.textContent = t("common.confirm");
  window.setTimeout(() => {
    if (!button.isConnected || button.dataset.armed !== String(now)) return;
    button.classList.remove("armed");
    if (text) text.textContent = previous;
    delete button.dataset.armed;
  }, 5000);
  toast(message || t("common.delete_confirm", {
    name: detail || t("common.this_item"),
  }));
}
window.confirmDelete = confirmDelete;

function holdOpenRows(form) {
  form.querySelectorAll("tr[data-draft] :is(input, select, textarea), tr[data-more] :is(input, select, textarea), tr[data-editing] :is(input, select, textarea)").forEach((el) => {
    if (el.disabled) return;
    el.dataset.draftHold = "1";
    el.disabled = true;
  });
}

function releaseOpenRows(form) {
  form.querySelectorAll("[data-draft-hold]").forEach((el) => {
    el.disabled = false;
    delete el.dataset.draftHold;
  });
}

function discardOpenRows(root) {
  if (!root || discardOpenRows._busy) return false;
  discardOpenRows._busy = true;
  try {
    const open = [...root.querySelectorAll("tr")].filter(
      (row) => !row.hasAttribute("data-draft") && row.querySelector("[data-row-cancel]"),
    );
    for (const row of open) {
      row.querySelector("[data-row-cancel]").click();
      if (row.isConnected && row.querySelector("[data-row-cancel]")) return false;
    }
    return true;
  } finally {
    discardOpenRows._busy = false;
  }
}
window.holdOpenRows = holdOpenRows;
window.releaseOpenRows = releaseOpenRows;
window.discardOpenRows = discardOpenRows;

function pwOk(value) {
  return value.length >= 8 && /\d/.test(value) && /[^A-Za-z0-9]/.test(value);
}
window.passwordOk = pwOk;

function paintPwRules() {
  document.querySelectorAll("[data-pw-rules]").forEach((list) => {
    const id = list.dataset.pwRules;
    const input = id ? document.getElementById(id) : null;
    const value = input ? input.value : "";
    list.querySelectorAll("[data-need]").forEach((item) => {
      const need = item.dataset.need;
      let met = false;
      if (need === "len") met = value.length >= 8;
      else if (need === "num") met = /\d/.test(value);
      else if (need === "spec") met = /[^A-Za-z0-9]/.test(value);
      else if (need === "match") {
        const other = document.getElementById(list.dataset.pwMatch || "");
        met = value.length > 0 && other && value === other.value;
      }
      item.classList.toggle("met", met);
    });
  });
}

document.querySelectorAll("[data-pw-rules]").forEach((list) => {
  const input = document.getElementById(list.dataset.pwRules || "");
  if (input) input.addEventListener("input", paintPwRules);
  const match = list.dataset.pwMatch;
  if (match) {
    const other = document.getElementById(match);
    if (other) other.addEventListener("input", paintPwRules);
  }
});
paintPwRules();

function bindPasswordSubmit(form, nextId, againId) {
  if (!form) return;
  form.addEventListener("submit", (event) => {
    const next = form.querySelector(nextId);
    const again = form.querySelector(againId);
    if (!next || !pwOk(next.value)) {
      event.preventDefault();
      if (next) next.classList.add("bad");
      return;
    }
    if (!again || next.value !== again.value) {
      event.preventDefault();
      if (again) again.classList.add("bad");
    }
  });
}
bindPasswordSubmit(document.querySelector("#setup-password"), "#setup-pass", "#setup-pass-2");

const clock = document.querySelector("#clock-now");
const hostInput = document.querySelector("#hostname");
const hostView = document.querySelector("[data-host-view]");
const zoneInput = document.querySelector("#timezone");
const trunkSelect = document.querySelector("#tz-trunk");
const citySelect = document.querySelector("#tz-city");
const zoneView = document.querySelector("[data-zone-view]");
const weekSelect = document.querySelector("#week-start");
const weekView = document.querySelector("[data-week-view]");

const TZ_ALIASES = {
  "Asia/Calcutta": "Asia/Kolkata",
  "Asia/Saigon": "Asia/Ho_Chi_Minh",
  "Asia/Katmandu": "Asia/Kathmandu",
  "US/Eastern": "America/New_York",
  "US/Central": "America/Chicago",
  "US/Mountain": "America/Denver",
  "US/Pacific": "America/Los_Angeles",
  "US/Hawaii": "Pacific/Honolulu",
  "US/Alaska": "America/Anchorage",
  "Canada/Eastern": "America/Toronto",
  "Canada/Central": "America/Winnipeg",
  "Canada/Mountain": "America/Edmonton",
  "Canada/Pacific": "America/Vancouver",
  "Israel": "Asia/Jerusalem",
  "Japan": "Asia/Tokyo",
  "Singapore": "Asia/Singapore",
  "Hongkong": "Asia/Hong_Kong",
  "Egypt": "Africa/Cairo",
  "GMT": "Etc/GMT",
  "UTC": "UTC",
};

function loadTzCatalog() {
  const el = document.querySelector("#tz-catalog");
  if (!el) return [];
  try {
    const data = JSON.parse(el.textContent || "[]");
    return Array.isArray(data) ? data.map(String) : [];
  } catch {
    return [];
  }
}

const TZ_UTC_STEM = "<UTC/GMT>";

function tzParts(zone) {
  const text = String(zone || "");
  const cut = text.lastIndexOf("/");
  if (cut < 0) return { trunk: text, city: "" };
  return { trunk: text.slice(0, cut), city: text.slice(cut + 1) };
}

function isUtcGmtZone(zone) {
  return zone === "UTC" || String(zone).startsWith("Etc/");
}

function tzTrunkOf(zone) {
  if (isUtcGmtZone(zone)) return TZ_UTC_STEM;
  return tzParts(zone).trunk;
}

function tzSort(a, b) {
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
}

function tzZoneSort(a, b) {
  if (a === "UTC") return -1;
  if (b === "UTC") return 1;
  return tzSort(a, b);
}

function tzLabel(value) {
  return String(value || "").replace(/_/g, " ");
}

function tzTrunkLabel(trunk) {
  return trunk === TZ_UTC_STEM ? TZ_UTC_STEM : tzLabel(trunk);
}

function tzCityLabel(zone) {
  if (zone === "UTC") return "UTC";
  if (String(zone).startsWith("Etc/")) return zone.slice(4);
  return tzLabel(tzParts(zone).city);
}

function buildTzIndex(zones) {
  const trunks = new Map();
  zones.forEach((zone) => {
    const trunk = tzTrunkOf(zone);
    if (!trunks.has(trunk)) trunks.set(trunk, []);
    trunks.get(trunk).push(zone);
  });
  trunks.forEach((list, trunk) => list.sort(trunk === TZ_UTC_STEM ? tzZoneSort : tzSort));
  return trunks;
}

function fillTrunkSelect(select, trunks, selected) {
  if (!select) return;
  select.innerHTML = "";
  trunks.forEach((trunk) => {
    const option = document.createElement("option");
    option.value = trunk;
    option.textContent = tzTrunkLabel(trunk);
    if (trunk === selected) option.selected = true;
    select.append(option);
  });
}

function fillCitySelect(select, zones, selected) {
  if (!select) return;
  select.innerHTML = "";
  zones.forEach((zone) => {
    const option = document.createElement("option");
    option.value = zone;
    option.textContent = tzCityLabel(zone);
    if (zone === selected) option.selected = true;
    select.append(option);
  });
}

function resolveTz(zone, catalog) {
  const want = TZ_ALIASES[zone] || zone;
  if (catalog.includes(want)) return want;
  if (catalog.includes(zone)) return zone;
  return "";
}

function syncTzHidden() {
  if (!zoneInput || !trunkSelect) return;
  if (citySelect && !citySelect.disabled && citySelect.value) {
    zoneInput.value = citySelect.value;
    return;
  }
  zoneInput.value = trunkSelect.value === TZ_UTC_STEM ? "UTC" : trunkSelect.value;
}

function paintTzCity() {
  if (!trunkSelect || !citySelect) return;
  const zones = tzIndex.get(trunkSelect.value) || [];
  if (!zones.length) {
    citySelect.innerHTML = "";
    citySelect.disabled = true;
    citySelect.dataset.keepDisabled = "1";
    syncTzHidden();
    return;
  }
  delete citySelect.dataset.keepDisabled;
  citySelect.disabled = false;
  const keep = citySelect.value;
  const pick = zones.includes(keep) ? keep : zones[0];
  fillCitySelect(citySelect, zones, pick);
  syncTzHidden();
}

function setTimezone(zone) {
  if (!trunkSelect || !tzIndex.size) return false;
  const trunk = tzTrunkOf(zone);
  if (!tzIndex.has(trunk)) return false;
  trunkSelect.value = trunk;
  paintTzCity();
  if (!citySelect.disabled) {
    const zones = tzIndex.get(trunk) || [];
    if (zones.includes(zone)) citySelect.value = zone;
  }
  syncTzHidden();
  return true;
}
window.setTimezone = setTimezone;

const tzCatalog = loadTzCatalog();
const tzIndex = buildTzIndex(tzCatalog);
if (trunkSelect && tzIndex.size) {
  const initialZone = zoneInput?.value || "UTC";
  fillTrunkSelect(trunkSelect, [...tzIndex.keys()].sort(tzSort), tzTrunkOf(initialZone));
  if (!setTimezone(initialZone)) {
    paintTzCity();
    syncTzHidden();
  }
  trunkSelect.addEventListener("change", () => {
    paintTzCity();
    syncReadouts();
    paintClock();
  });
  citySelect?.addEventListener("change", () => {
    syncTzHidden();
    syncReadouts();
    paintClock();
  });
}

function formatClockText(date, timeZone) {
  try {
    const fmt = new Intl.DateTimeFormat(document.documentElement.lang === "ru" ? "ru-RU" : "en-US", {
      timeZone: timeZone || undefined,
      weekday: "short",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
    const map = Object.fromEntries(fmt.formatToParts(date).map((part) => [part.type, part.value]));
    return `${map.weekday} ${map.month} ${map.day} ${map.hour}:${map.minute}:${map.second}`;
  } catch {
    return "";
  }
}

let clockSample = null;
const initialServerMs = Number(document.documentElement?.dataset?.serverNow);
if (Number.isFinite(initialServerMs) && initialServerMs > 0) {
  clockSample = { serverMs: initialServerMs, monotonicMs: performance.now() };
}

function sampleClock(nowMs) {
  if (typeof nowMs === "number" && nowMs > 0) {
    clockSample = { serverMs: nowMs, monotonicMs: performance.now() };
  }
}

function routerClockDate() {
  if (!clockSample) return new Date();
  return new Date(clockSample.serverMs + (performance.now() - clockSample.monotonicMs));
}
window.routerNowSeconds = () => routerClockDate().getTime() / 1000;

function refreshClock() {
  fetch("/settings/clock.json", { headers: { Accept: "application/json" }, cache: "no-store" })
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (typeof data?.now !== "number") return;
      sampleClock(data.now);
      paintClock();
    })
    .catch(() => {});
}

function paintClock() {
  if (!clock) return;
  const date = routerClockDate();
  const timeForm = document.querySelector("#time-settings");
  if (timeForm?.classList.contains("editing") && zoneInput?.value) {
    const text = formatClockText(date, zoneInput.value);
    if (text) {
      clock.textContent = text;
      return;
    }
  }
  const text = formatClockText(date, zoneInput?.value || undefined);
  if (text) clock.textContent = text;
}
if (clock) {
  paintClock();
  refreshClock();
  window.setInterval(paintClock, 1000);
  window.addEventListener("focus", refreshClock);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshClock();
  });
}

const syncReadouts = () => {
  if (hostInput && hostView) hostView.textContent = hostInput.value.trim();
  if (zoneInput && zoneView) zoneView.textContent = tzLabel(zoneInput.value);
  if (weekSelect && weekView) weekView.textContent = weekSelect.selectedOptions[0]?.textContent || "";
};
[hostInput, weekSelect].forEach((el) => {
  if (el) el.addEventListener("input", syncReadouts);
  if (el) el.addEventListener("change", syncReadouts);
});
syncReadouts();

const sshBox = document.querySelector("#ssh-on");
const sshKeys = document.querySelector("#ssh-keys");
const syncSsh = () => {
  if (sshKeys) setShown(sshKeys, !!sshBox?.checked, sshBox?.dataset.shown === "1");
  if (sshBox && sshBox.dataset.shown !== "1") sshBox.dataset.shown = "1";
};
if (sshBox) {
  sshBox.addEventListener("change", syncSsh);
  syncSsh();
}

const sshPasswordBox = document.querySelector("#ssh-password");
if (sshPasswordBox) {
  let armedUntil = 0;
  let armedTimer = 0;
  sshPasswordBox.addEventListener("change", (event) => {
    if (!event.isTrusted) armedUntil = 0;
  });
  sshPasswordBox.addEventListener("click", () => {
    if (sshPasswordBox.checked) {
      armedUntil = 0;
      window.clearTimeout(armedTimer);
      return;
    }
    const now = Date.now();
    if (now < armedUntil) {
      armedUntil = 0;
      window.clearTimeout(armedTimer);
      return;
    }
    armedUntil = now + 5000;
    sshPasswordBox.checked = true;
    toast(t("settings.ssh_password_confirm"));
    window.clearTimeout(armedTimer);
    armedTimer = window.setTimeout(() => {
      armedUntil = 0;
    }, 5000);
  });
}

document.querySelector("#sync-time")?.addEventListener("click", () => {
  const timeForm = document.querySelector("#time-settings");
  if (timeForm && !timeForm.classList.contains("editing")) {
    timeForm.querySelector("[data-set-edit]")?.click();
  }
  const clientMs = document.querySelector("#client-ms");
  if (clientMs) clientMs.value = "1";
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const matched = resolveTz(browserZone, tzCatalog);
  if (matched && setTimezone(matched)) {
    if (weekSelect && typeof weekFromZone === "function") {
      weekSelect.value = weekFromZone(matched);
    }
    syncReadouts();
    paintClock();
    toast(t("settings.synced_time"));
    return;
  }
  if (weekSelect && typeof weekFromZone === "function") {
    weekSelect.value = weekFromZone(browserZone);
  }
  syncReadouts();
  paintClock();
  toast(t("settings.timezone_missing"));
});

const restoreButton = document.querySelector("#backup-restore");
const restoreFile = document.querySelector("#backup-file");
let restoreNeedsInspection = false;

function showRestoreInspection(message, retry) {
  restoreNeedsInspection = true;
  if (restoreButton) restoreButton.disabled = true;
  if (restoreFile) {
    restoreFile.value = "";
    restoreFile.disabled = true;
  }
  const notice = document.createElement("section");
  notice.className = "flash";
  notice.dataset.restoreOutcome = "1";
  const text = document.createElement("p");
  text.textContent = typeof trMsg === "function" ? trMsg(message) : message;
  notice.append(text);
  if (retry) {
    const form = document.createElement("form");
    form.method = "POST";
    form.action = retry;
    form.dataset.applicationPending = retry;
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      window.submitCardForm(form, {
        applicationOnly: true,
        waitMessage: t("settings.applying"),
      });
    });
    const csrf = document.createElement("input");
    csrf.type = "hidden";
    csrf.name = "csrf";
    csrf.value = csrfFromMeta();
    const button = document.createElement("button");
    button.type = "submit";
    button.textContent = t("settings.retry_current");
    form.append(csrf, button);
    notice.append(form);
  }
  const inspect = document.createElement("a");
  inspect.href = "/settings";
  inspect.textContent = t("settings.reload_inspect");
  notice.append(inspect);
  restoreButton?.closest("section, form, .card")?.append(notice);
}

restoreButton?.addEventListener("click", () => {
  if (restoreNeedsInspection || restoreButton.dataset.submitting === "1") return;
  const file = restoreFile?.files?.[0];
  if (!file) {
    restoreFile?.click();
    return;
  }
  confirmDelete(
    restoreButton,
    async () => {
      restoreButton.dataset.submitting = "1";
      restoreButton.disabled = true;
      const body = new FormData();
      body.set("csrf", csrfFromMeta());
      body.set("upload", file);
      let res;
      let data;
      try {
        res = await fetch("/settings/restore", {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
        });
        data = await res.json();
      } catch {
        if (res && (res.status === 400 || res.status === 403)) {
          restoreButton.dataset.submitting = "";
          restoreButton.disabled = false;
          toast(t("settings.restore_rejected"));
          return;
        }
        showRestoreInspection(t("settings.restore_unknown"));
        return;
      }
      if (!res.ok || !data?.ok) {
        toast(data?.error || t("settings.restore_failed_toast"));
        if (data?.saved || data?.recovery_incomplete) {
          showRestoreInspection(data.error, data.recovery_incomplete ? null : data.retry);
        } else if (res.status !== 400 && res.status !== 403) {
          showRestoreInspection(t("settings.restore_unknown"));
        } else {
          restoreButton.dataset.submitting = "";
          restoreButton.disabled = false;
        }
        return;
      }
      showRestoreInspection(data.message || t("settings.restore_requested"));
    },
    t("settings.restoring_backup"),
    t("settings.restore_confirm"),
  );
});

function portOk(value) {
  const text = String(value ?? "");
  if (text === "") return true;
  if (!text.trim()) return false;
  for (const chunk of text.split(",")) {
    if (!chunk.trim()) return false;
    for (const part of chunk.trim().split(/\s+/)) {
      const ends = part.split("-");
      if (ends.length === 2) {
        if (!ends.every((item) => /^[0-9]+$/.test(item))) return false;
        const start = Number(ends[0]);
        const end = Number(ends[1]);
        if (start < 1 || end > 65535 || start > end) return false;
        continue;
      }
      if (ends.length !== 1 || !/^[0-9]+$/.test(part)) return false;
      const number = Number(part);
      if (number < 1 || number > 65535) return false;
    }
  }
  return true;
}

const ADBLOCK_PAUSE_ICON = svgIcon("pause");
const ADBLOCK_PLAY_ICON = svgIcon("play");

function syncAdblockPause(paused) {
  document.querySelectorAll("[data-adblock-pause-btn]").forEach((button) => {
    button.dataset.adblockPaused = paused ? "1" : "0";
    const icon = paused ? ADBLOCK_PLAY_ICON : ADBLOCK_PAUSE_ICON;
    const text = paused ? t("adblock.resume") : t("adblock.pause");
    const toastText = paused ? t("adblock.resumed_toast") : t("adblock.paused_toast");
    button.setAttribute("aria-label", text);
    button.dataset.toast = toastText;
    button.innerHTML = `${icon}<span class="btn-label">${text}</span>`;
  });
}
window.syncAdblockPause = syncAdblockPause;

document.querySelectorAll("button[data-toast]").forEach((button) => {
  button.addEventListener("click", () => {
    if (button.closest("[data-adblock-act]")) return;
    if (button.dataset.toast) toast(button.dataset.toast);
  });
});

document.querySelectorAll("[data-adblock-pause-btn]").forEach((button) => {
  syncAdblockPause(button.dataset.adblockPaused === "1");
});

let adblockGen = 0;
let adblockAction = 0;
let adblockDesired = null;
let adblockBusy = true;
let adblockLastError = "";
let adblockLocked = !!document.querySelector("[data-adblock-enabled][disabled]");

function adblockSettled(view) {
  if (!view || view.restarting) return false;
  if (view.application?.state === "pending") return false;
  return ["running", "paused", "off", "loading"].includes(view.runtime);
}

function adblockDesiredMatches(view) {
  if (!adblockDesired) return true;
  if (typeof adblockDesired.paused === "boolean" && view.paused !== adblockDesired.paused) {
    return false;
  }
  if (typeof adblockDesired.enabled === "boolean" && view.enabled !== adblockDesired.enabled) {
    return false;
  }
  return true;
}

function adblockEnabledNow(view) {
  if (adblockDesired && typeof adblockDesired.enabled === "boolean") return adblockDesired.enabled;
  if (view && typeof view.enabled === "boolean") return view.enabled;
  return !!document.querySelector("[data-adblock-enabled]")?.checked;
}

function applyAdblockControls(locked, enabled) {
  adblockLocked = locked;
  document.querySelectorAll("[data-adblock-enabled], [data-adblock-act]").forEach((el) => {
    if (el.matches("[data-adblock-enabled]")) {
      el.disabled = locked;
    } else {
      el.disabled = locked || (!el.hasAttribute("data-adblock-restart") && !enabled);
    }
  });
  adblockBusy = locked;
}

function adblockSaveBlocked(form) {
  if (!adblockLocked || !isAdblockForm(form)) return false;
  toast(t("adblock.not_ready"));
  return true;
}
window.adblockSaveBlocked = adblockSaveBlocked;

function lockAdblockControls() {
  applyAdblockControls(true, adblockEnabledNow(null));
}

function beginAdblockAction(desired) {
  adblockGen += 1;
  adblockAction += 1;
  adblockDesired = desired || null;
  lockAdblockControls();
}

function endAdblockAction() {
  adblockAction = Math.max(0, adblockAction - 1);
  adblockGen += 1;
  if (window.refreshAdblockStatus) window.refreshAdblockStatus();
}

function adblockRuntimeLabel(runtime) {
  return {
    running: t("adblock.runtime_running"),
    paused: t("adblock.runtime_paused"),
    off: t("adblock.runtime_off"),
    loading: t("adblock.runtime_loading"),
  }[runtime] || runtime;
}

function applyAdblockLive(data) {
  if (!data) return;
  const view = data.adblock || data;
  const outcome = view.application;
  if (outcome?.state === "failed" && outcome.error) {
    if (adblockLastError !== outcome.error) {
      toast(outcome.error);
      adblockLastError = outcome.error;
    }
    adblockDesired = null;
  } else {
    adblockLastError = "";
  }
  const runtimeEl = document.querySelector("[data-adblock-runtime]");
  const domainsEl = document.querySelector("[data-adblock-domains]");
  if (domainsEl && view.domains !== undefined) domainsEl.textContent = view.domains;
  if (runtimeEl && view.runtime) runtimeEl.textContent = adblockRuntimeLabel(view.runtime);
  if (typeof view.paused === "boolean") {
    const paused =
      adblockDesired && typeof adblockDesired.paused === "boolean"
        ? adblockDesired.paused
        : view.paused;
    syncAdblockPause(paused);
  }
  if (typeof view.enabled === "boolean") {
    const enabled = adblockEnabledNow(view);
    document.querySelectorAll("[data-adblock-enabled]").forEach((box) => {
      box.checked = enabled;
    });
  }
  const enabledNow = adblockEnabledNow(view);
  const detail = document.querySelector("[data-adblock-detail]");
  if (detail) detail.hidden = !enabledNow;
  const locked = adblockAction > 0 || !adblockSettled(view) || !adblockDesiredMatches(view);
  if (!locked) adblockDesired = null;
  applyAdblockControls(locked, enabledNow);
}

if (document.querySelector("[data-adblock-enabled]")) {
  let timer = 0;
  let polling = false;
  const poll = async () => {
    if (document.hidden || polling) return;
    polling = true;
    const epoch = adblockGen;
    try {
      const res = await fetch("/adblock/status.json", {
        cache: "no-store",
        headers: { Accept: "application/json" },
      });
      if (!res.ok) throw new Error("status unavailable");
      const data = await res.json();
      if (data && epoch === adblockGen) applyAdblockLive(data);
    } catch {
      lockAdblockControls();
    } finally {
      polling = false;
    }
  };
  const schedule = () => {
    window.clearTimeout(timer);
    const delay = adblockBusy || adblockAction > 0 || adblockDesired ? 1000 : 10000;
    timer = window.setTimeout(async () => {
      await poll();
      schedule();
    }, delay);
  };
  window.refreshAdblockStatus = () => {
    window.clearTimeout(timer);
    poll().finally(schedule);
  };
  poll().finally(schedule);
  window.addEventListener("pagehide", () => window.clearTimeout(timer));
}

function readDashParts() {
  const match = document.cookie.match(/(?:^|;\s*)ezui_dash=([^;]*)/);
  if (!match) return [];
  return decodeURIComponent(match[1]).split(",").filter(Boolean);
}

function writeDashParts(parts) {
  document.cookie = `ezui_dash=${encodeURIComponent(parts.join(","))};path=/;max-age=31536000;samesite=lax`;
}

function pageName() {
  if (document.body.classList.contains("net")) return "network";
  if (location.pathname.startsWith("/firewall")) return "firewall";
  if (location.pathname.startsWith("/adblock")) return "adblock";
  if (location.pathname.startsWith("/settings")) return "settings";
  return "";
}

function basicKey(form) {
  if (!form || form.dataset.netNew !== undefined || !form.id) return "";
  const page = pageName();
  return page ? `${page}.${form.id}.basic` : "";
}

function readBasic(form) {
  const key = basicKey(form);
  if (!key) return null;
  const part = readDashParts().find((item) => item.startsWith(`${key}=`));
  if (!part) return null;
  return part.slice(key.length + 1) === "true";
}

function writeBasic(form) {
  const key = basicKey(form);
  const input = form?.querySelector("input[data-mode]");
  if (!key || !input) return;
  const parts = readDashParts().filter((item) => !item.startsWith(`${key}=`));
  parts.push(`${key}=${input.checked ? "false" : "true"}`);
  writeDashParts(parts);
}

function advPanels(form) {
  if (!form) return [];
  return [...form.querySelectorAll("#wan-advanced, [data-k='advanced']")];
}

function syncAdvPanels(form, open, animate) {
  advPanels(form).forEach((panel) => setShown(panel, open, animate));
}

function bindAdv(input) {
  if (!input || input.dataset.advBound) return;
  input.dataset.advBound = "1";
  const root = input.closest("form, section.card");
  const saved = readBasic(root);
  if (saved !== null) input.checked = !saved;
  const proto = root?.id === "wan" ? document.querySelector("#wan-proto") : null;
  if (proto && !proto.checked) input.checked = true;
  const syncMode = () => {
    syncAdvPanels(root, input.checked, input.dataset.shown === "1");
    input.dataset.shown = "1";
  };
  input.addEventListener("change", () => {
    syncMode();
    writeBasic(root);
  });
  syncMode();
}
window.bindAdv = bindAdv;
window.syncAdvPanels = syncAdvPanels;

document.querySelectorAll("input[data-mode]").forEach((input) => bindAdv(input));

function csrfFromMeta() {
  return document.querySelector('meta[name="ezui-csrf"]')?.getAttribute("content") || "";
}

document.querySelectorAll("[data-nav-logout]").forEach((button) => {
  button.addEventListener("click", async () => {
    const body = new FormData();
    body.set("csrf", csrfFromMeta());
    await fetch("/logout", { method: "POST", body, credentials: "same-origin", redirect: "manual" });
    window.location.assign("/login");
  });
});

async function postAdblockForm(action, fields) {
  const body = new FormData();
  body.set("csrf", csrfFromMeta());
  Object.entries(fields).forEach(([key, value]) => body.set(key, value));
  return fetch(action, {
    method: "POST",
    body,
    credentials: "same-origin",
    redirect: "manual",
    headers: { "X-EZUI-Submit": "1" },
  });
}

function adblockPostOk(res) {
  return res.ok || res.status === 303 || res.type === "opaqueredirect";
}

async function adblockFailureMessage(res, fallback) {
  if (!res) return t("adblock.confirm_failed");
  let data = null;
  try {
    data = await res.json();
  } catch {}
  if (data?.recovery_uncertain) {
    return t("adblock.recovery_uncertain");
  }
  if (data?.recovery_incomplete) {
    return data.saved
      ? t("adblock.recovery_incomplete_saved")
      : t("adblock.recovery_incomplete_unsaved");
  }
  if (data?.saved) {
    return t("adblock.saved_not_applied");
  }
  return fallback;
}

document.querySelectorAll("[data-adblock-pause-btn]").forEach((button) => {
  if (button.dataset.adblockPauseBound) return;
  button.dataset.adblockPauseBound = "1";
  button.addEventListener("click", async () => {
    const wasPaused = button.dataset.adblockPaused === "1";
    const wantPaused = !wasPaused;
    syncAdblockPause(wantPaused);
    beginAdblockAction({ paused: wantPaused });
    const res = await postAdblockForm("/adblock/pause", {
      paused: wantPaused ? "1" : "0",
    }).catch(() => null);
    if (!res || !adblockPostOk(res)) {
      adblockDesired = null;
      toast(
        await adblockFailureMessage(
          res,
          wantPaused ? t("adblock.pause_failed") : t("adblock.resume_failed"),
        ),
      );
      syncAdblockPause(wasPaused);
      endAdblockAction();
      return;
    }
    toast(wantPaused ? t("adblock.paused_toast") : t("adblock.resumed_toast"));
    endAdblockAction();
  });
});

document.querySelectorAll("[data-adblock-restart]").forEach((button) => {
  if (button.dataset.adblockRestartBound) return;
  button.dataset.adblockRestartBound = "1";
  button.addEventListener("click", async () => {
    beginAdblockAction({ restart: true });
    const res = await postAdblockForm("/adblock/restart", {}).catch(() => null);
    if (!res || !adblockPostOk(res)) {
      adblockDesired = null;
      toast(
        await adblockFailureMessage(res, t("adblock.restart_failed")),
      );
      endAdblockAction();
      return;
    }
    toast(t("adblock.restarting_toast"));
    endAdblockAction();
  });
});

document.querySelectorAll("[data-adblock-enabled]").forEach((box) => {
  if (box.dataset.adblockEnabledBound) return;
  box.dataset.adblockEnabledBound = "1";
  box.addEventListener("change", async () => {
    if (box.disabled) return;
    const wantOn = box.checked;
    if (box.dataset.toastOn || box.dataset.toastOff) {
      toast(wantOn ? box.dataset.toastOn : box.dataset.toastOff);
    }
    beginAdblockAction({ enabled: wantOn });
    const res = await postAdblockForm("/adblock/enabled", {
      enabled: wantOn ? "1" : "0",
    }).catch(() => null);
    if (!res || !adblockPostOk(res)) {
      adblockDesired = null;
      toast(
        await adblockFailureMessage(
          res,
          t("adblock.toggle_failed"),
        ),
      );
      box.checked = !wantOn;
      endAdblockAction();
      return;
    }
    endAdblockAction();
  });
});

function isAdblockForm(form) {
  return !!form && /^\/adblock(?:\/|$)/.test(form.getAttribute("action") || "");
}

document.addEventListener("ezui:save-start", (event) => {
  const form = event.detail?.form;
  if (!isAdblockForm(form)) return;
  beginAdblockAction(null);
});

document.addEventListener("ezui:save-end", (event) => {
  const form = event.detail?.form;
  if (!isAdblockForm(form)) return;
  lockAdblockControls();
  endAdblockAction();
});

document.querySelectorAll("[data-iface-bounce]").forEach((button) => {
  if (button.dataset.ifaceBounceBound) return;
  button.dataset.ifaceBounceBound = "1";
  button.addEventListener("click", async () => {
    const name = button.dataset.ifaceBounce;
    if (!name) return;
    const body = new FormData();
    body.set("csrf", csrfFromMeta());
    let res;
    try {
      res = await fetch(`/network/bounce/${encodeURIComponent(name)}`, {
        method: "POST",
        body,
        credentials: "same-origin",
        redirect: "manual",
      });
    } catch {
      toast(t("network.interface_restart_failed"));
      return;
    }
    if (!res.ok && res.status !== 303 && res.type !== "opaqueredirect") {
      toast(t("network.interface_restart_failed"));
      return;
    }
    if (button.dataset.toast) toast(button.dataset.toast);
  });
});

document.querySelectorAll("[data-tailscale-restart]").forEach((button) => {
  if (button.dataset.tailscaleRestartBound) return;
  button.dataset.tailscaleRestartBound = "1";
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    button.disabled = true;
    const body = new FormData();
    body.set("csrf", csrfFromMeta());
    let res;
    try {
      res = await fetch("/network/tailscale/restart", {
        method: "POST",
        body,
        credentials: "same-origin",
        redirect: "manual",
      });
    } catch {
      button.disabled = false;
      toast(t("tailscale.restart_failed"));
      return;
    }
    button.disabled = false;
    if (!res.ok && res.status !== 303 && res.type !== "opaqueredirect") {
      toast(t("tailscale.restart_failed"));
      return;
    }
    if (button.dataset.toast) toast(button.dataset.toast);
  });
});

document.querySelectorAll("[data-go]").forEach((button) => {
  button.addEventListener("click", () => {
    window.location.href = button.dataset.go;
  });
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-note]");
  if (!button) return;
  const note = document.getElementById(button.dataset.note);
  if (!note) return;
  const open = !note.classList.contains("hidden") && !note.hidden;
  setShown(note, !open, true);
});

document.querySelectorAll(".hamburger").forEach((button) => {
  button.addEventListener("click", () => {
    const overlay = document.querySelector(".nav-overlay");
    if (overlay) overlay.hidden = !overlay.hidden;
  });
});

document.querySelectorAll(".eye").forEach((button) => {
  button.addEventListener("click", () => {
    const input = button.parentElement?.querySelector("input");
    if (!input) return;
    input.type = input.type === "password" ? "text" : "password";
  });
});

function mountTips() {
  const tip = document.createElement("div");
  tip.className = "float-tip";
  tip.hidden = true;
  document.body.append(tip);
  let current = null;
  const place = (button) => {
    const label = button.getAttribute("aria-label") || "";
    const text = button.querySelector(".btn-label");
    const labeled = text && getComputedStyle(text).display !== "none";
    if (
      !label ||
      labeled ||
      button.classList.contains("hamburger") ||
      !button.matches(
        "button.icon, button.help, button.pin, button.with-ico, .iface-tools button",
      )
    ) {
      tip.hidden = true;
      current = null;
      return;
    }
    current = button;
    tip.textContent = label;
    tip.hidden = false;
    const rect = button.getBoundingClientRect();
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    const left = Math.max(8, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 8));
    let top = rect.top - height - 6;
    if (top < 8) top = rect.bottom + 6;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  };
  document.addEventListener("mouseover", (event) => {
    const button = event.target.closest("button");
    if (button) place(button);
  });
  document.addEventListener("mouseout", (event) => {
    const button = event.target.closest("button");
    if (!button || button !== current) return;
    const next =
      event.relatedTarget && event.relatedTarget.closest
        ? event.relatedTarget.closest("button")
        : null;
    if (next === button) return;
    tip.hidden = true;
    current = null;
  });
  document.addEventListener("focusin", (event) => {
    const button = event.target.closest("button");
    if (button) place(button);
  });
  document.addEventListener("focusout", () => {
    tip.hidden = true;
    current = null;
  });
  window.addEventListener(
    "scroll",
    () => {
      if (!current) return;
      if (!current.isConnected) {
        tip.hidden = true;
        current = null;
        return;
      }
      place(current);
    },
    true,
  );
}
mountTips();

const initialDashboard = document.querySelector("#dashboard-observation");
if (initialDashboard) {
  try {
    const initial = JSON.parse(initialDashboard.textContent || "{}");
    paintDashboard(initial.observation, initial.iface_uptime, initial.timezone);
  } catch {
    /* malformed initial observation leaves the static page in place */
  }
}

let devicePoll = 0;
const live = document.querySelector("[data-dashboard-live]");
if (live) {
  let timer = 0;
  const tick = () => {
    if (document.hidden) {
      timer = window.setTimeout(tick, 1000);
      return;
    }
    devicePoll += 1;
    const slow = devicePoll % 15 === 0;
    const url = slow ? "/dashboard.json?devices=1&uptime=1" : "/dashboard.json";
    fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (!data) return;
        if (data.observation) {
          paintDashboard(data.observation, data.iface_uptime);
          if (typeof data.observation.now === "number") {
            sampleClock(data.observation.now);
          }
        }
        if (data.seen && typeof window.paintDashSeen === "function") {
          window.paintDashSeen(data.seen);
        }
        if (typeof window.applySeenFilters === "function" && devicePoll % 30 === 0) {
          window.applySeenFilters(false);
        }
      })
      .catch(() => {})
      .finally(() => {
        timer = window.setTimeout(tick, 1000);
      });
  };
  tick();
  window.addEventListener("pagehide", () => window.clearTimeout(timer));
}
