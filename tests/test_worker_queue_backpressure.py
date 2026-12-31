"""Offline regressions for executor queue deadlines and bounded article batches."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from mcp_trendpulse import news
from mcp_trendpulse._blocking_workers import run_worker_with_slot
from mcp_trendpulse.errors import ProviderTimeoutError, ProviderUnavailableError


async def _wait_for_slot(slot):
    async def check():
        while not slot.acquire(blocking=False):
            await asyncio.sleep(0.005)
        slot.release()

    await asyncio.wait_for(check(), timeout=3)


@pytest.mark.parametrize("family", ["trends", "feed", "preflight", "scraper", "nlp"])
@pytest.mark.parametrize("abandon", ["timeout", "cancel"])
def test_queued_worker_never_invokes_after_abandonment(monkeypatch, family, abandon):
    """Use a real one-thread executor occupied by an unrelated operation."""
    calls = []
    slot = threading.BoundedSemaphore(1)

    def invoke(*args):
        calls.append(True)
        return []

    if family == "trends":
        slots, deadline = "_TRENDS_WORKER_SLOTS", "TRENDS_OPERATION_TIMEOUT_SECONDS"

        async def call():
            return await news._call_trends_async("categories", invoke)

        timeout_error = ProviderTimeoutError
        saturation_error = ProviderUnavailableError
    elif family == "feed":
        slots, deadline = "_GOOGLE_NEWS_WORKER_SLOTS", "GOOGLE_NEWS_OPERATION_TIMEOUT_SECONDS"
        client = SimpleNamespace(get_news=invoke)

        async def call():
            return await news._call_google_news_async(client, "get_news", "test")

        timeout_error = ProviderTimeoutError
        saturation_error = ProviderUnavailableError
    elif family == "preflight":
        slots, deadline = "_ARTICLE_PREFLIGHT_WORKER_SLOTS", "ARTICLE_PREFLIGHT_TIMEOUT_SECONDS"

        async def call():
            return await news._call_article_preflight(invoke)

        timeout_error = ValueError
        saturation_error = ValueError
    elif family == "scraper":
        slots, deadline = "_ARTICLE_SCRAPER_WORKER_SLOTS", "ARTICLE_SCRAPER_TIMEOUT_SECONDS"
        monkeypatch.setattr(news, "download_article_with_scraper", invoke)

        async def call():
            return await news._download_article_with_worker_slot("https://example.com", None)

        timeout_error = None
        saturation_error = None
    else:
        slots, deadline = "_ARTICLE_NLP_WORKER_SLOTS", "ARTICLE_NLP_TIMEOUT_SECONDS"

        async def call():
            article = SimpleNamespace(summary="", keywords=[])
            return await news._enrich_article_nlp(article, 0, nlp_runner=invoke)

        timeout_error = None
        saturation_error = None

    monkeypatch.setattr(news, slots, slot)
    monkeypatch.setattr(news, deadline, 0.05 if abandon == "timeout" else 10)

    async def scenario():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()

        def occupy():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)

        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        blocker = loop.run_in_executor(None, occupy)
        task = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task = asyncio.create_task(call())
            await asyncio.sleep(0)
            assert not slot.acquire(blocking=False)
            if abandon == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif timeout_error:
                with pytest.raises(timeout_error):
                    await task
            else:
                assert await task is None

            # Still physically queued; repeated requests cannot enqueue
            # additional abandoned jobs or start a provider operation.
            assert not slot.acquire(blocking=False)
            for _ in range(10):
                if saturation_error:
                    with pytest.raises(saturation_error):
                        await call()
                else:
                    assert await call() is None
            assert calls == []
        finally:
            release.set()
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await blocker

        await _wait_for_slot(slot)
        assert calls == []
        monkeypatch.setattr(news, deadline, 2)
        await call()
        assert calls == [True]
        await _wait_for_slot(slot)

    # Own the loop/executor so other test loops cannot affect queue state.
    asyncio.run(scenario())


async def test_worker_submission_failure_returns_slot(monkeypatch):
    slot = threading.BoundedSemaphore(1)
    assert slot.acquire(blocking=False)

    def fail(*args):
        raise RuntimeError("executor rejected submission")

    monkeypatch.setattr(asyncio.get_running_loop(), "run_in_executor", fail)
    with pytest.raises(RuntimeError, match="executor rejected"):
        await run_worker_with_slot(slot, lambda: None, timeout=1)
    assert slot.acquire(blocking=False)
    slot.release()


async def test_worker_preserves_context_and_releases_after_exception():
    value = ContextVar("worker_test", default=None)
    token = value.set("caller-local")
    slot = threading.BoundedSemaphore(1)
    try:
        assert slot.acquire(blocking=False)
        assert await run_worker_with_slot(slot, value.get, timeout=2) == "caller-local"

        def fail():
            raise LookupError("synthetic worker failure")

        assert slot.acquire(blocking=False)
        with pytest.raises(LookupError):
            await run_worker_with_slot(slot, fail, timeout=2)
        assert slot.acquire(blocking=False)
        slot.release()
    finally:
        value.reset(token)


async def test_worker_expired_before_dispatch_does_not_invoke():
    slot = threading.BoundedSemaphore(1)
    assert slot.acquire(blocking=False)
    invoked = threading.Event()
    with pytest.raises(TimeoutError):
        await run_worker_with_slot(slot, invoked.set, timeout=0)
    await _wait_for_slot(slot)
    assert not invoked.is_set()


async def test_full_feed_uses_only_four_runner_tasks(monkeypatch):
    created = []
    original = asyncio.create_task

    def track(coro, *args, **kwargs):
        task = original(coro, *args, **kwargs)
        created.append(task)
        return task

    async def download(url):
        await asyncio.sleep(0)
        return SimpleNamespace(text="Article text", title=url)

    monkeypatch.setattr(news.asyncio, "create_task", track)
    monkeypatch.setattr(news, "download_article", download)
    inputs = [{"url": f"https://example.com/{i}"} for i in range(news.GOOGLE_NEWS_MAX_RESULTS)]
    result = await news.process_gnews_articles(inputs, nlp=False)
    assert [a.title for a in result] == [x["url"] for x in inputs]
    assert len(created) == news.ARTICLE_PROCESS_CONCURRENCY
    assert all(t.done() for t in created)


async def test_cancelled_batch_starts_no_further_items_or_progress(monkeypatch):
    entered = asyncio.Event()
    seen = []
    stopped = []

    async def download(url):
        seen.append(url)
        if len(seen) == 2:
            entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.append(url)

    progress = AsyncMock()
    monkeypatch.setattr(news, "download_article", download)
    inputs = [{"url": f"https://example.com/{i}"} for i in range(20)]
    task = asyncio.create_task(news.process_gnews_articles(
        inputs, nlp=False, max_concurrency=2, report_progress=progress
    ))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert seen == [x["url"] for x in inputs[:2]]
    assert sorted(stopped) == sorted(seen)
    progress.assert_not_awaited()


async def test_oversized_feed_rejected_before_download(monkeypatch):
    download = AsyncMock()
    monkeypatch.setattr(news, "download_article", download)
    with pytest.raises(ProviderUnavailableError) as exc:
        await news.process_gnews_articles(
            [{"url": "https://example.com/article"}] * (news.GOOGLE_NEWS_MAX_RESULTS + 1),
            nlp=False,
        )
    assert exc.value.operation == "process_articles"
    download.assert_not_awaited()


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 5, "2"])
async def test_invalid_article_concurrency_rejected_before_download(monkeypatch, limit):
    download = AsyncMock()
    monkeypatch.setattr(news, "download_article", download)
    with pytest.raises(ValueError, match="Article concurrency"):
        await news.process_gnews_articles(
            [{"url": "https://example.com/article"}], max_concurrency=limit
        )
    download.assert_not_awaited()
