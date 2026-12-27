(function () {
  const activeStops = new Set();
  window.addEventListener("pagehide", () => {
    activeStops.forEach((stop) => stop());
    activeStops.clear();
  });

  function setupTailscaleForm(form) {
    if (!form || form.dataset.tsBound === "1") return;
    form.dataset.tsBound = "1";
    const enable = form.querySelector('input[name="enabled"]');
    const internet = form.querySelector('input[name="internet"]');
    const controls = [...form.querySelectorAll("[data-ts-control]")];
    const plugOn = form.querySelector("[data-ts-plug] .ts-plug-on");
    const plugOff = form.querySelector("[data-ts-plug] .ts-plug-off");
    const statusText = form.querySelector("[data-ts-status]");
    const meta = form.querySelector("[data-ts-meta]");
    const warnings = form.querySelector("[data-ts-warnings]");
    const adminLink = form.querySelector("[data-ts-admin-link]");
    const waiting = form.querySelector("[data-ts-waiting]");
    const waitingHint = form.querySelector("[data-ts-waiting-hint]");
    const signin = form.querySelector("[data-ts-signin]");
    const devicesBlock = form.querySelector("[data-ts-devices-block]");
    const devicesTable = form.querySelector("[data-ts-devices-table]");
    const devicesEmpty = form.querySelector("[data-ts-devices-empty]");

    function syncControls() {
      controls.forEach((control) => control.classList.toggle("hidden", !enable?.checked));
    }
    enable?.addEventListener("change", syncControls);
    syncControls();

    function warningText(item) {
      if (item.kind === "exit_node") return t("tailscale.approval_exit_node");
      if (item.kind === "subnet" && item.route) {
        return t("tailscale.approval_subnet", { route: item.route });
      }
      if (item.kind === "key_expired") return t("tailscale.key_expired");
      if (item.kind === "key_expiring" && item.days) {
        return t("tailscale.key_expiring", { days: item.days });
      }
      if (item.kind === "machine_approval") return t("tailscale.machine_approval");
      return "";
    }

    function renderWarnings(items, adminUrl) {
      if (!warnings) return;
      warnings.replaceChildren();
      const list = Array.isArray(items) ? items : [];
      list.forEach((item) => {
        if (!item || typeof item !== "object") return;
        const text = warningText(item);
        if (!text) return;
        const row = document.createElement("p");
        row.className = "hint warning-text ts-approval";
        row.dataset.tsWarning = "";
        row.setAttribute("role", "status");
        row.innerHTML = svgIcon("warning");
        const label = document.createElement("span");
        label.textContent = text;
        row.append(label);
        warnings.append(row);
      });
      warnings.classList.toggle("hidden", !warnings.childElementCount);
      if (adminLink) {
        const anchor = adminLink.querySelector("a");
        if (anchor && adminUrl) anchor.setAttribute("href", adminUrl);
        adminLink.classList.toggle("hidden", !warnings.childElementCount);
      }
    }

    function renderDevices(devices) {
      if (!devicesTable) return;
      [...devicesTable.querySelectorAll("tr")].slice(1).forEach((row) => row.remove());
      devices.forEach((device) => {
        const row = document.createElement("tr");
        const name = document.createElement("td");
        name.dataset.h = t("dashboard.device");
        name.textContent = device.name || "";
        const mobileDot = document.createElement("span");
        mobileDot.className = "ts-dot ts-mobile-dot " + (device.online ? "on" : "off");
        mobileDot.setAttribute("role", "img");
        mobileDot.setAttribute(
          "aria-label",
          device.online ? t("tailscale.online") : t("tailscale.offline"),
        );
        name.append(mobileDot);
        const dns = document.createElement("td");
        dns.dataset.h = t("tailscale.magicdns");
        dns.textContent = device.dns_name || "";
        const address = document.createElement("td");
        address.dataset.h = t("dashboard.address");
        address.textContent = device.ip || "";
        const status = document.createElement("td");
        status.dataset.h = t("tailscale.status");
        const state = document.createElement("span");
        state.className = "ts-state";
        const mark = document.createElement("span");
        mark.className = "ts-dot " + (device.online ? "on" : "off");
        state.append(
          mark,
          document.createTextNode(device.online ? t("tailscale.online") : t("tailscale.offline")),
        );
        status.append(state);
        row.append(name, dns, address, status);
        devicesTable.append(row);
      });
      devicesTable.classList.toggle("hidden", !devices.length);
      if (devicesEmpty) devicesEmpty.classList.toggle("hidden", !!devices.length);
    }

    function update(data) {
      const state = data.state || "disabled";
      const connected = state === "connected";
      if (plugOn) plugOn.classList.toggle("hidden", !connected);
      if (plugOff) plugOff.classList.toggle("hidden", connected);
      if (statusText) statusText.textContent = t("tailscale.state_" + state);
      if (meta) {
        const parts = [];
        if (data.name) parts.push(data.name);
        if (data.dns_name) parts.push(data.dns_name);
        if (data.ip) parts.push(data.ip);
        meta.textContent = parts.length
          ? `${t("tailscale.this_router")}: ${parts.join(" · ")}`
          : "";
        meta.classList.toggle("hidden", !connected);
      }
      renderWarnings(data.warnings, data.admin_url);
      const authUrl = data.auth_url || "";
      if (waiting) waiting.classList.toggle("hidden", state !== "waiting" || !authUrl);
      if (signin) {
        signin.classList.toggle("hidden", !authUrl);
        if (authUrl) signin.setAttribute("href", authUrl);
        else signin.removeAttribute("href");
        if (waitingHint) waitingHint.classList.toggle("hidden", !authUrl);
      }
      if (devicesBlock) devicesBlock.classList.toggle("hidden", state !== "connected");
      renderDevices(Array.isArray(data.devices) ? data.devices : []);
    }

    async function submitToggle(box, action) {
      syncControls();
      if (form.dataset.submitting === "1" || form.dataset.applicationPending) {
        box.checked = !box.checked;
        syncControls();
        toast(t("common.saving_changes"));
        return;
      }
      const wanted = box.checked;
      form.querySelectorAll('input[name="enabled"], input[name="internet"]').forEach((control) => {
        control.disabled = true;
      });
      const result = await window.submitAction(
        form,
        form.getAttribute("action"),
        { action, value: wanted ? "1" : "0" },
        {
          waitMessage: form.dataset.waitSave || t("network.saving_settings"),
          refresh: true,
          onFailure: window.actionFailureRefresh?.(form),
        },
      );
      if (!form.isConnected) return;
      form.querySelectorAll('input[name="enabled"], input[name="internet"]').forEach((control) => {
        control.disabled = !!form.dataset.applicationPending;
      });
      if (!result && !form.dataset.applicationPending) {
        box.checked = !wanted;
        syncControls();
      }
    }
    enable?.addEventListener("change", () => {
      void submitToggle(enable, "enabled");
    });
    internet?.addEventListener("change", () => {
      void submitToggle(internet, "internet");
    });
    form.addEventListener("submit", (event) => event.preventDefault());

    let stopped = false;
    let timer = 0;
    function stop() {
      stopped = true;
      window.clearTimeout(timer);
      activeStops.delete(stop);
    }
    activeStops.add(stop);
    function schedule(ms) {
      if (stopped) return;
      if (!form.isConnected) {
        stop();
        return;
      }
      timer = window.setTimeout(poll, ms);
    }

    async function poll() {
      if (!form.isConnected) {
        stop();
        return;
      }
      if (
        document.hidden ||
        form.dataset.submitting === "1" ||
        form.dataset.applicationPending
      ) {
        schedule(3000);
        return;
      }
      let data = null;
      try {
        const response = await fetch("/network/tailscale/status.json", {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (response.ok) data = await response.json();
      } catch {
        data = null;
      }
      if (!data) {
        schedule(10000);
        return;
      }
      update(data);
      if (data.state === "disabled") {
        stop();
        return;
      }
      schedule(
        ["waiting", "starting", "disconnected"].includes(data.state) ? 3000 : 15000,
      );
    }

    if (enable?.checked) poll();
    form._tailscaleStop = stop;
  }

  setupTailscaleForm(document.getElementById("tailscale"));
  document.addEventListener("ezui:card-refreshed", (event) => {
    const form = event.detail?.form;
    if (form?.id !== "tailscale") return;
    const previous = event.detail?.previous;
    if (typeof previous?._tailscaleStop === "function") previous._tailscaleStop();
    setupTailscaleForm(form);
  });
})();
