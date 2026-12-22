"""Actual multipart streaming and spool lifecycle, without router effects."""

import asyncio
import tempfile

import pytest
from ezui.web.settings import RestoreUploadError, _restore_form
from starlette.requests import ClientDisconnect, Request


@pytest.mark.parametrize(
    ("ending", "split_closing", "quoted"),
    [
        ("overflow", False, False),
        ("cancel", False, False),
        ("disconnect", False, False),
        ("truncated", False, False),
        ("complete", False, False),
        ("complete", True, False),
        ("complete", False, True),
    ],
    ids=[
        "overflow",
        "cancel",
        "disconnect",
        "truncated",
        "complete",
        "complete-split-delimiter",
        "complete-quoted-boundary",
    ],
)
def test_partial_upload_spools_close_on_every_exit(monkeypatch, ending, split_closing, quoted):
    import ezui.web.settings as web
    import starlette.formparsers as parsers

    spools = []
    original = tempfile.SpooledTemporaryFile

    def spool(*args, **kwargs):
        handle = original(*args, **kwargs)
        spools.append(handle)
        return handle

    monkeypatch.setattr(parsers, "SpooledTemporaryFile", spool)
    monkeypatch.setattr(web, "_MAX_RESTORE_REQUEST", 2 * 1024 * 1024)
    prefix = (
        b'--boundary\r\nContent-Disposition: form-data; name="upload"; '
        b'filename="backup.gz"\r\nContent-Type: application/gzip\r\n\r\n'
    )
    chunks = [prefix, b"x" * (1024 * 1024), b"y" * 64]
    if ending == "overflow":
        chunks.append(b"z" * (1024 * 1024))
    elif ending == "complete":
        closing = b"\r\n--boundary--\r\n"
        chunks.extend([bytes([value]) for value in closing] if split_closing else [closing])
    expected = {
        "overflow": RestoreUploadError,
        "cancel": asyncio.CancelledError,
        "disconnect": ClientDisconnect,
        "truncated": RestoreUploadError,
    }

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": True}
        assert spools and spools[0]._rolled
        if ending == "cancel":
            raise asyncio.CancelledError()
        if ending == "disconnect":
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def parse():
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/settings/restore",
                "headers": [
                    (
                        b"content-type",
                        b'multipart/form-data; boundary="boundary"'
                        if quoted
                        else b"multipart/form-data; boundary=boundary",
                    )
                ],
            },
            receive,
        )
        async with _restore_form(request) as form:
            if ending == "truncated":
                assert not form
            else:
                assert ending == "complete"
                assert form["upload"].size == 1024 * 1024 + 64

    if ending in expected:
        with pytest.raises(expected[ending]):
            asyncio.run(parse())
    else:
        asyncio.run(parse())
    assert len(spools) == 1 and spools[0].closed
