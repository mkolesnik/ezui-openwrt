"""Saved-state retry UI; faults never stop a lab service or replay a restore."""

import json
import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from tests.browser.steps.network_lifecycle_steps import (
    _blank_form,
    _click_add_network,
    _fill_blank_address,
)
from tests.browser.support import lab_router, network_env
from tests.browser.support.navigation import goto
from tests.timeouts import E2E_NETWORK_TIMEOUT_MS


def _accept_failure(ezui, status):
    expected = {"kind": "http_resource" if status else "console", "status": status, "path": "other"}
    assert all(row == expected for row in ezui.console.metadata)
    assert len(ezui.console.errors) == len(ezui.console.metadata) <= 1
    ezui.console._errors.clear()
    ezui.console._metadata.clear()


@pytest.mark.browser
@pytest.mark.slow
def test_saved_network_failure_retains_draft_and_applies_without_duplicate_create(
    ezui, sweep_lab_resources
):
    goto(ezui.page, ezui.config, "/network")
    assert "btestnet" not in lab_router.uci_sections("network")
    _click_add_network(ezui)
    form = _blank_form(ezui)
    form.locator("[data-net-name-input]").fill("btestnet")
    network_env.open_advanced(form)
    form.locator("[data-vlan]").uncheck()
    _fill_blank_address(form)
    creates = []
    retry_fields = []

    def saved_failure(route):
        upstream = route.fetch()
        assert upstream.status == 200 and upstream.json()["ok"] is True
        creates.append("btestnet")
        route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": False,
                    "saved": True,
                    "error": "Network saved, but application failed.",
                    "retry": "/network/actions/apply",
                    "inspect": "/network",
                }
            ),
        )

    def retry(route):
        retry_fields.append(re.findall(r'name="([^"]+)"', route.request.post_data or ""))
        if len(retry_fields) == 1:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": False,
                        "saved": False,
                        "error": "Foreign state requires inspection.",
                        "inspect": "/network",
                    }
                ),
            )
        else:
            route.continue_()

    ezui.page.route("**/network/add", saved_failure)
    ezui.page.route("**/network/actions/apply", retry)
    try:
        with ezui.page.expect_response(
            lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/network/add"
        ) as response:
            form.locator("[data-draft-save]").click()
        assert response.value.status == 503
        expect(form.get_by_role("button", name="Retry application", exact=True)).to_be_visible()
        expect(form.locator("[data-net-name-input]")).to_have_value("btestnet")
        expect(form.locator("[data-net-name-input]")).to_be_enabled()
        expect(form.locator("[data-draft-save]")).to_be_disabled()
        assert form.get_attribute("data-application-pending") is not None
        assert creates == ["btestnet"]
        assert lab_router.uci_sections("network")["btestnet"][".type"] == "interface"
        _accept_failure(ezui, 503)
        with ezui.page.expect_response(
            lambda r: urlsplit(r.url).path == "/network/actions/apply",
            timeout=E2E_NETWORK_TIMEOUT_MS,
        ) as applied:
            form.get_by_role("button", name="Retry application", exact=True).click()
        assert applied.value.status == 503
        expect(form.locator("[data-draft-save]")).to_be_disabled()
        expect(form.locator("[data-net-name-input]")).to_have_value("btestnet")
        assert form.get_attribute("data-application-pending") is not None
        assert creates == ["btestnet"]
        _accept_failure(ezui, 503)
        with ezui.page.expect_response(
            lambda r: urlsplit(r.url).path == "/network/actions/apply",
            timeout=E2E_NETWORK_TIMEOUT_MS,
        ) as recovered:
            form.get_by_role("button", name="Retry application", exact=True).click()
        assert recovered.value.status == 200
        expect(ezui.page.locator("form#btestnet")).to_be_visible(timeout=E2E_NETWORK_TIMEOUT_MS)
        assert retry_fields == [["csrf"], ["csrf"]] and creates == ["btestnet"]
        assert list(name for name in lab_router.uci_sections("network") if name == "btestnet") == [
            "btestnet"
        ]
    finally:
        ezui.page.unroute("**/network/add", saved_failure)
        ezui.page.unroute("**/network/actions/apply", retry)


@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.parametrize("outcome", ["saved", "unknown", "recovery", "rejected"])
def test_restore_outcome_never_replays_archive_and_known_rejection_stays_editable(ezui, outcome):
    goto(ezui.page, ezui.config, "/settings")
    uploads = []
    retry_fields = []

    def restore(route):
        uploads.append("intercepted upload")
        if outcome == "unknown":
            route.abort()
        elif outcome == "rejected" and len(uploads) == 1:
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"ok": False, "error": "Invalid archive"}),
            )
        elif outcome == "rejected":
            route.fulfill(
                status=202,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "pending": True,
                        "message": "Application and restart requested; completion not confirmed.",
                    }
                ),
            )
        else:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": False,
                        "saved": True,
                        "recovery_incomplete": outcome == "recovery",
                        "error": "Recovery incomplete; inspect current settings."
                        if outcome == "recovery"
                        else "Restore saved, but application failed.",
                        "retry": None if outcome == "recovery" else "/settings/restore/apply",
                        "inspect": "/settings",
                    }
                ),
            )

    def apply(route):
        retry_fields.append(re.findall(r'name="([^"]+)"', route.request.post_data or ""))
        if len(retry_fields) == 1:
            route.fulfill(
                status=503,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": False,
                        "saved": False,
                        "error": "Foreign state requires inspection.",
                        "inspect": "/settings",
                    }
                ),
            )
        else:
            route.fulfill(
                status=202,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "pending": True,
                        "message": "Restart requested; completion not confirmed.",
                        "redirect": "/settings",
                    }
                ),
            )

    ezui.page.route("**/settings/restore", restore)
    ezui.page.route("**/settings/restore/apply", apply)
    try:
        file = ezui.page.locator("#backup-file")
        button = ezui.page.locator("#backup-restore")
        file.set_input_files(
            {
                "name": "isolated.tar.gz",
                "mimeType": "application/gzip",
                "buffer": b"intercepted test archive",
            }
        )
        button.click()
        button.click()
        if outcome == "rejected":
            expect(ezui.page.get_by_text("Invalid archive", exact=True)).to_be_visible()
            expect(button).to_be_enabled()
            expect(file).to_be_enabled()
            _accept_failure(ezui, 400)
            button.click()
            button.click()
        notice = ezui.page.locator("[data-restore-outcome]")
        expect(notice).to_be_visible()
        expect(button).to_be_disabled()
        expect(file).to_be_disabled()
        assert file.input_value() == ""
        if outcome != "rejected":
            _accept_failure(ezui, None if outcome == "unknown" else 503)
        before = list(uploads)
        button.evaluate("button => button.click()")
        assert uploads == before
        expect(
            notice.get_by_role("link", name="Reload to inspect current settings")
        ).to_be_visible()
        retry = notice.get_by_role("button", name="Retry current saved application")
        if outcome == "saved":
            expect(retry).to_be_visible()
            with ezui.page.expect_response(
                lambda r: urlsplit(r.url).path == "/settings/restore/apply"
            ) as applied:
                retry.click()
            assert applied.value.status == 503
            expect(button).to_be_disabled()
            expect(file).to_be_disabled()
            button.evaluate("button => button.click()")
            assert uploads == before
            _accept_failure(ezui, 503)
            with ezui.page.expect_response(
                lambda r: urlsplit(r.url).path == "/settings/restore/apply"
            ) as recovered:
                notice.get_by_role("button", name="Retry application", exact=True).click()
            assert recovered.value.status == 202 and retry_fields == [["csrf"], ["csrf"]]
            expect(ezui.page.locator("[data-restore-outcome]")).to_have_count(0)
            expect(ezui.page.locator("#backup-restore")).to_be_visible()
            assert uploads == before
        else:
            expect(retry).to_have_count(0)
            assert retry_fields == []
    finally:
        ezui.page.unroute("**/settings/restore", restore)
        ezui.page.unroute("**/settings/restore/apply", apply)


@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_adblock
def test_adblock_failed_outcome_toasts_and_restart_locks_actions_when_off(ezui):
    state = {"application": "failed", "runtime": "off", "restarts": 0}

    def status(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "enabled": False,
                    "domains": "0",
                    "paused": False,
                    "restarting": state["application"] == "pending",
                    "runtime": state["runtime"],
                    "application": {
                        "state": state["application"],
                        "error": "Saved settings could not be applied. Use Restart to retry."
                        if state["application"] == "failed"
                        else "",
                    },
                }
            ),
        )

    def restart(route):
        state["restarts"] += 1
        state.update(application="pending", runtime="running")
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "redirect": "/adblock"}),
        )

    ezui.page.route("**/adblock/status.json", status)
    ezui.page.route("**/adblock/restart", restart)
    try:
        goto(ezui.page, ezui.config, "/adblock")
        expect(ezui.page.locator("[data-adblock-application]")).to_have_count(0)
        expect(ezui.page.locator(".toast")).to_contain_text("could not be applied")
        ezui.page.reload(wait_until="domcontentloaded")
        expect(ezui.page.locator(".toast")).to_contain_text("could not be applied")
        button = ezui.page.locator("[data-adblock-restart]")
        switch = ezui.page.locator("[data-adblock-enabled]")
        global_flag = ezui.page.locator(
            "form[action='/adblock/global/action'] input[name='nftforce']"
        )
        feeds_flag = ezui.page.locator("form[action='/adblock/feeds'] input[data-list]").first
        expect(button).to_be_enabled()
        expect(switch).to_be_enabled()
        expect(global_flag).to_be_enabled()
        button.click()
        expect(button).to_be_disabled()
        expect(switch).to_be_disabled()
        expect(global_flag).to_be_disabled()
        expect(feeds_flag).to_be_disabled()
        assert state["restarts"] == 1
        state["application"] = "success"
        ezui.page.evaluate("window.refreshAdblockStatus()")
        expect(button).to_be_enabled()
        expect(switch).to_be_enabled()
        expect(global_flag).to_be_enabled()
        assert state["restarts"] == 1
    finally:
        ezui.page.unroute("**/adblock/status.json", status)
        ezui.page.unroute("**/adblock/restart", restart)
