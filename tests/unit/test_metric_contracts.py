from types import SimpleNamespace

import pytest

from app.agent.metric_contracts import metric_contract_error, metric_rules_version, plan_with_contracts
from app.agent.nodes.security_validate_sql import security_validate_sql
from app.config.app_config import app_config
from app.security.context import create_security_context

RULE = "SELECT SUM(fact.amount) FROM fact WHERE fact.status = 'paid'"


@pytest.fixture(autouse=True)
def contract(monkeypatch):
    monkeypatch.setattr(app_config.agent, "metric_contracts", {"Revenue": RULE})
    monkeypatch.setattr(app_config.agent, "metric_many_to_one_joins", {"fact.region_id": "region.id"})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM fact WHERE status = 'paid'",
        "SELECT r.name, SUM(f.amount) FROM fact f LEFT JOIN region r ON r.id = f.region_id "
        "WHERE (f.status = 'paid' AND f.amount > 0) GROUP BY r.name",
    ],
)
def test_accepts_approved_metric_and_join(sql):
    assert metric_contract_error(sql, {"Revenue": RULE}, "mysql") is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT AVG(amount) FROM fact WHERE status = 'paid'",
        "SELECT SUM(amount) FROM fact WHERE status = 'paid' OR status = 'cancelled'",
        "SELECT SUM(amount) FROM fact WHERE status = 'paid' GROUP BY region_id",
        "SELECT SUM(f.amount) FROM fact f JOIN region r ON f.amount = r.id WHERE f.status = 'paid'",
        "SELECT SUM(f.amount) FROM fact f RIGHT JOIN region r ON f.region_id = r.id WHERE f.status = 'paid'",
        "SELECT SUM(f.amount) FROM fact f CROSS JOIN region r WHERE f.status = 'paid'",
        "SELECT SUM(amount) FROM fact WHERE status = 'paid' UNION ALL SELECT 1",
    ],
)
def test_rejects_wrong_formula_grain_filter_or_join(sql):
    assert metric_contract_error(sql, {"Revenue": RULE}, "mysql")


def test_rules_are_taken_from_app_config_not_generated_plan(monkeypatch):
    assert plan_with_contracts({"metrics": ["revenue"]})["metric_contracts"] == {"Revenue": RULE}
    previous = metric_rules_version()
    monkeypatch.setattr(app_config.agent, "metric_contracts", {"Revenue": "SELECT COUNT(*) FROM fact"})
    assert previous != metric_rules_version()


async def test_online_gate_blocks_executable_sql_with_wrong_formula():
    state = {
        "sql": "SELECT AVG(amount) FROM fact WHERE status = 'paid'",
        "table_infos": [{"name": "fact", "columns": [{"name": "amount"}, {"name": "status"}]}],
        "query_plan": {"metrics": ["Revenue"]},
    }
    events = []
    runtime = SimpleNamespace(
        stream_writer=events.append,
        context={"security_context": create_security_context(user_id="test", permissions=["*:*"])},
    )
    result = await security_validate_sql(state, runtime)
    assert result["error_code"] == "SQL_METRIC_CONTRACT_FAILED"
    assert result["retryable"] is True
    assert not any(event["event"] == "sql_validated" for event in events)
