function bindVlan(input) {
  if (!input || input.dataset.vlanSync) return;
  input.dataset.vlanSync = "1";
  const form = input.closest("form");
  const badge = form?.querySelector("[data-vlan-badge]");
  const idInput = form?.querySelector("[data-vlan-id]");
  const syncVlan = () => {
    const card = form?.querySelector("[data-vlan-on]");
    if (card) window.setShown(card, input.checked, input.dataset.vlanShown === "1");
    input.dataset.vlanShown = "1";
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

function taggedPorts(root) {
  return [...root.querySelectorAll("[data-vlan-tagged] input:checked")]
    .map((input) => input.value)
    .filter(Boolean);
}

function vlanIdValue(idInput) {
  idInput?.classList.remove("bad");
  const raw = idInput?.value.trim() || "";
  const value = Number(raw);
  if (!raw) {
    idInput?.classList.add("bad");
    window.toast(t("network.vlan_required"));
    return null;
  }
  if (!Number.isInteger(value) || value < 2 || value > 4094) {
    idInput?.classList.add("bad");
    window.toast(t("network.vlan_range"));
    return null;
  }
  return value;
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
      const draft = form.classList.contains("draft-card");
      form.querySelectorAll(".checks input").forEach((input) => {
        const id = portId(input);
        if (!id) return;
        const held = owner.get(id);
        const mine = held === form;
        const tagged = !!input.closest("[data-vlan-tagged]");
        const onWan = wanPorts.has(id);
        const field = input.closest("[data-edit-field]");
        const editing = draft || !field || field.classList.contains("editing");
        setChipText(
          input,
          onWan ? `${id} · WAN` : mine || !held || tagged ? id : `${id} · ${chipName(held)}`,
        );
        if (editing) {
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
    syncPorts._busy = false;
  }
}

function blankNet() {
  const form = document.getElementById("net-blank")?.content?.querySelector("form")?.cloneNode(true);
  return form instanceof HTMLFormElement ? form : document.createElement("form");
}

function exclusiveVlanPorts(form, input) {
  if (!form?.classList.contains("draft-card")) return;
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
  bindFieldRules(form);
  const picker = form.querySelector("[data-picker]");
  if (picker) {
    mountPicker(picker, JSON.parse(picker.getAttribute("data-picker") || "{}"));
  }
  bindChecks(form);
  const vlan = form.querySelector("[data-vlan]");
  if (vlan) bindVlan(vlan);
  const table = form.querySelector("table[data-fixed]");
  if (table && picker) mountFixed(table, picker);
  if (table) labelHeads(table);
  syncFieldReadouts(form);
  const adv = form.querySelector("input[data-mode]");
  if (adv) bindAdv(adv);
  bindDhcpToggle(form);
  syncPorts();
}

function draftHostRows(form) {
  const table = form.querySelector("table[data-fixed]");
  if (!table) return [];
  return [...table.querySelectorAll("tr[data-set]:not(.row-leaving):not(.row-pending)")]
    .map((row) => ({
      name: (row.dataset.name || row.children[0]?.textContent || "").trim(),
      mac: (row.dataset.mac || row.children[1]?.textContent || "").trim(),
      ip: (row.dataset.ip || row.children[2]?.textContent || "").trim(),
    }))
    .filter((row) => row.mac && row.ip);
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
  if (networkNameTaken(form, name)) {
    nameInput.classList.add("bad");
    window.toast(t("network.name_taken"));
    return;
  }
  const ports = directPorts(form);
  const tagged = taggedPorts(form);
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
  let vid = "";
  if (vlanOn) {
    const idInput = form.querySelector("[data-vlan-id]");
    const value = vlanIdValue(idInput);
    if (value === null) return;
    const vidTaken = [...document.querySelectorAll('form.card:not([data-draft-card]) [data-vlan-badge]')].some(
      (badge) => {
        const match = badge.textContent.match(/\bVLAN\s+(\d+)/);
        return match && Number(match[1]) === value;
      },
    );
    if (vidTaken) {
      idInput?.classList.add("bad");
      window.toast(t("network.vlan_taken"));
      return;
    }
    vid = String(value);
  }
  if (!discardOpenRows(form)) return;
  const fields = {
    name,
    ipaddr: form.querySelector('input[name="ipaddr"]')?.value.trim() || "",
    prefix: form.querySelector('input[name="prefix"]')?.value.trim() || "",
    start: form.querySelector('input[name="start"]')?.value.trim() || "100",
    limit: form.querySelector('input[name="limit"]')?.value.trim() || "150",
    leasetime: form.querySelector('input[name="leasetime"], select[name="leasetime"]')?.value || "12h",
    ignore: form.querySelector("[data-dhcp-toggle]")?.checked ? "0" : "1",
    internet: form.querySelector('input[name="internet"]')?.checked ? "1" : "0",
    ipv6: form.querySelector('input[name="ipv6"]')?.checked ? "1" : "0",
    vlan_on: vlanOn ? "1" : "0",
    ...(vlanOn ? { vid } : {}),
    port: ports,
    port_tagged: vlanOn ? tagged : [],
    hosts_json: JSON.stringify(draftHostRows(form)),
  };
  await window.submitAction(form, "/network/add", fields, {
    waitMessage: form.dataset.waitSave,
  });
}

function syncDhcpCard(form, animate) {
  const toggle = form?.querySelector("[data-dhcp-toggle]");
  const card = form?.querySelector("[data-dhcp-fields]");
  if (!toggle || !card) return;
  window.setShown(card, toggle.checked, animate);
}

function bindDhcpToggle(form) {
  const toggle = form.querySelector("[data-dhcp-toggle]");
  if (!toggle || toggle.dataset.dhcpBound) return;
  toggle.dataset.dhcpBound = "1";
  toggle.addEventListener("change", () => {
    syncDhcpCard(form, true);
  });
  const animate = toggle.dataset.dhcpShown === "1";
  syncDhcpCard(form, animate);
  toggle.dataset.dhcpShown = "1";
}

function fieldPicker(form) {
  return form.querySelector("[data-picker]");
}

function snapshotPickerState(form) {
  const picker = fieldPicker(form);
  return picker?._state ? JSON.parse(JSON.stringify(picker._state)) : null;
}

function restorePickerState(form, snapshot) {
  const picker = fieldPicker(form);
  if (!picker || !snapshot) return;
  const clone = JSON.parse(JSON.stringify(snapshot));
  if (picker._state) {
    Object.keys(picker._state).forEach((key) => {
      if (!(key in clone)) delete picker._state[key];
    });
    Object.assign(picker._state, clone);
  } else {
    picker._state = clone;
  }
  picker._redraw?.(false);
  picker.dispatchEvent(
    new CustomEvent("ezui-net", { detail: { hosts: picker._hosts || [] } }),
  );
}

function lockInactiveNetworkFields(form) {
  form.querySelectorAll("[data-edit-field]").forEach((field) => {
    if (field.classList.contains("editing")) return;
    field.querySelectorAll("input, select, textarea").forEach((el) => {
      if (el.type === "hidden") return;
      el.disabled = true;
    });
  });
}

function setNetworkFieldEditing(form, field, editing) {
  field.querySelectorAll("input, select, textarea").forEach((el) => {
    if (el.type === "hidden") return;
    el.disabled = !editing;
  });
  if (editing) {
    if (field.dataset.editField === "ports" || field.dataset.editField === "vlan") syncPorts();
    return;
  }
  lockInactiveNetworkFields(form);
  syncNetworkAddressReadout(form);
  if (field.dataset.editField === "dhcp") {
    syncDhcpCard(form, false);
  }
}

function networkNameTaken(form, name) {
  const wanted = name.trim().toLowerCase();
  return [...document.querySelectorAll("body.net form.card")].some((other) => {
    if (other === form) return false;
    const named = other.querySelector("[data-net-name]");
    const text = named
      ? [...named.childNodes]
          .filter((node) => node.nodeType === 3)
          .map((node) => node.textContent)
          .join("")
      : other.id;
    return String(text).trim().toLowerCase() === wanted || other.id.toLowerCase() === wanted;
  });
}

function applyNetworkRename(form, oldName, newName) {
  if (!newName || newName === oldName) return;
  form.id = newName;
  form.action = `/network/${newName}/action`;
  const title = form.querySelector("[data-net-name]");
  if (title) title.textContent = newName;
  const input = form.querySelector("[data-net-name-input]");
  if (input) input.value = newName;
  const del = form.querySelector("[data-confirm-del]");
  if (del) del.dataset.deleteAction = `/network/${newName}/delete`;
  if (window.location.hash === `#${oldName}`) {
    history.replaceState(null, "", `#${newName}`);
  }
  syncPorts();
}

function syncNetworkAddressReadout(form) {
  const field = form?.querySelector('[data-edit-field="network"]');
  if (!field || field.querySelector("[data-picker]")) return;
  const ip = field.querySelector('input[name="ipaddr"]');
  const prefix = field.querySelector('input[name="prefix"]');
  const readout = field.querySelector(".addr > .readout");
  if (ip && prefix && readout) readout.textContent = `${ip.value}/${prefix.value}`;
}

function afterNetworkFieldSave(form, field, kind) {
  syncNetworkAddressReadout(form);
  syncFieldReadouts(form);
  if (kind === "vlan" && !field.querySelector("input[data-vlan]")?.checked) {
    const vid = field.querySelector("[data-vlan-id]");
    if (vid) vid.value = "";
    const readout = vid?.closest("label")?.querySelector(".readout");
    if (readout) readout.textContent = "";
    field.querySelectorAll("[data-vlan-tagged] input[type='checkbox']").forEach((input) => {
      input.checked = false;
      input.parentElement?.classList.toggle("on", false);
    });
  }
  if (kind === "dhcp") syncDhcpCard(form, false);
  syncPorts();
}

function fieldSavePlan(form, field, kind) {
  const endpoint = form.getAttribute("action");
  if (form.id === "wan") {
    if (kind === "wan-port") {
      const chosen = field.querySelector('input[name="wan-port"]:checked')?.value || "";
      if (!chosen) {
        window.toast(t("network.port_required"));
        return null;
      }
      return { endpoint, fields: { action: "port", value: chosen } };
    }
    if (kind === "wan-dhcp") {
      const proto = form.querySelector("#wan-proto")?.checked ? "dhcp" : "static";
      return {
        endpoint,
        fields: {
          action: "connection",
          proto,
          ipaddr: field.querySelector('input[name="ipaddr"]')?.value.trim() || "",
          prefix: field.querySelector('select[name="prefix"]')?.value || "24",
          gateway: field.querySelector('input[name="gateway"]')?.value.trim() || "",
          dns: field.querySelector('input[name="dns"]')?.value.trim() || "",
          dns2: field.querySelector('input[name="dns2"]')?.value.trim() || "",
        },
      };
    }
    return null;
  }
  if (kind === "name") {
    const input = field.querySelector("[data-net-name-input]");
    const name = input?.value.trim() || "";
    input?.classList.remove("bad");
    if (!name) {
      input?.classList.add("bad");
      window.toast(t("network.name_required"));
      return null;
    }
    if (input?.pattern && !new RegExp(`^(?:${input.pattern})$`).test(name)) {
      input.classList.add("bad");
      window.toast(t("network.name_limit"));
      return null;
    }
    if (name.toLowerCase() !== form.id.toLowerCase() && networkNameTaken(form, name)) {
      input?.classList.add("bad");
      window.toast(t("network.name_taken"));
      return null;
    }
    if (input) input.value = name;
    const oldName = form.id;
    return {
      endpoint,
      fields: { action: "name", name },
      afterSuccess: () => applyNetworkRename(form, oldName, name),
    };
  }
  if (kind === "ports") {
    const ports = [...field.querySelectorAll('input[name="port"]:checked')]
      .map((input) => input.value)
      .filter(Boolean);
    return { endpoint, fields: { action: "ports", port: ports } };
  }
  if (kind === "network") {
    return {
      endpoint,
      fields: {
        action: "network",
        ipaddr: form.querySelector('input[name="ipaddr"]')?.value.trim() || "",
        prefix: form.querySelector('input[name="prefix"]')?.value.trim() || "",
      },
    };
  }
  if (kind === "dhcp") {
    return {
      endpoint,
      fields: {
        action: "dhcp",
        start: form.querySelector('input[name="start"]')?.value.trim() || "",
        limit: form.querySelector('input[name="limit"]')?.value.trim() || "",
        leasetime: form.querySelector('input[name="leasetime"], select[name="leasetime"]')?.value || "",
        ignore: form.querySelector("[data-dhcp-toggle]")?.checked ? "0" : "1",
        ipv6: form.querySelector('input[name="ipv6"]')?.checked ? "1" : "0",
      },
    };
  }
  if (kind === "vlan") {
    const on = field.querySelector("input[data-vlan]")?.checked;
    const idInput = field.querySelector("input[name='vid']");
    idInput?.classList.remove("bad");
    const value = on ? vlanIdValue(idInput) : null;
    if (on && value === null) return null;
    const tagged = taggedPorts(field);
    return {
      endpoint,
      fields: {
        action: "vlan",
        vlan_on: on ? "1" : "0",
        ...(on ? { vid: String(value) } : {}),
        port_tagged: on ? tagged : [],
      },
    };
  }
  return null;
}

function networkFieldEditOptions(form, field, kind) {
  let beforeSave = () => true;
  const options = {
    beforeEnter: () => {
      if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
        window.toast(t("common.saving_changes"));
        return false;
      }
      return true;
    },
    onEditingChange: (editing) => setNetworkFieldEditing(form, field, editing),
  };
  if (kind === "name") {
    options.capture = () => field.querySelector("[data-net-name-input]")?.value || "";
    options.restore = (value) => {
      const input = field.querySelector("[data-net-name-input]");
      if (input && typeof value === "string") {
        input.value = value;
        input.classList.remove("bad");
      }
    };
  } else if (kind === "network" || kind === "dhcp" || kind === "wan-dhcp") {
    options.capture = () => ({
      picker: snapshotPickerState(form),
      controls: captureFieldEdit(field),
    });
    options.restore = (snapshot) => {
      if (!snapshot) return;
      restorePickerState(form, snapshot.picker);
      restoreFieldEdit(field, snapshot.controls, false);
      if (kind === "dhcp") syncDhcpCard(form, true);
      syncNetworkAddressReadout(form);
      syncFieldReadouts(form);
    };
  } else {
    let linkedPorts = [];
    const portInputs = () => {
      if (kind === "ports") return [...field.querySelectorAll('input[name="port"]')];
      if (kind === "vlan") {
        return [...field.querySelectorAll("[data-vlan-tagged] input[type='checkbox']")];
      }
      return [];
    };
    options.capture = () => {
      delete field.dataset.portArmUntil;
      linkedPorts = portInputs()
        .filter((box) => box.checked && box.parentElement?.querySelector(".port-link.on"))
        .map((box) => box.value);
      return captureFieldEdit(field);
    };
    options.restore = (snapshot) => {
      restoreFieldEdit(field, snapshot);
      syncPorts();
      syncFieldReadouts(form);
    };
    const removeConfirmation = () => {
      if (kind !== "ports" && kind !== "vlan") return true;
      const removed =
        kind === "vlan" && !field.querySelector("input[data-vlan]")?.checked
          ? linkedPorts.length > 0
          : linkedPorts.some((value) => {
              const box = portInputs().find((item) => item.value === value);
              return box && !box.checked;
            });
      if (!removed) {
        delete field.dataset.portArmUntil;
        return true;
      }
      const now = Date.now();
      if (Number(field.dataset.portArmUntil || 0) > now) {
        delete field.dataset.portArmUntil;
        return true;
      }
      field.dataset.portArmUntil = String(now + 5000);
      window.toast(t("network.ports_remove_confirm"));
      window.setTimeout(() => {
        if (field.isConnected) delete field.dataset.portArmUntil;
      }, 5000);
      return false;
    };
    beforeSave = removeConfirmation;
  }
  options.save = async () => {
    if (form.dataset.submitting === "1" || form.dataset.applicationPending) return false;
    if (!beforeSave()) return false;
    const plan = fieldSavePlan(form, field, kind);
    if (!plan) return false;
    const result = await window.submitAction(form, plan.endpoint, plan.fields, {
      waitMessage: form.dataset.waitSave || t("network.saving_settings"),
      stay: true,
      onSuccess: () => {
        if (typeof plan.afterSuccess === "function") plan.afterSuccess();
        afterNetworkFieldSave(form, field, kind);
      },
    });
    if (!result && form.dataset.applicationPending) {
      if (typeof plan.afterSuccess === "function") plan.afterSuccess();
      afterNetworkFieldSave(form, field, kind);
      return true;
    }
    if (!result) {
      lockInactiveNetworkFields(form);
      syncPorts();
      return false;
    }
    return true;
  };
  return options;
}

function bindImmediateNetworkInternet(form) {
  const box = form.querySelector('.toggle input[name="internet"]');
  if (!box || box.dataset.internetBound === "1") return;
  box.dataset.internetBound = "1";
  box.addEventListener("change", async () => {
    if (box.disabled) return;
    if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
      box.checked = !box.checked;
      window.toast(t("common.saving_changes"));
      return;
    }
    const wanted = box.checked;
    box.disabled = true;
    const result = await window.submitAction(
      form,
      form.getAttribute("action"),
      { action: "internet", value: wanted ? "1" : "0" },
      {
        waitMessage: form.dataset.waitSave || t("network.saving_settings"),
        stay: true,
      },
    );
    lockInactiveNetworkFields(form);
    syncPorts();
    if (form.isConnected) box.disabled = !!form.dataset.applicationPending;
    if (!result && !form.dataset.applicationPending) box.checked = !wanted;
  });
}

function initFieldEditedCards() {
  document.querySelectorAll("form.card.field-edited").forEach((form) => {
    if (form.dataset.fieldEditedReady === "1") return;
    form.dataset.fieldEditedReady = "1";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
    });
    form.querySelectorAll("[data-edit-field]").forEach((field) => {
      const kind = field.dataset.editField || "";
      if (!kind || !window.bindFieldEdit) return;
      window.bindFieldEdit(field, networkFieldEditOptions(form, field, kind));
    });
    bindImmediateNetworkInternet(form);
    lockInactiveNetworkFields(form);
    syncNetworkAddressReadout(form);
  });
}

function initNetPage() {
  if (!document.body.classList.contains("net")) return;
  document.querySelectorAll("form.card").forEach(bindDhcpToggle);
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
      if (document.querySelector('form.card[data-draft-card="network"]')) {
        window.toast(t("network.open_first"));
        return;
      }
      const box = showAdd.closest(".add-box");
      const form = blankNet();
      box?.before(form);
      wireNewNetForm(form);
      form.querySelector("[data-draft-save]")?.addEventListener("click", () => submitNewNet(form));
      form.querySelector("[data-draft-cancel]")?.addEventListener("click", () => {
        form.remove();
        document.querySelectorAll("[data-picker]").forEach((node) => node._redraw?.(false));
        syncPorts();
      });
    });
  }
  syncPorts();
}

window.submitNewNet = submitNewNet;

initNetPage();
initFieldEditedCards();
