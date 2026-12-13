from typing import Any

import yaml
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.schemas.query_plan import QueryPlan
from app.agent.state import DataAgentState
from app.agent.verified_queries import business_context
from app.core.logging import logger
from app.llm.gateway import llm_gateway
from app.prompt.prompt_loader import load_prompt

llm: Any = llm_gateway


def _deterministic_plan(state: DataAgentState) -> QueryPlan:
    table_names = [str(table.get("name")) for table in state.get("table_infos", []) if table.get("name")]
    metric_names = [str(metric.get("name")) for metric in state.get("metric_infos", []) if metric.get("name")]
    return QueryPlan(
        intent=state["query"],
        tables=table_names,
        metrics=metric_names,
        assumptions=["LLM planning unavailable; using recalled table and metric candidates."],
    )


async def plan_query(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"event": "stage", "node": "plan_query", "message": "Planning structured query"})

    parser = PydanticOutputParser(pydantic_object=QueryPlan)
    payload = {
        "query": state["query"],
        "business_context": business_context(state, examples=False),
        "table_infos": yaml.dump(state.get("table_infos", []), allow_unicode=True, sort_keys=False),
        "metric_infos": yaml.dump(state.get("metric_infos", []), allow_unicode=True, sort_keys=False),
        "format_instructions": parser.get_format_instructions(),
    }
    try:
        if hasattr(llm, "ainvoke_structured"):
            plan = await llm.ainvoke_structured("plan_query", payload, QueryPlan, parser)
        else:
            prompt = PromptTemplate(
                template=load_prompt("plan_query"),
                input_variables=["query", "table_infos", "metric_infos", "business_context"],
                partial_variables={"format_instructions": parser.get_format_instructions()},
            )
            chain = prompt | llm | parser
            plan = await chain.ainvoke(payload)
    except Exception as exc:
        logger.warning(f"query plan fallback reason={type(exc).__name__}")
        plan = _deterministic_plan(state)
    logger.info(f"query plan generated tables={plan.tables} metrics={plan.metrics}")
    return {"query_plan": plan.model_dump()}
