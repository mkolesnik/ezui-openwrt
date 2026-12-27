"use strict";

(function () {
  const root = document.querySelector("[data-software-update]");
  if (!root) return;
  const routerVersionEl = root.querySelector("[data-software-router-version]");
  const ezuiVersionEl = root.querySelector("[data-software-ezui-version]");
  const routerIndicatorEl = root.querySelector("[data-software-router-indicator]");
  const ezuiIndicatorEl = root.querySelector("[data-software-ezui-indicator]");
  const statusEl = root.querySelector("[data-software-status]");
  const checkBtn = root.querySelector("[data-update-check]");
  const updateBtn = root.querySelector("[data-update-now]");
  const checkLabel = checkBtn?.querySelector(".btn-label");
  let state = null;
  let optimisticUpdate = false;
  let manualCheckPending = false;
  let fetching = false;
  let timer = 0;
  let trackedOperation = "";
  let trackedCapability = "";
  let tracker = null;

  const tr = (key, vars) => window.t(key, vars);
  const toastMessage = (message) => window.toast(message);
  const routerTimezone = () => window._ezuiDashboardTimezone || undefined;
  const locale = () => (document.documentElement.lang === "ru" ? "ru-RU" : "en-US");

  function formatSchedule(ms) {
    try {
      return new Intl.DateTimeFormat(locale(), {
        timeZone: routerTimezone(),
        weekday: "long",
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(ms));
    } catch {
      return new Date(ms).toLocaleString();
    }
  }

  function formatRetry(ms) {
    try {
      return new Intl.DateTimeFormat(locale(), {
        timeZone: routerTimezone(),
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(new Date(ms));
    } catch {
      return new Date(ms).toLocaleTimeString();
    }
  }

  function updateErrorText(error) {
    if (error === "overloaded") return tr("update.server_busy");
    if (error === "timeout") return tr("update.update_timeout");
    return tr("update.update_failed");
  }

  function updateErrorToast(error) {
    if (error === "overloaded") return tr("update.server_busy_message");
    if (error === "timeout") return tr("update.update_timeout_message");
    return tr("update.update_failed_message");
  }

  function setIndicator(el, state, tooltip) {
    if (!el) return;
    el.classList.remove("ok", "warning");
    if (!state) {
      el.textContent = "";
      el.classList.add("hidden");
      el.removeAttribute("title");
      el.removeAttribute("aria-label");
      el.removeAttribute("role");
      return;
    }
    el.classList.remove("hidden");
    el.classList.add(state);
    el.innerHTML = svgIcon(state === "ok" ? "ok" : "warning");
    el.title = tooltip;
    el.setAttribute("aria-label", tooltip);
    el.setAttribute("role", "img");
  }

  function versionState(info, current, kind) {
    if (!info) return null;
    if (!info.available) return { state: "ok", tooltip: tr("update.up_to_date") };
    const hints = [];
    const targetAvailable = Boolean(
      info.target_version && info.target_version !== current,
    );
    const releaseAvailable =
      kind === "ezui"
        ? targetAvailable
        : info.release_update && targetAvailable;
    if (releaseAvailable) {
      hints.push(tr("update.version_available", { version: info.target_version }));
    }
    if (kind === "router" && Number(info.package_updates) > 0) {
      hints.push(tr("update.packages_available", { count: info.package_updates }));
    }
    return {
      state: "warning",
      tooltip: hints.length ? hints.join("; ") : tr("update.update_available"),
    };
  }

  function describe(view) {
    const last = view.last_check;
    const updateState = view.update?.state || "idle";
    const updateError = view.update?.error || "";
    const updateStage = view.update?.stage || "";
    const autoEnabled = !!view.auto_update?.enabled;
    const nextMs = autoEnabled ? view.auto_update?.next_run_ms : null;
    const retryTime = view.check_retry_at_ms || view.schedule_retry_at_ms;
    const messages = [];
    let warning = false;

    if (updateState === "updating") {
      let text = tr("update.updating");
      if (
        updateStage === "ezui_download" ||
        updateStage === "ezui_install" ||
        (!updateStage && last?.ezui?.available)
      ) {
        text = tr("update.updating_ezui");
      }
      messages.push(text);
    } else if (view.checking) {
      messages.push(tr("update.checking"));
    } else if (view.check_error) {
      warning = true;
      messages.push(tr("update.check_failed"));
      if (retryTime) {
        messages.push(tr("update.retrying_at", { time: formatRetry(retryTime) }));
      }
    } else if (last) {
      if (last.available) {
        if (updateState === "failed") {
          warning = true;
          messages.push(updateErrorText(updateError));
          if (view.schedule_retry_at_ms) {
            messages.push(
              tr("update.retrying_at", {
                time: formatRetry(view.schedule_retry_at_ms),
              }),
            );
          }
        } else {
          if (!last.router?.available && last.ezui?.available) {
            messages.push(tr("update.consequence_ezui"));
          }
          if (nextMs) {
            messages.push(tr("update.auto_update_at", { time: formatSchedule(nextMs) }));
          } else if (!autoEnabled) {
            messages.push(tr("update.auto_updates_off"));
          }
        }
      } else if (updateState === "failed") {
        warning = true;
        messages.push(updateErrorText(updateError));
      } else if (nextMs) {
        messages.push(tr("update.auto_update_on", { time: formatSchedule(nextMs) }));
      } else if (!autoEnabled) {
        messages.push(tr("update.auto_updates_off"));
      }
    } else if (updateState === "failed") {
      warning = true;
      messages.push(updateErrorText(updateError));
    } else if (updateState === "complete") {
      if (nextMs) {
        messages.push(tr("update.auto_update_on", { time: formatSchedule(nextMs) }));
      } else if (!autoEnabled) {
        messages.push(tr("update.auto_updates_off"));
      }
    } else if (nextMs) {
      messages.push(tr("update.auto_update_on", { time: formatSchedule(nextMs) }));
    } else {
      messages.push(tr("update.checking"));
    }
    return { messages, warning };
  }

  function paintStatus(messages, warning) {
    if (!statusEl) return;
    statusEl.replaceChildren(
      ...messages.map((text) => {
        const line = document.createElement("span");
        line.textContent = text;
        return line;
      }),
    );
    statusEl.classList.toggle("warning-text", !!warning);
  }

  function trackSnapshot(snapshot) {
    const update = snapshot?.update;
    if (
      update?.operation &&
      update?.capability &&
      update.state !== "idle"
    ) {
      trackedOperation = update.operation;
      trackedCapability = update.capability;
      if (!tracker || tracker.operation !== update.operation) {
        if (tracker === null) {
          // Automatic or externally started operations still stay observable
          // across the EZUI restart through their capability.
          tracker = {
            operation: update.operation,
            finalNotified: true,
          };
        }
      }
    }
  }

  function notifyFinal(view) {
    const update = view?.update;
    if (!tracker || !update || update.operation !== tracker.operation) return;
    if (tracker.finalNotified) return;
    if (update.state === "complete") {
      tracker.finalNotified = true;
      if (update.version) {
        toastMessage(tr("update.ezui_updated", { version: update.version }));
      } else {
        toastMessage(tr("update.up_to_date_message"));
      }
    } else if (update.state === "failed") {
      tracker.finalNotified = true;
      toastMessage(updateErrorToast(update.error || ""));
    }
  }

  function clearPoll() {
    if (timer) {
      window.clearTimeout(timer);
      timer = 0;
    }
  }

  function scheduleNext() {
    clearPoll();
    if (document.hidden) return;
    let delay = 30000;
    if (
      optimisticUpdate ||
      manualCheckPending ||
      state?.checking ||
      state?.update?.state === "updating"
    ) {
      delay = 1000;
    } else if (state) {
      const now = state.now_ms || Date.now();
      const deadlines = [state.check_retry_at_ms, state.schedule_retry_at_ms].filter(
        (value) => typeof value === "number" && value > 0,
      );
      if (deadlines.length) {
        const wait = Math.min(...deadlines) - now + 1500;
        if (wait > 0) delay = Math.min(delay, Math.max(1000, wait));
      }
    }
    timer = window.setTimeout(() => void refresh(), delay);
  }

  function render(snapshot) {
    state = snapshot;
    let view = state;
    if (optimisticUpdate && view) {
      view = {
        ...view,
        update: { ...(view.update || {}), state: "updating", error: "" },
      };
    } else if (manualCheckPending && view && !view.checking) {
      view = { ...view, checking: true };
    }
    if (!view) return;
    notifyFinal(view);
    if (routerVersionEl) {
      routerVersionEl.textContent = tr("update.router_os", {
        version: view.current_version || "",
      });
    }
    if (ezuiVersionEl) {
      ezuiVersionEl.textContent = tr("update.ezui_version", {
        version: view.ezui_version || "",
      });
    }
    const last = view.last_check;
    const routerState = versionState(
      last?.router,
      view.current_version || "",
      "router",
    );
    const ezuiState = versionState(last?.ezui, view.ezui_version || "", "ezui");
    setIndicator(routerIndicatorEl, routerState?.state, routerState?.tooltip);
    setIndicator(ezuiIndicatorEl, ezuiState?.state, ezuiState?.tooltip);
    const display = describe(view);
    paintStatus(display.messages, display.warning);
    const updating = view.update?.state === "updating";
    const checking = !!view.checking;
    if (checkBtn) {
      checkBtn.disabled = checking || updating;
      if (checkLabel) {
        checkLabel.textContent = checking
          ? tr("update.checking_label")
          : tr("update.check_label");
      }
    }
    if (updateBtn) {
      const canUpdate =
        !checking &&
        !updating &&
        !view.check_error &&
        !!view.last_check?.available;
      updateBtn.classList.toggle("hidden", !canUpdate);
      updateBtn.disabled = !canUpdate;
    }
  }

  function settleManualCheck(snapshot) {
    if (!manualCheckPending || !snapshot || snapshot.checking) return;
    manualCheckPending = false;
    if (snapshot.check_error) {
      toastMessage(tr("update.check_failed_message"));
    }
  }

  async function refresh() {
    if (fetching) return;
    fetching = true;
    try {
      const headers = { Accept: "application/json" };
      if (trackedCapability && trackedOperation) {
        headers["X-EZUI-Update-Operation"] = trackedOperation;
        headers["X-EZUI-Update-Token"] = trackedCapability;
      }
      const response = await fetch("/dashboard/update.json", {
        credentials: "same-origin",
        cache: "no-store",
        headers,
      });
      if (!response.ok) throw new Error("status unavailable");
      const data = await response.json();
      settleManualCheck(data);
      trackSnapshot(data);
      render(data);
      scheduleNext();
    } catch {
      if (!state) {
        paintStatus([tr("update.check_failed")], true);
      }
      scheduleNext();
    } finally {
      fetching = false;
    }
  }

  function confirmMessage() {
    const last = state?.last_check;
    return last?.router?.available
      ? tr("update.confirm_router")
      : tr("update.confirm_ezui");
  }

  checkBtn?.addEventListener("click", async () => {
    if (checkBtn.disabled || manualCheckPending) return;
    manualCheckPending = true;
    render(state);
    const body = new FormData();
    body.set("csrf", csrfFromMeta());
    try {
      const response = await fetch("/dashboard/update/check", {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = null;
      }
      if (!response.ok || !data?.ok) throw new Error("check request failed");
      settleManualCheck(data.status);
      trackSnapshot(data.status);
      render(data.status);
      scheduleNext();
    } catch {
      manualCheckPending = false;
      toastMessage(tr("update.check_failed_message"));
      void refresh();
    }
  });

  updateBtn?.addEventListener("click", () => {
    if (updateBtn.disabled || optimisticUpdate) return;
    confirmDelete(
      updateBtn,
      async () => {
        optimisticUpdate = true;
        render(state);
        const body = new FormData();
        body.set("csrf", csrfFromMeta());
        try {
          const response = await fetch("/dashboard/update", {
            method: "POST",
            body,
            credentials: "same-origin",
            headers: { Accept: "application/json" },
          });
          let data = null;
          try {
            data = await response.json();
          } catch {
            data = null;
          }
          if (!response.ok || !data?.ok) {
            throw new Error("update request failed");
          }
          optimisticUpdate = false;
          const update = data.status?.update;
          if (update?.operation && update?.capability) {
            trackedOperation = update.operation;
            trackedCapability = update.capability;
            tracker = { operation: update.operation, finalNotified: false };
          }
          trackSnapshot(data.status);
          render(data.status);
          const updateState = update?.state;
          if (updateState === "updating" || data.status?.checking) {
            const router = !!data.status?.last_check?.router?.available;
            toastMessage(
              router ? tr("update.update_started") : tr("update.ezui_update_started"),
            );
          }
          scheduleNext();
        } catch {
          optimisticUpdate = false;
          toastMessage(tr("update.update_failed_message"));
          void refresh();
        }
      },
      "",
      confirmMessage(),
    );
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearPoll();
    else void refresh();
  });

  if (checkBtn) checkBtn.disabled = true;
  if (updateBtn) {
    updateBtn.disabled = true;
    updateBtn.classList.add("hidden");
  }
  void refresh();
})();
