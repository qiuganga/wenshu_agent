import yaml
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.knowledge import evaluation_active, expand_examples
from app.agent.metric_contracts import plan_with_contracts
from app.agent.nodes._sql_output import invoke_sql_gateway, sql_format_instructions
from app.agent.state import DataAgentState
from app.core.logging import logger


async def generate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"event": "stage", "node": "generate_sql", "message": "Generating SQL"})
    if evaluation_active():
        writer(
            {
                "event": "evaluation_schema",
                "node": "generate_sql",
                "shown_tables": [table["name"] for table in state.get("table_infos", []) if table.get("name")],
            }
        )

    sql = await invoke_sql_gateway(
        "generate_sql",
        {
            "query": state["query"],
            "reference_examples": yaml.safe_dump(expand_examples(state), allow_unicode=True, sort_keys=False),
            "query_plan": yaml.dump(
                plan_with_contracts(state.get("query_plan", {})), allow_unicode=True, sort_keys=False
            ),
            "table_infos": yaml.dump(state.get("table_infos", []), allow_unicode=True, sort_keys=False),
            "metric_infos": yaml.dump(state.get("metric_infos", []), allow_unicode=True, sort_keys=False),
            "date_info": yaml.dump(state.get("date_info", {}), allow_unicode=True, sort_keys=False),
            "db_info": yaml.dump(state.get("db_info", {}), allow_unicode=True, sort_keys=False),
            "format_instructions": sql_format_instructions(),
            "previous_output": "",
            "parse_error": "",
            "correction_instruction": "",
        },
    )
    logger.info(f"sql generated length={len(sql)}")
    writer(
        {
            "event": "sql_generated",
            "node": "generate_sql",
            "message": "SQL generated",
            "sql_length": len(sql),
        }
    )
    return {"sql": sql, "error": None, "error_code": None}
