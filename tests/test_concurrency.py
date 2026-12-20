import asyncio

import httpx
from fastapi import FastAPI

from banking.middleware.concurrency import FALLBACK_LIMIT, ConcurrencyLimitMiddleware
from banking.services import runtime_settings
from banking.services.config import set_config


def build_app(get_limit):
    app = FastAPI()
    app.add_middleware(ConcurrencyLimitMiddleware, get_limit=get_limit)

    @app.get("/slow")
    async def slow():
        await asyncio.sleep(0.2)
        return {"ok": True}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("handler crashed")

    return app


def fire(app, count, path="/slow"):
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(*[client.get(path) for _ in range(count)])
        return sorted(r.status_code for r in responses)

    return asyncio.run(run())


def test_requests_over_the_limit_get_503():
    assert fire(build_app(lambda: 2), 5) == [200, 200, 503, 503, 503]


def test_everything_passes_when_limit_is_high_enough():
    assert fire(build_app(lambda: 10), 5) == [200] * 5


def test_limit_of_one_is_a_serious_fault():
    assert fire(build_app(lambda: 1), 4) == [200, 503, 503, 503]


def test_limit_change_takes_effect_on_the_next_requests():
    limit = {"value": 1}
    app = build_app(lambda: limit["value"])
    assert fire(app, 3) == [200, 503, 503]
    limit["value"] = 3
    assert fire(app, 3) == [200, 200, 200]


def test_unreadable_setting_falls_back_to_a_safe_limit():
    def broken():
        raise RuntimeError("database down")

    assert fire(build_app(broken), FALLBACK_LIMIT + 2) == [200] * FALLBACK_LIMIT + [503] * 2


def test_failing_setting_is_not_retried_on_every_request():
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("database down")

    app = build_app(broken)
    for _ in range(3):
        assert fire(app, 1) == [200]
    assert len(calls) == 1


def test_slots_are_freed_even_if_the_handler_crashes():
    app = build_app(lambda: 1)
    assert fire(app, 1, "/boom") == [500]
    assert fire(app, 1) == [200]


def test_rejection_is_logged(caplog):
    with caplog.at_level("WARNING", logger="banking-api"):
        fire(build_app(lambda: 1), 3)
    assert any("Request rejected" in r.message for r in caplog.records)


def test_cached_setting_refreshes_after_ttl():
    calls = []

    def loader(key):
        calls.append(key)
        return len(calls)

    runtime_settings.clear_cache()
    assert runtime_settings.get_cached_setting("k", ttl=60, loader=loader) == 1
    assert runtime_settings.get_cached_setting("k", ttl=60, loader=loader) == 1  # from memory
    assert runtime_settings.get_cached_setting("k", ttl=0, loader=loader) == 2  # expired
    runtime_settings.clear_cache()


def test_cached_setting_uses_last_value_if_database_fails():
    runtime_settings.clear_cache()
    runtime_settings.get_cached_setting("k", ttl=0, loader=lambda key: 7)

    def broken(key):
        raise RuntimeError("database down")

    assert runtime_settings.get_cached_setting("k", ttl=0, loader=broken) == 7
    runtime_settings.clear_cache()


def test_cache_reads_the_real_setting(session_factory):
    runtime_settings.configure_session_factory(session_factory)
    try:
        assert runtime_settings.get_cached_setting("request_concurrency_limit") == 20
        set_config("request_concurrency_limit", 1, session_factory=session_factory)
        runtime_settings.clear_cache()
        assert runtime_settings.get_cached_setting("request_concurrency_limit") == 1
    finally:
        runtime_settings.configure_session_factory(None)