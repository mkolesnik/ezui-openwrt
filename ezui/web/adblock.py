"""Adblock page."""

from urllib.parse import urlparse

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ezui.core import adblock as adblock_core
from ezui.core import feeds, uci
from ezui.core.application import ApplicationError
from ezui.core.auth import Session
from ezui.core.feed_bundles import FEED_BUNDLES_TEMPLATE as FEED_BUNDLES
from ezui.web import async_submit, common
from ezui.web.common import templates

router = APIRouter()


def _form(request_form) -> dict:
    return {key: value for key, value in request_form.items()}


def _pause(paused: bool) -> None:
    if paused:
        adblock_core.suspend()
    else:
        adblock_core.resume()


def _flag(form: dict, key: str) -> bool:
    value = form.get(key)
    if value not in {"0", "1"}:
        raise ValueError("Ad blocking setting was not changed. Reload and try again.")
    return value == "1"


def _page(request: Request, sess: Session, error: str = "", status: int = 200):
    view = adblock_core.live_view()
    return templates.TemplateResponse(
        request,
        "adblock.html",
        {
            "settings": adblock_core.settings(),
            "feed_bundles": FEED_BUNDLES,
            "paused": view["paused"],
            "restarting": view["restarting"],
            "switch_on": view["enabled"],
            "runtime": view["runtime"],
            "domains": view["domains"],
            "csrf": sess.csrf,
            "error": error,
            "feed_init": feeds.feed_init_status(),
        },
        status_code=status,
    )


async def _error_page(request: Request, sess: Session, error: str, status: int = 400):
    return await run_in_threadpool(_page, request, sess, error, status)


@router.get("/adblock", response_class=HTMLResponse)
def adblock_page(request: Request, sess: Session = Depends(common.require_admin)):
    feeds.release_failed_fetches()
    return _page(request, sess)


@router.get("/adblock/feeds/progress.json")
def feed_progress(_sess: Session = Depends(common.require_admin)):
    payload = feeds.feed_init_status()
    for feed in payload["feeds"]:
        raw_size = str(feed.pop("size", "") or "")
        feed["help"] = adblock_core.help_with_domain_count(str(feed.get("help") or ""), raw_size)
    response = JSONResponse(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/adblock/status.json")
def adblock_status(_sess: Session = Depends(common.require_admin)):
    view = adblock_core.live_view()
    if view.pop("status_error"):
        return JSONResponse(
            {"error": "Adblock status unavailable. Application cannot be confirmed."},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    response = JSONResponse(view)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/adblock/enabled")
async def post_enabled(
    request: Request, tasks: BackgroundTasks, sess: Session = Depends(common.require_admin)
):
    form = await request.form()
    data = _form(form)
    await common.check_csrf_async(sess, data)
    try:
        enabled = _flag(data, "enabled")
    except ValueError as exc:
        return async_submit.submit_error(request, str(exc))
    try:
        changed = await run_in_threadpool(adblock_core.save_enabled, enabled)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/adblock/restart", "/adblock"
        )
    except uci.ConflictError as exc:
        return async_submit.submit_error(
            request, f"Changes not saved. {exc}. Inspect UCI state over SSH before retrying Save."
        )
    if changed:
        tasks.add_task(adblock_core.restart)
    return RedirectResponse("/adblock", status_code=303)


def _pause_redirect(request: Request) -> str:
    ref = request.headers.get("referer") or ""
    path = urlparse(ref).path or "/adblock"
    if path in {"/", "/adblock", "/network", "/parental", "/firewall", "/settings"}:
        return path
    return "/adblock"


@router.post("/adblock/pause")
async def post_pause(request: Request, sess: Session = Depends(common.require_admin)):
    form = _form(await request.form())
    await common.check_csrf_async(sess, form)
    try:
        paused = _flag(form, "paused")
    except ValueError as exc:
        return async_submit.submit_error(request, str(exc))
    try:
        await run_in_threadpool(_pause, paused)
    except ApplicationError as exc:
        return async_submit.application_failure(request, sess.csrf, exc, "", "/adblock")
    return RedirectResponse(_pause_redirect(request), status_code=303)


@router.post("/adblock/restart")
async def post_restart(
    request: Request, tasks: BackgroundTasks, sess: Session = Depends(common.require_admin)
):
    form = _form(await request.form())
    await common.check_csrf_async(sess, form)
    try:
        registered = await run_in_threadpool(adblock_core.request_restart)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/adblock/restart", "/adblock"
        )
    if registered:
        tasks.add_task(adblock_core.restart)
    return async_submit.submit_ok(request, "/adblock")


@router.post("/adblock/global")
async def post_global(
    request: Request, tasks: BackgroundTasks, sess: Session = Depends(common.require_admin)
):
    posted = await request.form()
    data = _form(posted)
    await common.check_csrf_async(sess, data)
    key_value = data.get("pollinations_key")
    try:
        ai_descriptions = _flag(data, "ai_descriptions")
        new_key = await run_in_threadpool(feeds.check_ai_settings, ai_descriptions, key_value)
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    try:
        changed = await run_in_threadpool(
            adblock_core.save_global, data.get("safesearch") == "1", data.get("nftforce") == "1"
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/adblock/restart", "/adblock"
        )
    except uci.ConflictError as exc:
        return async_submit.submit_error(
            request, f"Changes not saved. {exc}. Inspect UCI state over SSH before retrying Save."
        )
    try:
        await run_in_threadpool(feeds.apply_ai_settings, ai_descriptions, new_key)
    except ValueError as exc:
        if changed:
            tasks.add_task(adblock_core.restart)
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    if changed:
        tasks.add_task(adblock_core.restart)
    return async_submit.submit_ok(request, "/adblock")


@router.post("/adblock/feeds")
async def post_settings(
    request: Request, tasks: BackgroundTasks, sess: Session = Depends(common.require_admin)
):
    posted = await request.form()
    data = _form(posted)
    await common.check_csrf_async(sess, data)
    try:
        changed = await run_in_threadpool(
            adblock_core.save_feeds, [str(item) for item in posted.getlist("feed")]
        )
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/adblock/restart", "/adblock"
        )
    except uci.ConflictError as exc:
        return async_submit.submit_error(
            request, f"Changes not saved. {exc}. Inspect UCI state over SSH before retrying Save."
        )
    except (ValueError, RuntimeError) as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    if changed:
        tasks.add_task(adblock_core.restart)
    return async_submit.submit_ok(request, "/adblock")


@router.post("/adblock/feeds/refresh")
async def post_feed_refresh(request: Request, sess: Session = Depends(common.require_admin)):
    data = _form(await request.form())
    await common.check_csrf_async(sess, data)
    try:
        await run_in_threadpool(feeds.refresh_descriptions)
    except ValueError as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    return async_submit.submit_ok(request, "/adblock")


@router.post("/adblock/names/{kind}")
async def post_name(
    kind: str,
    request: Request,
    tasks: BackgroundTasks,
    sess: Session = Depends(common.require_admin),
):
    posted = await request.form()
    form = _form(posted)
    await common.check_csrf_async(sess, form)
    try:
        listed = [str(item) for item in posted.getlist("domains") if str(item).strip()]
        if await run_in_threadpool(adblock_core.save_name_list, kind, listed):
            tasks.add_task(adblock_core.restart)
    except ApplicationError as exc:
        return async_submit.application_failure(
            request, sess.csrf, exc, "/adblock/restart", "/adblock"
        )
    except (ValueError, RuntimeError) as exc:
        message = str(exc)
        if async_submit.wants_async(request):
            return async_submit.submit_error(request, message)
        return async_submit.submit_error(
            request, message, await _error_page(request, sess, message)
        )
    return async_submit.submit_ok(request, "/adblock")
