function bindVlan(input) {
  if (!input || input.dataset.vlanSync) return;
  input.dataset.vlanSync = "1";
  const form = input.closest("form");
  const badge = form?.querySelector("[data-vlan-badge]");
  const idInput = form?.querySelector("[data-vlan-id]");
  const state = form?.querySelector("[data-vlan-state]");
  const editing = () =>
    Boolean(
      form && (form.classList.contains("editing") || form.hasAttribute("data-net-new")),
    );
  const syncVlan = () => {
    if (state) state.value = input.checked ? "1" : "0";
    form?.querySelectorAll("[data-vlan-id], [data-vlan-tagged] input").forEach((field) => {
      field.disabled = !input.checked || !editing();
    });
    if (badge && idInput) {
      badge.classList.toggle("hidden", !input.checked);
      if (input.checked) badge.textContent = `VLAN ${idInput.value.trim() || ""}`.trim();
    }
    syncPorts();
  };
  input.addEventListener("change", syncVlan);
  if (idInput) {
    idInput.addEventListener("input", syncVlan);
    idInput.addEventListener("change", syncVlan);
  }
  syncVlan();
}

function bindChecks(root) {
  (root || document).querySelectorAll(".checks").forEach((group) => {
    if (group.dataset.checksBound) return;
    group.dataset.checksBound = "1";
    const sync = () => {
      group.querySelectorAll("input").forEach((input) => {
        input.parentElement?.classList.toggle("on", input.checked);
      });
    };
    group.querySelectorAll("input").forEach((input) => input.addEventListener("change", sync));
    sync();
  });
}

function portId(input) {
  const match = (input.parentElement?.textContent || "").match(/eth\d+/i);
  return match ? match[0].toLowerCase() : input.value?.trim().toLowerCase() || "";
}

function chipName(form) {
  const named = form.querySelector("[data-net-name]") || form.querySelector(".card-head h2");
  const raw = [...(named?.childNodes || [])]
    .filter((node) => node.nodeType === 3)
    .map((node) => node.textContent)
    .join(" ")
    .replace(/\s+/g, " ")
    .trim();
  const typed = raw || form.querySelector("[data-net-name-input]")?.value.trim() || "";
  return typed.split("(")[0].trim() || "network";
}

function directPorts(form) {
  // Member/untagged ports only — not the VLAN tagged selector.
  const box = form.querySelector("[data-net-ports] .checks");
  if (!box) return [];
  return [...box.querySelectorAll("input:checked")].map(portId).filter(Boolean);
}

function wanPortIds() {
  const wan = document.querySelector("form.card#wan");
  return wan ? new Set(directPorts(wan)) : new Set();
}

function setChipText(input, text) {
  const label = input.parentElement;
  if (!label) return;
  const link = label.querySelector(".port-link");
  [...label.childNodes].forEach((node) => {
    if (node === input || node === link) return;
    node.remove();
  });
  label.append(document.createTextNode(` ${text}`));
  if (link) label.append(link);
}

function syncPorts() {
  if (syncPorts._busy || !document.body.classList.contains("net")) return;
  syncPorts._busy = true;
  try {
    const forms = [...document.querySelectorAll("form.card")].filter((form) => form.querySelector(".checks"));
    const owner = new Map();
    forms.forEach((form) => {
      directPorts(form).forEach((id) => {
        if (!owner.has(id)) owner.set(id, form);
      });
    });
    const wanPorts = wanPortIds();
    forms.forEach((form) => {
      if (form.id === "wan") return;
      const editing = form.classList.contains("editing");
      form.querySelectorAll(".checks input").forEach((input) => {
        const id = portId(input);
        if (!id) return;
        const held = owner.get(id);
        const mine = held === form;
        const tagged = !!input.closest("[data-vlan-tagged]");
        const onWan = wanPorts.has(id);
        setChipText(
          input,
          onWan ? `${id} · WAN` : mine || !held || tagged ? id : `${id} · ${chipName(held)}`,
        );
        if (editing && input.dataset.keepDisabled !== "1") {
          // WAN's port stays off every other net (member or tagged).
          if (onWan || (held && !mine && !tagged)) {
            input.disabled = true;
            if (input.checked) input.checked = false;
          } else {
            input.disabled = false;
          }
        }
        input.parentElement?.classList.toggle("on", input.checked);
      });
    });
  } finally {
    if (typeof window.relockAllCards === "function") window.relockAllCards();
    syncPorts._busy = false;
  }
}
window.syncPorts = syncPorts;

function networkDefaults() {
  try {
    return JSON.parse(document.getElementById("net-defaults")?.textContent || "{}");
  } catch (err) {
    return {};
  }
}

function blankNet() {
  const form = document.getElementById("net-blank")?.content?.querySelector("form")?.cloneNode(true);
  if (!(form instanceof HTMLFormElement)) return document.createElement("form");
  form.querySelectorAll("[data-mode], [data-vlan], input[name='internet'], input[name='ipv6']").forEach((input) => {
    delete input.dataset.advBound;
    delete input.dataset.vlanSync;
    delete input.dataset.inetBound;
    delete input.dataset.ipv6Bound;
  });
  return form;
}

function exclusiveVlanPorts(form, input) {
  if (!(input instanceof HTMLInputElement) || !input.checked) return;
  const member = input.closest("[data-net-ports]");
  const tagged = input.closest("[data-vlan-tagged]");
  if (!member && !tagged) return;
  const id = portId(input);
  if (!id) return;
  const otherSel = member ? "[data-vlan-tagged]" : "[data-net-ports]";
  form.querySelectorAll(`${otherSel} .checks input`).forEach((peer) => {
    if (portId(peer) === id && peer.checked) {
      peer.checked = false;
      peer.parentElement?.classList.toggle("on", false);
    }
  });
}

function wireNewNetForm(form) {
  if (typeof window.bindFieldRules === "function") window.bindFieldRules(form);
  const picker = form.querySelector("[data-picker]");
  if (picker && typeof window.mountPicker === "function") {
    try {
      window.mountPicker(picker, JSON.parse(picker.getAttribute("data-picker") || "{}"));
    } catch (err) {
      window.mountPicker(picker, networkDefaults());
    }
  }
  bindChecks(form);
  const vlan = form.querySelector("[data-vlan]");
  if (vlan) bindVlan(vlan);
  const table = form.querySelector("table[data-fixed]");
  if (table && picker && typeof window.mountFixed === "function") window.mountFixed(table, picker);
  if (typeof window.mountSeen === "function") window.mountSeen(form);
  if (typeof window.syncFieldReadouts === "function") window.syncFieldReadouts(form);
  const adv = form.querySelector("input[data-mode]");
  if (adv && typeof window.bindAdv === "function") window.bindAdv(adv);
  bindDhcpToggles(form);
  syncPorts();
}

async function submitNewNet(form) {
  const nameInput = form.querySelector("[data-net-name-input]");
  const name = nameInput?.value.trim() || "";
  nameInput?.classList.remove("bad");
  if (!name) {
    nameInput?.classList.add("bad");
    window.toast(t("network.name_required"));
    return;
  }
  if (nameInput.pattern && !new RegExp(`^(?:${nameInput.pattern})$`).test(name)) {
    nameInput.classList.add("bad");
    window.toast(t("network.name_limit"));
    return;
  }
  const taken = [...document.querySelectorAll("body.net form.card")].some((other) => {
    if (other === form) return false;
    const named = other.querySelector("[data-net-name]");
    const text = named
      ? [...named.childNodes]
          .filter((node) => node.nodeType === 3)
          .map((node) => node.textContent)
          .join("")
      : other.id;
    return String(text).trim().toLowerCase() === name.toLowerCase();
  });
  if (taken) {
    nameInput.classList.add("bad");
    window.toast(t("network.name_taken"));
    return;
  }
  form
    .querySelectorAll(
      'input[name="name"], input[name="parent"], input[name="port"], input[name="port_tagged"], input[name="bridge"]',
    )
    .forEach((el) => el.remove());
  const hiddenName = document.createElement("input");
  hiddenName.type = "hidden";
  hiddenName.name = "name";
  hiddenName.value = name;
  form.append(hiddenName);
  const ports = directPorts(form);
  const tagged = [...form.querySelectorAll("[data-vlan-tagged] input:checked")]
    .map(portId)
    .filter(Boolean);
  if (ports.some((port) => tagged.includes(port))) {
    window.toast(t("network.port_tagged_untagged"));
    return;
  }
  const wanPorts = wanPortIds();
  if ([...ports, ...tagged].some((port) => wanPorts.has(port))) {
    window.toast(t("network.wan_port_other"));
    return;
  }
  const vlanOn = form.querySelector("[data-vlan]")?.checked;
  if (vlanOn) {
    const idInput = form.querySelector("[data-vlan-id]");
    idInput?.classList.remove("bad");
    const vidRaw = idInput?.value.trim() || "";
    const vid = Number(vidRaw);
    if (!vidRaw) {
      idInput?.classList.add("bad");
      window.toast(t("network.vlan_required"));
      return;
    }
    if (!Number.isInteger(vid) || vid < 2 || vid > 4094) {
      idInput?.classList.add("bad");
      window.toast(t("network.vlan_range"));
      return;
    }
    const vidTaken = [...document.querySelectorAll("form.card:not([data-net-new]) [data-vlan-badge]")].some(
      (badge) => {
        const match = badge.textContent.match(/\bVLAN\s+(\d+)/);
        return match && Number(match[1]) === vid;
      },
    );
    if (vidTaken) {
      idInput.classList.add("bad");
      window.toast(t("network.vlan_taken"));
      return;
    }
    tagged.forEach((port) => {
      const field = document.createElement("input");
      field.type = "hidden";
      field.name = "port_tagged";
      field.value = port;
      form.append(field);
    });
  } else {
    const bridge = document.createElement("input");
    bridge.type = "hidden";
    bridge.name = "bridge";
    bridge.value = "1";
    form.append(bridge);
  }
  ports.forEach((port) => {
    const field = document.createElement("input");
    field.type = "hidden";
    field.name = "port";
    field.value = port;
    form.append(field);
  });
  if (!form.querySelector("[name=internet]:checked")) {
    const inet = document.createElement("input");
    inet.type = "hidden";
    inet.name = "internet";
    inet.value = "0";
    form.append(inet);
  }
  if (typeof window.discardOpenRows === "function" && !window.discardOpenRows(form)) return;
  await window.submitCardForm(form, {
    waitMessage: form.dataset.waitSave,
    pack: (card) => prepareNetworkPack(card),
  });
}

function applyDhcpToForm(form, served) {
  if (!form) return;
  const on = !!served;
  const toggle = form.querySelector("[data-dhcp-toggle]");
  const hidden = form.querySelector("[data-dhcp-ignore]");
  const namedIgnore = form.querySelector('input[name="ignore"]');
  if (toggle) toggle.checked = on;
  const ignoreVal = on ? "0" : "1";
  if (hidden) hidden.value = ignoreVal;
  if (namedIgnore && namedIgnore.type === "hidden") namedIgnore.value = ignoreVal;
  const dhcpNamed = form.querySelector('input[name="dhcp"]');
  if (dhcpNamed) dhcpNamed.value = on ? "1" : "0";
}
window.applyDhcpToForm = applyDhcpToForm;

function syncDhcpIgnore(form) {
  applyDhcpToForm(form, form.querySelector("[data-dhcp-toggle]")?.checked);
}

function prepareNetworkPack(form) {
  if (typeof window.syncDhcpFromPicker === "function") window.syncDhcpFromPicker(form);
  if (typeof window.packFixedHosts === "function") window.packFixedHosts(form);
  const vlan = form.querySelector("[data-vlan]");
  if (vlan && !vlan.checked) {
    form.querySelectorAll("[data-vlan-on] input, [data-vlan-on] select, [data-vlan-on] textarea").forEach((el) => {
      el.disabled = true;
    });
  }
}

function syncDhcpFromPicker(form) {
  const toggle = form?.querySelector("[data-dhcp-toggle]");
  const pickerDhcp = form?.querySelector('[data-picker] [data-k="dhcp"]');
  if (pickerDhcp && toggle) {
    applyDhcpToForm(form, toggle.checked);
    if (pickerDhcp.checked !== toggle.checked) pickerDhcp.checked = toggle.checked;
    return;
  }
  if (pickerDhcp) {
    applyDhcpToForm(form, pickerDhcp.checked);
    return;
  }
  syncDhcpIgnore(form);
}
window.syncDhcpFromPicker = syncDhcpFromPicker;

function bindDhcpToggles(root = document) {
  root.querySelectorAll("form.card").forEach((form) => {
    const toggle = form.querySelector("[data-dhcp-toggle]");
    if (!toggle || toggle.dataset.dhcpBound) return;
    toggle.dataset.dhcpBound = "1";
    toggle.addEventListener("change", () => {
      applyDhcpToForm(form, toggle.checked);
      const pickerDhcp = form.querySelector('[data-picker] [data-k="dhcp"]');
      if (pickerDhcp && pickerDhcp.checked !== toggle.checked) {
        pickerDhcp.checked = toggle.checked;
        pickerDhcp.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    form.addEventListener("submit", () => syncDhcpFromPicker(form));
    syncDhcpIgnore(form);
  });
}

function initNetPage() {
  if (!document.body.classList.contains("net")) return;
  bindDhcpToggles();
  bindChecks(document);
  document.querySelectorAll("input[data-vlan]").forEach((input) => bindVlan(input));
  document.addEventListener(
    "change",
    (event) => {
      const input = event.target;
      if (!(input instanceof Element) || syncPorts._busy) return;
      if (!input.matches("input[data-vlan], .checks input")) return;
      const form = input.closest("form.card");
      if (form && input.matches(".checks input")) exclusiveVlanPorts(form, input);
      syncPorts();
    },
    true,
  );
  const showAdd = document.querySelector("#show-add");
  if (showAdd) {
    showAdd.addEventListener("click", () => {
      if (document.querySelector("form.card[data-net-new]")) {
        window.toast(t("network.open_first"));
        return;
      }
      const box = showAdd.closest(".add-box");
      const form = blankNet();
      box?.before(form);
      wireNewNetForm(form);
      form.querySelector("[data-net-save]")?.addEventListener("click", () => submitNewNet(form));
      form.querySelector("[data-net-cancel]")?.addEventListener("click", () => {
        if (typeof window.lockActionButtons === "function") window.lockActionButtons(form);
        form.remove();
        document.querySelectorAll("[data-picker]").forEach((node) => node._redraw?.(false));
        syncPorts();
      });
    });
  }
  syncPorts();
  guardLanSave();
}

function guardLanSave() {
  const lan = document.querySelector("form.card#lan");
  if (!lan) return;
  const save = lan.querySelector(".net-actions [data-net-save], .net-actions button[type='submit']");
  if (!save) return;
  const update = () => {
    if (lan.dataset.submitting === "1") return;
    if (!lan.classList.contains("editing")) {
      save.disabled = false;
      return;
    }
    save.disabled = directPorts(lan).length === 0;
  };
  lan.addEventListener("change", update);
  document.querySelectorAll("form.card [data-net-edit], form.card [data-net-cancel]").forEach((button) => {
    button.addEventListener("click", () => window.setTimeout(update, 0));
  });
  update();
}

window.submitNewNet = submitNewNet;

initNetPage();

function captureNetworkCard(form) {
  const picker = form.querySelector("[data-picker]");
  const table = form.querySelector("table[data-fixed]");
  return {
    fields: window.captureCardFields(form),
    picker: picker?._state ? { ...picker._state } : null,
    hosts: [...(table?.querySelectorAll("tr[data-set]") || [])].map((row) => ({
      name: row.dataset.name || row.children[0]?.textContent.trim() || "",
      mac: row.dataset.mac || row.children[1]?.textContent.trim() || "",
      ip: row.dataset.ip || row.children[2]?.textContent.trim() || "",
    })),
  };
}

function renderNetworkCard(form, state) {
  window.renderCardFields(form, state.fields);
  const picker = form.querySelector("[data-picker]");
  if (picker?._state && state.picker) {
    Object.assign(picker._state, state.picker);
    const dhcp = picker.querySelector('[data-k="dhcp"]');
    if (dhcp && "dhcp" in state.picker) dhcp.checked = !!state.picker.dhcp;
    picker._redraw?.(false);
  }
  picker?.querySelectorAll(".bad").forEach((field) => field.classList.remove("bad"));
  const table = form.querySelector("table[data-fixed]");
  const draft = table?.querySelector("tr[data-draft]");
  if (table && draft) {
    draft.querySelectorAll("input, select, textarea").forEach((field) => {
      field.value = "";
      field.classList.remove("bad");
    });
    table.querySelectorAll("tr[data-set]").forEach((row) => row.remove());
    state.hosts.forEach((host) => {
      const row = document.createElement("tr");
      row.dataset.set = "";
      row.dataset.name = host.name;
      row.dataset.mac = host.mac.trim().toLowerCase();
      row.dataset.ip = host.ip;
      row.innerHTML = "<td></td><td></td><td></td><td></td>";
      row.children[0].textContent = host.name;
      row.children[1].textContent = host.mac.trim().toUpperCase();
      row.children[2].textContent = host.ip;
      row.children[3].innerHTML = rowViewButtons();
      draft.before(row);
      if (typeof markMarquees === "function") markMarquees(row);
    });
    if (typeof labelHeads === "function") labelHeads(table);
    picker?.dispatchEvent(new CustomEvent("ezui-net", { detail: { hosts: picker._hosts || [] } }));
    if (typeof window.applySeenFilters === "function") window.applySeenFilters(false);
  }
  if (typeof window.syncPorts === "function") window.syncPorts();
}

document.querySelectorAll("body.net form.card[id]").forEach((form) => {
  if (form.hasAttribute("data-net-new")) return;
  window.bindEditableCard(form, {
    capture: captureNetworkCard,
    render: renderNetworkCard,
    prepare: (card) => window.commitOpenFixedHosts?.(card) ?? true,
    pack: (card) => prepareNetworkPack(card),
    afterCancel: (card) => {
      if (card.querySelector("table[data-fixed]")) window.packFixedHosts?.(card);
      if (typeof window.syncPorts === "function") window.syncPorts();
    },
  });
});
