function range(start, end) {
  const out = [];
  for (let n = start; n <= end; n += 1) out.push(n);
  return out;
}

function ip(a, b, c, d) {
  return ((a << 24) + (b << 16) + (c << 8) + d) >>> 0;
}

function parts(n) {
  return [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
}

function fmt(n) {
  const p = parts(n);
  return `${p[0]}.${p[1]}.${p[2]}.${p[3]}`;
}

function privateBlock(a, b) {
  if (a === 10) return [ip(10, 0, 0, 0), ip(10, 255, 255, 255)];
  if (a === 172 && b >= 16 && b <= 31) return [ip(172, 16, 0, 0), ip(172, 31, 255, 255)];
  if (a === 192 && b === 168) return [ip(192, 168, 0, 0), ip(192, 168, 255, 255)];
  return null;
}

function secondsFor(a) {
  if (a === 10) return range(0, 255);
  if (a === 172) return range(16, 31);
  return [168];
}

function thirdStep(prefix) {
  if (prefix >= 24) return 1;
  return 2 ** (24 - prefix);
}

function alignedThirds(prefix) {
  const step = thirdStep(prefix);
  const out = [];
  for (let c = 0; c < 256; c += step) out.push(c);
  return out;
}

function legalEnds(a, b, c, d) {
  const start = ip(a, b, c, d);
  const block = privateBlock(a, b);
  if (!block) return [];
  const ends = [];
  // New choices stop at /24; redraw() keeps an expert-set prefix selectable.
  for (let prefix = 24; prefix >= 16; prefix -= 1) {
    const size = 2 ** (32 - prefix);
    if (start % size !== 0) continue;
    const end = start + size - 1;
    if (start < block[0] || end > block[1]) continue;
    ends.push({ prefix, end });
  }
  return ends;
}

function rangesOverlap(left, right) {
  return left[0] <= right[1] && right[0] <= left[1];
}

function netSpan(a, b, c, d, prefix) {
  const start = ip(a, b, c, d);
  const size = 2 ** (32 - prefix);
  if (start % size !== 0) return null;
  const block = privateBlock(a, b);
  if (!block) return null;
  const end = start + size - 1;
  if (start < block[0] || end > block[1]) return null;
  return [start, end];
}

function usedNets(self) {
  const ranges = [];
  document.querySelectorAll("[data-picker]").forEach((node) => {
    if (node === self || !node._state) return;
    const span = netSpan(
      node._state.a,
      node._state.b,
      node._state.c,
      node._state.d ?? 0,
      node._state.prefix,
    );
    if (span) ranges.push(span);
  });
  return ranges;
}

function withValue(values, chosen) {
  const list = values.slice();
  if (chosen != null && !list.includes(chosen)) list.push(chosen);
  list.sort((left, right) => left - right);
  return list;
}

function options(values, selected) {
  return values
    .map((value) => {
      const on = String(value) === String(selected) ? " selected" : "";
      return `<option value="${value}"${on}>${value}</option>`;
    })
    .join("");
}

function syncFormFields(root, state) {
  const form = root.closest("form");
  if (!form) return;
  const ipField = form.querySelector('input[name="ipaddr"]');
  const prefixField = form.querySelector('input[name="prefix"]');
  if (prefixField) prefixField.value = String(state.prefix);
  const startField = form.querySelector('input[name="start"]');
  const limitField = form.querySelector('input[name="limit"]');
  const host = state.host == null ? 1 : state.host;
  if (ipField) {
    ipField.value =
      state.savedIp && !state.netEdited
        ? state.savedIp
        : fmt((state.base ?? ip(state.a, state.b, state.c, state.d ?? 0)) + host);
  }
  if (
    startField &&
    limitField &&
    state.ds3 != null &&
    state.ds4 != null &&
    state.de3 != null &&
    state.de4 != null
  ) {
    const net = state.base ?? ip(state.a, state.b, state.c, state.d ?? 0);
    const poolStart = ip(state.a, state.b, state.ds3, state.ds4);
    const poolEnd = ip(state.a, state.b, state.de3, state.de4);
    startField.value = String(poolStart - net);
    limitField.value = String(poolEnd - poolStart + 1);
  }
  const dhcpBox = root.querySelector('[data-k="dhcp"]');
  const served = dhcpBox ? dhcpBox.checked : true;
  const leaseField = form.querySelector('input[type="hidden"][name="leasetime"]');
  if (leaseField && state.leasetime) leaseField.value = state.leasetime;
  if (typeof window.applyDhcpToForm === "function") window.applyDhcpToForm(form, served);
}

function pickerState(payload) {
  const state = { ...(payload || {}) };
  if (!state.ipaddr) return state;
  const [rawIp, rawPrefix] = String(state.ipaddr).split("/");
  const octets = rawIp.split(".").map(Number);
  if (octets.length !== 4 || octets.some((part) => !Number.isInteger(part))) return state;
  const prefix = Number(rawPrefix ?? state.prefix);
  if (!Number.isInteger(prefix) || prefix < 0 || prefix > 32) return state;
  const address =
    octets[0] * 0x1000000 + octets[1] * 0x10000 + octets[2] * 0x100 + octets[3];
  const size = 2 ** (32 - prefix);
  const base = address - (address % size);
  const [a, b, c, d] = parts(base);
  state.a = a;
  state.b = b;
  state.c = c;
  state.d = d;
  state.base = base;
  state.prefix = prefix;
  state.host = address - base;
  state.savedIp = rawIp;
  if (state.start != null) {
    const first = base + Number(state.start);
    const last = first + Number(state.limit ?? 155) - 1;
    const firstParts = parts(first);
    const lastParts = parts(last);
    state.ds3 = firstParts[2];
    state.ds4 = firstParts[3];
    state.de3 = lastParts[2];
    state.de4 = lastParts[3];
  }
  return state;
}

function mountPicker(root, payload) {
  const state = pickerState(payload);
  root._state = state;
  const form = root.closest("form");
  const hasDhcp = !!(form?.querySelector('input[name="start"]') || form?.querySelector("[data-dhcp-ignore]"));
  const leaseOpts = ["1h", "2h", "4h", "8h", "12h", "1d", "3d", "1w", "2w", "1m"];
  if (!leaseOpts.includes(state.leasetime)) leaseOpts.unshift(state.leasetime);
  const leaseHtml = leaseOpts
    .map((opt) => {
      const on = opt === state.leasetime ? " selected" : "";
      return `<option${on}>${opt}</option>`;
    })
    .join("");
  const dhcpNote = `dhcp-note-${form?.id || "new"}`;
  root.innerHTML = `
    <div class="field">
      <span>${t("network.network")}</span>
      <div class="addr">
        <select data-k="a" aria-label="${t("network.first_octet")}"></select><b>.</b>
        <select data-k="b" aria-label="${t("network.second_octet")}"></select><b>.</b>
        <select data-k="c" aria-label="${t("network.third_octet")}"></select><b>.</b>
        <b data-k="d"></b><b>/</b>
        <select data-k="end" aria-label="${t("network.prefix")}"></select>
        <b class="readout" data-k="net-view"></b>
      </div>
    </div>
    ${
      hasDhcp
        ? `<div class="hidden" data-k="advanced">
      <h2 class="split-head">${t("network.ip_allocation")}</h2>
      <div class="toggle">
        <div class="toggle-head">
          <label class="mode"><span class="switch"><input type="checkbox" data-k="dhcp" checked><i></i></span> <span class="toggle-label">${t("network.dhcp_server")}</span></label>
          <button type="button" class="help" data-note="${dhcpNote}" aria-label="${t("network.about_dhcp")}"><svg aria-hidden="true"><use href="/static/icons.svg#help"></use></svg></button>
        </div>
        <p class="hint hidden" id="${dhcpNote}">${t("network.dhcp_hint_1")}<br>${t("network.dhcp_hint_2")}</p>
      </div>
      <label><span>${t("network.lease_time")}</span><select data-k="lease">${leaseHtml}</select><b class="readout" data-k="lease-view"></b></label>
      <div class="field">
        <span>${t("network.address_pool")}</span>
        <div class="addr" data-k="range">
          <b data-k="pre"></b><b>.</b>
          <select data-k="ds3"></select><b>.</b><select data-k="ds4"></select>
          <span class="addr-next"><span>-</span><b data-k="pre2"></b><b>.</b><select data-k="de3"></select><b>.</b><select data-k="de4"></select></span>
          <b class="readout" data-k="range-view"></b>
        </div>
      </div>
    </div>`
        : ""
    }`;

  const q = (key) => root.querySelector(`[data-k="${key}"]`);
  let drawing = false;
  const redraw = () => {
    if (drawing) return;
    drawing = true;
    try {
      if (
        state.a == null ||
        state.b == null ||
        state.c == null ||
        state.d == null ||
        state.prefix == null
      )
        return;
      const used = usedNets(root);
      const allowedThirds = alignedThirds(state.prefix);
      if (!allowedThirds.includes(state.c)) {
        const step = thirdStep(state.prefix);
        state.c -= state.c % step;
      }
      const firsts = withValue([10, 172, 192], state.a);
      const seconds = withValue(secondsFor(state.a), state.b);
      q("a").innerHTML = options(firsts, state.a);
      q("d").textContent = String(state.d);
      q("b").innerHTML = options(seconds, state.b);
      q("c").innerHTML = options(allowedThirds, state.c);
      const ends = legalEnds(state.a, state.b, state.c, state.d);
      if (!ends.some((item) => item.prefix === state.prefix)) {
        const span = netSpan(state.a, state.b, state.c, state.d, state.prefix);
        if (span) {
          ends.push({ prefix: state.prefix, end: span[1] });
          ends.sort((left, right) => right.prefix - left.prefix);
        } else if (ends.length) {
          state.prefix = ends[0].prefix;
          state.followMax = true;
        }
      }
      if (!ends.length) return;
      q("end").innerHTML = ends
        .map((item) => {
          const on = item.prefix === state.prefix ? " selected" : "";
          return `<option value="${item.prefix}"${on}>${item.prefix}</option>`;
        })
        .join("");
      const span = netSpan(state.a, state.b, state.c, state.d, state.prefix);
      const overlap = !!(span && used.some((other) => rangesOverlap(span, other)));
      q("a")?.closest(".addr")?.classList.toggle("bad", overlap);
      state.base = ip(state.a, state.b, state.c, state.d);
      const start = state.base;
      const end = ends.find((item) => item.prefix === state.prefix).end;
      const host = state.host == null ? 1 : state.host;
      const effectiveIp =
        state.savedIp && !state.netEdited
          ? state.savedIp
          : fmt(state.base + host);
      const routerParts = effectiveIp.split(".").map(Number);
      const router = ip(routerParts[0], routerParts[1], routerParts[2], routerParts[3]);
      const representableLast = ip(state.a, state.b, 255, 255);
      const usableFirst = start + 1;
      const usableLast = Math.min(end - 1, representableLast);
      const preferred = start + 100;
      const shiftStart = !!state.followMax;
      const shiftedStart =
        shiftStart && state.netAnchor != null && state.startAnchor != null
          ? state.startAnchor + (start - state.netAnchor)
          : null;
      const beforeLast = router - 1;
      const afterFirst = router + 1;
      const beforeValid = usableFirst <= beforeLast;
      const afterValid = afterFirst <= usableLast;
      let first = usableFirst;
      let last = usableLast;
      if (router >= usableFirst && router <= usableLast) {
        const supplied =
          shiftedStart ??
          (state.ds3 != null && state.ds4 != null
            ? ip(state.a, state.b, state.ds3, state.ds4)
            : null);
        const anchor = supplied ?? preferred;
        let side = "all";
        if (anchor < router) side = beforeValid ? "before" : afterValid ? "after" : "all";
        else if (anchor > router) side = afterValid ? "after" : beforeValid ? "before" : "all";
        else side = afterValid ? "after" : beforeValid ? "before" : "all";
        if (side === "before") {
          first = usableFirst;
          last = beforeLast;
        } else if (side === "after") {
          first = afterFirst;
          last = usableLast;
        }
        if (supplied === router) {
          const firstParts = parts(first);
          state.ds3 = firstParts[2];
          state.ds4 = firstParts[3];
        }
      }
      const head = `${state.a}.${state.b}`;
      if (hasDhcp) {
        q("pre").textContent = head;
        q("pre2").textContent = head;
        const atRangeEnd = () => {
          const lastParts = parts(last);
          state.de3 = lastParts[2];
          state.de4 = lastParts[3];
        };
        if (state.followMax || state.de3 == null || state.de4 == null) {
          atRangeEnd();
          state.followMax = false;
        }
        const endAddr = ip(state.a, state.b, state.de3, state.de4);
        if (endAddr < first || endAddr > last) atRangeEnd();
        if (state.ds3 == null || state.ds4 == null) {
          const pick = preferred >= first && preferred <= last ? preferred : first;
          const startParts = parts(pick);
          state.ds3 = startParts[2];
          state.ds4 = startParts[3];
        } else if (shiftedStart != null) {
          let addr = shiftedStart;
          if (addr < first) addr = first;
          if (addr > last) addr = last;
          const startParts = parts(addr);
          state.ds3 = startParts[2];
          state.ds4 = startParts[3];
        }
        if (state.ds3 != null && state.ds4 != null) {
          const startAddr = ip(state.a, state.b, state.ds3, state.ds4);
          const endAddrNow = ip(state.a, state.b, state.de3, state.de4);
          if (endAddrNow < startAddr) {
            state.de3 = state.ds3;
            state.de4 = state.ds4;
          }
          state.netAnchor = start;
          state.startAnchor = startAddr;
        }
        if (!state.leasetime) state.leasetime = "12h";
        const thirds = [];
        const thirdFrom = parts(Math.min(first, last))[2];
        const thirdTo = parts(Math.max(first, last))[2];
        for (let third = thirdFrom; third <= thirdTo; third += 1) thirds.push(third);
        const shownThirds = withValue(withValue(thirds, state.ds3), state.de3);
        const fourths = (third) => {
          const values = [];
          const base = ip(state.a, state.b, third, 0);
          for (let piece = 0; piece < 256; piece += 1) {
            const n = base + piece;
            if (n >= first && n <= last) values.push(piece);
          }
          return values;
        };
        q("ds3").innerHTML = options(shownThirds, state.ds3);
        q("de3").innerHTML = options(shownThirds, state.de3);
        q("ds4").innerHTML = options(withValue(fourths(state.ds3), state.ds4), state.ds4);
        q("de4").innerHTML = options(withValue(fourths(state.de3), state.de4), state.de4);
        const served = q("dhcp").checked;
        state.dhcp = served;
        q("range").querySelectorAll("select").forEach((input) => {
          input.disabled = !served;
        });
        const rangeView = q("range-view");
        if (rangeView) {
          const missing = [state.ds3, state.ds4, state.de3, state.de4].some((part) => part == null);
          rangeView.textContent = missing
            ? ""
            : `${head}.${state.ds3}.${state.ds4} - ${head}.${state.de3}.${state.de4}`;
        }
        const lease = q("lease");
        if (lease) {
          lease.disabled = !served;
          if (state.leasetime && [...lease.options].some((o) => o.value === state.leasetime || o.text === state.leasetime)) {
            lease.value = state.leasetime;
          }
          const leaseView = q("lease-view");
          if (leaseView) leaseView.textContent = lease.value;
        }
      }
      const netView = q("net-view");
      if (netView) netView.textContent = `${fmt(state.base)}/${state.prefix}`;
      syncFormFields(root, state);
      const hosts = [];
      const hostLast = Math.min(last, first + 1023);
      for (let n = first; n <= hostLast; n += 1) hosts.push(fmt(n));
      root._hosts = hosts;
      root.dispatchEvent(new CustomEvent("ezui-net", { detail: { hosts } }));
    } finally {
      drawing = false;
    }
  };
  root.addEventListener("change", (event) => {
    if (drawing) return;
    const key = event.target.getAttribute("data-k");
    if (!key) return;
    if (key === "lease") {
      state.leasetime = event.target.value;
      const leaseView = q("lease-view");
      if (leaseView) leaseView.textContent = state.leasetime;
      syncFormFields(root, state);
      return;
    }
    if (key === "dhcp") {
      if (event.target.checked === state.dhcp) return;
      state.dhcp = event.target.checked;
      redraw();
      return;
    }
    const prop = key === "end" ? "prefix" : key;
    const next = Number(event.target.value);
    if (!Number.isFinite(next) || state[prop] === next) return;
    if (key === "a" || key === "b" || key === "c" || key === "end") {
      state.followMax = true;
      state.netEdited = true;
      state.d = 0;
      delete state.savedIp;
    }
    state[prop] = next;
    if (key === "a") {
      state.b = secondsFor(next)[0];
      state.c = alignedThirds(state.prefix)[0];
    }
    redraw();
    if (key === "a" || key === "b" || key === "c" || key === "end") {
      document.querySelectorAll("[data-picker]").forEach((other) => {
        if (other !== root) other._redraw?.(false);
      });
    }
  });
  root._redraw = redraw;
  const dhcpBox = root.querySelector('[data-k="dhcp"]');
  if (dhcpBox && state.dhcp === false) dhcpBox.checked = false;
  redraw();
  const mode = form?.querySelector("input[data-mode]");
  if (form && mode?.checked && typeof window.syncAdvPanels === "function") {
    window.syncAdvPanels(form, true, false);
  }
}

document.querySelectorAll("[data-picker]").forEach((root) => {
  let state;
  try {
    state = JSON.parse(root.getAttribute("data-picker") || "{}");
  } catch {
    return;
  }
  mountPicker(root, state);
});
document.querySelectorAll("[data-picker]").forEach((node) => node._redraw?.(false));
window.mountPicker = mountPicker;
