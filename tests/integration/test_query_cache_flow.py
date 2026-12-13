import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.schemas.query_schema import QueryRequest
from app.cache.key_builder import CacheKeyBuilder
from app.cache.models import CacheLookupResult, CacheScope
from app.cache.service import CacheLookupOutcome, QueryCacheService
from app.config.app_config import app_config
from app.service.query_lifecycle import QueryAdmissionController
from app.service.query_service import QueryService


def parse_sse(chunks):
    events = []
    for chunk in chunks:
        for block in chunk.strip().split("\n\n"):
            data = [line.removeprefix("data: ") for line in block.splitlines() if line.startswith("data: ")]
            if data:
                events.append(json.loads("\n".join(data)))
    return events


async def collect(service, request):
    return [chunk async for chunk in service.query(request)]


class RecordingGraph:
    def __init__(self):
        self.calls = 0

    async def astream(self, **kwargs):
        self.calls += 1
        yield {
            "event": "result",
            "node": "interpret_result",
            "message": "Result interpreted",
            "final_answer": "fresh answer",
            "result_summary": {"row_count": 1},
        }


class FakeCacheService:
    def __init__(self, outcome=None):
        self.builder = CacheKeyBuilder(redis_prefix="agent")
        self.outcome = outcome
        self.lookup_calls = 0
        self.write_calls = []
        self.lease_released = False

    def build_identity(self, *, query, user_id, **kwargs):
        return self.builder.identity(query, CacheScope(user_id=user_id, data_version="v1"))

    async def lookup(self, identity):
        self.lookup_calls += 1
        if self.outcome is not None:
            return self.outcome
        return CacheLookupOutcome(CacheLookupResult(False, reason="miss"))

    async def acquire_lease(self, identity):
        return "owner"

    async def wait_for_fill(self, identity):
        return None

    async def release_lease(self, identity, owner):
        self.lease_released = True

    async def write(self, **kwargs):
        self.write_calls.append(kwargs)


def service(graph, cache_service):
    return QueryService(None, None, None, None, None, None, agent_graph=graph, cache_service=cache_service)


@pytest.mark.asyncio
async def test_query_service_exact_cache_hit_does_not_start_agent_or_llm():
    hit = CacheLookupOutcome(
        CacheLookupResult(True, "exact", SimpleNamespace(payload={"final_answer": "cached", "result_summary": {}})),
        {"final_answer": "cached", "result_summary": {}, "cache_hit": True, "cache_type": "exact"},
    )
    graph = RecordingGraph()
    cache = FakeCacheService(hit)

    events = parse_sse(await collect(service(graph, cache), QueryRequest(query="hello", request_id="cache-hit-1")))

    assert [event["event"] for event in events] == ["started", "result", "done"]
    assert events[1]["data"]["final_answer"] == "cached"
    assert events[1]["data"]["cache_type"] == "exact"
    assert graph.calls == 0


@pytest.mark.asyncio
async def test_query_service_cache_miss_executes_agent_and_writes_safe_payload():
    graph = RecordingGraph()
    cache = FakeCacheService()

    events = parse_sse(await collect(service(graph, cache), QueryRequest(query="hello", request_id="cache-miss-1")))

    assert [event["event"] for event in events] == ["started", "result", "done"]
    assert graph.calls == 1
    assert len(cache.write_calls) == 1
    assert cache.write_calls[0]["payload"]["final_answer"] == "fresh answer"
    assert cache.lease_released is True


def test_query_cache_identity_is_user_scope_isolated():
    cache = FakeCacheService()

    user_a = cache.build_identity(query="hello", user_id="u1")
    user_b = cache.build_identity(query="hello", user_id="u2")

    assert user_a.query_hash != user_b.query_hash
    assert user_a.scope_hash != user_b.scope_hash


def test_fusion_rollout_does_not_reuse_peak_only_cache_entries(monkeypatch):
    cache = QueryCacheService.from_app_config()
    config = app_config.agent.candidate_ranking
    monkeypatch.setattr(config, "enabled", True)
    monkeypatch.setattr(config, "rrf_weight", 0.0)
    peak = cache.build_identity(query="sales", user_id="u")
    monkeypatch.setattr(config, "rrf_weight", 0.2)
    fused = cache.build_identity(query="sales", user_id="u")
    assert peak.scope_hash != fused.scope_hash
    assert peak.query_hash != fused.query_hash


def test_row_limit_is_part_of_the_cache_and_lease_scope():
    cache = QueryCacheService.from_app_config()
    small = cache.build_identity(query="same", user_id="u", max_rows=1)
    large = cache.build_identity(query="same", user_id="u", max_rows=2)
    assert small.scope_hash != large.scope_hash
    assert small.query_hash != large.query_hash
    assert cache.key_builder.lease_key(small) != cache.key_builder.lease_key(large)


@pytest.mark.asyncio
async def test_waiter_recognizes_fill_without_semantic_recall(monkeypatch):
    cache = QueryCacheService.from_app_config()
    cache.enabled = cache.exact_enabled = cache.semantic_enabled = True
    identity = cache.build_identity(query="same", user_id="u")
    monkeypatch.setattr(cache.lease, "redis_client", lambda: object())
    cache.lease.wait_timeout_seconds = 1
    hit = CacheLookupResult(True, "exact", SimpleNamespace(payload={"final_answer": "cached"}))
    cache.exact_cache.load = AsyncMock(side_effect=[CacheLookupResult(False), hit])
    cache.semantic_cache.lookup = AsyncMock()
    outcome = await cache.wait_for_fill(identity)
    assert outcome.hit and outcome.payload["final_answer"] == "cached"
    assert cache.exact_cache.load.await_count == 2
    cache.semantic_cache.lookup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["direct", "wait", "close", "failure"])
async def test_cache_exit_releases_slot(monkeypatch, scenario):
    controller = QueryAdmissionController(max_global=1, max_per_user=1, timeout_seconds=0.01)
    monkeypatch.setattr("app.service.query_service.admission_controller", controller)
    graph = RecordingGraph()
    hit = CacheLookupOutcome(CacheLookupResult(True, "exact"), {"final_answer": "cached"})
    cache = FakeCacheService(hit)
    if scenario == "wait":
        cache.outcome = None
        cache.acquire_lease = AsyncMock(return_value=None)
        cache.wait_for_fill = AsyncMock(return_value=hit)
    elif scenario == "failure":
        cache.lookup = AsyncMock(side_effect=ConnectionError("private data"))
    stream = service(graph, cache).query(QueryRequest(query="hello", user_id="u", request_id="slot-" + scenario))
    if scenario == "close":
        chunks = [await anext(stream), await anext(stream)]
        await stream.aclose()
        expected = ["started", "result"]
    else:
        chunks = [chunk async for chunk in stream]
        expected = ["started", "error" if scenario == "failure" else "result", "done"]
    assert [event["event"] for event in parse_sse(chunks)] == expected
    assert "private data" not in "".join(chunks)
    assert controller.snapshot_for("u").global_active_queries == 0
    assert graph.calls == 0


@pytest.mark.asyncio
async def test_cache_release_failure_cannot_leak_admission_slot(monkeypatch):
    controller = QueryAdmissionController(max_global=1, max_per_user=1, timeout_seconds=0.01)
    monkeypatch.setattr("app.service.query_service.admission_controller", controller)
    cache = FakeCacheService()
    cache.release_lease = AsyncMock(side_effect=ConnectionError)
    with pytest.raises(ConnectionError):
        await collect(service(RecordingGraph(), cache), QueryRequest(query="hello", user_id="u"))
    cache.release_lease.assert_awaited_once()
    assert controller.snapshot_for("u").global_active_queries == 0
