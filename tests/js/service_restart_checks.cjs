"use strict";

const assert = require("node:assert/strict");
const { observeServiceRestart, bindServiceRestart, SUCCESS_MESSAGE } = require(
  "../../ezui/static/service-restart.js",
);

const oldBoot = "old-boot";
const newBoot = "new-boot";
const operation = "a".repeat(32);
const services = ["network", "firewall", "dnsmasq", "dropbear", "uhttpd", "ezui"];

function response(value, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => value };
}

function health(boot, ready = true) {
  return { ok: true, ready, service: "ezui", boot };
}

function status(id, state, boot = oldBoot, complete = false) {
  return {
    ok: true,
    id,
    state,
    boot,
    services,
    completed: complete ? [...services] : [],
    current: "",
    readiness: complete
      ? { network: true, firewall: true, dnsmasq: true, ssh: true, uhttpd: true, ezui: true }
      : {},
    evidence: complete ? { ezui_pid_changed: true } : {},
    error: "",
  };
}

function accepted(request) {
  const body = request.options.body;
  return response(
    {
      ok: true,
      pending: true,
      operation: body.get("operation"),
      boot: oldBoot,
      capability: body.get("capability"),
    },
    202,
  );
}

async function scenario(handler, budget = 3000) {
  let clock = 0;
  let serial = 0;
  let settled = false;
  const timers = new Map();
  const requests = [];
  const state = { waits: [], failures: [], completions: [] };
  const env = {
    performance: { now: () => clock },
    setTimeout: (callback, delay) => {
      const id = ++serial;
      timers.set(id, { at: clock + delay, callback });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    sessionStorage: {
      setItem: () => {},
      getItem: () => null,
      removeItem: () => {},
    },
    location: { assign: () => {} },
    fetch: async (url, options) => {
      const request = { url, options };
      requests.push(request);
      return handler(request, state);
    },
  };
  const ui = {
    csrf: "csrf",
    waiting: (message) => state.waits.push(message),
    fail: (message) => state.failures.push(message),
    complete: (message, persisted) => state.completions.push({ message, persisted }),
  };
  const promise = observeServiceRestart(ui, env, budget).finally(() => {
    settled = true;
  });
  for (let turns = 0; !settled && turns < 500; turns += 1) {
    for (let ticks = 0; ticks < 100; ticks += 1) await Promise.resolve();
    if (settled) break;
    const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
    assert.ok(next, "service observer has a bounded next action");
    timers.delete(next[0]);
    clock = next[1].at;
    next[1].callback();
  }
  assert.equal(settled, true, "service observer settles within finite timer steps");
  const result = await promise;
  assert.equal(timers.size, 0, "service observer leaves no timers");
  return { requests, result, state };
}

async function main() {
  let healthPolls = 0;
  let statusPolls = 0;
  let successfulCapability = "";
  const successful = await scenario((request) => {
    if (request.url === "/healthz") {
      healthPolls += 1;
      if (healthPolls === 3) return response({ unavailable: true }, 503);
      return response(healthPolls < 4 ? health(oldBoot) : health(oldBoot));
    }
    if (request.url.startsWith("/settings/services/status.json")) {
      statusPolls += 1;
      const requested = new URL(request.url, "http://router").searchParams.get("operation");
      return response(
        status(requested, statusPolls < 3 ? "running" : "complete", oldBoot, statusPolls >= 3),
      );
    }
    if (request.url === "/settings/services/restart") {
      successfulCapability = request.options.body.get("capability");
      return accepted(request);
    }
    throw new Error(`unexpected request ${request.url}`);
  });
  assert.equal(successful.result.state, "complete");
  assert.equal(successful.state.completions.length, 1);
  assert.equal(successful.state.completions[0].message, SUCCESS_MESSAGE);
  assert.equal(successful.state.completions[0].persisted, false);
  assert.equal(successful.state.failures.length, 0);
  assert.equal(
    successful.requests.find((item) => item.url.includes("operation=")).options.headers[
      "X-EZUI-Service-Token"
    ],
    successfulCapability,
  );
  assert.equal(
    successful.requests.filter(
      (item) =>
        item.url.startsWith("/settings/services/status.json") &&
        !item.url.includes("operation="),
    ).length,
    0,
    "service observer does not fetch a baseline status",
  );
  assert.equal(
    successful.requests.filter((item) => item.url === "/settings/services/restart").length,
    1,
  );
  console.log("PASS service restart waits for complete stack evidence");

  const between = await scenario((request) => {
    if (request.url === "/healthz") return response(health(oldBoot));
    if (request.url.startsWith("/settings/services/status.json")) {
      const requested = new URL(request.url, "http://router").searchParams.get("operation");
      return response(status(requested, "complete", oldBoot, true));
    }
    if (request.url === "/settings/services/restart") return accepted(request);
    throw new Error(`unexpected request ${request.url}`);
  });
  assert.equal(between.result.state, "complete");
  assert.equal(between.result.sawUnavailable, false);
  assert.equal(between.state.completions.length, 1);
  console.log("PASS complete-between-polls succeeds without observed downtime");

  const mismatched = await scenario((request) => {
    if (request.url === "/healthz") return response(health(oldBoot));
    if (request.url.startsWith("/settings/services/status.json")) {
      return response(status("b".repeat(32), "complete", oldBoot, true));
    }
    if (request.url === "/settings/services/restart") return accepted(request);
    throw new Error(`unexpected request ${request.url}`);
  }, 2000);
  assert.equal(mismatched.result.state, "failed");
  assert.equal(mismatched.result.reason, "timeout");
  assert.equal(mismatched.state.completions.length, 0);
  console.log("PASS mismatched completed operation is not accepted");

  const failed = await scenario((request) => {
    if (request.url === "/healthz") return response(health(oldBoot));
    if (request.url.startsWith("/settings/services/status.json")) {
      const requested = new URL(request.url, "http://router").searchParams.get("operation");
      return response({ ...status(requested, "failed"), error: "Service restart failed." });
    }
    if (request.url === "/settings/services/restart") {
      return accepted(request);
    }
    throw new Error(`unexpected request ${request.url}`);
  }, 2000);
  assert.equal(failed.result.state, "failed");
  assert.equal(failed.state.completions.length, 0);
  assert.match(failed.state.failures[0], /Service restart failed/);
  console.log("PASS service failure never produces completion toast");

  let lostHealth = 0;
  let lostOperation = "";
  const lost = await scenario((request) => {
    if (request.url === "/healthz") {
      lostHealth += 1;
      return response(lostHealth === 2 ? { unavailable: true } : health(oldBoot), lostHealth === 2 ? 503 : 200);
    }
    if (request.url.startsWith("/settings/services/status.json")) {
      return response(status(lostOperation, "complete", oldBoot, true));
    }
    if (request.url === "/settings/services/restart") {
      lostOperation = request.options.body.get("operation");
      throw new Error("response lost");
    }
    throw new Error(`unexpected request ${request.url}`);
  });
  assert.equal(lost.result.state, "complete");
  assert.equal(lost.state.completions.length, 1);
  assert.equal(
    lost.requests.filter((item) => item.url === "/settings/services/restart").length,
    1,
  );
  console.log("PASS lost service acknowledgement observes one durable operation");

  let rebootHealth = 0;
  const rebooted = await scenario((request) => {
    if (request.url === "/healthz") {
      rebootHealth += 1;
      return response(health(rebootHealth === 1 ? oldBoot : newBoot));
    }
    if (request.url.startsWith("/settings/services/status.json")) return response(status("", "idle", ""));
    if (request.url === "/settings/services/restart") {
      return accepted(request);
    }
    throw new Error(`unexpected request ${request.url}`);
  }, 2000);
  assert.equal(rebooted.result.state, "failed");
  assert.equal(rebooted.result.reason, "boot-changed");
  assert.equal(rebooted.state.completions.length, 0);
  console.log("PASS machine reboot is not a service-restart success");

  let click;
  const label = { textContent: "Restart services" };
  const button = {
    disabled: false,
    dataset: {},
    querySelector: () => label,
    addEventListener: (_event, callback) => {
      click = callback;
    },
  };
  let bindingHealth = 0;
  const env = {
    performance: { now: () => Date.now() },
    setTimeout,
    clearTimeout,
    sessionStorage: { setItem: () => { throw new Error("disabled"); } },
    toast: (message) => assert.equal(message, SUCCESS_MESSAGE),
    location: { assign: () => assert.fail("storage failure should keep page usable") },
    fetch: async (url, options) => {
      if (url === "/healthz") {
        bindingHealth += 1;
        return bindingHealth === 2 ? response({ unavailable: true }, 503) : response(health(oldBoot));
      }
      if (url.startsWith("/settings/services/status.json")) {
        const requested = new URL(url, "http://router").searchParams.get("operation") || operation;
        return response(status(requested, "complete", oldBoot, true));
      }
      return accepted({ options });
    },
  };
  const previousConfirm = global.confirmDelete;
  global.confirmDelete = (_button, action) => action();
  try {
    bindServiceRestart(button, env);
    click();
    await new Promise((resolve) => setImmediate(resolve));
  } finally {
    global.confirmDelete = previousConfirm;
  }
  assert.equal(button.disabled, false);
  assert.equal(label.textContent, "Restart services");
  console.log("PASS service binding recovers controls when storage is unavailable");
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
