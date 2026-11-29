import json
from types import SimpleNamespace

import pytest

from app.api.schemas.query_schema import QueryRequest
from app.cache.key_builder import CacheKeyBuilder
from app.cache.models import CacheLookupResult, CacheScope
from app.cache.service import CacheLookupOutcome
from app.core.context import execution_id_ctx_var
from app.service import query_service as query_service_module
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


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["hit", "fill", "error", "close", "release_error"])
async def test_cache_paths_release_admission_and_restore_context(monkeypatch, path):
    controller = QueryAdmissionController(max_global=1, max_per_user=1, timeout_seconds=0.01)
    monkeypatch.setattr(query_service_module, "admission_controller", controller)
    hit = CacheLookupOutcome(
        CacheLookupResult(True, "exact"),
        {"final_answer": "cached", "result_summary": {}},
    )
    cache = FakeCacheService(hit if path in {"hit", "close"} else None)

    async def acquire(identity):
        return None

    async def filled(identity):
        return hit

    async def broken(identity):
        raise RuntimeError("cache unavailable")

    if path == "fill":
        monkeypatch.setattr(cache, "acquire_lease", acquire)
        monkeypatch.setattr(cache, "wait_for_fill", filled)
    if path == "error":
        monkeypatch.setattr(cache, "lookup", broken)
    if path == "release_error":

        async def broken_release(identity, owner):
            raise RuntimeError("cache unavailable")

        monkeypatch.setattr(cache, "release_lease", broken_release)
    token = execution_id_ctx_var.set("parent-execution")
    stream = service(RecordingGraph(), cache).query(QueryRequest(query="hello", user_id="cleanup-user"))
    try:
        if path == "close":
            await anext(stream)
            await anext(stream)
        elif path in {"error", "release_error"}:
            with pytest.raises(RuntimeError, match="cache unavailable"):
                await collect_from_stream(stream)
        else:
            await collect_from_stream(stream)
    finally:
        await stream.aclose()
    try:
        assert controller.snapshot_for("cleanup-user").global_active_queries == 0
        assert execution_id_ctx_var.get() == "parent-execution"
    finally:
        execution_id_ctx_var.reset(token)


async def collect_from_stream(stream):
    return [chunk async for chunk in stream]
