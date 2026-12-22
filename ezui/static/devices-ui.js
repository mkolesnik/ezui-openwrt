const SEEN_STOPS = [1, 5, 15, 30, 60, 360, 1440];
const SEEN_NEVER_SEC = 1e15;

function serverNowSec() {
  return window.routerNowSeconds();
}

function rowSeenSeconds(row) {
  const last = Number(row.dataset.lastSeen || 0);
  if (last > 0) return Math.max(0, serverNowSec() - last);
  const agoMin = Number(row.dataset.ago);
  if (Number.isFinite(agoMin) && agoMin < 999999) return agoMin * 60;
  return SEEN_NEVER_SEC;
}
const PARENT_TAG_SVG = svgIcon("parental");

const KIND_LABELS = { "smart-home": t("kind.smart_home"), streaming: t("kind.streaming"), network: t("kind.network"), container: t("kind.container"), vm: t("kind.vm") };

function kindTag(category) {
  const label = KIND_LABELS[category];
  if (!label) return null;
  const tag = document.createElement("span");
  tag.className = "badge kind-tag";
  tag.textContent = label;
  return tag;
}

function fillDeviceName(cell, row) {
  if (row.hostname) cell.append(document.createTextNode(row.hostname));
  if (row.in_range === false) {
    const outside = document.createElement("span");
    outside.className = "unknown";
    outside.textContent = t("device.outside_subnet");
    cell.append(outside);
  } else if (!row.hostname) {
    const unknown = document.createElement("span");
    unknown.className = "unknown";
    unknown.textContent = t("device.unknown");
    cell.append(unknown);
  }
  const tag = kindTag(row.category);
  if (tag) cell.append(tag);
}
window.fillDeviceName = fillDeviceName;

function kidTagHtml(name, childId) {
  const safe = String(name).replace(/</g, "");
  return `<a class="badge kid-tag" href="/parental#${childId}" aria-label="${t('nav.parental')}">${PARENT_TAG_SVG}<span>${safe}</span></a>`;
}
const SEEN_LABELS = [
  t("seen.minute_1"),
  t("seen.minutes_5"),
  t("seen.minutes_15"),
  t("seen.minutes_30"),
  t("seen.hour_1"),
  t("seen.hours_6"),
  t("seen.hours_24"),
];

function seenScope(root) {
  const node = root?.nodeType === Node.ELEMENT_NODE ? root : null;
  const marked = node?.closest("[data-seen-scope]");
  if (marked) return marked.dataset.seenScope || "dash";
  if (node?.closest("#dash-devices")) return "dash";
  if (node?.closest("[data-known]") || node?.closest("article")?.querySelector("[data-known]")) {
    return "known";
  }
  const form = node?.closest("form.card");
  if (form) return `network:${form.id || "page"}`;
  if (document.body.classList.contains("net")) return "network:page";
  return "dash";
}

function seenCookieName(scope) {
  if (scope.startsWith("network:")) {
    const id = scope.slice("network:".length).replace(/[^A-Za-z0-9_]/g, "_") || "page";
    return `ezui_seen_network_${id}`;
  }
  return `ezui_seen_${scope}`;
}

function readSeenParts(scope) {
  if (scope === "dash") return readDashParts();
  const name = seenCookieName(scope);
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${name}=([^;]*)`));
  if (!match) return [];
  return decodeURIComponent(match[1]).split(",").filter(Boolean);
}

function writeSeenParts(scope, parts) {
  if (scope === "dash") {
    writeDashParts(parts);
    return;
  }
  const name = seenCookieName(scope);
  document.cookie = `${name}=${encodeURIComponent(parts.join(","))};path=/;max-age=31536000;samesite=lax`;
}

function seenFilterState(scope = "dash") {
  let value = "2";
  let iot = true;
  for (const part of readSeenParts(scope)) {
    const [id, open] = part.split(":");
    if (id === "seen" && open !== "") value = open;
    if (id === "iot") iot = open !== "0";
  }
  return { value, iot };
}

function writeSeenFilter(scope, value, iot) {
  const parts = readSeenParts(scope).filter((part) => !part.startsWith("seen:") && !part.startsWith("iot:"));
  parts.push(`seen:${value}`, `iot:${iot ? "1" : "0"}`);
  writeSeenParts(scope, parts);
}

function seenFilterHtml(saved) {
  const value = saved?.value ?? "2";
  return `<div class="filter-line">
  <span class="seen-phrase">${t("seen.last")} <b class="seen-label"><span class="seen-now">${SEEN_LABELS[2]}</span>${SEEN_LABELS.map((label) => `<span class="seen-wide" aria-hidden="true">${label}</span>`).join("")}</b></span>
  <input class="seen-range" type="range" min="0" max="6" step="1" value="${value}" aria-label="${t("seen.how_far")}">
</div>`;
}

function applySeenFilterStateFromCookie() {
  document.querySelectorAll(".seen-range").forEach((range) => {
    range.value = seenFilterState(seenScope(range)).value;
  });
  document.querySelectorAll(".seen-iot").forEach((box) => {
    box.checked = seenFilterState(seenScope(box)).iot;
  });
}
window.applySeenFilterStateFromCookie = applySeenFilterStateFromCookie;

function labelHeads(table) {
  if (!table) return;
  const heads = [...table.querySelectorAll("tr:first-child th")].map((th) => th.textContent.trim());
  table.querySelectorAll("tr").forEach((row) => {
    [...row.children].forEach((cell, index) => {
      if (cell.tagName === "TH") return;
      if (heads[index]) cell.dataset.h = heads[index];
    });
  });
}

function deviceIpValue(value) {
  const parts = String(value || "").trim().split(".");
  if (parts.length !== 4) return null;
  let result = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    result = result * 256 + octet;
  }
  return result;
}

function deviceSortValue(row, key) {
  if (key === "name") {
    const value = String(row?.dataset?.name || "").trim();
    return value || null;
  }
  if (key === "mac") {
    const value = String(row?.dataset?.mac || "").trim().toLowerCase();
    return value || null;
  }
  if (key === "ip") return deviceIpValue(row?.dataset?.ip);
  if (key === "down" || key === "up") {
    const cell = row?.querySelector?.("[data-device-speed]");
    const raw = cell?.dataset?.[key === "down" ? "downBps" : "upBps"];
    if (raw === undefined) return null;
    return Number(raw) || 0;
  }
  return null;
}

function compareDeviceRows(left, right, key, dir) {
  const a = deviceSortValue(left, key);
  const b = deviceSortValue(right, key);
  const aMissing = a === null;
  const bMissing = b === null;
  if (aMissing || bMissing) {
    if (aMissing && bMissing) return 0;
    return aMissing ? 1 : -1;
  }
  let result;
  if (key === "name") {
    result = String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
  } else if (key === "mac") {
    result = a < b ? -1 : a > b ? 1 : 0;
  } else {
    result = a - b;
  }
  if (!result) return 0;
  return dir === "descending" ? -result : result;
}

const deviceSortState = new WeakMap();

function paintDeviceSort(table, key, dir) {
  table.querySelectorAll("th").forEach((th) => {
    const buttons = [...th.querySelectorAll("button[data-sort]")];
    if (!buttons.length) return;
    th.setAttribute("aria-sort", "none");
    buttons.forEach((button) => {
      delete button.dataset.sortDir;
      if (button.dataset.sort === key) button.dataset.sortDir = dir;
    });
    if (buttons.some((button) => button.dataset.sort === key)) th.setAttribute("aria-sort", dir);
  });
}

function applyDeviceSort(table) {
  const state = deviceSortState.get(table);
  if (!state) return;
  const rows = [...table.querySelectorAll("tr[data-ago]")];
  if (rows.length < 2) return;
  const parent = rows[0].parentElement;
  if (!parent) return;
  const sorted = [...rows].sort((left, right) => compareDeviceRows(left, right, state.key, state.dir));
  sorted.forEach((row) => parent.append(row));
}

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("button[data-sort]") : null;
  if (!button) return;
  const table = button.closest("table");
  const key = button.dataset.sort;
  if (!table || !key) return;
  const current = deviceSortState.get(table);
  const dir = current?.key === key && current.dir === "ascending" ? "descending" : "ascending";
  deviceSortState.set(table, { key, dir });
  paintDeviceSort(table, key, dir);
  applyDeviceSort(table);
});

function showMacs(root) {
  (root || document).querySelectorAll("td").forEach((cell) => {
    if (cell.querySelector("input, select, button")) return;
    const node = cell.querySelector(".marquee-inner") || cell;
    const text = node.textContent.trim();
    if (/^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(text)) node.textContent = macShow(text);
  });
}

function fitMarquee(box) {
  const inner = box.querySelector(".marquee-inner");
  if (!inner) return;
  if (box.clientWidth < 2) {
    box.classList.remove("is-marquee");
    return;
  }
  const dist = inner.scrollWidth - box.clientWidth;
  box.classList.toggle("is-marquee", dist > 4);
  if (dist > 4) {
    box.style.setProperty("--marquee-dist", `${dist}px`);
    inner.style.animationDuration = `${Math.max(6, dist / 28)}s`;
  }
}

function markMarquees(root) {
  showMacs(root);
  (root || document).querySelectorAll("table.fixed td").forEach((cell) => {
    if (cell.closest("[data-known], [data-kid-devices]")) {
      const box = cell.querySelector(":scope > .marquee");
      if (box) box.replaceWith(document.createTextNode(box.textContent));
      return;
    }
    if (cell.querySelector("input, select, button, .marquee")) return;
    const tags = [...cell.querySelectorAll(".kid-tag, .kind-tag")];
    const unknown = !!cell.querySelector(".unknown");
    tags.forEach((tag) => tag.remove());
    const text = cell.textContent.trim();
    if (!text && !tags.length) return;
    cell.textContent = "";
    if (text) {
      const box = document.createElement("span");
      box.className = "marquee";
      const inner = document.createElement("span");
      inner.className = unknown ? "marquee-inner unknown" : "marquee-inner";
      inner.textContent = text;
      box.append(inner);
      cell.append(box);
    }
    if (tags.length) cell.classList.add("who");
    tags.forEach((tag) => cell.append(tag));
  });
  const boxes = root ? root.querySelectorAll(".marquee") : document.querySelectorAll(".marquee");
  boxes.forEach(fitMarquee);
}

function deviceFilterFor(table) {
  const scope = table.closest(".seen-block, #dash-devices") || table.parentElement;
  const range = scope?.querySelector(".seen-range");
  const index = range ? Number(range.value) : Number(seenFilterState(seenScope(table)).value);
  const iot = seenIotInScope(scope || table.closest("section, form, article"));
  return {
    max: SEEN_STOPS[index] ?? 15,
    label: SEEN_LABELS[index] || SEEN_LABELS[2],
    iotOn: iot ? iot.checked : true,
  };
}

function filterScope(row) {
  const block = row.closest(".seen-block, #dash-devices");
  if (block?.querySelector(".seen-range")) return block;
  let prev = row.closest("table");
  while (prev) {
    prev = prev.previousElementSibling;
    if (!prev) break;
    if (prev.classList?.contains("filter-line") || prev.querySelector?.(".seen-range")) return prev;
  }
  return null;
}

function rowCountsForSeen(row) {
  if (row.dataset.pageHide === "1") return false;
  if (row.hidden || row.classList.contains("is-out")) return false;
  if (row.classList.contains("is-leaving") && row.dataset.wipe === "out") return false;
  return true;
}

const MAC_HINT = t("validation.mac");
const PIN_ICON = svgIcon("pin");
const PORT_PATTERN = "(?:[1-9]\\d{0,3}|[1-5]\\d{4}|6[0-4]\\d{3}|65[0-4]\\d{2}|655[0-2]\\d|6553[0-5])";

function motionOn() {
  return !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function wipeRow(row, hide, animate) {
  if (!row) return;
  const token = hide ? "out" : "in";
  row.dataset.wipe = token;
  const concealed = row.hidden || row.classList.contains("is-out");
  if (!animate || !motionOn()) {
    row.classList.remove("is-leaving");
    row.style.maxHeight = "";
    row.style.opacity = "";
    row.hidden = hide;
    row.classList.toggle("is-out", hide);
    return;
  }
  if (hide) {
    if (concealed && !row.classList.contains("is-leaving")) return;
    if (row.dataset.wipeBusy === "out") return;
    row.dataset.wipeBusy = "out";
    row.classList.remove("is-out");
    row.hidden = false;
    row.classList.add("is-leaving");
    row.style.transition = "none";
    row.style.maxHeight = `${row.scrollHeight}px`;
    row.style.opacity = "1";
    void row.offsetHeight;
    row.style.transition = "";
    row.style.maxHeight = "0px";
    row.style.opacity = "0";
    const done = () => {
      if (row.dataset.wipe !== "out") return;
      row.dataset.wipeBusy = "";
      row.hidden = true;
      row.classList.add("is-out");
      row.classList.remove("is-leaving");
      row.style.maxHeight = "";
      row.style.opacity = "";
    };
    row.addEventListener("transitionend", function end(event) {
      if (event.propertyName !== "max-height") return;
      row.removeEventListener("transitionend", end);
      done();
    });
    window.setTimeout(done, 320);
    return;
  }
  if (!concealed && row.dataset.wipeBusy !== "out") return;
  row.dataset.wipeBusy = "in";
  row.classList.remove("is-out", "is-leaving");
  row.hidden = false;
  row.style.transition = "none";
  row.style.maxHeight = "none";
  row.style.opacity = "0";
  const height = row.scrollHeight;
  row.style.maxHeight = "0px";
  void row.offsetHeight;
  row.style.transition = "";
  row.style.maxHeight = `${height}px`;
  row.style.opacity = "1";
  const done = () => {
    if (row.dataset.wipe !== "in") return;
    row.dataset.wipeBusy = "";
    row.style.maxHeight = "";
    row.style.opacity = "";
  };
  row.addEventListener("transitionend", function end(event) {
    if (event.propertyName !== "max-height") return;
    row.removeEventListener("transitionend", end);
    done();
  });
  window.setTimeout(done, 320);
}

function seenListBlock(table) {
  return table.closest(".seen-block, #dash-devices") || table.parentElement;
}

function clearSeenEmptyNotes(table) {
  const block = seenListBlock(table);
  block?.querySelectorAll("p.list-empty").forEach((node) => node.remove());
  const parent = block?.parentElement;
  parent?.querySelectorAll(":scope > p.list-empty").forEach((node) => {
    const next = node.nextElementSibling;
    if (next === block || next?.classList?.contains("seen-block")) node.remove();
  });
}

function placeListEmpty(table, show, text) {
  const deviceTable = table.matches("[data-seen], [data-dash], [data-known]");
  // A later card is still the raw table. An earlier card's empty-line pass
  // must not insert a note in front of it, or that note becomes the title
  // and Show IoT never lands on the devices heading.
  if (deviceTable && table.matches("[data-seen]") && !table.closest(".seen-block")) return;
  const block = deviceTable ? seenListBlock(table) : null;
  let note = deviceTable ? block?.querySelector("p.list-empty") : null;
  if (!deviceTable) {
    const prev = table.previousElementSibling;
    if (prev?.classList?.contains("list-empty")) note = prev;
  }
  if (!show) {
    if (deviceTable) clearSeenEmptyNotes(table);
    else if (note) note.remove();
    table.classList.remove("is-empty");
    const head = table.querySelector("tr");
    if (deviceTable && head) wipeRow(head, false, false);
    return;
  }
  if (!note) {
    note = document.createElement("p");
    note.className = "hint list-empty seen-empty";
    const filter = block?.querySelector(".filter-line");
    if (deviceTable && filter) filter.after(note);
    else table.before(note);
  }
  note.textContent = text;
  note.hidden = false;
  if (!deviceTable) table.classList.add("is-empty");
}

function listEditing(table) {
  const card = table.closest("form.card, form.set, form.plain, article.card");
  return !!card && (card.classList.contains("editing") || card.hasAttribute("data-kid-new"));
}

function syncEmptyLists(animate) {
  document.querySelectorAll("table[data-seen], table[data-dash], table[data-known]").forEach((table) => {
    const windowFor = deviceFilterFor(table);
    const form = table.closest("form");
    const bag = table.matches("[data-seen]") && form ? pinnedKeys(form) : null;
    const filled = [...table.querySelectorAll("tr[data-ago]")].some((row) => {
      if (!rowCountsForSeen(row)) return false;
      const mac = (row.dataset.mac || "").trim().toLowerCase();
      const ip = (row.dataset.ip || "").trim().toLowerCase();
      if (bag && ((mac && bag.macs.has(mac)) || (ip && bag.ips.has(ip)))) return false;
      if (rowSeenSeconds(row) > windowFor.max * 60) return false;
      if (row.dataset.iot === "1" && !windowFor.iotOn) return false;
      return true;
    });
    const empty = !filled && !listEditing(table);
    placeListEmpty(table, empty, table.dataset.empty || t("seen.empty", { label: windowFor.label }));
    const head = table.querySelector("tr");
    wipeRow(head, empty, !!animate);
  });
  document.querySelectorAll("table[data-empty]").forEach((table) => {
    const filled = table.querySelectorAll("tr[data-set]").length > 0;
    placeListEmpty(table, !filled && !listEditing(table), table.dataset.empty);
  });
}

function pinnedKeys(form) {
  const macs = new Set();
  const ips = new Set();
  form.querySelectorAll("table[data-fixed] tr[data-set]").forEach((row) => {
    const mac = (row.dataset.mac || "").trim().toLowerCase();
    const ip = (row.dataset.ip || "").trim().toLowerCase();
    if (mac) macs.add(mac);
    if (ip) ips.add(ip);
  });
  return { macs, ips };
}

function seenIotInScope(root) {
  if (!root) return null;
  const local = root.querySelector(".seen-iot");
  if (local) return local;
  const scope = root.closest("section, form, article") || root;
  return scope.querySelector(".box-head .seen-iot, .kid-title-row .seen-iot, .split-head-row .seen-iot");
}

function placeIot(heading, saved) {
  if (!heading) return;
  const parent = heading.parentElement;
  if (!parent) return;
  const html = `<label class="mode adv-check iot-check"><input type="checkbox" class="seen-iot"${saved.iot ? " checked" : ""}><span>${t("seen.show_iot")}</span></label>`;
  if (parent.classList.contains("box-head")) {
    if (parent.querySelector(".seen-iot")) return;
    const tools = parent.querySelector(".box-tools");
    (tools || parent).insertAdjacentHTML(tools ? "afterbegin" : "beforeend", html);
    return;
  }
  let row = parent;
  if (!row.classList.contains("kid-title-row") && !row.classList.contains("split-head-row")) {
    const wrap = document.createElement("div");
    wrap.className = heading.classList.contains("split-head") ? "split-head-row" : "kid-title-row";
    heading.before(wrap);
    wrap.append(heading);
    row = wrap;
  }
  if (row.querySelector(":scope > .iot-check")) return;
  row.insertAdjacentHTML("beforeend", html);
}

function syncSeenPhrases() {
  document.querySelectorAll(".seen-range").forEach((range) => {
    const label = SEEN_LABELS[Number(range.value)] || SEEN_LABELS[2];
    range.closest(".filter-line")?.querySelectorAll(".seen-now").forEach((el) => {
      el.textContent = label;
    });
  });
}

function applySeenFilters(animate) {
  if (applySeenFilters._busy) return;
  applySeenFilters._busy = true;
  try {
    syncSeenPhrases();
    const pins = new Map();
    document.querySelectorAll("[data-seen] tr[data-ago], [data-dash] tr[data-ago], [data-known] tr[data-ago]").forEach((row) => {
      const scope = filterScope(row);
      const range = scope?.querySelector(".seen-range");
      if (!range) return;
      const iot =
        scope?.querySelector(".seen-iot") ||
        seenIotInScope(scope) ||
        row.closest("section, form, article")?.querySelector(".box-head .seen-iot, .kid-title-row .seen-iot");
      const iotOn = iot ? iot.checked : true;
      const max = SEEN_STOPS[Number(range.value)] ?? 15;
      const label = SEEN_LABELS[Number(range.value)] || SEEN_LABELS[2];
      scope.querySelectorAll(".seen-label .seen-now, .seen-now").forEach((el) => {
        el.textContent = label;
      });
      const form = row.closest("form");
      let bag = null;
      if (form) {
        if (!pins.has(form)) pins.set(form, pinnedKeys(form));
        bag = pins.get(form);
      }
      const mac = (row.dataset.mac || "").trim().toLowerCase();
      const ip = (row.dataset.ip || "").trim().toLowerCase();
      const pinned =
        !!row.closest("table[data-seen]") && !!(bag && ((mac && bag.macs.has(mac)) || (ip && bag.ips.has(ip))));
      const elapsed = rowSeenSeconds(row);
      const hide =
        row.dataset.pageHide === "1" ||
        pinned ||
        elapsed > max * 60 ||
        (row.dataset.iot === "1" && !iotOn);
      wipeRow(row, hide, !!animate);
    });
    syncEmptyLists(animate);
  } finally {
    applySeenFilters._busy = false;
  }
}
window.applySeenFilters = applySeenFilters;

function wireSeenFilter(root) {
  if (!root) return;
  const range = root.querySelector(".seen-range");
  if (!range) return;
  applySeenFilters(false);
}

function bindSeenFilterControls() {
  if (document.documentElement.dataset.seenRangeBound) return;
  document.documentElement.dataset.seenRangeBound = "1";
  const onRange = (event) => {
    const range = event.target;
    if (!(range instanceof HTMLInputElement) || !range.classList.contains("seen-range")) return;
    const scope = seenScope(range);
    document.querySelectorAll(".seen-range").forEach((other) => {
      if (other !== range && seenScope(other) === scope) other.value = range.value;
    });
    applySeenFilters(true);
    const iot = seenIotInScope(
      range.closest(".seen-block, #dash-devices, [data-seen-scope]") || range.closest("section, form, article"),
    );
    writeSeenFilter(scope, range.value, iot ? iot.checked : true);
  };
  document.addEventListener("input", onRange);
  document.addEventListener("change", onRange);
  document.addEventListener("change", (event) => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || !box.classList.contains("seen-iot")) return;
    const scope = seenScope(box);
    document.querySelectorAll(".seen-iot").forEach((other) => {
      if (other !== box && seenScope(other) === scope) other.checked = box.checked;
    });
    applySeenFilters(true);
    const range = [...document.querySelectorAll(".seen-range")].find((item) => seenScope(item) === scope);
    if (range) writeSeenFilter(scope, range.value, box.checked);
  });
}
bindSeenFilterControls();

function mountSeenBlock(table, heading, templateRoot, options = {}) {
  const saved = seenFilterState(seenScope(table));
  const block = document.createElement("div");
  block.className = "seen-block";
  table.before(block);
  if (heading) {
    block.append(heading);
    const iotHead = heading.matches("h2, .split-head")
      ? heading
      : heading.querySelector("h2, .split-head");
    if (iotHead) placeIot(iotHead, saved);
  }
  const tpl = templateRoot.querySelector("template.seen-filter-template");
  if (tpl) {
    block.append(tpl.content.cloneNode(true));
  } else {
    block.insertAdjacentHTML("beforeend", seenFilterHtml(saved));
  }
  block.append(table);
  clearSeenEmptyNotes(table);
  const form = table.closest("form");
  if (options.appendToForm && form) form.append(block);
  wireSeenFilter(block);
  labelHeads(table);
  markMarquees(table);
  applySeenFilters(false);
  return block;
}

function seenHeading(table) {
  let node = table.previousElementSibling;
  while (node && !node.matches("h2")) {
    const prev = node.previousElementSibling;
    if (node.classList.contains("list-empty")) node.remove();
    node = prev;
  }
  return node;
}

function mountSeen(form) {
  const table = form.querySelector("table[data-seen]");
  if (!table || table.dataset.ready) return;
  table.dataset.ready = "1";
  mountSeenBlock(table, seenHeading(table), form, { appendToForm: true });
  table.addEventListener("click", (event) => {
    const pin = event.target.closest("[data-fill-pin]");
    if (!pin || !form.classList.contains("editing")) return;
    const row = pin.closest("tr");
    const draft = form.querySelector("table[data-fixed] [data-draft]");
    if (!draft) return;
    const name = draft.querySelector("[data-f='name']");
    const mac = draft.querySelector("[data-f='mac']");
    const select = draft.querySelector("[data-f='ip']");
    if (!name || !mac || !select) return;
    const want = row.dataset.ip || "";
    const match = [...select.options].find(
      (option) => option.value === want || option.textContent.trim() === want,
    );
    name.value = row.dataset.name || "";
    mac.value = (row.dataset.mac || "").toUpperCase();
    if (match) {
      select.value = match.value;
      const before = draft.previousElementSibling;
      const add = draft.querySelector(".icon-ok");
      if (add && !add.disabled) add.click();
      const made = draft.previousElementSibling;
      if (made !== before) pinOrigin(made, row);
      window.toast(t("network.pinned", { name: row.dataset.name || row.dataset.mac || t("dashboard.device") }));
      applySeenFilters();
      return;
    }
    if (select.options[0]) select.value = select.options[0].value;
    name.focus();
    window.toast(t("network.fixed_pinned"));
  });
}
window.mountSeen = mountSeen;

function syncFieldReadouts(root) {
  root.querySelectorAll("fieldset.net-fields label").forEach((label) => {
    if (label.querySelector(".switch")) return;
    const bits = [...label.querySelectorAll("input:not([type=checkbox]):not([type=radio]), select")];
    if (!bits.length) return;
    let readout = label.querySelector(":scope > .readout");
    if (!readout) {
      readout = document.createElement("b");
      readout.className = "readout";
      label.append(readout);
    }
    const sync = () => {
      const input = label.querySelector("input:not([type=checkbox]):not([type=radio])");
      const sel = label.querySelector("select");
      if (input && sel && label.querySelector(".wan-cidr, .addr")) {
        readout.textContent = `${input.value}/${sel.value}`;
        return;
      }
      const text = bits
        .map((el) => {
          if (el.tagName === "SELECT") {
            return (el.selectedOptions[0]?.textContent || el.value || "").trim();
          }
          return el.value.trim();
        })
        .filter(Boolean)
        .join(" ");
      const wanDhcp = document.querySelector("#wan-proto")?.checked;
      const blankDns = !text && bits.some((el) => el.matches("[data-wan-dns]")) && wanDhcp;
      readout.textContent =
        text || (blankDns || bits.some((el) => /default/i.test(el.placeholder || "")) ? t("validation.default") : "");
    };
    bits.forEach((el) => {
      el.addEventListener("input", sync);
      el.addEventListener("change", sync);
    });
    sync();
  });
}

function mountKnownFilter(table) {
  if (!table || table.dataset.filter) return;
  table.dataset.filter = "1";
  labelHeads(table);
  markMarquees(table);
  const saved = seenFilterState("known");
  const prev = table.previousElementSibling;
  const knownHead = prev?.querySelector?.("h2") || (prev?.matches?.("h2") ? prev : null);
  if (knownHead) placeIot(knownHead, saved);
  if (!table.previousElementSibling?.classList?.contains("filter-line")) {
    table.insertAdjacentHTML("beforebegin", seenFilterHtml(saved));
  }
  const filterLine = table.previousElementSibling;
  table.dataset.seenScope = "known";
  if (filterLine) filterLine.dataset.seenScope = "known";
  if (filterLine?.classList?.contains("filter-line")) wireSeenFilter(filterLine);
  applySeenFilters(false);
}

function mountKnownFilters() {
  document.querySelectorAll("table[data-kid-devices]").forEach((table) => {
    labelHeads(table);
    markMarquees(table);
  });
  document.querySelectorAll("table[data-known]").forEach(mountKnownFilter);
  applySeenFilters(false);
}
window.mountKnownFilters = mountKnownFilters;

function mountDashDevices() {
  const block = document.querySelector("#dash-devices");
  if (!block || block.dataset.dashReady) return;
  const table = block.querySelector("table[data-dash]");
  if (!table) return;
  block.dataset.dashReady = "1";
  const saved = seenFilterState("dash");
  placeIot(block.closest("section")?.querySelector(".box-head h2"), saved);
  clearSeenEmptyNotes(table);
  wireSeenFilter(block);
  labelHeads(table);
  markMarquees(table);
  applySeenFilters(false);
}

const pinPending = new Set();

function pinKey(button, fallback = "") {
  return String(button?.dataset?.pin || fallback || "");
}

function pinButtons(key) {
  return [...document.querySelectorAll("#clients [data-pin]")].filter(
    (item) => pinKey(item, item.closest("tr")?.dataset.ip) === key,
  );
}

function paintPin(button, pinned) {
  if (!button) return;
  button.dataset.pinned = pinned ? "1" : "0";
  button.classList.toggle("on", pinned);
  const label = pinned ? t("dashboard.unpin_ip") : t("dashboard.pin_ip");
  button.setAttribute("aria-label", label);
  button.innerHTML = `${PIN_ICON}<span class="btn-label">${label}</span>`;
}

const pinQueue = [];
let pinRunning = false;

function refreshPinDisabled() {
  document.querySelectorAll("#clients [data-pin]").forEach((item) => {
    if (!item.isConnected) return;
    item.disabled = pinPending.has(pinKey(item, item.closest("tr")?.dataset.ip));
  });
}

async function postPin(action, fields, button, key) {
  const body = new FormData();
  body.set("csrf", csrfFromMeta());
  body.set("view", "dashboard");
  Object.entries(fields).forEach(([name, value]) => body.set(name, value));
  try {
    const res = await fetch(action, {
      method: "POST",
      body,
      credentials: "same-origin",
      headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
    });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok || !data?.ok) {
      throw new Error(data?.error || t("network.fixed_error"));
    }
    const targets = pinButtons(key);
    (targets.length ? targets : [button]).forEach((item) => {
      paintPin(item, !!data.pinned);
    });
    window.toast(data.pinned ? t("network.fixed_pinned_toast") : t("network.fixed_unpinned_toast"));
  } catch (exc) {
    window.toast(exc?.message || t("network.fixed_error"));
  }
}

async function drainPinQueue() {
  if (pinRunning) return;
  pinRunning = true;
  try {
    while (pinQueue.length) {
      const item = pinQueue.shift();
      await postPin(item.action, item.fields, item.button, item.key);
      pinPending.delete(item.key);
      refreshPinDisabled();
    }
  } finally {
    pinRunning = false;
  }
}

function queuePin(action, fields, button) {
  const key = pinKey(button, fields.ip);
  if (pinPending.has(key)) return;
  pinPending.add(key);
  pinButtons(key).forEach((item) => { item.disabled = true; });
  pinQueue.push({ action, fields, button, key });
  void drainPinQueue();
}


function refreshPoolIps(form, hosts) {
  if (!hosts?.length) return;
  form.querySelectorAll('select[data-f="ip"]').forEach((select) => {
    const chosen = select.value;
    select.innerHTML = hosts.map((ip) => `<option value="${ip}">${ip}</option>`).join("");
    if (hosts.includes(chosen)) select.value = chosen;
  });
}

function macShow(mac) {
  return String(mac || "").trim().toUpperCase();
}

function pinOrigin(fixedRow, seenRow) {
  fixedRow._seen = seenRow;
  fixedRow.dataset.originName = seenRow.dataset.name || "";
  fixedRow.dataset.originMac = (seenRow.dataset.mac || "").trim().toLowerCase();
  fixedRow.dataset.originIp = (seenRow.dataset.ip || "").trim();
}

function restorePinnedSeen(fixedRow) {
  const seen = fixedRow._seen;
  if (
    !seen ||
    !seen.isConnected ||
    (fixedRow.dataset.originMac === undefined && fixedRow.dataset.originIp === undefined)
  ) {
    return;
  }
  seen.dataset.name = fixedRow.dataset.originName || "";
  seen.dataset.mac = fixedRow.dataset.originMac || "";
  seen.dataset.ip = fixedRow.dataset.originIp || "";
  delete seen.dataset.pageHide;
  seen.hidden = false;
}

function clearPinLinks(form) {
  form?.querySelectorAll("table[data-fixed] tr[data-set]").forEach((row) => {
    delete row._seen;
    delete row.dataset.originName;
    delete row.dataset.originMac;
    delete row.dataset.originIp;
  });
}
window.clearPinLinks = clearPinLinks;

function packFixedHosts(form) {
  form.querySelectorAll("input[data-host-pack]").forEach((el) => el.remove());
  const table = form.querySelector("table[data-fixed]");
  if (!table) return;
  table.querySelectorAll("tr[data-set]").forEach((row) => {
    const pairs = [
      ["mac", "host_mac", row.dataset.mac || row.children[1]?.textContent?.trim() || ""],
      ["ip", "host_ip", row.dataset.ip || row.children[2]?.textContent?.trim() || ""],
      [
        "name",
        "host_name",
        row.dataset.name || row.children[0]?.textContent?.trim() || "device",
      ],
    ];
    pairs.forEach(([, name, value]) => {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      input.dataset.hostPack = "1";
      form.append(input);
    });
  });
  const marker = document.createElement("input");
  marker.type = "hidden";
  marker.name = "hosts_included";
  marker.value = "1";
  marker.dataset.hostPack = "1";
  form.append(marker);
}
window.packFixedHosts = packFixedHosts;

function commitOpenFixedHosts(form) {
  const table = form?.querySelector("table[data-fixed]");
  if (!table) return true;
  const open = [...table.querySelectorAll("tr")].filter(
    (row) => !row.hasAttribute("data-draft") && row.querySelector("[data-row-save]"),
  );
  for (const row of open) {
    row.querySelector("[data-row-save]").click();
    if (row.isConnected && row.querySelector("[data-row-save]")) return false;
  }
  return true;
}
window.commitOpenFixedHosts = commitOpenFixedHosts;

function mountFixed(table, picker) {
  if (!table || table.dataset.fixedReady) return;
  table.dataset.fixedReady = "1";
  const ipOf = (row) => {
    const cell = row.children[2];
    const field = cell.querySelector("select, input");
    return (field ? field.value : cell.textContent).trim();
  };
  const taken = () => new Set([...table.querySelectorAll("tr[data-set]")].map(ipOf));
  const refill = (hosts) => {
    const free = (hosts || []).filter((item) => !taken().has(item));
    const select = table.querySelector("[data-draft] [data-f='ip']");
    if (!select) return;
    const current = select.value;
    select.innerHTML = free.map((item) => `<option value="${item}">${item}</option>`).join("");
    if (free.includes(current)) select.value = current;
    const add = table.querySelector("[data-draft] .icon-ok");
    if (add) add.disabled = free.length === 0;
  };
  const paint = (row, name, mac, addr) => {
    delete row.dataset.editing;
    row.dataset.name = name;
    row.dataset.mac = mac.trim().toLowerCase();
    row.dataset.ip = addr.trim();
    row.children[0].textContent = name;
    row.children[1].textContent = macShow(mac);
    row.children[2].textContent = addr;
    row.children[3].innerHTML = rowViewButtons();
    markMarquees(row);
  };
  const macOk = (value) => /^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(value.trim());
  const macTaken = (value, except) => {
    const key = value.trim().toLowerCase();
    return [...table.querySelectorAll("tr[data-set]")].some((item) => {
      if (item === except) return false;
      return (item.dataset.mac || "").trim().toLowerCase() === key;
    });
  };
  const rejectFixed = (macEl, addrEl, except) => {
    macEl?.classList.remove("bad");
    addrEl?.classList.remove("bad");
    if (!macEl || !addrEl) return true;
    if (!macOk(macEl.value)) {
      macEl.classList.add("bad");
      window.toast(MAC_HINT);
      return true;
    }
    if (macTaken(macEl.value, except)) {
      macEl.classList.add("bad");
      window.toast(t("network.fixed_mac_exists"));
      return true;
    }
    const ipKey = addrEl.value.trim().toLowerCase();
    const ipTaken =
      ipKey &&
      [...table.querySelectorAll("tr[data-set]")].some((item) => {
        if (item === except) return false;
        return (item.dataset.ip || item.children[2]?.textContent || "").trim().toLowerCase() === ipKey;
      });
    if (ipTaken) {
      addrEl.classList.add("bad");
      window.toast(t("network.fixed_address_exists"));
      return true;
    }
    if (!addrEl.value) {
      addrEl.classList.add("bad");
      window.toast(t("network.fixed_pick"));
      return true;
    }
    return false;
  };
  picker.addEventListener("ezui-net", (event) => refill(event.detail?.hosts));
  picker.addEventListener("ezui-net", (event) => {
    picker._hosts = event.detail.hosts;
  });
  table.querySelectorAll("tr[data-set]").forEach((row) => {
    if (row.children[3] && !row.querySelector("[data-row-edit]")) row.children[3].innerHTML = rowViewButtons();
  });
  const form = table.closest("form");
  const pinButton = form?.querySelector("[data-pin-services]");
  if (pinButton && form) {
    pinButton.addEventListener("click", async () => {
      if (!form.classList.contains("editing") || pinButton.disabled) return;
      const seenRows = [...form.querySelectorAll("table[data-seen] tr[data-ago]")].filter((row) =>
        typeof rowCountsForSeen === "function" ? rowCountsForSeen(row) : !row.hidden,
      );
      const macs = seenRows
        .map((row) => (row.dataset.mac || "").trim().toLowerCase())
        .filter(Boolean);
      if (!macs.length) {
        window.toast(t("network.pin_services_none"));
        return;
      }
      pinButton.disabled = true;
      pinButton.setAttribute("aria-busy", "true");
      window.toast(t("network.pin_services_scanning"));
      try {
        const body = new FormData();
        body.set("csrf", form.querySelector("input[name='csrf']")?.value || "");
        body.set("network", form.id || "");
        macs.forEach((mac) => body.append("mac", mac));
        const res = await fetch("/network/hosts/pin-services", {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
        });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data?.ok) {
          throw new Error(data?.error || t("network.fixed_error"));
        }
        let added = 0;
        const draft = table.querySelector("[data-draft]");
        for (const candidate of data.candidates || []) {
          const mac = String(candidate.mac || "").trim().toLowerCase();
          const ip = String(candidate.ip || "").trim();
          const name = String(candidate.name || "device").trim() || "device";
          if (!mac || !ip || macTaken(mac) || taken().has(ip)) continue;
          const row = document.createElement("tr");
          row.dataset.set = "";
          row.innerHTML = "<td></td><td></td><td></td><td></td>";
          paint(row, name, mac, ip);
          const seenRow = seenRows.find(
            (item) => (item.dataset.mac || "").trim().toLowerCase() === mac,
          );
          if (seenRow) pinOrigin(row, seenRow);
          draft?.before(row);
          labelHeads(table);
          added += 1;
        }
        if (added) {
          refill(picker._hosts || []);
          applySeenFilters(false);
          window.toast(t("network.pin_services_added", { count: added }));
        } else {
          window.toast(t("network.pin_services_none"));
        }
      } catch (err) {
        window.toast(err?.message || t("network.fixed_error"));
      } finally {
        pinButton.disabled = false;
        pinButton.removeAttribute("aria-busy");
      }
    });
  }
  table.addEventListener("click", (event) => {
    const edit = event.target.closest("[data-row-edit]");
    if (edit) {
      const row = edit.closest("tr");
      const name = row.dataset.name || row.children[0].textContent.trim();
      const mac = row.dataset.mac || row.children[1].textContent.trim();
      const addr = row.dataset.ip || row.children[2].textContent.trim();
      row.dataset.editing = "";
      row.dataset.addr = addr;
      const others = new Set([...table.querySelectorAll("tr[data-set]")].filter((item) => item !== row).map(ipOf));
      const choices = (picker._hosts || []).filter((item) => !others.has(item));
      if (addr && !choices.includes(addr)) choices.unshift(addr);
      row.children[0].innerHTML =
        '<input data-f="name" data-hostname value="" maxlength="63" autocapitalize="off" spellcheck="false" pattern="[A-Za-z0-9]([A-Za-z0-9\\-]{0,61}[A-Za-z0-9])?">';
      row.children[1].innerHTML =
        '<input data-f="mac" value="" maxlength="17" spellcheck="false" pattern="([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}">';
      row.children[2].innerHTML = `<select data-f="ip">${choices
        .map((item) => `<option value="${item}"${item === addr ? " selected" : ""}>${item}</option>`)
        .join("")}</select>`;
      row.children[0].querySelector("input").value = name;
      row.children[1].querySelector("input").value = macShow(mac);
      bindFieldRules(row);
      row.children[3].innerHTML = rowEditButtons();
      return;
    }
    const save = event.target.closest("[data-row-save]");
    if (save) {
      const row = save.closest("tr");
      const name = row.querySelector("[data-f='name']");
      const mac = row.querySelector("[data-f='mac']");
      const addr = row.querySelector("[data-f='ip']");
      if (rejectFixed(mac, addr, row)) return;
      paint(row, name.value.trim(), mac.value.trim().toLowerCase(), addr.value);
      labelHeads(table);
      applySeenFilters();
      refill(picker._hosts || []);
      return;
    }
    const cancel = event.target.closest("[data-row-cancel]");
    if (cancel) {
      const row = cancel.closest("tr");
      clearFieldErrors(row);
      paint(row, row.dataset.name, row.dataset.mac, row.dataset.addr || row.dataset.ip);
      applySeenFilters();
      return;
    }
    const remove = event.target.closest("[data-row-del]");
    if (remove) {
      const row = remove.closest("tr");
      const section = row.dataset.section;
      const detail = row.dataset.name || row.children[0].textContent.trim() || "this address";
      if (typeof window.confirmDelete === "function") {
        window.confirmDelete(remove, () => {
          restorePinnedSeen(row);
          row.remove();
          picker.dispatchEvent(new CustomEvent("ezui-net", { detail: { hosts: picker._hosts || [] } }));
          applySeenFilters();
        }, detail);
      } else {
        row.remove();
        refill(picker._hosts || []);
        applySeenFilters();
      }
      return;
    }
    if (!event.target.closest(".icon-ok")) return;
    const draft = table.querySelector("[data-draft]");
    if (!draft || !draft.contains(event.target)) return;
    const name = draft.querySelector("[data-f='name']");
    const mac = draft.querySelector("[data-f='mac']");
    const ipSelect = draft.querySelector("[data-f='ip']");
    name?.classList.remove("bad");
    if (rejectFixed(mac, ipSelect)) return;
    const macValue = mac.value.trim().toLowerCase();
    const row = document.createElement("tr");
    row.dataset.set = "";
    row.innerHTML = "<td></td><td></td><td></td><td></td>";
    paint(row, name.value.trim(), macValue, ipSelect.value);
    draft.before(row);
    labelHeads(table);
    applySeenFilters();
    name.value = "";
    mac.value = "";
    refill(picker._hosts || []);
  });
  if (picker._hosts) refill(picker._hosts);
}
window.mountFixed = mountFixed;

document.querySelectorAll("[data-picker]").forEach((picker) => {
  const form = picker.closest("form");
  if (!form) return;
  picker.addEventListener("ezui-net", (event) => refreshPoolIps(form, event.detail?.hosts));
  if (picker._hosts) refreshPoolIps(form, picker._hosts);
});

document.querySelectorAll("form.card#wan, form.card#lan, form.card[id]").forEach((form) => {
  if (document.body.classList.contains("net")) mountSeen(form);
  syncFieldReadouts(form);
  const table = form.querySelector("table[data-fixed]");
  const picker = form.querySelector("[data-picker]");
  if (table && picker) mountFixed(table, picker);
});

mountKnownFilters();

document.querySelectorAll("#clients [data-pin]").forEach((button) => {
  button.addEventListener("click", () => {
    const row = button.closest("tr");
    if (!row) return;
    const pinned = button.dataset.pinned === "1";
    if (pinned) {
      queuePin("/network/hosts/unpin", { ip: button.dataset.pin || row.dataset.ip || "" }, button);
    } else {
      queuePin(
        "/network/hosts",
        {
          hostname: row.dataset.name || "device",
          mac: row.dataset.mac || "",
          ip: row.dataset.ip || button.dataset.pin || "",
        },
        button,
      );
    }
  });
});

document.querySelectorAll("button[data-confirm-del]").forEach((button) => {
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (typeof window.confirmDelete !== "function") return;
    window.confirmDelete(button, () => {
      if (!button.form) return;
      const card = button.closest("form");
      if (typeof window.lockActionButtons === "function") window.lockActionButtons(card);
      button.form.requestSubmit(button);
    }, t("network.this"));
  });
});

function deviceSpeedText(down, up) {
  if (!down && !up) return "↓ - · ↑ -";
  const downSpeed = speedOne(down);
  const upSpeed = speedOne(up);
  return `↓ ${downSpeed.value} ${downSpeed.unit} · ↑ ${upSpeed.value} ${upSpeed.unit}`;
}

function paintDeviceSpeeds(root) {
  root.querySelectorAll("[data-device-speed]").forEach((el) => {
    el.textContent = deviceSpeedText(Number(el.dataset.downBps) || 0, Number(el.dataset.upBps) || 0);
  });
}

function paintDashSeen(rows) {
  const table = document.querySelector("table#clients[data-dash]");
  if (!table || !Array.isArray(rows)) return;
  const header = table.querySelector("tr");
  if (!header) return;
  [...table.querySelectorAll("tr")].slice(1).forEach((row) => row.remove());
  if (!rows.length) {
    markMarquees(table);
    applySeenFilters();
    return;
  }
  rows.forEach((row) => {
    const tr = document.createElement("tr");
    tr.dataset.ago = String(row.ago ?? "");
    tr.dataset.lastSeen = String(row.last_seen ?? "");
    tr.dataset.name = row.hostname || "";
    tr.dataset.mac = row.mac || "";
    tr.dataset.ip = row.ip || "";
    if (row.iot) tr.dataset.iot = "1";
    if (row.in_range === false) tr.dataset.outside = "1";
    const who = document.createElement("td");
    who.className = "who";
    fillDeviceName(who, row);
    if (row.kid_id && row.kid) who.insertAdjacentHTML("beforeend", kidTagHtml(row.kid, row.kid_id));
    const addr = document.createElement("td");
    addr.textContent = row.ip || "";
    const speed = document.createElement("td");
    speed.setAttribute("data-device-speed", "");
    speed.dataset.downBps = String(Number(row.down_bps) || 0);
    speed.dataset.upBps = String(Number(row.up_bps) || 0);
    speed.textContent = deviceSpeedText(Number(row.down_bps) || 0, Number(row.up_bps) || 0);
    const act = document.createElement("td");
    act.className = "act";
    if (row.pinnable !== false) {
      const wrap = document.createElement("span");
      wrap.className = "act-pin";
      const pin = document.createElement("button");
      pin.type = "button";
      pin.className = `quiet with-ico pin${row.pinned ? " on" : ""}`;
      pin.dataset.pin = row.ip || "";
      pin.dataset.pinned = row.pinned ? "1" : "0";
      const pinLabel = row.pinned ? t("dashboard.unpin_ip") : t("dashboard.pin_ip");
      pin.setAttribute("aria-label", pinLabel);
      pin.innerHTML = `${PIN_ICON}<span class="btn-label">${pinLabel}</span>`;
      pin.disabled = pinPending.has(pinKey(pin, row.ip));
      pin.addEventListener("click", () => {
        if (pin.disabled) return;
        const pinned = pin.dataset.pinned === "1";
        if (pinned) {
          queuePin("/network/hosts/unpin", { ip: pin.dataset.pin || tr.dataset.ip || "" }, pin);
        } else {
          queuePin(
            "/network/hosts",
            {
              hostname: tr.dataset.name || "device",
              mac: tr.dataset.mac || "",
              ip: tr.dataset.ip || pin.dataset.pin || "",
            },
            pin,
          );
        }
      });
      wrap.append(pin);
      act.append(wrap);
    }
    tr.append(who, addr, speed, act);
    table.append(tr);
  });
  labelHeads(table);
  markMarquees(table);
  applySeenFilters();
  applyDeviceSort(table);
}

window.paintDashSeen = paintDashSeen;

const wanProto = document.querySelector("#wan-proto");
const wanProtoField = document.querySelector("#wan-proto-field");
if (wanProto && wanProtoField) {
  const syncWanProto = () => {
    const dhcp = wanProto.checked;
    wanProtoField.value = dhcp ? "dhcp" : "static";
    const form = wanProto.closest("form");
    const editing = form?.classList.contains("editing");
    form?.querySelectorAll("[data-wan-live], [data-wan-dns], input[name='ipaddr'], [name='prefix'], input[name='gateway']").forEach((el) => {
      if (el.dataset.keepDisabled === "1") return;
      el.disabled = dhcp || !editing;
    });
  };
  const refreshWan = () => {
    syncWanProto();
    const form = wanProto.closest("form");
    if (form && typeof window.syncFieldReadouts === "function") window.syncFieldReadouts(form);
  };
  wanProto.addEventListener("change", refreshWan);
  refreshWan();
}

mountDashDevices();

function allowValue(el, ok, map) {
  if (!el || el.dataset.allow) return;
  el.dataset.allow = "1";
  const shape = (value) => (map ? map(value) : value);
  const proposed = (data) => {
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? start;
    return shape(el.value.slice(0, start) + data + el.value.slice(end));
  };
  const atEnd = () => {
    const start = el.selectionStart;
    const end = el.selectionEnd;
    return start != null && start === end && start === el.value.length;
  };
  el.addEventListener("beforeinput", (event) => {
    if (map && event.inputType === "deleteContentBackward" && atEnd()) {
      const value = el.value;
      if (value.length >= 2 && value.at(-2) === ":" && /[0-9a-f]/i.test(value.at(-1))) {
        event.preventDefault();
        el.setRangeText("", value.length - 2, value.length, "end");
        return;
      }
    }
    if (event.data == null) return;
    const next = proposed(event.data);
    if (!ok(next)) {
      event.preventDefault();
      return;
    }
    if (!map) return;
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? start;
    let typed = shape(event.data);
    if (event.data.length === 1 && /[0-9a-f]/i.test(event.data) && start === end && start === el.value.length) {
      const parts = (el.value + typed).split(":");
      if (parts[parts.length - 1].length === 2 && parts.length < 6) typed += ":";
    }
    if (typed === event.data) return;
    event.preventDefault();
    el.setRangeText(typed, start, end, "end");
  });
  el.addEventListener("input", () => {
    let next = shape(el.value);
    while (next && !ok(next)) {
      const chars = [...next];
      chars.pop();
      next = chars.join("");
    }
    if (next !== el.value) el.value = next;
  });
}

function hostPrefixOk(value) {
  if (value === "") return true;
  if (value.length > 63) return false;
  return /^[A-Za-z0-9][A-Za-z0-9-]*$/.test(value);
}

function vlanPrefixOk(value) {
  if (value === "") return true;
  if (!/^\d{1,4}$/.test(value)) return false;
  const full = /^(?:[2-9]|[1-9]\d{1,2}|[1-3]\d{3}|40[0-8]\d|409[0-4])$/;
  if (full.test(value)) return true;
  if (value.length >= 4) return false;
  for (let digit = 0; digit <= 9; digit += 1) {
    if (vlanPrefixOk(value + String(digit))) return true;
  }
  return false;
}

function bindVlanId(input) {
  if (!input || input.dataset.vlanBound) return;
  input.dataset.vlanBound = "1";
  input.inputMode = "numeric";
  input.maxLength = 4;
  allowValue(input, vlanPrefixOk);
}

function macPrefixOk(value) {
  if (value === "") return true;
  const text = value.toUpperCase();
  if (!/^[0-9A-F:]*$/.test(text)) return false;
  const parts = text.split(":");
  if (parts.length > 6) return false;
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    const last = i === parts.length - 1;
    if (!/^[0-9A-F]*$/.test(part) || part.length > 2) return false;
    if (!last && part.length !== 2) return false;
  }
  return true;
}

function ipPrefixOk(value) {
  if (value === "") return true;
  if (!/^[0-9.]*$/.test(value)) return false;
  const parts = value.split(".");
  if (parts.length > 4) return false;
  const octet = /^(?:25[0-5]|2[0-4]\d|[01]?\d\d?)$/;
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    const last = i === parts.length - 1;
    if (part === "") return last && i > 0;
    if (!octet.test(part) && !(last && part.length < 3 && /^\d+$/.test(part) && Number(part) <= 255)) return false;
    if (last && part.length <= 3 && /^\d+$/.test(part) && Number(part) > 255) return false;
  }
  return true;
}

function portPrefixOk(value) {
  if (value === "") return true;
  if (!/^\d{1,5}$/.test(value)) return false;
  const full = new RegExp(`^${PORT_PATTERN}$`);
  if (full.test(value)) return true;
  if (value.length >= 5) return false;
  for (let digit = 0; digit <= 9; digit += 1) {
    if (portPrefixOk(value + String(digit))) return true;
  }
  return false;
}

function portListPrefixOk(value) {
  if (value === "") return true;
  if (!/^[\d\s,-]*$/.test(value)) return false;
  if (/,,|--|,-|-,/.test(value.replace(/\s/g, ""))) return false;
  const body = value.trimEnd();
  if (/[,\-]$/.test(body)) {
    const head = body.slice(0, -1).trimEnd();
    return head !== "" && portListPrefixOk(head);
  }
  const parts = body.split(/\s*,\s*|\s*-\s*/);
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    if (part === "") return false;
    if (i < parts.length - 1) {
      if (!new RegExp(`^${PORT_PATTERN}$`).test(part)) return false;
      continue;
    }
    if (!/^\d{1,5}$/.test(part) || !portPrefixOk(part)) return false;
  }
  return true;
}

function bindPort(input) {
  if (!input || input.dataset.portBound) return;
  input.dataset.portBound = "1";
  input.maxLength = 64;
  input.inputMode = "decimal";
  input.spellcheck = false;
  if (!input.placeholder || input.placeholder === "port") input.placeholder = "445, 139, 8000-8010";
  input.pattern = `${PORT_PATTERN}(?:\\s*[,\\-]\\s*${PORT_PATTERN})*`;
  allowValue(input, portListPrefixOk);
}

function bindPortPair(row) {
  const outside = row.querySelector("[data-out]");
  const inside = row.querySelector("[data-in]");
  if (!outside || !inside || outside.dataset.fillBound) return;
  outside.dataset.fillBound = "1";
  bindPort(outside);
  bindPort(inside);
  outside.addEventListener("input", () => {
    if (inside.dataset.edited === "1") return;
    inside.value = outside.value;
  });
  inside.addEventListener("input", () => {
    inside.dataset.edited = "1";
  });
}

function netNamePrefixOk(value) {
  if (value === "") return true;
  if (value.length > 12) return false;
  return /^[A-Za-z][A-Za-z0-9_]*$/.test(value);
}

function kidNamePrefixOk(value) {
  if ([...value].length > 32) return false;
  return !/[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(value);
}

function displayNamePrefixOk(value) {
  if (value === "") return true;
  if (/[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(value)) return false;
  return new TextEncoder().encode(value).length <= 122;
}

function bindFieldRules(root = document) {
  root.querySelectorAll("#hostname, [data-hostname]").forEach((el) => {
    el.maxLength = 63;
    el.autocapitalize = "off";
    el.spellcheck = false;
    allowValue(el, hostPrefixOk);
  });
  root.querySelectorAll("[data-f='name']:not([data-hostname]), [data-redir-name]").forEach((el) => {
    el.removeAttribute("maxlength");
    el.autocapitalize = "off";
    el.spellcheck = false;
    allowValue(el, displayNamePrefixOk);
  });
  root.querySelectorAll("[data-kid-name-input]").forEach((el) => {
    el.removeAttribute("maxlength");
    el.spellcheck = false;
    allowValue(el, kidNamePrefixOk);
  });
  root.querySelectorAll("input[name='mac'][placeholder], input[name='mac'][placeholder='AA:BB:CC:DD:EE:FF']").forEach((el) => {
    el.placeholder = "AA:BB:CC:DD:EE:FF";
    el.maxLength = 17;
    el.spellcheck = false;
    allowValue(el, macPrefixOk, (value) => value.toUpperCase());
  });
  root.querySelectorAll("[data-net-name-input]").forEach((el) => {
    el.maxLength = 12;
    el.pattern = "[A-Za-z][A-Za-z0-9_]{0,11}";
    el.autocapitalize = "off";
    el.spellcheck = false;
    allowValue(el, netNamePrefixOk);
  });
  root.querySelectorAll("[data-vlan-id], form#vlan-add-form input[name='vid']").forEach((el) => bindVlanId(el));
  root.querySelectorAll("[data-f='mac']").forEach((el) => {
    el.placeholder = "AA:BB:CC:DD:EE:FF";
    el.maxLength = 17;
    el.spellcheck = false;
    allowValue(el, macPrefixOk, (value) => value.toUpperCase());
  });
  root.querySelectorAll("[data-wan-live], [data-wan-dns]").forEach((el) => {
    if (el.tagName !== "INPUT") return;
    el.maxLength = 15;
    el.inputMode = "decimal";
    allowValue(el, ipPrefixOk);
  });
  root.querySelectorAll("[data-port]").forEach((el) => bindPort(el));
  root.querySelectorAll("table#ports tr[data-more]").forEach((row) => bindPortPair(row));
}
window.bindFieldRules = bindFieldRules;

function clearFieldErrors(root) {
  root?.querySelectorAll(".bad").forEach((el) => el.classList.remove("bad"));
}
window.clearFieldErrors = clearFieldErrors;

function fitsPattern(el, value) {
  if (value === "") return true;
  if (el.maxLength > 0 && el.maxLength < 100000 && value.length > el.maxLength) return false;
  if (el.matches("[data-port]")) return portListPrefixOk(value);
  const pattern = el.pattern;
  if (!pattern) return true;
  let full;
  try {
    full = new RegExp(`^(?:${pattern})$`);
  } catch (err) {
    return true;
  }
  if (full.test(value)) return true;
  if (pattern.includes("6553")) return portPrefixOk(value);
  if (pattern.includes("409")) return vlanPrefixOk(value);
  if (pattern.includes("25[0-5]")) return ipPrefixOk(value);
  if (pattern.includes("{2}:")) return macPrefixOk(value);
  if (pattern.startsWith("[A-Za-z0-9]([A-Za-z0-9\\-]")) return hostPrefixOk(value);
  if (pattern.startsWith("[A-Za-z][A-Za-z0-9_]{0,11}")) return netNamePrefixOk(value);
  return false;
}

function valueProblem(el) {
  if (el.matches("[data-wan-live], [data-wan-dns]")) return t("validation.ip");
  if (el.matches("[data-vlan-id]")) return t("network.vlan_range");
  if (el.matches("[data-f='mac']") || (el.pattern || "").includes("[0-9a-fA-F]{2}:")) return MAC_HINT;
  if (el.matches("[data-port]")) return t("validation.ports");
  if (el.matches("[data-net-name-input]")) return t("network.name_limit");
  if (el.matches("[data-kid-name-input]")) return t("validation.kid_name");
  if (el.matches("#hostname, [data-hostname]")) return t("validation.hostname");
  if (el.matches("[data-f='name'], [data-redir-name]")) {
    return t("validation.display_name");
  }
  const label = el.closest("label")?.querySelector("span")?.textContent.replace(/\s+/g, " ").trim();
  return label ? t("validation.check", { label }) : t("validation.entry");
}

function htmlOk(el, required = false) {
  const value = el.value.trim();
  if (!value) return !required;
  if (!el.pattern) return true;
  return new RegExp(`^(?:${el.pattern})$`).test(value);
}

function watchPatterns() {
  if (document.documentElement.dataset.patterns) return;
  document.documentElement.dataset.patterns = "1";
  document.addEventListener(
    "beforeinput",
    (event) => {
      const el = event.target;
      if (!el || el.tagName !== "INPUT" || !el.pattern || event.data == null) return;
      const start = el.selectionStart ?? el.value.length;
      const end = el.selectionEnd ?? start;
      const mac = el.pattern.includes("{2}:");
      const data = mac ? event.data.toUpperCase() : event.data;
      const next = el.value.slice(0, start) + data + el.value.slice(end);
      if (!fitsPattern(el, next)) event.preventDefault();
    },
    true,
  );
  document.addEventListener(
    "input",
    (event) => {
      const el = event.target;
      if (!el || el.tagName !== "INPUT" || !el.pattern) return;
      let next = el.pattern.includes("{2}:") ? el.value.toUpperCase() : el.value;
      while (next && !fitsPattern(el, next)) next = next.slice(0, -1);
      if (next !== el.value) el.value = next;
    },
    true,
  );
}

bindFieldRules();
watchPatterns();

if (document.body.classList.contains("net")) {
  document.querySelectorAll("form.card").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!form.classList.contains("editing")) return;
      if (typeof window.discardOpenRows === "function" && !window.discardOpenRows(form)) {
        event.preventDefault();
        return;
      }
      packFixedHosts(form);
      clearFieldErrors(form);
      const staticWan = form.id === "wan" && !document.querySelector("#wan-proto")?.checked;
      const badField = [...form.querySelectorAll("input[pattern]")].find((el) => {
        if (el.disabled || el.closest("tr[data-draft], tr[data-editing]")) return false;
        const required = staticWan && el.matches("[data-wan-live]");
        return !htmlOk(el, required);
      });
      if (badField) {
        event.preventDefault();
        badField.classList.add("bad");
        window.toast(valueProblem(badField));
      }
    });
  });
}

applySeenFilterStateFromCookie();
applySeenFilters(false);
paintDeviceSpeeds(document);
syncEmptyLists();
document.querySelectorAll("table.fixed").forEach(labelHeads);
