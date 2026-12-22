"use strict";

const assert = require("node:assert/strict");
const { reconnectRouter } = require("../../ezui/static/reconnect.js");
const data = {
  id: "a".repeat(32), proof: "expected-proof", capability: "private-confirmation",
  target: "http://new-router", original: "http://old-router", address: "10.20.0.2",
};

async function scenario(handler, settings = data) {
  let clock = 0;
  let serial = 0;
  let settled = false;
  const timers = new Map();
  const state = { requests: [], navigation: [], messages: [], retry: null };
  const env = {
    performance: { now: () => clock },
    setTimeout: (callback, delay) => {
      const id = ++serial;
      timers.set(id, { at: clock + delay, callback });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    location: { assign: (href) => state.navigation.push({ href, at: clock }) },
    fetch: async (url, options) => {
      const body = typeof options.body === "string" ? JSON.parse(options.body) : null;
      const request = { url, options, body, at: clock };
      state.requests.push(request);
      return handler(request, state);
    },
  };
  const ui = {
    csrf: "test-csrf", message: (text) => state.messages.push(text),
    retry: (callback) => { state.retry = callback; }, link: (href) => { state.link = href; },
  };
  const promise = reconnectRouter(settings, ui, env).finally(() => { settled = true; });
  for (let turns = 0; !settled && turns < 1000; turns++) {
    for (let ticks = 0; ticks < 100; ticks++) await Promise.resolve();
    if (settled) break;
    const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
    assert.ok(next, "pending controller has a bounded next action");
    timers.delete(next[0]);
    clock = next[1].at;
    next[1].callback();
  }
  assert.equal(settled, true, "controller settles within finite timer steps");
  await promise;
  assert.equal(timers.size, 0, "completed controller leaves no timers");
  return state;
}

const response = (value) => ({ ok: true, json: async () => value });
const proof = { id: data.id, proof: data.proof, address: data.address, state: "awaiting" };
const outcome = (state) => response({ id: data.id, proof: data.proof, state });

async function main() {
  const success = await scenario(({ url, options }) => {
    if (url.endsWith("/activate")) return response({});
    assert.equal(options.credentials, "omit");
    if (url.endsWith("/probe")) return response(proof);
    return outcome("confirmed");
  });
  assert.deepEqual(success.navigation.map((item) => item.href), [data.target + "/network"]);
  assert.equal(success.requests[1].body.capability, undefined);
  assert.equal(success.requests[2].body.capability, data.capability);
  console.log("PASS verified probe precedes credentialless confirmation/navigation");

  const wrong = await scenario(({ url, body }) => {
    if (url.endsWith("/activate")) return response({});
    if (url.startsWith(data.target)) {
      assert.equal(body.capability, undefined, "wrong router never receives capability");
      return response({ ...proof, proof: "wrong-router" });
    }
    return outcome("rolled_back");
  });
  assert.equal(wrong.navigation[0].href, data.original + "/network");
  assert.equal(wrong.navigation[0].at, 90000);
  assert.ok(wrong.requests.filter((item) => item.url.startsWith(data.target)).every((item) => item.at < 90000));
  console.log("PASS wrong router cannot receive capability and90s recovery verifies original outcome");

  let confirmed = false;
  const lost = await scenario(({ url }) => {
    if (url.endsWith("/activate")) throw new Error("lost activation response");
    if (url.endsWith("/probe")) return response(proof);
    if (url.endsWith("/confirm")) {
      confirmed = true;
      throw new Error("lost confirmation response");
    }
    assert.equal(confirmed, true);
    return outcome("confirmed");
  });
  assert.deepEqual(lost.navigation.map((item) => item.href), [data.target + "/network"]);
  console.log("PASS lost activation/ack responses resolve authoritative capability status");

  const hanging = await scenario(({ url, options }) => {
    if (url.endsWith("/activate")) return response({});
    if (url.startsWith(data.target)) {
      return new Promise((_resolve, reject) => {
        options.signal.addEventListener("abort", () => reject(new Error("bounded abort")), { once: true });
      });
    }
    return outcome("rolled_back");
  });
  assert.equal(hanging.navigation[0].href, data.original + "/network");
  assert.ok(hanging.navigation[0].at <= 90000);
  console.log("PASS hanging requests abort within overall deadline");

  const unavailable = await scenario(({ url }) => {
    if (url.endsWith("/activate")) return response({});
    throw new Error("unreachable");
  });
  assert.deepEqual(unavailable.navigation, []);
  assert.equal(typeof unavailable.retry, "function");
  assert.match(unavailable.messages.at(-1), /Could not verify/);
  console.log("PASS unverifiable rollback exposes retry without false success");

  const prefix = { ...data, original: "http://router.lan:8088", target: "http://10.20.0.1", address: "10.20.0.1" };
  const hostname = await scenario(({ url }) => {
    if (url.endsWith("/activate")) return response({});
    if (url.endsWith("/probe")) return response({ ...proof, address: prefix.address });
    return outcome("confirmed");
  }, prefix);
  assert.deepEqual(hostname.navigation.map((item) => item.href), [prefix.target + "/network"]);
  console.log("PASS hostname-port original origin supports same-IP prefix reconnect target");
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
