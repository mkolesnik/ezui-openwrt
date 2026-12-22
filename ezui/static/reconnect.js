"use strict";

const recovery =
  typeof module !== "undefined" && module.exports
    ? require("./recovery.js")
    : window.ezuiRecovery;
const tr = (key, fallback) => (typeof t === "function" ? t(key) : fallback);

async function reconnectRouter(data, ui, env = window) {
  const probeController = recovery.recoveryController(env);
  let finished = false;
  let verified = false;
  const stop = () => {
    finished = true;
    probeController.stop();
  };
  async function post(origin, path, body, allowRecovery = false) {
    if (finished && !allowRecovery) throw new Error("expired");
    const { response, value } = await probeController.requestJson(
      origin + path,
      {
        method: "POST", credentials: "omit", redirect: "error", cache: "no-store",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      },
      allowRecovery ? 2000 : recovery.REQUEST_TIMEOUT_MS,
      allowRecovery,
    );
    if (!response.ok) throw new Error("unavailable");
    if (!allowRecovery && (finished || probeController.expired())) throw new Error("expired");
    return value;
  }
  function matching(value) {
    return value.id === data.id && value.proof === data.proof;
  }
  const authorization = { id: data.id, capability: data.capability };
  async function inspect(origin, allowRecovery = false) {
    const value = await post(origin, "/network/reconnect/status", authorization, allowRecovery);
    if (!matching(value)) throw new Error("wrong router");
    return value;
  }
  function complete(origin, message) {
    stop();
    ui.message(message);
    env.location.assign(origin + "/network");
  }
  async function recover() {
    stop();
    try {
      const value = await inspect(data.original, true);
      if (value.state === "rolled_back") {
        complete(data.original, tr("reconnect.previous_restored", "Previous IP address restored. You may need to log in again."));
        return;
      }
      if (value.state === "confirmed") {
        ui.message(tr("reconnect.new_confirmed", "New IP address was confirmed. Open the new IP address and log in again."));
        ui.link(data.target + "/network");
        return;
      }
    } catch {
      // A failed request cannot establish that rollback succeeded.
    }
    ui.message(tr("reconnect.verify_failed", "Could not verify router recovery. Reconnect to your network, then retry the previous IP address."));
    ui.retry(recover);
  }
  try {
    const form = new FormData();
    form.set("csrf", ui.csrf);
    const activationController = new AbortController();
    const timer = env.setTimeout(() => activationController.abort(), 2000);
    try {
      await env.fetch("/network/reconnect/" + data.id + "/activate", {
        method: "POST", credentials: "same-origin", redirect: "error",
        body: form, signal: activationController.signal,
      });
    } catch {
      // Lost activation response can still mean backend is applying the change.
    } finally {
      env.clearTimeout(timer);
    }
    while (!probeController.expired() && !finished) {
      try {
        const value = await post(data.target, "/network/reconnect/probe", { id: data.id });
        if (!matching(value) || value.address !== data.address || value.state !== "awaiting") {
          throw new Error("wrong router");
        }
        verified = true;
        try {
          const confirmed = await post(data.target, "/network/reconnect/confirm", authorization);
          if (matching(confirmed) && confirmed.state === "confirmed") {
            complete(data.target, tr("reconnect.confirmed_relogin", "New IP address confirmed. You may need to log in again."));
            return;
          }
        } catch {
          const status = await inspect(data.target);
          if (status.state === "confirmed") {
            complete(data.target, tr("reconnect.confirmed_relogin", "New IP address confirmed. You may need to log in again."));
            return;
          }
        }
      } catch {
        // Keep the probe controller available through failed confirmation.
        if (verified && !probeController.expired()) {
          try {
            const status = await inspect(data.target);
            if (status.state === "confirmed") {
              complete(data.target, tr("reconnect.confirmed_relogin", "New IP address confirmed. You may need to log in again."));
              return;
            }
          } catch {
            // Retry only within original activation budget.
          }
        }
      }
      if (!probeController.expired()) await probeController.wait(500);
    }
  } finally {
    if (!finished) await recover();
  }
}

if (typeof document !== "undefined") {
  const element = document.getElementById("reconnect-data");
  if (element) {
    const message = document.querySelector("[data-reconnect-message]");
    const retry = document.querySelector("[data-reconnect-retry]");
    const link = document.querySelector("[data-reconnect-original]");
    reconnectRouter(JSON.parse(element.textContent), {
      csrf: document.querySelector('[name="csrf"]').value,
      message: (text) => { message.textContent = text; },
      retry: (action) => { retry.hidden = false; retry.onclick = action; },
      link: (href) => { link.href = href; link.hidden = false; link.textContent = tr("reconnect.open_confirmed", "Open confirmed router IP address"); },
    });
  }
}
if (typeof module !== "undefined") module.exports = { reconnectRouter };
