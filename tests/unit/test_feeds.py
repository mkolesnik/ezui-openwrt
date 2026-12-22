import io
import json
import logging
import time
import urllib.error
from pathlib import Path

import pytest
from ezui.core.feeds import (
    ATTEMPTS,
    MissingFeed,
    _desc_map,
    _fetch_once,
    _run_desc,
    _run_tags,
    _tags_map,
    _variant_filter,
    catalog_rows,
    fetch_domain_count,
    package_truth,
    refresh_catalog,
)


class _ChunkedResponse:
    status = 200

    def __init__(self, chunks: list[bytes]):
        self._chunks = iter(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size: int) -> bytes:
        return next(self._chunks, b"")


def _catalog(tmp_path: Path) -> dict:
    path = tmp_path / "etc" / "ezui" / "feed_catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _package(tmp_path: Path, feeds: dict, categories: str = "") -> None:
    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True, exist_ok=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    (folder / "adblock.feeds").write_text(json.dumps(feeds), encoding="utf-8")
    (folder / "adblock.categories").write_text(categories, encoding="utf-8")


def test_variant_filter_drops_strict_prefix():
    kept = _variant_filter(["hag-pro", "hag-pro-mini", "hag-lite"])
    assert kept == ["hag-lite", "hag-pro"]


def test_streaming_feed_count_handles_chunk_boundaries_and_final_line(monkeypatch):
    response = _ChunkedResponse([b"# comment\nexa", b"mple.com\n\nother.example"])
    monkeypatch.setattr("ezui.core.feeds.urllib.request.urlopen", lambda *_a, **_k: response)
    assert fetch_domain_count("https://example/list") == 2


def test_feed_line_and_work_budgets_bound_streaming(monkeypatch):
    from ezui.core import feeds

    oversized = _ChunkedResponse([b"x" * 20, b"rest\nnext.example\n"])
    monkeypatch.setattr(feeds.urllib.request, "urlopen", lambda *_a, **_k: oversized)
    monkeypatch.setattr(feeds, "FEED_MAX_LINE", 10)
    assert fetch_domain_count("https://example/long") == 2

    big = _ChunkedResponse([b"123456", b"789012"])
    monkeypatch.setattr(feeds.urllib.request, "urlopen", lambda *_a, **_k: big)
    monkeypatch.setattr(feeds, "FEED_MAX_BYTES", 10)
    with pytest.raises(ValueError, match="size budget"):
        fetch_domain_count("https://example/big")

    expired = _ChunkedResponse([b"one.example\n"])
    monkeypatch.setattr(feeds.urllib.request, "urlopen", lambda *_a, **_k: expired)
    monkeypatch.setattr(feeds, "FEED_WORK_S", -1)
    with pytest.raises(TimeoutError):
        fetch_domain_count("https://example/slow")


def test_bounded_read_rejects_oversize_body_and_expired_work():
    from ezui.core import feeds

    deadline = time.monotonic() + 1
    assert feeds._read_bounded(io.BytesIO(b"abc"), 3, deadline) == b"abc"
    with pytest.raises(ValueError, match="size budget"):
        feeds._read_bounded(io.BytesIO(b"abcd"), 3, deadline)
    with pytest.raises(TimeoutError):
        feeds._read_bounded(io.BytesIO(b"a"), 3, time.monotonic() - 1)


def test_feed_http_errors_keep_404_distinct_from_retryable_errors(monkeypatch):
    def gone(*_args, **_kwargs):
        raise urllib.error.HTTPError("https://example/gone", 404, "gone", {}, None)

    monkeypatch.setattr("ezui.core.feeds.urllib.request.urlopen", gone)
    with pytest.raises(MissingFeed):
        fetch_domain_count("https://example/gone")

    def busy(*_args, **_kwargs):
        raise urllib.error.HTTPError("https://example/busy", 429, "busy", {}, None)

    monkeypatch.setattr("ezui.core.feeds.urllib.request.urlopen", busy)
    assert _fetch_once("https://example/busy") == ("failed", 0)


def test_utc_and_prefix_variants_are_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(
        tmp_path,
        {
            "hagezi": {"url": "https://example/hagezi/", "descr": "compilation"},
            "utcapitole": {"url": "https://example/utc/", "descr": "compilation"},
            "adguard": {"url": "https://example/adguard.txt", "descr": "general"},
        },
        "hag;pro;pro.txt\nhag;pro-mini;pro-mini.txt\nutc;ads;ads\n",
    )
    ids = sorted(package_truth())
    assert ids == ["adguard", "hag-pro"]


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_404_is_dropped_and_other_errors_wait_for_the_next_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(
        tmp_path,
        {
            "gone": {"url": "https://example/gone.txt", "descr": "general"},
            "flaky": {"url": "https://example/flaky.txt", "descr": "general"},
        },
    )
    calls: dict[str, int] = {}

    def fetch(url: str) -> int:
        calls[url] = calls.get(url, 0) + 1
        if url.endswith("gone.txt"):
            raise MissingFeed(url)
        if calls[url] == 1:
            raise TimeoutError("slow")
        return 1500

    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", fetch)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    refresh_catalog(block=True)
    from ezui.core.feeds import catalog_rows, release_failed_fetches

    assert {row["id"] for row in catalog_rows()} == set()
    assert calls == {"https://example/gone.txt": 1, "https://example/flaky.txt": 1}
    release_failed_fetches()
    refresh_catalog(block=True)
    assert {row["id"] for row in catalog_rows()} == {"flaky"}
    assert calls["https://example/gone.txt"] == 1
    assert calls["https://example/flaky.txt"] == 2
    saved = _catalog(tmp_path)
    gone = saved["categories"]["standalone"]["gone"]
    assert gone["state"] == "missing"
    assert gone["fetched_at"] > 0
    assert set(gone) == {"state", "fetched_at"}
    flaky = saved["categories"]["standalone"]["flaky"]
    assert flaky["state"] == "fill_meta"
    assert flaky["size"] == 1500
    assert "name" not in flaky


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_fetch_failure_hides_the_list_after_one_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    calls = {"n": 0}

    def fetch(_url: str) -> int:
        calls["n"] += 1
        raise TimeoutError("down")

    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", fetch)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    refresh_catalog(block=True)
    from ezui.core.feeds import catalog_rows

    assert catalog_rows() == []
    assert calls["n"] == 1
    saved = _catalog(tmp_path)
    assert saved["categories"]["standalone"]["adguard"] == {"fetch_failed": True}


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_missing_retries_after_30_days(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"gone": {"url": "https://example/gone.txt", "descr": "general"}})
    clock = {"now": 1_800_000_000}
    monkeypatch.setattr("ezui.core.feeds.time.time", lambda: clock["now"])
    calls = {"n": 0}

    def fetch(_url: str) -> int:
        calls["n"] += 1
        raise MissingFeed(_url)

    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", fetch)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    refresh_catalog(block=True)
    refresh_catalog(block=True)
    assert calls["n"] == 1
    clock["now"] += 30 * 24 * 3600 + 1
    refresh_catalog(block=True)
    assert calls["n"] == 2
    saved = _catalog(tmp_path)
    assert saved["categories"]["standalone"]["gone"]["fetched_at"] == clock["now"]
    assert "category_tags_key" not in saved


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_small_list_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"tiny": {"url": "https://example/tiny.txt", "descr": "general"}})
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: 12)
    refresh_catalog(block=True)
    from ezui.core.feeds import catalog_rows

    assert catalog_rows() == []
    saved = _catalog(tmp_path)
    tiny = saved["categories"]["standalone"]["tiny"]
    assert tiny["state"] == "done"
    assert tiny["size"] == 12
    assert set(tiny) == {"state", "size", "fetched_at"}


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_existing_description_survives_resync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    cache_path = tmp_path / "etc" / "ezui" / "feed_catalog.json"
    cache_path.write_text(
        json.dumps(
            {
                "version": 3,
                "categories": {
                    "standalone": {
                        "adguard": {
                            "size": 5000,
                            "fetched_at": 1_700_000_000,
                            "name": "AdGuard",
                            "desc": "Blocks ads.",
                            "tags": ["privacy"],
                            "state": "done",
                        }
                    },
                    "hagezi": {},
                    "1hosts": {},
                    "stevenblack": {},
                    "ipfire": {},
                },
                "category_tags_key": {
                    "standalone": "adguard",
                    "hagezi": "",
                    "1hosts": "",
                    "stevenblack": "",
                    "ipfire": "",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: pytest.fail("refetch"))
    monkeypatch.setattr("ezui.core.feeds.time.time", lambda: 1_700_000_100)
    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None
    refresh_catalog(block=True)
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    entry = saved["categories"]["standalone"]["adguard"]
    assert entry["name"] == "AdGuard"
    assert entry["desc"] == "Blocks ads."
    assert entry["state"] == "done"


def _seed_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: list[str]) -> None:
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["standalone"] = {fid: feeds._blank() for fid in ids}


def test_desc_splits_only_at_seven_and_saves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[int] = []

    def fake_llm(user: str, _system: str, _validate=None) -> str:
        ids = json.loads(user)
        calls.append(len(ids))
        if len(ids) >= 7:
            return '{"role":"assistant","reasoning":"nope"}'
        return json.dumps({fid: {"label": fid.title(), "help": "Blocks ads."} for fid in ids})

    monkeypatch.setattr("ezui.core.feeds._llm_request", fake_llm)
    monkeypatch.setattr("ezui.core.feeds._stop.wait", lambda _seconds: False)
    ids = [f"f{i}" for i in range(8)]
    _seed_ids(tmp_path, monkeypatch, ids)
    assert _run_desc(ids) is True
    assert calls[0] == 8
    assert sorted(calls[1:]) == [4, 4]


def test_short_desc_batch_retries_without_splitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list[list[str]] = []

    def fake_llm(user: str, _system: str, _validate=None) -> str:
        ids = json.loads(user)
        calls.append(ids)
        if len(calls) == 1:
            return "not json"
        return json.dumps({fid: {"label": "Name", "help": "Why this list."} for fid in ids})

    monkeypatch.setattr("ezui.core.feeds._llm_request", fake_llm)
    monkeypatch.setattr(
        "ezui.core.feeds._backoff",
        lambda *_args, **_kwargs: pytest.fail("parse retry must not backoff"),
    )
    _seed_ids(tmp_path, monkeypatch, ["adguard", "yoyo"])
    assert _run_desc(["adguard", "yoyo"]) is True
    assert calls == [["adguard", "yoyo"], ["adguard", "yoyo"]]


def test_desc_http_failure_retries_to_a_finite_bound(tmp_path: Path, monkeypatch):
    _seed_ids(tmp_path, monkeypatch, ["adguard"])
    calls = {"count": 0}

    def fail_request(_user, _system, _validate=None):
        calls["count"] += 1
        raise urllib.error.HTTPError("https://example/llm", 503, "busy", {}, None)

    monkeypatch.setattr("ezui.core.feeds._llm_request", fail_request)
    monkeypatch.setattr("ezui.core.feeds._backoff", lambda *_args, **_kwargs: False)
    assert _run_desc(["adguard"]) is False
    assert calls["count"] == ATTEMPTS


def test_unparsable_tags_retry_without_backoff(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    calls: list[str] = []

    def fake_llm(user: str, _system: str, _validate=None) -> str:
        calls.append(user)
        if len(calls) == 1:
            return "not json"
        return json.dumps({fid: ["privacy"] for fid in json.loads(user)})

    monkeypatch.setattr("ezui.core.feeds._llm_request", fake_llm)
    monkeypatch.setattr(
        "ezui.core.feeds._backoff",
        lambda *_args, **_kwargs: pytest.fail("parse retry must not backoff"),
    )
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["hagezi"] = {"hag-0": feeds._blank()}
    assert _run_tags("hagezi", ["hag-0"]) is True
    assert len(calls) == 2
    saved = _catalog(tmp_path)
    assert saved["categories"]["hagezi"]["hag-0"]["tags"] == ["privacy"]


def test_tags_are_one_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    calls: list[int] = []

    def fake_llm(user: str, _system: str, _validate=None) -> str:
        ids = json.loads(user)
        calls.append(len(ids))
        return json.dumps({fid: ["privacy"] for fid in ids})

    monkeypatch.setattr("ezui.core.feeds._llm_request", fake_llm)
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["hagezi"] = {f"hag-{i}": feeds._blank() for i in range(12)}
    assert _run_tags("hagezi", sorted(cache["categories"]["hagezi"])) is True
    assert calls == [12]
    saved = json.loads(
        (tmp_path / "etc" / "ezui" / "feed_catalog.json").read_text(encoding="utf-8")
    )
    assert saved["categories"]["hagezi"]["hag-0"]["state"] == "done"
    assert saved["categories"]["hagezi"]["hag-0"]["tags"] == ["privacy"]


def test_only_one_worker_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/a.txt", "descr": "general"}})
    started: list[str] = []

    class FakeThread:
        def __init__(self, target, daemon, name):
            self._alive = False

        def start(self):
            self._alive = True
            started.append("start")

        def is_alive(self):
            return self._alive

    monkeypatch.setattr("ezui.core.feeds.threading.Thread", FakeThread)
    monkeypatch.setattr("ezui.core.feeds._acquire_flock", lambda: True)
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    feeds._worker = None
    feeds.ensure_catalog_daemon()
    feeds.ensure_catalog_daemon()
    assert started == ["start"]
    feeds._worker = None


def test_probe_failure_backs_off_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"divested": {"url": "https://divested.dev/list.txt", "descr": "general"}})
    probed: list[str] = []

    def probe(host: str, _port: int) -> bool:
        probed.append(host)
        return host == "github.com"

    monkeypatch.setattr("ezui.core.feeds._probe_host", probe)
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: pytest.fail("fetch"))
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None
    refresh_catalog(block=True)
    saved = _catalog(tmp_path)
    backoff = saved["host_backoff"]["divested.dev|443"]
    assert backoff["failures"] == 1
    assert backoff["retry_at"] > int(time.time())
    assert probed.count("divested.dev") == 1

    feeds.release_failed_fetches()
    refresh_catalog(block=True)
    assert probed.count("divested.dev") == 1
    assert _catalog(tmp_path)["host_backoff"]["divested.dev|443"]["failures"] == 1


def test_github_canary_stops_counts_without_marking_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    monkeypatch.setattr("ezui.core.feeds._probe_host", lambda _host, _port: False)
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: pytest.fail("download"))
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: pytest.fail("restart"))
    refresh_catalog(block=True)
    saved = _catalog(tmp_path)
    assert "adguard" not in saved["categories"].get("standalone", {})
    from ezui.core.feeds import STAGE_ERROR, feed_init_status

    status = feed_init_status()
    assert status["error"] == STAGE_ERROR
    assert status["done"] is False


def test_unreachable_list_host_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"divested": {"url": "https://divested.dev/list.txt", "descr": "general"}})
    caplog.set_level(logging.DEBUG, logger="ezui.core.feeds")

    def probe(host: str, _port: int) -> bool:
        return host == "github.com"

    monkeypatch.setattr("ezui.core.feeds._probe_host", probe)
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: pytest.fail("download"))
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    refresh_catalog(block=True)
    entry = _catalog(tmp_path)["categories"]["standalone"]["divested"]
    assert entry == {"fetch_failed": True}
    gets = [
        record
        for record in caplog.records
        if record.levelno == logging.DEBUG and record.message.startswith("feed GET ")
    ]
    assert gets
    assert "https://divested.dev/list.txt" in gets[0].message


def test_a_live_host_is_probed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(
        tmp_path,
        {
            "one": {"url": "https://example.com/one.txt", "descr": "general"},
            "two": {"url": "https://example.com/two.txt", "descr": "general"},
        },
    )
    probed: list[str] = []

    def probe(host: str, _port: int) -> bool:
        probed.append(host)
        return True

    monkeypatch.setattr("ezui.core.feeds._probe_host", probe)
    monkeypatch.setattr("ezui.core.feeds.fetch_domain_count", lambda _url: 1500)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    refresh_catalog(block=True)
    assert probed.count("github.com") == 1
    assert probed.count("example.com") == 1
    assert {row["id"] for row in catalog_rows()} == {"one", "two"}


def test_pollinations_canary_stops_descriptions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    cache_path = tmp_path / "etc" / "ezui" / "feed_catalog.json"
    cache_path.write_text(
        json.dumps(
            {
                "version": 3,
                "categories": {
                    "standalone": {
                        "adguard": {"size": 5000, "fetched_at": 1_900_000_000, "state": "fill_meta"}
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    (tmp_path / "etc" / "ezui" / "pollinations.key").write_text("sk_test\n", encoding="utf-8")

    def probe(host: str, _port: int) -> bool:
        return host != "gen.pollinations.ai"

    monkeypatch.setattr("ezui.core.feeds._probe_host", probe)
    monkeypatch.setattr("ezui.core.feeds._llm_request", lambda *_args: pytest.fail("llm"))
    monkeypatch.setattr("ezui.core.feeds.time.time", lambda: 1_900_000_100)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None
    feeds._stage_blocked = False
    feeds._worker_main()
    assert feeds.feed_init_status()["error"] == feeds.STAGE_ERROR
    feeds.release_failed_fetches()
    assert feeds.feed_init_status()["error"] == ""


def test_page_load_keeps_a_skip_while_the_worker_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"divested": {"url": "https://divested.dev/list.txt", "descr": "general"}})
    cache_path = tmp_path / "etc" / "ezui" / "feed_catalog.json"
    cache_path.write_text(
        json.dumps(
            {
                "version": 3,
                "categories": {"standalone": {"divested": {"fetch_failed": True}}},
            }
        ),
        encoding="utf-8",
    )
    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None

    feeds._busy = True
    feeds.release_failed_fetches()
    assert _catalog(tmp_path)["categories"]["standalone"]["divested"]["fetch_failed"] is True
    feeds._busy = False
    feeds.release_failed_fetches()
    assert "divested" not in _catalog(tmp_path)["categories"].get("standalone", {})


def test_pollinations_calls_start_3s_apart(monkeypatch: pytest.MonkeyPatch):
    clock = {"now": 1_000.0}
    slept: list[float] = []

    def now() -> float:
        return clock["now"]

    def stop_wait(seconds: float) -> bool:
        slept.append(seconds)
        clock["now"] += seconds
        return False

    monkeypatch.setattr("ezui.core.feeds.time.monotonic", now)
    from ezui.core import feeds

    monkeypatch.setattr(feeds._stop, "wait", stop_wait)
    feeds._llm_started = 0.0
    feeds._wait_llm_gap()
    feeds._wait_llm_gap()
    assert slept == [3.0]
    clock["now"] += 10
    feeds._wait_llm_gap()
    assert slept == [3.0]
    clock["now"] += 1
    feeds._wait_llm_gap()
    assert slept == [3.0, 2.0]


def test_free_models_filters_ranks_and_caches_catalog(monkeypatch: pytest.MonkeyPatch):
    catalog = [
        {
            "name": "small/degraded",
            "category": "text",
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "degraded", "success_rate": 90, "requests": 50},
            "per_user_rpm": 10,
            "context_length": 65536,
            "title": "Small 8B",
        },
        {
            "name": "guard/specialized",
            "category": "text",
            "is_specialized": True,
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "healthy", "success_rate": 100},
        },
        {
            "name": "decision/model",
            "category": "decision",
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "healthy", "success_rate": 100},
        },
        {
            "name": "down/model",
            "category": "text",
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "down", "success_rate": 0},
        },
        {
            "name": "paid/model",
            "category": "text",
            "paid_only": True,
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "healthy", "success_rate": 100},
        },
        {
            "name": "nochat/model",
            "category": "text",
            "output_modalities": ["text"],
            "supported_endpoints": ["/text"],
            "health": {"status": "healthy", "success_rate": 100},
        },
        {
            "name": "big/healthy",
            "category": "text",
            "output_modalities": ["text"],
            "supported_endpoints": ["/v1/chat/completions"],
            "health": {"status": "healthy", "success_rate": 100, "requests": 50},
            "reasoning": True,
            "tools": True,
            "context_length": 1_000_000,
            "per_user_rpm": 20,
            "title": "Big",
        },
    ]
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        assert request.full_url == "https://gen.pollinations.ai/text/models?free=true"
        return _ChunkedResponse([json.dumps(catalog).encode("utf-8")])

    monkeypatch.setattr("ezui.core.feeds.urllib.request.urlopen", fake_urlopen)
    from ezui.core import feeds

    assert feeds._free_models() == ["big/healthy", "small/degraded"]
    assert feeds._free_models() == ["big/healthy", "small/degraded"]
    assert calls["n"] == 1


def test_free_models_uses_stale_cache_and_cools_down_fetch_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    from ezui.core import feeds

    feeds._llm_models = ["cached/model"]
    feeds._llm_model_at = feeds.time.monotonic() - feeds.LLM_MODEL_CACHE_S - 1
    calls = {"n": 0}

    def fail_fetch(*_args, **_kwargs):
        calls["n"] += 1
        raise OSError("network down")

    monkeypatch.setattr("ezui.core.feeds.urllib.request.urlopen", fail_fetch)
    assert feeds._free_models() == ["cached/model"]
    assert feeds._free_models() == ["cached/model"]
    assert calls["n"] == 1
    feeds._llm_models = []
    with pytest.raises(RuntimeError, match="cooling down"):
        feeds._free_models()


def test_llm_request_falls_back_on_budget_error_and_bad_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True)
    (folder / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    from ezui.core import feeds

    models = ["budget/model", "broken/model", "good/model"]
    feeds._llm_models = list(models)
    monkeypatch.setattr(feeds, "_free_models", lambda: list(models))
    monkeypatch.setattr(feeds, "_wait_llm_gap", lambda: None)
    requests = []

    def fake_urlopen(request, timeout=0):
        requests.append(request)
        payload = json.loads(request.data)
        content = {
            "budget/model": "This key has too little budget left. Raise the key budget.",
            "broken/model": '{"adguard":{"label":"Truncated"',
            "good/model": '{"adguard":{"label":"AdGuard","help":"Blocks ads."}}',
        }[payload["model"]]
        body = {"choices": [{"message": {"content": content}}]}
        return _ChunkedResponse([json.dumps(body).encode("utf-8")])

    monkeypatch.setattr("ezui.core.feeds._llm_urlopen", fake_urlopen)
    result = feeds._llm_request("[]", "system")
    assert result == '{"adguard":{"label":"AdGuard","help":"Blocks ads."}}'
    assert [request.full_url for request in requests] == [feeds.LLM_URL] * 3
    assert all(request.get_header("Authorization") == "Bearer sk_test" for request in requests)
    first = json.loads(requests[0].data)
    assert first["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "[]"},
    ]
    assert [json.loads(request.data)["model"] for request in requests] == [
        "budget/model",
        "broken/model",
        "good/model",
    ]
    assert feeds._llm_models[0] == "good/model"


def test_llm_request_rejects_mixed_budget_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True)
    (folder / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "_free_models", lambda: ["budget/model", "down/model", "bad/model"])
    monkeypatch.setattr(feeds, "_wait_llm_gap", lambda: None)
    calls: list[str] = []

    def fake_urlopen(request, timeout=0):
        model = json.loads(request.data)["model"]
        calls.append(model)
        if model == "budget/model":
            content = "This key has too little budget left. Raise the key budget."
        elif model == "down/model":
            raise urllib.error.HTTPError(feeds.LLM_URL, 503, "unavailable", {}, io.BytesIO(b"down"))
        else:
            content = '{"adguard":{"label":"Truncated"'
        body = {"choices": [{"message": {"content": content}}]}
        return _ChunkedResponse([json.dumps(body).encode("utf-8")])

    monkeypatch.setattr(feeds, "_llm_urlopen", fake_urlopen)
    with pytest.raises(feeds.LLMConfigError):
        feeds._llm_request("[]", "system")
    assert calls == ["budget/model", "down/model", "bad/model"]


def test_desc_partial_json_falls_back_to_next_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _seed_ids(tmp_path, monkeypatch, ["adguard", "oisd_big"])
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    from ezui.core import feeds

    models = ["partial/model", "full/model"]
    feeds._llm_models = list(models)
    monkeypatch.setattr(feeds, "_free_models", lambda: list(models))
    monkeypatch.setattr(feeds, "_wait_llm_gap", lambda: None)
    calls: list[str] = []

    def fake_urlopen(request, timeout=0):
        model = json.loads(request.data)["model"]
        calls.append(model)
        content = json.dumps(
            {"adguard": {"label": "AdGuard", "help": "Blocks ads."}}
            if model == "partial/model"
            else {
                "adguard": {"label": "AdGuard", "help": "Blocks ads."},
                "oisd_big": {"label": "OISD", "help": "Blocks trackers."},
            }
        )
        body = {"choices": [{"message": {"content": content}}]}
        return _ChunkedResponse([json.dumps(body).encode("utf-8")])

    monkeypatch.setattr("ezui.core.feeds._llm_urlopen", fake_urlopen)
    assert _run_desc(["adguard", "oisd_big"]) is True
    assert calls == ["partial/model", "full/model"]
    assert _catalog(tmp_path)["categories"]["standalone"]["oisd_big"]["state"] == "fill_tags"


def test_llm_request_honors_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True)
    (folder / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "_free_models", lambda: ["slow/model"])
    monkeypatch.setattr(feeds, "_wait_llm_gap", lambda: None)
    slept: list[float] = []
    monkeypatch.setattr(feeds._stop, "wait", lambda seconds: slept.append(seconds) or False)
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(
                feeds.LLM_URL,
                429,
                "rate limited",
                {"Retry-After": "2"},
                io.BytesIO(b"slow down"),
            )
        body = {"choices": [{"message": {"content": '{"ok":{}}'}}]}
        return _ChunkedResponse([json.dumps(body).encode("utf-8")])

    monkeypatch.setattr(feeds, "_llm_urlopen", fake_urlopen)
    assert feeds._llm_request("[]", "system") == '{"ok":{}}'
    assert slept == [2.0]
    assert calls["n"] == 2


def test_retry_after_accepts_delta_and_http_date(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import feeds

    assert feeds._retry_after_seconds("12.5") == 12.5
    monkeypatch.setattr(feeds.time, "time", lambda: 0.0)
    assert feeds._retry_after_seconds("Thu, 01 Jan 1970 00:00:30 GMT") == 30.0
    assert feeds._retry_after_seconds("not-a-date") == 0.0


def test_llm_request_rejects_unauthorized_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True)
    (folder / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "_free_models", lambda: ["first/model", "second/model"])
    monkeypatch.setattr(feeds, "_wait_llm_gap", lambda: None)
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        raise urllib.error.HTTPError(
            feeds.LLM_URL, 401, "unauthorized", {}, io.BytesIO(b"invalid key")
        )

    monkeypatch.setattr("ezui.core.feeds._llm_urlopen", fake_urlopen)
    with pytest.raises(feeds.LLMConfigError):
        feeds._llm_request("[]", "system")
    assert calls["n"] == 1


def test_non_utf8_key_is_config_error_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "ezui"
    folder.mkdir(parents=True)
    (folder / "pollinations.key").write_bytes(b"\xff\xfe\n")
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "_free_models", lambda: pytest.fail("network"))
    with pytest.raises(feeds.LLMConfigError):
        feeds._llm_request("[]", "system")


def test_missing_key_blocks_feed_stage_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["standalone"] = {
        "adguard": {"size": 2000, "fetched_at": 1, "state": "fill_meta"}
    }
    monkeypatch.setattr(feeds, "_sync_and_fetch", lambda *, honor_stop: True)
    monkeypatch.setattr(feeds, "_host_ready", lambda *_args: pytest.fail("network without key"))
    feeds._worker_main()
    assert feeds._stage_blocked is True
    assert feeds.feed_init_status()["error"] == feeds.STAGE_ERROR


def test_run_llm_blocks_after_retry_exhaustion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    from ezui.core import feeds

    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["standalone"] = {
        "adguard": {"size": 2000, "fetched_at": 1, "state": "fill_meta"}
    }
    calls = {"n": 0}

    def fail_request(*_args, **_kwargs):
        calls["n"] += 1
        raise urllib.error.HTTPError("https://example/llm", 503, "busy", {}, None)

    monkeypatch.setattr(feeds, "_llm_request", fail_request)
    monkeypatch.setattr(feeds, "_backoff", lambda *_args, **_kwargs: False)
    feeds._run_llm()
    assert calls["n"] == ATTEMPTS
    assert feeds._stage_blocked is True


def test_desc_stops_without_retry_on_config_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _seed_ids(tmp_path, monkeypatch, ["adguard"])
    from ezui.core import feeds

    calls = {"n": 0}

    def fail_request(_user, _system, _validate=None):
        calls["n"] += 1
        raise feeds.LLMConfigError("bad key")

    monkeypatch.setattr(feeds, "_llm_request", fail_request)
    monkeypatch.setattr(feeds, "_backoff", lambda *_args, **_kwargs: pytest.fail("backoff"))
    assert _run_desc(["adguard"]) is False
    assert calls["n"] == 1
    assert feeds._stage_blocked is True


def test_parsers_ignore_reasoning_wrappers():
    desc = _desc_map(
        '{"role":"assistant","reasoning":"because","content":"{\\"adguard\\":{\\"label\\":\\"AdGuard\\",\\"help\\":\\"Ads.\\"}}"}'
    )
    assert desc is not None
    assert desc["adguard"]["label"] == "AdGuard"
    tags = _tags_map('{"adguard":["privacy","threat"]}')
    assert tags == {"adguard": ["privacy", "threat"]}


def _write_ai_config(tmp_path: Path, enabled: bool) -> None:
    (tmp_path / "etc" / "ezui" / "config.yaml").write_text(
        f"ai_descriptions: {'true' if enabled else 'false'}\n",
        encoding="utf-8",
    )


def _save_ai(feeds, enabled: bool, key: object) -> bool:
    return feeds.apply_ai_settings(enabled, feeds.check_ai_settings(enabled, key))


def test_check_ai_key_uses_account_key_endpoint(
    monkeypatch: pytest.MonkeyPatch,
):
    from ezui.core import feeds

    requests = []
    responses = [_ChunkedResponse([b'{"valid":true}']), _ChunkedResponse([b'{"valid":false}'])]

    def fake_urlopen(request, timeout=0):
        requests.append((request, timeout))
        return responses.pop(0)

    monkeypatch.setattr(feeds, "_llm_urlopen", fake_urlopen)
    feeds._check_ai_key("sk_valid")
    request, timeout = requests[0]
    assert request.full_url == feeds.LLM_KEY_URL
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer sk_valid"
    assert timeout == feeds.LLM_KEY_CHECK_TIMEOUT_S
    with pytest.raises(ValueError, match="rejected"):
        feeds._check_ai_key("sk_flagged")


def test_check_ai_key_rejects_unauthorized_response(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import feeds

    def unauthorized(_request, timeout=0):
        raise urllib.error.HTTPError(
            feeds.LLM_KEY_URL, 401, "unauthorized", {}, io.BytesIO(b"invalid key")
        )

    monkeypatch.setattr(feeds, "_llm_urlopen", unauthorized)
    with pytest.raises(ValueError, match="rejected"):
        feeds._check_ai_key("sk_bad")


def test_check_ai_key_reports_verification_failure(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import feeds

    def down(_request, timeout=0):
        raise OSError("network down")

    monkeypatch.setattr(feeds, "_llm_urlopen", down)
    with pytest.raises(ValueError, match="Could not verify"):
        feeds._check_ai_key("sk_valid")


def test_ai_settings_masks_the_saved_key_and_blank_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: None)
    assert feeds.ai_settings() == {"enabled": True, "key_set": False, "key_preview": ""}

    key_path = tmp_path / "etc" / "ezui" / "pollinations.key"
    key_path.parent.mkdir(parents=True)
    key_path.write_text("sk_existing_secret\n", encoding="utf-8")
    key_path.chmod(0o600)

    info = feeds.ai_settings()
    assert info == {"enabled": True, "key_set": True, "key_preview": "sk_e…"}
    assert "sk_existing_secret" not in str(info)
    assert _save_ai(feeds, True, "") is False
    assert key_path.read_text(encoding="utf-8") == "sk_existing_secret\n"


@pytest.mark.parametrize("bad_key", ["****", "bad key", "sk_ключ"])
def test_save_ai_settings_rejects_invalid_key_without_changing_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_key: str
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: None)
    key_path = tmp_path / "etc" / "ezui" / "pollinations.key"
    key_path.parent.mkdir(parents=True)
    key_path.write_text("sk_old_key\n", encoding="utf-8")
    _write_ai_config(tmp_path, True)

    with pytest.raises(ValueError, match="valid API key"):
        feeds.check_ai_settings(True, bad_key)
    assert key_path.read_text(encoding="utf-8") == "sk_old_key\n"
    assert feeds.ai_enabled() is True


def test_save_ai_settings_requires_key_when_enabling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    (tmp_path / "etc" / "ezui").mkdir(parents=True)
    _write_ai_config(tmp_path, False)
    from ezui.core import feeds

    calls: list[str] = []
    checked: list[str] = []
    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: calls.append("daemon"))
    monkeypatch.setattr(feeds, "_check_ai_key", lambda key: checked.append(key))
    key_path = tmp_path / "etc" / "ezui" / "pollinations.key"

    with pytest.raises(ValueError, match="required"):
        _save_ai(feeds, True, "")
    assert feeds.ai_enabled() is False
    assert not key_path.exists()
    assert calls == []
    assert checked == []

    assert _save_ai(feeds, True, "sk_valid_key") is True
    assert feeds.ai_enabled() is True
    assert key_path.read_text(encoding="utf-8") == "sk_valid_key\n"
    assert key_path.stat().st_mode & 0o777 == 0o600
    assert calls == ["daemon"]
    assert checked == ["sk_valid_key"]


def test_save_ai_settings_replaces_key_deletes_key_off_and_unblocks_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui.core import feeds

    calls: list[str] = []
    checked: list[str] = []
    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: calls.append("daemon"))
    monkeypatch.setattr(feeds, "_check_ai_key", lambda key: checked.append(key))
    key_path = tmp_path / "etc" / "ezui" / "pollinations.key"
    key_path.parent.mkdir(parents=True)
    key_path.write_text("sk_old_key\n", encoding="utf-8")
    _write_ai_config(tmp_path, True)
    feeds._stage_blocked = True

    assert _save_ai(feeds, True, "sk_new_key") is True
    assert key_path.read_text(encoding="utf-8") == "sk_new_key\n"
    assert key_path.stat().st_mode & 0o777 == 0o600
    assert feeds.ai_enabled() is True
    assert feeds._stage_blocked is False
    assert calls == ["daemon"]
    assert checked == ["sk_new_key"]
    assert _save_ai(feeds, True, "sk_new_key") is False
    assert calls == ["daemon"]

    feeds._stage_blocked = True
    assert _save_ai(feeds, False, "sk_ignored_by_toggle") is True
    assert not key_path.exists()
    assert feeds.ai_enabled() is False
    assert feeds._stage_blocked is False
    assert calls == ["daemon", "daemon"]
    assert _save_ai(feeds, False, "") is False
    assert calls == ["daemon", "daemon"]


def test_ai_disabled_skips_llm_and_reports_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(tmp_path, {"adguard": {"url": "https://example/adguard.txt", "descr": "general"}})
    from ezui.core import feeds

    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: pytest.fail("daemon started"))
    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["standalone"]["adguard"] = {
        "size": 2000,
        "fetched_at": 1_900_000_000,
        "state": "fill_meta",
    }
    feeds._save(cache)
    _write_ai_config(tmp_path, False)

    assert feeds._work_pending() is False
    status = feeds.feed_init_status()
    assert status["pct"] == 100 and status["done"] is True and status["error"] == ""

    monkeypatch.setattr(feeds, "_sync_and_fetch", lambda *, honor_stop: True)
    monkeypatch.setattr(feeds, "_host_ready", lambda *_args: pytest.fail("network used"))
    feeds._worker_main()
    assert feeds._stage_blocked is False


def test_refresh_descriptions_checks_ai_and_key_before_resetting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _package(
        tmp_path,
        {
            "adguard": {"url": "https://example/adguard.txt", "descr": "general"},
            "gone": {"url": "https://example/gone.txt", "descr": "general"},
        },
    )
    from ezui.core import feeds

    calls: list[str] = []
    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: calls.append("daemon"))
    feeds.invalidate_catalog_cache()
    cache = feeds._memory()
    cache["categories"]["standalone"]["adguard"] = {
        "size": 2000,
        "fetched_at": 1_900_000_000,
        "state": "done",
        "name": "AdGuard",
        "desc": "Blocks ads.",
        "tags": ["privacy"],
    }
    cache["categories"]["standalone"]["gone"] = {"state": "missing"}
    feeds._save(cache)

    with pytest.raises(ValueError, match="Turn on AI"):
        feeds.refresh_descriptions()
    assert _catalog(tmp_path)["categories"]["standalone"]["adguard"]["name"] == "AdGuard"
    assert calls == []

    (tmp_path / "etc" / "ezui" / "pollinations.key").write_text("sk_test\n", encoding="utf-8")
    _write_ai_config(tmp_path, False)
    with pytest.raises(ValueError, match="Turn on AI"):
        feeds.refresh_descriptions()
    assert _catalog(tmp_path)["categories"]["standalone"]["adguard"]["state"] == "done"
    assert calls == []

    _write_ai_config(tmp_path, True)
    feeds._stage_blocked = True
    assert feeds.refresh_descriptions() is True
    saved = _catalog(tmp_path)
    entry = saved["categories"]["standalone"]["adguard"]
    assert entry == {
        "size": 2000,
        "fetched_at": 1_900_000_000,
        "state": "fill_meta",
        "name": "AdGuard",
        "desc": "Blocks ads.",
        "tags": ["privacy"],
    }
    assert saved["categories"]["standalone"]["gone"] == {"state": "missing"}
    assert feeds._stage_blocked is False
    assert calls == ["daemon"]
    assert feeds.refresh_descriptions() is False
    assert calls == ["daemon", "daemon"]
    feeds._apply_fetch(saved, "adguard", "ok", 2000, "https://example/adguard.txt")
    assert saved["categories"]["standalone"]["adguard"]["state"] == "fill_meta"
    assert saved["categories"]["standalone"]["adguard"]["name"] == "AdGuard"
