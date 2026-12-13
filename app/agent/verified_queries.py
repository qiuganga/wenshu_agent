"""Build prompt-only examples from locally maintained, typed query recipes."""

from collections.abc import Mapping
from typing import Any

import yaml

from app.agent.semantics import CATALOG, VerifiedQuery, resolve_intent
from app.security.sql_security import build_sql_access_policy, validate_readonly_sql


def compile_example(recipe: VerifiedQuery) -> str:
    metric = CATALOG.metrics[recipe.metric]
    value = f"{metric.aggregate}(o.{metric.column}) AS {recipe.metric}"
    if recipe.dimension is None:
        return f"SELECT {value} FROM fact_order AS o"
    dim = CATALOG.dimensions[recipe.dimension]
    return (
        f"SELECT d.{dim.column}, {value} FROM fact_order AS o "
        f"JOIN {dim.table} AS d ON o.{dim.key} = d.{dim.key} GROUP BY d.{dim.column}"
    )


def business_context(state: Mapping[str, Any], *, examples: bool = True) -> str:
    intent = resolve_intent(state["query"], state.get("date_info", {}).get("date"))
    if not intent.metrics:
        return "{}"
    tables, columns = build_sql_access_policy(state.get("table_infos", []))
    available = {f"{table}.{col}" for table, names in columns.items() for col in names}
    # A recipe cannot expand the selected schema or make unavailable columns visible.
    if not set(intent.required_columns()) <= available:
        return "{}"
    dimensions = [CATALOG.dimensions[name] for name in intent.dimensions]
    context: dict[str, Any] = {
        "metrics": {
            name: f"{CATALOG.metrics[name].aggregate}(fact_order.{CATALOG.metrics[name].column})"
            for name in intent.metrics
        },
        "group_by": [f"{dim.table}.{dim.column}" for dim in dimensions],
        "joins": [f"fact_order.{dim.key} = {dim.table}.{dim.key}" for dim in dimensions],
    }
    if intent.year:
        context["time_filter"] = f"fact_order.date_id BETWEEN {intent.year}0101 AND {intent.year}1231"
    if intent.direction:
        context["order_by"] = f"{context['metrics'][intent.metrics[0]]} {intent.direction}"
    if intent.top_one:
        context["limit"] = 1
    if examples and len(intent.metrics) == 1 and len(intent.dimensions) <= 1:
        dimension = intent.dimensions[0] if intent.dimensions else None
        for recipe in CATALOG.verified_queries:
            if recipe.metric == intent.metrics[0] and recipe.dimension == dimension:
                example = validate_readonly_sql(compile_example(recipe), tables, columns)
                context["example"] = {"question": recipe.question, "sql": example.normalized_sql}
                break
    return yaml.safe_dump(context, allow_unicode=True, sort_keys=False)
