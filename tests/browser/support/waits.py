"""Wait helpers for slow server-backed saves."""

from __future__ import annotations

from playwright.sync_api import Locator, Page


def wait_for_post_save(page: Page, submit: Locator, timeout_ms: int = 120_000) -> None:
    """Click a Save control and wait for the POST response / submit lock to finish."""
    with page.expect_response(
        lambda response: response.request.method == "POST", timeout=timeout_ms
    ) as pending:
        submit.click()
    response = pending.value
    assert response.status < 400, f"save failed HTTP {response.status}: {response.url}"
    page.wait_for_load_state("networkidle")
    page.wait_for_function(
        "() => !document.querySelector('form[data-submitting=\"1\"]')",
        timeout=timeout_ms,
    )
