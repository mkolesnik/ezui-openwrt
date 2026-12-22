function appendPacked(form, pairs) {
  pairs.forEach(([name, value]) => {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    input.dataset.fwPack = "1";
    form.append(input);
  });
}

function clearPacked(form) {
  form.querySelectorAll("input[data-fw-pack]").forEach((el) => el.remove());
}

function packRuleTable(form, table, kind) {
  const rows = [...table.querySelectorAll("tr[data-set]")];
  rows.forEach((row) => {
    const section = row.dataset.section || "";
    const name = row.dataset.ruleName || "";
    const src = row.dataset.ruleSrc || "";
    const dest = row.dataset.ruleDest || "";
    const srcIp = row.dataset.srcIp || "";
    const destIp = row.dataset.destIp || "";
    const port = row.dataset.destPort || "";
    const target = row.dataset.target || "";
    if (kind === "global") {
      appendPacked(form, [
        ["rule_section", section],
        ["rule_name", name],
        ["rule_src", src],
        ["rule_dest", dest],
        ["rule_dest_port", port === "any" ? "" : port],
        ["rule_target", target],
      ]);
      return;
    }
    if (kind === "device") {
      appendPacked(form, [
        ["rule_section", section],
        ["rule_name", name],
        ["rule_src", src],
        ["rule_dest", dest],
        ["rule_src_ip", srcIp],
        ["rule_dest_ip", destIp],
        ["rule_src_mac", row.dataset.srcMac || ""],
        ["rule_dest_port", port === "any" ? "" : port],
        ["rule_target", target],
      ]);
      return;
    }
    appendPacked(form, [
      ["rule_section", section],
      ["rule_name", name],
      ["rule_src_ip", srcIp],
      ["rule_dest", dest],
      ["rule_dest_ip", destIp],
      ["rule_dest_port", port],
      ["rule_target", target],
    ]);
  });
}

function redirectProto(row) {
  const tcp = row.querySelector("[data-tcp]");
  const udp = row.querySelector("[data-udp]");
  if (tcp || udp) return [tcp?.checked ? "tcp" : "", udp?.checked ? "udp" : ""].filter(Boolean).join(" ");
  return row.dataset.proto || "";
}

function packRedirects(form, table) {
  [...table.querySelectorAll("tr[data-set]")].forEach((row) => {
    const ip = row.dataset.destIp || row.dataset.device?.split(" ")[0] || row.children[1]?.textContent?.trim().split(" ")[0] || "";
    appendPacked(form, [
      ["redir_section", row.dataset.section || ""],
      ["redir_name", row.dataset.name || row.children[0]?.textContent?.trim() || ""],
      ["redir_dest_ip", ip],
      ["redir_src_dport", row.dataset.srcDport || row.children[2]?.textContent?.trim() || ""],
      ["redir_dest_port", row.dataset.destPort || row.children[3]?.textContent?.trim() || ""],
      ["redir_proto", redirectProto(row)],
    ]);
  });
}

function packFirewallCard(form) {
  if (form.id === "global-rules") {
    clearPacked(form);
    const table = form.querySelector("table[data-add]");
    if (!table) return;
    appendPacked(form, [
      ["rules_save", "1"],
      ["rules_kind", "global"],
    ]);
    packRuleTable(form, table, "global");
    return;
  }
  if (form.id === "device-rules") {
    clearPacked(form);
    const table = form.querySelector("table[data-add]");
    if (!table) return;
    appendPacked(form, [
      ["rules_save", "1"],
      ["rules_kind", "device"],
    ]);
    packRuleTable(form, table, "device");
    return;
  }
  if (!form.matches("form.card") || !form.getAttribute("action")?.includes("/firewall/zones/")) return;
  clearPacked(form);
  const rulesTable = form.querySelector("table[data-rules='net']");
  if (rulesTable) {
    appendPacked(form, [["rules_save", "1"]]);
    packRuleTable(form, rulesTable, "zone");
  }
  const ports = form.querySelector("#ports");
  if (ports) {
    appendPacked(form, [["redir_save", "1"]]);
    packRedirects(form, ports);
  }
}

window.packFirewallCard = packFirewallCard;
