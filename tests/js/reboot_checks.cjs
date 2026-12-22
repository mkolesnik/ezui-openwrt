"use strict";

const assert = require("node:assert/strict");
const { bindReboot, observeReboot } = require("../../ezui/static/reboot.js");
const { recoveryController } = require("../../ezui/static/recovery.js");

const oldBoot = "old-boot";
const newBoot = "new-boot";

function ready(boot, value = true) {
  return { ok: true, ready: value, service: "ezui", boot };
}

function response(value, status = 200) {
  return { ok: status >= 200 && status < 400, status, json: async () => value };
}

async function scenario(handler, budget = 2500, sessionStorage = null) {
  let clock = 0;
  let serial = 0;
  let settled = false;
  const timers = new Map();
  const storage = new Map();
  const state = {
    requests: [], waits: [], failures: [], completions: [], fallbacks: [], navigation: [],
  };
  const env = {
    performance: { now: () => clock },
    setTimeout: (callback, delay) => {
      const id = ++serial;
      timers.set(id, { at: clock + delay, callback });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    sessionStorage: sessionStorage || {
      setItem: (key, value) => storage.set(key, value),
      getItem: (key) => storage.get(key) || null,
      removeItem: (key) => storage.delete(key),
    },
    location: { assign: (href) => state.navigation.push(href) },
    fetch: async (url, options) => {
      const request = { url, options };
      state.requests.push(request);
      return handler(request, state);
    },
  };
  const ui = {
    csrf: "csrf",
    waiting: (message) => state.waits.push(message),
    fail: (message) => state.failures.push(message),
    complete: (message, persisted) => {
      state.completions.push({ message, persisted });
      if (!persisted) state.fallbacks.push(message);
    },
  };
  const promise = observeReboot(ui, env, budget).finally(() => {
    settled = true;
  });
  for (let turns = 0; !settled && turns < 500; turns++) {
    for (let ticks = 0; ticks < 100; ticks++) await Promise.resolve();
    if (settled) break;
    const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
    assert.ok(next, "reboot observer has a bounded next action");
    timers.delete(next[0]);
    clock = next[1].at;
    next[1].callback();
  }
  assert.equal(settled, true, "reboot observer settles within finite timer steps");
  const result = await promise;
  assert.equal(timers.size, 0, "reboot observer leaves no timers");
  return { env, state, result, storage };
}

function accepted(request) {
  if (request.url === "/settings/reboot") return response({ ok: true, pending: true, boot: oldBoot }, 202);
  return null;
}

async function main() {
  let successfulPolls = 0;
  const successful = await scenario((request) => {
    if (request.url === "/healthz") {
      successfulPolls += 1;
      if (successfulPolls === 1) return response(ready(oldBoot));
      if (successfulPolls === 2) return response(ready(oldBoot));
      if (successfulPolls === 3) return response({ message: "router down" }, 503);
      return response(ready(newBoot));
    }
    return accepted(request);
  });
  assert.equal(successful.result.state, "complete");
  assert.equal(successful.state.completions.length, 1);
  assert.equal(successful.state.completions[0].persisted, true);
  assert.equal(successful.state.fallbacks.length, 0);
  assert.equal(successful.state.failures.length, 0);
  assert.equal(successful.state.navigation.length, 0, "observer leaves navigation to UI binding");
  assert.match(successful.storage.get("ezui-completion-notice"), /Router restarted successfully/);
  console.log("PASS reboot waits for down and new ready boot before one completion");

  let fastPolls = 0;
  const fast = await scenario((request) => {
    if (request.url === "/healthz") {
      fastPolls += 1;
      return response(ready(fastPolls === 1 ? oldBoot : newBoot));
    }
    return accepted(request);
  });
  assert.equal(fast.result.state, "complete");
  assert.equal(fast.state.completions.length, 1);
  console.log("PASS fast reboot accepts changed boot identity without sampled downtime");

  const stalledHealth = await scenario(
    (request) => {
      if (request.url === "/healthz") {
        return { ok: true, status: 200, json: () => new Promise(() => {}) };
      }
      return accepted(request);
    },
    1000,
  );
  assert.equal(stalledHealth.result.state, "failed");
  assert.equal(stalledHealth.state.completions.length, 0);
  assert.equal(stalledHealth.state.failures.length, 1);
  console.log("PASS stalled health body is bounded before reboot observation starts");

  let stalledActionPolls = 0;
  const stalledAction = await scenario(
    (request) => {
      if (request.url === "/healthz") {
        stalledActionPolls += 1;
        return response(ready(oldBoot));
      }
      if (request.url === "/settings/reboot") {
        return { ok: true, status: 202, json: () => new Promise(() => {}) };
      }
      return accepted(request);
    },
    1000,
  );
  assert.equal(stalledAction.result.state, "failed");
  assert.equal(stalledAction.state.completions.length, 0);
  assert.equal(stalledAction.state.failures.length, 1);
  assert.equal(stalledActionPolls, 1);
  console.log("PASS stalled reboot acknowledgement body is bounded without retrying");

  let malformedPolls = 0;
  const malformedAction = await scenario(
    (request) => {
      if (request.url === "/healthz") {
        malformedPolls += 1;
        return response(ready(oldBoot));
      }
      if (request.url === "/settings/reboot") {
        return { ok: true, status: 202, json: () => Promise.reject(new SyntaxError("bad json")) };
      }
      return accepted(request);
    },
    1500,
  );
  assert.equal(malformedAction.result.state, "failed");
  assert.equal(malformedAction.result.reason, "restart-rejected");
  assert.equal(malformedAction.state.completions.length, 0);
  assert.match(malformedAction.state.failures[0], /intended router/);
  assert.equal(malformedPolls, 1);
  console.log("PASS malformed reboot response is rejected as wrong-router");

  let streamPolls = 0;
  const streamAction = await scenario(
    (request) => {
      if (request.url === "/healthz") {
        streamPolls += 1;
        if (streamPolls === 1) return response(ready(oldBoot));
        if (streamPolls === 2) return response(ready(oldBoot));
        return response(ready(newBoot));
      }
      if (request.url === "/settings/reboot") {
        return { ok: true, status: 202, json: () => Promise.reject(new TypeError("body stream failed")) };
      }
      return accepted(request);
    },
    2500,
  );
  assert.equal(streamAction.result.state, "complete");
  assert.equal(streamAction.state.failures.length, 0);
  assert.match(streamAction.state.waits.at(-1), /response was lost/);
  assert.equal(
    streamAction.state.requests.filter((item) => item.url === "/settings/reboot").length,
    1,
  );
  console.log("PASS reboot body stream failure observes recovery without retrying");

  let notReadyPolls = 0;
  const notReady = await scenario((request) => {
    if (request.url === "/healthz") {
      notReadyPolls += 1;
      return response(
        notReadyPolls === 1 ? ready(oldBoot) : ready(newBoot, false),
      );
    }
    return accepted(request);
  }, 1800);
  assert.equal(notReady.result.state, "failed");
  assert.equal(notReady.state.completions.length, 0);
  assert.equal(notReady.state.failures.length, 1);
  assert.match(notReady.state.failures[0], /not confirmed/);
  console.log("PASS changed boot without readiness cannot complete");

  let sameBootPolls = 0;
  const sameBoot = await scenario((request) => {
    if (request.url === "/healthz") {
      sameBootPolls += 1;
      if (sameBootPolls === 1) return response(ready(oldBoot));
      throw new Error("temporary outage");
    }
    return accepted(request);
  }, 1200);
  assert.equal(sameBoot.result.state, "failed");
  assert.equal(sameBoot.state.completions.length, 0);
  assert.equal(sameBoot.state.failures.length, 1);
  console.log("PASS never-up recovery times out without a false success");

  let neverDownPolls = 0;
  const neverDown = await scenario((request) => {
    if (request.url === "/healthz") {
      neverDownPolls += 1;
      return response(ready(oldBoot));
    }
    return accepted(request);
  }, 1200);
  assert.equal(neverDown.result.state, "failed");
  assert.equal(neverDown.state.completions.length, 0);
  assert.equal(neverDown.state.failures.length, 1);
  console.log("PASS unchanged old ready boot never produces success");

  let wrongPolls = 0;
  const wrong = await scenario((request) => {
    if (request.url === "/healthz") {
      wrongPolls += 1;
      if (wrongPolls === 1) return response(ready(oldBoot));
      return response({ ok: true, ready: true, service: "other-router", boot: newBoot });
    }
    return accepted(request);
  });
  assert.equal(wrong.result.state, "failed");
  assert.equal(wrong.state.completions.length, 0);
  assert.match(wrong.state.failures[0], /intended router/);
  console.log("PASS wrong-router readiness is rejected with retry guidance");

  let lostPolls = 0;
  const lostAck = await scenario((request, state) => {
    if (request.url === "/settings/reboot") {
      state.lost = (state.lost || 0) + 1;
      throw new Error("response lost");
    }
    if (request.url === "/healthz") {
      lostPolls += 1;
      if (lostPolls === 1) return response(ready(oldBoot));
      if (lostPolls === 2) throw new Error("router down");
      return response(ready(newBoot));
    }
    return accepted(request);
  });
  assert.equal(lostAck.result.state, "complete");
  assert.equal(lostAck.state.requests.filter((item) => item.url === "/settings/reboot").length, 1);
  console.log("PASS lost reboot acknowledgement does not trigger a second request");

  const storageFailure = await scenario(
    (request) => {
      if (request.url === "/healthz") {
        storagePolls += 1;
        return response(ready(storagePolls === 1 ? oldBoot : newBoot));
      }
      return accepted(request);
    },
    2500,
    {
      setItem: () => { throw new Error("storage disabled"); },
    },
  );
  assert.equal(storageFailure.result.state, "complete");
  assert.equal(storageFailure.state.completions[0].persisted, false);
  assert.deepEqual(storageFailure.state.fallbacks, ["Router restarted successfully."]);
  console.log("PASS storage failure uses one immediate completion-toast fallback");

  const toasts = [];
  const navigations = [];
  let click;
  let bindingPolls = 0;
  const buttonLabel = { textContent: "Restart" };
  const button = {
    disabled: false,
    querySelector: () => buttonLabel,
    addEventListener: (_event, callback) => { click = callback; },
  };
  const bindingEnv = {
    performance: { now: () => Date.now() },
    setTimeout,
    clearTimeout,
    sessionStorage: { setItem: () => { throw new Error("storage disabled"); } },
    toast: (message) => toasts.push(message),
    location: { assign: (href) => navigations.push(href) },
    fetch: async (url) => {
      if (url === "/healthz") {
        bindingPolls += 1;
        return response(ready(bindingPolls === 1 ? oldBoot : newBoot));
      }
      return response({ ok: true, pending: true, boot: oldBoot }, 202);
    },
  };
  const previousConfirm = global.confirmDelete;
  global.confirmDelete = (_button, action) => action();
  try {
    bindReboot(button, bindingEnv);
    click();
    await new Promise((resolve) => setImmediate(resolve));
  } finally {
    global.confirmDelete = previousConfirm;
  }
  assert.deepEqual(toasts, ["Router restarted successfully."]);
  assert.deepEqual(navigations, []);
  assert.equal(button.disabled, false);
  assert.equal(buttonLabel.textContent, "Restart");
  console.log("PASS reboot binding falls back to one immediate toast when storage fails");

  assert.equal(typeof lostAck.result.acknowledged, "boolean");

  let clock = 0;
  let serial = 0;
  const timers = new Map();
  const controller = recoveryController(
    {
      performance: { now: () => clock },
      setTimeout: (callback, delay) => {
        const id = ++serial;
        timers.set(id, { callback, at: clock + delay });
        return id;
      },
      clearTimeout: (id) => timers.delete(id),
    },
    1000,
  );
  const waiting = controller.wait(500);
  controller.stop();
  assert.equal(await waiting, false);
  assert.equal(timers.size, 0);
  console.log("PASS timer cancellation clears pending recovery waits");
}

let storagePolls = 0;

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
