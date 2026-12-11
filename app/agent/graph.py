from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langgraph.constants import END, START
from langgraph.graph import StateGraph
from langgraph.runtime import Runtime

from app.agent.checkpoint import checkpoint_manager
from app.agent.context import DataAgentContext
from app.agent.error_policy import classify_retryable_error
from app.agent.nodes._budget import require_budget
from app.agent.nodes.add_extra_context import add_extra_context
from app.agent.nodes.correct_sql import correct_sql
from app.agent.nodes.evaluate_sql_cost import evaluate_sql_cost
from app.agent.nodes.execute_sql import execute_sql
from app.agent.nodes.extract_keywords import extract_keywords
from app.agent.nodes.failed import failed
from app.agent.nodes.filter_metric import filter_metric
from app.agent.nodes.filter_table import filter_table
from app.agent.nodes.generate_sql import generate_sql
from app.agent.nodes.interpret_result import interpret_result
from app.agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.nodes.plan_query import plan_query, respond_without_sql
from app.agent.nodes.recall_column import recall_column
from app.agent.nodes.recall_metric import recall_metric
from app.agent.nodes.recall_value import recall_value
from app.agent.nodes.security_validate_sql import security_validate_sql
from app.agent.nodes.summarize_result import summarize_result
from app.agent.nodes.validate_sql import validate_sql
from app.agent.state import DataAgentState
from app.agents.orchestrator import supervisor_node
from app.core.telemetry import telemetry_manager

NodeCallable = Callable[..., Any]


def _with_budget_guard(node: NodeCallable, node_name: str = "", next_node: str | None = None) -> NodeCallable:
    async def guarded(state: DataAgentState, runtime: Runtime[DataAgentContext]) -> Any:
        require_budget(state)
        execution_id = state.get("execution_id")
        request_id = state.get("request_id") or execution_id or ""
        retry_count = int(state.get("retry_count") or 0)
        if node_name and await checkpoint_manager.node_completed(execution_id, node_name, retry_count):
            return {}
        if node_name and execution_id:
            await checkpoint_manager.mark_node_running(execution_id, request_id, node_name, state)
        try:
            with telemetry_manager.span(
                f"node.{node_name}" if node_name else "node",
                {
                    "node_name": node_name,
                    "execution_id": execution_id,
                    "retry_count": retry_count,
                },
            ):
                update = await node(state, runtime)
        except asyncio.CancelledError:
            if node_name and execution_id:
                await checkpoint_manager.mark_cancelled(execution_id, request_id, state)
            raise
        except Exception:
            if node_name and execution_id:
                await checkpoint_manager.mark_failed(execution_id, request_id, state)
            raise
        if node_name and execution_id and isinstance(update, dict):
            merged_state = dict(state)
            merged_state.update(update)
            await checkpoint_manager.mark_node_completed(
                execution_id,
                request_id,
                node_name,
                next_node,
                merged_state,
                update,
            )
        return update

    return guarded


@dataclass(frozen=True)
class AgentNodes:
    extract_keywords: NodeCallable
    recall_column: NodeCallable
    recall_value: NodeCallable
    recall_metric: NodeCallable
    merge_retrieved_info: NodeCallable
    filter_table: NodeCallable
    filter_metric: NodeCallable
    add_extra_context: NodeCallable
    plan_query: NodeCallable
    generate_sql: NodeCallable
    security_validate_sql: NodeCallable
    database_validate_sql: NodeCallable
    evaluate_sql_cost: NodeCallable
    correct_sql: NodeCallable
    execute_sql: NodeCallable
    summarize_result: NodeCallable
    interpret_result: NodeCallable
    failed: NodeCallable


def default_agent_nodes() -> AgentNodes:
    return AgentNodes(
        extract_keywords=extract_keywords,
        recall_column=recall_column,
        recall_value=recall_value,
        recall_metric=recall_metric,
        merge_retrieved_info=merge_retrieved_info,
        filter_table=filter_table,
        filter_metric=filter_metric,
        add_extra_context=add_extra_context,
        plan_query=plan_query,
        generate_sql=generate_sql,
        security_validate_sql=security_validate_sql,
        database_validate_sql=validate_sql,
        evaluate_sql_cost=evaluate_sql_cost,
        correct_sql=correct_sql,
        execute_sql=execute_sql,
        summarize_result=summarize_result,
        interpret_result=interpret_result,
        failed=failed,
    )


def _route_after_validation_error(state: DataAgentState, success_node: str) -> str:
    if state.get("error") is None:
        return success_node

    retryable = state.get("retryable")
    if retryable is None:
        retryable = classify_retryable_error(
            state.get("error_code"),
            validation_detail=state.get("validation_detail"),
        )
    if not retryable:
        return "failed"
    if state.get("retry_count", 0) < state.get("max_retries", 2):
        return "correct_sql"
    return "failed"


def route_after_security_validation(state: DataAgentState) -> str:
    return _route_after_validation_error(state, "database_validate_sql")


def route_after_database_validation(state: DataAgentState) -> str:
    return _route_after_validation_error(state, "evaluate_sql_cost")


def route_after_cost_validation(state: DataAgentState) -> str:
    return _route_after_validation_error(state, "execute_sql")


def route_after_execution(state: DataAgentState) -> str:
    return _route_after_validation_error(state, "summarize_result")


def build_agent_graph(nodes: AgentNodes | None = None):
    active_nodes = nodes or default_agent_nodes()
    graph_builder = StateGraph(state_schema=DataAgentState, context_schema=DataAgentContext)

    graph_builder.add_node(
        "extract_keywords",
        _with_budget_guard(active_nodes.extract_keywords, "extract_keywords", "recall_column"),
    )
    graph_builder.add_node(
        "recall_column",
        _with_budget_guard(active_nodes.recall_column, "recall_column", "merge_retrieved_info"),
    )
    graph_builder.add_node(
        "recall_value",
        _with_budget_guard(active_nodes.recall_value, "recall_value", "merge_retrieved_info"),
    )
    graph_builder.add_node(
        "recall_metric",
        _with_budget_guard(active_nodes.recall_metric, "recall_metric", "merge_retrieved_info"),
    )
    graph_builder.add_node(
        "merge_retrieved_info",
        _with_budget_guard(active_nodes.merge_retrieved_info, "merge_retrieved_info", "filter_table"),
    )
    graph_builder.add_node(
        "filter_metric",
        _with_budget_guard(active_nodes.filter_metric, "filter_metric", "add_extra_context"),
    )
    graph_builder.add_node(
        "filter_table",
        _with_budget_guard(active_nodes.filter_table, "filter_table", "add_extra_context"),
    )
    graph_builder.add_node(
        "add_extra_context",
        _with_budget_guard(active_nodes.add_extra_context, "add_extra_context", "plan_query"),
    )
    graph_builder.add_node("plan_query", _with_budget_guard(active_nodes.plan_query, "plan_query"))
    graph_builder.add_node(
        "respond_without_sql", _with_budget_guard(respond_without_sql, "respond_without_sql", "__end__")
    )
    graph_builder.add_node(
        "generate_sql",
        _with_budget_guard(active_nodes.generate_sql, "generate_sql", "security_validate_sql"),
    )
    graph_builder.add_node(
        "security_validate_sql",
        _with_budget_guard(active_nodes.security_validate_sql, "security_validate_sql", "database_validate_sql"),
    )
    graph_builder.add_node(
        "database_validate_sql",
        _with_budget_guard(active_nodes.database_validate_sql, "database_validate_sql", "evaluate_sql_cost"),
    )
    graph_builder.add_node(
        "evaluate_sql_cost",
        _with_budget_guard(active_nodes.evaluate_sql_cost, "evaluate_sql_cost", "execute_sql"),
    )
    graph_builder.add_node(
        "correct_sql",
        _with_budget_guard(active_nodes.correct_sql, "correct_sql", "security_validate_sql"),
    )
    graph_builder.add_node(
        "execute_sql",
        _with_budget_guard(active_nodes.execute_sql, "execute_sql", "summarize_result"),
    )
    graph_builder.add_node(
        "summarize_result",
        _with_budget_guard(active_nodes.summarize_result, "summarize_result", "interpret_result"),
    )
    graph_builder.add_node(
        "interpret_result",
        _with_budget_guard(active_nodes.interpret_result, "interpret_result", "__end__"),
    )
    graph_builder.add_node("failed", active_nodes.failed)

    graph_builder.add_edge(START, "extract_keywords")
    graph_builder.add_edge("extract_keywords", "recall_column")
    graph_builder.add_edge("extract_keywords", "recall_value")
    graph_builder.add_edge("extract_keywords", "recall_metric")
    graph_builder.add_edge("recall_column", "merge_retrieved_info")
    graph_builder.add_edge("recall_value", "merge_retrieved_info")
    graph_builder.add_edge("recall_metric", "merge_retrieved_info")
    graph_builder.add_edge("merge_retrieved_info", "filter_table")
    graph_builder.add_edge("merge_retrieved_info", "filter_metric")
    graph_builder.add_edge("filter_table", "add_extra_context")
    graph_builder.add_edge("filter_metric", "add_extra_context")
    graph_builder.add_edge("add_extra_context", "plan_query")
    graph_builder.add_conditional_edges(
        "plan_query",
        lambda state: (
            "generate_sql" if state.get("query_plan", {}).get("action", "answer") == "answer" else "respond_without_sql"
        ),
        ["generate_sql", "respond_without_sql"],
    )
    graph_builder.add_edge("respond_without_sql", END)
    graph_builder.add_edge("generate_sql", "security_validate_sql")

    graph_builder.add_conditional_edges(
        "security_validate_sql",
        route_after_security_validation,
        {"database_validate_sql": "database_validate_sql", "correct_sql": "correct_sql", "failed": "failed"},
    )
    graph_builder.add_conditional_edges(
        "database_validate_sql",
        route_after_database_validation,
        {"evaluate_sql_cost": "evaluate_sql_cost", "correct_sql": "correct_sql", "failed": "failed"},
    )
    graph_builder.add_conditional_edges(
        "evaluate_sql_cost",
        route_after_cost_validation,
        {"execute_sql": "execute_sql", "correct_sql": "correct_sql", "failed": "failed"},
    )
    graph_builder.add_edge("correct_sql", "security_validate_sql")
    graph_builder.add_conditional_edges(
        "execute_sql",
        route_after_execution,
        {"summarize_result": "summarize_result", "correct_sql": "correct_sql", "failed": "failed"},
    )
    graph_builder.add_edge("summarize_result", "interpret_result")
    graph_builder.add_edge("interpret_result", END)
    graph_builder.add_edge("failed", END)
    return graph_builder.compile()


def build_multi_agent_supervisor_node() -> NodeCallable:
    return supervisor_node


graph = build_agent_graph()
