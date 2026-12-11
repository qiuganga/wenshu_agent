from typing import Any

import yaml
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.clarification import contrastive_choices
from app.agent.context import DataAgentContext
from app.agent.knowledge import discover_examples
from app.agent.schemas.query_plan import QueryPlan
from app.agent.state import DataAgentState
from app.core.logging import logger
from app.llm.gateway import llm_gateway
from app.prompt.prompt_loader import load_prompt

llm: Any = llm_gateway


async def plan_query(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"event": "stage", "node": "plan_query", "message": "Planning structured query"})
    if not state.get("table_infos"):
        return {"query_plan": QueryPlan(action="refuse").model_dump(), "knowledge_example_menu": []}

    parser = PydanticOutputParser(pydantic_object=QueryPlan)
    menu = discover_examples(state)
    payload = {
        "query": state["query"],
        "table_infos": yaml.dump(state.get("table_infos", []), allow_unicode=True, sort_keys=False),
        "metric_infos": yaml.dump(state.get("metric_infos", []), allow_unicode=True, sort_keys=False),
        "format_instructions": parser.get_format_instructions(),
        "reference_example_menu": yaml.safe_dump(menu, allow_unicode=True, sort_keys=False),
    }
    if hasattr(llm, "ainvoke_structured"):
        plan = await llm.ainvoke_structured("plan_query", payload, QueryPlan, parser)
    else:
        prompt = PromptTemplate(
            template=load_prompt("plan_query"),
            input_variables=["query", "table_infos", "metric_infos"],
            partial_variables={"format_instructions": parser.get_format_instructions()},
        )
        chain = prompt | llm | parser
        plan = await chain.ainvoke(payload)
    logger.info(f"query plan generated tables={plan.tables} metrics={plan.metrics}")
    available_ids = {item["id"] for item in menu}
    plan.reference_example_ids = [key for key in plan.reference_example_ids if key in available_ids]
    return {"query_plan": plan.model_dump(), "knowledge_example_menu": menu}


async def respond_without_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    plan = QueryPlan.model_validate(state["query_plan"])
    questions = {
        "metric": "你希望按哪个指标计算？请把指标名称和原问题一起发给我。",
        "period": "你要查询哪个时间段？请把时间范围和原问题一起发给我。",
        "comparison": "你希望与哪个对象或时期比较？请补充后重新提交完整问题。",
        "entity": "你指的是哪个业务对象？请补充名称并重新提交完整问题。",
        "scope": "请明确需要统计的对象或范围，并重新提交完整问题。",
    }
    answer = (
        questions[plan.clarification_topic] if plan.action == "ask" else "当前可用数据不足以回答这个问题，未执行 SQL。"
    )
    choices = contrastive_choices(plan, state, (runtime.context or {}).get("security_context"))
    extra = {}
    if choices:
        topic, labels = choices
        prompt = "你希望按哪个指标计算" if topic == "metric" else "你要查询哪个时间段"
        answer = f"{prompt}：{'、'.join(labels)}？请补充后重新提交完整问题。"
        extra = {"clarification_topic": topic, "clarification_options": labels}
    runtime.stream_writer(
        {"event": "result", "node": "respond_without_sql", "action": plan.action, "final_answer": answer, **extra}
    )
    return {"final_answer": answer}
