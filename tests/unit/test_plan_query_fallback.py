from types import SimpleNamespace

import pytest

from app.agent.nodes import plan_query as plan_query_module


class FailingPlanner:
    async def ainvoke_structured(self, _prompt_name, _payload, _schema, _parser):
        raise TimeoutError("timeout")


@pytest.mark.asyncio
async def test_plan_query_falls_back_to_candidate_metadata(monkeypatch):
    monkeypatch.setattr(plan_query_module, "llm", FailingPlanner())

    result = await plan_query_module.plan_query(
        {
            "query": "查询各地区销售额",
            "table_infos": [{"name": "fact_order"}, {"name": "dim_region"}],
            "metric_infos": [{"name": "GMV"}],
        },
        SimpleNamespace(stream_writer=lambda _event: None),
    )

    assert result["query_plan"]["tables"] == ["fact_order", "dim_region"]
    assert result["query_plan"]["metrics"] == ["GMV"]
    assert result["query_plan"]["assumptions"]
