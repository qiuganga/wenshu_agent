from itertools import combinations

from app.agent.schemas.query_plan import QueryPlan
from app.agent.state import DataAgentState
from app.config.app_config import app_config
from app.security.context import SecurityContext
from app.security.sql_access import SQLAccessCheck, sql_access_controller

PERIOD_LABELS = {
    "this_month": "\u672c\u6708",
    "last_month": "\u4e0a\u6708",
    "this_quarter": "\u672c\u5b63\u5ea6",
    "last_quarter": "\u4e0a\u5b63\u5ea6",
    "this_year": "\u4eca\u5e74",
    "last_year": "\u53bb\u5e74",
}


def _approved_metrics(state: DataAgentState, security: SecurityContext | None) -> set[str]:
    supplied = {
        f"{table['name']}.{column['name']}"
        for table in state.get("table_infos", [])
        for column in table.get("columns", [])
        if table.get("name") and column.get("name")
    }
    approved = set()
    for metric in state.get("metric_infos", []):
        name = metric.get("name", "")
        refs = metric.get("relevant_columns", [])
        if not name or not name.isprintable() or len(name) > 80 or not refs or not set(refs) <= supplied:
            continue
        columns: dict[str, list[str]] = {}
        for ref in refs:
            table, col = ref.rsplit(".", 1)
            columns.setdefault(table, []).append(col)
        access = SQLAccessCheck("SELECT", list(columns), columns, app_config.db_dw.database)
        if not app_config.security.enabled or (security and sql_access_controller.check(security, access).allowed):
            approved.add(name)
    return approved


def contrastive_choices(
    plan: QueryPlan, state: DataAgentState, security: SecurityContext | None
) -> tuple[str, list[str]] | None:
    if plan.action != "ask" or len(plan.clarification_probes) < 2:
        return None
    approved = _approved_metrics(state, security)
    probes = [p for p in plan.clarification_probes if not p.metric or p.metric in approved]
    evidence: dict[str, set[str]] = {"metric": set(), "period": set()}
    for left, right in combinations(probes, 2):
        if left.metric and right.metric and left.metric != right.metric and left.period == right.period:
            evidence["metric"].update((left.metric, right.metric))
        if left.period and right.period and left.period != right.period and left.metric == right.metric:
            evidence["period"].update((PERIOD_LABELS[left.period], PERIOD_LABELS[right.period]))
    topic = max(evidence, key=lambda key: (len(evidence[key]), key == plan.clarification_topic))
    return (topic, sorted(evidence[topic])) if evidence[topic] else None
