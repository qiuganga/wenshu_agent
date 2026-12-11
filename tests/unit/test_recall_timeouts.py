import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from app.agent.nodes import recall_column as recall_column_module
from app.agent.nodes import recall_metric as recall_metric_module
from app.agent.nodes import recall_value as recall_value_module
from app.agent.nodes._recall_utils import recall_embedding_batches, search_recall_candidates
from app.agent.ranking.models import ScoredCandidate
from app.config.app_config import app_config
from app.service.query_lifecycle import QueryLifecycleError


class SlowLLM:
    async def ainvoke_json(self, _prompt_name, _payload):
        await asyncio.sleep(0.05)
        return ["slow"]


class EmptyLLM:
    async def ainvoke_json(self, _prompt_name, _payload):
        return []


class FakeEmbedding:
    async def aembed_documents(self, keywords):
        return [[0.1, 0.2] for _ in keywords]

    async def aembed_query(self, _keyword):
        return [0.1, 0.2]


class FakeQdrantRepository:
    async def search_with_scores(self, _embedding):
        return []


class FakeValueRepository:
    async def search(self, _keyword):
        return []


class FailingValueRepository:
    async def search(self, _keyword):
        raise RuntimeError("service unavailable")


def runtime_for(context):
    return SimpleNamespace(stream_writer=lambda _event: None, context=context)


@pytest.mark.asyncio
async def test_recall_column_keyword_expansion_timeout_falls_back(monkeypatch):
    monkeypatch.setattr(app_config.agent, "recall_timeout_seconds", 0.001)
    monkeypatch.setattr(recall_column_module, "llm", SlowLLM())

    result = await recall_column_module.recall_column(
        {"query": "查询销售额", "keywords": ["销售额"]},
        runtime_for(
            {
                "embedding_client": FakeEmbedding(),
                "column_qdrant_repository": FakeQdrantRepository(),
            }
        ),
    )

    assert result["retrieved_columns"] == []


@pytest.mark.asyncio
async def test_recall_metric_keyword_expansion_timeout_falls_back(monkeypatch):
    monkeypatch.setattr(app_config.agent, "recall_timeout_seconds", 0.001)
    monkeypatch.setattr(recall_metric_module, "llm", SlowLLM())

    result = await recall_metric_module.recall_metric(
        {"query": "查询销售额", "keywords": ["销售额"]},
        runtime_for(
            {
                "embedding_client": FakeEmbedding(),
                "metric_qdrant_repository": FakeQdrantRepository(),
            }
        ),
    )

    assert result["retrieved_metrics"] == []


@pytest.mark.asyncio
async def test_recall_value_keyword_expansion_timeout_falls_back(monkeypatch):
    monkeypatch.setattr(app_config.agent, "recall_timeout_seconds", 0.001)
    monkeypatch.setattr(recall_value_module, "llm", SlowLLM())

    result = await recall_value_module.recall_value(
        {"query": "查询销售额", "keywords": ["销售额"]},
        runtime_for({"value_es_repository": FakeValueRepository()}),
    )

    assert result["retrieved_values"] == []


@pytest.mark.asyncio
async def test_recall_value_external_error_falls_back(monkeypatch):
    monkeypatch.setattr(recall_value_module, "llm", EmptyLLM())

    result = await recall_value_module.recall_value(
        {"query": "查询销售额", "keywords": ["销售额"]},
        runtime_for({"value_es_repository": FailingValueRepository()}),
    )

    assert result["retrieved_values"] == []


@pytest.mark.parametrize("node_name", ["recall_column", "recall_metric"])
async def test_vector_recall_batches_unique_keywords_in_order(monkeypatch, node_name):
    module, repository_key = {
        "recall_column": (recall_column_module, "column_qdrant_repository"),
        "recall_metric": (recall_metric_module, "metric_qdrant_repository"),
    }[node_name]
    keywords = [str(i) for i in range(18)]
    embed_batch = AsyncMock(side_effect=lambda texts: [[float(text)] for text in texts])
    embed_one = AsyncMock()
    search = AsyncMock()
    batch_search = AsyncMock(side_effect=lambda vectors: [[] for _ in vectors])
    monkeypatch.setattr(module, "llm", SimpleNamespace(ainvoke_json=AsyncMock(return_value=["0", "16", "17"])))

    await getattr(module, node_name)(
        {"query": "sales", "keywords": keywords[:16]},
        runtime_for(
            {
                "embedding_client": SimpleNamespace(aembed_documents=embed_batch, aembed_query=embed_one),
                repository_key: SimpleNamespace(search_with_scores=search, search_batch_with_scores=batch_search),
            }
        ),
    )

    assert embed_batch.await_args_list == [call(keywords[:16]), call(keywords[16:])]
    embed_one.assert_not_called()
    assert batch_search.await_args_list == [call([[float(i)] for i in range(16)]), call([[16.0], [17.0]])]
    search.assert_not_called()


@pytest.mark.parametrize("batch_result", [RuntimeError("batch rejected"), TimeoutError(), [[99.0]], [[99.0], None]])
async def test_invalid_batch_falls_back_without_using_misaligned_vectors(batch_result):
    async def embed_batch(_keywords):
        if isinstance(batch_result, Exception):
            raise batch_result
        return batch_result

    embed_one = AsyncMock(side_effect=[[1.0], []])
    batches = [
        batch
        async for batch in recall_embedding_batches(
            ["first", "second"], embed_batch=embed_batch, embed_one=embed_one, state={}, node="recall_column"
        )
    ]

    assert batches == [[[1.0]]]
    assert embed_one.await_args_list == [call("first"), call("second")]


@pytest.mark.parametrize("budget_expired", [True, False])
async def test_batch_cancellation_and_exhausted_budget_do_not_start_single_requests(budget_expired):
    embed_batch = AsyncMock(side_effect=asyncio.CancelledError)
    embed_one = AsyncMock()
    state = {"budget": {"deadline": 0}} if budget_expired else {}
    with pytest.raises(QueryLifecycleError if budget_expired else asyncio.CancelledError):
        async for _ in recall_embedding_batches(
            ["first", "second"], embed_batch=embed_batch, embed_one=embed_one, state=state, node="recall_metric"
        ):
            pytest.fail("Recall must stop before yielding any vectors")

    assert embed_batch.call_count == (0 if budget_expired else 1)
    embed_one.assert_not_called()


async def test_qdrant_batch_error_falls_back_in_order_and_keeps_scores():
    first = ScoredCandidate({"id": "first"}, 0.6)
    second = ScoredCandidate({"id": "second"}, 0.9)
    batch_search = AsyncMock(side_effect=ValueError("batch response count does not match"))
    search = AsyncMock(side_effect=[[first], [second]])
    repository = SimpleNamespace(search_batch_with_scores=batch_search, search_with_scores=search)
    vectors = [[1.0], [2.0]]

    candidates = [
        candidate async for candidate in search_recall_candidates(repository, vectors, state={}, node="recall_column")
    ]

    batch_search.assert_awaited_once_with(vectors)
    assert search.await_args_list == [call(vectors[0]), call(vectors[1])]
    assert candidates == [first, second]


async def test_qdrant_batch_cancellation_does_not_fall_back():
    search = AsyncMock()
    repository = SimpleNamespace(
        search_batch_with_scores=AsyncMock(side_effect=asyncio.CancelledError), search_with_scores=search
    )

    with pytest.raises(asyncio.CancelledError):
        async for _ in search_recall_candidates(repository, [[1.0], [2.0]], state={}, node="recall_metric"):
            pytest.fail("Cancelled search must not yield candidates")
    search.assert_not_called()
