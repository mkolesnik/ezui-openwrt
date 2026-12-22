"use strict";

(function () {
const recovery =
  typeof module !== "undefined" && module.exports
    ? require("./recovery.js")
    : window.ezuiRecovery;

const tr = (key, fallback) => (typeof t === "function" ? t(key) : fallback);
const SUCCESS_MESSAGE = tr("services.success", "OpenWrt services restarted successfully.");
const WAITING_MESSAGE = tr("services.waiting", "Service restart accepted. Waiting for services to recover...");
const LOST_MESSAGE = tr("services.lost", "Service restart response was lost. Observing service recovery.");
const READINESS_MESSAGE = tr("services.readiness", "Could not verify router service readiness. Check the router and retry.");
const TIMEOUT_MESSAGE = tr("services.timeout", "Service restart was not confirmed. Check services and retry.");
const REBOOT_MESSAGE = tr("services.reboot_detected", "Machine reboot detected. Service restart did not complete.");
const WRONG_ROUTER_MESSAGE = tr("common.wrong_router", "Could not verify the intended router. Check the router and retry.");

function randomHex(env, bytes) {
  const cryptoApi = env.crypto || (typeof globalThis !== "undefined" ? globalThis.crypto : null);
  if (!cryptoApi || typeof cryptoApi.getRandomValues !== "function") {
    throw new Error("secure randomness unavailable");
  }
  const values = new Uint8Array(bytes);
  cryptoApi.getRandomValues(values);
  return [...values].map((value) => value.toString(16).padStart(2, "0")).join("");
}

async function readStatus(controller, operationId, capability) {
  const suffix = `?operation=${encodeURIComponent(operationId)}`;
  const { response, value } = await controller.requestJson(
    `/settings/services/status.json${suffix}`,
    {
      method: "GET",
      credentials: "same-origin",
      redirect: "error",
      cache: "no-store",
      headers: { Accept: "application/json", "X-EZUI-Service-Token": capability },
    },
    recovery.REQUEST_TIMEOUT_MS,
  );
  if (!response.ok || !value || value.ok !== true) throw new Error("status unavailable");
  if (
    typeof value.id !== "string" ||
    typeof value.state !== "string" ||
    typeof value.boot !== "string"
  ) {
    const error = new Error("wrong router");
    error.kind = "wrong";
    throw error;
  }
  return value;
}

function completeStatus(value, operationId, boot) {
  if (
    value.id !== operationId ||
    value.boot !== boot ||
    value.state !== "complete" ||
    !value.readiness ||
    Object.values(value.readiness).some((item) => item !== true) ||
    !value.evidence ||
    value.evidence.ezui_pid_changed !== true ||
    !Array.isArray(value.completed) ||
    value.completed.length !== value.services?.length ||
    value.completed.some((name) => !value.services.includes(name))
  ) {
    return false;
  }
  return true;
}

async function observeServiceRestart(
  ui,
  env = window,
  budget = recovery.DEFAULT_RECOVERY_MS,
) {
  const controller = recovery.recoveryController(env, budget);
  let old;
  try {
    old = await recovery.readHealth(controller);
    if (!old.ready) throw new Error("not ready");
  } catch (error) {
    controller.stop();
    ui.fail(error?.kind === "wrong" ? WRONG_ROUTER_MESSAGE : READINESS_MESSAGE);
    return { state: "failed", reason: "initial-readiness" };
  }

  ui.waiting(WAITING_MESSAGE);
  let operationId;
  let capability;
  let acknowledged = false;
  try {
    try {
      operationId = randomHex(env, 16);
      capability = randomHex(env, 32);
    } catch (error) {
      error.kind = "random";
      throw error;
    }
    const body = new URLSearchParams();
    body.set("csrf", ui.csrf);
    body.set("operation", operationId);
    body.set("capability", capability);
    const { response, value } = await controller.requestJson(
      "/settings/services/restart",
      {
        method: "POST",
        body,
        credentials: "same-origin",
        redirect: "manual",
        headers: {
          "X-EZUI-Submit": "1",
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded",
        },
      },
      recovery.REQUEST_TIMEOUT_MS,
    );
    if (response.status !== 202 || !response.ok) {
      const error = new Error("restart rejected");
      error.kind = "rejected";
      throw error;
    }
    if (
      value?.ok !== true ||
      value.pending !== true ||
      value.operation !== operationId ||
      typeof value.boot !== "string" ||
      value.boot !== old.boot ||
      value.capability !== capability
    ) {
      const error = new Error("wrong router");
      error.kind = "wrong";
      throw error;
    }
    acknowledged = true;
  } catch (error) {
    if (error?.kind === "wrong" || error?.kind === "invalid-body") {
      controller.stop();
      ui.fail(WRONG_ROUTER_MESSAGE);
      return { state: "failed", reason: "restart-rejected" };
    }
    if (error?.kind === "rejected") {
      controller.stop();
      ui.fail(READINESS_MESSAGE);
      return { state: "failed", reason: "restart-rejected" };
    }
    if (error?.kind === "random") {
      controller.stop();
      ui.fail(READINESS_MESSAGE);
      return { state: "failed", reason: "randomness-unavailable" };
    }
    ui.waiting(LOST_MESSAGE);
  }

  let sawUnavailable = false;
  while (!controller.expired() && !controller.stopped) {
    try {
      const current = await recovery.readHealth(controller);
      if (!current.ready) {
        sawUnavailable = true;
      } else if (current.boot !== old.boot) {
        controller.stop();
        ui.fail(REBOOT_MESSAGE);
        return { state: "failed", reason: "boot-changed", acknowledged, sawUnavailable };
      }
    } catch (error) {
      if (error?.kind === "wrong") {
        controller.stop();
        ui.fail(WRONG_ROUTER_MESSAGE);
        return { state: "failed", reason: "wrong-router" };
      }
      sawUnavailable = true;
    }

    try {
      const current = await readStatus(controller, operationId, capability);
      if (current.id === operationId && current.state === "failed") {
        controller.stop();
        ui.fail(current.error || TIMEOUT_MESSAGE);
        return { state: "failed", reason: "service-failure", acknowledged, sawUnavailable };
      }
      if (completeStatus(current, operationId, old.boot)) {
        controller.stop();
        // Keep current document alive. EZUI restart replaces in-memory
        // sessions, so navigating would hide the completion toast behind login.
        ui.complete(SUCCESS_MESSAGE, false);
        return { state: "complete", acknowledged, sawUnavailable };
      }
    } catch (error) {
      if (error?.kind === "wrong") {
        controller.stop();
        ui.fail(WRONG_ROUTER_MESSAGE);
        return { state: "failed", reason: "wrong-status" };
      }
      sawUnavailable = true;
    }
    if (!(await controller.wait(500))) break;
  }
  controller.stop();
  ui.fail(TIMEOUT_MESSAGE);
  return { state: "failed", reason: "timeout", acknowledged, sawUnavailable };
}

function bindServiceRestart(
  button,
  env = typeof window !== "undefined" ? window : globalThis,
) {
  if (!button) return;
  const label = button.querySelector(".btn-label");
  const original = label?.textContent || tr("settings.restart_services", "Restart services");
  const reboot = typeof document !== "undefined" ? document.querySelector("#reboot") : null;
  let active = false;

  const restore = (message) => {
    active = false;
    button.disabled = false;
    if (reboot && !reboot.dataset.serviceRestartLock) reboot.disabled = false;
    if (label) label.textContent = original;
    if (message && typeof env.toast === "function") env.toast(message);
  };

  button.addEventListener("click", () => {
    if (active) return;
    confirmDelete(
      button,
      async () => {
        active = true;
        button.disabled = true;
        if (reboot) {
          reboot.disabled = true;
          reboot.dataset.serviceRestartLock = "1";
        }
        const ui = {
          csrf: typeof csrfFromMeta === "function" ? csrfFromMeta() : "",
          waiting: (message) => {
            button.disabled = true;
            if (reboot) reboot.disabled = true;
            if (label) label.textContent = message;
          },
          fail: (message) => {
            if (reboot) delete reboot.dataset.serviceRestartLock;
            restore(message);
          },
          complete: (message, persisted) => {
            active = false;
            if (reboot) delete reboot.dataset.serviceRestartLock;
            if (!persisted) {
              button.disabled = false;
              if (reboot && !reboot.dataset.rebootLock) reboot.disabled = false;
              if (label) label.textContent = original;
              if (typeof env.toast === "function") env.toast(message);
              return;
            }
            env.location.assign("/settings");
          },
        };
        try {
          await observeServiceRestart(ui, env, recovery.DEFAULT_RECOVERY_MS);
        } catch {
          if (reboot) delete reboot.dataset.serviceRestartLock;
          restore(TIMEOUT_MESSAGE);
        }
      },
      tr("services.confirm_detail", "router services"),
      tr("services.confirm_message", "Click Restart services again to restart the router services."),
    );
  });
}

if (typeof document !== "undefined") {
  bindServiceRestart(document.querySelector("#restart-services"));
}

if (typeof module !== "undefined") {
  module.exports = {
    bindServiceRestart,
    completeStatus,
    health: recovery.health,
    observeServiceRestart,
    SUCCESS_MESSAGE,
    TIMEOUT_MESSAGE,
  };
}
})();
