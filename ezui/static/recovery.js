"use strict";

(function () {
const DEFAULT_RECOVERY_MS = 90000;
const REQUEST_TIMEOUT_MS = 2000;
const NOTICE_KEY = "ezui-completion-notice";

function clock(env) {
  return env.performance && typeof env.performance.now === "function"
    ? env.performance.now()
    : Date.now();
}

function recoveryController(env = window, budget = DEFAULT_RECOVERY_MS) {
  const started = clock(env);
  const deadline = started + budget;
  const requests = new Set();
  const timers = new Map();
  let stopped = false;

  function remaining() {
    return Math.max(0, deadline - clock(env));
  }

  function beginRequest(url, options, timeout, allowStopped) {
    const available = allowStopped ? timeout : Math.min(timeout, remaining());
    if (available <= 0 || (stopped && !allowStopped)) {
      throw new Error("expired");
    }
    const controller = new AbortController();
    requests.add(controller);
    let rejectTimeout;
    const timeoutPromise = new Promise((_resolve, reject) => {
      rejectTimeout = reject;
    });
    const timer = env.setTimeout(() => {
      controller.abort();
      rejectTimeout(new Error("timeout"));
    }, available);
    timers.set(timer, { cancel: () => rejectTimeout(new Error("cancelled")) });
    const fetchPromise = Promise.resolve().then(() =>
      env.fetch(url, { ...options, signal: controller.signal }),
    );
    return {
      fetchPromise,
      timeoutPromise,
      cleanup: () => {
        env.clearTimeout(timer);
        timers.delete(timer);
        requests.delete(controller);
      },
    };
  }

  async function requestJson(url, options = {}, timeout = REQUEST_TIMEOUT_MS, allowStopped = false) {
    let operation;
    try {
      operation = beginRequest(url, options, timeout, allowStopped);
    } catch (error) {
      return Promise.reject(error);
    }
    try {
      const response = await Promise.race([operation.fetchPromise, operation.timeoutPromise]);
      if (!response.ok) {
        if (!allowStopped && remaining() <= 0) throw new Error("expired");
        return { response, value: undefined };
      }
      let value;
      try {
        value = await Promise.race([
          Promise.resolve().then(() => response.json()),
          operation.timeoutPromise,
        ]);
      } catch (error) {
        if (error?.message === "timeout" || error?.message === "cancelled") throw error;
        if (!(error instanceof SyntaxError) && error?.name !== "SyntaxError") throw error;
        const invalid = new Error("invalid response");
        invalid.kind = "invalid-body";
        invalid.cause = error;
        throw invalid;
      }
      if (!allowStopped && remaining() <= 0) throw new Error("expired");
      return { response, value };
    } finally {
      operation.cleanup();
    }
  }

  function wait(delay) {
    const available = Math.min(delay, remaining());
    if (available <= 0 || stopped) return Promise.resolve(false);
    return new Promise((resolve) => {
      const timer = env.setTimeout(() => {
        timers.delete(timer);
        resolve(true);
      }, available);
      timers.set(timer, { cancel: () => resolve(false) });
    });
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    requests.forEach((controller) => controller.abort());
    requests.clear();
    timers.forEach((entry, timer) => {
      env.clearTimeout(timer);
      entry.cancel();
    });
    timers.clear();
  }

  return {
    deadline,
    expired: () => clock(env) >= deadline,
    remaining,
    requestJson,
    wait,
    stop,
    get stopped() {
      return stopped;
    },
  };
}

function queueCompletionNotice(env, message) {
  if (typeof message !== "string" || !message || message.length > 240) return false;
  try {
    const storage = env.sessionStorage;
    if (!storage || typeof storage.setItem !== "function") return false;
    storage.setItem(NOTICE_KEY, JSON.stringify({ message }));
    return true;
  } catch {
    // Private browsing and disabled storage must not block recovery navigation.
    return false;
  }
}

function consumeCompletionNotice(env, notify) {
  let raw;
  try {
    raw = env.sessionStorage?.getItem(NOTICE_KEY);
    env.sessionStorage?.removeItem(NOTICE_KEY);
  } catch {
    return "";
  }
  if (!raw) return "";
  try {
    const value = JSON.parse(raw);
    if (typeof value?.message !== "string" || !value.message || value.message.length > 240) {
      return "";
    }
    if (typeof notify === "function") notify(value.message);
    return value.message;
  } catch {
    return "";
  }
}

function health(value) {
  if (
    !value ||
    value.ok !== true ||
    value.service !== "ezui" ||
    typeof value.boot !== "string" ||
    !value.boot ||
    typeof value.ready !== "boolean"
  ) {
    const error = new Error("wrong router");
    error.kind = "wrong";
    throw error;
  }
  return { boot: value.boot, ready: value.ready };
}

async function readHealth(controller, allowStopped = false) {
  let response;
  let value;
  try {
    ({ response, value } = await controller.requestJson(
      "/healthz",
      {
        method: "GET",
        credentials: "same-origin",
        redirect: "error",
        cache: "no-store",
        headers: { Accept: "application/json" },
      },
      REQUEST_TIMEOUT_MS,
      allowStopped,
    ));
  } catch (error) {
    if (error?.kind === "invalid-body") {
      const wrong = new Error("wrong router");
      wrong.kind = "wrong";
      wrong.cause = error;
      throw wrong;
    }
    throw error;
  }
  if (!response.ok) throw new Error("unavailable");
  return health(value);
}

const recoveryApi = {
  DEFAULT_RECOVERY_MS,
  REQUEST_TIMEOUT_MS,
  consumeCompletionNotice,
  health,
  queueCompletionNotice,
  readHealth,
  recoveryController,
};

if (typeof window !== "undefined") window.ezuiRecovery = recoveryApi;

if (typeof window !== "undefined" && typeof document !== "undefined") {
  consumeCompletionNotice(window, (message) => {
    if (typeof window.toast === "function") window.toast(message);
  });
}

if (typeof module !== "undefined") {
  module.exports = recoveryApi;
}
})();
