import asyncio
from importlib import import_module

import pytest
from starlette.testclient import TestClient

import main


def test_live_health():
    with TestClient(main.app) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_empty_query_returns_422():
    with TestClient(main.app) as client:
        response = client.post("/api/v1/query", json={"query": "   "})
    assert response.status_code == 422


def test_request_id_header_is_returned():
    with TestClient(main.app) as client:
        response = client.get("/health/live", headers={"X-Request-ID": "test-request-1"})
    assert response.headers["X-Request-ID"] == "test-request-1"


def test_stream_routes_document_sse_only():
    paths = main.app.openapi()["paths"]
    for path in ("/api/v1/query", "/api/query"):
        assert set(paths[path]["post"]["responses"]["200"]["content"]) == {"text/event-stream"}


@pytest.mark.asyncio
async def test_readiness_probes_overlap_and_fail_independently(monkeypatch):
    health = import_module("app.api.routers.health_router")
    entered = 0
    all_started = asyncio.Event()

    async def probe(*args):
        nonlocal entered
        entered += 1
        if entered == 6:
            all_started.set()
        await all_started.wait()
        return True

    async def broken():
        await probe()
        raise ConnectionError

    for name in ("mysql", "qdrant", "redis", "embedding"):
        monkeypatch.setattr(health, "_check_" + name, probe)
    monkeypatch.setattr(health, "_check_es", broken)
    response = await asyncio.wait_for(health.ready(), timeout=1)
    assert response["status"] == "degraded"
    assert response["checks"]["elasticsearch"] is False
    assert sum(response["checks"].values()) == 5
