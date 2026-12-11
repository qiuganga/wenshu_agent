from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.agent.nodes import filter_metric as filter_metric_module
from app.agent.nodes import filter_table as filter_table_module
from app.agent.nodes.filter_metric import filter_metric
from app.agent.nodes.filter_table import filter_table
from app.agent.ranking.reranker import CandidateRerankResult
from app.config.app_config import app_config
from app.security.context import create_security_context


class FakeRankingLLM:
    def __init__(self, result=None, fail: bool = False) -> None:
        self.result = result or CandidateRerankResult()
        self.fail = fail
        self.payloads = []

    async def ainvoke_structured(self, prompt_name, payload, schema, parser=None):
        self.payloads.append((prompt_name, payload, schema))
        if self.fail:
            raise RuntimeError("provider failed")
        return self.result


def _runtime():
    return SimpleNamespace(stream_writer=lambda event: None)


def _table(name, column):
    return {
        "name": name,
        "role": "fact",
        "description": f"{name} table",
        "columns": [{"name": column, "description": column, "alias": [column]}],
    }


def _metric(name, column):
    return {"name": name, "description": name, "alias": [name], "relevant_columns": [column]}


async def test_hybrid_table_ranking_constrains_llm_and_keeps_safe_state(monkeypatch) -> None:
    fake_llm = FakeRankingLLM(
        CandidateRerankResult(
            ordered_candidate_names=["missing", "products", "orders"],
            selected_candidate_names=["missing", "products", "orders"],
            reason_codes=["LLM_RERANK"],
        )
    )
    monkeypatch.setattr(filter_table_module, "llm", fake_llm)
    state = {
        "query": "统计销售金额和商品类别",
        "keywords": ["销售金额", "类别"],
        "table_infos": [_table("orders", "销售金额"), _table("products", "类别")],
        "table_vector_scores": {"orders": 0.8, "products": 0.7},
        "retrieved_values": [],
        "retrieved_metrics": [],
        "metric_infos": [],
    }

    result = await filter_table(state, _runtime())

    assert [table["name"] for table in result["table_infos"]] == ["products", "orders"]
    assert result["table_selection_source"] == "llm_reranked"
    assert "missing" not in [table["name"] for table in result["table_infos"]]
    assert "table_candidate_scores" in result
    assert "embedding" not in str(result).lower()


async def test_hybrid_metric_ranking_falls_back_when_llm_fails(monkeypatch) -> None:
    fake_llm = FakeRankingLLM(fail=True)
    monkeypatch.setattr(filter_metric_module, "llm", fake_llm)
    state = {
        "query": "GMV 销售金额",
        "keywords": ["GMV"],
        "metric_infos": [_metric("GMV", "amount"), _metric("Refund", "refund_amount")],
        "metric_vector_scores": {"GMV": 0.9},
        "table_infos": [_table("orders", "amount")],
    }

    result = await filter_metric(state, _runtime())

    assert [metric["name"] for metric in result["metric_infos"]][0] == "GMV"
    assert result["metric_selection_source"] == "deterministic_fallback"
    assert fake_llm.payloads


async def test_adaptive_cutoff_prunes_vector_tail_and_preserves_independent_evidence(monkeypatch):
    monkeypatch.setattr(filter_table_module, "llm", FakeRankingLLM())
    config = app_config.agent.candidate_ranking
    monkeypatch.setattr(config, "foreign_keys", {})
    monkeypatch.setattr(config, "llm_rerank_enabled", False)
    monkeypatch.setattr(config, "deterministic_top_k_tables", 20)
    scores = [0.96, 0.92, 0.89, 0.86, 0.25, 0.22, 0.20, 0.19, 0.18, 0.17, 0.16, 0.15]
    state = {
        "query": "revenue",
        "table_infos": [_table(f"t{i}", f"c{i}") for i in range(13)],
        "table_vector_scores": {f"t{i}": score for i, score in enumerate(scores)},
        "retrieved_columns": [{"name": f"c{i}"} for i in range(12)],
        "metric_infos": [_metric("revenue", "t11.c11")],
        "retrieved_values": [{"table_name": "t10"}],
    }
    monkeypatch.setattr(config, "adaptive_table_retrieval", False)
    before = await filter_table(state, _runtime())
    monkeypatch.setattr(config, "adaptive_table_retrieval", True)
    after = await filter_table(state, _runtime())
    assert len(before["table_candidate_scores"]) == 13
    assert {t["table_name"] for t in after["table_candidate_scores"]} == {
        f"t{i}" for i in [0, 1, 2, 3, 4, 5, 10, 11, 12]
    }


async def test_one_hop_recovers_missing_join_table_within_budget_and_acl(monkeypatch):
    monkeypatch.setattr(filter_table_module, "llm", FakeRankingLLM())
    config = app_config.agent.candidate_ranking
    monkeypatch.setattr(config, "llm_rerank_enabled", False)
    monkeypatch.setattr(config, "max_selected_tables", 3)
    db = app_config.db_dw.database
    monkeypatch.setattr(
        config,
        "foreign_keys",
        {
            f"{db}.bridge.customer_id": "customers.id",
            f"{db}.products.id": "bridge.product_id",
            f"{db}.archive.bridge_id": "bridge.customer_id",
            f"{db}.audit.customer_id": "customers.id",
            "other.unrelated.id": "products.id",
        },
    )
    tables = [_table("customers", "email"), _table("products", "price")]
    for t in tables:
        t["columns"].append({"name": "id"})
    state = {"query": "email price", "keywords": ["email", "price"], "table_infos": tables}
    repo = AsyncMock()
    repo.get_table_info_by_id.return_value = SimpleNamespace(name="bridge", role="fact", description="")
    repo.get_key_columns_by_table_id.return_value = [
        SimpleNamespace(name=k, type="int", role="foreign_key") for k in ["customer_id", "product_id", "private_id"]
    ]
    runtime = _runtime()
    runtime.context = {
        "meta_mysql_repository": repo,
        "security_context": create_security_context(user_id="reader", permissions=["*:*"]),
    }
    monkeypatch.setattr(config, "adaptive_table_retrieval", False)
    before = await filter_table(state, runtime)
    assert {t["name"] for t in before["table_infos"]} == {"customers", "products"}
    monkeypatch.setattr(config, "adaptive_table_retrieval", True)
    after = await filter_table(state, runtime)
    assert after["relationship_summary"]["fk_neighbors"] == ["bridge"]
    assert {t["name"] for t in after["table_infos"]} == {"customers", "products", "bridge"}
    assert [c["name"] for c in after["table_infos"][-1]["columns"]] == ["customer_id", "product_id"]
    assert [c["description"] for c in after["table_infos"][-1]["columns"]] == [
        "Joins to: customers.id",
        "Joins to: products.id",
    ]
    repo.get_table_info_by_id.assert_awaited_once_with("bridge")
    repo.reset_mock()
    runtime.context["security_context"] = create_security_context(
        user_id="restricted", permissions=[f"database:{db}:read", "table:read"]
    )
    restricted = await filter_table(state, runtime)
    assert restricted["relationship_summary"]["fk_neighbors"] == []
    repo.get_table_info_by_id.assert_not_awaited()
