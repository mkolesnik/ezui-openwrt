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

function syncPolicyValue(box) {
  const value = box.closest(".toggle")?.querySelector("[data-policy-value]");
  if (value) value.value = box.checked ? "ACCEPT" : "REJECT";
  return value;
}

function submitZoneAction(form, fields) {
  if (!form || typeof window.submitAction !== "function") return null;
  if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
    window.toast(t("common.saving_changes"));
    return null;
  }
  return window.submitAction(form, form.getAttribute("action"), fields, {
    waitMessage: form.dataset.waitSave || t("firewall.saving_settings"),
    refresh: true,
    syncCards: true,
    onFailure: window.actionFailureRefresh?.(form),
  });
}

function initFirewallForm(form) {
  if (!form || form.dataset.firewallBound === "1") return;
  form.dataset.firewallBound = "1";
  form.querySelectorAll("[data-policy-toggle]").forEach((box) => {
    const value = syncPolicyValue(box);
    if (value) value.value = box.checked ? "ACCEPT" : "REJECT";
  });
  form.addEventListener("submit", (event) => event.preventDefault());
  form.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement)) return;
    if (target.matches("[data-policy-toggle]")) {
      if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
        target.checked = !target.checked;
        window.toast(t("common.saving_changes"));
        return;
      }
      const value = syncPolicyValue(target);
      const field = value?.name || (target.closest(".toggle")?.querySelector("[name='output']") ? "output" : "input");
      void submitZoneAction(form, {
        action: "policy",
        field,
        value: target.checked ? "ACCEPT" : "REJECT",
      });
      return;
    }
    if (target.matches('input[name="masq"]')) {
      if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
        target.checked = !target.checked;
        window.toast(t("common.saving_changes"));
        return;
      }
      void submitZoneAction(form, { action: "masq", value: target.checked ? "1" : "0" });
      return;
    }
    if (target.matches('input[name="reach"]')) {
      if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
        target.checked = !target.checked;
        window.toast(t("common.saving_changes"));
        return;
      }
      void submitZoneAction(form, {
        action: "reach",
        dest: target.value,
        value: target.checked ? "1" : "0",
      });
    }
  });
}

document.querySelectorAll("form.card.immediate").forEach(initFirewallForm);
fillRuleDevices();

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

function bindForwardPreset(select) {
  sortForwardPresets(select);
  if (select.dataset.presetBound === "1") return;
  select.dataset.presetBound = "1";
  select.addEventListener("change", () => applyForwardPreset(select));
}

document.querySelectorAll("[data-redir-preset]").forEach(bindForwardPreset);

function initRefreshedFirewallForm(form) {
  if (!form || !form.matches("form.card.immediate")) return;
  initFirewallForm(form);
  form.querySelectorAll("[data-redir-preset]").forEach(bindForwardPreset);
  if (typeof window.bindFieldRules === "function") window.bindFieldRules(form);
  if (typeof window.labelHeads === "function") {
    form.querySelectorAll("table.fixed").forEach((table) => window.labelHeads(table));
  }
  fillRuleDevices();
}
document.addEventListener("ezui:card-refreshed", (event) => {
  initRefreshedFirewallForm(event.detail?.form);
});

window.sortForwardPresets = sortForwardPresets;
