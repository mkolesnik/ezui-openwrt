"""Wait helpers for slow server-backed saves."""

from __future__ import annotations

import time

from playwright.sync_api import Locator, Page
from tests.timeouts import BROWSER_TIMEOUT_S, E2E_NETWORK_TIMEOUT_MS


def wait_for_post_save(
    page: Page, submit: Locator, timeout_ms: int = E2E_NETWORK_TIMEOUT_MS
) -> None:
    """Click Save, surface HTTP failures immediately, then wait for refresh and unlock."""
    state: dict[str, object] = {
        "request": None,
        "response": None,
        "navigated": False,
        "snapshot": None,
    }

    def on_request(request) -> None:
        if state["request"] is None and request.method == "POST":
            state["request"] = request

    def on_response(response) -> None:
        if state["response"] is None and response.request.method == "POST":
            state["response"] = response

    def on_navigated(frame) -> None:
        if frame == page.main_frame:
            state["navigated"] = True

    page.on("request", on_request)
    page.on("response", on_response)
    page.on("framenavigated", on_navigated)
    try:
        submit.click()
        started = time.monotonic()
        deadline = started + timeout_ms / 1000
        while True:
            response = state["response"]
            if response is not None and response.status >= 400:
                try:
                    detail = response.text()[:500]
                except Exception:
                    detail = "<body unavailable>"
                raise AssertionError(
                    f"save failed HTTP {response.status}: {response.url} body={detail!r}"
                )
            if response is not None and state["navigated"]:
                break
            now = time.monotonic()
            if state["request"] is None and state["snapshot"] is None and now - started >= 0.5:
                try:
                    state["snapshot"] = submit.evaluate(
                        """el => {
                          const form = el.closest('form');
                          return {
                            formClass: form?.className || '',
                            formDataset: form ? {...form.dataset} : null,
                            disabled: !!el.disabled,
                            toasts: [...document.querySelectorAll('.toast')]
                              .map(t => t.textContent.trim()).filter(Boolean),
                          };
                        }"""
                    )
                except Exception as exc:
                    state["snapshot"] = f"unavailable: {exc!r}"
            request_timeout = BROWSER_TIMEOUT_S / 2
            if state["request"] is None and now - started >= request_timeout:
                raise AssertionError(
                    f"save click did not start a POST request within {request_timeout:g}s: "
                    f"snapshot={state['snapshot']!r}"
                )
            if now >= deadline:
                raise AssertionError(
                    f"save did not complete within {timeout_ms}ms: "
                    f"response={response!r} navigated={state['navigated']} "
                    f"requested={state['request'] is not None} snapshot={state['snapshot']!r}"
                )
            page.wait_for_timeout(25)
    finally:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
        page.remove_listener("framenavigated", on_navigated)
    page.wait_for_load_state("load", timeout=timeout_ms)
    page.wait_for_function(
        "() => !document.querySelector('form[data-submitting=\"1\"]')",
        timeout=timeout_ms,
    )
