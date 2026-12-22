function normalizeDomain(value) {
  const text = String(value || "").trim().toLowerCase();
  if (!text) return "";
  try {
    return new URL(`http://${text}`).hostname.replace(/\.$/, "");
  } catch {
    return "";
  }
}

function domainProblem(value) {
  const text = String(value || "").trim().toLowerCase();
  if (!text) return t("table.domain_name_required");
  if (/[/:?#@\\]/.test(text)) return t("table.domain_use_name");
  if (/[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(text)) {
    return t("table.domain_invalid");
  }
  const ascii = normalizeDomain(text);
  if (!ascii || ascii.length > 253) return t("table.domain_invalid");
  if (!/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/.test(ascii)) {
    return t("table.domain_invalid");
  }
  const labels = ascii.split(".");
  if (labels.every((part) => /^\d+$/.test(part))) return t("table.domain_invalid");
  if (!labels.at(-1)?.[0]?.match(/[a-z]/)) return t("table.domain_invalid");
  return "";
}

function showRowToast(message) {
  if (typeof window.toast === "function") window.toast(message);
  else window.alert(message);
}

function htmlPortOk(input) {
  const raw = String(input?.value ?? "");
  if (!raw.trim()) return raw === "";
  if (typeof portOk === "function") return portOk(raw.trim());
  if (!/^[0-9]+$/.test(raw.trim())) return false;
  const n = Number(raw.trim());
  return n >= 1 && n <= 65535;
}

function draftCells(draft, optional) {
  return [...draft.querySelectorAll("td")].slice(0, -1).map((cell, index) => {
    const fields = [...cell.querySelectorAll("input, select")];
    if (!fields.length) return cell.textContent.trim();
    const ip = fields.find((field) => field.dataset.ip);
    const port = fields.find((field) => field.dataset.port);
    if (cell.querySelector(".pair")) {
      const host = ip ? ip.value.trim() : fields[0]?.value.trim() || "";
      const num = port ? port.value.trim() : fields[1]?.value.trim() || "";
      if (num && typeof portOk === "function" && !portOk(num)) return "";
      if (!host && !num) return "";
      if (!host) return `:${num}`;
      if (!num) return host;
      return `${host}:${num}`;
    }
    return fields.length === 1 ? fields[0].value : fields.map((field) => field.value).join(" ");
  });
}

function normCell(value, index, optional) {
  const text = String(value || "").trim().toLowerCase();
  if (optional.has(index) && (!text || text === "any")) return "any";
  return text;
}

function ruleTrashButton() {
  return `<button type="button" class="icon icon-trash" data-row-del aria-label="${t('common.delete')}">${ICON_TRASH}</button>`;
}

function ruleRowButtons() {
  return rowViewButtons();
}

function hostPortSplit(text) {
  const raw = String(text || "").trim();
  if (!raw || raw === "any") return { host: "", port: "" };
  if (raw.includes("/")) return { host: raw, port: "" };
  const idx = raw.indexOf(":");
  if (idx === -1) return { host: raw.split(" ")[0], port: "" };
  if (idx === 0) return { host: "", port: raw.slice(1) };
  if (raw.includes("::")) {
    const slash = raw.indexOf("/");
    const hostEnd = slash >= 0 ? slash : raw.length;
    const host = raw.slice(0, hostEnd);
    const after = raw.slice(hostEnd);
    if (after.startsWith(":") && !after.startsWith(":/")) {
      return { host, port: after.slice(1).replace(/^\//, "") };
    }
    return { host: raw, port: "" };
  }
  return { host: raw.slice(0, idx).split(" ")[0], port: raw.slice(idx + 1) };
}
window.fwSplitHostPort = hostPortSplit;

const ZONE_ROUTER_EN = "<this router>";
const ZONE_DEVICES_EN = "<any device>";
const ZONE_ROUTER = t("common.this_router");
const ZONE_DEVICES = t("common.any_device");

function zoneToFields(text) {
  const raw = String(text || "").trim();
  let host = "";
  let port = "";
  let labeled = false;
  const routerLabels = [ZONE_ROUTER, ZONE_ROUTER_EN];
  const deviceLabels = [ZONE_DEVICES, ZONE_DEVICES_EN];
  for (const label of [...routerLabels, ...deviceLabels, "*"]) {
    if (raw === label || raw.startsWith(`${label}:`)) {
      host = label;
      port = raw === label ? "" : raw.slice(label.length + 1);
      labeled = true;
      break;
    }
  }
  if (!labeled) {
    const split = hostPortSplit(raw);
    host = split.host;
    port = split.port;
  }
  if (!host || host === "any" || routerLabels.includes(host)) {
    return { dest: "", destIp: "", port, label: ZONE_ROUTER };
  }
  if (host === "*" || deviceLabels.includes(host)) {
    return { dest: "*", destIp: "", port, label: ZONE_DEVICES };
  }
  return { dest: "*", destIp: host, port, label: host };
}

function zoneToText(dest, destIp, port) {
  const to = zoneToFields(destIp || (dest === "*" ? "*" : ""));
  return port ? `${to.label}:${port}` : to.label;
}

function zoneFromFields(text) {
  const raw = String(text || "").trim();
  if (!raw || raw === "any" || raw === ZONE_DEVICES || raw === ZONE_DEVICES_EN) {
    return { srcIp: "", label: ZONE_DEVICES };
  }
  const host = hostPortSplit(raw).host;
  return !host || host === "any" ? { srcIp: "", label: ZONE_DEVICES } : { srcIp: host, label: host };
}

function zoneSelectValue(row) {
  return row.dataset.snapDestIp || (row.dataset.snapRuleDest === "*" ? "*" : "");
}

function portColumn(table) {
  return table?.dataset.portCol === "1";
}

function policyLabel(value) {
  return { ACCEPT: t("common.allow"), REJECT: t("common.block"), DROP: t("policy.ignore") }[String(value || "").toUpperCase()] || value;
}

function policyValue(label) {
  const text = String(label || "").trim().toLowerCase();
  const values = {
    [t("common.allow").toLowerCase()]: "ACCEPT",
    allow: "ACCEPT",
    accept: "ACCEPT",
    [t("common.block").toLowerCase()]: "REJECT",
    block: "REJECT",
    reject: "REJECT",
    [t("policy.ignore").toLowerCase()]: "DROP",
    ignore: "DROP",
    drop: "DROP",
  };
  return values[text] || String(label || "").trim();
}
window.policyValue = policyValue;

function showZoneRow(table, shown) {
  if (isWanRuleTable(table)) {
    const to = zoneToFields(shown[1]);
    shown[1] = to.label;
    if (!shown[2] || shown[2] === "any") shown[2] = "";
    shown[3] = policyLabel(policyValue(shown[3]));
    return shown;
  }
  shown[1] = zoneFromFields(shown[1]).label;
  const to = zoneToFields(shown[2]);
  if (portColumn(table)) {
    shown[2] = to.label;
    if (!shown[3] || shown[3] === "any") shown[3] = "";
    shown[4] = policyLabel(policyValue(shown[4]));
    return shown;
  }
  shown[2] = to.port ? `${to.label}:${to.port}` : to.label;
  shown[3] = policyLabel(policyValue(shown[3]));
  return shown;
}

window.zoneToFields = zoneToFields;
window.zoneFromFields = zoneFromFields;

function stampZoneRuleRow(row, table, shown) {
  row.dataset.ruleName = shown[0];
  if (isWanRuleTable(table)) {
    const to = zoneToFields(shown[1]);
    const port = String(shown[2] || "").trim();
    row.dataset.target = policyValue(shown[3]);
    row.dataset.srcIp = "";
    row.dataset.destIp = to.destIp;
    row.dataset.ruleDest = to.dest;
    row.dataset.destPort = !port || port === "any" ? "" : port;
    return;
  }
  const to = zoneToFields(shown[2]);
  const ported = portColumn(table);
  const port = ported ? String(shown[3] || "").trim() : to.port;
  row.dataset.target = policyValue(ported ? shown[4] : shown[shown.length - 1]);
  row.dataset.srcIp = zoneFromFields(shown[1]).srcIp;
  row.dataset.destIp = to.destIp;
  row.dataset.ruleDest = to.dest;
  row.dataset.destPort = !port || port === "any" ? "" : port;
}

function anyNetwork(value) {
  return (
    !value ||
    value === "any" ||
    value === "*" ||
    value === t("common.any_network") ||
    value === "<any network>"
  );
}

function storedNetwork(value) {
  return anyNetwork(value) ? "*" : value;
}
window.storedNetwork = storedNetwork;

function anyDevice(value) {
  return (
    !value ||
    value === "any" ||
    value === t("common.any_device") ||
    value === "<any device>"
  );
}

function networkOptionLabel(table, index, value) {
  if (anyNetwork(value)) return t("common.any_network");
  const draft = table?.querySelector("tr[data-draft]");
  const select = draft?.children[index]?.querySelector("select");
  const match = [...(select?.options || [])].find((option) => option.value === value);
  return match?.textContent.trim() || value;
}

function showGlobalRow(shown, table) {
  shown[1] = networkOptionLabel(table, 1, shown[1]);
  shown[2] = networkOptionLabel(table, 2, shown[2]);
  shown[3] = !shown[3] || shown[3] === "any" ? "" : shown[3];
  shown[4] = policyLabel(policyValue(shown[4]));
}

function showDeviceRow(shown) {
  shown[1] = anyDevice(shown[1]) ? t("common.any_device") : shown[1];
  shown[2] = anyDevice(shown[2]) ? t("common.any_device") : shown[2];
  shown[3] = !shown[3] || shown[3] === "any" ? "" : shown[3];
  shown[4] = policyLabel(policyValue(shown[4]));
}

function stampGlobalRuleRow(row, shown) {
  row.dataset.ruleName = shown[0];
  row.dataset.ruleSrc = storedNetwork(shown[1]);
  row.dataset.ruleDest = storedNetwork(shown[2]);
  row.dataset.destPort = !shown[3] || shown[3] === "any" ? "" : shown[3];
  row.dataset.target = policyValue(shown[4] || "");
}

function deviceZoneFor(ip) {
  if (!ip || typeof window.zoneForIp !== "function") return "";
  return window.zoneForIp(ip) || "";
}

function stampDeviceRuleRow(row, shown) {
  const fromIp = anyDevice(shown[1]) ? "" : shown[1];
  const toIp = anyDevice(shown[2]) ? "" : shown[2];
  row.dataset.ruleName = shown[0];
  row.dataset.srcIp = fromIp;
  row.dataset.ruleSrc = fromIp ? deviceZoneFor(fromIp) : "*";
  row.dataset.destIp = toIp;
  row.dataset.ruleDest = toIp ? deviceZoneFor(toIp) : "*";
  row.dataset.destPort = !shown[3] || shown[3] === "any" ? "" : shown[3];
  row.dataset.target = policyValue(shown[4] || "");
}

function paintRuleRow(table, shown) {
  const row = document.createElement("tr");
  row.dataset.set = "";
  const formId = table.closest("form")?.id || "";
  const display = shown.slice();
  if (table.dataset.rules === "net") showZoneRow(table, display);
  else if (formId === "global-rules") showGlobalRow(display, table);
  else if (formId === "device-rules") showDeviceRow(display);
  const act = table.dataset.rules === "net" || formId === "device-rules" ? ruleRowButtons() : ruleTrashButton();
  row.innerHTML = `${display.map(() => "<td></td>").join("")}<td class="act">${act}</td>`;
  display.forEach((value, index) => {
    row.children[index].textContent = value;
  });
  if (table.dataset.rules === "net") stampZoneRuleRow(row, table, shown);
  else if (formId === "device-rules") stampDeviceRuleRow(row, shown);
  else if (formId === "global-rules") stampGlobalRuleRow(row, shown);
  const draft = table.querySelector("tr[data-draft], tr[data-more]");
  draft?.before(row);
  if (typeof markMarquees === "function") markMarquees(row);
  if (draft) {
    draft.querySelectorAll("input").forEach((input) => {
      input.value = "";
      delete input.dataset.edited;
    });
    draft.querySelectorAll("select").forEach((select) => {
      select.selectedIndex = 0;
    });
  }
}

function isWanRuleTable(table) {
  return table.dataset.rules === "net" && !!table.closest("form#wan");
}

function snapNetRuleRow(row) {
  row.dataset.snapName = row.dataset.ruleName || row.children[0].textContent.trim();
  row.dataset.snapSrcIp = row.dataset.srcIp || "";
  row.dataset.snapDestIp = row.dataset.destIp || "";
  row.dataset.snapRuleDest = row.dataset.ruleDest || "";
  row.dataset.snapDestPort = row.dataset.destPort || "";
  const actionIndex = portColumn(row.closest("table")) ? 4 : 3;
  row.dataset.snapTarget = row.dataset.target || policyValue(row.children[actionIndex]?.textContent) || "";
}

function restoreNetRuleRow(row, table) {
  row.children[0].textContent = row.dataset.snapName || "";
  row.dataset.ruleName = row.dataset.snapName || "";
  row.dataset.srcIp = row.dataset.snapSrcIp || "";
  row.dataset.destIp = row.dataset.snapDestIp || "";
  row.dataset.ruleDest = row.dataset.snapRuleDest || "";
  row.dataset.destPort = row.dataset.snapDestPort || "";
  row.dataset.target = row.dataset.snapTarget || "";
  if (isWanRuleTable(table)) {
    row.children[1].textContent = zoneToText(row.dataset.ruleDest, row.dataset.destIp, "");
    row.children[2].textContent = row.dataset.destPort || "";
    row.children[3].textContent = policyLabel(row.dataset.snapTarget || "");
    delete row.dataset.editing;
    row.lastElementChild.innerHTML = ruleRowButtons();
    return;
  }
  const ported = portColumn(table);
  const toText = zoneToText(
    row.dataset.ruleDest,
    row.dataset.destIp,
    ported ? "" : row.dataset.destPort,
  );
  row.children[1].textContent = row.dataset.srcIp || ZONE_DEVICES;
  row.children[2].textContent = toText;
  if (ported) {
    row.children[3].textContent = row.dataset.destPort || "";
    row.children[4].textContent = policyLabel(row.dataset.snapTarget || "");
  } else {
    row.children[3].textContent = policyLabel(row.dataset.snapTarget || "");
  }
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
}

function beginNetRuleEdit(row, table) {
  const draft = table.querySelector("tr[data-draft]");
  if (!draft || row.dataset.editing !== undefined) return;
  snapNetRuleRow(row);
  row.dataset.editing = "";
  row.children[0].innerHTML = draft.children[0].innerHTML;
  row.children[0].querySelector("input").value = row.dataset.snapName;
  if (isWanRuleTable(table)) {
    row.children[1].innerHTML = draft.children[1].innerHTML;
    row.children[2].innerHTML = draft.children[2].innerHTML;
    row.children[3].innerHTML = draft.children[3].innerHTML;
    const sel = row.children[1].querySelector("select");
    if (sel) sel.value = zoneSelectValue(row);
    const port = row.children[2].querySelector("[data-port]");
    if (port) port.value = row.dataset.snapDestPort || "";
    const target = row.children[3].querySelector("select");
    if (target) target.value = row.dataset.snapTarget || "REJECT";
  } else if (portColumn(table)) {
    row.children[1].innerHTML = draft.children[1].innerHTML;
    row.children[2].innerHTML = draft.children[2].innerHTML;
    row.children[3].innerHTML = draft.children[3].innerHTML;
    row.children[4].innerHTML = draft.children[4].innerHTML;
    const srcSel = row.children[1].querySelector("select");
    if (srcSel && row.dataset.snapSrcIp) srcSel.value = row.dataset.snapSrcIp;
    const destSel = row.children[2].querySelector("select");
    if (destSel) destSel.value = zoneSelectValue(row);
    const port = row.children[3].querySelector("[data-port]");
    if (port) port.value = row.dataset.snapDestPort || "";
    const target = row.children[4].querySelector("select");
    if (target) target.value = row.dataset.snapTarget || "REJECT";
  } else {
    row.children[1].innerHTML = draft.children[1].innerHTML;
    row.children[2].innerHTML = draft.children[2].innerHTML;
    const srcSel = row.children[1].querySelector("select");
    if (srcSel && row.dataset.snapSrcIp) srcSel.value = row.dataset.snapSrcIp;
    const destSel = row.children[2].querySelector("select");
    const port = row.children[2].querySelector("[data-port]");
    if (destSel) destSel.value = zoneSelectValue(row);
    if (port) port.value = row.dataset.snapDestPort || "";
  }
  if (!portColumn(table) && !isWanRuleTable(table)) {
    row.children[3].innerHTML = draft.children[3].innerHTML;
    const target = row.children[3].querySelector("select");
    if (target) target.value = row.dataset.snapTarget || "REJECT";
  }
  row.lastElementChild.innerHTML = rowEditButtons();
  row.querySelectorAll("select[data-ip]").forEach((select) => {
    const toCell = select.closest("td") === row.children[isWanRuleTable(table) ? 1 : 2];
    select.dataset.keep = toCell ? zoneSelectValue(row) : row.dataset.snapSrcIp || "";
  });
  if (typeof fillRuleDevices === "function") fillRuleDevices();
}

function firewallEditKind(table) {
  if (!table) return "";
  if (table.closest("form")?.id === "device-rules") return "device";
  if (table.dataset.rules === "net") return "net";
  if (table.closest("form")?.id === "global-rules") return "global";
  if (table.id === "ports") return "port";
  return "";
}

function beginGlobalRuleEdit(row, table) {
  const draft = table.querySelector("tr[data-draft]");
  if (!draft || row.dataset.editing !== undefined) return;
  row.dataset.snapName = row.dataset.ruleName || row.children[0].textContent.trim();
  row.dataset.snapSrc = row.dataset.ruleSrc || "";
  row.dataset.snapDest = row.dataset.ruleDest || "";
  row.dataset.snapSrcLabel = row.children[1].textContent.trim();
  row.dataset.snapDestLabel = row.children[2].textContent.trim();
  row.dataset.snapPort = row.dataset.destPort || "";
  row.dataset.snapTarget = row.dataset.target || row.children[4]?.textContent?.trim() || "";
  row.dataset.editing = "";
  for (let index = 0; index < 5; index += 1) row.children[index].innerHTML = draft.children[index].innerHTML;
  row.children[0].querySelector("input").value = row.dataset.snapName;
  const src = row.children[1].querySelector("select");
  const dest = row.children[2].querySelector("select");
  keepSelect(src, row.dataset.snapSrc || "");
  keepSelect(dest, row.dataset.snapDest || "");
  const port = row.children[3].querySelector("input");
  if (port) port.value = row.dataset.snapPort;
  const target = row.children[4].querySelector("select");
  if (target) target.value = row.dataset.snapTarget || "REJECT";
  row.lastElementChild.innerHTML = rowEditButtons();
}

function restoreGlobalRuleEdit(row) {
  row.children[0].textContent = row.dataset.snapName || "";
  row.dataset.ruleName = row.dataset.snapName || "";
  row.dataset.ruleSrc = row.dataset.snapSrc || "";
  row.dataset.ruleDest = row.dataset.snapDest || "";
  row.dataset.destPort = row.dataset.snapPort || "";
  row.dataset.target = row.dataset.snapTarget || "";
  row.children[1].textContent = row.dataset.snapSrcLabel || row.dataset.snapSrc || t("common.any_network");
  row.children[2].textContent = row.dataset.snapDestLabel || row.dataset.snapDest || t("common.any_network");
  row.children[3].textContent = row.dataset.snapPort || "";
  row.children[4].textContent = policyLabel(row.dataset.snapTarget || "");
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
}

function commitGlobalRuleEdit(row) {
  const name = row.children[0].querySelector("input")?.value.trim() || "";
  if (!name) {
    showRowToast(t("table.fill_name"));
    return false;
  }
  const portInput = row.children[3].querySelector("input");
  if (portInput && !htmlPortOk(portInput)) {
    portInput.classList.add("bad");
    showRowToast(t("validation.ports"));
    return false;
  }
  const srcSel = row.children[1].querySelector("select");
  const destSel = row.children[2].querySelector("select");
  const src = storedNetwork(srcSel?.value || "");
  const dest = storedNetwork(destSel?.value || "");
  const port = portInput?.value.trim() || "";
  const target = row.children[4].querySelector("select")?.value || "REJECT";
  row.dataset.ruleName = name;
  row.dataset.ruleSrc = src;
  row.dataset.ruleDest = dest;
  row.dataset.destPort = port;
  row.dataset.target = target;
  row.children[0].textContent = name;
  row.children[1].textContent = src === "*" ? t("common.any_network") : srcSel.selectedOptions[0]?.textContent.trim() || src;
  row.children[2].textContent = dest === "*" ? t("common.any_network") : destSel.selectedOptions[0]?.textContent.trim() || dest;
  row.children[3].textContent = port;
  row.children[4].textContent = policyLabel(target);
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
  return true;
}

function protoBits(proto) {
  const parts = String(proto || "").split(/\s+/);
  return { tcp: parts.includes("tcp"), udp: parts.includes("udp") };
}

function protoValue(tcp, udp) {
  if (tcp && udp) return "tcp udp";
  if (tcp) return "tcp";
  if (udp) return "udp";
  return "";
}

function protoCell(tcp, udp) {
  const box = (attr, on, label) =>
    `<label class="mode"><span class="switch"><input type="checkbox" ${attr}${on ? " checked" : ""}><i></i></span><span class="toggle-label">${label}</span></label>`;
  return `<span class="proto">${box("data-tcp", tcp, "TCP")}${box("data-udp", udp, "UDP")}</span>`;
}

function deviceZone(select) {
  return select?.selectedOptions?.[0]?.dataset?.zone || "";
}

function beginPortEdit(row, table) {
  const draft = table.querySelector("tr[data-more]");
  if (!draft || row.dataset.editing !== undefined) return;
  row.dataset.snapName = row.dataset.name || row.children[0].textContent.trim();
  row.dataset.snapDevice = row.children[1].textContent.trim();
  row.dataset.snapDestIp = row.dataset.destIp || "";
  row.dataset.snapDest = row.dataset.dest || "";
  row.dataset.snapSrcDport = row.dataset.srcDport || row.children[2].textContent.trim();
  row.dataset.snapDestPort = row.dataset.destPort || row.children[3].textContent.trim();
  const liveTcp = row.children[4]?.querySelector("[data-tcp]");
  const liveUdp = row.children[4]?.querySelector("[data-udp]");
  row.dataset.snapProto = liveTcp || liveUdp
    ? protoValue(!!liveTcp?.checked, !!liveUdp?.checked)
    : (row.dataset.proto || "");
  row.dataset.editing = "";
  row.children[0].innerHTML = `<input data-redir-name placeholder="${t("common.name_placeholder")}" autocapitalize="off" spellcheck="false">`;
  for (let index = 1; index < 4; index += 1) row.children[index].innerHTML = draft.children[index].innerHTML;
  const name = row.children[0].querySelector("input");
  if (name) name.value = row.dataset.snapName;
  row.querySelectorAll("[data-port]").forEach((field) => {
    delete field.dataset.portBound;
    delete field.dataset.allow;
  });
  if (typeof window.bindFieldRules === "function") window.bindFieldRules(row);
  const device = row.children[1].querySelector("select");
  if (device) {
    const ip = row.dataset.snapDestIp;
    if (ip && ![...device.options].some((option) => option.value === ip)) {
      const option = document.createElement("option");
      option.value = ip;
      option.textContent = row.dataset.snapDevice || ip;
      option.dataset.zone = row.dataset.snapDest || "";
      device.append(option);
    }
    device.value = ip;
  }
  const outside = row.children[2].querySelector("[data-port]");
  const inside = row.children[3].querySelector("[data-port]");
  if (outside) outside.value = row.dataset.snapSrcDport;
  if (inside) inside.value = row.dataset.snapDestPort;
  const bits = protoBits(row.dataset.snapProto);
  const tcp = row.children[4].querySelector("[data-tcp]");
  const udp = row.children[4].querySelector("[data-udp]");
  if (tcp) tcp.checked = bits.tcp;
  if (udp) udp.checked = bits.udp;
  row.lastElementChild.innerHTML = rowEditButtons();
}

function restorePortEdit(row) {
  const bits = protoBits(row.dataset.snapProto);
  row.dataset.name = row.dataset.snapName || "";
  row.dataset.destIp = row.dataset.snapDestIp || "";
  row.dataset.dest = row.dataset.snapDest || "";
  row.dataset.srcDport = row.dataset.snapSrcDport || "";
  row.dataset.destPort = row.dataset.snapDestPort || "";
  row.dataset.proto = row.dataset.snapProto || "";
  row.children[0].textContent = row.dataset.snapName || "";
  row.children[1].textContent = row.dataset.snapDevice || row.dataset.destIp || "";
  row.children[2].textContent = row.dataset.snapSrcDport || "";
  row.children[3].textContent = row.dataset.snapDestPort || "";
  const tcpBox = row.children[4].querySelector("[data-tcp]");
  const udpBox = row.children[4].querySelector("[data-udp]");
  if (tcpBox) tcpBox.checked = bits.tcp;
  if (udpBox) udpBox.checked = bits.udp;
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
}

function commitPortEdit(row) {
  const nameInput = row.children[0].querySelector("input");
  const device = row.children[1].querySelector("select");
  const outside = row.children[2].querySelector("[data-port]");
  const inside = row.children[3].querySelector("[data-port]");
  const tcp = row.children[4].querySelector("[data-tcp]");
  const udp = row.children[4].querySelector("[data-udp]");
  const name = nameInput?.value.trim() || "";
  const ip = device?.value.trim() || "";
  const routerPort = outside?.value.trim() || "";
  const devicePort = inside?.value.trim() || "";
  const proto = protoValue(tcp?.checked, udp?.checked);
  nameInput?.classList.toggle("bad", !name);
  device?.classList.toggle("bad", !ip);
  outside?.classList.toggle("bad", !routerPort || !htmlPortOk(outside));
  inside?.classList.toggle("bad", !devicePort || !htmlPortOk(inside));
  if (!name) {
    showRowToast(t("table.fill_name"));
    return false;
  }
  if (!ip) {
    showRowToast(t("common.select_device"));
    return false;
  }
  if (!routerPort || !devicePort || !htmlPortOk(outside) || !htmlPortOk(inside)) {
    showRowToast(t("validation.ports"));
    return false;
  }
  if (!proto) {
    showRowToast(t("table.protocol_required"));
    return false;
  }
  const label = device.selectedOptions[0]?.textContent.trim() || ip;
  row.dataset.name = name;
  row.dataset.device = label;
  row.dataset.destIp = ip.split(" ")[0];
  row.dataset.dest = deviceZone(device) || row.dataset.snapDest || "";
  row.dataset.srcDport = routerPort;
  row.dataset.destPort = devicePort;
  row.dataset.proto = proto;
  row.children[0].textContent = name;
  row.children[1].textContent = label;
  row.children[2].textContent = routerPort;
  row.children[3].textContent = devicePort;
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
  return true;
}

function deviceChoiceLabel(select) {
  const value = select?.value || "";
  if (!value) return t("common.any_device");
  return select.selectedOptions[0]?.textContent.trim() || value;
}

function beginDeviceRuleEdit(row, table) {
  const draft = table.querySelector("tr[data-draft]");
  if (!draft || row.dataset.editing !== undefined) return;
  row.dataset.snapName = row.dataset.ruleName || row.children[0].textContent.trim();
  row.dataset.snapSrcIp = row.dataset.srcIp || "";
  row.dataset.snapSrc = row.dataset.ruleSrc || "";
  row.dataset.snapDestIp = row.dataset.destIp || "";
  row.dataset.snapDest = row.dataset.ruleDest || "";
  row.dataset.snapPort = row.dataset.destPort || "";
  row.dataset.snapTarget = row.dataset.target || policyValue(row.children[4]?.textContent) || "";
  row.dataset.snapFromLabel = row.children[1].textContent.trim();
  row.dataset.snapToLabel = row.children[2].textContent.trim();
  row.dataset.editing = "";
  for (let index = 0; index < 5; index += 1) row.children[index].innerHTML = draft.children[index].innerHTML;
  row.children[0].querySelector("input").value = row.dataset.snapName;
  const fromIp = row.children[1].querySelector("select");
  const toIp = row.children[2].querySelector("select");
  if (fromIp) fromIp.dataset.keep = row.dataset.snapSrcIp || "";
  if (toIp) toIp.dataset.keep = row.dataset.snapDestIp || "";
  const port = row.children[3].querySelector("[data-port]");
  if (port) port.value = row.dataset.snapPort || "";
  const target = row.children[4].querySelector("select");
  if (target) target.value = row.dataset.snapTarget || "REJECT";
  row.lastElementChild.innerHTML = rowEditButtons();
  if (typeof fillRuleDevices === "function") fillRuleDevices();
}

function restoreDeviceRuleEdit(row) {
  row.dataset.ruleName = row.dataset.snapName || "";
  row.dataset.srcIp = row.dataset.snapSrcIp || "";
  row.dataset.ruleSrc = row.dataset.snapSrc || "";
  row.dataset.destIp = row.dataset.snapDestIp || "";
  row.dataset.ruleDest = row.dataset.snapDest || "";
  row.dataset.destPort = row.dataset.snapPort || "";
  row.dataset.target = row.dataset.snapTarget || "";
  row.children[0].textContent = row.dataset.snapName || "";
  row.children[1].textContent = row.dataset.snapFromLabel || t("common.any_device");
  row.children[2].textContent = row.dataset.snapToLabel || t("common.any_device");
  row.children[3].textContent = row.dataset.snapPort || "";
  row.children[4].textContent = policyLabel(row.dataset.snapTarget || "");
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
}

function commitDeviceRuleEdit(row) {
  const name = row.children[0].querySelector("input")?.value.trim() || "";
  if (!name) {
    showRowToast(t("table.fill_name"));
    return false;
  }
  const portInput = row.children[3].querySelector("[data-port]");
  if (portInput && !htmlPortOk(portInput)) {
    portInput.classList.add("bad");
    showRowToast(t("validation.ports"));
    return false;
  }
  const fromIp = row.children[1].querySelector("select");
  const toIp = row.children[2].querySelector("select");
  const srcIp = fromIp?.value || "";
  const destIp = toIp?.value || "";
  if (!srcIp && !destIp) {
    showRowToast(t("table.pick_device"));
    return false;
  }
  const src = srcIp ? fromIp.selectedOptions[0]?.dataset.zone || deviceZoneFor(srcIp) : "*";
  const dest = destIp ? toIp.selectedOptions[0]?.dataset.zone || deviceZoneFor(destIp) : "*";
  const port = portInput?.value.trim() || "";
  const target = row.children[4].querySelector("select")?.value || "REJECT";
  row.dataset.ruleName = name;
  row.dataset.srcIp = srcIp;
  row.dataset.ruleSrc = src;
  row.dataset.destIp = destIp;
  row.dataset.ruleDest = dest;
  row.dataset.destPort = port;
  row.dataset.target = target;
  row.children[0].textContent = name;
  row.children[1].textContent = deviceChoiceLabel(fromIp);
  row.children[2].textContent = deviceChoiceLabel(toIp);
  row.children[3].textContent = port;
  row.children[4].textContent = policyLabel(target);
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
  return true;
}

function commitOpenFirewallRows(form) {
  const open = [...form.querySelectorAll("tr")].filter(
    (row) =>
      row.querySelector("[data-row-cancel]") &&
      !row.hasAttribute("data-draft") &&
      !row.hasAttribute("data-more"),
  );
  for (const row of open) {
    const table = row.closest("table");
    const kind = firewallEditKind(table);
    let ok = true;
    if (kind === "net") ok = commitNetRuleEdit(row, table);
    else if (kind === "global") ok = commitGlobalRuleEdit(row);
    else if (kind === "device") ok = commitDeviceRuleEdit(row);
    else if (kind === "port") ok = commitPortEdit(row);
    if (!ok) return false;
  }
  return true;
}
window.commitOpenFirewallRows = commitOpenFirewallRows;

function commitNetRuleEdit(row, table) {
  const name = row.children[0].querySelector("input")?.value.trim() || "";
  if (!name) {
    showRowToast(t("table.fill_name"));
    return false;
  }
  const wan = isWanRuleTable(table);
  const ported = portColumn(table);
  const portInput = (wan ? row.children[2] : ported ? row.children[3] : row.children[2])?.querySelector("[data-port]");
  if (portInput && !htmlPortOk(portInput)) {
    portInput.classList.add("bad");
    showRowToast(t("validation.ports"));
    return false;
  }
  const targetCell = wan || !ported ? row.children[3] : row.children[4];
  const target = targetCell.querySelector("select")?.value || "REJECT";
  let srcIp = "";
  let destIp = "";
  let destPort = "";
  if (wan) {
    destIp = row.children[1].querySelector("select")?.value.trim() || "";
    destPort = row.children[2].querySelector("[data-port]")?.value.trim() || "";
  } else if (ported) {
    srcIp = row.children[1].querySelector("select")?.value.trim() || "";
    destIp = row.children[2].querySelector("select")?.value.trim() || "";
    destPort = row.children[3].querySelector("[data-port]")?.value.trim() || "";
  } else {
    srcIp = row.children[1].querySelector("select")?.value.trim() || "";
    destIp = row.children[2].querySelector("select")?.value.trim() || "";
    destPort = row.children[2].querySelector("[data-port]")?.value.trim() || "";
  }
  const to = zoneToFields(destIp);
  row.dataset.ruleName = name;
  row.dataset.srcIp = srcIp;
  row.dataset.destIp = to.destIp;
  row.dataset.ruleDest = to.dest;
  row.dataset.destPort = destPort;
  row.dataset.target = target;
  row.children[0].textContent = name;
  if (wan) {
    row.children[1].textContent = zoneToText(to.dest, to.destIp, "");
    row.children[2].textContent = destPort;
    row.children[3].textContent = policyLabel(target);
  } else {
  row.children[1].textContent = srcIp || ZONE_DEVICES;
  row.children[2].textContent = zoneToText(to.dest, to.destIp, ported ? "" : destPort);
  if (ported) {
    row.children[3].textContent = destPort;
    row.children[4].textContent = policyLabel(target);
  } else {
    row.children[3].textContent = policyLabel(target);
  }
  }
  delete row.dataset.editing;
  row.lastElementChild.innerHTML = ruleRowButtons();
  return true;
}

function keepSelect(select, value) {
  if (!select) return;
  const wanted = value || "";
  if (![...select.options].some((option) => option.value === wanted)) {
    const option = document.createElement("option");
    option.value = wanted;
    option.textContent = wanted || t("common.any_network");
    select.append(option);
  }
  select.value = wanted;
}

function storedDupCell(row, index) {
  const formId = row.closest("form")?.id || "";
  if (formId === "global-rules" && index > 0) {
    return [row.dataset.ruleSrc, row.dataset.ruleDest, row.dataset.destPort][index - 1] || "";
  }
  if (formId === "device-rules" && index > 0 && index < 6) {
    return [
      row.dataset.srcIp,
      row.dataset.ruleSrc,
      row.dataset.destIp,
      row.dataset.ruleDest,
      row.dataset.destPort,
    ][index - 1] || "";
  }
  return row.children[index]?.textContent;
}

function checkDup(table, cells, optional) {
  if (!table.dataset.dup) return false;
  const indexes =
    table.dataset.dup === "all"
      ? cells.map((_, index) => index)
      : table.dataset.dup.split(",").map(Number);
  const key = indexes.map((index) => normCell(cells[index], index, optional)).join("\0");
  return [...table.querySelectorAll("tr[data-set]")].some((existing) => {
    const have = indexes
      .map((index) => normCell(storedDupCell(existing, index), index, optional))
      .join("\0");
    return have === key;
  });
}

function domainFromRow(row) {
  const field = row.children[0]?.querySelector("input, select, textarea");
  if (field) return (row.dataset.domain || "").trim();
  return row.children[0].textContent.trim();
}

function collectDomainForm(form, table) {
  form.querySelectorAll("input[name='domains'], input[name='domains_save']").forEach((el) => el.remove());
  const marker = document.createElement("input");
  marker.type = "hidden";
  marker.name = "domains_save";
  marker.value = "1";
  form.append(marker);
  [...table.querySelectorAll("tr[data-set]")].forEach((row) => {
    const name = domainFromRow(row);
    if (!name) return;
    const hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = "domains";
    hidden.value = name;
    form.append(hidden);
  });
}

function packDomains(form) {
  const table = form?.querySelector("table[data-kind='domain']");
  if (table) collectDomainForm(form, table);
}
window.packDomains = packDomains;

document.querySelectorAll("table[data-add], table#ports").forEach((table) => {
  const form = table.closest("form");
  if (table.dataset.kind === "domain" && form) {
    table.querySelectorAll("tr[data-set]").forEach((row) => {
      const cell = row.children[row.children.length - 1];
      if (cell && !cell.querySelector("[data-row-edit]") && !cell.querySelector("form")) {
        cell.innerHTML = rowViewButtons();
      }
    });
    table.addEventListener("click", (event) => {
      const edit = event.target.closest("[data-row-edit]");
      if (edit) {
        const row = edit.closest("tr");
        const text = row.children[0].textContent.trim();
        row.dataset.domain = text;
        row.children[0].innerHTML =
          '<input value="" placeholder="example.com" autocapitalize="off" spellcheck="false" maxlength="253">';
        row.children[0].querySelector("input").value = text;
        row.children[1].innerHTML = rowEditButtons();
        row.children[0].querySelector("input").focus();
        return;
      }
      const save = event.target.closest("[data-row-save]");
      if (save) {
        const row = save.closest("tr");
        const field = row.querySelector("input");
        const problem = domainProblem(field.value);
        field.classList.remove("bad");
        if (problem) {
          field.classList.add("bad");
          showRowToast(problem);
          return;
        }
        const name = normalizeDomain(field.value);
        const duplicate = [...table.querySelectorAll("tr[data-set]")].some((existing) => {
          return (
            existing !== row &&
            normalizeDomain(existing.children[0].textContent) === name
          );
        });
        if (duplicate) {
          field.classList.add("bad");
          showRowToast(table.dataset.dupmsg || t("table.domain_duplicate"));
          return;
        }
        delete row.dataset.domain;
        row.children[0].textContent = name;
        row.children[1].innerHTML = rowViewButtons();
        return;
      }
      const rowCancel = event.target.closest("[data-row-cancel]");
      if (rowCancel) {
        const row = rowCancel.closest("tr");
        row.children[0].textContent = row.dataset.domain || "";
        delete row.dataset.domain;
        row.children[1].innerHTML = rowViewButtons();
        return;
      }
      const remove = event.target.closest("[data-row-del]");
      if (remove) {
        const row = remove.closest("tr");
        if (typeof confirmDelete === "function") {
          confirmDelete(remove, () => row.remove(), row.children[0].textContent.trim() || t("common.this_item"));
        } else {
          row.remove();
        }
        return;
      }
      const add = event.target.closest("[data-row-add]");
      if (!add) return;
      const draft = table.querySelector("[data-draft]");
      const field = draft?.querySelector("input");
      const problem = domainProblem(field?.value || "");
      field?.classList.remove("bad");
      if (problem) {
        field?.classList.add("bad");
        showRowToast(problem);
        return;
      }
      const name = normalizeDomain(field.value);
      const duplicate = [...table.querySelectorAll("tr[data-set]")].some(
        (row) => normalizeDomain(row.children[0].textContent) === name,
      );
      if (duplicate) {
        field.classList.add("bad");
        showRowToast(table.dataset.dupmsg || t("table.domain_duplicate"));
        return;
      }
      const row = document.createElement("tr");
      row.dataset.set = "";
      row.innerHTML = `<td data-h="${t('table.domain')}"></td><td>${rowViewButtons()}</td>`;
      row.children[0].textContent = name;
      draft.before(row);
      table.querySelector("[data-empty]")?.remove();
      field.value = "";
    });
    return;
  }
  if (!table.hasAttribute("data-add") && table.id !== "ports") return;
  table.addEventListener("click", (event) => {
    const rowOp = (selector, op) => {
      const button = event.target.closest(selector);
      if (!button) return false;
      const row = button.closest("tr[data-set]");
      const kind = firewallEditKind(table);
      const fn = {
        net: { begin: beginNetRuleEdit, commit: commitNetRuleEdit, restore: restoreNetRuleRow },
        global: {
          begin: beginGlobalRuleEdit,
          commit: commitGlobalRuleEdit,
          restore: restoreGlobalRuleEdit,
        },
        device: {
          begin: beginDeviceRuleEdit,
          commit: commitDeviceRuleEdit,
          restore: restoreDeviceRuleEdit,
        },
        port: { begin: beginPortEdit, commit: commitPortEdit, restore: restorePortEdit },
      }[kind]?.[op];
      if (!row || !fn) return false;
      fn(row, table);
      return true;
    };
    if (rowOp("[data-row-edit]", "begin") || rowOp("[data-row-save]", "commit") || rowOp("[data-row-cancel]", "restore")) {
      return;
    }
    if (event.target.closest("[data-rule-submit]")) {
      const draft = event.target.closest("tr[data-draft]");
      if (!draft) return;
      const optional = new Set((table.dataset.optional || "").split(",").filter(Boolean).map(Number));
      const cells = draftCells(draft, optional);
      const heads = [...table.querySelectorAll("tr:first-child th")].map((th) => th.textContent.trim());
      draft.querySelectorAll(".bad").forEach((el) => el.classList.remove("bad"));
      const missing = [];
      cells.forEach((value, index) => {
        if (optional.has(index) || String(value).trim()) return;
        const field = draft.children[index]?.querySelector("input, select");
        if (field) field.classList.add("bad");
        missing.push(heads[index] || t("table.this_field"));
      });
      if (missing.length) {
        const label =
          missing.length === 1 ? missing[0] : `${missing.slice(0, -1).join(", ")} and ${missing.at(-1)}`;
        showRowToast(t("table.fill_label", { label }));
        return;
      }
      const badPort = [...draft.querySelectorAll("[data-port]")].filter((input) => !htmlPortOk(input));
      if (badPort.length) {
        badPort.forEach((input) => input.classList.add("bad"));
        showRowToast(t("validation.ports"));
        return;
      }
      const shown = cells.map((value, index) =>
        optional.has(index) && !String(value).trim() ? "any" : value,
      );
      if (table.dataset.rules === "net") showZoneRow(table, shown);
      if (checkDup(table, shown, optional)) {
        showRowToast(table.dataset.dupmsg || t("table.duplicate"));
        return;
      }
      paintRuleRow(table, shown);
      return;
    }
    if (event.target.closest("[data-redirect-submit]")) {
      const row = event.target.closest("tr[data-more]");
      if (!row) return;
      const presetSelect = row.querySelector("[data-redir-preset]");
      const nameInput = row.querySelector("[data-redir-name]");
      const presetValue = presetSelect?.value || "";
      let name = "";
      if (presetValue === "custom") {
        name = nameInput?.value.trim() || "";
      } else if (presetValue) {
        name = presetSelect?.selectedOptions?.[0]?.dataset?.name || "";
      }
      const deviceSelect = row.querySelector("select[data-f='device']");
      const device = deviceSelect?.value.trim() || "";
      const outField = row.querySelector("[data-out]");
      const inField = row.querySelector("[data-in]");
      const tcp = row.querySelector("[data-tcp]");
      const udp = row.querySelector("[data-udp]");
      const proto = protoValue(tcp?.checked, udp?.checked);
      nameInput?.classList.toggle("bad", presetValue === "custom" && !name);
      presetSelect?.classList.toggle("bad", !presetValue || (presetValue === "custom" && !name));
      deviceSelect?.classList.toggle("bad", !device);
      outField?.classList.toggle("bad", !outField.value.trim() || !htmlPortOk(outField));
      inField?.classList.toggle("bad", !inField.value.trim() || !htmlPortOk(inField));
      if (!name) {
        showRowToast(t("table.fill_name"));
        return;
      }
      if (!device) {
        showRowToast(t("common.select_device"));
        return;
      }
      if (!outField.value.trim() || !inField.value.trim() || !htmlPortOk(outField) || !htmlPortOk(inField)) {
        showRowToast(t("validation.ports"));
        return;
      }
      if (!proto) {
        showRowToast(t("table.protocol_required"));
        return;
      }
      const outside = outField.value.trim();
      const deviceLabel = deviceSelect?.selectedOptions[0]?.textContent?.trim() || device;
      const made = document.createElement("tr");
      made.dataset.set = "";
      made.dataset.name = name;
      made.dataset.device = deviceLabel;
      made.dataset.destIp = device.split(" ")[0];
      made.dataset.dest = deviceZone(deviceSelect);
      made.dataset.srcDport = outside;
      made.dataset.destPort = inField.value.trim();
      made.dataset.proto = proto;
      made.innerHTML = `<td></td><td></td><td></td><td></td><td></td><td class="act">${ruleRowButtons()}</td>`;
      made.children[0].textContent = name;
      made.children[1].textContent = deviceLabel;
      made.children[2].textContent = outside;
      made.children[3].textContent = inField.value.trim();
      made.children[4].innerHTML = protoCell(!!tcp?.checked, !!udp?.checked);
      row.before(made);
      if (typeof markMarquees === "function") markMarquees(made);
      if (nameInput) {
        nameInput.value = "";
        nameInput.classList.add("hidden");
        delete nameInput.dataset.edited;
      }
      outField.value = "";
      inField.value = "";
      delete inField.dataset.edited;
      if (tcp) tcp.checked = true;
      if (udp) udp.checked = false;
      if (deviceSelect) deviceSelect.value = "";
      if (presetSelect) {
        presetSelect.selectedIndex = 0;
        presetSelect.classList.remove("bad");
      }
      return;
    }
    const formSubmit = event.target.closest("[data-form-submit]");
    if (formSubmit) {
      const draft = event.target.closest("tr[data-draft]");
      const parentForm = table.closest("form");
      if (!draft || !parentForm) return;
      const optional = new Set((table.dataset.optional || "").split(",").filter(Boolean).map(Number));
      const cells = draftCells(draft, optional);
      const heads = [...table.querySelectorAll("tr:first-child th")].map((th) => th.textContent.trim());
      draft.querySelectorAll(".bad").forEach((el) => el.classList.remove("bad"));
      const missing = [];
      cells.forEach((value, index) => {
        if (optional.has(index) || String(value).trim()) return;
        const field = draft.children[index]?.querySelector("input, select");
        if (field) field.classList.add("bad");
        missing.push(heads[index] || t("table.this_field"));
      });
      if (missing.length) {
        showRowToast(t("table.fill_label", { label: missing[0] }));
        return;
      }
      const badPort = [...draft.querySelectorAll("[data-port]")].filter((input) => !htmlPortOk(input));
      if (badPort.length) {
        badPort.forEach((input) => input.classList.add("bad"));
        showRowToast(t("validation.ports"));
        return;
      }
      if (parentForm.id === "device-rules") {
        const fromIp = String(cells[1] || "").trim();
        const toIp = String(cells[2] || "").trim();
        if (!fromIp && !toIp) {
          showRowToast(t("table.pick_device"));
          return;
        }
      }
      const shown = cells.map((value, index) =>
        optional.has(index) && !String(value).trim() ? "any" : value,
      );
      if (checkDup(table, shown, optional)) {
        showRowToast(table.dataset.dupmsg || t("table.duplicate"));
        return;
      }
      paintRuleRow(table, shown);
      return;
    }
    const remove = event.target.closest(".icon-trash, [data-row-del]");
    if (remove && table.contains(remove) && !remove.type?.includes("submit")) {
      const row = remove.closest("tr");
      if (!row || row.hasAttribute("data-draft") || row.hasAttribute("data-more")) return;
      const detail = row.children[0]?.textContent.trim() || t("common.this_item");
      if (typeof confirmDelete === "function") {
        confirmDelete(remove, () => row.remove(), detail);
      } else {
        row.remove();
      }
    }
  });
});

document.querySelectorAll('table[data-kind="domain"]').forEach((table) => {
  if (typeof markMarquees === "function") markMarquees(table);
});
