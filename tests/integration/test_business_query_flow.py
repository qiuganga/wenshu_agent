import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from app.agent.graph import build_agent_graph, default_agent_nodes
from app.agent.nodes import correct_sql, generate_sql, plan_query
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.nodes.security_validate_sql import security_validate_sql
from app.agent.schemas.query_plan import QueryPlan
from app.agent.state import create_initial_state
from app.api.schemas.query_schema import QueryRequest
from app.config.app_config import app_config
from app.llm.prompt_manager import prompt_template_manager
from app.security.context import create_security_context
from app.service.query_lifecycle import QueryAdmissionController
from app.service.query_service import QueryService


async def test_ambiguous_query_short_circuits_then_explicit_question_runs(monkeypatch):
    controller = QueryAdmissionController(max_global=1, max_per_user=1, timeout_seconds=0.1)
    monkeypatch.setattr("app.service.query_service.admission_controller", controller)
    audit = Mock()
    monkeypatch.setattr("app.service.query_service.log_query_audit", audit)
    cache = Mock()
    cache.lookup = AsyncMock(
        return_value=SimpleNamespace(
            hit=True, result=SimpleNamespace(hit=True, cache_type="exact"), payload={"final_answer": "cached"}
        )
    )
    graph = Mock()
    service = QueryService(None, None, None, None, None, None, agent_graph=graph, cache_service=cache)

    async def collect(query):
        chunks = [c async for c in service.query(QueryRequest(query=query, user_id="test"))]
        return [json.loads(c.split("data: ", 1)[1]) for c in chunks]

    events = await collect("查询2025年各地区销售情况")
    assert [e["event"] for e in events] == ["started", "result", "done"]
    assert events[1]["node"] == "clarify_query"
    assert "销量" in events[1]["data"]["final_answer"]
    assert "销售额" in events[1]["data"]["final_answer"]
    assert "查询2025年各地区销售额" in events[1]["data"]["final_answer"]
    assert audit.call_args.kwargs["final_status"] == "clarification"
    assert controller.snapshot_for("test").global_active_queries == 0
    graph.astream.assert_not_called()
    cache.build_identity.assert_not_called()
    next_events = await collect("查询各地区销售额")
    assert next_events[1]["node"] == "cache"
    cache.lookup.assert_awaited_once()


@pytest.mark.parametrize("context", [None, {"security_context": create_security_context(user_id="x", permissions=[])}])
async def test_no_semantic_retry_without_permissions(context):
    state = {
        "query": "查询销售额",
        "sql": "SELECT AVG(order_amount) FROM fact_order",
        "table_infos": [{"name": "fact_order", "columns": [{"name": "order_amount"}]}],
    }
    update = await security_validate_sql(state, SimpleNamespace(context=context, stream_writer=Mock()))
    assert update["permission_decision"] == "DENY"
    assert update["error_code"] != "SQL_SEMANTIC_MISMATCH"
    assert update["retryable"] is False


async def test_catalog_requests_real_metadata_without_inventing_unavailable_tables():
    repository = SimpleNamespace(
        get_columns_by_ids=AsyncMock(return_value={}),
        get_tables_by_ids=AsyncMock(return_value={}),
        get_key_columns_by_table_ids=AsyncMock(return_value={}),
    )
    runtime = SimpleNamespace(context={"meta_mysql_repository": repository}, stream_writer=Mock())
    update = await merge_retrieved_info({"query": "各地区销售额"}, runtime)
    assert set(repository.get_columns_by_ids.await_args.args[0]) == {
        "fact_order.region_id",
        "fact_order.order_amount",
        "dim_region.region_id",
        "dim_region.region_name",
    }
    assert update["table_infos"] == []


@pytest.mark.parametrize("exhausted", [False, True])
async def test_semantic_validation_precedes_database_and_rechecks_correction(monkeypatch, exhausted):
    query = "查询各地区销售额"
    good = (
        "SELECT r.region_name,SUM(f.order_amount) AS amount FROM fact_order f "
        "JOIN dim_region r ON f.region_id = r.region_id GROUP BY r.region_name"
    )
    wrong = good.replace("SUM", "AVG")
    tables = [
        {"name": "fact_order", "role": "fact", "columns": [{"name": "order_amount"}, {"name": "region_id"}]},
        {"name": "dim_region", "role": "dim", "columns": [{"name": "region_id"}, {"name": "region_name"}]},
    ]
    monkeypatch.setattr(app_config.agent.candidate_ranking, "llm_rerank_enabled", False)
    calls = []

    async def stub(state, runtime):
        return {}

    async def merge(state, runtime):
        return {
            "table_infos": tables,
            "metric_infos": [{"name": "GMV", "relevant_columns": ["fact_order.order_amount"]}],
        }

    async def invoke(prompt_name, payload, *args):
        assert set(payload) == set(prompt_template_manager.metadata(prompt_name).variables)
        context = yaml.safe_load(payload["business_context"])
        assert context["metrics"]["GMV"] == "SUM(fact_order.order_amount)"
        calls.append(prompt_name)
        if prompt_name == "plan_query":
            assert "example" not in context
            return QueryPlan(metrics=["GMV"])
        assert "SUM(o.order_amount)" in context["example"]["sql"]
        if prompt_name == "correct_sql":
            assert payload["error_code"] == "SQL_SEMANTIC_MISMATCH"
            assert "aggregate" in payload["validation_detail"]
            return wrong if exhausted else good
        return wrong

    def observed(name):
        async def check(state, runtime):
            assert "SUM(" in state["normalized_sql"]
            assert state.get("validation_detail") is None
            calls.append(name)
            return {}

        return check

    monkeypatch.setattr(plan_query, "llm", SimpleNamespace(ainvoke_structured=invoke))
    monkeypatch.setattr(generate_sql, "invoke_sql_gateway", invoke)
    monkeypatch.setattr(correct_sql, "invoke_sql_gateway", invoke)
    nodes = replace(
        default_agent_nodes(),
        extract_keywords=stub,
        recall_column=stub,
        recall_metric=stub,
        recall_value=stub,
        merge_retrieved_info=merge,
        add_extra_context=stub,
        database_validate_sql=observed("database"),
        evaluate_sql_cost=observed("cost"),
        execute_sql=observed("execute"),
        summarize_result=stub,
        interpret_result=stub,
    )
    graph = build_agent_graph(nodes)
    events = []

    async def run():
        context = {"security_context": create_security_context(user_id="test")}
        async for event in graph.astream(
            create_initial_state(query, max_retries=1), context=context, stream_mode="custom"
        ):
            events.append(event)

    if exhausted:
        from app.core.exceptions import AgentRetryExceededError

        with pytest.raises(AgentRetryExceededError):
            await run()
        assert calls == ["plan_query", "generate_sql", "correct_sql"]
        assert [e["code"] for e in events if e["event"] == "error"] == ["SQL_SEMANTIC_MISMATCH"]
    else:
        await run()
        assert calls == ["plan_query", "generate_sql", "correct_sql", "database", "cost", "execute"]
    assert sum(e.get("node") == "security_validate_sql" and e["event"] == "stage" for e in events) == 2
    assert "validation_detail" not in json.dumps(events)
    assert "SELECT " not in json.dumps(events)
