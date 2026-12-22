function pinnedZones() {
  const node = document.getElementById("firewall-pinned");
  if (!node) return {};
  try {
    return JSON.parse(node.textContent || "{}");
  } catch {
    return {};
  }
}

function escAttr(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/>/g, "&gt;")
    .replace(/</g, "&lt;");
}

function fillRuleDevices() {
  const data = pinnedZones();
  document.querySelectorAll("select[data-ip]").forEach((select) => {
    const zoneRule = select.closest("table[data-rules='net']");
    const zoneTo = (select.dataset.role === "to" || select.dataset.all === "1") && zoneRule;
    const list = select.dataset.net
      ? data[select.dataset.net] || []
      : select.dataset.all === "1"
        ? data["*"] || []
        : [];
    const current = "keep" in select.dataset ? select.dataset.keep || "" : select.value || "";
    delete select.dataset.keep;
    const deviceCard = Boolean(select.closest("form#device-rules"));
    if (deviceCard) {
      const picked = [];
      Object.entries(data).forEach(([zone, labels]) => {
        if (zone === "*") return;
        (labels || []).forEach((item) => {
          const ip = String(item).split(" ")[0];
          const on = ip === current ? " selected" : "";
          picked.push(
            `<option value="${escAttr(ip)}" data-zone="${escAttr(zone)}"${on}>${escAttr(item)}</option>`,
          );
        });
      });
      const extra =
        current && !picked.some((html) => html.includes(`value="${escAttr(current)}"`))
          ? `<option value="${escAttr(current)}" data-zone="" selected>${escAttr(current)}</option>`
          : "";
      select.innerHTML = `<option value="">${escAttr(t("common.any_device"))}</option>${extra}${picked.join("")}`;
      return;
    }
    const blank = zoneTo
      ? `<option value="">${escAttr(t("common.this_router"))}</option><option value="*"${current === "*" ? " selected" : ""}>${escAttr(t("common.any_device"))}</option>`
      : zoneRule
        ? `<option value="">${escAttr(t("common.any_device"))}</option>`
        : `<option value="">${escAttr(t("common.any_device"))}</option>`;
    const ips = list.map((item) => String(item).split(" ")[0]);
    const extra =
      current && current !== "*" && !ips.includes(current)
        ? `<option value="${escAttr(current)}" selected>${escAttr(current)}</option>`
        : "";
    select.innerHTML = `${blank}${extra}${list
      .map((item) => {
        const ip = String(item).split(" ")[0];
        const on = ip === current ? " selected" : "";
        return `<option value="${escAttr(ip)}"${on}>${escAttr(item)}</option>`;
      })
      .join("")}`;
  });
}

function zoneForIp(ip) {
  const data = pinnedZones();
  for (const [zone, labels] of Object.entries(data)) {
    if (zone === "*") continue;
    if ((labels || []).some((item) => String(item).split(" ")[0] === ip)) return zone;
  }
  return "";
}
window.zoneForIp = zoneForIp;

fillRuleDevices();
function bindFirewallEditHints() {
  document.querySelectorAll("form.card[action*='/firewall/zones/']").forEach((form) => {
    if (form.dataset.fwHintBound) return;
    form.dataset.fwHintBound = "1";
    form.querySelectorAll("table[data-add]").forEach((table) => {
      table.addEventListener("click", (event) => {
        if (form.classList.contains("editing")) return;
        if (!event.target.closest("tr[data-draft], tr[data-more], [data-rule-submit], [data-form-submit]")) return;
        if (typeof window.toast === "function") window.toast(t("firewall.tap_edit"));
      });
    });
  });
}
bindFirewallEditHints();


function captureFirewallRows(table) {
  return [...table.querySelectorAll("tr[data-set]")].map((row) => {
    const record = { dataset: { ...row.dataset } };
    if (table.id === "ports") {
      const tcp = row.children[4]?.querySelector("[data-tcp]");
      const udp = row.children[4]?.querySelector("[data-udp]");
      record.proto =
        tcp || udp ? protoValue(!!tcp?.checked, !!udp?.checked) : row.dataset.proto || "";
    }
    return record;
  });
}

function captureFirewallCard(form) {
  return {
    fields: window.captureCardFields(form),
    tables: [...form.querySelectorAll("table[data-add]")].map((table, index) => ({
      index,
      rows: captureFirewallRows(table),
    })),
  };
}

function makeFirewallRow(table, record) {
  const row = document.createElement("tr");
  row.dataset.set = "";
  Object.entries(record.dataset).forEach(([key, value]) => {
    if (key !== "set") row.dataset[key] = value;
  });
  const kind = firewallEditKind(table);
  const wan = kind === "net" && isWanRuleTable(table);
  const cells = wan ? 5 : 6;
  row.innerHTML = `${"<td></td>".repeat(cells - 1)}<td class="act"></td>`;
  row.lastElementChild.innerHTML = rowViewButtons();
  if (kind === "net") {
    row.children[0].textContent = record.dataset.ruleName || "";
    if (wan) {
      row.children[1].textContent = zoneToText(
        record.dataset.ruleDest,
        record.dataset.destIp,
        "",
      );
      row.children[2].textContent = record.dataset.destPort || "";
      row.children[3].textContent = policyLabel(record.dataset.target || "");
    } else {
      row.children[1].textContent = record.dataset.srcIp || ZONE_DEVICES;
      row.children[2].textContent = zoneToText(
        record.dataset.ruleDest,
        record.dataset.destIp,
        portColumn(table) ? "" : record.dataset.destPort,
      );
      if (portColumn(table)) {
        row.children[3].textContent = record.dataset.destPort || "";
        row.children[4].textContent = policyLabel(record.dataset.target || "");
      } else {
        row.children[3].textContent = policyLabel(record.dataset.target || "");
      }
    }
  } else if (kind === "global") {
    row.children[0].textContent = record.dataset.ruleName || "";
    row.children[1].textContent = networkOptionLabel(table, 1, record.dataset.ruleSrc || "*");
    row.children[2].textContent = networkOptionLabel(table, 2, record.dataset.ruleDest || "*");
    row.children[3].textContent = record.dataset.destPort || "";
    row.children[4].textContent = policyLabel(record.dataset.target || "");
  } else if (kind === "device") {
    row.children[0].textContent = record.dataset.ruleName || "";
    row.children[1].textContent = record.dataset.srcIp || record.dataset.srcMac || ZONE_DEVICES;
    row.children[2].textContent = record.dataset.destIp || ZONE_DEVICES;
    row.children[3].textContent = record.dataset.destPort || "";
    row.children[4].textContent = policyLabel(record.dataset.target || "");
  } else if (kind === "port") {
    const bits = protoBits(record.proto || record.dataset.proto || "");
    row.children[0].textContent = record.dataset.name || "";
    row.children[1].textContent = record.dataset.device || record.dataset.destIp || "";
    row.children[2].textContent = record.dataset.srcDport || "";
    row.children[3].textContent = record.dataset.destPort || "";
    row.children[4].innerHTML = protoCell(bits.tcp, bits.udp);
  }
  if (typeof markMarquees === "function") markMarquees(row);
  return row;
}

function resetFirewallDraft(table) {
  table.querySelectorAll("tr[data-draft], tr[data-more]").forEach((draft) => {
    draft.querySelectorAll("input").forEach((field) => {
      field.value = "";
      field.classList.remove("bad");
      delete field.dataset.edited;
    });
    draft.querySelectorAll("select").forEach((select) => {
      const reject = [...select.options].find((option) => option.value === "REJECT");
      select.selectedIndex = reject ? reject.index : 0;
      select.classList.remove("bad");
      delete select.dataset.keep;
    });
    draft.querySelectorAll(".bad").forEach((field) => field.classList.remove("bad"));
  });
  if (table.id === "ports") {
    const draft = table.querySelector("tr[data-more]");
    const tcp = draft?.querySelector("[data-tcp]");
    const udp = draft?.querySelector("[data-udp]");
    if (tcp) tcp.checked = true;
    if (udp) udp.checked = false;
    const preset = draft?.querySelector("[data-redir-preset]");
    if (preset) preset.selectedIndex = 0;
    const nameInput = draft?.querySelector("[data-redir-name]");
    if (nameInput) {
      nameInput.value = "";
      nameInput.classList.add("hidden");
      nameInput.classList.remove("bad");
      delete nameInput.dataset.edited;
    }
  }
}

function renderFirewallCard(form, state) {
  window.renderCardFields(form, state.fields);
  const tables = [...form.querySelectorAll("table[data-add]")];
  state.tables.forEach(({ index, rows }) => {
    const table = tables[index];
    if (!table) return;
    const draft = table.querySelector("tr[data-draft], tr[data-more]");
    table.querySelectorAll("tr[data-set]").forEach((row) => row.remove());
    rows.forEach((record) => draft?.before(makeFirewallRow(table, record)));
    resetFirewallDraft(table);
    if (typeof labelHeads === "function") labelHeads(table);
    if (typeof markMarquees === "function") markMarquees(table);
  });
  if (typeof fillRuleDevices === "function") fillRuleDevices();
}

document.querySelectorAll("form.card").forEach((form) => {
  if (!form.querySelector("[data-net-edit], [data-set-edit]")) return;
  window.bindEditableCard(form, {
    capture: captureFirewallCard,
    render: renderFirewallCard,
    prepare: (card) => window.commitOpenFirewallRows?.(card) ?? true,
    pack: (card) => window.packFirewallCard?.(card),
    afterCancel: (card) => window.packFirewallCard?.(card),
  });
});

function applyForwardPreset(select) {
  const row = select.closest("tr[data-more]");
  if (!row) return;
  select.classList.remove("bad");
  const option = select.selectedOptions[0];
  const value = option?.value || "";
  const nameInput = row.querySelector("[data-redir-name]");
  const outside = row.querySelector("[data-out]");
  const inside = row.querySelector("[data-in]");
  const tcp = row.querySelector("[data-tcp]");
  const udp = row.querySelector("[data-udp]");
  for (const field of [nameInput, outside, inside]) {
    if (!field) continue;
    field.classList.remove("bad");
    delete field.dataset.edited;
  }
  if (!value) {
    if (nameInput) {
      nameInput.value = "";
      nameInput.classList.add("hidden");
    }
    return;
  }
  if (value === "custom") {
    if (nameInput) {
      nameInput.value = "";
      nameInput.classList.remove("hidden");
      nameInput.focus();
    }
    return;
  }
  const port = option.dataset.port || "";
  const proto = new Set((option.dataset.proto || "tcp").split(/\s+/).filter(Boolean));
  row.querySelector("select[data-f='device']")?.classList.remove("bad");
  if (nameInput) {
    nameInput.value = "";
    nameInput.classList.add("hidden");
  }
  if (outside) outside.value = port;
  if (inside) inside.value = port;
  if (tcp) tcp.checked = proto.has("tcp");
  if (udp) udp.checked = proto.has("udp");
}

function sortForwardPresets(select) {
  const options = [...select.options];
  const placeholder = options.find((option) => option.value === "");
  const custom = options.find((option) => option.value === "custom");
  const presets = options.filter((option) => option.value && option.value !== "custom");
  presets.sort((a, b) =>
    a.textContent.trim().localeCompare(b.textContent.trim(), document.documentElement.lang || "en", {
      sensitivity: "base",
    }),
  );
  const ordered = [placeholder, ...presets, custom].filter(Boolean);
  select.replaceChildren(...ordered);
}

document.querySelectorAll("[data-redir-preset]").forEach((select) => {
  sortForwardPresets(select);
  select.addEventListener("change", () => applyForwardPreset(select));
});

window.sortForwardPresets = sortForwardPresets;
