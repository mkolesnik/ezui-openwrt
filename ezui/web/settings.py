"""Settings page."""

import json
import logging
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from ezui.core import service_restart, sshkeys, system
from ezui.core import settings as settings_core
from ezui.core.application import ApplicationError
from ezui.core.auth import Session
from ezui.web import async_submit, common
from ezui.web.common import Redirect, templates

router = APIRouter()
_MAX_RESTORE_REQUEST = 20 * 1024 * 1024 + 64 * 1024
_log = logging.getLogger(__name__)


class RestoreUploadError(ValueError):
    """Safe rejection before archive publication."""


class SshKeyRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["existing", "new"]
    index: int = -1
    fingerprint: str = ""
    line: str = ""
    comment: str | None = None
    enabled: StrictBool = True
    expiry: str = "none"


def _parse_ssh_keys(form: dict) -> tuple[list[dict] | None, str]:
    if form.get("keys_save") != "1":
        return None, ""
    raw = form.get("keys_json")
    if not isinstance(raw, str) or not raw:
        raise ValueError(sshkeys.INVALID_KEY_ERROR)
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError
        rows = [SshKeyRow.model_validate(item).model_dump() for item in data]
    except (ValueError, TypeError, ValidationError) as exc:
        raise ValueError(sshkeys.INVALID_KEY_ERROR) from exc
    return rows, str(form.get("keys_version") or "")


def _require_service_status(request: Request, operation: str = "") -> Session:
    try:
        return common.require_admin(request)
    except Redirect:
        # EZUI restarts replace in-memory sessions. The accepted operation
        # carries one narrow capability so its status remains protected while
        # the new process proves recovery.
        if service_restart.authorize(operation, request.headers.get("x-ezui-service-token", "")):
            return Session(csrf="", user="root")
        raise


def _request_reboot(operation_id: str) -> None:
    try:
        dispatched = service_restart.run_reboot(operation_id, settings_core.reboot)
        if dispatched is False:
            service_restart.clear_reboot(operation_id)
    except ApplicationError as exc:
        service_restart.clear_reboot(operation_id)
        # The response already acknowledges acceptance. The observer reports
        # an unconfirmed restart when the platform rejects this request.
        _log.error("router restart request failed (%s)", type(exc).__name__)


def _launch_service_restart(operation_id: str) -> None:
    try:
        service_restart.launch(operation_id)
    except ApplicationError as exc:
        # The response already acknowledges acceptance. The durable status
        # record reports a failed worker launch to the recovery observer.
        _log.error("service restart worker launch failed (%s)", type(exc).__name__)


def _restore_form(request: Request):
    """Count actual transport bytes before multipart sees each chunk."""
    received = 0
    tail = b""
    content_type = request.headers.get("content-type", "")
    if len(content_type) > 1024:
        raise RestoreUploadError("Invalid restore content type")
    try:
        media_type, options = parse_options_header(content_type)
    except (ValueError, UnicodeError) as exc:
        raise RestoreUploadError("Invalid restore content type") from exc
    boundary = options.get(b"boundary")
    if (
        media_type != b"multipart/form-data"
        or not isinstance(boundary, bytes)
        or not 1 <= len(boundary) <= 70
        or any(char < 33 or char > 126 for char in boundary)
    ):
        raise RestoreUploadError("Invalid restore multipart boundary")
    terminal = b"\r\n--" + boundary + b"--"

    async def receive():
        nonlocal received, tail
        message = await request.receive()
        if message["type"] == "http.request":
            body = message.get("body", b"")
            received += len(body)
            if received > _MAX_RESTORE_REQUEST:
                raise RestoreUploadError("Restore upload too large")
            tail = (tail + body[-(len(terminal) + 2) :])[-(len(terminal) + 2) :]
            if not message.get("more_body", False) and not (
                tail.endswith(terminal) or tail.endswith(terminal + b"\r\n")
            ):
                # Normal malformed EOF otherwise returns incomplete FormData
                # without closing its unpublished file spool in Starlette.
                raise RestoreUploadError("Incomplete restore multipart upload")
        return message

    bounded = Request(request.scope, receive=receive)
    return bounded.form(max_files=1, max_fields=1, max_part_size=1024)


def _render(request: Request, sess: Session, error: str = "", status: int = 200):
    data = settings_core.page()
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "csrf": sess.csrf,
            "error": error,
            "data": data,
            "restore_restart": settings_core.restored_restart_status(),
        },
        status_code=status,
    )


async def _error_render(request: Request, sess: Session, error: str, status: int = 400):
    return await run_in_threadpool(_render, request, sess, error, status)


@router.get("/settings", response_class=HTMLResponse)
def settings_get(request: Request, sess: Session = Depends(common.require_admin)):
    return _render(request, sess)


@router.get("/settings/clock.json")
def settings_clock(_sess: Session = Depends(common.require_admin)):
    return JSONResponse({"now": system.now_ms()})


@router.post("/settings/general")
async def settings_general(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}

    def field(name: str, default: str) -> str:
        value = form.get(name)
        return default if value is None else str(value)

    await common.check_csrf_async(sess, form)
    try:
        keys, keys_version = _parse_ssh_keys(form)
        changed = await run_in_threadpool(
            settings_core.save_general,
            str(form.get("hostname") or ""),
            form.get("ssh") == "1",
            form.get("ssh_password") == "1",
            form.get("trusted_rebind_domains") == "1",
            keys,
            keys_version,
            form.get("keys_confirm_last") == "1",
            cast_discovery=form.get("cast_discovery") == "1",
            auto_update=form.get("auto_update") == "1",
            auto_update_cadence=field("auto_update_cadence", "daily"),
            auto_update_time=field("auto_update_time", "04:00"),
            auto_update_weekday=field("auto_update_weekday", "mon"),
            auto_update_month_day=field("auto_update_month_day", "1"),
            auto_update_unit=field("auto_update_unit", "days"),
            auto_update_interval=field("auto_update_interval", "1"),
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/apply/general", "/settings"
        )
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_render(request, sess, message)
        )
    if changed:
        common.flash(sess, "Settings saved")
        return async_submit.submit_ok(request, "/settings", "Settings saved")
    return async_submit.submit_ok(request, "/settings")


@router.post("/settings/keys/action")
async def settings_key_action(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    try:
        raw_index = str(form.get("index") or "")
        if not raw_index.isdigit():
            raise ValueError(sshkeys.KEY_CHANGED_ERROR)
        result = await run_in_threadpool(
            settings_core.save_key_action,
            str(form.get("action") or ""),
            int(raw_index),
            str(form.get("fingerprint") or ""),
            str(form.get("version") or ""),
            preset=str(form.get("preset") or ""),
            confirm_last=form.get("confirm_last") == "1",
        )
    except ApplicationError as exc:
        return async_submit.application_failure(request, sess.csrf, exc, "", "/settings")
    except ValueError as exc:
        return async_submit.submit_error(request, str(exc))
    if async_submit.wants_async(request):
        return JSONResponse({"ok": True, **result})
    return async_submit.submit_ok(request, "/settings")


@router.post("/settings/password")
async def settings_password(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    try:
        await run_in_threadpool(
            settings_core.change_password,
            str(form.get("current") or ""),
            str(form.get("new") or ""),
        )
    except ApplicationError as exc:
        return async_submit.application_failure(request, sess.csrf, exc, "", "/settings")
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_render(request, sess, message)
        )
    common.flash(sess, "Password changed")
    return async_submit.submit_ok(request, "/settings", "Password changed")


@router.post("/settings/time")
async def settings_time(request: Request, sess: Session = Depends(common.require_admin)):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    try:
        week_start = str(form.get("week_start") or "mon")
        raw_ms = str(form.get("client_ms") or "").strip()
        client_ms = int(raw_ms) if raw_ms.isdigit() else None
        if raw_ms and client_ms is None:
            raise ValueError("bad time")
        changed = await run_in_threadpool(
            settings_core.save_time,
            str(form.get("timezone") or "UTC"),
            week_start,
            client_ms=client_ms,
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/apply/time", "/settings"
        )
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_render(request, sess, message)
        )
    if changed:
        common.flash(sess, "Time settings saved")
        return async_submit.submit_ok(request, "/settings", "Time settings saved")
    return async_submit.submit_ok(request, "/settings")


@router.post("/settings/apply/general")
async def settings_apply_general(request: Request, sess: Session = Depends(common.require_admin)):
    await common.check_csrf_async(sess, dict(await request.form()))
    try:
        await run_in_threadpool(settings_core.apply_general)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/apply/general", "/settings"
        )
    return async_submit.submit_ok(request, "/settings", "Current saved general settings applied")


@router.post("/settings/apply/time")
async def settings_apply_time(request: Request, sess: Session = Depends(common.require_admin)):
    await common.check_csrf_async(sess, dict(await request.form()))
    try:
        await run_in_threadpool(settings_core.apply_time)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/apply/time", "/settings"
        )
    return async_submit.submit_ok(request, "/settings", "Current saved time settings applied")


@router.get("/settings/backup")
def settings_backup(_sess: Session = Depends(common.require_admin)):
    try:
        data = settings_core.backup_archive()
    except (OSError, ValueError):
        return JSONResponse(
            {"ok": False, "error": "Backup could not be created; inspect saved configuration."},
            status_code=503,
        )
    return Response(
        content=data,
        media_type="application/gzip",
        headers={"Content-Disposition": 'attachment; filename="ezui-backup.tar.gz"'},
    )


@router.post("/settings/restore")
async def settings_restore(
    request: Request,
    tasks: BackgroundTasks,
    sess: Session = Depends(common.require_admin),
):
    try:
        async with _restore_form(request) as posted:
            items = posted.multi_items()
            if len(items) != 2 or sorted(key for key, _ in items) != ["csrf", "upload"]:
                raise RestoreUploadError("Expected one backup file and CSRF token")
            upload = posted["upload"]
            if not isinstance(upload, UploadFile) or not isinstance(posted["csrf"], str):
                raise RestoreUploadError("Invalid restore form")
            await common.check_csrf_async(sess, {"csrf": posted["csrf"]})
            await run_in_threadpool(settings_core.restore_archive, upload.file)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return async_submit.submit_error(
            request,
            "Invalid restore upload",
            await _error_render(request, sess, "Invalid restore upload"),
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/restore/apply", "/settings"
        )
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_render(request, sess, message)
        )
    return await _restore_requested(request, tasks)


async def _restore_requested(request: Request, tasks: BackgroundTasks):
    await run_in_threadpool(settings_core.mark_restored_restart)
    tasks.add_task(settings_core.restart_restored_ui)
    message = (
        "Restore saved; application and EZUI restart requested. Reload to inspect current state."
    )
    if request.headers.get("x-ezui-submit", "").lower() == "1":
        return JSONResponse(
            {"ok": True, "pending": True, "message": message, "redirect": "/settings"},
            status_code=202,
        )
    return templates.TemplateResponse(
        request, "restore_requested.html", {"message": message}, status_code=202
    )


@router.get("/settings/services/status.json")
def settings_services_status(
    operation: str = "", _sess: Session = Depends(_require_service_status)
):
    value = service_restart.status(operation or None)
    return JSONResponse(
        value,
        status_code=404 if value.get("state") == "unknown" else 200,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/settings/services/restart")
async def settings_services_restart(
    request: Request,
    tasks: BackgroundTasks,
    sess: Session = Depends(common.require_admin),
):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    try:
        operation = await run_in_threadpool(
            service_restart.request,
            str(form.get("operation") or ""),
            str(form.get("capability") or ""),
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/services/restart", "/settings"
        )
    tasks.add_task(_launch_service_restart, operation["id"])
    message = "Service restart accepted; waiting for OpenWrt services to recover."
    if async_submit.wants_async(request):
        return JSONResponse(
            {
                "ok": True,
                "pending": True,
                "operation": operation["id"],
                "boot": operation["boot"],
                "capability": operation.get("capability", ""),
                "message": message,
                "redirect": "/settings",
            },
            status_code=202,
            headers={"Cache-Control": "no-store"},
        )
    common.flash(sess, message)
    return async_submit.submit_ok(request, "/settings", message)


@router.post("/settings/restore/apply")
async def settings_apply_restored(
    request: Request, tasks: BackgroundTasks, sess: Session = Depends(common.require_admin)
):
    await common.check_csrf_async(sess, dict(await request.form()))
    try:
        await run_in_threadpool(settings_core.apply_restored)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/restore/apply", "/settings"
        )
    return await _restore_requested(request, tasks)


@router.post("/settings/reboot")
async def settings_reboot(
    request: Request,
    tasks: BackgroundTasks,
    sess: Session = Depends(common.require_admin),
):
    posted = await request.form()
    form = {key: value for key, value in posted.items()}
    await common.check_csrf_async(sess, form)
    try:

        def action():
            service_restart.ensure_not_active()
            identity = system.boot_id()
            return identity, service_restart.reserve_reboot(identity)

        identity, reservation = await run_in_threadpool(action)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/settings/reboot", "/settings"
        )
    tasks.add_task(_request_reboot, reservation)
    message = "Router restart accepted; waiting for the new boot."
    if async_submit.wants_async(request):
        return JSONResponse(
            {
                "ok": True,
                "pending": True,
                "boot": identity,
                "message": message,
                "redirect": "/settings",
            },
            status_code=202,
            headers={"Cache-Control": "no-store"},
        )
    common.flash(sess, message)
    return async_submit.submit_ok(request, "/settings", message)
