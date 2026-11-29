import asyncio

import pytest
from fastapi import FastAPI, Response
from starlette.testclient import TestClient

from app.api.routers import health_router as health_module


def patch_checks(monkeypatch, check):
    for name in ("_check_mysql", "_check_qdrant", "_check_es", "_check_redis", "_check_embedding"):
        monkeypatch.setattr(health_module, name, check)


@pytest.mark.asyncio
async def test_readiness_checks_start_concurrently(monkeypatch):
    started = 0
    all_started = asyncio.Event()

    async def check(*args):
        nonlocal started
        started += 1
        if started == 6:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=0.2)
        return True

    patch_checks(monkeypatch, check)
    response = await health_module.ready(Response())
    assert started == 6
    assert response["status"] == "ok"
    assert all(response["checks"].values())


@pytest.mark.asyncio
async def test_readiness_cancellation_cleans_all_probes(monkeypatch):
    started = 0
    stopped = 0
    all_started = asyncio.Event()

    async def check(*args):
        nonlocal started, stopped
        started += 1
        if started == 6:
            all_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped += 1

    patch_checks(monkeypatch, check)
    worker = asyncio.create_task(health_module.ready(Response()))
    await asyncio.wait_for(all_started.wait(), timeout=2)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert stopped == 6


@pytest.mark.parametrize("failure", [False, True])
def test_readiness_http_status_reflects_dependencies(monkeypatch, failure):
    async def check(*args):
        if failure:
            raise RuntimeError("dependency down")
        return True

    patch_checks(monkeypatch, check)
    app = FastAPI()
    app.include_router(health_module.health_router)
    with TestClient(app) as client:
        response = client.get("/health/ready")
    assert response.status_code == (503 if failure else 200)
    assert response.json()["status"] == ("degraded" if failure else "ok")


@pytest.mark.asyncio
async def test_probe_timeout_cancels_checks_and_returns_degraded(monkeypatch):
    stopped = 0

    async def check(*args):
        nonlocal stopped
        try:
            await asyncio.Event().wait()
        finally:
            stopped += 1

    patch_checks(monkeypatch, check)
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT_SECONDS", 0.01)
    response = Response()
    result = await health_module.ready(response)
    assert response.status_code == 503
    assert result["status"] == "degraded"
    assert not any(result["checks"].values())
    assert stopped == 6
