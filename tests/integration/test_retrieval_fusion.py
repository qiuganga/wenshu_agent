import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent.nodes import recall_column, recall_metric
from app.agent.nodes.filter_metric import filter_metric
from app.agent.nodes.filter_table import filter_table
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.ranking.models import ScoredCandidate
from app.config.app_config import app_config
from app.core.context import evaluation_rankings
from app.evaluation.dataset import EvaluationCase, EvaluationDataset
from app.evaluation.runner import EvaluationRunner
from app.repository.mysql.meta_mysql_repository import MetaMySQLRepository
from app.service.query_service import QueryService


def column(table, name):
    return dict(
        id=f"{table}.{name}",
        table_id=table,
        name=name,
        type="int",
        role="measure",
        examples=[],
        alias=[],
        description="",
    )


@pytest.mark.parametrize("kind", ["table", "metric"])
async def test_keyword_recall_fuses_across_batches(monkeypatch, kind):
    module = recall_column if kind == "table" else recall_metric
    node = "column" if kind == "table" else "metric"
    monkeypatch.setattr(module, "llm", SimpleNamespace(ainvoke_json=AsyncMock(return_value=[])))
    first = ScoredCandidate({"id": "a", "table_id": "a", "name": "a"}, 0.95)
    other = ScoredCandidate({"id": "b", "table_id": "b", "name": "b"}, 0.9)
    repo = SimpleNamespace(
        search_batch_with_scores=AsyncMock(return_value=[[first, other]] + [[] for _ in range(15)]),
        search_with_scores=AsyncMock(return_value=[other]),
    )
    embedding = SimpleNamespace(
        aembed_documents=AsyncMock(return_value=[[1.0]] * 16), aembed_query=AsyncMock(return_value=[2.0])
    )
    runtime = SimpleNamespace(
        stream_writer=Mock(),
        context={
            "embedding_client": embedding,
            f"{node}_qdrant_repository": repo,
        },
    )
    state = {"query": "sales", "keywords": [str(i) for i in range(17)]}
    output = await getattr(module, f"recall_{node}")(state, runtime)
    assert output[f"{kind}_vector_scores"] == {"a": 0.95, "b": 0.9}
    assert output[f"{kind}_rrf_scores"] == pytest.approx({"a": 0.5, "b": 0.875})
    assert output[f"retrieved_{node}s"] == [first.payload, other.payload]
    assert repo.search_batch_with_scores.await_count == repo.search_with_scores.await_count == 1


async def test_metadata_merge_batches_sql_preserves_order_and_does_not_mutate_sources():
    direct = column("t1", "id")
    additional = SimpleNamespace(**column("t2", "amount"))
    keys = [SimpleNamespace(**direct), SimpleNamespace(**column("t2", "id"))]
    tables = [SimpleNamespace(id=t, name="name_" + t, role="fact", description="") for t in ("t2", "t1")]
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[[additional], keys, tables]))
    runtime = SimpleNamespace(stream_writer=Mock(), context={"meta_mysql_repository": MetaMySQLRepository(session)})
    state = {
        "retrieved_columns": [direct],
        "retrieved_metrics": [
            {"name": "total", "description": "", "alias": [], "relevant_columns": ["t2.amount", "missing", "t2.amount"]}
        ],
        "retrieved_values": [{"column_id": key, "value": 42} for key in ("t1.id", "t2.amount", "t2.amount", "missing")],
        "table_rrf_scores": {"t1": 0.9},
    }
    result = await merge_retrieved_info(state, runtime)
    assert session.scalars.await_count == 3
    assert [t["name"] for t in result["table_infos"]] == ["name_t1", "name_t2"]
    assert result["table_rrf_scores"] == {"name_t1": 0.9}
    assert [[c["name"] for c in t["columns"]] for t in result["table_infos"]] == [["id"], ["amount", "id"]]
    assert all(t["columns"][0]["examples"] == [42] for t in result["table_infos"])
    assert direct["examples"] == additional.examples == []


async def test_metadata_lookup_chunks_unique_ids_and_skips_empty_lists():
    session = SimpleNamespace(scalars=AsyncMock(return_value=[]))
    repo = MetaMySQLRepository(session)
    assert await repo.get_columns_by_ids([]) == {}
    assert await repo.get_tables_by_ids([]) == {}
    assert await repo.get_key_columns_by_table_ids([]) == {}
    session.scalars.assert_not_called()
    await repo.get_columns_by_ids([str(i) for i in range(501)] + ["1"] * 500)
    assert session.scalars.await_count == 2


class RankingGraph:
    async def astream(self, *, input, context, stream_mode):
        runtime = SimpleNamespace(stream_writer=Mock())
        state = {
            **input,
            "table_infos": [{"name": name, "columns": []} for name in ("a", "b")],
            "metric_infos": [{"name": name, "relevant_columns": []} for name in ("a", "b")],
            "table_vector_scores": {"a": 0.95, "b": 0.9},
            "metric_vector_scores": {"a": 0.95, "b": 0.9},
            "table_rrf_scores": {"a": 0.5, "b": 0.875},
            "metric_rrf_scores": {"a": 0.5, "b": 0.875},
        }
        await filter_table(state, runtime)
        await filter_metric(state, runtime)
        yield {"event": "result", "final_answer": "ok", "result_summary": {}}


async def test_repeatable_offline_evaluation_measures_live_rankings_without_cache_or_public_payload(monkeypatch):
    config = app_config.agent.candidate_ranking
    monkeypatch.setattr(config, "llm_rerank_enabled", False)
    cache = Mock()
    service = QueryService(None, None, None, None, None, None, agent_graph=RankingGraph(), cache_service=cache)
    runner = EvaluationRunner(service)
    dataset = EvaluationDataset(
        version="v1",
        dataset_hash="hash",
        cases=[
            EvaluationCase(id="same", question="query", expected_retrieval=["b"], metadata={"expected_metrics": ["b"]})
        ],
    )
    for weight, expected in [(0, 0.5), (0.2, 1.0)]:
        monkeypatch.setattr(config, "rrf_weight", weight)
        report = (await runner.run(dataset)).to_dict()
        scores = report["cases"][0]["scores"]
        assert scores["retrieval_mrr_at_5"] == expected
        assert scores["metric_retrieval_mrr_at_5"] == expected
        assert "result_match" not in scores
        assert "retrieved_documents" not in json.dumps(report)
        assert evaluation_rankings.get() is None
    cache.build_identity.assert_not_called()


async def test_reference_labels_in_sse_are_never_treated_as_retrieved_evidence():
    async def query(request):
        yield 'data: {"event":"result","data":{"expected_retrieval":["sales"],"final_answer":"ok"}}\n\n'

    runner = EvaluationRunner(SimpleNamespace(query=query))
    case = EvaluationCase(id="labels", question="query", expected_retrieval=["sales"])
    report = await runner.run(EvaluationDataset(version="v1", dataset_hash="hash", cases=[case]))
    assert report.cases[0].scores["retrieval_mrr_at_5"] == 0


async def test_failed_evaluation_resets_capture_context():
    async def query(request):
        yield 'data: {"event":"started"}\n\n'
        raise ConnectionError

    runner = EvaluationRunner(SimpleNamespace(query=query))
    case = EvaluationCase(id="broken", question="query")
    with pytest.raises(ConnectionError):
        await runner.run(EvaluationDataset(version="v1", dataset_hash="hash", cases=[case]))
    assert evaluation_rankings.get() is None
