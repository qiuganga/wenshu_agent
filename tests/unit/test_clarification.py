from types import SimpleNamespace

from app.agent.clarification import contrastive_choices
from app.agent.nodes.plan_query import respond_without_sql
from app.agent.schemas.query_plan import ClarificationProbe, QueryPlan
from app.security.context import create_security_context


def _state():
    return {
        "table_infos": [{"name": "sales", "columns": [{"name": "amount"}, {"name": "id"}]}],
        "metric_infos": [
            {"name": "Revenue", "relevant_columns": ["sales.amount"]},
            {"name": "Order count", "relevant_columns": ["sales.id"]},
        ],
    }


async def test_clarification_surfaces_two_grounded_metric_choices():
    plan = QueryPlan(
        action="ask",
        clarification_topic="scope",
        clarification_probes=[ClarificationProbe(metric=m) for m in ("Revenue", "Order count", "Unknown")],
    )
    events = []
    context = create_security_context(user_id="test", permissions=["*:*"])
    await respond_without_sql(
        {**_state(), "query_plan": plan.model_dump()},
        SimpleNamespace(stream_writer=events.append, context={"security_context": context}),
    )
    assert events[0]["clarification_topic"] == "metric"
    assert events[0]["clarification_options"] == ["Order count", "Revenue"]
    assert "Unknown" not in events[0]["final_answer"]
    assert "sql" not in events[0]
    assert contrastive_choices(plan, _state(), None) is None


def test_clarification_ignores_pairs_changing_both_dimensions():
    plan = QueryPlan(
        action="ask",
        clarification_probes=[
            ClarificationProbe(metric="Revenue", period="this_month"),
            ClarificationProbe(metric="Order count", period="last_month"),
        ],
    )
    assert contrastive_choices(plan, _state(), create_security_context(user_id="test", permissions=["*:*"])) is None
