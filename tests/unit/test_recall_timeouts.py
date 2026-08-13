import asyncio
from types import SimpleNamespace

import pytest

from app.agent.nodes import recall_column as recall_column_module
from app.agent.nodes import recall_metric as recall_metric_module
from app.agent.nodes import recall_value as recall_value_module
from app.config.app_config import app_config


class SlowLLM:
    async def ainvoke_json(self, _prompt_name, _payload):
        await asyncio.sleep(0.05)
        return ["slow"]


class EmptyLLM:
    async def ainvoke_json(self, _prompt_name, _payload):
        return []


class FakeEmbedding:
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
