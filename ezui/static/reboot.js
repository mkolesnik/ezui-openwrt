"use strict";

const recovery =
  typeof module !== "undefined" && module.exports
    ? require("./recovery.js")
    : window.ezuiRecovery;

const tr = (key, fallback) => (typeof t === "function" ? t(key) : fallback);
const SUCCESS_MESSAGE = tr("reboot.success", "Router restarted successfully.");
const WAITING_MESSAGE = tr("reboot.waiting", "Router restart accepted. Waiting for the new boot...");
const LOST_MESSAGE = tr("reboot.lost", "Restart request response was lost. Observing router recovery.");
const READINESS_MESSAGE = tr("reboot.readiness", "Could not verify router readiness. Check the router and retry.");
const TIMEOUT_MESSAGE = tr("reboot.timeout", "Router restart was not confirmed. Check the router and retry.");
const WRONG_ROUTER_MESSAGE = tr("common.wrong_router", "Could not verify the intended router. Check the router and retry.");

async function observeReboot(ui, env = window, budget = recovery.DEFAULT_RECOVERY_MS) {
  const controller = recovery.recoveryController(env, budget);
  let old;
  try {
    old = await recovery.readHealth(controller);
    if (!old.ready) throw new Error("not ready");
  } catch {
    controller.stop();
    ui.fail(READINESS_MESSAGE);
    return { state: "failed", reason: "initial-readiness" };
  }

  ui.waiting(WAITING_MESSAGE);
  let acknowledged = false;
  try {
    const body = new FormData();
    body.set("csrf", ui.csrf);
    const { response, value: result } = await controller.requestJson(
      "/settings/reboot",
      {
        method: "POST",
        body,
        credentials: "same-origin",
        redirect: "manual",
        headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
      },
      recovery.REQUEST_TIMEOUT_MS,
    );
    if (response.status !== 202 || !response.ok) throw new Error("restart rejected");
    if (
      result?.ok !== true ||
      result.pending !== true ||
      typeof result.boot !== "string" ||
      result.boot !== old.boot
    ) {
      const error = new Error("wrong router");
      error.kind = "wrong";
      throw error;
    }
    acknowledged = true;
  } catch (error) {
    if (
      error?.kind === "wrong" ||
      error?.kind === "invalid-body" ||
      error?.message === "restart rejected"
    ) {
      controller.stop();
      ui.fail(
        error.kind === "wrong" || error.kind === "invalid-body"
          ? WRONG_ROUTER_MESSAGE
          : READINESS_MESSAGE,
      );
      return { state: "failed", reason: "restart-rejected" };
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
        const persisted = recovery.queueCompletionNotice(env, SUCCESS_MESSAGE);
        ui.complete(SUCCESS_MESSAGE, persisted);
        return { state: "complete", acknowledged, sawUnavailable };
      }
    } catch (error) {
      if (error?.kind === "wrong") {
        controller.stop();
        ui.fail(WRONG_ROUTER_MESSAGE);
        return { state: "failed", reason: "wrong-router" };
      }
      sawUnavailable = true;
    }
    if (!(await controller.wait(500))) break;
  }
  controller.stop();
  ui.fail(TIMEOUT_MESSAGE);
  return { state: "failed", reason: "timeout", acknowledged, sawUnavailable };
}

function bindReboot(
  button,
  env = typeof window !== "undefined" ? window : globalThis,
) {
  if (!button) return;
  const label = button.querySelector(".btn-label");
  const original = label?.textContent || tr("settings.restart", "Restart");
  const services = typeof document !== "undefined" ? document.querySelector("#restart-services") : null;
  let active = false;

  const restore = (message) => {
    active = false;
    button.disabled = false;
    if (services) {
      delete services.dataset.rebootLock;
      if (!services.dataset.serviceRestartLock) services.disabled = false;
    }
    if (label) label.textContent = original;
    if (message && typeof env.toast === "function") env.toast(message);
  };

  button.addEventListener("click", () => {
    if (active) return;
    confirmDelete(
      button,
      async () => {
        active = true;
        if (services) {
          services.disabled = true;
          services.dataset.rebootLock = "1";
        }
        const ui = {
          csrf: typeof csrfFromMeta === "function" ? csrfFromMeta() : "",
          waiting: (message) => {
            button.disabled = true;
            if (services) services.disabled = true;
            if (label) label.textContent = message;
          },
          fail: restore,
          complete: (message, persisted) => {
            active = false;
            if (services) {
              delete services.dataset.rebootLock;
              if (!services.dataset.serviceRestartLock) services.disabled = false;
            }
            if (!persisted) {
              button.disabled = false;
              if (label) label.textContent = original;
              if (typeof env.toast === "function") env.toast(message);
              return;
            }
            env.location.assign("/settings");
          },
        };
        try {
          await observeReboot(ui, env);
        } catch {
          restore(TIMEOUT_MESSAGE);
        }
      },
      tr("reboot.confirm_detail", "the router"),
      tr("reboot.confirm_message", "Click Restart again to restart the router."),
    );
  });
}

if (typeof document !== "undefined") bindReboot(document.querySelector("#reboot"));

if (typeof module !== "undefined") {
  module.exports = {
    bindReboot,
    health: recovery.health,
    observeReboot,
    SUCCESS_MESSAGE,
    TIMEOUT_MESSAGE,
  };
}
